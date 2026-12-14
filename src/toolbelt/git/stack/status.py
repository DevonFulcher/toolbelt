"""Per-branch PR/CI/review status for `git tree`, fetched via `gh pr view`.

One `gh pr view` per branch, run concurrently (see `stream_branch_statuses`) so
a full-stack lookup costs about one network round trip regardless of stack
size. Parsing is split out as a pure function (`parse_status`) so it's
testable without shelling out.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import NamedTuple

from toolbelt import logged_process

_FIELDS = (
    "state,isDraft,reviewDecision,reviewRequests,statusCheckRollup,url,mergeable,"
    "additions,deletions,assignees"
)

# `gh pr view --json` has no field for review-thread resolution, so the
# unresolved-comment count needs a raw GraphQL call instead; this pulls
# owner/repo/number out of the PR url already fetched above, rather than
# paying for a separate `gh repo view` just to learn the owner/repo.
_PR_URL_RE = re.compile(r"github\.com/([^/]+)/([^/]+)/pull/(\d+)")

_REVIEW_THREADS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviewThreads(first: 100) {
        nodes { isResolved }
      }
    }
  }
}
"""

# Check-run/status-context outcomes that mean the run did not pass. Anything
# else completed (SUCCESS, NEUTRAL, SKIPPED, STALE) counts as passing for our
# purposes — there's no "unknown" bucket in the three CI states we show.
_CI_FAILING = {"FAILURE", "ERROR", "TIMED_OUT", "ACTION_REQUIRED", "CANCELLED"}
_CI_RUNNING = {"IN_PROGRESS", "QUEUED", "PENDING", "WAITING"}


class PrState(str, Enum):
    NONE = "none"
    DRAFT = "draft"
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class CiState(str, Enum):
    NONE = "none"
    RUNNING = "running"
    FAILED = "failed"
    SUCCESS = "success"
    #: The head commit's checks all passed, but a workflow run is waiting for
    #: someone to approve it (GitHub's ``action_required``).
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    #: The head commit's reported checks passed, but a check the base branch
    #: requires has not reported.
    NOT_RUN = "not_run"


class ReviewState(str, Enum):
    NONE = "none"
    REQUESTED = "requested"
    APPROVED = "approved"
    REVIEWED = "reviewed"


@dataclass(frozen=True)
class BranchStatus:
    pr: PrState
    ci: CiState
    review: ReviewState
    url: str | None
    open_comments: int = 0
    #: How many of the ``open_comments`` threads a bot (Copilot) started; the
    #: rest are a person's.
    bot_comments: int = 0
    #: When the PR's author last replied, when the author wrote the last
    #: comment on every unresolved thread (see ``replied_at``): the user has
    #: nothing to do until a reviewer answers. ``None`` otherwise.
    replied_at: datetime | None = None
    has_conflicts: bool = False
    #: Lines the PR adds and deletes against its base (its parent branch for a
    #: stacked PR).
    additions: int = 0
    deletions: int = 0
    #: GitHub logins of the PR's assignees and of the people (not teams or
    #: bots) whose review is requested.
    assignees: tuple[str, ...] = ()
    reviewers: tuple[str, ...] = ()


NO_PR = BranchStatus(
    pr=PrState.NONE, ci=CiState.NONE, review=ReviewState.NONE, url=None
)


# Widths of the longest value each field can take (excluding NONE, which is
# never shown alongside other fields — see `format_status`). Every field has a
# fixed-width slot, blank when it doesn't apply, so a field starts at the same
# column on every row no matter which other fields that row happens to have,
# including as more rows stream in with values `tree` hasn't seen yet.
_PR_WIDTH = max(len(s.value) for s in PrState if s is not PrState.NONE)
# The two states only ``tt ui``'s lookup reads (``pr_fetch``) never show in the tree.
_CI_WIDTH = max(
    len(s.value)
    for s in CiState
    if s not in (CiState.NONE, CiState.WAITING_FOR_APPROVAL, CiState.NOT_RUN)
)
_REVIEW_WIDTH = max(len(s.value) for s in ReviewState if s is not ReviewState.NONE)
_CONFLICTS_LABEL = "merge conflicts"
# Room for the cap of 100 threads `_REVIEW_THREADS_QUERY` fetches.
_COMMENTS_WIDTH = len("open comments: 100")


#: Width of `format_status`'s fixed-width slots (two spaces between them), for
#: lining up columns that follow it.
STATUS_WIDTH = (
    len("PR ")
    + _PR_WIDTH
    + len("CI ")
    + _CI_WIDTH
    + len("review ")
    + _REVIEW_WIDTH
    + len(_CONFLICTS_LABEL)
    + _COMMENTS_WIDTH
    + 2 * 4
)


def format_status(status: BranchStatus) -> str:
    """Render a status as the `tree` suffix, e.g. "PR open    CI failed"."""
    if status.pr is PrState.NONE:
        return "PR none"
    slots = [
        f"PR {status.pr.value}".ljust(len("PR ") + _PR_WIDTH),
        f"CI {status.ci.value}".ljust(len("CI ") + _CI_WIDTH)
        if status.ci is not CiState.NONE
        else " " * (len("CI ") + _CI_WIDTH),
        f"review {status.review.value}".ljust(len("review ") + _REVIEW_WIDTH)
        if status.review is not ReviewState.NONE
        else " " * (len("review ") + _REVIEW_WIDTH),
        _CONFLICTS_LABEL if status.has_conflicts else " " * len(_CONFLICTS_LABEL),
        f"open comments: {status.open_comments}".ljust(_COMMENTS_WIDTH)
        if status.open_comments > 0
        else " " * _COMMENTS_WIDTH,
    ]
    return "  ".join(slots).rstrip()


def _ci_state(rollup: list[dict]) -> CiState:
    if not rollup:
        return CiState.NONE
    outcomes = {
        entry.get("conclusion") or entry.get("state") or entry.get("status")
        for entry in rollup
    }
    if outcomes & _CI_FAILING:
        return CiState.FAILED
    if outcomes & _CI_RUNNING:
        return CiState.RUNNING
    return CiState.SUCCESS


#: How a comment says an AI wrote it, at its start (a person's account can post
#: an AI's review: "**Codex (AI) review:** ...", "🤖 AI-generated on behalf of
#: ..."). Only the start counts, so a person writing about AI in passing does not.
_AI_COMMENT_MARKERS = (
    re.compile(r"^\W{0,6}🤖"),
    re.compile(r"^\W{0,4}[\w .-]{0,20}\(AI\)", re.IGNORECASE),
    re.compile(r"^\W{0,4}AI[- ]generated\b", re.IGNORECASE),
    re.compile(
        r"^\W{0,4}(?:codex|claude|copilot|chatgpt|gemini)\b[^\n]{0,30}"
        r"\b(?:review|comment)\b",
        re.IGNORECASE,
    ),
)


def is_ai_comment(body: str) -> bool:
    """``body`` begins by saying an AI wrote it (whoever's account posted it)."""
    first_line = body.lstrip().split("\n", 1)[0][:200]
    return any(marker.search(first_line) for marker in _AI_COMMENT_MARKERS)


class CommentKey(NamedTuple):
    """A review comment as it was written: its GitHub node id and a hash of its
    body, so an edited comment is a different key."""

    comment_id: str
    body_hash: str

    @staticmethod
    def of(comment: dict) -> CommentKey | None:
        """The key of a ``comments`` node, ``None`` when it has no ``id``."""
        if not comment.get("id"):
            return None
        digest = hashlib.sha256((comment.get("body") or "").encode()).hexdigest()
        return CommentKey(comment["id"], digest[:16])


def is_bot(login: str) -> bool:
    folded = login.casefold()
    return folded.endswith("[bot]") or "copilot" in folded


def _requested_people(requests: list) -> tuple[str, ...]:
    """Logins of the people a review is requested from: not a team, not a bot."""
    return tuple(
        entry["login"]
        for entry in requests
        if isinstance(entry, dict) and entry.get("login") and not is_bot(entry["login"])
    )


def parse_status(
    data: dict,
    *,
    open_comments: int = 0,
    bot_comments: int = 0,
    replied_at: datetime | None = None,
) -> BranchStatus:
    """Parse a `gh pr view --json {_FIELDS}` payload into a `BranchStatus`."""
    if data["state"] == "MERGED":
        pr_state = PrState.MERGED
    elif data["state"] == "CLOSED":
        pr_state = PrState.CLOSED
    elif data["isDraft"]:
        pr_state = PrState.DRAFT
    else:
        pr_state = PrState.OPEN

    decision = data.get("reviewDecision") or ""
    if decision == "APPROVED":
        review_state = ReviewState.APPROVED
    elif decision == "CHANGES_REQUESTED":
        review_state = ReviewState.REVIEWED
    elif data.get("reviewRequests"):
        review_state = ReviewState.REQUESTED
    else:
        review_state = ReviewState.NONE

    return BranchStatus(
        pr=pr_state,
        ci=_ci_state(data.get("statusCheckRollup") or []),
        review=review_state,
        url=data["url"],
        open_comments=open_comments,
        bot_comments=bot_comments,
        replied_at=replied_at,
        # `mergeable` is UNKNOWN while GitHub is still computing it; only a
        # definite CONFLICTING counts, and only for a PR still in play.
        has_conflicts=data.get("mergeable") == "CONFLICTING"
        and pr_state in (PrState.OPEN, PrState.DRAFT),
        additions=data.get("additions") or 0,
        deletions=data.get("deletions") or 0,
        assignees=tuple(a["login"] for a in data.get("assignees") or []),
        reviewers=_requested_people(data.get("reviewRequests") or []),
    )


def count_unresolved_nodes(nodes: list[dict]) -> int:
    """Count unresolved threads among a `reviewThreads` connection's nodes."""
    return sum(1 for node in nodes if not node["isResolved"])


def count_unresolved_bot_nodes(
    nodes: list[dict], ai_comments: frozenset[CommentKey] = frozenset()
) -> int:
    """Count unresolved threads a bot started (its comment is the thread's
    first) among a `reviewThreads` connection's nodes."""
    return sum(
        1
        for node in nodes
        if not node["isResolved"] and thread_started_by_bot(node, ai_comments)
    )


def replied_at(nodes: list[dict], author: str) -> datetime | None:
    """When ``author`` last replied, among a `reviewThreads` connection's nodes
    (each with its ``last`` comment): the time of the newest of the threads'
    last comments, when there is an unresolved thread and ``author`` wrote the
    last comment on every unresolved thread (a bot's thread included). ``None``
    otherwise: someone is waiting on ``author``, or there is nothing to wait
    for."""
    times = []
    for node in nodes:
        if node["isResolved"]:
            continue
        last = ((node.get("last") or {}).get("nodes") or [None])[0]
        if last is None or (last["author"] or {}).get("login", "").casefold() != (
            author.casefold()
        ):
            return None
        times.append(datetime.fromisoformat(last["createdAt"]))
    return max(times, default=None)


def thread_started_by_bot(
    node: dict, ai_comments: frozenset[CommentKey] = frozenset()
) -> bool:
    """A bot account started the thread, its first comment says an AI wrote it
    (see ``is_ai_comment``), or its first comment is one of ``ai_comments``
    (labelled AI-written by a model: see ``toolbelt.ui.comment_authors``)."""
    comments = (node.get("comments") or {}).get("nodes") or []
    if not comments:
        return False
    author = comments[0].get("author") or {}
    return (
        author.get("__typename") == "Bot"
        or is_bot(author.get("login") or "")
        or is_ai_comment(comments[0].get("body") or "")
        or CommentKey.of(comments[0]) in ai_comments
    )


def _count_unresolved(payload: dict) -> int:
    """Count unresolved review threads in a `reviewThreads` GraphQL payload."""
    return count_unresolved_nodes(
        payload["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
    )


async def _fetch_open_comment_count(url: str, *, root: Path) -> int:
    """Unresolved review-thread count for the PR at `url`. Best-effort: this
    is cosmetic `tree` display, not something worth failing the whole lookup
    over, so any `gh` failure (or an unparseable url) just counts as 0."""
    match = _PR_URL_RE.search(url)
    if match is None:
        return 0
    owner, repo, number = match.groups()
    process = await logged_process.create_subprocess_exec(
        "gh",
        "api",
        "graphql",
        "-f",
        f"query={_REVIEW_THREADS_QUERY}",
        "-f",
        f"owner={owner}",
        "-f",
        f"repo={repo}",
        "-F",
        f"number={number}",
        cwd=root,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await process.communicate()
    if process.returncode != 0:
        return 0
    return _count_unresolved(json.loads(stdout))


# GitHub reports `mergeable: UNKNOWN` while it recomputes after the base or
# head moves, and settles within a few seconds.
MERGEABLE_RETRIES = 4
MERGEABLE_RETRY_DELAY_SECONDS = 1.5


async def _gh_pr_view(branch: str, *, root: Path) -> dict | None:
    """`gh pr view` payload for `branch`, or None when it has no PR."""
    process = await logged_process.create_subprocess_exec(
        "gh",
        "pr",
        "view",
        branch,
        "--json",
        _FIELDS,
        cwd=root,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await process.communicate()
    if process.returncode != 0:
        # `gh pr view` exits non-zero when the branch has no PR — that's the
        # expected, common case here, not an infra failure to guard against.
        return None
    return json.loads(stdout)


async def fetch_branch_status(branch: str, *, root: Path) -> BranchStatus:
    """Look up `branch`'s PR/CI/review status. No PR at all is `NO_PR`."""
    data = await _gh_pr_view(branch, root=root)
    for _ in range(MERGEABLE_RETRIES):
        if data is None or data.get("mergeable") != "UNKNOWN":
            break
        await asyncio.sleep(MERGEABLE_RETRY_DELAY_SECONDS)
        data = await _gh_pr_view(branch, root=root)
    if data is None:
        return NO_PR
    open_comments = await _fetch_open_comment_count(data["url"], root=root)
    return parse_status(data, open_comments=open_comments)


async def stream_branch_statuses(
    branches: list[str], *, root: Path
) -> AsyncIterator[tuple[str, BranchStatus]]:
    """Yield `(branch, status)` as each branch's lookup completes, out of order."""

    async def fetch(branch: str) -> tuple[str, BranchStatus]:
        return branch, await fetch_branch_status(branch, root=root)

    for coro in asyncio.as_completed([fetch(branch) for branch in branches]):
        yield await coro

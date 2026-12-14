"""The UI's one-call-per-poll PR lookup.

``fetch_snapshot`` asks GitHub for everything the UI shows about a branch's PR
in a single GraphQL call: the same state `tt g tree` prints (parsed
by ``status.parse_status``, so the two cannot disagree on what "CI failed"
means) plus review threads, submitted review bodies, the timeline and
per-commit CI that the ages and event feed are derived from (``pr_activity``).
That replaces the two calls (``gh pr view`` and a review-threads query) a
status lookup costs `tt g tree`; `tt g tree` itself is unchanged.

The PR is found by head branch name within the checkout's own repository
(the owner and name of the checkout's GitHub remote), newest first, so a
branch whose earlier PR was closed shows the current attempt.

The call is a seam (``GraphqlRunner``) so tests inject canned responses.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from toolbelt.git.stack.status import (
    MERGEABLE_RETRIES,
    MERGEABLE_RETRY_DELAY_SECONDS,
    NO_PR,
    BranchStatus,
    CiState,
    CommentKey,
    count_unresolved_bot_nodes,
    count_unresolved_nodes,
    is_ai_comment,
    is_bot,
    parse_status,
    replied_at,
    thread_started_by_bot,
)
from toolbelt.ui import pr_activity
from toolbelt.ui.comment_authors import CommentAuthors, comments_to_judge
from toolbelt.ui.conflict_commit import ConflictCommit
from toolbelt.ui.github_requests import GithubRequests
from toolbelt.ui.pr_activity import (
    PrFacts,
    ReviewComment,
    ReviewSubmission,
    TimelineItem,
)

# How many of the PR's most recent commits / timeline entries are looked at.
# Beyond these a very long-lived PR's oldest history is simply not shown.
_COMMITS = 30
# How many of the head commit's check contexts are looked at; with more, whether
# a required check reported cannot be told, so it is not judged.
_CONTEXTS = 100
_TIMELINE_ITEMS = 100

_TIMELINE_TYPES = (
    "READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT, REVIEW_REQUESTED_EVENT, "
    "REVIEW_REQUEST_REMOVED_EVENT, PULL_REQUEST_REVIEW, PULL_REQUEST_COMMIT, "
    "MERGED_EVENT, CLOSED_EVENT, REOPENED_EVENT, "
    "BASE_REF_CHANGED_EVENT"
)

_REVIEWER = "requestedReviewer { __typename ... on User { login } ... on Team { name } ... on Mannequin { login } }"

PR_QUERY = f"""
query($owner: String!, $repo: String!, $branch: String!) {{
  repository(owner: $owner, name: $repo) {{
    pullRequests(headRefName: $branch, first: 1,
                 orderBy: {{field: CREATED_AT, direction: DESC}}) {{
      nodes {{
        number url title state isDraft createdAt mergedAt closedAt
        headRefOid baseRefName mergeable reviewDecision additions deletions
        baseRef {{
          branchProtectionRule {{ requiredStatusChecks {{ context }} }}
          rules(first: 50) {{ nodes {{ parameters {{
            ... on RequiredStatusChecksParameters {{ requiredStatusChecks {{ context }} }}
          }} }} }}
        }}
        author {{ login }}
        reviewRequests(first: 20) {{ nodes {{ {_REVIEWER} }} }}
        reviewThreads(first: 100) {{ nodes {{ isResolved comments(first: 1) {{ nodes {{ id authorAssociation author {{ __typename login }} body url }} }} last: comments(last: 1) {{ nodes {{ author {{ login }} createdAt }} }} }} }}
        reviews(last: 100) {{ nodes {{ state submittedAt body url author {{ __typename login }} }} }}
        head: commits(last: 1) {{ nodes {{ commit {{
          statusCheckRollup {{ state contexts(first: {_CONTEXTS}) {{ totalCount nodes {{
            __typename
            ... on CheckRun {{
              name conclusion status startedAt
              checkSuite {{ workflowRun {{ databaseId createdAt workflow {{ name }} }} }}
            }}
            ... on StatusContext {{ context state }}
          }} }} }}
          checkSuites(first: 100) {{ nodes {{ conclusion }} }}
        }} }} }}
        recent: commits(last: {_COMMITS}) {{ nodes {{ commit {{
          oid statusCheckRollup {{ state }}
        }} }} }}
        timelineItems(last: {_TIMELINE_ITEMS}, itemTypes: [{_TIMELINE_TYPES}]) {{
          nodes {{
            __typename
            ... on ReadyForReviewEvent {{ createdAt actor {{ login }} }}
            ... on ConvertToDraftEvent {{ createdAt actor {{ login }} }}
            ... on ReviewRequestedEvent {{ createdAt actor {{ login }} {_REVIEWER} }}
            ... on ReviewRequestRemovedEvent {{ createdAt actor {{ login }} {_REVIEWER} }}
            ... on PullRequestReview {{ submittedAt state author {{ login }} }}
            ... on PullRequestCommit {{ commit {{
              oid messageHeadline committedDate
              author {{ user {{ login }} name }}
              statusCheckRollup {{ state }}
              checkSuites(first: 10) {{ nodes {{ status updatedAt }} }}
            }} }}
            ... on MergedEvent {{ createdAt actor {{ login }} }}
            ... on ClosedEvent {{ createdAt actor {{ login }} }}
            ... on ReopenedEvent {{ createdAt actor {{ login }} }}
            ... on BaseRefChangedEvent {{ createdAt previousRefName currentRefName }}
          }}
        }}
      }}
    }}
  }}
}}
"""

# What a PR holds for its author to read (see ``review_comments``), by number:
# for a PR whose branch is no longer tracked, so it is not found by branch.
COMMENTS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      title url author { login }
      reviewThreads(first: 100) { nodes { isResolved comments(first: 1) { nodes { author { __typename login } body url } } } }
      reviews(last: 100) { nodes { state submittedAt body url author { __typename login } } }
    }
  }
}
"""

#: (repo ``owner/name``, PR number) -> the GraphQL response (``{"data": ...}``).
CommentsRunner = Callable[[str, int], Awaitable[dict]]

#: (branch, repo checkout) -> the GraphQL response (``{"data": ...}``).
GraphqlRunner = Callable[[str, Path], Awaitable[dict]]


@dataclass(frozen=True)
class PrSnapshot:
    """Everything one lookup learned. ``facts`` is ``None`` without a PR."""

    status: BranchStatus
    facts: PrFacts | None
    #: Where the branch's conflict comes from, when it has one (set by the
    #: caller that reads local git; ``fetch_snapshot`` itself leaves it unset).
    conflict: ConflictCommit | None = None


NO_SNAPSHOT = PrSnapshot(status=NO_PR, facts=None)


def graphql_runner(
    requests: GithubRequests, slug_of: Callable[[Path], Awaitable[str | None]]
) -> GraphqlRunner:
    """The PR lookup over ``requests``: the repository is the checkout's
    GitHub remote (``slug_of`` gives its ``owner/name``)."""

    async def run(branch: str, root: Path) -> dict:
        slug = await slug_of(root)
        if slug is None:
            raise RuntimeError(f"{root} has no GitHub remote")
        owner, repo = slug.split("/", 1)
        return await requests.graphql(
            PR_QUERY,
            {"owner": owner, "repo": repo, "branch": branch},
            caller="status",
        )

    return run


def comments_runner(requests: GithubRequests) -> CommentsRunner:
    """The lookup of a PR's comments by number over ``requests``."""

    async def run(slug: str, number: int) -> dict:
        owner, repo = slug.split("/", 1)
        return await requests.graphql(
            COMMENTS_QUERY,
            {"owner": owner, "repo": repo, "number": number},
            caller="landed_comments",
        )

    return run


@dataclass(frozen=True)
class PrComments:
    """A PR's title, link and the comments it holds for its author."""

    title: str
    url: str
    comments: tuple[ReviewComment, ...]


def parse_comments(payload: dict) -> PrComments:
    """Parse a ``COMMENTS_QUERY`` response."""
    node = payload["data"]["repository"]["pullRequest"]
    return PrComments(
        title=node["title"],
        url=node["url"],
        comments=review_comments(node, _review_submissions(node["reviews"]["nodes"])),
    )


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _parse_optional_time(value: str | None) -> datetime | None:
    return _parse_time(value) if value else None


def _login(node: dict | None) -> str:
    return (node or {}).get("login") or ""


def _reviewer(node: dict | None) -> str:
    node = node or {}
    return node.get("login") or node.get("name") or ""


def checks_completed_at(commit: dict) -> datetime | None:
    """When all of a commit's check suites had completed (their latest
    ``updatedAt``), or ``None`` when there are none or one is still running."""
    suites = (commit.get("checkSuites") or {}).get("nodes") or []
    if not suites or any(suite["status"] != "COMPLETED" for suite in suites):
        return None
    return max(_parse_time(suite["updatedAt"]) for suite in suites)


def _rollup_state(commit: dict | None) -> str | None:
    rollup = (commit or {}).get("statusCheckRollup")
    return rollup["state"] if rollup else None


_REVIEW_DETAIL = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "requested changes",
    "COMMENTED": "commented",
    "DISMISSED": "review dismissed",
}


def _item(node: dict) -> TimelineItem | None:
    kind = node["__typename"]
    if kind == "ReadyForReviewEvent":
        return TimelineItem(
            _parse_time(node["createdAt"]),
            pr_activity.READY_FOR_REVIEW,
            _login(node["actor"]),
            "marked ready for review",
        )
    if kind == "ConvertToDraftEvent":
        return TimelineItem(
            _parse_time(node["createdAt"]),
            pr_activity.CONVERTED_TO_DRAFT,
            _login(node["actor"]),
            "converted to draft",
        )
    if kind in ("ReviewRequestedEvent", "ReviewRequestRemovedEvent"):
        who = _reviewer(node.get("requestedReviewer"))
        requested = kind == "ReviewRequestedEvent"
        return TimelineItem(
            _parse_time(node["createdAt"]),
            pr_activity.REVIEW_REQUESTED
            if requested
            else pr_activity.REVIEW_REQUEST_REMOVED,
            _login(node["actor"]),
            f"requested review from {who}"
            if requested
            else f"removed review request for {who}",
            subject=who,
        )
    if kind == "PullRequestReview":
        time = _parse_optional_time(node.get("submittedAt"))
        if time is None:  # a pending (unsubmitted) review
            return None
        reviewer = _login(node["author"])
        return TimelineItem(
            time,
            pr_activity.REVIEW,
            reviewer,
            _REVIEW_DETAIL.get(node["state"], node["state"].lower()),
            subject=reviewer,
        )
    if kind == "PullRequestCommit":
        commit = node["commit"]
        author = commit.get("author") or {}
        return TimelineItem(
            _parse_time(commit["committedDate"]),
            pr_activity.COMMIT,
            _login(author.get("user")) or author.get("name") or "",
            f"{commit['oid'][:7]} {commit['messageHeadline']}",
            oid=commit["oid"],
            ci=_rollup_state(commit),
            ci_done=checks_completed_at(commit),
        )
    if kind == "MergedEvent":
        return TimelineItem(
            _parse_time(node["createdAt"]),
            pr_activity.MERGED,
            _login(node["actor"]),
            "merged",
        )
    if kind == "ClosedEvent":
        return TimelineItem(
            _parse_time(node["createdAt"]),
            pr_activity.CLOSED,
            _login(node["actor"]),
            "closed",
        )
    if kind == "ReopenedEvent":
        return TimelineItem(
            _parse_time(node["createdAt"]),
            pr_activity.REOPENED,
            _login(node["actor"]),
            "reopened",
        )
    return None


def current_contexts(contexts: list[dict]) -> list[dict]:
    """The contexts that count: GitHub keeps every workflow run's check runs on
    a commit, so a rerun (or a second trigger) leaves the earlier run's failed
    or cancelled ones beside the newer run's, which supersede them. The PR page
    shows only a workflow's newest run, so only its check runs count; a check
    run with no workflow counts once, the newest by name. Status contexts are
    already one per context."""
    newest_run: dict[str, tuple[str, int]] = {}
    for context in contexts:
        run = (context.get("checkSuite") or {}).get("workflowRun")
        if run:
            workflow = run["workflow"]["name"]
            key = (run["createdAt"], run["databaseId"])
            newest_run[workflow] = max(newest_run.get(workflow, key), key)
    kept = []
    newest_standalone: dict[str, dict] = {}
    for context in contexts:
        run = (context.get("checkSuite") or {}).get("workflowRun")
        if run:
            key = (run["createdAt"], run["databaseId"])
            if key == newest_run[run["workflow"]["name"]]:
                kept.append(context)
        elif context.get("name"):
            earlier = newest_standalone.get(context["name"])
            if earlier is None or (context.get("startedAt") or "") >= (
                earlier.get("startedAt") or ""
            ):
                newest_standalone[context["name"]] = context
        else:
            kept.append(context)
    return kept + list(newest_standalone.values())


def _check_entries(node: dict) -> list[dict]:
    """The head commit's current check contexts, shaped like `gh pr view`'s
    ``statusCheckRollup`` entries (which is what ``parse_status`` reads)."""
    commits = node["head"]["nodes"]
    if not commits:
        return []
    rollup = commits[0]["commit"]["statusCheckRollup"]
    if not rollup:
        return []
    return [
        {
            "conclusion": context.get("conclusion"),
            "status": context.get("status"),
            "state": context.get("state"),
        }
        for context in current_contexts(rollup["contexts"]["nodes"])
    ]


def _required_contexts(node: dict) -> set[str]:
    """The check names the base branch requires, from its branch protection rule
    and from its rulesets."""
    base = node.get("baseRef") or {}
    protection = base.get("branchProtectionRule") or {}
    required = {
        check["context"] for check in protection.get("requiredStatusChecks") or []
    }
    for rule in (base.get("rules") or {}).get("nodes") or []:
        parameters = rule.get("parameters") or {}
        required |= {
            check["context"] for check in parameters.get("requiredStatusChecks") or []
        }
    return required


def _head_ci_gap(node: dict) -> CiState | None:
    """What a head commit whose checks all passed (or that has none) hides: a
    workflow run waiting for approval (a check suite concluding
    ``ACTION_REQUIRED``) or a required check that never reported. GitHub blocks
    the merge on both, and the rollup is green. With the required checks known,
    a run awaiting approval only counts while one of them is still missing (an
    optional workflow does not hold the merge). ``None`` for a PR that is not
    open."""
    commits = node["head"]["nodes"]
    if node["state"] != "OPEN" or not commits:
        return None
    commit = commits[0]["commit"]
    rollup = commit["statusCheckRollup"]
    contexts: dict = rollup["contexts"] if rollup else {"totalCount": 0, "nodes": []}
    if contexts.get("totalCount", 0) > _CONTEXTS:
        return None
    reported = {
        context.get("name") or context.get("context") for context in contexts["nodes"]
    }
    missing = _required_contexts(node) - reported
    suites = (commit.get("checkSuites") or {}).get("nodes") or []
    awaiting_approval = any(
        suite["conclusion"] == "ACTION_REQUIRED" for suite in suites
    )
    if awaiting_approval and (missing or not _required_contexts(node)):
        return CiState.WAITING_FOR_APPROVAL
    if missing:
        return CiState.NOT_RUN
    return None


def timeline_items(nodes: list[dict]) -> tuple[TimelineItem, ...]:
    """A PR's ``timelineItems`` nodes as ``TimelineItem``s in time order
    (entries of kinds the UI does not use are skipped)."""
    parsed = [item for item in (_item(entry) for entry in nodes) if item is not None]
    # Merging a PR also records a ClosedEvent at the same instant: that is not
    # a PR closed without merging, so it is not a second ending.
    merged_at = {item.time for item in parsed if item.kind == pr_activity.MERGED}
    return tuple(
        sorted(
            (
                item
                for item in parsed
                if not (item.kind == pr_activity.CLOSED and item.time in merged_at)
            ),
            key=lambda item: item.time,
        )
    )


def _review_decision(node: dict) -> str:
    """GitHub's ``reviewDecision``, which it leaves empty for a repo that does
    not require reviews even once someone approved: then it is worked out the
    way GitHub does for a required one, from each person's latest approval or
    change request (a later plain comment does not undo either; bots do not
    count). Changes requested by people who have all been asked to review again
    no longer count: the PR waits for them."""
    latest: dict[str, str] = {}
    for review in node["reviews"]["nodes"]:
        author = review.get("author") or {}
        login = _login(author)
        if not login or author.get("__typename") == "Bot" or is_bot(login):
            continue
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[login] = review["state"]
    if node["reviewDecision"] == "CHANGES_REQUESTED":
        # GitHub keeps this until the reviewer reviews again, even once they
        # were asked to: then the PR waits for that review.
        asked = {
            _reviewer(request["requestedReviewer"])
            for request in node["reviewRequests"]["nodes"]
        }
        requesters = {
            login for login, state in latest.items() if state == "CHANGES_REQUESTED"
        }
        if requesters and requesters <= asked:
            return ""
    if node["reviewDecision"]:
        return node["reviewDecision"]
    if "CHANGES_REQUESTED" in latest.values():
        return "CHANGES_REQUESTED"
    return "APPROVED" if "APPROVED" in latest.values() else ""


def _review_submissions(nodes: list[dict]) -> tuple[ReviewSubmission, ...]:
    """Human review bodies to display; these are not unresolved threads."""
    submissions = []
    for node in nodes:
        submitted_at = _parse_optional_time(node.get("submittedAt"))
        author_node = node.get("author") or {}
        author = _login(author_node)
        body = node.get("body") or ""
        if (
            submitted_at is None
            or not author
            or not body.strip()
            or author_node.get("__typename") == "Bot"
            or is_bot(author)
            or is_ai_comment(body)
        ):
            continue
        submissions.append(
            ReviewSubmission(
                submitted_at=submitted_at,
                author=author,
                body=body,
                url=node["url"],
            )
        )
    return tuple(sorted(submissions, key=lambda submission: submission.submitted_at))


_EMOJI_SHORTCODE = re.compile(r":\w+:")


def review_comments(
    node: dict,
    submissions: tuple[ReviewSubmission, ...],
    ai_comments: frozenset[CommentKey] = frozenset(),
) -> tuple[ReviewComment, ...]:
    """What the UI treats as comments on a PR, for the user to read before a
    merged PR is forgotten: the human review bodies it already shows
    (``submissions``, see ``_review_submissions``) and the first comment of each
    unresolved review thread a person started (the threads ``open_comments``
    counts, less the bots'). Conversation comments are not among them. A review
    body with no letter or digit once emoji shortcodes (``:shipit:``) are removed
    (an emoji, ``.``) says nothing to read, so it is not one."""
    found = [
        ReviewComment(kind="review", author=s.author, body=s.body, url=s.url)
        for s in submissions
        if any(c.isalnum() for c in _EMOJI_SHORTCODE.sub("", s.body))
    ]
    for thread in node["reviewThreads"]["nodes"]:
        if (
            thread["isResolved"]
            or not thread["comments"]["nodes"]
            or thread_started_by_bot(thread, ai_comments)
        ):
            continue
        first = thread["comments"]["nodes"][0]
        found.append(
            ReviewComment(
                kind="thread",
                author=_login(first["author"]),
                body=first["body"],
                url=first["url"],
            )
        )
    return tuple(found)


def parse_snapshot(
    payload: dict, ai_comments: frozenset[CommentKey] = frozenset()
) -> PrSnapshot:
    """Parse a ``PR_QUERY`` response. Threads whose first comment is one of
    ``ai_comments`` count as started by a bot."""
    nodes = payload["data"]["repository"]["pullRequests"]["nodes"]
    if not nodes:
        return NO_SNAPSHOT
    node = nodes[0]
    reviewers = tuple(
        _reviewer(request["requestedReviewer"])
        for request in node["reviewRequests"]["nodes"]
    )
    status = parse_status(
        {
            "state": node["state"],
            "isDraft": node["isDraft"],
            "reviewDecision": _review_decision(node),
            "reviewRequests": list(reviewers),
            "statusCheckRollup": _check_entries(node),
            "url": node["url"],
            "mergeable": node["mergeable"],
        },
        open_comments=count_unresolved_nodes(node["reviewThreads"]["nodes"]),
        bot_comments=count_unresolved_bot_nodes(
            node["reviewThreads"]["nodes"], ai_comments
        ),
        replied_at=replied_at(node["reviewThreads"]["nodes"], _login(node["author"])),
    )
    ci_gap = _head_ci_gap(node)
    if ci_gap is not None and status.ci in (CiState.SUCCESS, CiState.NONE):
        status = replace(status, ci=ci_gap)
    else:
        ci_gap = None
    items = timeline_items(node["timelineItems"]["nodes"])
    submissions = _review_submissions(node["reviews"]["nodes"])
    facts = PrFacts(
        number=node["number"],
        title=node["title"],
        author=_login(node["author"]),
        base_ref=node["baseRefName"],
        head_oid=node["headRefOid"],
        state=node["state"],
        is_draft=node["isDraft"],
        created_at=_parse_time(node["createdAt"]),
        merged_at=_parse_optional_time(node["mergedAt"]),
        closed_at=_parse_optional_time(node["closedAt"]),
        requested_reviewers=reviewers,
        additions=node["additions"],
        deletions=node["deletions"],
        review_submissions=submissions,
        review_comments=review_comments(node, submissions, ai_comments),
        commit_rollups=tuple(
            (entry["commit"]["oid"], _rollup_state(entry["commit"]))
            for entry in node["recent"]["nodes"]
        ),
        items=items,
        head_ci_gap=ci_gap,
        base_changes=tuple(
            sorted(
                (
                    _parse_time(entry["createdAt"]),
                    entry["previousRefName"],
                    entry["currentRefName"],
                )
                for entry in node["timelineItems"]["nodes"]
                if entry["__typename"] == "BaseRefChangedEvent"
            )
        ),
    )
    return PrSnapshot(status=status, facts=facts)


def _mergeable_unknown(payload: dict) -> bool:
    nodes = payload["data"]["repository"]["pullRequests"]["nodes"]
    return (
        bool(nodes)
        and nodes[0]["state"] == "OPEN"
        and nodes[0]["mergeable"] == "UNKNOWN"
    )


async def fetch_snapshot(
    branch: str,
    root: Path,
    *,
    graphql: GraphqlRunner,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    authors: CommentAuthors | None = None,
) -> PrSnapshot:
    """One snapshot of ``branch``'s PR. GitHub reports ``mergeable: UNKNOWN``
    for a few seconds after the base or head moves, so that case is retried
    (rarely: it is the only time this costs more than one call). With
    ``authors``, the threads whose comments it has labelled AI-written count as
    bots', and the unlabelled ones are sent to it to be judged in the
    background (the snapshot does not wait)."""
    payload = await graphql(branch, root)
    for _ in range(MERGEABLE_RETRIES):
        if not _mergeable_unknown(payload):
            break
        await sleep(MERGEABLE_RETRY_DELAY_SECONDS)
        payload = await graphql(branch, root)
    nodes = payload["data"]["repository"]["pullRequests"]["nodes"]
    if authors is None or not nodes:
        return parse_snapshot(payload)
    ai_comments = await authors.ai_comments(
        comments_to_judge(nodes[0]), owner=(branch, root)
    )
    return parse_snapshot(payload, ai_comments)

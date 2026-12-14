"""The Review view's drafts and submitting a review from it.

``ReviewDrafts`` keeps the draft comments (see ``review_comments``): it checks a
new one against the file's text on its side and marks the ones whose lines have
moved as outdated.

``ReviewSubmitter`` turns the drafts and a summary into a verdict, in the
background (see ``docs/async-ui.md``; the outcome is a ``review_submit``
event):

* a branch with an open PR gets one GitHub review (``POST
  /repos/{slug}/pulls/{number}/reviews``) with the summary as its body and the
  drafts as its inline comments; the comments GitHub cannot place (on a whole
  file, or outdated) are written into the body;
* a branch with no PR that awaits its personal review (``personal_review``) is
  approved, or has changes requested, through the personal review: the summary
  and the drafts become the note of the decision.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from toolbelt.diff_review.revisions import RevisionError, RevisionPair
from toolbelt.logger import logger
from toolbelt.ui import api_models as api
from toolbelt.ui.github_requests import GithubRequests
from toolbelt.ui.personal_review import (
    CHANGES_REQUESTED,
    BranchKey,
    PersonalReview,
    ReviewRefused,
)
from toolbelt.ui.review_comments import CommentSide, DraftComment, DraftCommentStore

#: GitHub's name of each verdict.
_GITHUB_EVENT = {
    "approve": "APPROVE",
    "request_changes": "REQUEST_CHANGES",
    "comment": "COMMENT",
}


@dataclass(frozen=True)
class PrTarget:
    """The branch has an open PR: the review is posted on it."""

    slug: str
    number: int
    url: str
    kind: Literal["pr"] = "pr"


@dataclass(frozen=True)
class PersonalTarget:
    """The branch has no PR and awaits its personal review."""

    kind: Literal["personal"] = "personal"


@dataclass(frozen=True)
class NoTarget:
    """Nowhere to submit a review: drafts are kept."""

    reason: str
    kind: Literal["none"] = "none"


type ReviewTarget = PrTarget | PersonalTarget | NoTarget


def _lines_of(text: str, start: int, end: int) -> str:
    return "\n".join(text.split("\n")[start - 1 : end])


def location(comment: DraftComment) -> str:
    """Where a comment is, as a reader of the review's text wants it."""
    match comment.side:
        case "file":
            return f"{comment.path} (file)"
        case "old" | "new":
            lines = (
                str(comment.start_line)
                if comment.start_line == comment.end_line
                else f"{comment.start_line}-{comment.end_line}"
            )
            where = f"{comment.path}:{lines}"
            return f"{where} (old side)" if comment.side == "old" else where
        case _:
            raise ValueError(comment.side)


def compose_note(summary: str, comments: list[DraftComment]) -> str:
    """The summary, then each comment with where it is."""
    parts = [summary.strip()] if summary.strip() else []
    parts.extend(f"{location(c)}: {c.body.strip()}" for c in comments)
    return "\n\n".join(parts)


class ReviewDrafts:
    """The draft comments of the Review view."""

    def __init__(self, open_store: Callable[[], DraftCommentStore]) -> None:
        self._open_store = open_store

    def add(
        self,
        pair: RevisionPair,
        *,
        repo_id: int,
        branch: str,
        old_commit: str,
        new_commit: str,
        path: str,
        old_path: str | None,
        side: CommentSide,
        start_line: int,
        end_line: int,
        body: str,
    ) -> DraftComment:
        """Records a draft, refusing one with no body or whose lines the file
        does not have on that side. Runs git, so not on the event loop."""
        if not body.strip():
            raise ReviewRefused("A comment needs some text.")
        commit_id = ""
        line_text = ""
        match side:
            case "file":
                start_line = end_line = 0
            case "old" | "new":
                commit_id = old_commit if side == "old" else new_commit
                shown = path if side == "new" else old_path or path
                try:
                    text = pair.text_at(commit_id, shown)
                except RevisionError as error:
                    raise ReviewRefused(f"{shown} has no {side} side.") from error
                if not 1 <= start_line <= end_line <= len(text.split("\n")):
                    raise ReviewRefused(
                        f"{shown} has no lines {start_line}-{end_line}."
                    )
                line_text = _lines_of(text, start_line, end_line)
            case _:
                raise ValueError(side)
        store = self._open_store()
        try:
            return store.add(
                repo_id=repo_id,
                head=branch,
                path=path,
                old_path=old_path,
                side=side,
                start_line=start_line,
                end_line=end_line,
                commit_id=commit_id,
                line_text=line_text,
                body=body.strip(),
            )
        finally:
            store.close()

    def edit(self, comment_id: int, body: str) -> DraftComment:
        if not body.strip():
            raise ReviewRefused("A comment needs some text.")
        store = self._open_store()
        try:
            found = store.edit(comment_id, body.strip())
        finally:
            store.close()
        if found is None:
            raise ReviewRefused("That comment is gone.")
        return found

    def delete(self, comment_id: int) -> None:
        store = self._open_store()
        try:
            store.delete(comment_id)
        finally:
            store.close()

    def of_branch(self, repo_id: int, branch: str) -> list[DraftComment]:
        store = self._open_store()
        try:
            return store.for_head(repo_id, branch)
        finally:
            store.close()

    def clear(self, comments: list[DraftComment]) -> None:
        store = self._open_store()
        try:
            store.delete_all([c.id for c in comments])
        finally:
            store.close()

    def outdated(
        self,
        pair: RevisionPair,
        comments: list[DraftComment],
        *,
        old_commit: str,
        new_commit: str,
    ) -> dict[int, bool]:
        """Whether each comment's lines are gone from where it was written:
        its side's commit moved on, and the file's text at those line numbers
        is not the text it was written on. Runs git, so not on the event
        loop."""
        found: dict[int, bool] = {}
        for comment in comments:
            if comment.side == "file":
                found[comment.id] = False
                continue
            current = old_commit if comment.side == "old" else new_commit
            if comment.commit_id == current:
                found[comment.id] = False
                continue
            shown = (
                comment.path
                if comment.side == "new"
                else comment.old_path or comment.path
            )
            try:
                text = pair.text_at(current, shown)
            except RevisionError:
                found[comment.id] = True
                continue
            found[comment.id] = (
                _lines_of(text, comment.start_line, comment.end_line)
                != comment.line_text
            )
        return found


class GithubReviews:
    """Reads and posts pull request reviews through the shared GitHub client."""

    def __init__(self, requests: GithubRequests) -> None:
        self._requests = requests

    async def post(
        self,
        target: PrTarget,
        *,
        commit_id: str,
        verdict: api.ReviewVerdict,
        summary: str,
        comments: list[DraftComment],
        outdated: dict[int, bool],
    ) -> str:
        """Posts one review and returns its URL. The comments on lines go
        inline; the others (on a file, outdated) are written into the body."""
        inline = [
            c for c in comments if c.side != "file" and not outdated.get(c.id, False)
        ]
        elsewhere = [c for c in comments if c not in inline]
        payload: dict[str, object] = {
            "commit_id": commit_id,
            "event": _GITHUB_EVENT[verdict],
            "body": compose_note(summary, elsewhere),
            "comments": [self._inline(c) for c in inline],
        }
        answer = await self._requests.post_json(
            f"repos/{target.slug}/pulls/{target.number}/reviews",
            payload,
            caller="review",
        )
        return str(answer.get("html_url") or target.url)

    @staticmethod
    def _inline(comment: DraftComment) -> dict[str, object]:
        side = "LEFT" if comment.side == "old" else "RIGHT"
        found: dict[str, object] = {
            "path": comment.path,
            "body": comment.body,
            "line": comment.end_line,
            "side": side,
        }
        if comment.start_line != comment.end_line:
            found["start_line"] = comment.start_line
            found["start_side"] = side
        return found

    async def threads(self, target: PrTarget) -> list[api.ReviewThread]:
        owner, _, name = target.slug.partition("/")
        answer = await self._requests.graphql(
            _THREADS_QUERY,
            {"owner": owner, "name": name, "number": target.number},
            caller="review",
        )
        pull = answer["data"]["repository"]["pullRequest"]
        return [
            api.ReviewThread(
                path=node["path"],
                line=node["line"] if node["line"] is not None else node["originalLine"],
                side="old" if node["diffSide"] == "LEFT" else "new",
                resolved=node["isResolved"],
                outdated=node["isOutdated"],
                comments=[
                    api.ReviewThreadComment(
                        author=(c["author"] or {}).get("login", "ghost"),
                        body=c["body"],
                    )
                    for c in node["comments"]["nodes"]
                ],
            )
            for node in pull["reviewThreads"]["nodes"]
        ]


_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100) {
        nodes {
          isResolved
          isOutdated
          path
          line
          originalLine
          diffSide
          comments(first: 30) { nodes { author { login } body } }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Submission:
    """A review the page asked for, checked and ready to send."""

    key: BranchKey
    target: PrTarget | PersonalTarget
    verdict: api.ReviewVerdict
    summary: str
    #: The commits the page showed (the review is for these).
    old_commit: str
    new_commit: str
    pair: RevisionPair
    #: The file in view (a personal review's fallback for changes requested).
    path: str | None
    comments: list[DraftComment]


class ReviewSubmitter:
    """Submits reviews in the background and says what became of each."""

    def __init__(
        self,
        *,
        drafts: ReviewDrafts,
        reviews: GithubReviews,
        personal: PersonalReview,
        publish: Callable[[dict], None],
    ) -> None:
        """``publish`` sends a ``review_submit`` event's fields to the page."""
        self._drafts = drafts
        self._reviews = reviews
        self._personal = personal
        self._publish = publish
        #: The branches whose review is being sent, and the verdict.
        self.submitting: dict[BranchKey, api.ReviewVerdict] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(
        self,
        *,
        key: BranchKey,
        target: ReviewTarget,
        request: api.ReviewSubmitRequest,
        pair: RevisionPair,
    ) -> None:
        """Checks what is cheap to check and starts sending the review; raises
        ``ReviewRefused`` (shown as is) when it cannot."""
        if key in self.submitting:
            raise ReviewRefused("A review is already being submitted.")
        match target:
            case NoTarget(reason=reason):
                raise ReviewRefused(reason)
            case PersonalTarget() if request.verdict == "comment":
                raise ReviewRefused(
                    "A branch with no PR has nowhere to post a comment: approve it or "
                    "request changes."
                )
            case PrTarget() | PersonalTarget():
                pass
            case _:
                raise ValueError(target)
        comments = await asyncio.to_thread(self._drafts.of_branch, *key)
        if request.verdict != "approve" and not (request.summary.strip() or comments):
            raise ReviewRefused("Write a summary or add a comment first.")
        old_commit, new_commit = request.base, request.head
        self.submitting[key] = request.verdict
        self._publish_state(key)
        task = asyncio.create_task(
            self._run(
                Submission(
                    key=key,
                    target=target,
                    verdict=request.verdict,
                    summary=request.summary,
                    old_commit=old_commit,
                    new_commit=new_commit,
                    pair=pair,
                    path=request.path,
                    comments=comments,
                )
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _publish_state(self, key: BranchKey) -> None:
        """Tells every page a review of the branch began."""
        self._publish(
            {
                "repo_id": key[0],
                "head": key[1],
                "state": "started",
                "reason": None,
                "url": None,
            }
        )

    async def _run(self, sub: Submission) -> None:
        state: Literal["done", "failed"] = "done"
        reason: str | None = None
        url: str | None = None
        try:
            match sub.target:
                case PrTarget():
                    url = await self._post_to_pr(sub, sub.target)
                case PersonalTarget():
                    await self._personal_verdict(sub)
                case _:
                    raise ValueError(sub.target)
            await asyncio.to_thread(self._drafts.clear, sub.comments)
        except Exception as error:  # noqa: BLE001 - shown on the review panel
            logger.exception("submitting the review of %s failed", sub.key[1])
            state, reason = "failed", str(error) or type(error).__name__
        finally:
            self.submitting.pop(sub.key, None)
        self._publish(
            {
                "repo_id": sub.key[0],
                "head": sub.key[1],
                "state": state,
                "reason": reason,
                "url": url,
            }
        )

    async def _post_to_pr(self, sub: Submission, target: PrTarget) -> str:
        outdated = await asyncio.to_thread(
            self._drafts.outdated,
            sub.pair,
            sub.comments,
            old_commit=sub.old_commit,
            new_commit=sub.new_commit,
        )
        return await self._reviews.post(
            target,
            commit_id=sub.new_commit,
            verdict=sub.verdict,
            summary=sub.summary,
            comments=sub.comments,
            outdated=outdated,
        )

    async def _personal_verdict(self, sub: Submission) -> None:
        key = sub.key
        diffs = {
            d.path: d.diff_hash
            for d in await asyncio.to_thread(self._personal.diffs, key)
        }
        match sub.verdict:
            case "approve":
                note = compose_note(sub.summary, sub.comments)
                complete = await asyncio.to_thread(
                    self._personal.approve_all, key, diffs, note
                )
                self._personal.finish(key, complete, False)
            case "request_changes":
                for path, note in self._file_notes(sub, diffs).items():
                    await asyncio.to_thread(
                        self._personal.decide,
                        key,
                        path,
                        diffs[path],
                        CHANGES_REQUESTED,
                        note,
                    )
                self._personal.finish(key, False, False)
            case "comment":
                raise ReviewRefused(
                    "A branch with no PR has nowhere to post a comment."
                )
            case _:
                raise ValueError(sub.verdict)

    @staticmethod
    def _file_notes(sub: Submission, diffs: dict[str, str]) -> dict[str, str]:
        """The note of the request for changes to each file: the summary and the
        file's comments. The files with comments, or the file in view when none
        has one."""
        by_path: dict[str, list[DraftComment]] = {}
        for comment in sub.comments:
            if comment.path in diffs:
                by_path.setdefault(comment.path, []).append(comment)
        if not by_path:
            if sub.path is None or sub.path not in diffs:
                raise ReviewRefused(
                    "Comment on a file, or open one, to say which file needs changes."
                )
            return {sub.path: compose_note(sub.summary, [])}
        return {
            path: compose_note(sub.summary, comments)
            for path, comments in by_path.items()
        }

    async def idle(self) -> None:
        """Returns when no review is being sent."""
        while self._tasks:
            await asyncio.gather(*self._tasks)

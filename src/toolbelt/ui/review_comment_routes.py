"""The Review view's comments (each is sent to an agent, see ``review_ask``),
the PR's existing review threads, and submitting a review (see
``review_submit``)."""

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, HTTPException

from toolbelt.diff_review.revisions import RevisionError, RevisionPair
from toolbelt.ui import api_models as api
from toolbelt.ui.personal_review import ReviewRefused
from toolbelt.ui.review_ask import AskStatus, ReviewAsker
from toolbelt.ui.review_comments import SentComment
from toolbelt.ui.review_routes import revision_pair
from toolbelt.ui.review_submit import (
    GithubReviews,
    NoTarget,
    PrTarget,
    ReviewComments,
    ReviewSubmitter,
    ReviewTarget,
)


def _wire(comment: SentComment, outdated: bool, status: AskStatus) -> api.ReviewComment:
    return api.ReviewComment(
        id=comment.id,
        path=comment.path,
        old_path=comment.old_path,
        side=comment.side,
        start_line=comment.start_line,
        end_line=comment.end_line,
        body=comment.body,
        state=status.state,
        reply=status.reply,
        error=status.error,
        run_id=comment.run_id,
        outdated=outdated,
    )


def review_comment_router(
    *,
    comments_of: ReviewComments,
    asker: ReviewAsker,
    reviews: GithubReviews,
    submitter: ReviewSubmitter,
    target_of: Callable[[int, str], Awaitable[ReviewTarget]],
    pr_of: Callable[[int, str], Awaitable[PrTarget | None]],
) -> APIRouter:
    router = APIRouter(prefix="/api/review")

    def pair_of(repo: int, base: str, head: str) -> RevisionPair:
        return revision_pair(repo, base, head)

    async def listing(
        repo: int, branch: str, base: str, head: str
    ) -> api.ReviewCommentList:
        pair = await asyncio.to_thread(pair_of, repo, base, head)
        found = await asyncio.to_thread(comments_of.of_branch, repo, branch)
        try:
            outdated = await asyncio.to_thread(
                comments_of.outdated, pair, found, old_commit=base, new_commit=head
            )
        except RevisionError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        statuses = await asyncio.to_thread(lambda: [asker.status(c) for c in found])
        target = await target_of(repo, branch)
        return api.ReviewCommentList(
            comments=[
                _wire(c, outdated[c.id], status)
                for c, status in zip(found, statuses, strict=True)
            ],
            target=target.kind,
            submitting=submitter.submitting.get((repo, branch)),
            reason=target.reason if isinstance(target, NoTarget) else None,
        )

    @router.get("/comments", response_model=api.ReviewCommentList)
    async def comments(
        repo: int, branch: str, base: str, head: str
    ) -> api.ReviewCommentList:
        """The branch's comments, each with where it is on its way to an
        agent's answer, and where its review can go. ``base`` and ``head`` are
        the commits the files list resolved to."""
        return await listing(repo, branch, base, head)

    @router.post("/comments", status_code=202, response_model=api.ReviewComment)
    async def add_comment(body: api.ReviewCommentCreate) -> api.ReviewComment:
        """Record a comment and send it to the branch's agent in the
        background: it reads ``sending`` and ``review_comment`` events follow it
        to its answer."""
        pair = await asyncio.to_thread(pair_of, body.repo, body.base, body.head)
        try:
            added = await asyncio.to_thread(
                comments_of.add,
                pair,
                repo_id=body.repo,
                branch=body.branch,
                old_commit=body.base,
                new_commit=body.head,
                path=body.path,
                old_path=body.old_path,
                side=body.side,
                start_line=body.start_line,
                end_line=body.end_line,
                body=body.body,
            )
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        asker.ask(added)
        return _wire(added, False, AskStatus("sending"))

    @router.post("/comments/{comment_id}/send", status_code=202)
    async def send_comment_again(comment_id: int) -> dict[str, bool]:
        """Send a comment that failed again, in the background."""
        try:
            failed = await asyncio.to_thread(comments_of.get, comment_id)
            if (await asyncio.to_thread(asker.status, failed)).state != "failed":
                raise ReviewRefused("Only a comment that failed can be sent again.")
            await asyncio.to_thread(comments_of.mark, comment_id, "sending")
            asker.ask(await asyncio.to_thread(comments_of.get, comment_id))
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"sending": True}

    @router.delete("/comments/{comment_id}", status_code=204)
    async def delete_comment(comment_id: int) -> None:
        await asyncio.to_thread(comments_of.delete, comment_id)

    @router.get("/threads", response_model=api.ReviewThreads)
    async def threads(repo: int, branch: str) -> api.ReviewThreads:
        """The review threads already on the branch's PR (none without one)."""
        target = await pr_of(repo, branch)
        if target is None:
            return api.ReviewThreads(threads=[])
        try:
            return api.ReviewThreads(threads=await reviews.threads(target))
        except Exception as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    @router.post("/submit", status_code=202)
    async def submit(body: api.ReviewSubmitRequest) -> dict[str, bool]:
        """Submit the branch's review (the comments and the summary) with a
        verdict, in the background: ``review_submit`` events say how it went."""
        target = await target_of(body.repo, body.branch)
        try:
            await submitter.start(
                key=(body.repo, body.branch),
                target=target,
                request=body,
            )
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"submitting": True}

    return router

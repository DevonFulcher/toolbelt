"""The Review view's draft comments, the PR's existing review threads, and
submitting a review (see ``review_submit``)."""

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, HTTPException

from toolbelt.diff_review.revisions import RevisionError, RevisionPair
from toolbelt.ui import api_models as api
from toolbelt.ui.personal_review import ReviewRefused
from toolbelt.ui.review_comments import DraftComment
from toolbelt.ui.review_routes import revision_pair
from toolbelt.ui.review_submit import (
    GithubReviews,
    NoTarget,
    PrTarget,
    ReviewDrafts,
    ReviewSubmitter,
    ReviewTarget,
)


def _wire(comment: DraftComment, outdated: bool) -> api.ReviewComment:
    return api.ReviewComment(
        id=comment.id,
        path=comment.path,
        old_path=comment.old_path,
        side=comment.side,
        start_line=comment.start_line,
        end_line=comment.end_line,
        body=comment.body,
        outdated=outdated,
    )


def review_comment_router(
    *,
    drafts: ReviewDrafts,
    reviews: GithubReviews,
    submitter: ReviewSubmitter,
    target_of: Callable[[int, str], Awaitable[ReviewTarget]],
) -> APIRouter:
    router = APIRouter(prefix="/api/review")

    def pair_of(repo: int, base: str, head: str) -> RevisionPair:
        return revision_pair(repo, base, head)

    async def listing(repo: int, branch: str, base: str, head: str) -> api.ReviewDrafts:
        pair = await asyncio.to_thread(pair_of, repo, base, head)
        comments = await asyncio.to_thread(drafts.of_branch, repo, branch)
        try:
            outdated = await asyncio.to_thread(
                drafts.outdated, pair, comments, old_commit=base, new_commit=head
            )
        except RevisionError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        target = await target_of(repo, branch)
        return api.ReviewDrafts(
            comments=[_wire(c, outdated[c.id]) for c in comments],
            target=target.kind,
            pr_url=target.url if isinstance(target, PrTarget) else None,
            submitting=submitter.submitting.get((repo, branch)),
            reason=target.reason if isinstance(target, NoTarget) else None,
        )

    @router.get("/comments", response_model=api.ReviewDrafts)
    async def comments(
        repo: int, branch: str, base: str, head: str
    ) -> api.ReviewDrafts:
        """The branch's draft comments and where its review can go. ``base``
        and ``head`` are the commits the files list resolved to."""
        return await listing(repo, branch, base, head)

    @router.post("/comments", response_model=api.ReviewComment)
    async def add_comment(body: api.ReviewCommentCreate) -> api.ReviewComment:
        pair = await asyncio.to_thread(pair_of, body.repo, body.base, body.head)
        try:
            added = await asyncio.to_thread(
                drafts.add,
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
        return _wire(added, False)

    @router.patch("/comments/{comment_id}", response_model=api.ReviewComment)
    async def edit_comment(
        comment_id: int, body: api.ReviewCommentEdit
    ) -> api.ReviewComment:
        try:
            edited = await asyncio.to_thread(drafts.edit, comment_id, body.body)
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return _wire(edited, False)

    @router.delete("/comments/{comment_id}", status_code=204)
    async def delete_comment(comment_id: int) -> None:
        await asyncio.to_thread(drafts.delete, comment_id)

    @router.get("/threads", response_model=api.ReviewThreads)
    async def threads(repo: int, branch: str) -> api.ReviewThreads:
        """The review threads already on the branch's PR (none without one)."""
        target = await target_of(repo, branch)
        if not isinstance(target, PrTarget):
            return api.ReviewThreads(threads=[])
        try:
            return api.ReviewThreads(threads=await reviews.threads(target))
        except Exception as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    @router.post("/submit", status_code=202)
    async def submit(body: api.ReviewSubmitRequest) -> dict[str, bool]:
        """Submit the branch's review (the drafts and the summary) with a
        verdict, in the background: ``review_submit`` events say how it went."""
        pair = await asyncio.to_thread(pair_of, body.repo, body.base, body.head)
        target = await target_of(body.repo, body.branch)
        try:
            await submitter.start(
                key=(body.repo, body.branch),
                target=target,
                request=body,
                pair=pair,
            )
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"submitting": True}

    return router

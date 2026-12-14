"""The Review view's Viewed marks (see ``review_viewed``): read a repo's marks,
tick or untick a file, and take in the marks a browser kept before they lived
on the server."""

import asyncio
from collections.abc import Callable

from fastapi import APIRouter, HTTPException

from toolbelt.diff_review.revisions import RevisionError, RevisionPair
from toolbelt.ui import api_models as api
from toolbelt.ui.review_routes import revision_pair
from toolbelt.ui.review_viewed import ViewedMarks, ViewedStore


def review_viewed_router(
    *,
    open_store: Callable[[], ViewedStore],
    changed: Callable[[int, str], None],
) -> APIRouter:
    """``changed(repo_id, head)`` tells open pages and the Branches tab that a
    branch's marks moved."""
    router = APIRouter(prefix="/api/review/viewed")

    def read(repo: int, base: str, head: str) -> api.ReviewViewedState:
        store = open_store()
        try:
            if store.needs_adoption(repo, head):
                pair: RevisionPair = revision_pair(repo, base, head)
                store.adopt_legacy(repo, head, pair.changed_files())
            return api.ReviewViewedState(
                marks=dict(store.marks(repo, head).marks),
                viewed_at=store.viewed_at(repo, head),
            )
        finally:
            store.close()

    def write(body: api.ReviewViewedSet) -> None:
        mark = ViewedMarks.mark_for(body.file, viewed=body.viewed)
        store = open_store()
        try:
            store.set(
                body.repo,
                body.head,
                body.file.path,
                mark,
                body.commit if body.viewed else None,
            )
        finally:
            store.close()

    def write_all(body: api.ReviewViewedSetAll) -> None:
        store = open_store()
        try:
            store.set_unviewed_files(body.repo, body.head, body.files, body.commit)
        finally:
            store.close()

    def take(body: api.ReviewViewedImport) -> None:
        store = open_store()
        try:
            store.import_marks(body.repo, body.marks, body.viewed_at)
        finally:
            store.close()

    @router.get("", response_model=api.ReviewViewedState)
    async def marks(repo: int, base: str, head: str) -> api.ReviewViewedState:
        """The branch's marks. ``base`` and ``head`` are the names the Review
        view shows (the head is the branch the marks belong to)."""
        try:
            return await asyncio.to_thread(read, repo, base, head)
        except RevisionError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @router.put("", status_code=204)
    async def set_viewed(body: api.ReviewViewedSet) -> None:
        await asyncio.to_thread(write, body)
        changed(body.repo, body.head)

    @router.put("/all", status_code=204)
    async def set_all_viewed(body: api.ReviewViewedSetAll) -> None:
        """Mark every file of the review Viewed (the ones already viewed stay as they are)."""
        await asyncio.to_thread(write_all, body)
        changed(body.repo, body.head)

    @router.post("/import", status_code=204)
    async def import_marks(body: api.ReviewViewedImport) -> None:
        await asyncio.to_thread(take, body)

    return router

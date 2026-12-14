"""The Review view's Viewed marks (see ``review_viewed``): read a repo's marks,
tick or untick a file, and take in the marks a browser kept before they lived
on the server."""

import asyncio
from collections.abc import Callable

from fastapi import APIRouter

from toolbelt.ui import api_models as api
from toolbelt.ui.review_viewed import ViewedMarks, ViewedStore


def review_viewed_router(
    *,
    open_store: Callable[[], ViewedStore],
    changed: Callable[[int], None],
) -> APIRouter:
    """``changed(repo_id)`` tells open pages and the Branches tab that a
    repo's marks moved."""
    router = APIRouter(prefix="/api/review/viewed")

    def read(repo: int) -> api.ReviewViewedState:
        store = open_store()
        try:
            return api.ReviewViewedState(
                marks=dict(store.marks(repo).marks), viewed_at=store.viewed_at(repo)
            )
        finally:
            store.close()

    def write(body: api.ReviewViewedSet) -> None:
        mark = ViewedMarks.mark_for(body.file, viewed=body.viewed)
        store = open_store()
        try:
            store.set(
                body.repo, body.file.path, mark, body.commit if body.viewed else None
            )
        finally:
            store.close()

    def take(body: api.ReviewViewedImport) -> None:
        store = open_store()
        try:
            store.import_marks(body.repo, body.marks, body.viewed_at)
        finally:
            store.close()

    @router.get("", response_model=api.ReviewViewedState)
    async def marks(repo: int) -> api.ReviewViewedState:
        return await asyncio.to_thread(read, repo)

    @router.put("", status_code=204)
    async def set_viewed(body: api.ReviewViewedSet) -> None:
        await asyncio.to_thread(write, body)
        changed(body.repo)

    @router.post("/import", status_code=204)
    async def import_marks(body: api.ReviewViewedImport) -> None:
        await asyncio.to_thread(take, body)
        changed(body.repo)

    return router

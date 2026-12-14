"""Park a branch and take it back (see ``docs/parking.md``). Quick writes: a
park is one row, so the routes answer when it is stored and the card changes
through the live stream (``ParkingFeed.reload`` tells the app which branches
changed)."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException

from toolbelt.git.stack.store import StackStore
from toolbelt.ui import api_models as api
from toolbelt.ui.snapshot import park_info


def parking_router(
    *,
    open_store: Callable[[], StackStore],
    branch_ref: Callable[[str], tuple[int, str]],
    pr_number: Callable[[int, str], int | None],
    reload: Callable[[], object],
    wall_clock: Callable[[], datetime],
) -> APIRouter:
    router = APIRouter(prefix="/api")

    def park(body: api.ParkRequest) -> api.ParkInfo:
        repo_id, name = branch_ref(body.id)
        until_at: datetime | None = None
        target: tuple[str | None, int | None, str | None, int | None] = (
            None,
            None,
            None,
            None,
        )
        now = wall_clock()
        store = open_store()
        try:
            if body.until == "time":
                if body.at is None:
                    raise HTTPException(status_code=422, detail="Choose a time.")
                until_at = datetime.fromisoformat(body.at)
                if until_at.tzinfo is None:
                    until_at = until_at.replace(tzinfo=UTC)
                if until_at <= now:
                    raise HTTPException(
                        status_code=422, detail="That time has already passed."
                    )
            else:
                if body.target is None:
                    raise HTTPException(status_code=422, detail="Choose a branch.")
                target_repo, target_name = branch_ref(body.target)
                if (target_repo, target_name) == (repo_id, name):
                    raise HTTPException(
                        status_code=422, detail="A branch cannot wait for itself."
                    )
                task_id = next(
                    (
                        fact.task_id
                        for fact in store.tracked_branch_facts()
                        if (fact.repo_id, fact.name) == (target_repo, target_name)
                    ),
                    None,
                )
                if task_id is None:
                    raise HTTPException(status_code=404, detail="no such branch")
                number = pr_number(target_repo, target_name)
                if body.until == "pr_merged" and number is None:
                    raise HTTPException(
                        status_code=422, detail=f"{target_name} has no PR yet."
                    )
                target = (task_id, target_repo, target_name, number)
            started = store.start_park(
                repo_id=repo_id,
                branch=name,
                until_kind=body.until,
                until_at=until_at,
                target_task_id=target[0],
                target_repo_id=target[1],
                target_branch=target[2],
                target_pr_number=target[3],
                note=body.note,
                at=now,
            )
        finally:
            store.close()
        if started is None:
            raise HTTPException(status_code=404, detail="no such branch")
        reload()
        return park_info(started)

    def unpark(body: api.UnparkRequest) -> None:
        repo_id, name = branch_ref(body.id)
        store = open_store()
        try:
            found = store.active_park(repo_id, name)
            if found is None:
                raise HTTPException(status_code=409, detail="It is not parked.")
            store.end_park(found.id, "unparked", wall_clock())
        finally:
            store.close()
        reload()

    @router.post("/park", response_model=api.ParkInfo)
    async def park_branch(body: api.ParkRequest) -> api.ParkInfo:
        return await asyncio.to_thread(park, body)

    @router.post("/unpark", status_code=204)
    async def unpark_branch(body: api.UnparkRequest) -> None:
        await asyncio.to_thread(unpark, body)

    return router

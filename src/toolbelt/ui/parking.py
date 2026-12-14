"""Keeps the active parks current (see ``docs/parking.md``).

``ParkingFeed`` runs whenever ``tt ui`` does, browser or not, like
``ClaimsFeed``: a tick reads the active parks (one small query) and asks
``parking.model.end_reason`` about each with the ``world`` the app builds from
what it already holds in memory (the status lookups, the tracker's last
answers, the pending decisions). A park that is over is ended in the stack
database and ``on_change`` is called with its branch, which re-derives the
card. ``reload`` does the same at once after the user parks or unparks.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime

from toolbelt.git.stack.status import BranchStatus, PrState
from toolbelt.git.stack.store import StackStore
from toolbelt.parking.model import DONE_TASK_STATUSES, Park, ParkWorld, end_reason

PARKING_TICK_SECONDS = 1.0

type BranchKey = tuple[int, str]


class ParkingFeed:
    def __init__(
        self,
        *,
        open_store: Callable[[], StackStore],
        world: Callable[[StackStore, Park, datetime], ParkWorld],
        on_change: Callable[[set[BranchKey]], None],
        wall_clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tick: float = PARKING_TICK_SECONDS,
    ) -> None:
        self._open_store = open_store
        self._world = world
        self._on_change = on_change
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._tick = tick
        self._active: dict[BranchKey, Park] = {}

    def get(self, repo_id: int, branch: str) -> Park | None:
        """The branch's active park."""
        return self._active.get((repo_id, branch))

    def reload(self) -> set[BranchKey]:
        """Reads the active parks, ends the ones that are over and returns the
        branches whose park changed (started, ended or replaced), after having
        told ``on_change`` about them."""
        now = self._wall_clock()
        store = self._open_store()
        try:
            for park in store.active_parks():
                reason = end_reason(park, self._world(store, park, now))
                if reason is not None:
                    store.end_park(park.id, reason, now)
            found = {(park.repo_id, park.branch): park for park in store.active_parks()}
        finally:
            store.close()
        changed = {
            key
            for key in found.keys() | self._active.keys()
            if found.get(key) != self._active.get(key)
        }
        self._active = found
        if changed:
            self._on_change(changed)
        return changed

    async def run(self) -> None:
        while True:
            await asyncio.to_thread(self.reload)
            await self._sleep(self._tick)


def park_world(
    *,
    status: Callable[[int, str], BranchStatus | None],
    task_status: Callable[[int, str], str | None],
    deciding: Callable[[int, str], bool],
) -> Callable[[StackStore, Park, datetime], ParkWorld]:
    """The ``world`` of a ``ParkingFeed`` from what the app holds in memory:
    ``status`` the branch's last PR lookup, ``task_status`` its tracker's last
    status text, ``deciding`` whether an agent has a question for the user.

    A branch that is no longer tracked is done (its park ends) when it is the
    parked one; as the awaited one it counts as merged only when it was removed
    as the cleanup after its PR merged."""

    def world(store: StackStore, park: Park, now: datetime) -> ParkWorld:
        tracked = {fact.task_id: fact for fact in store.tracked_branch_facts()}
        own = status(park.repo_id, park.branch)
        own_done = park.task_id not in tracked or (
            own is not None and own.pr in (PrState.MERGED, PrState.CLOSED)
        )
        merged = done = False
        if park.target_task_id is not None:
            target = tracked.get(park.target_task_id)
            if target is None:
                merged = done = store.task_state(park.target_task_id)[1]
            else:
                found = status(target.repo_id, target.name)
                merged = found is not None and found.pr is PrState.MERGED
                tracker = (task_status(target.repo_id, target.name) or "").lower()
                done = (
                    merged
                    or (found is not None and found.pr is PrState.CLOSED)
                    or tracker in DONE_TASK_STATUSES
                )
        return ParkWorld(
            now=now,
            own_done=own_done,
            deciding=deciding(park.repo_id, park.branch),
            target_merged=merged,
            target_done=done,
        )

    return world

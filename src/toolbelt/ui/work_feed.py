"""Keeps the Tasks tab current: publishes a ``work`` event, with every work
item, whenever the items or the claims naming them change.

``tt work`` writes ``work.db`` and the claim files from other processes, so
the feed re-reads both every tick (a small database and a directory listing;
like ``ClaimsFeed`` it runs whether or not a browser is connected, and a page
that reconnects learns it missed an event from the hub's version). The first
tick only takes the baseline: a page reads ``GET /api/work`` itself."""

import asyncio
import threading
from collections.abc import Awaitable, Callable

from toolbelt.ui.live_status import DEFAULT_TICK_SECONDS, EventHub
from toolbelt.work_items.board import WorkBoard
from toolbelt.work_items.wire import WorkItem


class WorkFeed:
    def __init__(
        self,
        *,
        board: WorkBoard,
        hub: EventHub,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tick: float = DEFAULT_TICK_SECONDS,
    ) -> None:
        self._board = board
        self._hub = hub
        self._sleep = sleep
        self._tick = tick
        self._last: list[WorkItem] | None = None
        # The feed's own loop and the endpoints that just wrote both poll.
        self._lock = threading.Lock()

    def poll(self) -> bool:
        """Reads the items; publishes ``work`` when they differ from the last
        read. Returns whether it published."""
        with self._lock:
            items = self._board.items()
            previous, self._last = self._last, items
            if previous is None or previous == items:
                return False
            self._hub.publish(
                "work", {"items": [item.model_dump(mode="json") for item in items]}
            )
            return True

    async def run(self) -> None:
        while True:
            await asyncio.to_thread(self.poll)
            await self._sleep(self._tick)

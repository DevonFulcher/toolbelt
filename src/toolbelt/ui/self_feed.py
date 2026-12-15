"""Starts the self-review agent once every 24 hours, and says what it is doing.

Every tick it decides whether a review is due (``self_wait``, after the agents'
shared blockers: the switches, the spend limits, sign-in and the screen) and
starts one when it is. The time of the last review is the start of the last
``reflect`` run on record, so it survives restarts; a failed run counts too, so
a failure is not retried on every tick. ``run_now`` is the button: it ignores
the cadence, the agents' switch and the screen, like the other runs started by
hand.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from toolbelt.autonomous_agents.actor import RETRYABLE_STATES
from toolbelt.autonomous_agents.eligibility import MANUAL_IGNORES, Reason
from toolbelt.autonomous_agents.reflector import REFLECT, WINDOW, ReflectRunner
from toolbelt.git.stack.store import AgentRun, StackStore
from toolbelt.logger import logger
from toolbelt.ui import api_models as api

DEFAULT_TICK_SECONDS = 60.0
#: A review runs at most this often.
CADENCE = WINDOW


@dataclass(frozen=True)
class SelfWait:
    text: str
    #: When the wait ends by itself (``None``: when something else changes).
    until: datetime | None = None


def self_wait(
    *, now: datetime, running: bool, last_run: AgentRun | None
) -> SelfWait | None:
    """Why a review does not start now (``None``: it starts)."""
    if running:
        return SelfWait("Reviewing the last 24 hours of sessions…")
    if last_run is None:
        return None
    due = last_run.started_at + CADENCE
    if now >= due:
        return None
    if last_run.state == "failed" or last_run.state == "timed_out":
        return SelfWait("The last review failed. Trying again at the next one.", due)
    return SelfWait("The next review is due.", due)


class SelfFeed:
    def __init__(
        self,
        *,
        runner: ReflectRunner,
        db_path: Callable[[], Path],
        blockers: Callable[[], list[Reason]],
        launching: Callable[[], bool],
        wall_clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tick: float = DEFAULT_TICK_SECONDS,
    ) -> None:
        self._runner = runner
        self._db_path = db_path
        self._blockers = blockers
        self._launching = launching
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._tick = tick

    def _last_run(self) -> AgentRun | None:
        store = StackStore(self._db_path())
        try:
            return next((r for r in store.agent_runs() if r.trigger == REFLECT), None)
        finally:
            store.close()

    async def step(self) -> None:
        """Start the review when it is due and the agents may run."""
        if self._blockers() or not self._launching():
            return
        last = await asyncio.to_thread(self._last_run)
        wait = self_wait(
            now=self._wall_clock(),
            running=self._runner.running is not None,
            last_run=last,
        )
        if wait is None:
            await self._runner.start()

    def refusal(self) -> str | None:
        """Why ``run_now`` may not start a run (``None``: it may)."""
        if self._runner.running is not None:
            return "A review is running already."
        blocker = next(
            (b for b in self._blockers() if b.code not in MANUAL_IGNORES), None
        )
        return blocker.text if blocker else None

    async def run_now(self) -> str:
        return await self._runner.start()

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except Exception:  # noqa: BLE001 - one bad tick must not end the feed
                logger.exception("the self-review feed failed")
            await self._sleep(self._tick)


def _act(run: AgentRun) -> api.SelfAct:
    return api.SelfAct(
        run_id=run.run_id,
        state=run.state,  # type: ignore[arg-type]
        summary=run.summary,
        error=run.error,
        started_at=run.started_at.isoformat(),
        ended_at=run.ended_at.isoformat() if run.ended_at else None,
        can_retry=run.state in RETRYABLE_STATES,
    )


def build_self_review(
    *,
    db_path: Callable[[], Path],
    running: bool,
    blockers: list[Reason],
    launching: bool,
    now: datetime,
) -> api.SelfReview:
    store = StackStore(db_path())
    try:
        findings = store.findings()
        acts = store.finding_act_runs()
        last = next((r for r in store.agent_runs() if r.trigger == REFLECT), None)
    finally:
        store.close()
    wait = self_wait(now=now, running=running, last_run=last)
    if running:
        status = "Reviewing the last 24 hours of sessions…"
    elif blockers:
        status = blockers[0].text
    elif not launching:
        status = "Agents are not set to start runs: no review will start."
    elif wait is None:
        status = "A review is due and starts shortly."
    else:
        status = wait.text
    next_at = last.started_at + CADENCE if last else None
    return api.SelfReview(
        findings=[
            api.SelfFinding(
                id=f.id,
                created_at=f.created_at,
                period=f.content.period,
                worked_well=list(f.content.worked_well),
                did_not_work=list(f.content.did_not_work),
                recommendation=f.content.recommendation,
                run_id=f.run_id,
                model=f.model,
                act=_act(acts[f.id]) if f.id in acts else None,
            )
            for f in findings
        ],
        status=status,
        running=running,
        last_run_at=last.started_at.isoformat() if last else None,
        last_run_state=last.state if last else None,  # type: ignore[arg-type]
        last_run_error=last.error if last else None,
        last_run_id=last.run_id if last else None,
        next_run_at=next_at.isoformat() if next_at else None,
        cadence_hours=int(CADENCE / timedelta(hours=1)),
    )

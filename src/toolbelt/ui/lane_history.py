"""Turns each lane's history (``timeline_lanes.py``) into the wire's
``TimelineLane`` rows of a card's timeline.

``build_lanes`` asks every lane for what ``tt ui`` recorded in the stack
database (observed conflict and CI changes, agent runs, claim spans, Slack
posts, the merge queue, decisions and the task tracker moves). ``with_pr_lanes``
adds what GitHub's timeline of a task's PR gives the PR, Review and CI lanes,
which needs nothing recorded and so covers old tasks too.

Every kind a lane item gets comes from its lane's ``covers`` (or the lane's own
vocabulary), so a status value without a timeline kind is a ``KeyError``
there, not a missing item.
"""

from collections.abc import Callable, Sequence
from datetime import datetime

from toolbelt.git.stack.store import StackStore
from toolbelt.ui import api_models as api
from toolbelt.ui.timeline_lanes import (
    LANE_LIST,
    HistoryContext,
    LaneRows,
    PrHistory,
    recorded_history,
)

type TaskId = str


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def to_wire(lane: str, rows: LaneRows) -> api.TimelineLane | None:
    """A lane's rows as the wire's lane, ``None`` when it has nothing to draw."""
    if not rows.events and not rows.phases:
        return None
    return api.TimelineLane(
        lane=lane,  # type: ignore[arg-type]
        events=[
            api.LaneEvent.model_validate(
                {"t": _iso(event.at), "kind": event.kind, "detail": event.detail}
            )
            for event in sorted(rows.events, key=lambda event: event.at)
        ],
        phases=[
            api.LanePhase.model_validate(
                {
                    "start": _iso(phase.start),
                    "end": _iso(phase.end) if phase.end else None,
                    "kind": phase.kind,
                    "detail": phase.detail,
                    "state": phase.state,
                }
            )
            for phase in sorted(rows.phases, key=lambda phase: phase.start)
        ],
    )


def build_lanes(
    store: StackStore,
    now: datetime,
    repo_slug: Callable[[int], str | None] = lambda repo_id: None,
) -> dict[TaskId, list[api.TimelineLane]]:
    """Every task's (tracked, and archived: the aggregate view reads them
    too) recorded lanes that have something to draw, in the catalog's lane
    order, by task id (a branch name is reused, a task id is not).
    ``repo_slug`` is a repo's ``owner/name`` (what Slack posts are keyed by). A
    span still open when its task was archived ends at the archiving."""
    ctx = HistoryContext.load(store, now, repo_slug)
    recorded = recorded_history(ctx)
    lanes: dict[TaskId, list[api.TimelineLane]] = {}
    for facts in ctx.tasks:
        task_lanes = []
        for lane in LANE_LIST:
            rows = recorded[lane.id].by_task.get(facts.task_id)
            wire = to_wire(lane.id, rows) if rows is not None else None
            if wire is not None:
                task_lanes.append(wire)
        lanes[facts.task_id] = task_lanes
    return lanes


def with_pr_lanes(
    lanes: Sequence[api.TimelineLane], pr: PrHistory
) -> list[api.TimelineLane]:
    """``lanes`` with the lanes GitHub's timeline of the task's PR gives
    (PR, Review, CI) in their places: a lane given by GitHub replaces what was
    recorded for it (for CI, what `tt ui` saw), and a task whose PR is not
    known keeps what was recorded."""
    recorded = {lane.lane: lane for lane in lanes}
    merged: list[api.TimelineLane] = []
    for lane in LANE_LIST:
        found = to_wire(lane.id, lane.pr_history(pr))
        if found is None:
            found = recorded.get(lane.id)  # type: ignore[call-overload]
        if found is not None:
            merged.append(found)
    return merged

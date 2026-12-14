"""What a park is and the rule for when it ends.

``end_reason`` is the whole rule, a pure function of the park and a
``ParkWorld``. The parks themselves are rows of the stack database
(``StackStore.start_park`` and friends) and ``ui.parking.ParkingFeed`` is what
asks ``end_reason`` every tick.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

#: What a park waits for: a time, another branch's PR to merge (``pr_merged``,
#: no longer offered by the UI but still stored and honoured), or another
#: branch to be merged (``task_done``, the kind the UI offers: its PR merged or
#: closed, its tracker status done, or the branch removed after its PR merged).
#: The kind names are stored in the stack database and sent over the API, so
#: ``task_done`` keeps its name.
type ParkUntil = Literal["time", "pr_merged", "task_done"]
UNTIL_KINDS: tuple[ParkUntil, ...] = ("time", "pr_merged", "task_done")

#: Why a park ended. ``unparked``: by the user (or replaced by a new park);
#: ``time``, ``pr_merged``, ``task_done``: its condition was met; ``deciding``:
#: an agent asked the user something, which breaks through a park; ``done``: the
#: parked branch's own PR merged or closed.
type ParkEnd = Literal["unparked", "time", "pr_merged", "task_done", "deciding", "done"]
END_REASONS: tuple[ParkEnd, ...] = (
    "unparked",
    "time",
    "pr_merged",
    "task_done",
    "deciding",
    "done",
)

#: Tracker statuses (lower case) that count as a branch being done.
DONE_TASK_STATUSES = frozenset({"done", "closed", "resolved", "complete", "completed"})


@dataclass(frozen=True)
class Park:
    id: int
    repo_id: int
    branch: str
    #: The parked branch's task, by id (a branch name is reused, a task id is not).
    task_id: str
    until_kind: ParkUntil
    #: ``time``: when the park ends.
    until_at: datetime | None
    #: ``pr_merged`` / ``task_done``: the branch being waited for, by its task id, with its
    #: branch name and PR number as they were when the park began, for display.
    target_task_id: str | None
    target_repo_id: int | None
    target_branch: str | None
    target_pr_number: int | None
    note: str
    created_at: datetime
    ended_at: datetime | None = None
    ended_reason: ParkEnd | None = None


@dataclass(frozen=True)
class ParkWorld:
    """What ``end_reason`` reads besides the park itself."""

    now: datetime
    #: The parked branch's own PR is merged or closed.
    own_done: bool = False
    #: An agent asked the user something about the parked branch.
    deciding: bool = False
    #: The target branch's PR is merged.
    target_merged: bool = False
    #: The target branch is done (PR merged or closed, or tracker status done).
    target_done: bool = False


def end_reason(park: Park, world: ParkWorld) -> ParkEnd | None:
    """Why the park is over, or ``None`` while it holds.

    Two things end a park whatever it waits for: its branch being done (nothing
    is left to put off) and an agent asking the user something (it cannot go
    on until answered, and a parked card would hide the question). A failing
    check, a merge conflict or requested changes do not end it: the card shows
    them as a "needs you" chip while it stays parked."""
    if world.own_done:
        return "done"
    if world.deciding:
        return "deciding"
    if park.until_kind == "time":
        if park.until_at is not None and world.now >= park.until_at:
            return "time"
    elif park.until_kind == "pr_merged":
        if world.target_merged:
            return "pr_merged"
    elif world.target_done or world.target_merged:
        return "task_done"
    return None


def condition_text(park: Park) -> str:
    """What the park waits for, worded to follow "parked"."""
    if park.until_kind == "time" and park.until_at is not None:
        return f"until {park.until_at.astimezone():%a %d %b %H:%M}"
    return f"until {park.target_branch or 'another branch'} is merged"

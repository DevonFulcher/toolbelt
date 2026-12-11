"""The shapes a work item has in the store: plain frozen dataclasses, no
pydantic (``wire.py`` has the wire models)."""

import re
from dataclasses import dataclass
from typing import Literal, NewType

type WorkStatus = Literal["open", "closed"]
type WorkKind = Literal["task", "bug", "feature", "chore", "epic"]
type DependencyKind = Literal["blocks", "discovered_from", "related"]

WORK_KINDS: tuple[WorkKind, ...] = ("task", "bug", "feature", "chore", "epic")
DEPENDENCY_KINDS: tuple[DependencyKind, ...] = ("blocks", "discovered_from", "related")
DEFAULT_PRIORITY = 2

#: ``w-12``: the ``w-`` prefix and the autoincrement row id.
WorkItemId = NewType("WorkItemId", str)
ID_PREFIX = "w-"
_ID_PATTERN = re.compile(r"^w-([0-9]+)$")


class WorkItemError(Exception):
    """A request that cannot be done (unknown id, a cycle, a bad value). The
    message is for the person or agent who asked; callers print it."""


def parse_id(text: str) -> int:
    match = _ID_PATTERN.match(text.strip().casefold())
    if match is None:
        raise WorkItemError(f"{text!r} is not a work item id (expected w-<number>)")
    return int(match.group(1))


def format_id(row_id: int) -> WorkItemId:
    return WorkItemId(f"{ID_PREFIX}{row_id}")


def parse_priority(text: str) -> int:
    """``2`` or ``P2``."""
    digits = text.strip().upper().removeprefix("P")
    if digits not in {"0", "1", "2", "3", "4"}:
        raise WorkItemError(f"priority {text!r} is not 0-4 (or P0-P4; 0 is highest)")
    return int(digits)


@dataclass(frozen=True)
class Dependency:
    """The other end of an edge: ``id`` is the item on the far side."""

    id: WorkItemId
    kind: DependencyKind


@dataclass(frozen=True)
class WorkComment:
    id: int
    item_id: WorkItemId
    author: str
    body: str
    created_at: str


@dataclass(frozen=True)
class WorkItemRecord:
    id: WorkItemId
    title: str
    description: str
    notes: str
    status: WorkStatus
    priority: int
    kind: WorkKind
    parent_id: WorkItemId | None
    external_ref: str | None
    created_at: str
    updated_at: str
    closed_at: str | None
    close_reason: str | None
    created_by: str
    #: What this item depends on.
    depends_on: tuple[Dependency, ...]
    #: Items that depend on this one (the edges reversed).
    blocks: tuple[Dependency, ...]
    comment_count: int
    #: Open and every ``blocks`` dependency is closed.
    ready: bool
    #: Open with at least one open ``blocks`` dependency.
    blocked: bool


@dataclass(frozen=True)
class Change[T]:
    """A field an update sets (``value`` None clears it); a field left out of
    the update is not a ``Change`` at all."""

    value: T | None


@dataclass(frozen=True)
class ItemUpdate:
    title: str | None = None
    description: str | None = None
    notes: str | None = None
    priority: int | None = None
    kind: WorkKind | None = None
    parent_id: Change[WorkItemId] | None = None
    external_ref: Change[str] | None = None

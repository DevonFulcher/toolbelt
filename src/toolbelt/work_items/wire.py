"""The wire models of work items: what ``GET /api/work`` serves, ``tt work
--json`` prints and the ``work`` event carries. ``ui/api_models.py`` lists
them in the schema the web client's types are generated from."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from toolbelt.task_claims.claim_file import HolderKind, HolderState
from toolbelt.work_items.model import DependencyKind, WorkStatus


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WorkDependencyRef(WireModel):
    """The item on the far side of a dependency edge."""

    id: str
    kind: DependencyKind


class WorkClaim(WireModel):
    """A live holder whose claim names the item. Only holders of open items
    are sent."""

    holder: str
    kind: HolderKind
    state: HolderState
    #: A deeplink to the holder's session, when it has one.
    link: str | None


class WorkComment(WireModel):
    id: int
    item_id: str
    author: str
    body: str
    #: ISO time.
    created_at: str


class WorkChat(WireModel):
    """An agent chat started from the item (a Claude session in a worktree of
    one of the repos), as the Tasks card lists it. A chat is a session: its
    first run did the first message, each later message is another run."""

    #: The session's latest run: opening any run of a session opens the chat.
    run_id: str
    #: The latest run's state (see ``AgentRunState``): ``running`` while the
    #: agent works on the latest message.
    state: str
    #: When the chat was started.
    started_at: str
    repo: str
    #: The branch the chat works on (``None``: it is gone, or not tracked).
    branch: str | None
    #: Messages sent so far, the first included.
    messages: int


class WorkItem(WireModel):
    """An item of the Tasks tab. Times are ISO strings."""

    #: ``w-<number>``.
    id: str
    title: str
    description: str
    status: WorkStatus
    #: 0 (highest) to 4.
    priority: int
    parent_id: str | None
    created_at: str
    updated_at: str
    closed_at: str | None
    close_reason: str | None
    created_by: str
    #: What this item depends on.
    depends_on: list[WorkDependencyRef]
    #: What depends on this item (``depends_on`` reversed).
    blocks: list[WorkDependencyRef]
    comment_count: int
    #: Open, and every ``blocks`` dependency is closed.
    ready: bool
    #: Open, with at least one open ``blocks`` dependency.
    blocked: bool
    #: Live claims naming it: a non-empty list reads as in progress.
    claims: list[WorkClaim]
    #: Agent chats started from it, newest first (empty from ``tt work``,
    #: which does not read the stack database).
    chats: list[WorkChat]


class WorkItemDetail(WorkItem):
    comments: list[WorkComment]


class WorkList(WireModel):
    items: list[WorkItem]


class WorkEvent(WireModel):
    """The items or their claims changed: every item as it now stands."""

    type: Literal["work"]
    v: int
    items: list[WorkItem]


class WorkFailedEvent(WireModel):
    """A write to a work item the page asked for did not happen: ``item_id``
    is the item it concerned and ``reason`` says why."""

    type: Literal["work_failed"]
    v: int
    item_id: str
    reason: str

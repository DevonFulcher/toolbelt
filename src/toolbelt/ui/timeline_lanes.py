"""The lanes of a card: one row of its timeline and one slot of its card.

Every source of status a card knows about is a ``Lane``: the PR's own life,
review, CI, git conflicts, review threads, autonomous agent runs, claims, Slack
posts, the merge queue, decisions, personal review, the task tracker, other
tasks' conflicts and Next. A status is the *latest state of its lane*, so
the card draws one slot per lane (its label and its latest phase as a pill in
the lane's tone) and the timeline draws the same lane's history as a row under
the same label.

A lane has two operations, and both go through one table of kinds so the slot
and the newest entry of the row cannot disagree:

* ``current(inputs)``: the lane's latest phase for a live branch
  (``LaneState``), or ``None`` when it has nothing to say;
* ``history(ctx)`` (what ``tt ui`` recorded: the stack database) and
  ``pr_history(pr)`` (what GitHub's timeline of the PR says: complete for old
  tasks, nothing to record): the markers (``events``) and shaded spans
  (``phases``) it drew.

``resting`` holds the states drawn as nothing on the timeline ("No
conflict"): they are pills on the card and have no row.

``covers`` maps each status type the lane draws to the kinds that show each of
its values. Adding a status therefore has one place to go: a new value of a
covered type fails ``tests/test_timeline_lanes.py`` until it maps to a kind of
the lane, and a new status type in ``api_models`` fails it until a lane covers
it (or ``NOT_TIMELINE_STATUS`` says why it has no lane). The kinds below are
the wire's ``LaneEventKind`` / ``LanePhaseKind`` and the client's
``catalog.lane_events`` / ``catalog.lane_phases``, so the card and the key
(``Lane.legend``, which the catalog carries per lane) draw them without per-kind code.

Status types are named (they are ``type`` aliases in ``api_models``, which
builds its wire types from this module). Recorded history is read in
``lane_history.py``.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar, Literal

from toolbelt.autonomous_agents.limits import VALIDATE
from toolbelt.git.stack.status import BranchStatus, PrState
from toolbelt.git.stack.store import (
    AgentRun,
    RemovedBranch,
    SlackPostRow,
    StackStore,
    StatusTransition,
    TrackedBranchFacts,
)
from toolbelt.ui import next_action as na
from toolbelt.ui import pr_activity as act
from toolbelt.ui.claims_feed import SPAN_MAX_GAP, BranchHolder
from toolbelt.ui.pr_activity import PrFacts
from toolbelt.ui.pr_history import Flags, replay

type TaskId = str

# Colour tokens; the page's stylesheet maps each to a colour variable.
type Tone = Literal[
    "green", "red", "amber", "gray", "purple", "accent", "teal", "orange", "pink"
]
GREEN: Tone = "green"
RED: Tone = "red"
AMBER: Tone = "amber"
GRAY: Tone = "gray"
PURPLE: Tone = "purple"
ACCENT: Tone = "accent"
TEAL: Tone = "teal"
ORANGE: Tone = "orange"
PINK: Tone = "pink"


@dataclass(frozen=True)
class Marker:
    label: str
    glyph: str
    tone: Tone
    legend: str


@dataclass(frozen=True)
class Span:
    label: str
    tone: Tone
    legend: str


@dataclass(frozen=True)
class LegendEntry:
    """One line of a lane's key: a span kind with the colour its bar has."""

    kind: str
    label: str
    tone: Tone
    meaning: str
    #: ``False``: the state is a pill on the card and has no bar on the
    #: timeline (a ``resting`` state).
    drawn: bool


# ---- Next's vocabulary ---------------------------------------------------------

#: The Next kinds the "next" lane draws, in the order they stack (a task's
#: life, early to late). ``done`` and ``acknowledge`` are the end of a task,
#: not spans: they rest.
NEXT_LANE_KINDS: tuple[str, ...] = (
    na.OPEN_PR,
    na.REVIEW,
    na.PERSONAL_REVIEW,
    na.PUBLISH,
    na.PUBLISHING,
    na.REQUEST_REVIEW,
    na.POST_SLACK,
    na.BUMP_SLACK,
    na.WAIT_REVIEW,
    na.ADDRESS_REVIEW,
    na.RESOLVE_COMMENTS,
    na.AWAIT_REPLY,
    na.RESOLVE_CONFLICTS,
    na.WAIT_CI,
    na.FIX_CI,
    na.MERGE,
    na.BLOCKED,
    na.CLAIMED,
    na.AUTONOMOUS,
    na.DECIDING,
    na.PARKED,
)

_NEXT_SPANS: dict[str, Span] = {
    na.OPEN_PR: Span("Open PR", AMBER, "No PR yet: open one."),
    na.REVIEW: Span(
        "Review",
        ACCENT,
        "Not every file of the diff is acknowledged yet: finish the review before the "
        "PR is opened or published.",
    ),
    na.PERSONAL_REVIEW: Span(
        "Personal review",
        ACCENT,
        "A validate run reviewed the branch: read its diff, then approve it "
        "(which opens the PR) or request changes.",
    ),
    na.DONE: Span("Done", GRAY, "Merged or closed."),
    na.ACKNOWLEDGE: Span(
        "Acknowledge",
        AMBER,
        "Merged, but it received review comments: read them, then acknowledge.",
    ),
    na.RESOLVE_CONFLICTS: Span("Resolve conflicts", RED, "The PR has merge conflicts."),
    na.ADDRESS_REVIEW: Span("Address review", RED, "A reviewer requested changes."),
    na.RESOLVE_COMMENTS: Span(
        "Resolve comments", AMBER, "Unresolved review threads remain."
    ),
    na.AWAIT_REPLY: Span(
        "Waiting for replies",
        TEAL,
        "You replied to every unresolved review thread: nothing to do until a "
        "reviewer answers; it comes back to you as Resolve comments after 24 hours.",
    ),
    na.FIX_CI: Span("Fix / re-run CI", RED, "CI failed."),
    na.WAIT_CI: Span("Waiting on CI", ORANGE, "CI is running."),
    na.PUBLISH: Span(
        "Publish PR in GitHub",
        ACCENT,
        "A draft with no failing CI: mark it ready; running checks continue.",
    ),
    na.PUBLISHING: Span(
        "Publishing PR…",
        GRAY,
        "Being marked ready, or posted in Slack once ready, in the background; "
        "assumed to succeed, so nothing waits on you.",
    ),
    na.BLOCKED: Span(
        "Blocked on parent", TEAL, "Approved, but its parent PR is not merged yet."
    ),
    na.MERGE: Span("Merge", GREEN, "Approved and ready to merge."),
    na.WAIT_REVIEW: Span("Waiting for review", TEAL, "Waiting for a reviewer."),
    na.REQUEST_REVIEW: Span(
        "Request review", ACCENT, "Ready, but nobody was asked to review."
    ),
    na.POST_SLACK: Span(
        "Post in Slack",
        ACCENT,
        "Ready for review: post it in the review channel in Slack.",
    ),
    na.BUMP_SLACK: Span(
        "Bump in Slack",
        AMBER,
        "Posted in Slack over a working day ago (weekends do not count) and "
        "nobody has reviewed or commented: bump it.",
    ),
    na.CLAIMED: Span(
        "With an agent",
        PURPLE,
        "An agent session has claimed this task and is working on it (a claim "
        "file; the action it replaced is in the tooltip).",
    ),
    na.DECIDING: Span(
        "Deciding",
        AMBER,
        "An agent asked a question about this task and is waiting for the "
        "answer (the action it replaced is in the tooltip).",
    ),
    na.PARKED: Span(
        "Parked",
        GRAY,
        "Set aside until a time or another task's PR or completion: nobody's "
        "turn (the action it replaced is in the tooltip; see docs/parking.md).",
    ),
    na.AUTONOMOUS: Span(
        "Autonomous agent",
        PINK,
        "One of toolbelt's autonomous agents is working on this task (a claim "
        "file; the action it replaced is in the tooltip).",
    ),
}

assert set(_NEXT_SPANS) == set(na.KINDS), "a Next kind has no span"


def next_phase(kind: str) -> str:
    """The lane phase kind of a Next kind."""
    return f"next_{kind}"


# ---- Blockers' vocabulary ------------------------------------------------------

#: The span of each blocker. A blockers span takes the kind and so the tone of
#: the first blocker of its set in ``na.BLOCKER_ORDER``; the whole set is the
#: span's label on the card and its detail on the timeline ("Me + CI").
_BLOCKER_SPANS: dict[str, Span] = {
    na.BLOCKER_ME: Span(
        "Blocked on me",
        AMBER,
        "Something is yours to do: fix, resolve, publish, post, request review or merge.",
    ),
    na.BLOCKER_PARKED: Span(
        "Parked",
        GRAY,
        "The task is parked: what would wait on you is set aside until the park ends.",
    ),
    na.BLOCKER_AGENT: Span(
        "Blocked on an agent",
        PURPLE,
        "An agent session (or a person) has claimed the task and is working on it.",
    ),
    na.BLOCKER_AUTONOMOUS: Span(
        "Blocked on an autonomous agent",
        PINK,
        "One of toolbelt's autonomous agents holds the task.",
    ),
    na.BLOCKER_CI: Span("Blocked on CI", ORANGE, "CI is running."),
    na.BLOCKER_TEAMMATES: Span(
        "Blocked on teammates",
        TEAL,
        "A reviewer, a Slack post or a parent PR that is waiting on one has the ball.",
    ),
}

_BLOCKER_NAMES: dict[str, str] = {
    na.BLOCKER_ME: "Me",
    na.BLOCKER_PARKED: "Parked",
    na.BLOCKER_AGENT: "Agent",
    na.BLOCKER_AUTONOMOUS: "Autonomous",
    na.BLOCKER_CI: "CI",
    na.BLOCKER_TEAMMATES: "Teammates",
}

assert set(_BLOCKER_SPANS) == set(na.BLOCKER_ORDER), "a blocker has no span"


def blockers_phase(blocker: str) -> str:
    """The lane phase kind of a blocker."""
    return f"blockers_{blocker}"


def blockers_label(blockers: Sequence[str]) -> str:
    """A blocker set as text: "Me + CI"."""
    return " + ".join(_BLOCKER_NAMES[blocker] for blocker in blockers)


# ---- what a lane reads and returns ---------------------------------------------


@dataclass(frozen=True)
class LaneState:
    """A lane's latest phase. ``kind`` is a key of ``LANE_PHASES``; ``label``
    is the pill's text (the phase's own label unless the lane's value carries
    text: Next names the parent it is blocked on, Jira its status); ``detail``
    is what the tooltip adds."""

    lane: str
    kind: str
    label: str
    detail: str = ""


@dataclass(frozen=True)
class SlackFacts:
    """Where the PR stands in Slack; not given when Slack does not apply."""

    posted: bool
    #: Published without a Slack post: Slack does not apply to it.
    skipped: bool = False


@dataclass(frozen=True)
class MergeQueueFacts:
    queued: bool = False
    merging: bool = False


@dataclass(frozen=True)
class LaneInputs:
    """What the lanes' ``current`` read, as one live branch. Each lane answers
    only from the inputs it owns, and ``None`` when its input is not given
    (the status of a removed branch has no claim, for example)."""

    status: BranchStatus | None = None
    #: How many of the open review threads a bot started.
    bot_comments: int = 0
    action: na.NextAction | None = None
    #: What the branch is blocked on (``na.blockers``), in ``na.BLOCKER_ORDER``.
    blockers: tuple[str, ...] | None = None
    claim_holders: tuple[BranchHolder, ...] | None = None
    slack: SlackFacts | None = None
    merge_queue: MergeQueueFacts | None = None
    deciding: bool | None = None
    #: Whether the task is parked (``docs/parking.md``).
    parked: bool | None = None
    validated: bool | None = None
    #: The ``SiblingConflictState`` of each other open task that does not merge
    #: cleanly with this one (empty: all do); ``None``: not known.
    sibling_states: tuple[str, ...] | None = None
    #: Whether the autonomous agents have run on the task, and the state of the
    #: latest run.
    agent_known: bool = False
    agent_run_state: str | None = None
    #: The task tracker's own status text; ``None``: no task or not known.
    jira_status: str | None = None


NO_LANE_INPUTS = LaneInputs()


@dataclass(frozen=True)
class EventRow:
    at: datetime
    kind: str
    detail: str


@dataclass(frozen=True)
class PhaseRow:
    start: datetime
    #: ``None``: still going.
    end: datetime | None
    kind: str
    detail: str
    #: The lane's own sub-status of the span (a claim: its holder's state).
    state: str = ""


@dataclass
class LaneRows:
    """What one lane drew for one task."""

    events: list[EventRow] = field(default_factory=list)
    phases: list[PhaseRow] = field(default_factory=list)


class TaskRows:
    """What one lane drew, per task id."""

    def __init__(self) -> None:
        self.by_task: dict[TaskId, LaneRows] = {}

    def event(self, task: TaskId, at: datetime, kind: str, detail: str) -> None:
        self.by_task.setdefault(task, LaneRows()).events.append(
            EventRow(at, kind, detail)
        )

    def phase(
        self,
        task: TaskId,
        start: datetime,
        end: datetime | None,
        kind: str,
        detail: str,
        state: str = "",
    ) -> None:
        self.by_task.setdefault(task, LaneRows()).phases.append(
            PhaseRow(start, end, kind, detail, state)
        )


@dataclass(frozen=True)
class HistoryContext:
    """What the recorded history of every lane is read from: the stack
    database, read once for all the lanes."""

    store: StackStore
    now: datetime
    #: A repo's ``owner/name`` (what Slack posts are keyed by).
    repo_slug: Callable[[int], str | None]
    #: Every task, tracked and archived (the aggregate view reads both).
    tasks: Sequence[TrackedBranchFacts | RemovedBranch]
    runs: Sequence[AgentRun]
    transitions: Sequence[StatusTransition]

    @classmethod
    def load(
        cls,
        store: StackStore,
        now: datetime,
        repo_slug: Callable[[int], str | None],
    ) -> HistoryContext:
        return cls(
            store=store,
            now=now,
            repo_slug=repo_slug,
            tasks=[*store.tracked_branch_facts(), *store.removed_branches()],
            runs=store.agent_runs(),
            transitions=store.status_transitions(),
        )

    def end_of(self, task: TaskId, end: datetime | None) -> datetime | None:
        """``end``, or the archiving of the task when it is still open."""
        if end is not None:
            return end
        for facts in self.tasks:
            if isinstance(facts, RemovedBranch) and facts.task_id == task:
                return facts.removed_at
        return None


@dataclass(frozen=True)
class PrHistory:
    """What GitHub's timeline of a task's PR gives its lanes. ``facts`` is
    ``None`` for a task with no PR yet."""

    facts: PrFacts | None
    #: The PR's review state now, as ``ReviewState`` values (it decides
    #: whether an approval went stale on a later push).
    review_now: str
    #: When the task started (its branch was tracked); ``None``: not recorded.
    started: datetime | None
    #: When the task was archived; ``None``: still tracked.
    archived: datetime | None
    now: datetime

    @property
    def done_at(self) -> datetime | None:
        """When the PR was merged or closed."""
        if self.facts is None:
            return None
        if self.facts.state == "MERGED":
            return self.facts.merged_at
        if self.facts.state == "CLOSED":
            return self.facts.closed_at
        return None

    @property
    def end(self) -> datetime | None:
        """Where the task's open spans stop: the end of the PR, else the
        archiving, else (``None``) they go on."""
        return self.done_at or self.archived


# ---- the lane ------------------------------------------------------------------


def _runs_of(
    points: Sequence[tuple[datetime, Flags]],
    kind_of: Callable[[Flags], str | None],
    end: datetime | None,
) -> list[PhaseRow]:
    """The spans over which ``kind_of`` of the replayed flags stays the same
    (``None``: nothing drawn), the last one ending at ``end``."""
    rows: list[PhaseRow] = []
    began: datetime | None = None
    current: str | None = None
    for at, flags in points:
        kind = kind_of(flags)
        if kind == current:
            continue
        if current is not None and began is not None and at > began:
            rows.append(PhaseRow(began, at, current, ""))
        began, current = at, kind
    if current is not None and began is not None and (end is None or end > began):
        rows.append(PhaseRow(began, end, current, ""))
    return rows


@dataclass(frozen=True, kw_only=True)
class Lane(ABC):
    id: str
    label: str
    #: Markers the lane's history draws.
    events: Mapping[str, Marker] = field(default_factory=dict)
    #: Shaded spans the lane's history draws.
    phases: Mapping[str, Span] = field(default_factory=dict)
    #: Latest states drawn as nothing (they are pills on the card only).
    resting: Mapping[str, Span] = field(default_factory=dict)
    #: Each status type the lane draws, with the kinds that show each value
    #: (an empty tuple: shown by *not* drawing).
    covers: Mapping[str, Mapping[str, tuple[str, ...]]] = field(default_factory=dict)
    #: Status types with no kinds of their own: their value is the text in the
    #: tooltip of the items that carry it.
    detail_covers: tuple[str, ...] = ()
    #: Why the aggregate view does not draw a layer for this lane; ``None``:
    #: it does (see ``aggregate.py``).
    aggregate_skip: str | None = None

    #: Whether the lane has history (recorded or from GitHub). A lane without
    #: any is only its latest state.
    recorded: ClassVar[bool] = True

    #: How the lane's spans come about when they are not read from a record
    #: of its own (a derived lane); empty for a lane that records its history.
    derivation: ClassVar[str] = ""

    def legend(self) -> tuple[LegendEntry, ...]:
        """The lane's key: an entry for every span kind it can show, the bars
        its history draws and then the resting states that have none. The
        timeline's key is this, so it cannot list a kind the lane does not
        have or miss one it has."""
        drawn = (
            LegendEntry(k, s.label, s.tone, s.legend, True)
            for k, s in self.phases.items()
        )
        rest = (
            LegendEntry(k, s.label, s.tone, s.legend, False)
            for k, s in self.resting.items()
        )
        return (*drawn, *rest)

    @abstractmethod
    def current(self, inputs: LaneInputs) -> LaneState | None:
        """The lane's latest phase of a live branch, ``None`` for no slot."""

    def history(self, ctx: HistoryContext) -> TaskRows:
        """What ``tt ui`` recorded for every task."""
        return TaskRows()

    def pr_history(self, pr: PrHistory) -> LaneRows:
        """What GitHub's timeline of a task's PR says."""
        return LaneRows()

    def state(self, kind: str, label: str | None = None, detail: str = "") -> LaneState:
        span = self.phases.get(kind) or self.resting[kind]
        return LaneState(
            self.id, kind, label if label is not None else span.label, detail
        )


@dataclass(frozen=True, kw_only=True)
class NextLane(Lane):
    """Derived: Next is computed from the other lanes' states (``next_action``
    over the PR, claim, decision, Slack and personal review lanes), and its
    history is folded from theirs (``aggregate.task_segments``), so it records
    nothing."""

    recorded: ClassVar[bool] = False
    derivation: ClassVar[str] = (
        "Derived, not recorded: each span is the next action that the other "
        "lanes' states implied during that stretch."
    )

    def current(self, inputs: LaneInputs) -> LaneState | None:
        action = inputs.action
        if action is None:
            return None
        detail = f"would be: {action.would_be.label}" if action.would_be else ""
        if action.kind in (na.DONE, na.ACKNOWLEDGE):
            return self.state(f"next_{action.kind}", action.label, detail)
        return self.state(next_phase(action.kind), action.label, detail)


@dataclass(frozen=True, kw_only=True)
class BlockersLane(Lane):
    """Derived: the set of things the branch is blocked on (``na.blockers``),
    beside Next's single winner. Its history is folded from the other lanes'
    states in the same replay as Next's (``aggregate.task_moments``), one span
    per distinct set, so it records nothing."""

    recorded: ClassVar[bool] = False
    derivation: ClassVar[str] = (
        "Derived, not recorded: one span per distinct set of things the "
        "branch was blocked on, replayed from the other lanes' states."
    )

    def current(self, inputs: LaneInputs) -> LaneState | None:
        blockers = inputs.blockers
        if blockers is None:
            return None
        if not blockers:
            return self.state("blockers_none")
        return self.state(blockers_phase(blockers[0]), blockers_label(blockers))


@dataclass(frozen=True, kw_only=True)
class ObservedLane(Lane):
    """A lane of what the status refresher observes: ``observe`` reads the
    value of ``status_type`` from a lookup. The recorder stores each change of
    it (``dimension``) and ``history`` reads the changes back, each value
    lasting until the next one is recorded; ``current`` reads the same value,
    so both go through ``covers`` and ``resting_of``."""

    #: What ``status_transitions`` records this lane's value under.
    dimension: str
    #: The covered status type whose values the lane observes.
    status_type: str
    #: For each value drawn as nothing, the resting kind that shows it.
    resting_of: Mapping[str, str] = field(default_factory=dict)

    @abstractmethod
    def observe(self, status: BranchStatus) -> str:
        """The lane's value for a lookup."""

    def _value_state(self, value: str, detail: str = "") -> LaneState:
        kinds = self.covers[self.status_type][value]
        if kinds:
            return self.state(kinds[0], detail=detail)
        return self.state(self.resting_of[value], detail=detail)

    def current(self, inputs: LaneInputs) -> LaneState | None:
        if inputs.status is None:
            return None
        return self._value_state(self.observe(inputs.status))

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        kinds = self.covers[self.status_type]
        latest: dict[TaskId, tuple[datetime, str]] = {}
        for change in ctx.transitions:
            if change.task_id is None or change.dimension != self.dimension:
                continue
            if change.task_id in latest:
                start, value = latest[change.task_id]
                for kind in kinds[value]:
                    rows.phase(change.task_id, start, change.at, kind, "")
            latest[change.task_id] = (change.at, change.value)
        for task, (start, value) in latest.items():
            for kind in kinds[value]:
                rows.phase(task, start, ctx.end_of(task, None), kind, "")
        return rows


def _has_pr(status: BranchStatus) -> bool:
    return status.pr is not PrState.NONE


@dataclass(frozen=True, kw_only=True)
class PrLane(Lane):
    """The PR's own life, from GitHub's timeline: working (no PR yet), draft,
    open, merged or closed."""

    def current(self, inputs: LaneInputs) -> LaneState | None:
        if inputs.status is None:
            return None
        (kind,) = self.covers["PrState"][inputs.status.pr.value]
        return self.state(kind)

    def pr_history(self, pr: PrHistory) -> LaneRows:
        rows = LaneRows()
        facts = pr.facts
        if pr.started is not None:
            rows.events.append(EventRow(pr.started, "pr_started", ""))
        if facts is None:
            if pr.started is not None and (pr.archived or pr.now) > pr.started:
                rows.phases.append(PhaseRow(pr.started, pr.archived, "pr_working", ""))
            return rows
        if pr.started is not None and pr.started < facts.created_at:
            rows.phases.append(PhaseRow(pr.started, facts.created_at, "pr_working", ""))
        rows.events.append(EventRow(facts.created_at, "pr_opened", facts.title))
        lifecycle = {
            act.READY_FOR_REVIEW: "pr_ready_for_review",
            act.CONVERTED_TO_DRAFT: "pr_converted_to_draft",
            act.MERGED: "pr_merged",
            act.CLOSED: "pr_closed",
            act.REOPENED: "pr_reopened",
        }
        items = sorted(
            (item for item in facts.items if item.kind in lifecycle),
            key=lambda item: item.time,
        )
        toggles = [
            item
            for item in items
            if item.kind in (act.READY_FOR_REVIEW, act.CONVERTED_TO_DRAFT)
        ]
        draft = toggles[0].kind == act.READY_FOR_REVIEW if toggles else facts.is_draft
        kind = "pr_draft" if draft else "pr_open"
        began = facts.created_at
        for item in items:
            rows.events.append(EventRow(item.time, lifecycle[item.kind], item.actor))
            match item.kind:
                case act.READY_FOR_REVIEW | act.REOPENED:
                    following = "pr_open"
                case act.CONVERTED_TO_DRAFT:
                    following = "pr_draft"
                case act.MERGED:
                    following = "pr_merged"
                case _:
                    following = "pr_closed"
            if following == kind:
                continue
            if item.time > began:
                rows.phases.append(PhaseRow(began, item.time, kind, ""))
            began, kind = max(item.time, began), following
        if pr.archived is None or pr.archived > began:
            rows.phases.append(PhaseRow(began, pr.archived, kind, ""))
        return rows


@dataclass(frozen=True, kw_only=True)
class ReviewLane(Lane):
    """Review, from GitHub's timeline: waiting for a reviewer, approved
    (until a later push when the approval no longer stands) and changes
    requested. Its history needs nothing recorded; ``current`` reads the same
    review state the replay reaches, so a source other than GitHub's timeline
    would only have to produce the same ``Flags``."""

    def current(self, inputs: LaneInputs) -> LaneState | None:
        status = inputs.status
        if status is None:
            return None
        value = status.review.value if _has_pr(status) else "none"
        kinds = self.covers["ReviewState"][value]
        if kinds:
            return self.state(kinds[0])
        return self.state("review_none")

    def pr_history(self, pr: PrHistory) -> LaneRows:
        facts = pr.facts
        rows = LaneRows()
        if facts is None:
            return rows
        until = pr.done_at or pr.now
        kinds = {
            value: kinds[0]
            for value, kinds in self.covers["ReviewState"].items()
            if kinds
        }
        points = replay(facts, review_now=pr.review_now, until=until)
        rows.phases = _runs_of(
            points, lambda flags: kinds.get(flags.review().value), pr.end
        )
        for item in sorted(facts.items, key=lambda item: item.time):
            who = item.subject or item.actor
            match item.kind:
                case act.REVIEW_REQUESTED:
                    rows.events.append(EventRow(item.time, "review_requested", who))
                case act.REVIEW_REQUEST_REMOVED:
                    rows.events.append(
                        EventRow(item.time, "review_request_removed", who)
                    )
                case act.REVIEW:
                    kind = {
                        "approved": "review_approved",
                        "requested changes": "review_changes",
                    }.get(item.detail, "review_commented")
                    rows.events.append(EventRow(item.time, kind, item.actor))
        return rows


@dataclass(frozen=True, kw_only=True)
class CiLane(ObservedLane):
    """CI. Its history is GitHub's, commit by commit (complete: waiting on CI,
    failed, passed); what ``tt ui`` merely saw (the rollup changes of its
    lookups, which include a re-run of a commit) is the history only of a task
    GitHub's timeline is not known for."""

    def pr_history(self, pr: PrHistory) -> LaneRows:
        rows = LaneRows()
        facts = pr.facts
        if facts is None:
            return rows
        kinds = {
            "running": "ci_running",
            "failing": "ci_failed",
            "passed": "ci_success",
        }

        def kind_of(flags: Flags) -> str | None:
            if flags.running:
                return kinds["running"]
            if flags.failing:
                return kinds["failing"]
            if flags.ci_gap is not None:
                return self.covers["CiState"][flags.ci_gap.value][0]
            if flags.passed:
                return kinds["passed"]
            return None

        rows.phases = _runs_of(
            replay(facts, review_now=pr.review_now, until=pr.done_at or pr.now),
            kind_of,
            pr.end,
        )
        return rows

    def observe(self, status: BranchStatus) -> str:
        return status.ci.value


@dataclass(frozen=True, kw_only=True)
class GitLane(ObservedLane):
    def observe(self, status: BranchStatus) -> str:
        if status.pr in (PrState.OPEN, PrState.DRAFT):
            return "conflicts" if status.has_conflicts else "clean"
        return "none"


@dataclass(frozen=True, kw_only=True)
class CommentsLane(ObservedLane):
    def observe(self, status: BranchStatus) -> str:
        return "open" if _has_pr(status) and status.open_comments else "none"

    def current(self, inputs: LaneInputs) -> LaneState | None:
        status = inputs.status
        if status is None:
            return None
        value = self.observe(status)
        if value == "none":
            return self._value_state(value)
        humans = status.open_comments - inputs.bot_comments
        return self._value_state(
            value, f"{humans} from people, {inputs.bot_comments} from bots"
        )


@dataclass(frozen=True, kw_only=True)
class AgentLane(Lane):
    """Autonomous agent runs (``agent_runs``); the latest state is the latest
    run's."""

    def current(self, inputs: LaneInputs) -> LaneState | None:
        if not inputs.agent_known:
            return None
        if inputs.agent_run_state is None:
            return self.state("agent_none")
        (kind,) = self.covers["AgentRunState"][inputs.agent_run_state]
        return self.state(kind)

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        kinds = self.covers["AgentRunState"]
        for run in ctx.runs:
            detail = run.trigger.replace("_", " ")
            if run.result:
                detail += f" ({run.result})"
            if run.error:
                detail += f": {run.error}"
            elif run.summary:
                detail += f": {run.summary}"
            for kind in kinds[run.state]:
                rows.phase(run.task_id, run.started_at, run.ended_at, kind, detail)
        return rows


#: Which holder a task's claim slot shows when several hold it: working before
#: idle, then the one at the keyboard first.
_HOLDER_ORDER = {"human": 0, "agent": 1, "autonomous": 2}


def claim_phase(holder_kind: str, claim_kind: str) -> str:
    return f"claim_{holder_kind}_{claim_kind}"


@dataclass(frozen=True, kw_only=True)
class ClaimLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        holders = inputs.claim_holders
        if holders is None:
            return None
        if not holders:
            return self.state("claim_none")
        holder = min(
            holders, key=lambda h: (h.state != "working", _HOLDER_ORDER[h.kind])
        )
        return self.state(
            claim_phase(holder.kind, holder.claim_kind),
            detail=f"{holder.holder}: {holder.state}",
        )

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        kinds = self.covers["HolderKind"]
        for span in ctx.store.claim_spans():
            if span.task_id is None:
                continue
            kind = claim_phase(span.holder_kind, span.claim_kind)
            assert kind in kinds[span.holder_kind], kind
            live = span.last_seen >= ctx.now - SPAN_MAX_GAP
            rows.phase(
                span.task_id,
                span.first_seen,
                ctx.end_of(span.task_id, None) if live else span.last_seen,
                kind,
                f"{span.holder}: {span.target}",
                span.state or "working",
            )
        return rows


@dataclass(frozen=True, kw_only=True)
class SlackLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        slack = inputs.slack
        if slack is None:
            return None
        if slack.posted:
            return self.state("slack_posted")
        if slack.skipped:
            return self.state("slack_skipped")
        return self.state("slack_not_posted")

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        posts: dict[tuple[str, int], list[SlackPostRow]] = {}
        for post in ctx.store.slack_posts():
            posts.setdefault((post.repo, post.pr_number), []).append(post)
        kinds = self.covers["SlackPostKind"]
        for facts in ctx.tasks:
            slug = ctx.repo_slug(facts.repo_id)
            if facts.pr is None or slug is None:
                continue
            pr_posts = posts.get((slug, facts.pr.number), [])
            original_posts = [post for post in pr_posts if post.kind == "post"]
            if original_posts:
                first_post = min(original_posts, key=lambda post: post.posted_at)
                rows.phase(
                    facts.task_id,
                    first_post.posted_at,
                    ctx.end_of(facts.task_id, None),
                    "slack_posted",
                    "The original PR announcement remains posted in Slack.",
                )
            for post in pr_posts:
                for kind in kinds[post.kind]:
                    rows.event(
                        facts.task_id, post.posted_at, kind, post.assignee_name or ""
                    )
        return rows


@dataclass(frozen=True, kw_only=True)
class MergeQueueLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        queue = inputs.merge_queue
        status = inputs.status
        if queue is None:
            if status is not None and status.pr in (PrState.OPEN, PrState.DRAFT):
                return self.state("merge_idle")
            return None
        if queue.merging:
            return self.state("merge_queued", "Merging…")
        if queue.queued:
            return self.state("merge_queued")
        return self.state("merge_idle")

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        for row in ctx.store.merge_queue():
            if row.task_id is None:
                continue
            rows.phase(
                row.task_id,
                row.queued_at,
                ctx.end_of(row.task_id, None),
                "merge_queued",
                f"PR #{row.pr_number}",
            )
        return rows


@dataclass(frozen=True, kw_only=True)
class DecisionLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        if inputs.deciding is None:
            return None
        return self.state("decision_pending" if inputs.deciding else "decision_none")

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        kinds = self.covers["DecisionStatus"]
        for decision in ctx.store.decisions():
            start = datetime.fromisoformat(decision.created_at)
            answered = (
                datetime.fromisoformat(decision.answered_at)
                if decision.answered_at
                else None
            )
            for kind in kinds[decision.status]:
                if kind == "decision_pending":
                    rows.phase(
                        decision.task_id,
                        start,
                        ctx.end_of(decision.task_id, answered),
                        kind,
                        decision.title,
                    )
                elif answered is not None:
                    rows.event(decision.task_id, answered, kind, decision.title)
        return rows


@dataclass(frozen=True, kw_only=True)
class ParkLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        if inputs.parked is None:
            return None
        return self.state("park_parked" if inputs.parked else "park_none")

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        kinds = self.covers["ParkUntil"]
        for park in ctx.store.parks():
            for kind in kinds[park.until_kind]:
                rows.phase(
                    park.task_id,
                    park.created_at,
                    ctx.end_of(park.task_id, park.ended_at),
                    kind,
                    park.note,
                )
        return rows


@dataclass(frozen=True, kw_only=True)
class PersonalReviewLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        if inputs.validated:
            return self.state("personal_review_waiting")
        if inputs.status is not None and inputs.status.pr is PrState.NONE:
            return self.state("personal_review_none")
        return None

    def history(self, ctx: HistoryContext) -> TaskRows:
        # ``personal_review`` reaches this module through ``api_models``, so it
        # cannot be imported at the top.
        from toolbelt.ui.personal_review import validated_since

        rows = TaskRows()
        kinds = self.covers["FileApprovalState"]
        for approval in ctx.store.file_approvals():
            for kind in kinds[approval.state]:
                rows.event(
                    approval.task_id,
                    approval.decided_at,
                    kind,
                    f"{approval.path}: {approval.note}"
                    if approval.note
                    else approval.path,
                )
        validate_runs: dict[TaskId, list[AgentRun]] = {}
        for run in ctx.runs:
            if run.trigger == VALIDATE:
                validate_runs.setdefault(run.task_id, []).append(run)
        for reviewed, task_runs in validate_runs.items():
            since = validated_since(task_runs)
            if since is not None:
                rows.phase(
                    reviewed,
                    since,
                    ctx.end_of(reviewed, None),
                    "personal_review_waiting",
                    "",
                )
        return rows


@dataclass(frozen=True, kw_only=True)
class TaskLane(Lane):
    """The moves `tt ui` made of the task in its tracker: markers only, so no
    slot (the ``jira`` lane is the task's status)."""

    def current(self, inputs: LaneInputs) -> LaneState | None:
        return None

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        kinds = self.covers["TaskStage"]
        for task_id, stage, moved_at in ctx.store.task_status_moves():
            if task_id is None:
                continue
            for kind in kinds[stage]:
                rows.event(task_id, moved_at, kind, "")
        return rows


@dataclass(frozen=True, kw_only=True)
class JiraLane(Lane):
    def current(self, inputs: LaneInputs) -> LaneState | None:
        if inputs.jira_status is None:
            return None
        return self.state("jira_status", inputs.jira_status)

    def history(self, ctx: HistoryContext) -> TaskRows:
        rows = TaskRows()
        for task_id, history in ctx.store.task_status_histories():
            changes = history.changes
            if history.truncated_before:
                marker_at = changes[0].at if changes else history.fetched_at
                rows.event(
                    task_id,
                    marker_at,
                    "jira_history_truncated",
                    "Earlier Jira status changes may be missing because the Jira changelog exceeded its 500-entry limit.",
                )
            if not changes:
                begun = (
                    history.fetched_at
                    if history.truncated_before
                    else history.created_at
                )
                rows.phase(
                    task_id,
                    begun,
                    ctx.end_of(task_id, None),
                    "jira_status",
                    history.current_status,
                    history.current_status,
                )
                continue
            first = changes[0]
            if not history.truncated_before and first.from_status != "Unknown":
                rows.phase(
                    task_id,
                    history.created_at,
                    first.at,
                    "jira_status",
                    first.from_status,
                    first.from_status,
                )
            for index, change in enumerate(changes):
                following = changes[index + 1] if index + 1 < len(changes) else None
                rows.phase(
                    task_id,
                    change.at,
                    following.at
                    if following is not None
                    else ctx.end_of(task_id, None),
                    "jira_status",
                    change.to_status,
                    change.to_status,
                )
        return rows


@dataclass(frozen=True, kw_only=True)
class SiblingsLane(Lane):
    """Whether two open tasks' heads merge cleanly is a pure function of the
    two commits, recomputed whenever a head moves: the lane is the latest
    result and nothing is recorded."""

    recorded: ClassVar[bool] = False

    def current(self, inputs: LaneInputs) -> LaneState | None:
        states = inputs.sibling_states
        if states is None:
            return None
        # The worst of them decides.
        for value in ("conflict", "inherited", "unknown"):
            if value in states:
                return self.state(f"siblings_{value}")
        return self.state("siblings_clean")


# ---- the registry --------------------------------------------------------------


def _rest(label: str, tone: Tone, legend: str) -> Span:
    return Span(label, tone, legend)


LANE_LIST: tuple[Lane, ...] = (
    NextLane(
        id="next",
        label="Next",
        phases={next_phase(kind): _NEXT_SPANS[kind] for kind in NEXT_LANE_KINDS},
        resting={
            next_phase(kind): _NEXT_SPANS[kind] for kind in (na.DONE, na.ACKNOWLEDGE)
        },
        covers={
            "NextKind": {
                kind: () if kind in (na.DONE, na.ACKNOWLEDGE) else (next_phase(kind),)
                for kind in na.KINDS
            }
        },
    ),
    BlockersLane(
        id="blockers",
        label="Blockers",
        phases={
            blockers_phase(kind): _BLOCKER_SPANS[kind] for kind in na.BLOCKER_ORDER
        },
        resting={
            "blockers_none": _rest(
                "Nothing", GRAY, "Merged or closed: nothing is waiting on anyone."
            )
        },
        covers={
            "Blocker": {kind: (blockers_phase(kind),) for kind in na.BLOCKER_ORDER}
        },
        aggregate_skip="Blockers are Next's inputs seen as a set, not a second status; the aggregate counts the lanes they come from.",
    ),
    PrLane(
        id="pr",
        label="PR",
        events={
            "pr_started": Marker(
                "Task started",
                "◇",
                ACCENT,
                "The task started: its branch was created.",
            ),
            "pr_opened": Marker("opened", "◆", GREEN, "The PR was opened."),
            "pr_ready_for_review": Marker(
                "ready for review",
                "▶",
                GREEN,
                "The draft was marked ready for review.",
            ),
            "pr_converted_to_draft": Marker(
                "back to draft", "◐", GRAY, "The PR was converted back to a draft."
            ),
            "pr_merged": Marker("merged", "⬤", PURPLE, "The PR was merged."),
            "pr_closed": Marker(
                "closed", "✕", RED, "The PR was closed without merging."
            ),
            "pr_reopened": Marker("reopened", "↺", GREEN, "The PR was reopened."),
        },
        phases={
            "pr_working": Span(
                "Working (no PR yet)",
                ACCENT,
                "From the task's start until the PR was opened (or until now).",
            ),
            "pr_draft": Span("In draft", GRAY, "Not yet ready for review."),
            "pr_open": Span("Open", GREEN, "An open PR, ready for review."),
            "pr_merged": Span("Merged", PURPLE, "The PR was merged."),
            "pr_closed": Span("Closed", RED, "The PR was closed without merging."),
        },
        covers={
            "PrState": {
                "none": ("pr_working",),
                "draft": ("pr_draft",),
                "open": ("pr_open",),
                "merged": ("pr_merged",),
                "closed": ("pr_closed",),
            }
        },
    ),
    ReviewLane(
        id="review",
        label="Review",
        events={
            "review_requested": Marker(
                "review requested", "▸", AMBER, "A review was requested from someone."
            ),
            "review_request_removed": Marker(
                "request removed", "⊘", AMBER, "A review request was withdrawn."
            ),
            "review_approved": Marker("approved", "✓", GREEN, "A reviewer approved."),
            "review_changes": Marker(
                "changes requested", "✗", RED, "A reviewer requested changes."
            ),
            "review_commented": Marker(
                "commented", "✎", AMBER, "A reviewer left a review comment."
            ),
        },
        phases={
            "review_waiting": Span(
                "Waiting for review",
                AMBER,
                "Ready, with a review request outstanding.",
            ),
            "review_is_approved": Span(
                "Approved",
                GREEN,
                "From an approving review until merge or now. Ends early at the "
                "first push after it when the PR is no longer approved (a stale "
                "approval), or when that reviewer then requests changes.",
            ),
            "review_is_changes_requested": Span(
                "Changes requested",
                RED,
                "From a reviewer requesting changes until they approve or dismiss it.",
            ),
        },
        resting={
            "review_none": _rest("No review", GRAY, "Nobody was asked to review."),
        },
        covers={
            "ReviewState": {
                "none": (),
                "requested": ("review_waiting",),
                "approved": ("review_is_approved",),
                "reviewed": ("review_is_changes_requested",),
            }
        },
    ),
    CiLane(
        id="ci",
        label="CI",
        dimension="ci",
        status_type="CiState",
        phases={
            "ci_running": Span(
                "Waiting on CI",
                ORANGE,
                "From a push until that commit's checks completed, whatever "
                "their outcome (CI takes time to run even when it fails).",
            ),
            "ci_failed": Span(
                "CI failed",
                RED,
                "From the checks completing with a failure until the next push. "
                "(Without a known completion time, from the push.)",
            ),
            "ci_success": Span(
                "CI passed",
                GREEN,
                "From the checks of the latest commit completing with a pass "
                "until the next push.",
            ),
            "ci_waiting_for_approval": Span(
                "CI waiting for approval",
                ORANGE,
                "The latest commit's checks passed, but a workflow run is waiting "
                "for someone to approve it (`action_required`) and the required "
                "checks have not all reported.",
            ),
            "ci_not_run": Span(
                "Required check not run",
                ORANGE,
                "The latest commit's checks passed, but a check the base branch "
                "requires has not reported.",
            ),
        },
        resting={"ci_none": _rest("No CI", GRAY, "No checks are configured.")},
        resting_of={"none": "ci_none"},
        covers={
            "CiState": {
                "none": (),
                "running": ("ci_running",),
                "failed": ("ci_failed",),
                "success": ("ci_success",),
                "waiting_for_approval": ("ci_waiting_for_approval",),
                "not_run": ("ci_not_run",),
            }
        },
    ),
    GitLane(
        id="git",
        label="Merge",
        dimension="conflict",
        status_type="MergeValue",
        phases={
            "git_conflicting": Span(
                "Conflicting",
                RED,
                "The PR conflicted with its base, as `tt ui` saw it (the start is "
                "when it was first seen).",
            ),
        },
        resting={
            "git_clean": _rest("Clean", GREEN, "The PR merges cleanly with its base."),
            "git_none": _rest("No PR", GRAY, "No open PR to merge."),
        },
        resting_of={"clean": "git_clean", "none": "git_none"},
        covers={
            "MergeValue": {
                "conflicts": ("git_conflicting",),
                "clean": (),
                "none": (),
            }
        },
    ),
    CommentsLane(
        id="comments",
        label="Review threads",
        dimension="comments",
        status_type="CommentsValue",
        phases={
            "comments_open": Span(
                "Unresolved threads",
                AMBER,
                "The PR had unresolved review threads, as `tt ui` saw (the start "
                "is when it was first seen).",
            ),
        },
        resting={
            "comments_none": _rest(
                "No unresolved threads", GREEN, "Every review thread is resolved."
            ),
        },
        resting_of={"none": "comments_none"},
        covers={"CommentsValue": {"open": ("comments_open",), "none": ()}},
    ),
    AgentLane(
        id="agent",
        label="Agent runs",
        phases={
            "agent_running": Span(
                "Agent working", ACCENT, "An autonomous agent run was working on it."
            ),
            "agent_deciding": Span(
                "Agent asked you",
                AMBER,
                "A run asked a question and waited for the answer.",
            ),
            "agent_succeeded": Span(
                "Agent run done", GREEN, "An autonomous agent run that finished."
            ),
            "agent_failed": Span(
                "Agent run failed", RED, "An autonomous agent run that failed."
            ),
            "agent_timed_out": Span(
                "Agent run timed out", RED, "A run that hit its time limit."
            ),
            "agent_cap_reached": Span(
                "Agent run capped", RED, "A run that hit its turn or cost cap."
            ),
            "agent_stopped": Span("Agent run stopped", GRAY, "A run you stopped."),
            "agent_abandoned": Span(
                "Agent run abandoned",
                GRAY,
                "A run `tt ui` lost track of (it restarted while the run was working).",
            ),
        },
        resting={"agent_none": _rest("No run", GRAY, "No autonomous agent has run.")},
        covers={
            "AgentRunState": {
                state: (f"agent_{state}",)
                for state in (
                    "running",
                    "deciding",
                    "succeeded",
                    "failed",
                    "timed_out",
                    "cap_reached",
                    "stopped",
                    "abandoned",
                )
            },
        },
        detail_covers=("AgentTrigger",),
    ),
    ClaimLane(
        id="claim",
        label="Claims",
        phases={
            "claim_agent_worktree": Span(
                "Agent session (worktree)",
                PURPLE,
                "An interactive agent session held a claim on the task's worktree.",
            ),
            "claim_agent_ref": Span(
                "Agent session (ref)",
                PURPLE,
                "An interactive agent session claimed the task by branch or ticket, "
                "without editing its worktree.",
            ),
            "claim_human_worktree": Span(
                "You (worktree)", ACCENT, "A human held a claim on the worktree."
            ),
            "claim_human_ref": Span(
                "You (ref)", ACCENT, "A human claimed the task by branch or ticket."
            ),
            "claim_autonomous_worktree": Span(
                "Autonomous (worktree)",
                PINK,
                "An autonomous agent held a claim on the worktree.",
            ),
            "claim_autonomous_ref": Span(
                "Autonomous (ref)",
                PINK,
                "An autonomous agent claimed the task by branch or ticket.",
            ),
        },
        resting={
            "claim_none": _rest("Not claimed", GRAY, "Nobody holds a claim on it.")
        },
        covers={
            "HolderKind": {
                holder: (
                    claim_phase(holder, "worktree"),
                    claim_phase(holder, "ref"),
                )
                for holder in ("agent", "human", "autonomous")
            },
        },
        # The state is carried on each span (``LanePhase.state``): the "next"
        # lane takes the task only while a holder is working.
        detail_covers=("ClaimKind", "HolderState"),
    ),
    SlackLane(
        id="slack",
        label="Slack",
        events={
            "slack_post": Marker(
                "posted in Slack", "✉", ACCENT, "The PR was posted in Slack."
            ),
            "slack_bump": Marker(
                "bumped in Slack", "↑", AMBER, "The PR's Slack thread was bumped."
            ),
            "slack_reassign": Marker(
                "reassigned in Slack",
                "⇄",
                AMBER,
                "The PR's Slack thread asked someone else to review.",
            ),
        },
        phases={
            "slack_posted": Span(
                "Shared in Slack",
                ACCENT,
                "The original PR announcement remains posted in Slack.",
            ),
        },
        resting={
            "slack_not_posted": _rest(
                "Not posted", GRAY, "The PR has not been posted in Slack."
            ),
            "slack_skipped": _rest(
                "Not for Slack", GRAY, "The PR was published without a Slack post."
            ),
        },
        covers={
            "SlackPostKind": {
                "post": ("slack_post",),
                "bump": ("slack_bump",),
                "reassign": ("slack_reassign",),
            },
        },
    ),
    MergeQueueLane(
        id="merge_queue",
        label="Merge queue",
        phases={
            "merge_queued": Span(
                "Queued to merge", PURPLE, "Queued: it merges once it is ready."
            ),
        },
        resting={"merge_idle": _rest("Not queued", GRAY, "Not in the merge queue.")},
    ),
    DecisionLane(
        id="decision",
        label="Decisions",
        events={
            "decision_answered": Marker(
                "decision answered", "?", GREEN, "You answered an agent's question."
            ),
        },
        phases={
            "decision_pending": Span(
                "Waiting for your decision",
                AMBER,
                "An agent asked you a question about this task and waited.",
            ),
        },
        resting={
            "decision_none": _rest("No question", GRAY, "No agent is waiting on you."),
        },
        covers={
            "DecisionStatus": {
                "pending": ("decision_pending",),
                "answered": ("decision_pending", "decision_answered"),
            },
        },
    ),
    ParkLane(
        id="park",
        label="Parked",
        phases={
            "park_parked": Span(
                "Parked",
                GRAY,
                "You set the branch aside until a time or until another branch is merged.",
            ),
        },
        resting={"park_none": _rest("Not parked", GRAY, "The branch is not parked.")},
        covers={
            "ParkUntil": {
                "time": ("park_parked",),
                "pr_merged": ("park_parked",),
                "task_done": ("park_parked",),
            },
        },
    ),
    PersonalReviewLane(
        id="personal_review",
        label="Personal review",
        events={
            "file_approved": Marker(
                "file approved", "✓", GREEN, "You approved a file of the branch."
            ),
            "file_changes_requested": Marker(
                "changes requested",
                "✎",
                AMBER,
                "You requested changes to a file of the branch before any PR.",
            ),
        },
        phases={
            "personal_review_waiting": Span(
                "Validated",
                ACCENT,
                "A validate run reviewed the branch; it waited for your review of its files.",
            ),
        },
        resting={
            "personal_review_none": _rest(
                "Not validated", GRAY, "No validate run has reviewed the branch."
            ),
        },
        covers={
            "FileApprovalState": {
                "approved": ("file_approved",),
                "changes_requested": ("file_changes_requested",),
            },
        },
    ),
    TaskLane(
        id="task",
        label="Task tracker",
        events={
            "task_in_review": Marker(
                "task moved to In Review",
                "◈",
                GREEN,
                "`tt ui` moved the task to In Review.",
            ),
        },
        covers={
            "TaskStage": {
                "in_progress": (),
                "in_review": ("task_in_review",),
                "done": (),
            },
        },
    ),
    JiraLane(
        id="jira",
        label="Jira status",
        events={
            "jira_history_truncated": Marker(
                "Jira history capped",
                "…",
                GRAY,
                "The Jira changelog exceeded its 500-entry limit; earlier status "
                "changes may be missing.",
            ),
        },
        phases={
            "jira_status": Span(
                "Jira status",
                ACCENT,
                "The Jira issue remained in this status during the span.",
            ),
        },
    ),
    SiblingsLane(
        id="siblings",
        label="Other tasks",
        aggregate_skip="Whether two heads merge cleanly is recomputed whenever a head moves; nothing is recorded.",
        resting={
            "siblings_clean": _rest(
                "Merges cleanly",
                GREEN,
                "The head merges cleanly with every other open task's.",
            ),
            "siblings_conflict": _rest(
                "Conflicts",
                RED,
                "Merging its head with another open task's conflicts.",
            ),
            "siblings_inherited": _rest(
                "Conflicts (inherited)",
                AMBER,
                "It conflicts with another open task only in files their parents "
                "already conflict in.",
            ),
            "siblings_unknown": _rest(
                "Not checked",
                GRAY,
                "The other task's head is not in the local repo, so the merge "
                "could not be tried.",
            ),
        },
        covers={
            "SiblingConflictState": {
                "conflict": (),
                "inherited": (),
                "unknown": (),
            }
        },
    ),
)

LANES: dict[str, Lane] = {lane.id: lane for lane in LANE_LIST}

#: Every lane event / phase kind, with its marker / span. Kinds are unique
#: across lanes (each is prefixed by what it belongs to). Phases include the
#: resting kinds, which a lane's ``current`` can return but its history never
#: draws.
LANE_EVENTS: dict[str, Marker] = {
    kind: marker for lane in LANE_LIST for kind, marker in lane.events.items()
}
LANE_PHASES: dict[str, Span] = {
    kind: span
    for lane in LANE_LIST
    for kind, span in {**lane.phases, **lane.resting}.items()
}

assert len(LANE_EVENTS) == sum(len(lane.events) for lane in LANE_LIST), (
    "duplicate event kind"
)
assert len(LANE_PHASES) == sum(
    len(lane.phases) + len(lane.resting) for lane in LANE_LIST
), "duplicate phase kind"


def current_states(inputs: LaneInputs) -> list[LaneState]:
    """Every lane's latest state that the inputs have an answer for, in the
    lane order. The card's slots and the timeline's newest entries read the
    same states."""
    states = (lane.current(inputs) for lane in LANE_LIST)
    return [state for state in states if state is not None]


def recorded_history(
    ctx: HistoryContext,
) -> dict[str, TaskRows]:
    """What every lane recorded, by lane id."""
    return {lane.id: lane.history(ctx) for lane in LANE_LIST}


def observed_values(status: BranchStatus) -> dict[str, str]:
    """The values the status refresher records for a lookup, by dimension."""
    return {
        lane.dimension: lane.observe(status)
        for lane in LANE_LIST
        if isinstance(lane, ObservedLane)
    }


def covered_status_types() -> Iterable[str]:
    for lane in LANE_LIST:
        yield from lane.covers
        yield from lane.detail_covers


#: Status types in ``api_models`` (or its imports) that no lane draws, and why.
#: The type's name, then the reason. A type not here and not covered by a lane
#: fails ``tests/test_timeline_lanes.py``.
NOT_TIMELINE_STATUS: dict[str, str] = {
    "AgentReasonCode": "Why no agent is on a task is a decision of the moment, not recorded.",
    "FilterKey": "A filter's name, not a status.",
    "WaitingOnKey": "A grouping of the next lane by who its next action waits on, not a status of its own.",
    "Tone": "A colour token, not a status.",
    "ReviewVerdict": "A verdict submitted from the Review view (approve, request changes, comment): a review the page sends, not a task's progress.",
    "ValidateResult": "A validate run's verdict: carried in the detail of the run's span on the agent lane.",
    "ProposalStatus": "Whether you decided a proposal: it belongs to no task yet, so it has no timeline.",
    "ProposalTag": "A reason tag on a rejected proposal, not a status.",
    "WorkStatus": "Whether a work item is open or closed: work items are not branches, so they have no timeline.",
    "WorktreeOperation": "A git operation stopped in a worktree (rebase, merge, ...): the state of the checkout read now, not recorded progress of a task.",
    "Who": "Who a next action waits on: a property of the next lane's kinds, shown beside the Next pill.",
}

#: What the timeline deliberately does not show, listed in its legend.
NOT_REPRESENTED: tuple[tuple[str, str], ...] = (
    (
        "Comment threads opening or resolving",
        "GitHub has no timeline event for it; the Review threads lane shows when `tt ui` saw unresolved threads.",
    ),
    (
        "A PR becoming conflicting",
        "Not a GitHub event; the Merge lane shows when `tt ui` saw it conflict.",
    ),
    (
        "CI progress between commits",
        "GitHub gives each commit's final result only; a re-run of the same commit is not an event, so the CI lane shows one result per commit.",
    ),
    (
        "Individual commits and force pushes",
        "Not drawn: the CI lane shows what each push's checks did.",
    ),
    (
        "When an approval went stale or was dismissed",
        "Inferred: it ends at the first push after it when the PR is not approved now.",
    ),
    (
        "History of being blocked on a parent",
        "Derived from the parent's state now (Next), not recorded.",
    ),
    (
        "Conversation comments, edits, labels, assignees",
        "Not review activity; not fetched.",
    ),
)

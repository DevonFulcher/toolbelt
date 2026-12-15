"""The wire types of `tt ui`'s JSON API: the one definition of what the server
sends and what the web client (``web/``) reads.

Two things are served, both made of the models below:

* ``GET /api/snapshot``: ``Snapshot``, every repo's branches (stack structure,
  links, live status) plus the state catalog;
* ``GET /api/events``: a Server-Sent Events stream of ``ServerEvent``s that
  keep a snapshot current (a branch's new status, a task's title, a structure
  change, ...);
* ``GET /api/aggregate``: ``Aggregate``, how work has flowed over a window
  (throughput, lead times, the status mix), computed on demand.

TypeScript types are generated from these models (``api_schema.py`` writes
their JSON Schema, ``web/scripts/gen-types.mjs`` turns it into
``web/src/api/generated.ts``), so enums and ``Literal``s become literal
unions on the client: a value added here is a compile error there until the
client handles it. Tests fail when the committed generated files are stale.

Derivations stay in Python (next action, ages, the catalog); the client does
presentation, sorting, filtering, grouping and layout.
"""

from dataclasses import asdict
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from toolbelt.git.stack.status import CiState, PrState, ReviewState
from toolbelt.task_claims.claim_file import HolderKind, HolderState
from toolbelt.tasks.tracker import Stage as TaskStage  # noqa: F401  (a status type the task lane covers by this name)
from toolbelt.ui import timeline_lanes
from toolbelt.ui.next_action import Blocker, NextKind, Who
from toolbelt.ui.timeline_lanes import Tone
from toolbelt.work_items.model import WorkStatus
from toolbelt.work_items.wire import (  # noqa: F401  (the schema names them)
    WorkChat,
    WorkClaim,
    WorkComment,
    WorkDependencyRef,
    WorkEvent,
    WorkFailedEvent,
    WorkItem,
    WorkItemDetail,
    WorkList,
)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# Named in the generated schema (as ``type`` aliases) so the client's types
# have these names too.
type CommentsValue = Literal["none", "open"]
type MergeValue = Literal["conflicts", "clean", "none"]
type FilterKey = Literal["next", "pr", "ci", "review", "comments", "merge"]
type ClaimKind = Literal["worktree", "ref"]
type SlackPostKind = Literal["post", "bump", "reassign"]
type DecisionStatus = Literal["pending", "answered"]
type ParkUntil = Literal["time", "pr_merged", "task_done"]
type FileApprovalState = Literal["approved", "changes_requested"]

# The lanes (see timeline_lanes.py): the kinds of their
# markers and spans, built from the registry so a kind added there is a kind
# here and in the client's types.
type LaneId = Literal[*timeline_lanes.LANES]  # type: ignore[valid-type]
type LaneEventKind = Literal[*timeline_lanes.LANE_EVENTS]  # type: ignore[valid-type]
type LanePhaseKind = Literal[*timeline_lanes.LANE_PHASES]  # type: ignore[valid-type]


# ---- the lane catalog (see timeline_lanes.py) --------------------------------


class Marker(Model):
    label: str
    glyph: str
    tone: Tone
    legend: str


class Span(Model):
    label: str
    tone: Tone
    legend: str


class LegendEntry(Model):
    kind: LanePhaseKind
    label: str
    tone: Tone
    meaning: str
    drawn: bool


class NotRepresented(Model):
    label: str
    why: str


LaneEventMarkers = create_model(
    "LaneEventMarkers",
    __base__=Model,
    **{kind: (Marker, ...) for kind in timeline_lanes.LANE_EVENTS},  # type: ignore[call-overload]
)
LanePhaseSpans = create_model(
    "LanePhaseSpans",
    __base__=Model,
    **{kind: (Span, ...) for kind in timeline_lanes.LANE_PHASES},  # type: ignore[call-overload]
)


class LaneSpec(Model):
    id: LaneId
    label: str
    #: The kinds of ``lane_events`` / ``lane_phases`` this lane draws.
    events: list[LaneEventKind]
    phases: list[LanePhaseKind]
    #: The states the lane's latest phase can rest in: they are drawn as
    #: nothing (kinds of ``lane_phases``, not of ``phases``).
    resting: list[LanePhaseKind]
    #: Whether the lane has history (a row on the timeline).
    recorded: bool
    #: The lane's key (``Lane.legend``) and, for a derived lane, how its
    #: spans are derived.
    legend: list[LegendEntry]
    derivation: str


class Catalog(Model):
    #: The lanes, in drawing order (their label is the card's slot name and the
    #: timeline row's), and the vocabulary of their markers and spans.
    lanes: list[LaneSpec]
    lane_events: LaneEventMarkers  # type: ignore[valid-type]
    lane_phases: LanePhaseSpans  # type: ignore[valid-type]
    not_represented: list[NotRepresented]


def build_catalog() -> Catalog:
    """The catalog of ``timeline_lanes``, validated into the wire model (so a
    value the types do not know about is an error here, not a blank on the
    page)."""
    return Catalog.model_validate(
        {
            "lanes": [
                {
                    "id": lane.id,
                    "label": lane.label,
                    "events": list(lane.events),
                    "phases": list(lane.phases),
                    "resting": list(lane.resting),
                    "recorded": lane.recorded,
                    "legend": [asdict(entry) for entry in lane.legend()],
                    "derivation": lane.derivation,
                }
                for lane in timeline_lanes.LANE_LIST
            ],
            "lane_events": {
                kind: asdict(marker)
                for kind, marker in timeline_lanes.LANE_EVENTS.items()
            },
            "lane_phases": {
                kind: asdict(span) for kind, span in timeline_lanes.LANE_PHASES.items()
            },
            "not_represented": [
                {"label": label, "why": why}
                for label, why in timeline_lanes.NOT_REPRESENTED
            ],
        }
    )


# ---- a branch's live status ---------------------------------------------------


class Age(Model):
    """A duration for display. ``since`` (ISO time) is set while it is still
    growing, so the page can keep the text current; ``None`` once it ended."""

    text: str
    since: str | None


class ReviewSubmission(Model):
    author: str
    body: str
    submitted_at: str


class PrDetail(Model):
    title: str
    pr_age: Age
    draft_age: Age | None
    review_request_age: Age | None
    ci_failures: int
    #: Lines the PR adds and deletes against its base (its parent branch for a
    #: stacked PR).
    additions: int
    deletions: int
    #: ISO time the PR was created, when it ended (merged/closed; ``None``
    #: while open) and whether it is a draft: what the per-card timeline
    #: track is scaled and shaded from.
    created: str
    ended: str | None
    is_draft: bool
    #: Non-empty human review bodies; informational and not resolvable threads.
    review_submissions: list[ReviewSubmission]


class WouldBeAction(Model):
    """What a claimed branch's next action would be without the claim."""

    label: str
    who: Who
    kind: NextKind


class NextActionInfo(Model):
    label: str
    #: Who is blocking progress.
    who: Who
    #: Which rule fired (see ``next_action.py``).
    kind: NextKind
    #: For "With an agent" (``kind == "claimed"``): the action it replaced.
    would_be: WouldBeAction | None = None


class LoadingStatus(Model):
    """No result in yet (or the repo's checkout is missing: nothing to ask)."""

    load: Literal["loading"]


class FailedStatus(Model):
    """The lookup was attempted and failed."""

    load: Literal["failed"]


class ConflictInfo(Model):
    """The commit a branch's conflict comes from."""

    sha: str
    subject: str
    #: Where to open the commit on GitHub (``None`` when the PR is unknown).
    url: str | None
    #: The files that conflict, at most ten.
    files: list[str]
    #: ``pr``: the first commit of the PR that conflicts with its base;
    #: ``rebase`` / ``merge``: what the branch's worktree is stopped on.
    source: Literal["pr", "rebase", "merge"]
    #: For a stopped rebase: which commit this is, of how many.
    step: int | None
    steps: int | None


class ReviewCommentInfo(Model):
    """One comment a merged PR received, shown on its Acknowledge card."""

    kind: Literal["review", "thread"]
    author: str
    #: The start of the comment (cut at ``snapshot.COMMENT_PREVIEW_CHARS``).
    body: str
    url: str


class LaneState(Model):
    """A lane's latest phase for a branch (``timeline_lanes.LaneState``)."""

    lane: LaneId
    #: A key of the catalog's ``lane_phases``: it gives the tone.
    kind: LanePhaseKind
    #: The pill's text.
    label: str
    #: What the tooltip adds.
    detail: str


class ParkInfo(Model):
    """A task's active park: what it waits for and why."""

    until: ParkUntil
    #: ``until == "time"``: when the park ends (ISO).
    at: str | None
    #: The awaited task's branch name and PR number, as they were when the park
    #: began (``pr_merged`` / ``task_done``).
    target: str | None
    target_pr_number: int | None
    note: str
    #: When the task was parked (ISO).
    since: str


class LoadedStatus(Model):
    load: Literal["loaded"]
    pr: PrState
    pr_number: int | None
    pr_url: str | None
    ci: CiState
    review: ReviewState
    #: Only meaningful for an open PR (``none`` otherwise).
    merge: MergeValue
    open_comments: int
    #: How many of those a bot (Copilot) started; the rest are a person's.
    open_comments_bot: int
    #: The link to the one unresolved review thread a person started, when
    #: there is exactly one (``None``: none, several or not known: the PR is
    #: where to look).
    open_comment_url: str | None
    next: NextActionInfo
    #: Everything the branch is blocked on, "me" first (see
    #: ``next_action.blockers``): unlike ``next`` it can name several; empty
    #: when it is merged or closed.
    blockers: list[Blocker]
    #: The branch has no PR or a draft one, and not every file of its diff is
    #: viewed in the Review view: its next action is Review, and a draft cannot
    #: be published yet.
    review_pending: bool
    #: The task is parked (``docs/parking.md``); ``None`` when it is not.
    park: ParkInfo | None
    #: The repo has a no-review policy (``merge_without_review`` in the config) and
    #: the PR is open, not blocked on an unmerged parent PR and its CI is whole
    #: (no run awaiting approval, no required check missing): the card offers
    #: Merge whatever its next action is.
    can_merge_without_review: bool
    #: Where the conflict comes from, when the branch has one.
    conflict: ConflictInfo | None
    #: The PR's history; ``None`` when there is no PR.
    detail: PrDetail | None
    #: The latest state of each lane that has one for this branch, in the
    #: catalog's lane order: the card's slots (see ``timeline_lanes.py``).
    lane_states: list[LaneState]
    #: The comments a merged PR received, while its next action is Acknowledge
    #: (empty otherwise).
    unacknowledged_comments: list[ReviewCommentInfo]


type LiveStatus = Annotated[
    LoadingStatus | FailedStatus | LoadedStatus, Field(discriminator="load")
]


# ---- a branch's task ----------------------------------------------------------


class TaskLoading(Model):
    state: Literal["loading"]


class TaskDetails(Model):
    state: Literal["info"]
    title: str
    status: str


class TaskUnavailable(Model):
    state: Literal["unavailable"]
    #: Why the tracker could not say (shown as a tooltip).
    reason: str


type TaskLive = Annotated[
    TaskLoading | TaskDetails | TaskUnavailable, Field(discriminator="state")
]


# ---- the snapshot ---------------------------------------------------------------


class Link(Model):
    """``href`` is ``None`` when the value cannot (or should not) be linked."""

    label: str
    href: str | None


class HolderActivity(Model):
    """What a claim's holder is running: the tool call in flight (``open``),
    else the last that ended."""

    tool: str
    #: The command or path, cut short.
    detail: str
    #: ISO time the call started.
    since: str
    open: bool


class ClaimHolder(Model):
    """A live holder of a claim on a branch (see ``task_claims``). Only live
    holders are sent: an expired one is gone."""

    holder: str
    kind: HolderKind
    #: ``working`` makes the branch "With an agent"; ``idle`` (waiting for
    #: you) and ``blocked`` (waiting on a prompt) only add a chip.
    state: HolderState
    #: A deeplink to the holder's session, when it has one.
    link: Link | None
    #: How long it has held the task, counting from ``since``.
    age: Age
    #: Working, but not heard from for a while: probably hung.
    stale: bool
    #: What it is running, when the plugin says.
    activity: HolderActivity | None = None


class BranchClaim(Model):
    holders: list[ClaimHolder]


class Repo(Model):
    id: int
    name: str
    path: str
    path_missing: bool


class ChildRef(Model):
    id: str
    name: str


class Branch(Model):
    #: Unique across repos (``main`` can be in several): ``"<repo id>:<name>"``.
    id: str
    repo_id: int
    name: str
    #: The branch no longer exists (removed after its PR merged): the card
    #: stays for the PR's comments to be acknowledged, with no worktree and no
    #: place in a stack.
    removed: bool
    #: Stack depth: 0 for a branch directly on the trunk (which is not a
    #: tracked branch and is never listed).
    depth: int
    parent_id: str | None
    parent: str | None
    #: Position in the depth-first order of all repos' stacks.
    order: int
    #: Checked out in the repo `tt ui` was launched from.
    current: bool
    #: Position in its stack (``stack_pos`` of ``stack_height``): depth + 1,
    #: and the height of the tallest chain in the stack this branch is in.
    stack_pos: int
    stack_height: int
    children: list[ChildRef]
    task: Link | None
    #: True when the configured tracker owns the task, so ``task_live`` is
    #: kept current.
    task_fetchable: bool
    task_live: TaskLive | None
    #: Who holds a claim on it right now (empty: nobody).
    claim: BranchClaim
    #: Where its PR stands in Slack (``None``: Slack is off, or no PR yet).
    slack: SlackInfo | None
    #: Where its PR stands in the merge queue (``None``: nothing to say).
    merge_queue: MergeQueueInfo | None
    #: How its head merges with the other open tasks' (``None``: not worked
    #: out yet, or nothing to say).
    sibling_conflicts: SiblingConflictsInfo | None
    #: ISO time the task started (the branch was registered); ``None`` only
    #: if the database has none for it.
    started_at: str | None
    status: LiveStatus


class FilterOption(Model):
    value: str
    label: str


class FilterSpec(Model):
    key: FilterKey
    label: str
    options: list[FilterOption]


class UntrackedPr(Model):
    """An open PR of the user's that is not a tracked branch: shown as a
    link only (``repo`` is ``owner/name``)."""

    repo: str
    number: int
    title: str
    url: str
    created_at: str
    is_draft: bool


class UntrackedLoading(Model):
    state: Literal["loading"]


class UntrackedLoaded(Model):
    state: Literal["loaded"]
    prs: list[UntrackedPr]
    #: GitHub has more open PRs of the user's than the 100 it was asked for,
    #: so some may be missing.
    truncated: bool
    #: Open PRs GitHub would not show (an organization the token is not
    #: authorized for): they cannot be listed.
    hidden: int


class UntrackedFailed(Model):
    state: Literal["failed"]
    error: str


type UntrackedPrs = Annotated[
    UntrackedLoading | UntrackedLoaded | UntrackedFailed,
    Field(discriminator="state"),
]


class RepoWebhook(Model):
    """A repo the user administers whose GitHub webhook is not working (the
    repo is then only polled)."""

    repo_id: int
    #: The repo's one forwarded webhook is taken: ``claimed``: by a forwarder
    #: toolbelt did not start (connected now); ``leftover``: by a webhook toolbelt
    #: did not create with nothing connected to it; ``blocked``: by something
    #: not known. ``failed``: the forwarder stopped or could not start;
    #: ``not_installed``: the ``gh webhook`` extension is missing.
    state: Literal["claimed", "leftover", "blocked", "failed", "not_installed"]
    #: Why, in a sentence.
    problem: str


class SlackInfo(Model):
    """Where a branch's PR stands in Slack, from the posts toolbelt recorded
    (``None`` on a branch when Slack is not configured or it has no PR)."""

    posted: bool
    #: What the latest post was (``None`` while not posted).
    last_kind: SlackPostKind | None
    #: ISO time of the latest post or bump: what the post age counts from.
    last_at: str | None
    #: Posted a day ago or more, and nobody has looked since.
    bump_due: bool
    #: A message about this PR is being posted in the background.
    posting: bool
    #: The PR is being published (compressed, marked ready) in the background,
    #: without a Slack post.
    publishing: bool
    #: The PR was published without a Slack post: Slack does not apply to it.
    skipped: bool
    #: What the last post that finished had to say: why it failed (nothing was
    #: recorded), or what Slack's copy was missing. ``None`` when all went well.
    notice: str | None
    #: Link to the Slack thread of the latest post or bump (``None`` when the
    #: config has no ``workspace``).
    thread_link: str | None
    #: Who the latest post or bump asked to review it (``None``: nobody, or not
    #: posted): the card's Assigned Review.
    assignee: str | None


class MergeQueueInfo(Model):
    """Where a branch's PR stands in the merge queue (``None`` on a branch when
    there is nothing to say: not queued, nothing that can be queued, no note)."""

    #: Its next action is Waiting on CI, or it is approved and blocked on a PR
    #: it is stacked on: it can be queued.
    can_queue: bool
    #: Queued: it merges once it is ready.
    queued: bool
    #: Its queued merge is running.
    merging: bool
    #: ISO time it was queued.
    queued_at: str | None
    #: ISO time the queue resumes, while it is paused and this PR is queued
    #: (it merges once that has passed and it is ready).
    paused_until: str | None
    #: Why it left the queue without merging (until it is queued again).
    notice: str | None


type SiblingConflictState = Literal["conflict", "inherited", "unknown"]


class SiblingConflict(Model):
    """Another open task whose branch does not merge cleanly with this one's."""

    branch_id: str
    name: str
    #: ``conflict``: merging the two heads conflicts; ``inherited``: it does,
    #: but only in files their parents already conflict in; ``unknown``: the
    #: other branch's head is not in the local repo (not fetched), so the
    #: merge could not be tried.
    state: SiblingConflictState
    #: The conflicted files, at most ten; ``more`` counts the rest.
    files: list[str]
    more: int


class SiblingConflictsInfo(Model):
    """How a branch's head merges with the other open tasks' of its repo (see
    ``sibling_conflicts``). ``None`` on a branch when there is nothing to say."""

    #: The branch's own head is in the local repo. When it is not (a PR not
    #: fetched), nothing could be tried.
    head_known: bool
    #: Its PR is in review or ready to merge: the card says so loudly; for other
    #: tasks it is a quiet chip.
    prominent: bool
    conflicts: list[SiblingConflict]


class FetchedBranch(Model):
    branch_id: str
    #: ISO time its PR status was last looked up successfully (what the card
    #: shows may come from a lookup saved before a restart); ``None`` when it
    #: never has been.
    fetched_at: str | None
    #: Why the latest lookup failed (the status shown is then the last good
    #: one, as old as ``fetched_at``); ``None`` when it succeeded.
    error: str | None


class Snapshot(Model):
    #: The event version this was read at: events with a higher ``v``
    #: happened after it.
    version: int
    #: Seconds since the last polling pass that fetched anything.
    age: float | None
    repos: list[Repo]
    #: Every tracked branch, repos in name order, each repo's depth-first.
    branches: list[Branch]
    catalog: Catalog
    filters: list[FilterSpec]
    #: Open PRs of the user's that are not tracked branches.
    untracked: UntrackedPrs
    #: When each branch's PR status was last looked up (a branch with no lookup
    #: yet is left out). Cards say how old their data is by it; ``refreshed``
    #: events keep it current.
    fetched: list[FetchedBranch]
    #: What the cards, the Agents view and the Spend view show, as last worked
    #: out (``None``/empty until the server has done it once); events keep them
    #: current.
    extras: CardExtras | None
    agents: Agents | None
    proposals: ProposalList | None
    spend: list[Spend]
    #: Repos the user administers whose webhook is not working.
    webhooks: list[RepoWebhook]


# ---- the aggregate view (see aggregate.py) --------------------------------------

#: Who a task in flight can be waiting on (``Who`` without ``none``).
type WaitingOnKey = Literal["you", "agent", "auto", "ci", "others", "parked"]


class WaitingOn(Model):
    """The tasks in flight that are waiting on this one, at each sampled
    instant: the "next" lane's phases grouped by who the next action waits
    on."""

    key: WaitingOnKey
    #: The share (0..1) of the tasks in flight; ``None`` where no task was in
    #: flight. Across the keys the shares of an instant sum to 1.
    share: list[float | None]
    #: How many tasks that is.
    count: list[int]


class AggregateSamples(Model):
    """The instants every series of the aggregate view is sampled at: a
    snapshot of the tasks in flight at each (not an average over time)."""

    #: ISO time of each change of a task or lane, plus the window start and now.
    starts: list[str]
    #: How many tasks were in flight at each instant.
    inflight: list[int]


class PrMilestones(Model):
    """One PR of the user's and the UTC instants its lead times are measured
    between. The server does no calendar arithmetic (day, week and weekend
    are the viewer's time zone's): the client buckets and subtracts."""

    #: Lower-case ``owner/name``, and the PR's number, title and URL.
    repo: str
    number: int
    title: str
    url: str
    state: Literal["OPEN", "MERGED", "CLOSED"]
    opened: str
    #: When it was merged or closed; ``None`` while open.
    ended: str | None
    #: When the task began, if recorded, and how it was tied to this PR:
    #: ``id`` (the PR's recorded identity) or ``name`` (the branch name and
    #: the times, for a task that never recorded its PR).
    task_started: str | None
    matched_by: Literal["id", "name"] | None
    first_review_requested: str | None
    #: The first review by someone other than the author, and the first one
    #: at or after the first request.
    first_review: str | None
    first_review_after_request: str | None
    #: Lines the PR adds and deletes against its base (its parent branch for a
    #: stacked PR, so a stack's lines are not counted twice).
    additions: int
    deletions: int


class AggregateCoverage(Model):
    #: Task starts are recorded from this time on (when the stack DB began
    #: archiving removed branches); earlier tasks have no start unless their
    #: branch is still tracked.
    task_starts_since: str
    #: Tasks that have no PR (yet), so are only known from the stack DB.
    tasks_without_pr: int
    #: GitHub had more PRs than were fetched, or some were hidden (an
    #: organization the token is not authorized for).
    truncated: bool
    hidden: int


class AggregateNote(Model):
    label: str
    why: str


class AggregateLanePhase(Model):
    """The share of the tasks in flight (at each of ``mix.starts``) that had
    a span of this kind of lane ``lane`` then, and how many."""

    kind: LanePhaseKind
    #: An observed sub-status, used for project-defined Jira status names.
    state: str = ""
    share: list[float | None]
    count: list[int]


class AggregateLaneEvents(Model):
    """When (in the window) markers of this kind happened, on the tasks."""

    kind: LaneEventKind
    times: list[str]


class AggregateLane(Model):
    """A lane's layer of the aggregate view: how often its spans were on the
    tasks in flight, and its markers (see ``timeline_lanes.py``)."""

    lane: LaneId
    phases: list[AggregateLanePhase]
    events: list[AggregateLaneEvents]


class ActivityBucket(Model):
    """What agents called: a tool or a category of call, how many times, and
    the call time summed over them (so parallel calls add up past the wall
    time)."""

    name: str
    calls: int
    ms: int


class ActivityHour(Model):
    """The agent turns that started in one hour (UTC): their wall time in the
    parts that add up to it, and what they called. The viewer's time zone makes
    days of these."""

    #: ISO time the hour starts (UTC).
    t: str
    turns: int
    calls: int
    wall_ms: int
    #: Calls, less time blocked on you and waiting on subagents.
    tool_ms: int
    #: Waiting on subagents.
    delegated_ms: int
    #: Permission prompts and dialogs.
    blocked_ms: int
    #: The rest: thinking, streaming, API latency.
    model_ms: int
    tools: list[ActivityBucket]
    categories: list[ActivityBucket]


class AggregateActivity(Model):
    """What agents did in their turns (see ``agent_activity``), recorded by the
    Claude Code plugin: only hours with a turn are listed."""

    hours: list[ActivityHour]
    #: When the first turn was recorded, ``None`` before any: earlier turns are
    #: unknown, not absent.
    since: str | None


class EstimateParams(Model):
    """The estimator's hyperparameters (what backtesting tunes)."""

    half_life_weeks: float
    min_samples: int
    shrinkage: float


class EstimateStageAccuracy(Model):
    """How a backtest's predictions fared for one stage (``all`` for every)."""

    stage: str
    #: Predictions made, and how many were "unknown".
    n: int
    unknown: int
    #: The share of known predictions whose actual time left was at or under
    #: the p80 (the target is 0.8).
    coverage: float | None
    median_abs_error_seconds: float | None
    #: Median of p80 - p50, in working seconds.
    median_width_seconds: float | None
    #: Predictions for tasks still open (right-censored: their finish is not
    #: known yet), the coverage counting those already past their p80 as
    #: misses, and the mean pinball loss.
    censored: int
    coverage_adjusted: float | None
    loss: float | None


class ModelMetrics(Model):
    """One model's metrics on a backtest."""

    model: str
    overall: EstimateStageAccuracy
    by_stage: list[EstimateStageAccuracy]


class ChampionEvidence(Model):
    model: str
    points: int
    loss: float | None
    coverage: float | None


class EstimateChampion(Model):
    """The model that answers for a stage and why: ``margin`` is its loss
    advantage over the baseline (0: the baseline stays)."""

    stage: str
    model: str
    margin: float
    points: int
    evidence: list[ChampionEvidence]


class EstimateAblation(Model):
    """The pinball-loss change when a feature is taken out of ``model``
    (positive: worse without it, so signal; near zero or negative: noise)."""

    feature: str
    loss_with: float | None
    loss_without: float | None
    delta: float | None
    points: int


class ChampionChange(Model):
    stage: str
    previous: str
    model: str
    at: str


class ModelFitInfo(Model):
    model: str
    fitted_at: str
    trained_on: int


class EstimateRegime(Model):
    """A stage whose median duration moved between two windows."""

    stage: str
    weeks: int
    #: Recent median over the prior one, minus one (-0.4: 40% shorter).
    change: float
    recent_median_seconds: float
    prior_median_seconds: float
    n_recent: int
    n_prior: int


class EstimateBacktest(Model):
    ran_at: str
    params: EstimateParams
    overall: EstimateStageAccuracy
    by_stage: list[EstimateStageAccuracy]
    regime: list[EstimateRegime]
    #: Every model's metrics on the same test points (the baseline's are
    #: ``overall`` / ``by_stage`` above), the champion per stage and the
    #: ablation of the candidate features.
    models: list[ModelMetrics]
    champions: list[EstimateChampion]
    ablation_model: str
    ablation: list[EstimateAblation]


class EstimateAccuracy(Model):
    """The finish estimate's track record: the stored backtests, oldest
    first, and the shown estimates compared with the actual finishes."""

    #: The length of one working day, to show working seconds as days.
    working_day_seconds: float
    #: The parameters the live estimates use now (``None``: the defaults, no
    #: backtest yet).
    current: EstimateParams | None
    backtests: list[EstimateBacktest]
    #: Estimates shown so far, those whose task has finished since, and the
    #: share of those finished at or before their p80 instant.
    live_made: int
    live_finished: int
    live_coverage: float | None
    #: When the champion of a stage changed, oldest first, and when each
    #: learned model was last fitted.
    champion_changes: list[ChampionChange]
    fits: list[ModelFitInfo]


class Aggregate(Model):
    weeks: int
    window_start: str
    window_end: str
    #: When the cached GitHub history was last refreshed, and how many PRs
    #: were queried in that refresh.
    fetched_at: str
    refreshed: int
    #: The repo this is narrowed to (its name), ``None`` for all of them.
    #: Sample sizes shrink per repo: ``coverage`` says how many PRs.
    repo: str | None
    #: The PRs of (a little more than) the window, with their milestones.
    prs: list[PrMilestones]
    samples: AggregateSamples
    #: Who the tasks' Next waits on (the "next" lane, grouped).
    waiting_on: list[WaitingOn]
    #: Agent turns: time by kind and what they called (not status: activity).
    activity: AggregateActivity
    #: One layer per lane the aggregate counts (``timeline_lanes.LANE_LIST``
    #: without an ``aggregate_skip``), sampled at ``mix.starts``.
    lanes: list[AggregateLane]
    coverage: AggregateCoverage
    #: What could not be reconstructed or is approximated.
    notes: list[AggregateNote]
    #: The finish estimate's track record (``None`` where not computed).
    estimate: EstimateAccuracy | None = None


# ---- spend ------------------------------------------------------------------------


class SpendTokens(Model):
    """Tokens by kind; ``input`` is the uncached input."""

    input: int
    output: int
    cache_read: int
    cache_write_5m: int
    cache_write_1h: int


class SpendWindow(Model):
    label: str
    #: ISO time the window began.
    start: str
    calls: int
    tokens: SpendTokens
    #: Cost of the priced calls only.
    cost_usd: float
    unpriced_calls: int


class SpendModel(Model):
    model: str
    calls: int
    tokens: SpendTokens
    cost_usd: float
    unpriced_calls: int


class SpendTask(Model):
    """Spend attributed to one task through claims. ``task_id`` is ``None``
    for the spend no claim covers; ``repo`` and ``branch`` are ``None`` there
    and for a task that is no longer known. A call two tasks' claims cover at
    once is split evenly, so the figures are fractional."""

    task_id: str | None
    repo: str | None
    branch: str | None
    calls: float
    tokens: float
    cost_usd: float
    unpriced_calls: float


class UnpricedModel(Model):
    model: str
    calls: int


class AutonomousWindow(Model):
    label: str
    start: str
    runs: int
    cost_usd: float
    tokens: SpendTokens


class AutonomousTrigger(Model):
    trigger: AgentTrigger
    runs: int
    cost_usd: float


class AutonomousTask(Model):
    task_id: str
    repo: str | None
    branch: str
    runs: int
    cost_usd: float


class AutonomousSpend(Model):
    """What autonomous agent runs cost: exactly, from each run's own record
    (not estimated from transcripts like the interactive figures)."""

    windows: list[AutonomousWindow]
    by_trigger: list[AutonomousTrigger]
    by_task: list[AutonomousTask]


class SlackWindow(Model):
    label: str
    start: str
    sessions: int
    cost_usd: float


class SlackPurpose(Model):
    purpose: Literal["post", "bump", "reassign", "import"]
    sessions: int
    cost_usd: float


class SlackSpend(Model):
    """What the sessions that read or posted in Slack for toolbelt cost:
    exactly, from each session's own report. Not in the interactive figures."""

    windows: list[SlackWindow]
    by_purpose: list[SlackPurpose]


class SpendBucket(Model):
    """What one stretch of time cost."""

    #: ISO time the bucket starts (UTC).
    start: str
    #: Interactive sessions, estimated from transcripts.
    interactive_usd: float
    #: Autonomous runs that started in it, by what they were for: each run's
    #: own reported cost.
    resolve_conflicts_usd: float
    resolve_comments_usd: float
    fix_ci_usd: float


class SpendOverTime(Model):
    #: How long each bucket is, in hours (an hour for a one-day window, else a day).
    bucket_hours: int
    buckets: list[SpendBucket]


class Spend(Model):
    as_of: str
    #: When the transcripts were last read; ``None`` until the first read ends.
    ingested_at: str | None
    #: The window the by-model and by-task tables cover.
    breakdown_days: int
    windows: list[SpendWindow]
    by_model: list[SpendModel]
    by_task: list[SpendTask]
    #: Models with calls that have no price, so their cost is missing.
    unpriced_models: list[UnpricedModel]
    #: When claims began to be recorded (``None``: none yet).
    claims_since: str | None
    autonomous: AutonomousSpend
    slack: SlackSpend
    over_time: SpendOverTime


# ---- autonomous agents ------------------------------------------------------------


type AgentReasonCode = Literal[
    "disabled",
    "pr_not_open",
    "has_pr",
    "working",
    "deciding",
    "parked",
    "draft",
    "inactive",
    "claimed",
    "no_worktree",
    "worktree_dirty",
    "worktree_busy",
    "thrash",
    "runs_per_head",
    "task_runs_per_day",
    "task_usd_per_day",
    "global_usd_per_day",
    "global_usd_per_month",
    "auth",
    "screen_asleep",
    "screen_locked",
    "backoff",
]

type AgentTrigger = Literal[
    "resolve_conflicts",
    "resolve_comments",
    "fix_ci",
    "validate",
    "propose",
    "implement",
    "curate",
    "reflect",
    "work",
    "review",
    "act",
]
type ValidateResult = Literal["pass", "fail"]

type AgentRunState = Literal[
    "running",
    "succeeded",
    "failed",
    "timed_out",
    "cap_reached",
    "stopped",
    "abandoned",
    "deciding",
]


class AgentReason(Model):
    """Why an agent is not (or not yet) on a task, or on any task."""

    code: AgentReasonCode
    text: str
    #: ISO time it stops being true by itself, when it does.
    until: str | None


class AgentDecision(Model):
    """What the dispatcher concluded about one task whose next action is
    something an agent does. A reason of ``working`` means an agent is on it."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    repo: str
    branch: str
    trigger: AgentTrigger
    #: Everything one run would take on, in the order it works them
    #: (``trigger`` is the first).
    issues: list[AgentTrigger]
    #: ``None``: an agent may start on it now.
    reason: AgentReason | None
    decided_at: str
    #: A person can start a run by hand past ``reason``.
    can_override: bool
    #: A run was asked for by hand and has not started yet.
    starting: bool
    #: Why a run asked for by hand did not start (``None``: it did, or none
    #: was asked for).
    start_error: str | None


class AgentRunInfo(Model):
    run_id: str
    #: The branch's row id; the branch may be gone since.
    id: str
    #: ``None`` for a run that belongs to no repo (propose, curate, reflect).
    repo: str | None
    branch: str
    trigger: AgentTrigger
    #: Every issue the run was started for, in the order it works them
    #: (``trigger`` is the first); empty for a run of another job.
    issues: list[AgentTrigger]
    model: str
    state: AgentRunState
    started_at: str
    ended_at: str | None
    turns: int
    cost_usd: float
    #: The agent's own report of what it did.
    summary: str | None
    error: str | None
    #: What a working run is doing now, in a few words (``None``: nothing yet,
    #: or the run ended). Its turns and cost so far are in ``turns`` and
    #: ``cost_usd``.
    activity: str | None
    #: The work item the run is a chat for (``None``: not one).
    work_item_id: str | None
    #: A validate run's verdict on the branch (``None``: not a validate run, or
    #: it reported none).
    result: ValidateResult | None


class AgentLimitsInfo(Model):
    model: str
    run_usd: float
    run_turns: int
    run_timeout_seconds: int
    task_runs_per_head: int
    task_runs_per_day: int
    task_usd_per_day: float
    global_usd_per_day: float
    global_usd_per_month: float
    active_working_days: int


class AgentSpend(Model):
    """What agents have spent, against the global limits."""

    last_24_hours_usd: float
    this_month_usd: float


class AgentScreen(Model):
    awake: bool
    locked: bool


class Agents(Model):
    enabled: bool
    #: The switch for starting runs (off: a dry run).
    launching: bool
    #: Nothing launches runs yet: tasks are decided but none is started.
    dry_run: bool
    #: When the dispatcher last decided (``None``: not yet).
    ticked_at: str | None
    #: Why its last pass failed (``None``: it did not).
    error: str | None
    #: What stops every agent right now.
    blockers: list[AgentReason]
    limits: AgentLimitsInfo
    spend: AgentSpend
    #: ``None`` when the screen could not be read.
    screen: AgentScreen | None
    #: ``None`` until checked (it is not while agents are off).
    signed_in: bool | None
    decisions: list[AgentDecision]
    #: The most recent runs, newest first.
    runs: list[AgentRunInfo]


class AgentCaps(Model):
    """What a run of an agent may spend."""

    usd: float
    #: ``None``: not capped.
    turns: int | None
    timeout_seconds: int | None
    #: A cap on all of the agent's calls in 24 hours, when it has one.
    usd_per_day: float | None


class AgentDefinition(Model):
    """One kind of autonomous agent: what it does, may use, what starts it,
    which model and what it is told (``autonomous_agents.definitions``)."""

    #: The trigger name a run of it is recorded under.
    id: str
    name: str
    description: str
    #: ``None``: every tool not in ``tools_disallowed``.
    tools_allowed: list[str] | None
    tools_disallowed: list[str]
    #: It cannot change files or run commands.
    read_only: bool
    started_by: Literal["automatic", "on_demand", "daily"]
    started_text: str
    model: str
    caps: AgentCaps
    #: What each later turn of a chat may spend, when it differs from ``caps``.
    later_turn_caps: AgentCaps | None
    #: The instruction text as a template, when it is a fixed one.
    instructions: str | None
    #: What the instructions are built from, when ``instructions`` is ``None``.
    instructions_note: str | None


class AgentDefinitions(Model):
    definitions: list[AgentDefinition]


class CardFetchFailure(Model):
    """Why the dispatcher has no decision on a task: its PR could not be
    fetched in the last pass."""

    error: str
    #: ISO time fetching is tried again with a chance of working (GitHub's
    #: rate limit resets); ``None``: the next pass.
    retry_at: str | None


class CardAgent(Model):
    """What a task card says about the autonomous agents on one branch."""

    #: The branch's next action is something an agent does (``trigger`` says
    #: what); without it there is nothing for an agent to take.
    has_action: bool
    #: Why there is no decision: the PR could not be fetched, which is not the
    #: same as "nothing for an agent to do" (``has_action`` is false either way).
    fetch_failure: CardFetchFailure | None
    #: The decision was made on the PR's saved lookup because GitHub could not
    #: be asked (merge conflicts only): how many seconds old that lookup is.
    from_saved_lookup_seconds: float | None
    trigger: AgentTrigger | None
    #: Everything one run would take on, in the order it works them (empty
    #: without an action).
    issues: list[AgentTrigger]
    #: Why no agent is on the task (``working``: one is); ``None`` with an
    #: action: one may start on it.
    reason: AgentReason | None
    #: A person can start a run by hand past ``reason``.
    can_override: bool
    #: A run was asked for by hand and has not started yet.
    starting: bool
    #: Why a run asked for by hand did not start.
    start_error: str | None
    #: The branch's most recent run, if it has had one.
    latest_run: AgentRunInfo | None
    runs: int
    #: The branch's runs, newest first (``latest_run`` is the first), at most
    #: ``card_extras.RECENT_RUNS``.
    recent_runs: list[AgentRunInfo]
    validation: CardValidation


class CardValidation(Model):
    """Where a task stands on "validate, personal review, publish"
    (``docs/personal-review.md``)."""

    #: The task has no PR, so a validate run can be started on it by hand.
    can_validate: bool
    #: A validate run ended and nothing since sent the task back: the task
    #: reads Personal review.
    validated: bool
    #: The latest validate run's verdict.
    result: ValidateResult | None
    #: The PR is being opened after an approval.
    opening_pr: bool
    #: Why the PR could not be opened after an approval.
    notice: str | None


class CardSpend(Model):
    """What a task has cost, over all the spend on record."""

    #: Interactive sessions, estimated from their transcripts at list prices.
    interactive_usd: float
    #: Calls with no price (so ``interactive_usd`` is low by their cost).
    interactive_unpriced_calls: float
    #: Autonomous runs, as each run's own reported cost.
    autonomous_usd: float
    autonomous_runs: int


class LaneEvent(Model):
    t: str
    kind: LaneEventKind
    #: What the tooltip adds (who, which run, which claim).
    detail: str


class LanePhase(Model):
    start: str
    #: ``None``: still going (the track draws it to now).
    end: str | None
    kind: LanePhaseKind
    detail: str
    #: The lane's own sub-status of the span (a claim: its holder's state;
    #: ``""``: the lane has none).
    state: str = ""


class TimelineLane(Model):
    """One lane of a card's timeline (see ``timeline_lanes.py``): what that
    source recorded, or GitHub's timeline of the PR gave, for the branch."""

    lane: LaneId
    events: list[LaneEvent]
    phases: list[LanePhase]


class CardEstimate(Model):
    """When a task is estimated to be finished (merged): a median and a p80
    as UTC instants, or unknown. Working-time arithmetic is the server's (the
    working hours are in its config); the client formats the instants."""

    #: ``False``: not enough history; no instant is given.
    known: bool
    #: The stage the task is in (a kind of its Next).
    stage: str
    finish_p50: str | None
    finish_p80: str | None
    #: The stage has lasted longer than any in the history.
    overdue: bool
    #: The stages after this one are not in the estimate.
    partial: bool
    #: Which fallback answered (``reviewer+size``, ``stage``, ``global``, ...).
    level: str
    #: The history samples it is based on.
    n: int
    explanation: str
    #: The model that answered (the champion for the stage, else the baseline).
    model: str


class EstimateFactor(Model):
    """A group the baseline scaled the estimate by."""

    dim: str
    value: str
    n: int
    raw: float
    shrunk: float


class ModelForecast(Model):
    """One model's answer for a task: the finish as UTC instants (``None``:
    it has no answer), its explanation, and what it learned that matters here
    (``details``: the baseline's factors and level, the regression's biggest
    contributions, the hazard's shape and coefficients, the trees'
    importances)."""

    model: str
    champion: bool
    known: bool
    finish_p50: str | None
    finish_p80: str | None
    level: str
    n: int
    explanation: str
    details: dict[str, Any]


class ModelAccuracy(Model):
    """A model's recent record: on the latest backtest's points for the stage
    (``all``: every stage), and when it was last fitted."""

    model: str
    points: int
    coverage: float | None
    loss: float | None
    median_abs_error_seconds: float | None
    trained_on: int | None
    fitted_at: str | None
    #: Pinball loss relative to the baseline's (1: as good; below 1: better).
    loss_vs_baseline: float | None


class PathStage(Model):
    """A stage that typically follows, from the reference class: the share of
    similar tasks that went through it and its working time per task."""

    stage: str
    share: float
    p50_seconds: float
    p80_seconds: float


class ParentWait(Model):
    """The wait for the parent a stacked task is blocked on: the parent's own
    finish, and the combined finish (the later of the two, plus what usually
    follows a parent landing)."""

    task_key: str
    #: ``unknown``: the parent has no estimate, so the child's is "at least".
    parent_known: bool
    parent_p50: str | None
    parent_p80: str | None
    combined_p50: str | None
    combined_p80: str | None


class SimilarTask(Model):
    """A past stage like this one (the reference class)."""

    task_key: str
    stage: str
    reviewer: str
    seconds: float
    tail_seconds: float | None
    ended_at: str


class EstimateBreakdown(Model):
    """What the card's popup shows for one task."""

    id: str
    stage: str
    #: The model that answers the card, and why (``champion of wait_review: 12%
    #: better than the baseline on 41 points``, or the baseline staying).
    champion: str
    champion_reason: str
    models: list[ModelForecast]
    accuracy: list[ModelAccuracy]
    path: list[PathStage]
    parent: ParentWait | None
    factors: list[EstimateFactor]
    similar: list[SimilarTask]


class SetParentInfo(Model):
    """Where a branch hangs in its stack, and a change of that in flight."""

    #: Its recorded parent: a tracked branch or the trunk.
    parent: str
    #: The trunk its stack hangs off (not a tracked branch): a branch can be
    #: moved onto it.
    trunk: str
    #: The parent being set now (``None``: no change is running). The change
    #: runs in the background; the card reads it as in progress until done.
    setting: str | None
    #: Why the last change failed, as the command said it (``None``: it did
    #: not, or none was tried since the page started).
    notice: str | None


class BehindBaseInfo(Model):
    """How far a branch is behind its base branch, and a sync with it in flight."""

    #: The base branch the stack hangs off, as the stack records it (``main``).
    base: str
    #: Commits of ``origin/<base>`` the branch does not contain (as of the last
    #: fetch, which the page repeats every few minutes while it is open).
    behind: int
    #: `toolbelt git sync --merge-base-branch` is running for it. It runs in the
    #: background; the card reads it as in progress until done.
    syncing: bool
    #: Why the last sync failed, as the command said it (``None``: it did not,
    #: or none was tried since the page started).
    notice: str | None


type WorktreeOperation = Literal[
    "rebase", "merge", "cherry_pick", "revert", "bisect", "am"
]


class WorktreeGitState(Model):
    """What git says about a branch's checked-out worktree: the operation it is
    stopped in the middle of, the changes not committed, and where it stands
    against its upstream. Independent of who holds the worktree."""

    #: The operation in progress (``None``: none).
    operation: WorktreeOperation | None
    #: Files in a merge conflict.
    conflicted: int
    #: Files with a change in the index.
    staged: int
    #: Files modified in the working tree and not staged.
    modified: int
    #: Files deleted (staged or not).
    deleted: int
    #: Files renamed (staged).
    renamed: int
    untracked: int
    #: Commits ahead of and behind the upstream branch (``None``: it has none).
    ahead: int | None
    behind: int | None


class RemoveInfo(Model):
    """What removing a branch does to its stack, and a removal in flight."""

    #: Its recorded parent, which its children are moved onto (``None``: none
    #: is recorded, and the command refuses a branch that has children).
    parent: str | None
    #: The branches stacked directly on it, by full name.
    children: list[str]
    #: A removal is running now. It runs in the background; the card reads it as
    #: in progress until done (after which the branch is gone).
    removing: bool
    #: Why the last removal failed, as the command said it (``None``: it did
    #: not, or none was tried since the page started).
    notice: str | None


class ReviewProgress(Model):
    """How much of a branch's diff against its base is viewed in the Review
    view (the numbers its top bar shows)."""

    #: What the diff is against (the branch's parent).
    base: str
    files: int
    viewed_files: int
    #: Lines of the files not yet viewed.
    added: int
    deleted: int
    #: Lines of every changed file, and of those not yet viewed.
    total_lines: int
    remaining_lines: int


class BranchExtras(Model):
    """The parts of a task card that do not come with its PR status."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    #: The lanes with something to draw, in the catalog's lane order.
    lanes: list[TimelineLane]
    #: The latest state of the lanes this payload knows (the agent runs and the
    #: task's Jira status); the rest are in the branch's status.
    lane_states: list[LaneState]
    agent: CardAgent
    spend: CardSpend
    #: When the task is estimated to finish (``None``: no PR to estimate).
    estimate: CardEstimate | None = None
    #: Its stack parent and a change of it in flight (``None``: the stack DB
    #: has no parent recorded for it).
    set_parent: SetParentInfo | None = None
    #: What removing it does and a removal in flight (``None``: the stack DB
    #: has no parent recorded for it).
    remove: RemoveInfo | None = None
    #: How far it is behind the base branch (``None``: not counted yet, or no
    #: parent recorded for it).
    behind_base: BehindBaseInfo | None = None
    #: How much of its diff against its parent is viewed in the Review view
    #: (``None``: no diff to review, or not worked out yet).
    review_progress: ReviewProgress | None = None
    #: The state of its worktree (``None``: it has no worktree, or it was not
    #: read yet).
    worktree_state: WorktreeGitState | None = None


class CardExtras(Model):
    branches: list[BranchExtras]
    #: When the autonomous agents last decided every task (``None``: not yet).
    agents_decided_at: str | None
    #: When the session transcripts were last read for spend (``None``: not yet).
    spend_read_at: str | None


class ParkRequest(Model):
    """The body of ``POST /api/park``: park the branch's task."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    until: ParkUntil
    #: ``time``: when the park ends (an ISO instant in the future).
    at: str | None = None
    #: ``pr_merged`` / ``task_done``: the row id of the awaited branch.
    target: str | None = None
    note: str = ""


class UnparkRequest(Model):
    """The body of ``POST /api/unpark``."""

    #: The branch's row id (see ``Branch.id``).
    id: str


class MergeRequest(Model):
    """The body of ``POST /api/merge``: land the branch's PR."""

    #: The branch's row id (see ``Branch.id``).
    id: str


class MergeQueueRequest(Model):
    """The body of ``POST /api/merge/queue`` and ``/api/merge/unqueue``."""

    #: The branch's row id (see ``Branch.id``).
    id: str


class AcknowledgeRequest(Model):
    """The body of ``POST /api/acknowledge``: the user has read the comments a
    merged PR received."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    #: The PR's number: a removed branch's card (``Branch.removed``) is found
    #: by it, since the branch is no longer tracked.
    pr_number: int | None = None


class SetParentRequest(Model):
    """The body of ``POST /api/set-parent``: repoint the branch's stack parent
    (`toolbelt git set-parent`)."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    #: The branch to set as its parent, by full name: another tracked branch of
    #: its repo or the trunk.
    parent: str


class SyncBaseRequest(Model):
    """The body of ``POST /api/sync-base``: merge the base branch into the
    branch's stack and push (`toolbelt git sync --merge-base-branch`)."""

    #: The branch's row id (see ``Branch.id``).
    id: str


class RemoveBranchRequest(Model):
    """The body of ``POST /api/remove-branch``: remove the branch, its worktree
    and its stack entry (`toolbelt git remove`)."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    #: Discard uncommitted changes in its worktree (`--force`); without it the
    #: command refuses a worktree that has any.
    force: bool = False
    #: The comment left when its open PR is closed (`--reason`).
    reason: str | None = None


class RefreshRequest(Model):
    """The body of ``POST /api/refresh``: look the branch's PR up again now."""

    #: The branch's row id (see ``Branch.id``).
    id: str


class RefreshAccepted(Model):
    """The answer to ``POST /api/refresh``: the branch is being looked up again
    in the background (its card's age moves when the lookup arrives)."""

    refreshing: bool


class DecisionOptionInfo(Model):
    id: str
    title: str
    #: What picking it means: always shown.
    summary: str
    #: More context, shown on request.
    context: str
    benefits: str
    costs: str
    risks: str


class DecisionRecommendationInfo(Model):
    option_id: str | None
    reasoning: str


class DecisionPointInfo(Model):
    id: str
    title: str
    context: str
    options: list[DecisionOptionInfo]
    recommendation: DecisionRecommendationInfo | None


class DecisionAnswerInfo(Model):
    point_id: str
    option_id: str | None
    text: str


class DecisionInfo(Model):
    """A question an agent asked about a task, and the user's answer once given."""

    id: str
    branch: str
    #: ``interactive`` or ``autonomous``.
    proposer: Literal["interactive", "autonomous"]
    session_id: str | None
    #: The autonomous run that asked (its chat), or None.
    run_id: str | None
    title: str
    points: list[DecisionPointInfo]
    status: DecisionStatus
    answers: list[DecisionAnswerInfo]
    created_at: str
    answered_at: str | None
    #: When the answer reached the agent (``None``: not yet, or not answered).
    delivered_at: str | None


class DecisionList(Model):
    """The decisions about one branch's task, oldest first."""

    decisions: list[DecisionInfo]


class DecisionAnswerRequest(Model):
    """The body of ``POST /api/decisions/answer``: one answer per point, each an
    option, words, or both."""

    decision_id: str
    answers: list[DecisionAnswerInfo]


class DecisionDeleteRequest(Model):
    decision_id: str


class ProposalEvidence(Model):
    quote: str
    url: str
    author: str
    date: str


class ProposalContentInfo(Model):
    """What the proposer wrote: enough to decide on without opening the source."""

    title: str
    summary: str
    problem: str
    why_now: str
    evidence: list[ProposalEvidence]
    approach: str
    acceptance_criteria: list[str]
    risks: list[str]
    size: Literal["S", "M", "L"]
    confidence: Literal["low", "medium", "high"]
    repo: str
    related: list[str]
    on_approve: str


type ProposalStatus = Literal["pending", "approved", "rejected"]
type ProposalTag = Literal[
    "not_relevant", "too_big", "already_done", "wrong_repo", "low_value", "unclear"
]


class ProposalInfo(Model):
    """Work an agent proposed. A proposal is never deleted: a decided one stays,
    with its decision, and the page hides it unless history is shown."""

    id: str
    #: The MCP system it came from and what in it prompted it.
    source: str
    source_ref: str
    source_url: str
    content: ProposalContentInfo
    status: ProposalStatus
    created_at: str
    decided_at: str | None
    decision_reason: str
    decision_tags: list[ProposalTag]
    #: The ticket and branch the worker made of an approved proposal.
    task_key: str | None
    branch: str | None
    #: What the worker is doing with an approved proposal, in a few words
    #: (``None``: nothing yet, or not approved).
    work: str | None
    #: The proposer run that wrote it, and the worker run on the approved
    #: proposal (``None``: none yet): their conversations.
    run_id: str | None
    worker_run_id: str | None


class ProposalGuidelines(Model):
    """What the proposer is told the user wants, learned from the decisions."""

    body: str
    #: ``curator`` or ``user``.
    author: Literal["curator", "user"]
    decisions_seen: int
    created_at: str


class ProposalList(Model):
    """The Proposals view: every proposal, oldest first, and what the proposer
    is doing."""

    proposals: list[ProposalInfo]
    #: At most this many wait for a decision at once.
    max_pending: int
    #: What the proposer is doing or why it is not, in a sentence.
    proposer: str
    #: The tags a rejection may carry.
    tags: list[ProposalTag]
    #: The guidelines the proposer is given now (``None``: none written yet).
    guidelines: ProposalGuidelines | None


class SelfAct(Model):
    """The act run that carries out a finding's recommendation (the latest run
    of its chat)."""

    run_id: str
    state: AgentRunState
    #: The agent's report of what it changed or why it did not act.
    summary: str | None
    error: str | None
    started_at: str
    ended_at: str | None
    #: Acting on the finding again is allowed (the last run failed or stopped).
    can_retry: bool


class SelfFinding(Model):
    """One daily self-review: a report on how the system behaved over a
    period (what worked well, what did not), with a recommendation (markdown)."""

    id: str
    #: When it was written: the end of the period.
    created_at: str
    period: str
    worked_well: list[str]
    did_not_work: list[str]
    recommendation: str
    #: The run that wrote it: its conversation.
    run_id: str | None
    model: str
    #: The act run on its recommendation (``None``: not acted on).
    act: SelfAct | None


class SelfReview(Model):
    """The Self view: the findings, newest first, and what the daily review is
    doing."""

    findings: list[SelfFinding]
    #: What the review is doing or why it is not, in a sentence.
    status: str
    #: A review is running now.
    running: bool
    #: The last review's start, state, error and run (``None``: none yet).
    last_run_at: str | None
    last_run_state: AgentRunState | None
    last_run_error: str | None
    last_run_id: str | None
    #: When the next review is due by itself (``None``: none has run yet).
    next_run_at: str | None
    cadence_hours: int


class SelfRunAccepted(Model):
    """The answer to ``POST /api/self/run``: the review started."""

    run_id: str


class ProposalGuidelinesRequest(Model):
    """The body of ``POST /api/proposals/guidelines``: a new version."""

    body: str


class ProposalApproveRequest(Model):
    proposal_id: str


class ProposalRejectRequest(Model):
    """The body of ``POST /api/proposals/reject``: the reason and tags are
    optional."""

    proposal_id: str
    reason: str
    tags: list[ProposalTag]


class SlackPerson(Model):
    """Someone who can be asked to review: Slack display name and user ID."""

    id: str
    name: str


class SlackPrRef(Model):
    """A PR named in a Slack message: ``repo`` is ``owner/name``, lower case."""

    repo: str
    number: int
    #: Who is asked about this PR, when not the message's ``assignee_id`` (a post
    #: of several PRs can ask a different person about each).
    assignee_id: str | None = None


class SlackChannel(Model):
    """A channel a PR can be posted to: its ID and, when the config names it,
    its name."""

    id: str
    name: str | None


class SlackDraftPr(Model):
    repo: str
    number: int
    url: str
    title: str
    additions: int
    deletions: int
    #: The branch's row id (see ``Branch.id``).
    branch_id: str
    #: The channel the PR goes to: the one its repo is configured with unless
    #: the draft was asked for another.
    channel: str
    #: Who the draft asks about this PR.
    assignee: SlackPerson | None
    #: The message is about this PR. A post lists every PR that could be in it
    #: (across stacks and repos); one that is not ``included`` is shown
    #: unchecked (not part of the stack the dialog was opened from, or an agent
    #: holds its task: ``next`` says so).
    included: bool
    #: Where the PR stands, for the dialog to show beside its checkbox.
    pr: PrState
    ci: CiState
    review: ReviewState
    open_comments: int
    has_conflicts: bool
    #: The branch's next action: "With an agent" or "Autonomous agent" (with
    #: ``would_be`` the action it replaced) when an agent holds the task.
    #: ``None`` while its status is not loaded.
    next: NextActionInfo | None
    #: Posting the PR publishes it first (compresses it, marks a draft ready):
    #: its card reads Publish PR. Not so for one an agent holds.
    needs_publish: bool


class SlackDraftSelection(Model):
    """One PR of the post the dialog shows, as the user left it."""

    repo: str
    number: int
    #: Whether the message covers the PR.
    included: bool
    #: The channel to post it in (``None``: its repo's channel).
    channel: str | None = None
    #: Who is asked about it (``None``: the rules choose, one person per stack).
    assignee_id: str | None = None


class SlackDraftRequest(Model):
    """The body of ``POST /api/slack/draft``: the message to post or bump the
    branch's PR, as toolbelt would write it."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    #: Ask this person instead of the one the rules chose (``None``: the rules).
    assignee_id: str | None
    #: A post: every PR the dialog lists, as the user left it. ``None``: the
    #: dialog's first draft, which checks the PRs of the branch's stack that are
    #: ready (the draft lists the others, unchecked).
    selection: list[SlackDraftSelection] | None = None
    #: Ask someone else to review the branch's PR, in the thread it was posted
    #: in: allowed whenever it has been posted, not only once a bump is due.
    reassign: bool = False


class SlackDraftGroup(Model):
    """The message for one channel: a post is one message per channel, however
    many PRs and stacks it covers."""

    channel: SlackChannel
    #: Empty while no PR of the channel is ``included``.
    text: str
    #: Who the message asks first (``None``: nobody, or no PR included).
    assignee: SlackPerson | None
    #: Who else can be asked in this channel.
    candidates: list[SlackPerson]
    #: The PRs of this channel, included or not.
    prs: list[SlackDraftPr]


class SlackDraft(Model):
    """Messages waiting for the user to confirm. The text shows a person as
    ``@name``; it becomes a real Slack mention when sent."""

    kind: Literal["post", "bump", "reassign"]
    #: A post has a group for every channel that has a PR; a bump or a
    #: reassignment has one, the thread's.
    groups: list[SlackDraftGroup]
    #: Every channel a PR can be moved to (from the config, never from the
    #: client).
    channels: list[SlackChannel]
    #: A bump is a reply under this message (``None`` for a post).
    thread_ts: str | None
    #: Link to that message in Slack (``None`` for a post, or when the config
    #: has no ``workspace``).
    thread_link: str | None


class SlackPostGroup(Model):
    """The confirmed (possibly edited) message for one channel and the PRs it
    covers. ``channel`` must be one the config lists (a bump or reassignment:
    the one its thread is in)."""

    channel: str
    text: str
    assignee_id: str | None
    prs: list[SlackPrRef]


class SlackSendRequest(Model):
    """The body of ``POST /api/slack/send``: post the confirmed (possibly
    edited) messages, one per channel, and record them."""

    id: str
    kind: Literal["post", "bump", "reassign"]
    thread_ts: str | None
    groups: list[SlackPostGroup]


class SlackPublishRequest(SlackSendRequest):
    """The body of ``POST /api/slack/publish``: publish the PRs of ``groups``
    that are not ready yet, and when ``post_in_slack`` post the confirmed
    messages as well. Without a post only ``id`` matters (the one PR of that
    branch is published)."""

    kind: Literal["post", "bump", "reassign"] = "post"
    thread_ts: str | None = None
    groups: list[SlackPostGroup] = []
    post_in_slack: bool = True


class SlackAccepted(Model):
    """The answer to ``POST /api/slack/send``: the message is being posted in
    the background. Its PRs read ``posting`` until it is done; then they read
    posted, or carry a ``notice`` saying why not."""

    prs: list[SlackPrRef]


class AgentsEnabled(Model):
    """The body of ``POST /api/agents/enabled``."""

    enabled: bool


class AgentStart(Model):
    """The body of ``POST /api/agents/start``: start a run by hand."""

    #: The branch's row id (see ``AgentDecision.id``).
    id: str


class RunUsage(Model):
    """Tokens of one model response, or the total of a run."""

    input: int
    output: int
    cache_read: int
    cache_creation: int


class EntryBase(Model):
    """What every entry of a run's conversation has: one row, or one block of
    one row, of the run's Claude session transcript."""

    #: Position in the whole conversation: stable, 0-based, and only ever grows
    #: (a later entry never changes another's index).
    index: int
    at: str | None
    #: The transcript row's ``uuid`` (``None``: the row has none).
    uuid: str | None
    #: The row belongs to a subagent's own conversation, not the run's.
    sidechain: bool
    #: The source JSON the entry was made from, so nothing the harness wrote is
    #: hidden (a ``tool`` entry's is ``{"use": ..., "result": ...}``). ``system``
    #: entries leave it out: their ``data`` is the source.
    raw: Any


class PromptEntry(EntryBase):
    """A user turn: the task the run was started with, an answer to its
    question, or a message sent from the chat."""

    kind: Literal["prompt"]
    text: str
    #: ``text`` is this many characters: the page folds it, the server never
    #: clips it.
    text_length: int
    origin: Literal["task", "answer", "user", "subagent"]
    #: Images in the turn (their data is in ``raw``).
    images: int


class AssistantEntryBase(EntryBase):
    """Entries of the model's own response."""

    #: The response the block belongs to: blocks of one response share it, and
    #: its ``usage``.
    message_id: str | None
    model: str | None
    usage: RunUsage | None
    stop_reason: str | None


class TextEntry(AssistantEntryBase):
    kind: Literal["text"]
    text: str
    text_length: int


class ThinkingEntry(AssistantEntryBase):
    kind: Literal["thinking"]
    text: str
    text_length: int
    #: The transcript holds a signature and no text: the model's thinking is
    #: not readable.
    redacted: bool


class BashDetail(Model):
    tool: Literal["Bash"]
    command: str
    description: str | None
    timeout: int | None
    run_in_background: bool


class ReadDetail(Model):
    tool: Literal["Read"]
    file_path: str
    offset: int | None
    limit: int | None


class EditDetail(Model):
    """The two strings of an edit, to show as a diff."""

    tool: Literal["Edit"]
    file_path: str
    old_string: str
    new_string: str
    replace_all: bool


class WriteDetail(Model):
    tool: Literal["Write"]
    file_path: str
    content: str


class GrepDetail(Model):
    tool: Literal["Grep"]
    pattern: str
    path: str | None
    glob: str | None


class GlobDetail(Model):
    tool: Literal["Glob"]
    pattern: str
    path: str | None


type ToolDetail = Annotated[
    BashDetail | ReadDetail | EditDetail | WriteDetail | GrepDetail | GlobDetail,
    Field(discriminator="tool"),
]


class ToolEntry(AssistantEntryBase):
    """A tool call with what came back, joined by ``tool_use_id``. It is
    re-sent at the same ``index`` when its result arrives."""

    kind: Literal["tool"]
    tool_use_id: str
    name: str
    #: The call's whole input.
    input: dict[str, Any]
    #: The call in a line (the command, the file, the pattern).
    summary: str
    #: The fields worth showing for the tools toolbelt knows (``None``: another
    #: tool: ``input`` is all there is).
    detail: ToolDetail | None
    #: The text of the result (``None``: none yet, see ``pending``).
    result: str | None
    result_length: int
    #: Image blocks in the result (their data is in ``raw``).
    result_images: int
    result_at: str | None
    is_error: bool
    pending: bool


class SystemEntry(EntryBase):
    """What the harness added around the conversation: the session's setup
    (environment, model, instructions, budget), a compaction, a queued message,
    the session title, its running cost. ``subtype`` says which."""

    kind: Literal["system"]
    subtype: str
    data: Any


class OtherEntry(EntryBase):
    """A row this server does not know: kept whole in ``raw``."""

    kind: Literal["other"]
    #: The row's ``type`` (``None``: it has none, or it could not be parsed).
    row_type: str | None


type ConversationEntry = Annotated[
    PromptEntry | TextEntry | ThinkingEntry | ToolEntry | SystemEntry | OtherEntry,
    Field(discriminator="kind"),
]


class RunHeader(Model):
    """One run, as the chat's header shows it. A chat is a session: its first
    run did the job, each later one is a turn the user (or an answer to its
    question) continued it with."""

    run_id: str
    #: The branch's row id; the branch may be gone since.
    id: str
    #: ``None`` for a run that belongs to no repo (propose, curate, reflect).
    repo: str | None
    branch: str
    #: The job (``trigger``): what the run was started for.
    job: AgentTrigger
    #: Which run this one continues (``None``: it is the first).
    resumed_from: str | None
    #: The work item the chat was started from (``None``: not from one).
    work_item_id: str | None
    model: str
    state: AgentRunState
    started_at: str
    ended_at: str | None
    duration_seconds: float | None
    cost_usd: float
    turns: int
    tokens: RunUsage
    session_id: str | None
    worktree: str | None
    pr_url: str | None
    #: The claim the run holds on its task while it works (``None``: it ended).
    claim: str | None
    #: Why it ended short of finishing: ``max_turns``, ``max_budget``,
    #: ``timeout``, ``stopped``, ``error`` (``None``: it finished, or works).
    stop_reason: str | None
    summary: str | None
    error: str | None
    activity: str | None


class Conversation(Model):
    """A run's chat: every run of its session, in order, and a window of the
    session transcript's entries."""

    #: The run asked for.
    run: RunHeader
    #: Every run of the session, oldest first, ``run`` among them.
    runs: list[RunHeader]
    session_id: str | None
    #: Some run of the session is working: more entries may come.
    running: bool
    #: A message can be sent now: nothing of the session is working, and it
    #: has a session of an agent's job to continue. A send is still refused
    #: after the fact (``run_message_failed``) when the task's worktree is gone
    #: or held, or a spend limit is reached.
    can_message: bool
    #: Why not (``None``: it can).
    cannot_message: str | None
    #: Entries of the whole conversation, so the page knows how many it lacks.
    total: int
    #: There are entries before the first one returned: ask again with
    #: ``before=<its index>``.
    has_earlier: bool
    entries: list[ConversationEntry]


class RunMessage(Model):
    """The body of ``POST /api/agents/runs/{run_id}/messages``."""

    text: str


class RunMessageAccepted(Model):
    """The message is being sent in the background: its prompt arrives as a
    ``run_conversation`` entry, a failure as ``run_message_failed``."""

    run_id: str
    sending: Literal[True]


class AgentsLaunching(Model):
    """The body of ``POST /api/agents/launching``."""

    launching: bool


# ---- server-sent events ---------------------------------------------------------


class HelloEvent(Model):
    """Sent on connect: the current version (a client that last saw another
    one missed something) and how stale the cache is."""

    type: Literal["hello"]
    v: int
    age: float | None
    #: Which build of the page the server serves now (``None``: none built). A
    #: page that runs another one has been left open across an update.
    build: str | None


class StatusEvent(Model):
    """A branch's status changed (also sent for every branch stacked on it:
    its next action depends on this one's PR)."""

    type: Literal["status"]
    v: int
    branch_id: str
    status: LiveStatus
    #: Its PR's standing in Slack, which changes with the PR (a review means
    #: no bump) and with time (a bump falls due): ``None`` when Slack is off.
    slack: SlackInfo | None
    #: Its PR's standing in the merge queue, which changes with its CI and
    #: reviews: ``None`` when there is nothing to say.
    merge_queue: MergeQueueInfo | None
    #: Its merge conflicts with the other open tasks, which change with their
    #: heads.
    sibling_conflicts: SiblingConflictsInfo | None


class TaskEvent(Model):
    type: Literal["task"]
    v: int
    branch_id: str
    task: TaskLive


class StructureEvent(Model):
    """The stack DB was written: the client re-fetches the snapshot."""

    type: Literal["structure"]
    v: int


class RefreshedEvent(Model):
    """A polling pass finished: the branches it looked up (changed or not)
    and when, which their cards say they are as old as."""

    type: Literal["refreshed"]
    v: int
    fetched: list[FetchedBranch]


class ExtrasEvent(Model):
    """What the task cards show beyond their PR status changed."""

    type: Literal["extras"]
    v: int
    extras: CardExtras


class WebhooksEvent(Model):
    """Which administered repos have a webhook that is not working changed."""

    type: Literal["webhooks"]
    v: int
    webhooks: list[RepoWebhook]


class AgentsEvent(Model):
    """The autonomous agents' state changed (what the Agents view shows)."""

    type: Literal["agents"]
    v: int
    agents: Agents


class ProposalsEvent(Model):
    """The proposals changed (what the Proposals view shows)."""

    type: Literal["proposals"]
    v: int
    proposals: ProposalList


class SelfReviewEvent(Model):
    """The self-review changed (what the Self view shows)."""

    type: Literal["self_review"]
    v: int
    self_review: SelfReview


class SpendEvent(Model):
    """The spend ledger was read again: the Spend view's data for each of its
    windows (a one-, seven- and thirty-day breakdown)."""

    type: Literal["spend"]
    v: int
    spend: list[Spend]


class RunConversationEvent(Model):
    """A run that is working said or did something, or ended: the entries of
    its conversation from ``from_index`` on replace the page's own (a ``tool``
    entry that was pending comes again at the same index with its result)."""

    type: Literal["run_conversation"]
    v: int
    #: The run that works (or ended).
    run_id: str
    #: Every run of the session: a page showing any of them takes the entries.
    run_ids: list[str]
    session_id: str
    from_index: int
    entries: list[ConversationEntry]
    #: Entries in the whole conversation now.
    total: int
    running: bool
    run: RunHeader


class RunMessageFailedEvent(Model):
    """A message sent to a run could not be delivered: why."""

    type: Literal["run_message_failed"]
    v: int
    run_id: str
    reason: str


type ReviewVerdict = Literal["approve", "request_changes", "comment"]


class ReviewSubmitEvent(Model):
    """A review submitted from the Review view began (``started``), was posted
    (``done``; ``url`` is where, for a PR) or was not (``failed``, and
    ``reason`` says why). The comments are gone after ``done`` and kept
    after ``failed``."""

    type: Literal["review_submit"]
    v: int
    repo_id: int
    #: The branch the Review view showed (its ``head``).
    head: str
    state: Literal["started", "done", "failed"]
    reason: str | None
    url: str | None


class ReviewCommentEvent(Model):
    """A comment on a branch's diff changed where it is on its way to an
    answer (see ``ReviewComment.state``): the page reads the branch's comments
    again."""

    type: Literal["review_comment"]
    v: int
    repo_id: int
    #: The branch the Review view showed (its ``head``).
    head: str


class ReviewViewedEvent(Model):
    """A branch's Viewed marks changed: an open Review view of it reads them
    again."""

    type: Literal["review_viewed"]
    v: int
    repo_id: int
    #: The branch the Review view showed (its ``head``).
    head: str


class UntrackedEvent(Model):
    """The list of open PRs that toolbelt does not track changed."""

    type: Literal["untracked"]
    v: int
    untracked: UntrackedPrs


class ClaimPatch(Model):
    branch_id: str
    claim: BranchClaim
    #: Re-derived with the claim: whether it is "With an agent" changes the
    #: next action.
    status: LiveStatus


class ClaimsEvent(Model):
    """Claims changed on some branches. Lists those and the branches stacked
    on them (their next action follows the parent's)."""

    type: Literal["claims"]
    v: int
    branches: list[ClaimPatch]


type ServerEvent = Annotated[
    HelloEvent
    | StatusEvent
    | TaskEvent
    | ClaimsEvent
    | StructureEvent
    | RefreshedEvent
    | UntrackedEvent
    | ExtrasEvent
    | WebhooksEvent
    | AgentsEvent
    | ProposalsEvent
    | SelfReviewEvent
    | SpendEvent
    | WorkEvent
    | WorkFailedEvent
    | RunConversationEvent
    | RunMessageFailedEvent
    | ReviewSubmitEvent
    | ReviewCommentEvent
    | ReviewViewedEvent,
    Field(discriminator="type"),
]


# ``Snapshot`` names models defined after it.
Snapshot.model_rebuild()


# --- Diff review ------------------------------------------------------------


class FileReviewInfo(Model):
    """A changed file of a branch awaiting its personal review, and where your
    review of it stands."""

    path: str
    #: Where a renamed file was (``None``: it was not renamed).
    old_path: str | None
    status: Literal["A", "M", "D", "R"]
    #: The hash of this file's own diff against the parent: what a decision is
    #: for, and what a decision sent back must name.
    diff_hash: str
    state: Literal["unreviewed", "approved", "changes_requested"]
    #: The note of the decision (``""``: none).
    note: str


class PersonalReviewState(Model):
    """What the Review view needs to know of the branch it shows, when it is a
    tracked branch with no PR that a validate run has reviewed."""

    #: The branch's row id (see ``Branch.id``).
    id: str
    files: list[FileReviewInfo]
    result: ValidateResult | None
    summary: str | None
    opening_pr: bool
    notice: str | None
    #: Slack is configured, so an approval can post the PR.
    can_post_in_slack: bool


class FileApprovalRequest(Model):
    """The body of ``POST /api/review/file``: approve one file's diff, or
    request changes to it with a note."""

    id: str
    path: str
    #: The hash of the file's diff the user reviewed (a changed diff refuses it).
    diff_hash: str
    state: FileApprovalState
    note: str
    #: Approving the last unapproved file opens the PR; post it in Slack as soon
    #: as it is open (``False``: it reads Post in Slack, as for any ready PR).
    post_in_slack: bool = False


class ApproveAllRequest(Model):
    """The body of ``POST /api/review/approve-all``: approve every file's diff
    as the page showed it."""

    id: str
    #: Each file's path and the hash of its diff on the page (a different diff
    #: refuses it).
    files: dict[str, str]
    note: str
    post_in_slack: bool = False


class ReviewComment(Model):
    """A comment on a branch's diff: one line or a range of lines on the old or
    the new side of a file, or the file as a whole. It is sent to an agent when
    written; ``state`` says where it is on its way to an answer. It stays on the
    server until a personal review is submitted or it is dismissed."""

    id: int
    path: str
    #: Where a renamed file was (``None``: it was not renamed).
    old_path: str | None
    #: ``file``: the file as a whole (the lines are 0).
    side: Literal["old", "new", "file"]
    start_line: int
    end_line: int
    body: str
    #: ``sending``: not yet handed to an agent (it may wait for a run in front
    #: of it); ``starting``: the branch has no agent session yet, so this
    #: comment starts one; ``working``: the agent is on it; ``answered``: ``reply`` is its
    #: answer; ``failed``: ``error`` says why, and it can be sent again.
    state: Literal["sending", "starting", "working", "answered", "failed"]
    reply: str | None
    error: str | None
    #: The agent run the comment was handed to (``None``: not yet): the
    #: conversation behind ``reply``.
    run_id: str | None
    #: The lines were written on another commit and the file no longer has
    #: them where they were.
    outdated: bool


class ReviewCommentList(Model):
    """The comments of the branch the Review view shows, and where its review
    can go."""

    comments: list[ReviewComment]
    #: ``personal``: the branch awaits its personal review (no PR yet); ``none``:
    #: it does not, comments are kept only. A review is never posted to GitHub.
    target: Literal["personal", "none"]
    #: The verdict being submitted now (``None``: nothing is).
    submitting: ReviewVerdict | None
    #: Why ``target`` is ``none`` (``None`` otherwise).
    reason: str | None


class ReviewCommentCreate(Model):
    """The body of ``POST /api/review/comments``."""

    repo: int
    #: The branch the page shows (its ``head``): what the comments are kept for.
    branch: str
    #: The commits ``base`` and ``head`` resolved to (see ``ReviewFiles``).
    base: str
    head: str
    path: str
    old_path: str | None = None
    side: Literal["old", "new", "file"]
    start_line: int
    end_line: int
    body: str


class ReviewThreadComment(Model):
    author: str
    body: str


class ReviewThread(Model):
    """A review thread already on the PR, shown read-only."""

    path: str
    #: The line it is on (``None``: it is on the file, or its line is gone).
    line: int | None
    side: Literal["old", "new"]
    resolved: bool
    outdated: bool
    comments: list[ReviewThreadComment]


class ReviewThreads(Model):
    threads: list[ReviewThread]


class ReviewSubmitRequest(Model):
    """The body of ``POST /api/review/submit``."""

    repo: int
    branch: str
    base: str
    head: str
    verdict: ReviewVerdict
    summary: str
    #: The file in view: a personal review's request for changes goes to the
    #: files with comments, or to this one when none has.
    path: str | None = None


class ReviewChangedFile(Model):
    #: Added, modified, deleted or renamed.
    status: Literal["A", "M", "D", "R"]
    path: str
    #: Where a renamed file was (``None``: it was not renamed).
    old_path: str | None
    #: Lines added and removed (0 for a binary file).
    added: int
    deleted: int
    binary: bool
    #: The ids of the file's old and new contents: the same while the file's
    #: diff is (a viewed mark is kept against it).
    blob: str


class ReviewFiles(Model):
    """The files changed between two revisions, and the commits those names
    were resolved to (the old side is the merge base): later requests name
    these, so what they read cannot move under them."""

    old_commit: str
    new_commit: str
    files: list[ReviewChangedFile]


class ReviewViewedState(Model):
    """A branch's Viewed marks (see ``review_viewed``)."""

    #: The blob id each viewed path was marked at (``unviewed:<blob>``: a test
    #: or deleted file the reviewer un-viewed).
    marks: dict[str, str]
    #: The branch head commit each viewed path was marked at.
    viewed_at: dict[str, str]


class ReviewViewedSet(Model):
    """The body of ``PUT /api/review/viewed``: the reviewer ticked or unticked
    a file."""

    repo: int
    #: The branch the Review view shows: the marks are its own.
    head: str
    #: The file as the review lists it (its status and lines decide whether it
    #: starts viewed).
    file: ReviewChangedFile
    viewed: bool
    #: The branch head the file was viewed at (``None`` when un-viewing).
    commit: str | None


class ReviewViewedSetAll(Model):
    """The body of ``PUT /api/review/viewed/all``: the reviewer approved every
    file of the review. Files already viewed keep their marks."""

    repo: int
    #: The branch the Review view shows: the marks are its own.
    head: str
    #: Every file as the review lists it.
    files: list[ReviewChangedFile]
    #: The branch head the files are viewed at.
    commit: str


class ReviewViewedImport(Model):
    """The body of ``POST /api/review/viewed/import``: the marks a browser
    kept before they lived on the server."""

    repo: int
    marks: dict[str, str]
    viewed_at: dict[str, str]


class ViewedFile(Model):
    """A file the reviewer marked Viewed, and the branch head they marked it at."""

    path: str
    #: A full commit id.
    commit: str


class ReviewSinceViewedRequest(Model):
    """The body of ``POST /api/review/since-viewed``."""

    repo: int
    #: The full commit id the review's head resolved to (see ``ReviewFiles``).
    head: str
    #: What the review compares with (``ReviewFiles`` takes the same): what the
    #: branch merged in from it since the viewing is left out of the diff.
    base: str
    viewed: list[ViewedFile]


class ReviewSinceViewed(Model):
    """What changed in one viewed file between the commit it was viewed at and
    the review's head."""

    path: str
    #: The old side of ``file``: the commit viewed, with what the branch
    #: merged in from its base since then (the viewed commit itself when
    #: nothing was).
    viewed_commit: str
    #: The commit the file was viewed at.
    acknowledged_commit: str
    #: ``changed``: ``file`` is the file's diff since ``viewed_commit``;
    #: ``unchanged``: the file reads as it did then; ``gone``: ``viewed_commit``
    #: is not in the head's history (a rebase or force-push rewrote it) or git
    #: no longer has it, so there is nothing to diff against.
    state: Literal["changed", "unchanged", "gone"]
    #: Commits between ``viewed_commit`` and the head that touch the file (0
    #: unless ``changed``).
    commits: int
    file: ReviewChangedFile | None


class ReviewSinceViewedList(Model):
    files: list[ReviewSinceViewed]


class DifftasticModel(Model):
    """difftastic's JSON output: its format is not stable, so keys this client
    does not read are ignored."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class DifftasticSpan(DifftasticModel):
    #: Columns in UTF-8 bytes from the start of the line.
    start: int
    end: int


class DifftasticSide(DifftasticModel):
    #: 0-indexed.
    line_number: int
    changes: list[DifftasticSpan]


class DifftasticLinePair(DifftasticModel):
    lhs: DifftasticSide | None = None
    rhs: DifftasticSide | None = None


class DifftasticFile(DifftasticModel):
    language: str
    path: str
    status: Literal["changed", "created", "deleted", "unchanged"]
    #: The line pairs that line up the two sides (``None`` for a created,
    #: deleted or unchanged file).
    aligned_lines: list[tuple[int | None, int | None]] | None = None
    #: The changed line pairs, in groups (``None`` as ``aligned_lines``).
    chunks: list[list[DifftasticLinePair]] | None = None


class ReviewFile(Model):
    path: str
    old_path: str | None
    status: Literal["A", "M", "D", "R"]
    old_text: str
    new_text: str
    difftastic: DifftasticFile
    #: The language id of the configured language server that answers for this
    #: file (``None``: none is configured for its extension, so no hover).
    language_server: str | None


class ReviewHover(Model):
    #: ``None``: the language server has nothing at that position.
    text: str | None


class ReviewDefinitionTarget(Model):
    #: Relative to the revision's checkout; ``None`` when the target is
    #: outside it (the standard library, installed packages).
    path: str | None
    uri: str
    #: 0-indexed; the character is in UTF-16 code units.
    line: int
    character: int


class ReviewDefinition(Model):
    #: ``None``: the language server found no definition.
    target: ReviewDefinitionTarget | None


# --- Work item writes -------------------------------------------------------


class WorkCreate(Model):
    """The body of ``POST /api/work``."""

    title: str
    description: str = ""
    #: 0 (highest) to 4.
    priority: int = Field(default=2, ge=0, le=4)
    parent_id: str | None = None
    #: Items it depends on (``blocks`` dependencies).
    depends_on: list[str] = []


class WorkUpdate(Model):
    """The body of ``PATCH /api/work/{id}``: a field left out is unchanged;
    ``parent_id`` set to ``null`` clears it."""

    title: str | None = None
    description: str | None = None
    priority: int | None = Field(default=None, ge=0, le=4)
    parent_id: str | None = None
    status: WorkStatus | None = None
    #: Kept with ``status: "closed"``.
    close_reason: str | None = None


class WorkCommentCreate(Model):
    """The body of ``POST /api/work/{id}/comments``."""

    body: str


class WorkDependenciesSet(Model):
    """The body of ``PUT /api/work/{id}/dependencies``: the items it depends on
    (``blocks``), replacing the ones it has."""

    depends_on: list[str]


class WorkChatStart(Model):
    """The body of ``POST /api/work/{id}/chat``: start an agent chat for the
    item in a new worktree of the repo ``repo_id``, with ``text`` as the first
    message (empty: "Work on this task.")."""

    repo_id: int
    text: str


class WorkWriteAccepted(Model):
    """The ``202`` answer to a work item write; the page learns the outcome
    from the ``work`` event, or ``work_failed``."""

    id: str


class Wire(Model):
    """The schema root: lists everything the client reads (never
    instantiated)."""

    snapshot: Snapshot
    event: ServerEvent
    aggregate: Aggregate
    estimate_breakdown: EstimateBreakdown
    spend: Spend
    work_list: WorkList
    work_item_detail: WorkItemDetail
    work_create: WorkCreate
    work_update: WorkUpdate
    work_comment_create: WorkCommentCreate
    work_dependencies_set: WorkDependenciesSet
    work_write_accepted: WorkWriteAccepted
    work_chat_start: WorkChatStart
    agents: Agents
    agent_definitions: AgentDefinitions
    agents_enabled: AgentsEnabled
    agents_launching: AgentsLaunching
    merge_request: MergeRequest
    park_request: ParkRequest
    unpark_request: UnparkRequest
    merge_queue_request: MergeQueueRequest
    review_files: ReviewFiles
    review_since_viewed_request: ReviewSinceViewedRequest
    review_since_viewed_list: ReviewSinceViewedList
    review_viewed_state: ReviewViewedState
    review_viewed_set: ReviewViewedSet
    review_viewed_set_all: ReviewViewedSetAll
    review_viewed_import: ReviewViewedImport
    review_file: ReviewFile
    review_hover: ReviewHover
    review_definition: ReviewDefinition
    personal_review_state: PersonalReviewState
    file_approval_request: FileApprovalRequest
    approve_all_request: ApproveAllRequest
    review_comment_list: ReviewCommentList
    review_comment: ReviewComment
    review_comment_create: ReviewCommentCreate
    review_threads: ReviewThreads
    review_submit_request: ReviewSubmitRequest
    merge_queue_info: MergeQueueInfo
    slack_draft_request: SlackDraftRequest
    slack_draft: SlackDraft
    slack_send_request: SlackSendRequest
    slack_publish_request: SlackPublishRequest
    slack_accepted: SlackAccepted
    decision_list: DecisionList
    decision_info: DecisionInfo
    decision_answer_request: DecisionAnswerRequest
    decision_delete_request: DecisionDeleteRequest
    conversation: Conversation
    run_message: RunMessage
    run_message_accepted: RunMessageAccepted
    agent_start: AgentStart

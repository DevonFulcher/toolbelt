"""What a task card shows beyond its PR status: the autonomous agents' view of
the branch (what an agent would do, why none is on it, its latest run) and
what the task has cost. Read from the dispatcher's last decisions, the run
records and the spend ledger when the page asks."""

from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from toolbelt.autonomous_agents.dispatcher import Dispatcher
from toolbelt.autonomous_agents.limits import VALIDATE
from toolbelt.finish_estimate.model import Prior
from toolbelt.finish_estimate.working_hours import WorkingHours
from toolbelt.git.stack.store import (
    AgentRun,
    Parents,
    StackStore,
    TrackedBranchFacts,
)
from toolbelt.ui import aggregate
from toolbelt.ui import api_models as api
from toolbelt.ui.agents_view import reason_info, run_info
from toolbelt.ui.behind_base import stack_trunk
from toolbelt.ui.estimate_feed import LiveTask, ModelHub, live_estimates
from toolbelt.ui.lane_history import build_lanes, with_pr_lanes
from toolbelt.ui.personal_review import validated_tasks
from toolbelt.ui.pr_activity import PrFacts
from toolbelt.ui.review_viewed import ProgressRequest, progress_requests
from toolbelt.ui.snapshot import row_id
from toolbelt.ui.timeline_lanes import LaneInputs, PrHistory, current_states

#: How many of a branch's runs a card lists.
RECENT_RUNS = 50

#: Spend is totalled from the start of the ledger.
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


def folded_next(
    store: StackStore,
    now: datetime,
    lanes: dict[str, list[api.TimelineLane]],
    repo_slug: Callable[[int], str | None],
    pr_facts: Callable[[int, str], tuple[PrFacts, str] | None],
) -> tuple[
    dict[str, list[aggregate.Segment]],
    dict[str, list[aggregate.BlockerSegment]],
    list[LiveTask],
    dict[str, PrHistory],
]:
    """Each tracked task's Next and Blockers over its life (the same fold of
    ``next_action`` and ``blockers`` the aggregate view runs, on the PR's facts
    as last looked up; a task whose PR facts are not in yet has none), and the
    tasks that have a PR as the finish estimate needs them, and what GitHub's
    timeline of each task's PR gives its PR, Review and CI lanes."""
    tracked = store.tracked_branch_facts()
    slack_from = min(
        (
            datetime.fromisoformat(event.t)
            for task_lanes in lanes.values()
            for lane in task_lanes
            if lane.lane == "slack"
            for event in lane.events
        ),
        default=None,
    )
    records: list[aggregate.PrRecord] = []
    with_pr = []
    moments: list[list[aggregate.Moment]] = []
    folded: dict[str, list[aggregate.Segment]] = {}
    blocked: dict[str, list[aggregate.BlockerSegment]] = {}
    histories: dict[str, PrHistory] = {}
    for task in tracked:
        task_lanes = lanes.get(task.task_id, [])
        # The PR's facts decide whether it has a PR: the stack DB records the
        # link only when it first learns it.
        looked_up = pr_facts(task.repo_id, task.name)
        if looked_up is None:
            if task.pr is None:
                none_yet = aggregate.task_moments(
                    None, task.started_at, None, task_lanes, slack_from, now
                )
                folded[task.task_id] = aggregate.next_segments(none_yet)
                blocked[task.task_id] = aggregate.blocker_segments(none_yet)
                histories[task.task_id] = PrHistory(
                    None, "", task.started_at, None, now
                )
            continue
        facts, review_now = looked_up
        histories[task.task_id] = PrHistory(
            facts, review_now, task.started_at, None, now
        )
        record = aggregate.PrRecord(
            repo=repo_slug(task.repo_id) or f"repo:{task.repo_id}",
            head_branch=task.name,
            facts=facts,
            review_now=review_now,
            base_changes=facts.base_changes,
        )
        records.append(record)
        with_pr.append(task)
        moments.append(
            aggregate.task_moments(
                record, task.started_at, None, task_lanes, slack_from, now
            )
        )
    live: list[LiveTask] = []
    for task, record, task_moments, segments in zip(
        with_pr,
        records,
        moments,
        aggregate.with_blocked(
            records, [aggregate.next_segments(m) for m in moments], now
        ),
        strict=True,
    ):
        folded[task.task_id] = segments
        blocked[task.task_id] = aggregate.with_blocked_blockers(
            aggregate.blocker_segments(task_moments), segments
        )
        live.append(
            LiveTask(
                task_id=task.task_id,
                repo=record.repo,
                branch=task.name,
                facts=record.facts,
                segments=segments,
                slack_posts=tuple(
                    sorted(
                        datetime.fromisoformat(event.t)
                        for lane in lanes.get(task.task_id, [])
                        if lane.lane == "slack"
                        for event in lane.events
                    )
                ),
                row_id=row_id(task.repo_id, task.name),
            )
        )
    return folded, blocked, live, histories


def next_lanes(
    lanes: dict[str, list[api.TimelineLane]],
    folded: dict[str, list[aggregate.Segment]],
    blocked: dict[str, list[aggregate.BlockerSegment]],
    histories: dict[str, PrHistory],
    now: datetime,
) -> dict[str, tuple[api.TimelineLane, ...]]:
    """Each tracked task's lanes with those GitHub's timeline of its PR gives
    (PR, Review, CI), its Next (the "next" lane) and its Blockers (the
    "blockers" lane) first."""
    return {
        task_id: aggregate.with_next_lane(
            aggregate.with_blockers_lane(
                with_pr_lanes(lanes.get(task_id, []), histories[task_id])
                if task_id in histories
                else lanes.get(task_id, []),
                blocked[task_id],
                now,
            ),
            segments,
            now,
        )
        for task_id, segments in folded.items()
    }


def _validation(
    facts: TrackedBranchFacts,
    runs: list[AgentRun],
    validated: set[str],
    *,
    has_pr: bool,
    opening: tuple[bool, str | None],
) -> api.CardValidation:
    results = [
        run
        for run in runs
        if run.task_id == facts.task_id
        and run.trigger == VALIDATE
        and run.state == "succeeded"
    ]
    return api.CardValidation(
        can_validate=not has_pr,
        validated=facts.task_id in validated,
        result=results[0].result if results else None,  # type: ignore[arg-type]
        opening_pr=opening[0],
        notice=opening[1],
    )


def _set_parent_info(
    parents: Parents, name: str, state: tuple[str | None, str | None]
) -> api.SetParentInfo | None:
    """The branch's parent, the trunk its stack hangs off, and ``state`` (the
    parent being set, why the last change failed)."""
    parent = parents.get(name)
    trunk = stack_trunk(parents, name)
    if parent is None or trunk is None:
        return None
    setting, notice = state
    return api.SetParentInfo(parent=parent, trunk=trunk, setting=setting, notice=notice)


def _remove_info(
    parents: Parents, name: str, state: tuple[bool, str | None]
) -> api.RemoveInfo | None:
    """The branch's parent and children, and ``state`` (a removal running, why
    the last one failed)."""
    if name not in parents:
        return None
    removing, notice = state
    return api.RemoveInfo(
        parent=parents[name],
        children=sorted(child for child, parent in parents.items() if parent == name),
        removing=removing,
        notice=notice,
    )


def build_card_extras(
    dispatcher: Dispatcher,
    store: StackStore,
    now: datetime,
    spend_read_at: datetime | None = None,
    repo_slug: Callable[[int], str | None] = lambda repo_id: None,
    pr_facts: Callable[[int, str], tuple[PrFacts, str] | None] = lambda *_: None,
    opening_pr: Callable[[int, str], tuple[bool, str | None]] = lambda *_: (
        False,
        None,
    ),
    working_hours: WorkingHours | None = None,
    hub: ModelHub | None = None,
    priors: dict[str, Prior] | None = None,
    breakdowns: dict[str, api.EstimateBreakdown] | None = None,
    set_parent: Callable[[int, str], tuple[str | None, str | None]] = lambda *_: (
        None,
        None,
    ),
    remove: Callable[[int, str], tuple[bool, str | None]] = lambda *_: (False, None),
    behind_base: Callable[[int, str], api.BehindBaseInfo | None] = lambda *_: None,
    review_progress: Callable[
        [Sequence[ProgressRequest]], dict[tuple[int, str], api.ReviewProgress]
    ] = lambda _: {},
    worktree_state: Callable[[int, str], api.WorktreeGitState | None] = lambda *_: None,
) -> api.CardExtras:
    """``opening_pr(repo_id, branch)``: whether the PR of an approved branch is
    being opened, and why it could not be. ``set_parent(repo_id, branch)``: the
    parent being set on the branch now, and why the last change failed.
    ``remove(repo_id, branch)``: whether the branch is being removed, and why
    the last removal failed. ``behind_base(repo_id, branch)``: how far the
    branch is behind its base and the state of a sync with it.
    ``worktree_state(repo_id, branch)``: what git says about the branch's
    worktree. ``review_progress(requests)``: how much of each
    branch's diff against its parent is viewed (a branch whose PR has landed or
    closed is not asked about: it has nothing left to review)."""
    repo_names = {repo.id: repo.name for repo in store.repos()}
    runs_by_branch: dict[tuple[int, str], list[AgentRun]] = {}
    for run in store.agent_runs():
        runs_by_branch.setdefault((run.repo_id, run.branch), []).append(run)
    tracked = store.tracked_branch_facts()
    # A chat started from a work item stays linked to every branch whose task
    # is that item, including ones the agent made after the chat's own branch.
    chats_by_item: dict[str, list[AgentRun]] = {}
    for run in store.agent_runs():
        if run.work_item_id is not None:
            chats_by_item.setdefault(run.work_item_id, []).append(run)
    interactive = {
        usage.task_id: usage
        for usage in store.usage_by_task(_EPOCH, now + timedelta(seconds=1))
        if usage.task_id is not None
    }
    lanes = build_lanes(store, now, repo_slug)
    validated = validated_tasks(store)
    folded, blocked, live, histories = folded_next(
        store, now, lanes, repo_slug, pr_facts
    )
    row_of = {t.task_id: t.row_id for t in live}
    with_next = next_lanes(lanes, folded, blocked, histories, now)
    jira_status = {
        task_id: history.current_status
        for task_id, history in store.task_status_histories()
    }
    estimates, details = live_estimates(
        store, live, working_hours or WorkingHours(), now, hub, priors
    )
    if breakdowns is not None:
        breakdowns.clear()
        breakdowns.update(
            {live_row: details[t] for t, live_row in row_of.items() if t in details}
        )
    branches = []
    all_parents: dict[int, Parents] = {}
    for facts in tracked:
        if facts.repo_id not in all_parents:
            all_parents[facts.repo_id] = store.all_parents(facts.repo_id)
    wanted = progress_requests(
        [(facts.repo_id, facts.name) for facts in tracked],
        all_parents,
        lambda repo_id, name: (
            looked_up[0].state if (looked_up := pr_facts(repo_id, name)) else None
        ),
    )
    progress = review_progress(wanted)
    for facts in tracked:
        key = (facts.repo_id, facts.name)
        runs = runs_by_branch.get(key, [])
        own = {run.run_id for run in runs}
        shown = sorted(
            runs
            + [
                r
                for r in chats_by_item.get(facts.task or "", [])
                if r.run_id not in own
            ],
            key=lambda run: run.started_at,
            reverse=True,
        )
        decision = dispatcher.decisions.get(key)
        failure = dispatcher.fetch_failures.get(key)
        usage = interactive.get(facts.task_id)
        branches.append(
            api.BranchExtras(
                id=row_id(*key),
                lanes=list(with_next.get(facts.task_id, lanes.get(facts.task_id, []))),
                lane_states=[
                    api.LaneState.model_validate(asdict(state))
                    for state in current_states(
                        LaneInputs(
                            agent_known=True,
                            agent_run_state=runs[0].state if runs else None,
                            jira_status=jira_status.get(facts.task_id),
                        )
                    )
                ],
                agent=api.CardAgent(
                    has_action=decision is not None,
                    # A task decided on its saved lookup is not undecided for
                    # want of GitHub: the decision says what it was based on.
                    fetch_failure=api.CardFetchFailure(
                        error=failure.error,
                        retry_at=failure.retry_at.isoformat()
                        if failure.retry_at
                        else None,
                    )
                    if failure and decision is None
                    else None,
                    from_saved_lookup_seconds=decision.from_saved_lookup_seconds
                    if decision
                    else None,
                    trigger=decision.trigger if decision else None,  # type: ignore[arg-type]
                    issues=list(decision.issues) if decision else [],  # type: ignore[arg-type]
                    reason=reason_info(decision.reason)
                    if decision and decision.reason
                    else None,
                    can_override=decision.can_override if decision else False,
                    starting=key in dispatcher.starting,
                    start_error=dispatcher.start_errors.get(key),
                    latest_run=run_info(shown[0], repo_names) if shown else None,
                    runs=len(shown),
                    recent_runs=[
                        run_info(run, repo_names) for run in shown[:RECENT_RUNS]
                    ],
                    validation=_validation(
                        facts,
                        runs,
                        validated,
                        has_pr=facts.pr is not None or pr_facts(*key) is not None,
                        opening=opening_pr(*key),
                    ),
                ),
                estimate=estimates.get(facts.task_id),
                review_progress=progress.get(key),
                set_parent=_set_parent_info(
                    all_parents[facts.repo_id], facts.name, set_parent(*key)
                ),
                remove=_remove_info(
                    all_parents[facts.repo_id], facts.name, remove(*key)
                ),
                behind_base=behind_base(*key),
                worktree_state=worktree_state(*key),
                spend=api.CardSpend(
                    interactive_usd=usage.cost_usd if usage else 0.0,
                    interactive_unpriced_calls=usage.unpriced_calls if usage else 0.0,
                    autonomous_usd=sum(run.cost_usd for run in runs),
                    autonomous_runs=len(runs),
                ),
            )
        )
    return api.CardExtras(
        branches=branches,
        agents_decided_at=dispatcher.ticked_at.isoformat()
        if dispatcher.ticked_at
        else None,
        spend_read_at=spend_read_at.isoformat() if spend_read_at else None,
    )

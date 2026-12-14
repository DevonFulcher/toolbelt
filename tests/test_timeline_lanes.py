"""Every status the card shows is the latest state of a lane (see
``timeline_lanes.py``): a lane covers its type, or ``NOT_TIMELINE_STATUS`` says
why not. A lane's slot (``current``) and the newest entry of its row
(``history``) read the same table of kinds."""

import typing
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from enum import Enum

import pytest

from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState
from toolbelt.git.stack.store import (
    PrCandidate,
    PrLink,
    RepoIdentity,
    SlackPostRow,
    StackStore,
    default_db_path,
)
from toolbelt.tasks.tracker import TaskStatusChange, TaskStatusHistory
from toolbelt.ui import api_models
from toolbelt.ui import next_action as na
from toolbelt.ui.claims_feed import BranchHolder
from toolbelt.ui.lane_history import build_lanes
from toolbelt.ui.status_transitions import StatusTransitionRecorder
from toolbelt.ui.timeline_lanes import (
    LANE_EVENTS,
    LANE_LIST,
    LANE_PHASES,
    LANES,
    NOT_TIMELINE_STATUS,
    LaneInputs,
    MergeQueueFacts,
    ObservedLane,
    SlackFacts,
    covered_status_types,
    current_states,
)

#: Types of the lanes' own vocabulary and plumbing.
LANE_PLUMBING = {"LaneId", "LaneEventKind", "LanePhaseKind"}


def values(status: object) -> set[str]:
    if isinstance(status, type) and issubclass(status, Enum):
        return {str(member.value) for member in status}
    return {str(v) for v in typing.get_args(status.__value__)}  # type: ignore[attr-defined]


def status_types() -> dict[str, object]:
    """Every enum and ``Literal`` alias of ``api_models``'s namespace."""
    found: dict[str, object] = {}
    for name, obj in vars(api_models).items():
        if (
            (
                isinstance(obj, typing.TypeAliasType)
                and typing.get_origin(obj.__value__) is typing.Literal
            )
            or isinstance(obj, type)
            and issubclass(obj, Enum)
            and obj is not Enum
        ):
            found[name] = obj
    return found


def test_every_status_type_is_drawn_or_says_why_not():
    covered = set(covered_status_types())
    for name in status_types():
        assert (
            name in covered or name in LANE_PLUMBING or name in NOT_TIMELINE_STATUS
        ), f"{name} is a status with no lane: cover it in timeline_lanes.py"


def test_every_value_of_a_covered_type_maps_to_kinds_of_its_lane():
    types = status_types()
    for lane in LANE_LIST:
        for status, kinds_of in lane.covers.items():
            assert set(kinds_of) == values(types[status]), (lane.id, status)
            for kinds in kinds_of.values():
                for kind in kinds:
                    assert kind in lane.events or kind in lane.phases, (lane.id, kind)


def test_every_kind_is_used_by_a_covered_value_or_its_lanes_own_history():
    # The merge queue and the validated span have no status type: each span is
    # drawn from its own history, and the PR and Review markers from GitHub's
    # timeline events.
    used = (
        {
            kind
            for lane in LANE_LIST
            for kinds_of in lane.covers.values()
            for kinds in kinds_of.values()
            for kind in kinds
        }
        | {kind for lane in LANE_LIST for kind in lane.resting}
        | set(LANES["pr"].events)
        | set(LANES["review"].events)
        | {
            "merge_queued",
            "personal_review_waiting",
            "jira_status",
            "jira_history_truncated",
            "slack_posted",
        }
    )
    assert used == set(LANE_EVENTS) | set(LANE_PHASES)


def test_the_not_drawn_list_names_real_types_and_nothing_covered():
    covered = set(covered_status_types())
    for name in NOT_TIMELINE_STATUS:
        assert name in status_types(), name
        assert name not in covered, name


def test_the_catalog_carries_every_lane_kind():
    catalog = api_models.build_catalog()
    assert [lane.id for lane in catalog.lanes] == [lane.id for lane in LANE_LIST]
    assert set(catalog.lane_events.model_dump()) == set(LANE_EVENTS)
    assert set(catalog.lane_phases.model_dump()) == set(LANE_PHASES)
    resting = {kind for lane in catalog.lanes for kind in lane.resting}
    drawn = {kind for lane in catalog.lanes for kind in lane.phases}
    assert not resting & drawn


def test_every_lanes_key_lists_each_span_kind_it_can_show():
    for lane in LANE_LIST:
        entries = lane.legend()
        assert [e.kind for e in entries if e.drawn] == list(lane.phases), lane.id
        assert [e.kind for e in entries if not e.drawn] == list(lane.resting), lane.id
        for entry in entries:
            span = LANE_PHASES[entry.kind]
            assert (entry.label, entry.tone, entry.meaning) == (
                span.label,
                span.tone,
                span.legend,
            ), entry.kind
        assert bool(lane.derivation) == (not lane.recorded and bool(lane.phases)), (
            lane.id
        )


def test_the_catalog_carries_every_lanes_key():
    catalog = api_models.build_catalog()
    for spec, lane in zip(catalog.lanes, LANE_LIST, strict=True):
        assert [e.model_dump() for e in spec.legend] == [
            asdict(e) for e in lane.legend()
        ]
        assert spec.derivation == lane.derivation
        # The bar a kind draws takes its colour from lane_phases: the key shows that one.
        for entry in spec.legend:
            assert entry.tone == getattr(catalog.lane_phases, entry.kind).tone
    keyed = {e.kind for spec in catalog.lanes for e in spec.legend}
    assert keyed == set(LANE_PHASES)


def test_a_lanes_current_state_is_a_kind_of_that_lane():
    inputs = LaneInputs(
        status=BranchStatus(
            pr=PrState.OPEN,
            ci=CiState.RUNNING,
            review=ReviewState.APPROVED,
            url="u",
            open_comments=2,
        ),
        bot_comments=1,
        action=na.NextAction("Blocked on x", na.WHO_OTHERS, na.BLOCKED),
        blockers=(na.BLOCKER_ME, na.BLOCKER_CI),
        claim_holders=(
            BranchHolder("h", "agent", "working", None, datetime.now(UTC), False),
        ),
        slack=SlackFacts(posted=True),
        merge_queue=MergeQueueFacts(queued=True),
        deciding=True,
        parked=True,
        validated=False,
        sibling_states=("inherited", "conflict"),
        agent_known=True,
        agent_run_state="failed",
        jira_status="In Review",
    )

    states = {state.lane: state for state in current_states(inputs)}

    assert list(states) == [lane.id for lane in LANE_LIST if lane.id in states] and set(
        states
    ) == {lane.id for lane in LANE_LIST} - {"task", "personal_review"}
    for lane_id, state in states.items():
        lane = LANES[lane_id]
        assert state.kind in {**lane.phases, **lane.resting}, (lane_id, state)
    assert states["next"].label == "Blocked on x"
    assert states["next"].kind == "next_blocked"
    assert states["blockers"].label == "Me + CI"
    assert states["blockers"].kind == "blockers_me"
    assert states["claim"].kind == "claim_agent_worktree"
    assert states["siblings"].kind == "siblings_conflict"
    assert states["jira"].label == "In Review"
    assert states["merge_queue"].kind == "merge_queued"
    assert states["decision"].kind == "decision_pending"
    assert states["agent"].kind == "agent_failed"


def test_an_empty_blocker_set_rests_and_names_no_blocker():
    states = {state.lane: state for state in current_states(LaneInputs(blockers=()))}

    assert states["blockers"].kind == "blockers_none"


def test_a_lane_with_nothing_to_say_has_no_state():
    assert current_states(LaneInputs()) == []
    status = BranchStatus(
        pr=PrState.NONE, ci=CiState.NONE, review=ReviewState.NONE, url=None
    )
    states = {s.lane: s.kind for s in current_states(LaneInputs(status=status))}
    assert states == {
        "pr": "pr_working",
        "review": "review_none",
        "ci": "ci_none",
        "git": "git_none",
        "comments": "comments_none",
        "personal_review": "personal_review_none",
    }


def _observed_status(
    *, pr=PrState.OPEN, ci=CiState.NONE, conflicts=False, comments=0
) -> BranchStatus:
    return BranchStatus(
        pr=pr,
        ci=ci,
        review=ReviewState.NONE,
        url="u",
        open_comments=comments,
        has_conflicts=conflicts,
    )


OBSERVED = [
    ("git", _observed_status(conflicts=True)),
    ("git", _observed_status()),
    ("git", _observed_status(pr=PrState.MERGED)),
    ("comments", _observed_status(comments=2)),
    ("comments", _observed_status()),
    ("ci", _observed_status(ci=CiState.NONE)),
    ("ci", _observed_status(ci=CiState.RUNNING)),
    ("ci", _observed_status(ci=CiState.FAILED)),
    ("ci", _observed_status(ci=CiState.SUCCESS)),
    ("ci", _observed_status(ci=CiState.WAITING_FOR_APPROVAL)),
    ("ci", _observed_status(ci=CiState.NOT_RUN)),
]


def test_the_observed_lanes_are_every_value_of_their_types():
    seen: dict[str, set[str]] = {}
    for lane_id, status in OBSERVED:
        lane = LANES[lane_id]
        assert isinstance(lane, ObservedLane)
        seen.setdefault(lane_id, set()).add(lane.observe(status))
    types = status_types()
    for lane_id, found in seen.items():
        lane = LANES[lane_id]
        assert isinstance(lane, ObservedLane)
        assert found == values(types[lane.status_type]), lane_id


@pytest.mark.parametrize(("lane_id", "status"), OBSERVED)
def test_an_observed_lanes_slot_and_newest_row_entry_come_from_one_table(
    lane_id: str, status: BranchStatus
):
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "x" / ".git",
            path=default_db_path().parent / "x",
            remote_url=None,
        )
    )
    store.set_parent(repo_id, "a", "main")
    (facts,) = store.tracked_branch_facts()
    at = datetime(2026, 1, 1, tzinfo=UTC)
    StatusTransitionRecorder().observe(repo_id, "a", status, at)

    (current,) = (
        s for s in current_states(LaneInputs(status=status)) if s.lane == lane_id
    )
    drawn = {
        lane.lane: lane
        for lane in build_lanes(store, at, lambda _: None)[facts.task_id]
    }

    lane = LANES[lane_id]
    if lane_id in drawn:
        (newest,) = [p for p in drawn[lane_id].phases if p.end is None]
        assert newest.kind == current.kind
        assert newest.kind in lane.phases
    else:
        assert current.kind in lane.resting


def test_a_branchs_history_reaches_its_lanes():
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "x" / ".git",
            path=default_db_path().parent / "x",
            remote_url=None,
        )
    )
    store.set_parent(repo_id, "a", "main")
    (facts,) = store.tracked_branch_facts()
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    store.record_status_transition(repo_id, "a", "conflict", "clean", t0)
    store.record_status_transition(
        repo_id, "a", "conflict", "conflicts", t0 + timedelta(hours=1)
    )
    store.record_status_transition(
        repo_id, "a", "conflict", "conflicts", t0 + timedelta(hours=2)
    )
    store.record_status_transition(
        repo_id, "a", "conflict", "clean", t0 + timedelta(hours=3)
    )
    store.record_claim_seen(
        holder="h",
        session_id=None,
        agent_id=None,
        holder_kind="agent",
        claim_kind="worktree",
        target="/w",
        task_id=facts.task_id,
        touched_at=t0,
        seen_at=t0 + timedelta(minutes=5),
        max_gap=timedelta(seconds=30),
    )
    lanes = build_lanes(store, t0 + timedelta(days=1), lambda _: "o/x")[facts.task_id]

    by_lane = {lane.lane: lane for lane in lanes}
    assert list(by_lane) == ["git", "claim"]
    assert [(p.kind, p.start, p.end) for p in by_lane["git"].phases] == [
        ("git_conflicting", "2026-01-01T01:00:00Z", "2026-01-01T03:00:00Z")
    ]
    (claim,) = by_lane["claim"].phases
    assert (claim.kind, claim.end) == ("claim_agent_worktree", "2026-01-01T00:05:00Z")


def test_jira_status_history_is_a_span_with_an_explicit_truncation_marker():
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "jira" / ".git",
            path=default_db_path().parent / "jira",
            remote_url=None,
        )
    )
    store.set_parent(repo_id, "jira-branch", "main")
    (facts,) = store.tracked_branch_facts()
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    history = TaskStatusHistory(
        created_at=t0 - timedelta(days=90),
        current_status="In Review",
        fetched_at=t0 + timedelta(days=5),
        changes=(
            TaskStatusChange("1", t0, "To Do", "In Progress"),
            TaskStatusChange("2", t0 + timedelta(days=2), "In Progress", "In Review"),
        ),
        truncated_before=True,
    )
    assert store.record_task_status_history(repo_id, "jira-branch", history)
    assert not store.record_task_status_history(repo_id, "jira-branch", history)

    lanes = build_lanes(store, t0 + timedelta(days=5))[facts.task_id]
    by_lane = {lane.lane: lane for lane in lanes}
    assert by_lane["jira"].events[0].kind == "jira_history_truncated"
    assert [(p.detail, p.start, p.end) for p in by_lane["jira"].phases] == [
        ("In Progress", "2026-01-01T00:00:00Z", "2026-01-03T00:00:00Z"),
        ("In Review", "2026-01-03T00:00:00Z", None),
    ]


def test_slack_post_is_a_live_phase_and_updates_remain_events():
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "slack" / ".git",
            path=default_db_path().parent / "slack",
            remote_url="https://github.com/o/x.git",
        )
    )
    store.set_parent(repo_id, "slack-branch", "main")
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    store.link_pr(
        repo_id,
        "slack-branch",
        [PrCandidate(PrLink(17, "node-17"), t0)],
    )
    posted = t0 + timedelta(days=1)
    store.save_slack_posts(
        [
            SlackPostRow("C1", "1.0", "1.0", "o/x", 17, "post", posted),
            SlackPostRow(
                "C1", "2.0", "1.0", "o/x", 17, "bump", posted + timedelta(days=1)
            ),
        ]
    )

    (facts,) = store.tracked_branch_facts()
    (slack,) = [
        lane
        for lane in build_lanes(store, posted + timedelta(days=2), lambda _: "o/x")[
            facts.task_id
        ]
        if lane.lane == "slack"
    ]
    assert [(phase.kind, phase.start, phase.end) for phase in slack.phases] == [
        ("slack_posted", "2026-01-02T00:00:00Z", None)
    ]
    assert [event.kind for event in slack.events] == ["slack_post", "slack_bump"]


def test_a_lookup_records_conflict_and_ci_once_per_change():
    def status(conflicts: bool, ci: CiState) -> BranchStatus:
        return BranchStatus(
            pr=PrState.OPEN,
            ci=ci,
            review=ReviewState.NONE,
            has_conflicts=conflicts,
            url="u",
            open_comments=0,
            bot_comments=0,
        )

    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "x" / ".git",
            path=default_db_path().parent / "x",
            remote_url=None,
        )
    )
    store.set_parent(repo_id, "a", "main")
    (facts,) = store.tracked_branch_facts()
    recorder = StatusTransitionRecorder()
    at = datetime(2026, 1, 1, tzinfo=UTC)
    assert recorder.observe(repo_id, "a", status(False, CiState.RUNNING), at)
    assert not recorder.observe(repo_id, "a", status(False, CiState.RUNNING), at)
    assert recorder.observe(repo_id, "a", status(True, CiState.RUNNING), at)
    assert [(t.dimension, t.value, t.task_id) for t in store.status_transitions()] == [
        ("ci", "running", facts.task_id),
        ("conflict", "clean", facts.task_id),
        ("comments", "none", facts.task_id),
        ("conflict", "conflicts", facts.task_id),
    ]


def test_a_reused_branch_name_keeps_each_tasks_history_apart():
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "x" / ".git",
            path=default_db_path().parent / "x",
            remote_url=None,
        )
    )
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    store.set_parent(repo_id, "a", "main")
    (old,) = store.tracked_branch_facts()
    store.record_status_transition(repo_id, "a", "conflict", "conflicts", t0)
    store.record_task_status_move(repo_id, "a", "in_review", 1, t0 + timedelta(hours=1))
    store.remove_branch(repo_id, "a", landed=True)
    store.set_parent(repo_id, "a", "main")
    (new,) = store.tracked_branch_facts()
    store.record_status_transition(
        repo_id, "a", "conflict", "clean", t0 + timedelta(days=9)
    )

    lanes = build_lanes(store, t0 + timedelta(days=10))

    assert old.task_id != new.task_id
    old_lanes = {lane.lane: lane for lane in lanes[old.task_id]}
    assert list(old_lanes) == ["git", "task"]
    (conflict,) = old_lanes["git"].phases
    # Still open when its task was archived, so it ends there, not at now.
    assert conflict.kind == "git_conflicting" and conflict.end is not None
    assert [e.kind for e in old_lanes["task"].events] == ["task_in_review"]
    assert lanes[new.task_id] == []

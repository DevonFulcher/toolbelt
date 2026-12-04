"""The PR, Review and CI lanes, drawn from GitHub's timeline of a PR (nothing
recorded), and how they join a task's recorded lanes."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState
from toolbelt.ui import api_models as api
from toolbelt.ui import pr_activity as act
from toolbelt.ui.lane_history import to_wire, with_pr_lanes
from toolbelt.ui.pr_activity import PrFacts, TimelineItem
from toolbelt.ui.timeline_lanes import (
    LANES,
    LaneInputs,
    LaneRows,
    PhaseRow,
    PrHistory,
    current_states,
)

T0 = datetime(2026, 10, 5, tzinfo=UTC)
NOW = T0 + timedelta(hours=100)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def item(hours: float, kind: str, actor: str = "sam", **fields) -> TimelineItem:
    return TimelineItem(time=at(hours), kind=kind, actor=actor, **fields)


def facts(items=(), *, draft=False, state="OPEN", merged_at=None) -> PrFacts:
    return PrFacts(
        number=1,
        title="Add it",
        author="devon",
        base_ref="main",
        head_oid="",
        state=state,
        is_draft=draft,
        created_at=at(0),
        merged_at=merged_at,
        closed_at=None,
        requested_reviewers=(),
        commit_rollups=(),
        items=tuple(items),
    )


def history(f: PrFacts | None, *, review_now="none", started=None) -> PrHistory:
    return PrHistory(f, review_now, started, None, NOW)


def phases(lane: str, pr: PrHistory) -> list[tuple[str, float, float | None]]:
    def hours(moment: datetime | None) -> float | None:
        return None if moment is None else (moment - T0).total_seconds() / 3600

    return [
        (p.kind, hours(p.start), hours(p.end))  # type: ignore[misc]
        for p in sorted(LANES[lane].pr_history(pr).phases, key=lambda p: p.start)
    ]


def events(lane: str, pr: PrHistory) -> list[tuple[str, float]]:
    return [
        (e.kind, (e.at - T0).total_seconds() / 3600)
        for e in sorted(LANES[lane].pr_history(pr).events, key=lambda e: e.at)
    ]


def test_a_task_with_no_pr_is_working_until_now():
    pr = history(None, started=at(-5))

    assert phases("pr", pr) == [("pr_working", -5, None)]
    assert events("pr", pr) == [("pr_started", -5)]
    assert phases("review", pr) == [] and phases("ci", pr) == []


def test_the_prs_life_draft_ready_merged():
    f = facts(
        [
            item(24, act.READY_FOR_REVIEW),
            item(48, act.CONVERTED_TO_DRAFT),
            item(50, act.READY_FOR_REVIEW),
            item(72, act.MERGED),
        ],
        draft=False,
        state="MERGED",
        merged_at=at(72),
    )
    # The first toggle is "ready for review": it opened as a draft.
    pr = history(f, started=at(-2))

    assert phases("pr", pr) == [
        ("pr_working", -2, 0),
        ("pr_draft", 0, 24),
        ("pr_open", 24, 48),
        ("pr_draft", 48, 50),
        ("pr_open", 50, 72),
        ("pr_merged", 72, None),
    ]
    assert [kind for kind, _ in events("pr", pr)] == [
        "pr_started",
        "pr_opened",
        "pr_ready_for_review",
        "pr_converted_to_draft",
        "pr_ready_for_review",
        "pr_merged",
    ]


def test_a_closed_pr_reopened_is_open_again():
    f = facts([item(10, act.CLOSED), item(30, act.REOPENED)])

    assert phases("pr", history(f)) == [
        ("pr_open", 0, 10),
        ("pr_closed", 10, 30),
        ("pr_open", 30, None),
    ]


def test_review_waits_is_approved_and_the_approval_goes_stale_on_a_push():
    f = facts(
        [
            item(2, act.REVIEW_REQUESTED, subject="lee"),
            item(10, act.REVIEW, actor="lee", detail="approved"),
            item(20, act.COMMIT, oid="c1"),
        ]
    )

    # Not approved now: the approval ended at the push after it.
    assert phases("review", history(f, review_now="none")) == [
        ("review_waiting", 2, 10),
        ("review_is_approved", 10, 20),
    ]
    assert phases("review", history(f, review_now="approved")) == [
        ("review_waiting", 2, 10),
        ("review_is_approved", 10, None),
    ]
    assert events("review", history(f)) == [
        ("review_requested", 2),
        ("review_approved", 10),
    ]


def test_changes_requested_is_a_review_span():
    f = facts(
        [
            item(2, act.REVIEW_REQUESTED, subject="lee"),
            item(5, act.REVIEW, actor="lee", detail="requested changes"),
            item(9, act.REVIEW, actor="lee", detail="approved"),
        ]
    )

    assert phases("review", history(f, review_now="approved")) == [
        ("review_waiting", 2, 5),
        ("review_is_changes_requested", 5, 9),
        ("review_is_approved", 9, None),
    ]
    assert [kind for kind, _ in events("review", history(f))] == [
        "review_requested",
        "review_changes",
        "review_approved",
    ]


def test_asking_the_reviewer_who_requested_changes_again_waits_for_them():
    f = facts(
        [
            item(2, act.REVIEW_REQUESTED, subject="lee"),
            item(5, act.REVIEW, actor="lee", detail="requested changes"),
            item(9, act.REVIEW_REQUESTED, subject="lee"),
        ]
    )

    assert phases("review", history(f)) == [
        ("review_waiting", 2, 5),
        ("review_is_changes_requested", 5, 9),
        ("review_waiting", 9, None),
    ]


def test_ci_is_waiting_then_failed_then_passed_per_commit():
    f = facts(
        [
            item(1, act.COMMIT, oid="c1", ci="FAILURE", ci_done=at(2)),
            item(3, act.COMMIT, oid="c2", ci="SUCCESS", ci_done=at(4)),
        ]
    )

    assert phases("ci", history(f)) == [
        ("ci_running", 1, 2),
        ("ci_failed", 2, 3),
        ("ci_running", 3, 4),
        ("ci_success", 4, None),
    ]


def test_a_gap_in_the_head_commits_ci_replaces_its_passed_span():
    f = replace(
        facts([item(1, act.COMMIT, oid="c1", ci="SUCCESS", ci_done=at(2))]),
        head_oid="c1",
        head_ci_gap=CiState.WAITING_FOR_APPROVAL,
    )

    assert phases("ci", history(f)) == [
        ("ci_running", 1, 2),
        ("ci_waiting_for_approval", 2, None),
    ]


def test_a_gap_belongs_to_the_head_commit_only():
    f = replace(
        facts(
            [
                item(1, act.COMMIT, oid="c1", ci="SUCCESS"),
                item(3, act.COMMIT, oid="c2", ci="SUCCESS"),
            ]
        ),
        head_oid="c2",
        head_ci_gap=CiState.NOT_RUN,
    )

    assert phases("ci", history(f)) == [
        ("ci_success", 1, 3),
        ("ci_not_run", 3, None),
    ]


def test_the_card_slot_reads_the_gap_in_amber():
    status = BranchStatus(
        pr=PrState.OPEN,
        ci=CiState.NOT_RUN,
        review=ReviewState.NONE,
        url="u",
    )
    state = LANES["ci"].current(LaneInputs(status=status))

    assert state is not None
    assert (state.kind, state.label) == ("ci_not_run", "Required check not run")


def test_a_merged_prs_open_spans_stop_at_the_merge():
    f = facts(
        [
            item(1, act.COMMIT, oid="c1", ci="SUCCESS"),
            item(10, act.MERGED),
        ],
        state="MERGED",
        merged_at=at(10),
    )

    assert phases("ci", history(f)) == [("ci_success", 1, 10)]


def test_the_slot_and_the_newest_row_entry_agree_for_review_and_ci():
    f = facts(
        [
            item(2, act.REVIEW_REQUESTED, subject="lee"),
            item(5, act.COMMIT, oid="c1", ci="FAILURE", ci_done=at(6)),
        ]
    )
    status = BranchStatus(
        pr=PrState.OPEN,
        ci=CiState.FAILED,
        review=ReviewState.REQUESTED,
        url="u",
    )
    states = {s.lane: s.kind for s in current_states(LaneInputs(status=status))}

    for lane in ("review", "ci"):
        (newest,) = [
            p for p in phases(lane, history(f, review_now="requested")) if p[2] is None
        ]
        assert newest[0] == states[lane], lane


def _recorded(kind: str) -> api.TimelineLane:
    rows = LaneRows(phases=[PhaseRow(at(1), None, kind, "")])
    wire = to_wire("ci", rows)
    assert wire is not None
    return wire


def test_github_replaces_what_was_recorded_and_a_task_without_facts_keeps_it():
    recorded = _recorded("ci_running")
    f = facts([item(1, act.COMMIT, oid="c1", ci="SUCCESS")])

    with_facts = with_pr_lanes([recorded], history(f))
    without = with_pr_lanes([recorded], history(None))

    (ci,) = [lane for lane in with_facts if lane.lane == "ci"]
    assert [p.kind for p in ci.phases] == ["ci_success"]
    (kept,) = [lane for lane in without if lane.lane == "ci"]
    assert [p.kind for p in kept.phases] == ["ci_running"]

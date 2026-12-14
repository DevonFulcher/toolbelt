"""When an autonomous agent may pick a task up, and the reason when it may not."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import product
from pathlib import Path

import pytest
from pydantic import ValidationError

from toolbelt.autonomous_agents.eligibility import (
    TaskFacts,
    World,
    agent_issues,
    agent_trigger,
    decide,
    global_blockers,
    working_days_between,
)
from toolbelt.autonomous_agents.limits import AgentLimits, load_limits
from toolbelt.autonomous_agents.screen import ScreenState
from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState
from toolbelt.git.stack.store import AgentRun, TokenCounts
from toolbelt.ui.next_action import ParentContext, SlackContext, next_action

# A Tuesday at noon, local time.
NOW = datetime(2026, 10, 13, 12, 0).astimezone()
LIMITS = AgentLimits()


def task(**changes) -> TaskFacts:
    base = TaskFacts(
        task_id="t1",
        action_kind="fix_ci",
        pr_open=True,
        pr_draft=False,
        head_sha="abc",
        last_commit_at=NOW - timedelta(hours=3),
        has_worktree=True,
        worktree_clean=True,
        worktree_busy=False,
        claimed_by_other=False,
        bot_reviews=0,
        failed_ci_commits=1,
    )
    return replace(base, **changes)


def world(runs=(), **changes) -> World:
    base = World(
        now=NOW,
        enabled=True,
        limits=LIMITS,
        screen=ScreenState(awake=True, locked=False),
        auth_ok=True,
        runs=list(runs),
    )
    return replace(base, **changes)


def run(
    *,
    task_id="t1",
    head="abc",
    started=NOW - timedelta(hours=2),
    ended: datetime | None = None,
    cost=0.01,
    state="succeeded",
    trigger="fix_ci",
) -> AgentRun:
    return AgentRun(
        run_id=f"r-{started.timestamp()}-{task_id}",
        task_id=task_id,
        repo_id=1,
        branch="devon/a",
        trigger=trigger,
        head_sha=head,
        model=LIMITS.model,
        state=state,
        started_at=started,
        ended_at=ended
        if ended is not None
        else (None if state == "running" else started + timedelta(minutes=5)),
        session_id=None,
        turns=5,
        cost_usd=cost,
        tokens=TokenCounts(),
        summary=None,
        error=None,
    )


def reason_code(task_facts: TaskFacts, w: World) -> str | None:
    reason = decide(task_facts, w)
    return reason.code if reason else None


# ---- working days ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2026, 10, 13), date(2026, 10, 13), 0),
        (date(2026, 10, 12), date(2026, 10, 13), 1),  # Mon -> Tue
        (date(2026, 10, 12), date(2026, 10, 15), 3),  # Mon -> Thu
        (date(2026, 10, 12), date(2026, 10, 16), 4),  # Mon -> Fri
        (date(2026, 10, 9), date(2026, 10, 12), 1),  # Fri -> Mon: weekend skipped
        (date(2026, 10, 9), date(2026, 10, 14), 3),  # Fri -> Wed
        (date(2026, 10, 10), date(2026, 10, 11), 0),  # Sat -> Sun
    ],
)
def test_working_days_skip_weekends(start, end, expected):
    assert working_days_between(start, end) == expected


# ---- a task that may start -------------------------------------------------------------------


def test_a_healthy_task_with_agents_on_may_start():
    assert decide(task(), world()) is None


# ---- reasons, most task-specific first -----------------------------------------------------------


def test_agents_switched_off_is_the_reason_for_every_task():
    assert reason_code(task(), world(enabled=False)) == "disabled"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"pr_open": False}, "pr_not_open"),
        ({"pr_draft": True}, "draft"),
        ({"last_commit_at": None}, "inactive"),
        ({"claimed_by_other": True}, "claimed"),
        ({"has_worktree": False}, "no_worktree"),
        ({"worktree_busy": True}, "worktree_busy"),
        ({"worktree_clean": False}, "worktree_dirty"),
        ({"bot_reviews": 3}, "thrash"),
        ({"failed_ci_commits": 3}, "thrash"),
    ],
)
def test_task_conditions(changes, code):
    assert reason_code(task(**changes), world()) == code


def test_a_pr_left_to_the_user_for_re_blocking_says_why_when_it_is_known():
    plain = decide(task(failed_ci_commits=14), world())
    explained = decide(
        task(
            failed_ci_commits=14, ci_history="CI failed on 14 of the last 28 commits."
        ),
        world(),
    )

    assert plain is not None and explained is not None
    assert explained.code == "thrash"
    assert explained.text == plain.text + " CI failed on 14 of the last 28 commits."


def test_a_draft_is_left_to_the_user_whatever_else_is_true_of_it():
    reason = decide(
        task(pr_draft=True, claimed_by_other=True, worktree_clean=False), world()
    )

    assert reason is not None and reason.code == "draft"
    assert "draft" in reason.text


def test_a_closed_pr_is_not_open_before_it_is_a_draft():
    assert reason_code(task(pr_open=False, pr_draft=True), world()) == "pr_not_open"


def test_a_branch_untouched_for_more_than_three_working_days_is_inactive():
    # Tuesday noon: Friday 09:00 is 2 working days back (Mon, Tue), Monday of
    # last week is 6.
    assert decide(task(last_commit_at=NOW - timedelta(days=4)), world()) is None
    old = decide(task(last_commit_at=NOW - timedelta(days=8)), world())
    assert old is not None and old.code == "inactive"
    assert "working days" in old.text


def test_the_runs_already_made_on_this_commit_are_limited():
    runs = [run(started=NOW - timedelta(days=2)), run(started=NOW - timedelta(days=3))]

    assert reason_code(task(), world(runs)) == "runs_per_head"
    assert reason_code(task(head_sha="new"), world(runs)) is None


def test_runs_that_did_another_job_on_this_commit_do_not_count_against_the_limit():
    ci_runs = [
        run(started=NOW - timedelta(days=2)),
        run(started=NOW - timedelta(days=3)),
    ]

    assert reason_code(task(action_kind="fix_ci"), world(ci_runs)) == "runs_per_head"
    # The same commit, but the job now is the comments: the CI runs were another job.
    assert reason_code(task(action_kind="resolve_comments"), world(ci_runs)) is None


def test_the_limit_counts_each_job_on_its_own():
    runs = [
        run(started=NOW - timedelta(days=2), trigger="resolve_comments"),
        run(started=NOW - timedelta(days=3), trigger="resolve_comments"),
        run(started=NOW - timedelta(days=4), trigger="fix_ci"),
    ]

    assert (
        reason_code(task(action_kind="resolve_comments"), world(runs))
        == "runs_per_head"
    )
    assert reason_code(task(action_kind="fix_ci"), world(runs)) is None


def test_runs_in_24_hours_are_limited_per_task_and_say_when_it_clears():
    runs = [
        run(head=f"h{i}", started=NOW - timedelta(hours=20 - i, minutes=0))
        for i in range(3)
    ]

    reason = decide(task(head_sha="fresh"), world(runs))

    assert reason is not None and reason.code == "task_runs_per_day"
    assert reason.until == runs[0].started_at + timedelta(hours=24)


def test_one_tasks_spend_in_24_hours_is_limited():
    runs = [run(head="h1", started=NOW - timedelta(hours=3), cost=0.60)]

    assert reason_code(task(head_sha="fresh"), world(runs)) == "task_usd_per_day"


def test_other_tasks_runs_do_not_count_against_this_one():
    runs = [
        run(task_id="other", head="abc", started=NOW - timedelta(hours=1))
        for _ in range(5)
    ]

    assert reason_code(task(), world(runs)) is None


# ---- all agents ---------------------------------------------------------------------------------


def test_the_global_daily_cap_blocks_every_task_and_says_when_it_clears():
    runs = [
        run(task_id=f"x{i}", started=NOW - timedelta(hours=10 - i), cost=1.0)
        for i in range(3)
    ]

    reason = decide(task(), world(runs))

    assert reason is not None and reason.code == "global_usd_per_day"
    assert reason.until == runs[0].started_at + timedelta(hours=24)


def test_the_global_monthly_cap_clears_on_the_first_of_next_month():
    runs = [run(task_id="x", started=NOW - timedelta(days=5), cost=30.0)]

    reason = decide(task(), world(runs))

    assert reason is not None and reason.code == "global_usd_per_month"
    assert reason.until == datetime(2026, 11, 1, tzinfo=UTC)


def test_the_monthly_cap_rolls_over_a_december():
    december = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    runs = [run(task_id="x", started=december - timedelta(days=2), cost=31.0)]

    (reason,) = global_blockers(world(runs, now=december))

    assert reason.until == datetime(2027, 1, 1, tzinfo=UTC)


def test_sign_in_and_the_screen_block_every_task():
    assert reason_code(task(), world(auth_ok=False)) == "auth"
    assert (
        reason_code(task(), world(screen=ScreenState(False, False))) == "screen_asleep"
    )
    assert reason_code(task(), world(screen=ScreenState(True, True))) == "screen_locked"


def test_an_unread_screen_or_unchecked_sign_in_does_not_block():
    assert decide(task(), world(screen=None, auth_ok=None)) is None


def test_another_tasks_working_run_does_not_hold_this_task_back():
    runs = [run(task_id="other", state="running")]

    assert decide(task(), world(runs)) is None


def test_a_task_waits_out_a_back_off_after_its_last_run():
    ended = NOW - timedelta(minutes=3)
    runs = [run(head="old", started=ended - timedelta(minutes=5), ended=ended)]

    reason = decide(task(head_sha="new"), world(runs))

    assert reason is not None and reason.code == "backoff"
    assert reason.until == ended + timedelta(seconds=LIMITS.backoff_seconds)


def test_the_back_off_is_over_after_it_passes():
    ended = NOW - timedelta(minutes=30)
    runs = [run(head="old", started=ended - timedelta(minutes=5), ended=ended)]

    assert decide(task(head_sha="new"), world(runs)) is None


def test_the_banner_lists_everything_stopping_all_agents():
    codes = [
        b.code
        for b in global_blockers(
            world(enabled=False, auth_ok=False, screen=ScreenState(True, True))
        )
    ]

    assert codes == ["disabled", "auth", "screen_locked"]


# ---- limits ----------------------------------------------------------------------------------------


def test_limits_default_to_conservative_values():
    limits = AgentLimits()

    assert (limits.model, limits.run_usd, limits.run_turns) == (
        "claude-sonnet-5-5",
        0.25,
        40,
    )
    assert limits.run_timeout_seconds == 900
    assert (limits.global_usd_per_day, limits.global_usd_per_month) == (3.0, 30.0)


def test_config_overrides_only_what_it_names(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text("agents:\n  run_usd: 0.5\n  global_usd_per_day: 5\nother: 1\n")

    limits = load_limits(config)

    assert (limits.run_usd, limits.global_usd_per_day, limits.run_turns) == (
        0.5,
        5.0,
        40,
    )


def test_no_config_or_no_agents_section_gives_the_defaults(tmp_path: Path):
    assert load_limits(tmp_path / "missing.yaml") == AgentLimits()
    config = tmp_path / "config.yaml"
    config.write_text("dotfiles:\n  repos: []\n")
    assert load_limits(config) == AgentLimits()


def test_an_unknown_or_nonpositive_limit_is_rejected(tmp_path: Path):
    config = tmp_path / "config.yaml"
    config.write_text("agents:\n  run_usd: 0\n")
    with pytest.raises(ValidationError):
        load_limits(config)
    config.write_text("agents:\n  rn_usd: 1\n")
    with pytest.raises(ValidationError):
        load_limits(config)


# ---- starting a run by hand -----------------------------------------------------------------


def override_code(task_facts: TaskFacts, w: World) -> str | None:
    reason = decide(task_facts, w, override=True)
    return reason.code if reason else None


@pytest.mark.parametrize(
    "changes",
    [
        {"pr_draft": True},
        {"last_commit_at": None},
        {"bot_reviews": 3},
        {"failed_ci_commits": 3},
    ],
)
def test_a_person_can_start_a_run_the_agents_rules_hold_back(changes):
    assert override_code(task(**changes), world()) is None


def test_a_person_can_start_past_the_run_limits_the_screen_and_the_back_off():
    runs = [
        run(started=NOW - timedelta(hours=3), ended=NOW - timedelta(minutes=1)),
        run(started=NOW - timedelta(hours=2), ended=NOW - timedelta(minutes=1)),
        run(started=NOW - timedelta(hours=1), ended=NOW - timedelta(minutes=1)),
    ]
    asleep = world(runs=runs, screen=ScreenState(awake=False, locked=True))

    assert reason_code(task(), asleep) is not None
    assert override_code(task(), asleep) is None


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"pr_open": False}, "pr_not_open"),
        ({"claimed_by_other": True}, "claimed"),
        ({"has_worktree": False}, "no_worktree"),
        ({"worktree_busy": True}, "worktree_busy"),
        ({"worktree_clean": False}, "worktree_dirty"),
    ],
)
def test_what_is_unsafe_or_impossible_stays_even_for_a_person(changes, code):
    assert override_code(task(**changes), world()) == code


def test_the_spend_caps_and_sign_in_stay_even_for_a_person():
    assert override_code(task(), world(auth_ok=False)) == "auth"
    over = [run(cost=LIMITS.global_usd_per_day + 1)]
    assert override_code(task(), world(runs=over)) == "global_usd_per_day"
    assert override_code(task(), world(enabled=False)) == "disabled"


def test_an_overridden_reason_does_not_hide_one_that_stays():
    assert override_code(task(pr_draft=True, claimed_by_other=True), world()) == (
        "claimed"
    )


def test_a_task_with_a_run_working_on_it_is_working_whatever_the_run_changed():
    runs = [run(state="running")]

    assert reason_code(task(worktree_clean=False), world(runs=runs)) == "working"
    assert override_code(task(), world(runs=runs)) == "working"


# ---- a question for the user -----------------------------------------------------------------


def test_a_task_with_a_question_for_the_user_is_held_whatever_else_is_true():
    assert reason_code(task(deciding=True), world()) == "deciding"
    assert reason_code(task(deciding=True, pr_draft=True), world()) == "deciding"


def test_an_answered_question_is_said_to_wait_for_the_resume_not_for_an_answer():
    asked = decide(task(deciding=True), world())
    answered = decide(task(deciding=True, answered=True), world())

    assert asked is not None and answered is not None
    assert "answer it" in asked.text
    assert "answered" in answered.text and "answer it" not in answered.text


def test_a_held_task_cannot_be_started_by_hand():
    assert override_code(task(deciding=True), world()) == "deciding"


def test_a_run_that_resumes_another_is_not_another_try():
    tries = [
        replace(
            run(head="abc", started=NOW - timedelta(hours=20 - i)), resumed_from="r0"
        )
        for i in range(LIMITS.task_runs_per_head + LIMITS.task_runs_per_day)
    ]

    assert decide(task(), world(runs=tries)) is None


def test_a_run_that_asked_still_counts_as_a_try():
    asked = [run(head="abc", started=NOW - timedelta(hours=3), state="deciding")]
    tries = asked * 1 + [run(head="abc", started=NOW - timedelta(hours=2))]

    assert reason_code(task(), world(runs=tries)) == "runs_per_head"


def test_what_an_agent_acts_on_is_what_the_card_says_for_every_status():
    """``agent_trigger`` and the card's full-context ``next_action`` cannot
    drift: whenever the former is a kind, the latter is that kind or (when a
    claim, an agent or a question holds the branch) would be, for whatever the
    parent and Slack say. The exception is a bot's unresolved comments on an
    open PR: the trigger is ``resolve_comments`` while the card shows what it
    otherwise would (never a conflict or failing CI: those win on both)."""
    parents = (
        None,
        ParentContext("p", PrState.OPEN),
        ParentContext("p", PrState.MERGED),
    )
    slacks = (None, SlackContext(posted=False), SlackContext(True, bump_due=True))
    triggers = set()
    for pr, ci, review, (comments, bots), conflicts, replied_at in product(
        PrState,
        CiState,
        ReviewState,
        ((0, 0), (2, 0), (2, 2)),
        (False, True),
        (None, NOW - timedelta(hours=1)),
    ):
        status = BranchStatus(
            pr=pr,
            ci=ci,
            review=review,
            url=None if pr is PrState.NONE else "https://github.com/o/r/pull/5",
            open_comments=comments,
            bot_comments=bots,
            replied_at=replied_at,
            has_conflicts=conflicts,
        )
        trigger = agent_trigger(status, NOW)
        if trigger is None:
            continue
        triggers.add(trigger)
        if trigger == "resolve_comments":
            assert pr is PrState.OPEN and bots > 0
            assert next_action(status, None, now=NOW).kind not in (
                "resolve_conflicts",
                "fix_ci",
            )
            continue
        for parent, slack, claimed, deciding, validated in product(
            parents, slacks, (False, True), (False, True), (False, True)
        ):
            card = next_action(
                status,
                parent,
                claimed=claimed,
                deciding=deciding,
                slack=slack,
                validated=validated,
                now=NOW,
            )
            assert trigger in (
                card.kind,
                card.would_be.kind if card.would_be else None,
            ), (status, parent, slack, claimed, deciding)
    assert triggers == {"resolve_conflicts", "fix_ci", "resolve_comments"}


def test_a_status_with_nothing_for_an_agent_has_no_trigger():
    status = BranchStatus(
        pr=PrState.OPEN, ci=CiState.SUCCESS, review=ReviewState.APPROVED, url="u"
    )

    assert agent_trigger(status, NOW) is None


def test_unresolved_threads_alone_give_an_agent_no_trigger_but_failing_ci_still_does():
    threads = BranchStatus(
        pr=PrState.OPEN,
        ci=CiState.SUCCESS,
        review=ReviewState.NONE,
        url="u",
        open_comments=2,
    )
    stale = replace(threads, replied_at=NOW - timedelta(hours=25))
    failing = replace(threads, ci=CiState.FAILED)

    assert agent_trigger(threads, NOW) is None
    assert agent_trigger(stale, NOW) is None
    assert agent_trigger(failing, NOW) == "fix_ci"


def open_with_bot_threads(**over) -> BranchStatus:
    base = BranchStatus(
        pr=PrState.OPEN,
        ci=CiState.WAITING_FOR_APPROVAL,
        review=ReviewState.NONE,
        url="u",
        open_comments=3,
        bot_comments=2,
    )
    return replace(base, **over)


@pytest.mark.parametrize(
    "over",
    [
        {"ci": CiState.WAITING_FOR_APPROVAL},
        {"ci": CiState.RUNNING},
        {"ci": CiState.SUCCESS, "review": ReviewState.REQUESTED},
        {"ci": CiState.SUCCESS, "review": ReviewState.APPROVED},
    ],
)
def test_a_bots_unresolved_comments_on_an_open_pr_are_picked_up_whatever_the_card_says(
    over,
):
    assert agent_trigger(open_with_bot_threads(**over), NOW) == "resolve_comments"


def test_conflicts_and_failing_ci_still_win_over_a_bots_comments():
    assert (
        agent_trigger(open_with_bot_threads(has_conflicts=True), NOW)
        == "resolve_conflicts"
    )
    assert agent_trigger(open_with_bot_threads(ci=CiState.FAILED), NOW) == "fix_ci"


def test_a_draft_a_closed_pr_or_only_a_persons_threads_are_not_picked_up():
    assert agent_trigger(open_with_bot_threads(pr=PrState.DRAFT), NOW) is None
    assert agent_trigger(open_with_bot_threads(pr=PrState.MERGED), NOW) is None
    assert agent_trigger(open_with_bot_threads(bot_comments=0), NOW) is None


def test_a_bots_comments_are_held_back_like_any_other_trigger():
    task_ = task(action_kind="resolve_comments", deciding=True)

    assert reason_code(task_, world()) == "deciding"
    assert (
        reason_code(task(action_kind="resolve_comments", worktree_clean=False), world())
        == "worktree_dirty"
    )
    assert (
        reason_code(task(action_kind="resolve_comments", bot_reviews=3), world())
        == "thrash"
    )


def test_every_issue_of_an_open_pr_is_listed_in_the_order_they_are_worked():
    everything = open_with_bot_threads(has_conflicts=True, ci=CiState.FAILED)

    assert agent_issues(everything, NOW) == (
        "resolve_conflicts",
        "resolve_comments",
        "fix_ci",
    )
    assert agent_issues(open_with_bot_threads(ci=CiState.FAILED), NOW) == (
        "resolve_comments",
        "fix_ci",
    )
    assert agent_issues(open_with_bot_threads(has_conflicts=True), NOW) == (
        "resolve_conflicts",
        "resolve_comments",
    )


def test_failing_ci_alone_is_the_one_issue_and_nothing_gives_none():
    failing = BranchStatus(
        pr=PrState.OPEN, ci=CiState.FAILED, review=ReviewState.NONE, url="u"
    )
    green = replace(failing, ci=CiState.SUCCESS, review=ReviewState.APPROVED)

    assert agent_issues(failing, NOW) == ("fix_ci",)
    assert agent_issues(green, NOW) == ()
    assert agent_issues(open_with_bot_threads(pr=PrState.DRAFT), NOW) == ()


def test_the_first_issue_is_what_agent_trigger_would_say_unless_a_later_kind_outranks_it():
    status = open_with_bot_threads(ci=CiState.FAILED)

    assert agent_trigger(status, NOW) == "fix_ci"
    assert agent_issues(status, NOW)[0] == "resolve_comments"

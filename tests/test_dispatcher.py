"""The dispatcher: which tasks an autonomous agent should be on, and why not.
PR lookups, git, claims, the clock and the screen are all injected."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import git

from toolbelt.autonomous_agents.branch_state import (
    BranchState,
    RepoFactsCache,
    inspect_branch,
)
from toolbelt.autonomous_agents.dispatcher import (
    Dispatcher,
    DispatchTask,
    OverrideRefused,
    bot_reviews,
    failed_ci_commits,
)
from toolbelt.autonomous_agents.eligibility import resume_blocker
from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.screen import ScreenState
from toolbelt.git.stack.status import (
    NO_PR,
    BranchStatus,
    CiState,
    PrState,
    ReviewState,
)
from toolbelt.git.stack.store import AgentRun, TokenCounts
from toolbelt.parking.model import Park
from toolbelt.task_claims.resolution import TrackedTask
from toolbelt.ui.claims_feed import BranchHolder
from toolbelt.ui.live_status import SavedSnapshot
from toolbelt.ui.pr_activity import PrFacts, TimelineItem
from toolbelt.ui.pr_fetch import PrSnapshot

NOW = datetime(2026, 10, 13, 17, 0, tzinfo=UTC)  # Tuesday, midday local (CDT)


def item(branch: str, repo_id: int = 1, worktree: bool = True) -> DispatchTask:
    return DispatchTask(
        task=TrackedTask(
            repo_id=repo_id,
            repo_name="api",
            branch=branch,
            task_id=f"id-{branch}",
            task_ref=None,
            worktree=Path(f"/wt/{branch}") if worktree else None,
        ),
        repo_path=Path("/repo"),
    )


def status(**changes) -> BranchStatus:
    base = {
        "pr": PrState.OPEN,
        "ci": CiState.FAILED,
        "review": ReviewState.NONE,
        "url": None,
    }
    return BranchStatus(**{**base, **changes})


def facts(items=()) -> PrFacts:
    return PrFacts(
        number=1,
        title="t",
        author="me",
        base_ref="main",
        head_oid="abc",
        state="OPEN",
        is_draft=False,
        created_at=NOW,
        merged_at=None,
        closed_at=None,
        requested_reviewers=(),
        commit_rollups=(),
        items=tuple(items),
    )


def holder(kind: str = "agent", state: str = "idle") -> BranchHolder:
    return BranchHolder(
        holder="h", kind=kind, state=state, link=None, started_at=NOW, stale=False
    )


class Rig:
    """A dispatcher over fakes; tweak the attributes, then ``tick``."""

    def __init__(self, tasks: list[DispatchTask], snapshots: dict[str, PrSnapshot]):
        self.tasks = tasks
        self.snapshots = snapshots
        self.fetched: list[str] = []
        self.enabled = True
        self.screen: ScreenState | None = ScreenState(True, False)
        self.signed_in = True
        self.holders: dict[str, tuple[BranchHolder, ...]] = {}
        self.runs: list[AgentRun] = []
        self.state = BranchState(
            exists=True,
            head_sha="abc",
            last_commit_at=NOW - timedelta(hours=3),
            clean=True,
            busy=False,
        )
        self.launched: list[str] = []
        self.launching = True
        self.monotonic = 0.0
        #: The active park of a branch, by branch.
        self.parks: dict[str, Park] = {}

        #: Branches whose fetch raises this.
        self.failing: dict[str, Exception] = {}
        self.github_wait = 0.0
        #: The saved lookups the dispatcher falls back on, by branch.
        self.saved: dict[str, SavedSnapshot] = {}

        async def fetch(branch: str, _path: Path) -> PrSnapshot:
            self.fetched.append(branch)
            if branch in self.failing:
                raise self.failing[branch]
            return self.snapshots[branch]

        async def launch(decision) -> None:
            self.launched.append(decision.branch)

        self.explained: list[tuple[Path, int]] = []
        self.explanation: str | None = "CI fails in Integration tests."
        self.explaining_fails = False

        async def explain_ci(path: Path, number: int) -> str | None:
            self.explained.append((path, number))
            if self.explaining_fails:
                raise RuntimeError("GitHub is down")
            return self.explanation

        self.dispatcher = Dispatcher(
            tasks=lambda: self.tasks,
            fetch=fetch,
            holders=lambda repo_id, branch: self.holders.get(branch, ()),
            inspect=lambda _item: self.state,
            runs=lambda: self.runs,
            enabled=lambda: self.enabled,
            limits=AgentLimits(),
            screen=lambda: self.screen,
            signed_in=lambda: self.signed_in,
            wall_clock=lambda: NOW,
            clock=lambda: self.monotonic,
            launch=launch,
            launching=lambda: self.launching,
            explain_ci=explain_ci,
            github_wait=lambda: self.github_wait,
            saved=lambda branch, _path: self.saved.get(branch),
            park=lambda repo_id, branch: self.parks.get(branch),
        )

    def tick(self) -> None:
        asyncio.run(self.dispatcher.tick())

    def decision(self, branch: str):
        return self.dispatcher.decisions.get((1, branch))


def rig(**snapshots: PrSnapshot) -> Rig:
    return Rig([item(name) for name in snapshots], dict(snapshots))


# ---- which tasks get a decision -------------------------------------------------------------------


def test_only_tasks_whose_next_action_is_an_agents_get_a_decision():
    r = rig(
        ci_failed=PrSnapshot(status(), None),
        conflicts=PrSnapshot(status(ci=CiState.NONE, has_conflicts=True), None),
        comments=PrSnapshot(status(ci=CiState.SUCCESS, open_comments=2), None),
        approved=PrSnapshot(
            status(ci=CiState.SUCCESS, review=ReviewState.APPROVED), None
        ),
        no_pr=PrSnapshot(NO_PR, None),
        waiting=PrSnapshot(status(ci=CiState.RUNNING), None),
    )

    r.tick()

    assert {b: r.decision(b).trigger for (_, b) in r.dispatcher.decisions} == {
        "ci_failed": "fix_ci",
        "conflicts": "resolve_conflicts",
    }


def test_a_branch_with_conflicts_comments_and_failing_ci_gets_one_decision_for_all_three():
    r = rig(
        a=PrSnapshot(status(has_conflicts=True, open_comments=2, bot_comments=2), None)
    )

    r.tick()

    assert len(r.dispatcher.decisions) == 1
    decision = r.decision("a")
    assert decision.trigger == "resolve_conflicts"
    assert decision.issues == ("resolve_conflicts", "resolve_comments", "fix_ci")
    assert r.launched == ["a"]


def test_failing_ci_alone_is_one_issue_as_before():
    r = rig(a=PrSnapshot(status(), None))

    r.tick()

    assert r.decision("a").trigger == "fix_ci"
    assert r.decision("a").issues == ("fix_ci",)


def test_a_bots_comments_and_failing_ci_are_taken_together_in_one_run():
    r = rig(a=PrSnapshot(status(open_comments=1, bot_comments=1), None))

    r.tick()

    assert r.decision("a").issues == ("resolve_comments", "fix_ci")
    assert r.decision("a").trigger == "resolve_comments"
    assert r.launched == ["a"]


def test_a_task_an_agent_may_start_on_has_no_reason_and_is_launched():
    r = rig(a=PrSnapshot(status(), None))

    r.tick()

    assert r.decision("a").may_start
    assert r.launched == ["a"]
    assert r.dispatcher.ticked_at == NOW


def test_with_no_launcher_it_is_a_dry_run_that_only_decides():
    r = rig(a=PrSnapshot(status(), None))
    r.dispatcher._launch = None

    r.tick()

    assert r.decision("a").may_start


# ---- reasons -------------------------------------------------------------------------------------------


def test_agents_off_means_nothing_is_fetched_decided_or_launched():
    r = rig(a=PrSnapshot(status(), None))
    r.enabled = False

    r.tick()

    assert r.dispatcher.decisions == {}
    assert r.fetched == [] and r.launched == []
    assert [b.code for b in r.dispatcher.blockers] == ["disabled"]
    assert r.dispatcher.ticked_at == NOW


def test_a_person_or_interactive_session_holding_the_task_blocks_it():
    r = rig(a=PrSnapshot(status(), None))
    r.holders["a"] = (holder("agent", "idle"),)

    r.tick()

    assert r.decision("a").reason.code == "claimed"


def test_an_autonomous_holder_is_not_another_claimant():
    r = rig(a=PrSnapshot(status(), None))
    r.holders["a"] = (holder("autonomous", "working"),)

    r.tick()

    assert r.decision("a").reason is None


def test_branch_state_reasons():
    r = rig(a=PrSnapshot(status(), None))

    r.state = BranchState(
        True, "abc", NOW - timedelta(hours=1), clean=False, busy=False
    )
    r.tick()
    assert r.decision("a").reason.code == "worktree_dirty"

    r.state = BranchState(True, "abc", NOW - timedelta(hours=1), clean=True, busy=True)
    r.tick()
    assert r.decision("a").reason.code == "worktree_busy"

    r.state = BranchState(True, "abc", NOW - timedelta(days=20), clean=True, busy=False)
    r.tick()
    assert r.decision("a").reason.code == "inactive"


def test_a_branch_with_no_worktree_has_that_reason():
    r = Rig([item("a", worktree=False)], {"a": PrSnapshot(status(), None)})

    r.tick()

    assert r.decision("a").reason.code == "no_worktree"


def test_sign_in_and_the_screen_show_as_reasons_and_in_the_banner():
    r = rig(a=PrSnapshot(status(), None))
    r.screen = ScreenState(True, True)

    r.tick()

    assert r.decision("a").reason.code == "screen_locked"
    assert [b.code for b in r.dispatcher.blockers] == ["screen_locked"]


def test_past_runs_count_toward_the_limits():
    r = rig(a=PrSnapshot(status(), None))
    r.runs = [
        AgentRun(
            run_id=f"r{i}",
            task_id="id-a",
            repo_id=1,
            branch="a",
            trigger="fix_ci",
            head_sha="abc",
            model="m",
            state="succeeded",
            started_at=NOW - timedelta(days=2, hours=i),
            ended_at=NOW - timedelta(days=2, hours=i) + timedelta(minutes=3),
            session_id=None,
            turns=3,
            cost_usd=0.01,
            tokens=TokenCounts(),
            summary=None,
            error=None,
        )
        for i in range(2)
    ]

    r.tick()

    assert r.decision("a").reason.code == "runs_per_head"


# ---- thrash signals ---------------------------------------------------------------------------------


def test_bot_reviews_and_commits_with_failed_ci_are_counted_from_the_pr_history():
    history = facts(
        [
            TimelineItem(NOW, "review", "copilot-pull-request-reviewer[bot]"),
            TimelineItem(NOW, "review", "Copilot"),
            TimelineItem(NOW, "review", "alice"),
            TimelineItem(NOW, "commit", "me", oid="c1", ci="FAILURE"),
            TimelineItem(NOW, "commit", "me", oid="c1", ci="FAILURE"),
            TimelineItem(NOW, "commit", "me", oid="c2", ci="ERROR"),
            TimelineItem(NOW, "commit", "me", oid="c3", ci="SUCCESS"),
        ]
    )

    assert bot_reviews(history) == 2
    assert failed_ci_commits(history) == 2
    assert (bot_reviews(None), failed_ci_commits(None)) == (0, 0)


def test_a_pr_that_keeps_failing_is_left_to_the_user():
    commits = [
        TimelineItem(NOW, "commit", "me", oid=f"c{i}", ci="FAILURE") for i in range(3)
    ]
    r = rig(a=PrSnapshot(status(), facts(commits)))

    r.tick()

    assert r.decision("a").reason.code == "thrash"


def failing_commits(count: int, head="abc") -> PrFacts:
    commits = [
        TimelineItem(NOW, "commit", "me", oid=f"c{i}", ci="FAILURE")
        for i in range(count)
    ]
    return replace(facts(commits), head_oid=head)


def test_a_pr_left_to_the_user_says_why_its_ci_keeps_failing():
    r = rig(a=PrSnapshot(status(), failing_commits(3)))

    r.tick()

    reason = r.decision("a").reason
    assert reason.code == "thrash"
    assert reason.text.endswith("so it is left to you. CI fails in Integration tests.")
    assert r.explained == [(Path("/repo"), 1)]


def test_only_a_pr_that_trips_the_guard_is_looked_into():
    r = rig(
        quiet=PrSnapshot(status(), failing_commits(2)),
        green=PrSnapshot(
            status(ci=CiState.SUCCESS, open_comments=1), failing_commits(0)
        ),
    )

    r.tick()

    assert r.explained == []


def test_a_pr_is_looked_into_once_per_head_commit():
    r = rig(a=PrSnapshot(status(), failing_commits(3)))
    r.tick()
    r.tick()
    assert len(r.explained) == 1

    r.snapshots["a"] = PrSnapshot(status(), failing_commits(4, head="def"))
    r.monotonic = 301  # the snapshot is fetched again
    r.tick()

    assert len(r.explained) == 2


def test_the_explanation_of_an_older_head_is_not_given_for_a_new_one():
    r = rig(a=PrSnapshot(status(), failing_commits(3)))
    r.tick()
    r.snapshots["a"] = PrSnapshot(status(), failing_commits(4, head="def"))
    r.explanation = "CI fails in Lint."
    r.monotonic = 301

    r.tick()

    assert "Integration tests" not in r.decision("a").reason.text
    assert r.decision("a").reason.text.endswith("CI fails in Lint.")


def test_when_looking_into_it_fails_the_decision_stands_without_the_explanation():
    r = rig(a=PrSnapshot(status(), failing_commits(3)))
    r.explaining_fails = True

    r.tick()

    reason = r.decision("a").reason
    assert reason.code == "thrash" and reason.text.endswith("so it is left to you.")


# ---- starting a run by hand, in the background ----------------------------------------------------


def start_by_hand(r: Rig, branch: str = "a") -> None:
    async def scenario() -> None:
        r.dispatcher.request_start((1, branch))
        r.starting_right_after = (1, branch) in r.dispatcher.starting
        await r.dispatcher.idle()

    asyncio.run(scenario())


def test_a_run_started_by_hand_reads_starting_until_it_has_started():
    r = rig(a=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.tick()

    start_by_hand(r)

    assert r.starting_right_after is True  # at once, before the decision is made
    assert r.dispatcher.starting == set()
    assert r.launched == ["a"]
    assert r.dispatcher.start_errors == {}


def test_a_refusal_is_kept_for_the_task_until_it_is_asked_again():
    r = rig(a=PrSnapshot(status(), None))
    r.holders["a"] = (holder("agent", "idle"),)
    r.tick()

    start_by_hand(r)

    assert "holds this task" in r.dispatcher.start_errors[(1, "a")]
    r.holders["a"] = ()
    r.launching = False  # only the request below starts a run
    r.tick()
    start_by_hand(r)
    assert r.dispatcher.start_errors == {} and r.launched == ["a"]


def test_a_task_with_nothing_for_an_agent_cannot_be_asked_for():
    r = rig(a=PrSnapshot(status(ci=CiState.SUCCESS, review=ReviewState.APPROVED), None))
    r.tick()

    with pytest.raises(KeyError):
        asyncio.run(_request(r))


async def _request(r: Rig) -> None:
    r.dispatcher.request_start((1, "a"))


def test_a_failure_to_start_is_shown_on_the_task_not_raised():
    r = rig(a=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.tick()

    async def failing(decision) -> None:
        raise RuntimeError("no worktree")

    r.dispatcher._launch = failing
    start_by_hand(r)

    assert r.dispatcher.start_errors[(1, "a")] == "Could not start a run: no worktree"


def test_asking_twice_while_one_is_starting_starts_one_run():
    r = rig(a=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.tick()

    async def scenario() -> None:
        r.dispatcher.request_start((1, "a"))
        r.dispatcher.request_start((1, "a"))
        await r.dispatcher.idle()

    asyncio.run(scenario())

    assert r.launched == ["a"]


def test_a_failed_fetch_leaves_only_that_task_undecided_and_says_why():
    r = rig(
        a=PrSnapshot(status(), None),
        b=PrSnapshot(status(), None),
        c=PrSnapshot(status(), None),
    )
    r.failing = {"b": RuntimeError("GitHub graphql rate limit exceeded")}
    r.github_wait = 600.0

    r.tick()

    assert sorted(b for _, b in r.dispatcher.decisions) == ["a", "c"]
    assert r.launched == ["a", "c"]
    failure = r.dispatcher.fetch_failures[(1, "b")]
    assert failure.error == "GitHub graphql rate limit exceeded"
    assert failure.retry_at == NOW + timedelta(seconds=600)
    assert list(r.dispatcher.fetch_failures) == [(1, "b")]


def test_merge_conflicts_are_decided_on_the_saved_lookup_when_github_cannot_be_asked():
    saved = PrSnapshot(status(has_conflicts=True), None)
    r = rig(a=saved)
    r.failing = {"a": RuntimeError("GitHub graphql rate limit exceeded")}
    r.github_wait = 600.0
    r.saved = {"a": SavedSnapshot(saved, 750.0)}

    r.tick()

    decision = r.decision("a")
    assert decision is not None and decision.may_start
    assert decision.trigger == "resolve_conflicts"
    assert decision.from_saved_lookup_seconds == 750.0
    assert r.launched == ["a"]
    assert r.dispatcher.fetch_failures[(1, "a")].error == (
        "GitHub graphql rate limit exceeded"
    )


def test_ci_and_comments_are_not_decided_on_a_saved_lookup():
    failing_ci = PrSnapshot(status(ci=CiState.FAILED), None)
    bot_threads = PrSnapshot(status(open_comments=2, bot_comments=2), None)
    r = rig(a=failing_ci, b=bot_threads)
    r.failing = {"a": RuntimeError("rate limited"), "b": RuntimeError("rate limited")}
    r.saved = {
        "a": SavedSnapshot(failing_ci, 60.0),
        "b": SavedSnapshot(bot_threads, 60.0),
    }

    r.tick()

    assert r.dispatcher.decisions == {}
    assert r.launched == []
    assert sorted(b for _, b in r.dispatcher.fetch_failures) == ["a", "b"]


def test_a_saved_lookup_is_used_only_while_the_fetch_fails():
    saved = PrSnapshot(status(has_conflicts=True), None)
    r = rig(a=saved)
    r.saved = {"a": SavedSnapshot(saved, 750.0)}

    r.tick()

    decision = r.decision("a")
    assert decision is not None and decision.from_saved_lookup_seconds is None
    assert r.dispatcher.saved_ages == {}


def test_a_task_whose_fetch_fails_is_not_decided_on_its_older_snapshot():
    r = rig(a=PrSnapshot(status(), None))
    r.tick()
    r.launched.clear()
    r.monotonic = 301
    r.failing = {"a": RuntimeError("502")}

    r.tick()

    assert r.dispatcher.decisions == {}
    assert r.launched == []
    assert r.dispatcher.fetch_failures[(1, "a")].error == "502"
    assert r.dispatcher.fetch_failures[(1, "a")].retry_at is None


def test_a_long_fetch_error_is_cut_short_for_the_card():
    r = rig(a=PrSnapshot(status(), None))
    r.failing = {"a": RuntimeError("x" * 500)}

    r.tick()

    assert r.dispatcher.fetch_failures[(1, "a")].error == "x" * 160 + "…"


def test_a_failed_fetch_is_tried_again_next_tick_and_the_failure_clears():
    r = rig(a=PrSnapshot(status(), None))
    r.failing = {"a": RuntimeError("502")}
    r.tick()

    r.failing = {}
    r.tick()

    assert r.fetched == ["a", "a"]
    assert r.dispatcher.fetch_failures == {}
    assert r.decision("a").may_start


# ---- polling GitHub --------------------------------------------------------------------------------


def test_every_task_is_asked_for_at_every_tick_and_nothing_is_kept_between_them():
    # How old a lookup may be is the lookup's business (the refresher's
    # saved lookups): the dispatcher keeps no copy that could be older.
    r = rig(a=PrSnapshot(status(), None))

    r.tick()
    r.tick()

    assert r.fetched == ["a", "a"]


def test_a_status_change_is_decided_on_at_the_next_tick():
    r = rig(a=PrSnapshot(status(), None))
    r.tick()
    assert r.decision("a") is not None

    # The saved lookup changed (the refresher saw it); no time passes.
    r.snapshots["a"] = PrSnapshot(status(ci=CiState.SUCCESS), None)
    r.tick()

    assert r.decision("a") is None


# ---- git ---------------------------------------------------------------------------------------------


def test_inspect_branch_reads_head_the_last_own_commit_and_a_clean_worktree(
    repo: Path, tmp_path: Path
):
    git("checkout", "-b", "devon/x", cwd=repo)
    (repo / "x.txt").write_text("x\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "own work", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)

    state = inspect_branch(repo, "devon/x", repo)

    assert state.head_sha == head
    assert state.last_commit_at is not None
    assert datetime.now(UTC) - state.last_commit_at < timedelta(minutes=5)
    assert (state.clean, state.busy) == (True, False)


def test_inspect_branch_ignores_merge_commits_and_other_authors(repo: Path):
    git("checkout", "-b", "devon/x", cwd=repo)
    (repo / "x.txt").write_text("x\n")
    git("add", "-A", cwd=repo)
    git("-c", "user.email=other@example.com", "commit", "-m", "theirs", cwd=repo)

    assert inspect_branch(repo, "devon/x", repo).last_commit_at is None


def test_inspect_branch_sees_uncommitted_changes_and_a_merge_in_progress(
    repo: Path, tmp_path: Path
):
    git("checkout", "-b", "devon/x", cwd=repo)
    (repo / "README.md").write_text("mine\n")
    git("commit", "-am", "mine", cwd=repo)
    git("checkout", "-b", "devon/y", "main", cwd=repo)
    (repo / "README.md").write_text("theirs\n")
    git("commit", "-am", "theirs", cwd=repo)
    git("checkout", "devon/x", cwd=repo)

    (repo / "dirty.txt").write_text("d\n")
    assert inspect_branch(repo, "devon/x", repo).clean is False
    (repo / "dirty.txt").unlink()

    import subprocess

    subprocess.run(
        ["git", "merge", "devon/y"], cwd=repo, capture_output=True, check=False
    )
    state = inspect_branch(repo, "devon/x", repo)

    assert state.busy is True


def test_inspect_branch_without_a_worktree_is_not_clean(repo: Path):
    git("checkout", "-b", "devon/x", cwd=repo)
    git("checkout", "main", cwd=repo)

    state = inspect_branch(repo, "devon/x", None)

    assert (state.clean, state.busy) == (False, False)


def test_a_commit_that_came_in_from_the_default_branch_is_not_work_on_the_branch(
    repo: Path,
):
    git("checkout", "-b", "devon/stale", cwd=repo)
    git("checkout", "main", cwd=repo)
    (repo / "main.txt").write_text("m\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "my commit on main", cwd=repo)
    git("push", "origin", "main", cwd=repo)
    git("checkout", "devon/stale", cwd=repo)
    git("merge", "main", cwd=repo)

    assert inspect_branch(repo, "devon/stale", repo).last_commit_at is None


def test_a_tracked_branch_with_no_local_branch_is_held_back_not_a_crash():
    r = rig(gone=PrSnapshot(status(), None))
    r.state = BranchState(
        exists=False, head_sha="", last_commit_at=None, clean=False, busy=False
    )

    r.tick()

    assert r.decision("gone").reason.code == "no_worktree"
    assert r.launched == []


def test_repo_facts_are_looked_up_once_for_the_branches_of_a_pass(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    from toolbelt.autonomous_agents import branch_state

    git("checkout", "-q", "-b", "devon/x", cwd=repo)
    calls = []
    real = branch_state._git

    def counting(root, *args):
        calls.append(args)
        return real(root, *args)

    monkeypatch.setattr(branch_state, "_git", counting)
    now = [100.0]
    facts = RepoFactsCache(ttl=5.0, clock=lambda: now[0])

    first = inspect_branch(repo, "devon/x", repo, facts)
    second = inspect_branch(repo, "devon/x", repo, facts)

    assert first == second
    assert [c for c in calls if c[:2] == ("config", "user.email")] == [
        ("config", "user.email")
    ]


def test_repo_facts_are_read_again_after_their_few_seconds(repo: Path):
    now = [100.0]
    facts = RepoFactsCache(ttl=5.0, clock=lambda: now[0])
    git("config", "user.email", "first@example.com", cwd=repo)

    assert facts.get(repo).email == "first@example.com"
    git("config", "user.email", "second@example.com", cwd=repo)
    assert facts.get(repo).email == "first@example.com"  # within the pass
    now[0] += 6.0

    assert facts.get(repo).email == "second@example.com"  # the next pass


def test_a_merge_in_progress_is_seen_with_one_lookup_for_every_marker(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    from toolbelt.autonomous_agents import branch_state

    git("checkout", "-q", "-b", "devon/x", cwd=repo)
    (repo / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n")
    calls = []
    real = branch_state._git

    def counting(root, *args):
        calls.append(args)
        return real(root, *args)

    monkeypatch.setattr(branch_state, "_git", counting)

    assert inspect_branch(repo, "devon/x", repo).busy is True
    assert len([c for c in calls if "--git-path" in c]) == 1


def test_inspect_branch_says_when_the_local_branch_does_not_exist(repo: Path):
    assert inspect_branch(repo, "devon/nope", None).exists is False


def test_a_failing_pass_is_reported_and_the_loop_carries_on():
    r = rig(a=PrSnapshot(status(), None))
    passes = {"n": 0}
    real = r.dispatcher.tick

    async def flaky() -> None:
        passes["n"] += 1
        if passes["n"] == 1:
            raise RuntimeError("gh is down")
        await real()

    r.dispatcher.tick = flaky  # type: ignore[method-assign]

    async def scenario() -> None:
        ticks = asyncio.Event()

        async def sleep(_seconds: float) -> None:
            await ticks.wait()
            ticks.clear()

        r.dispatcher._sleep = sleep
        task = asyncio.create_task(r.dispatcher.run())
        for _ in range(20):
            await asyncio.sleep(0)
        assert r.dispatcher.last_error == "RuntimeError: gh is down"
        ticks.set()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if r.dispatcher.ticked_at:
                break
        assert r.dispatcher.last_error is None
        assert r.decision("a") is not None
        task.cancel()

    asyncio.run(scenario())


class Passes:
    """Runs a dispatcher's loop with a tick that only ends when told to, and
    counts its passes."""

    def __init__(self, r: Rig) -> None:
        self.r = r
        self.count = 0
        self.tick_over = asyncio.Event()
        real = r.dispatcher.tick

        async def counted() -> None:
            self.count += 1
            await real()

        async def sleep(_seconds: float) -> None:
            await self.tick_over.wait()
            self.tick_over.clear()

        r.dispatcher.tick = counted  # type: ignore[method-assign]
        r.dispatcher._sleep = sleep

    async def settle(self) -> None:
        for _ in range(30):
            await asyncio.sleep(0)


def test_a_wake_runs_a_pass_without_the_tick_elapsing():
    r = rig(a=PrSnapshot(status(), None))
    passes = Passes(r)

    async def scenario() -> None:
        task = asyncio.create_task(r.dispatcher.run())
        await passes.settle()
        assert passes.count == 1

        r.snapshots["a"] = PrSnapshot(status(ci=CiState.SUCCESS), None)
        r.dispatcher.wake()
        await passes.settle()

        assert passes.count == 2
        assert r.decision("a") is None
        task.cancel()

    asyncio.run(scenario())


def test_wakes_in_a_burst_run_one_pass_and_the_tick_still_runs():
    r = rig(a=PrSnapshot(status(), None))
    passes = Passes(r)

    async def scenario() -> None:
        task = asyncio.create_task(r.dispatcher.run())
        await passes.settle()

        for _ in range(5):
            r.dispatcher.wake()
        await passes.settle()
        assert passes.count == 2

        passes.tick_over.set()  # the tick elapses with nothing woken
        await passes.settle()
        assert passes.count == 3
        task.cancel()

    asyncio.run(scenario())


def test_a_pass_that_wakes_the_dispatcher_causes_one_more_pass_and_no_loop():
    # A pass whose read finds the PR changed (the refresher looked it up and
    # called ``on_change``, which wakes the dispatcher): the next pass reads the
    # saved lookup and wakes nothing.
    r = rig(a=PrSnapshot(status(), None))
    passes = Passes(r)
    real_fetch = r.dispatcher._fetch
    looked_up = {"changed": False}

    async def fetch(branch: str, path: Path) -> PrSnapshot:
        if not looked_up["changed"]:
            looked_up["changed"] = True
            r.dispatcher.wake()
        return await real_fetch(branch, path)

    r.dispatcher._fetch = fetch

    async def scenario() -> None:
        task = asyncio.create_task(r.dispatcher.run())
        await passes.settle()
        assert passes.count == 2
        task.cancel()

    asyncio.run(scenario())


def test_with_the_start_switch_off_tasks_are_decided_but_nothing_is_launched():
    r = rig(a=PrSnapshot(status(), None))
    r.launching = False

    r.tick()

    assert r.decision("a").may_start
    assert r.launched == []
    assert r.dispatcher.dry_run is True


def test_with_the_start_switch_on_it_is_not_a_dry_run():
    r = rig(a=PrSnapshot(status(), None))

    r.tick()

    assert r.dispatcher.dry_run is False


def test_every_task_an_agent_may_take_is_started_in_one_pass():
    r = rig(
        a=PrSnapshot(status(), None),
        b=PrSnapshot(status(), None),
        c=PrSnapshot(status(), None),
    )

    r.tick()

    assert r.launched == ["a", "b", "c"]


def test_a_run_started_in_a_pass_counts_toward_the_limits_for_the_next_task():
    r = rig(
        a=PrSnapshot(status(), None),
        b=PrSnapshot(status(), None),
    )
    limits = r.dispatcher.limits

    async def launch(decision) -> None:
        r.launched.append(decision.branch)
        r.runs.append(
            AgentRun(
                run_id=f"r-{decision.branch}",
                task_id=decision.task_id,
                repo_id=1,
                branch=decision.branch,
                trigger=decision.trigger,
                head_sha="abc",
                model="m",
                state="running",
                started_at=NOW,
                ended_at=None,
                session_id=None,
                turns=0,
                cost_usd=limits.global_usd_per_day,
                tokens=TokenCounts(),
                summary=None,
                error=None,
            )
        )

    r.dispatcher._launch = launch

    r.tick()

    assert r.launched == ["a"]
    assert r.decision("b").reason.code == "global_usd_per_day"  # type: ignore[union-attr]


def test_a_draft_pr_is_held_back_with_that_reason_and_never_launched():
    r = rig(
        draft=PrSnapshot(status(pr=PrState.DRAFT), None),
        ready=PrSnapshot(status(), None),
    )

    r.tick()

    assert r.decision("draft").trigger == "fix_ci"
    assert r.decision("draft").reason.code == "draft"
    assert r.decision("ready").may_start
    assert r.launched == ["ready"]


# ---- starting a run by hand ------------------------------------------------------------------


def start_now(r: Rig, branch: str) -> None:
    asyncio.run(r.dispatcher.start_now((1, branch)))


def test_a_decision_says_whether_a_person_could_start_past_its_reason():
    r = rig(
        draft=PrSnapshot(status(pr=PrState.DRAFT), None),
        claimed=PrSnapshot(status(), None),
    )
    r.holders["claimed"] = (holder("agent", "idle"),)

    r.tick()

    assert r.decision("draft").can_override is True
    assert r.decision("claimed").can_override is False


def test_a_person_can_start_a_run_on_a_draft_the_agents_leave_alone():
    r = rig(draft=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.tick()
    assert r.launched == []

    start_now(r, "draft")

    assert r.launched == ["draft"]


def test_starting_by_hand_works_with_the_start_switch_off():
    r = rig(draft=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.launching = False
    r.tick()

    start_now(r, "draft")

    assert r.launched == ["draft"]


def test_starting_by_hand_is_refused_while_a_reason_that_stays_is_true():
    r = rig(a=PrSnapshot(status(), None))
    r.holders["a"] = (holder("agent", "idle"),)
    r.tick()

    with pytest.raises(OverrideRefused) as refused:
        start_now(r, "a")

    assert refused.value.reason.code == "claimed"
    assert r.launched == []


def test_starting_by_hand_on_a_task_with_nothing_for_an_agent_is_unknown():
    r = rig(a=PrSnapshot(status(ci=CiState.SUCCESS), None))
    r.tick()

    with pytest.raises(KeyError):
        start_now(r, "a")


def test_a_person_can_start_a_run_on_a_task_nothing_holds_back_while_starts_are_off():
    r = rig(a=PrSnapshot(status(), None))
    r.launching = False
    r.tick()
    assert r.decision("a").may_start and r.launched == []

    start_now(r, "a")

    assert r.launched == ["a"]


# ---- sending a message to a run's session ----------------------------------------------------


def prior_run(branch: str = "a", trigger: str = "fix_ci", **changes) -> AgentRun:
    base = {
        "run_id": f"prior-{branch}",
        "task_id": f"id-{branch}",
        "repo_id": 1,
        "branch": branch,
        "trigger": trigger,
        "head_sha": "abc",
        "model": "m",
        "state": "succeeded",
        "started_at": NOW - timedelta(hours=1),
        "ended_at": NOW - timedelta(minutes=50),
        "session_id": "s1",
        "turns": 3,
        "cost_usd": 0.01,
        "tokens": TokenCounts(),
        "summary": None,
        "error": None,
    }
    return AgentRun(**{**base, **changes})


def chatting(r: Rig) -> list[tuple[str, object, AgentRun]]:
    sent: list[tuple[str, object, AgentRun]] = []

    async def chat(text, decision, prior) -> None:
        sent.append((text, decision, prior))

    r.dispatcher._chat = chat
    return sent


def chat_now(r: Rig, prior: AgentRun, text: str = "hello") -> None:
    asyncio.run(r.dispatcher.chat_now(prior, text))


def test_a_message_continues_the_session_past_everything_a_person_may_override():
    # A draft, agents off, start runs off, an old branch, the per-task limits and
    # a locked screen all hold a new run back; a message to a run is not one.
    r = rig(a=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.enabled = False
    r.launching = False
    r.screen = ScreenState(True, True)
    r.state = replace(r.state, last_commit_at=NOW - timedelta(days=30))
    r.runs = [prior_run(run_id=f"r{i}", state="succeeded") for i in range(5)]
    sent = chatting(r)

    chat_now(r, prior_run())

    ((text, decision, prior),) = sent
    assert text == "hello"
    assert (decision.trigger, decision.branch, str(decision.worktree)) == (
        "fix_ci",
        "a",
        "/wt/a",
    )
    assert prior.run_id == "prior-a"


def test_a_message_goes_to_a_merged_pr_whose_worktree_is_still_there():
    r = rig(a=PrSnapshot(status(pr=PrState.MERGED), None))
    sent = chatting(r)

    chat_now(r, prior_run())

    assert len(sent) == 1


def test_a_message_continues_the_job_the_run_had_not_the_one_the_branch_has_now():
    r = rig(a=PrSnapshot(status(), None))  # its next action is fix_ci
    sent = chatting(r)

    chat_now(r, prior_run(trigger="validate"))

    assert sent[0][1].trigger == "validate"


def test_a_message_is_refused_for_the_reasons_that_make_it_unsafe_or_impossible():
    def refused(r: Rig, code: str) -> None:
        sent = chatting(r)
        try:
            chat_now(r, prior_run())
        except OverrideRefused as error:
            assert error.reason.code == code
        else:
            raise AssertionError(f"expected {code}")
        assert sent == []

    gone = rig(a=PrSnapshot(status(), None))
    gone.state = replace(gone.state, exists=False)
    refused(gone, "no_worktree")

    busy = rig(a=PrSnapshot(status(), None))
    busy.state = replace(busy.state, busy=True)
    refused(busy, "worktree_busy")

    signed_out = rig(a=PrSnapshot(status(), None))
    signed_out.signed_in = False
    refused(signed_out, "auth")

    working = rig(a=PrSnapshot(status(), None))
    working.runs = [prior_run(run_id="other", state="running", ended_at=None)]
    refused(working, "working")

    spent = rig(a=PrSnapshot(status(), None))
    spent.runs = [prior_run(run_id="big", cost_usd=AgentLimits().global_usd_per_day)]
    refused(spent, "global_usd_per_day")

    untracked = rig(a=PrSnapshot(status(), None))
    untracked.tasks = []
    refused(untracked, "no_worktree")


def test_a_message_is_sent_while_another_session_holds_the_worktree():
    r = rig(a=PrSnapshot(status(), None))
    r.holders["a"] = (holder("agent", "idle"),)
    sent = chatting(r)

    chat_now(r, prior_run())

    assert len(sent) == 1


def test_a_message_does_not_need_the_pr_lookup_to_work():
    r = rig(a=PrSnapshot(status(), None))
    r.failing["a"] = RuntimeError("GitHub is down")
    sent = chatting(r)

    chat_now(r, prior_run())

    assert sent[0][1].pr_number is None


def test_a_message_requested_in_the_background_reports_a_refusal_naming_the_run():
    r = rig(a=PrSnapshot(status(), None))
    r.state = replace(r.state, busy=True)
    chatting(r)
    failures: list[tuple[str, str]] = []
    r.dispatcher.on_message_failed = lambda run_id, reason: failures.append(
        (run_id, reason)
    )

    async def scenario() -> None:
        r.dispatcher.request_chat(prior_run(), "hello")
        await r.dispatcher.idle()

    asyncio.run(scenario())

    assert failures == [
        ("prior-a", "The worktree is in the middle of a merge or rebase.")
    ]


# ---- the first comment on a branch starts its session ----------------------------------------


def beginning(r: Rig) -> list[object]:
    begun: list[object] = []

    async def begin(decision) -> str:
        begun.append(decision)
        return "new-run"

    r.dispatcher._begin = begin
    return begun


def test_a_branch_with_no_session_gets_a_review_run_whose_first_message_is_the_text():
    # Only what makes it unsafe or impossible holds it back: a draft, agents off
    # and an unclean worktree do not.
    r = rig(a=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.enabled = False
    r.launching = False
    r.state = replace(r.state, clean=False)
    begun = beginning(r)

    run_id = asyncio.run(r.dispatcher.begin_chat(1, "a", "Why?"))

    assert run_id == "new-run"
    ((decision,),) = [(d,) for d in begun]
    assert (decision.trigger, decision.branch, decision.brief) == (
        "review",
        "a",
        "Why?",
    )
    assert str(decision.worktree) == "/wt/a"


def test_a_branch_with_a_run_working_on_it_or_no_worktree_gets_no_review_run():
    def refused(r: Rig, code: str) -> None:
        begun = beginning(r)
        try:
            asyncio.run(r.dispatcher.begin_chat(1, "a", "Why?"))
        except OverrideRefused as error:
            assert error.reason.code == code
        else:
            raise AssertionError(f"expected {code}")
        assert begun == []

    working = rig(a=PrSnapshot(status(), None))
    working.runs = [prior_run(run_id="other", state="running", ended_at=None)]
    refused(working, "working")

    gone = rig(a=PrSnapshot(status(), None))
    gone.state = replace(gone.state, exists=False)
    refused(gone, "no_worktree")

    untracked = rig(a=PrSnapshot(status(), None))
    untracked.tasks = []
    refused(untracked, "no_worktree")


# ---- parked branches ----------------------------------------------------------------------------


def parked(branch: str = "a", **changes) -> Park:
    base = {
        "id": 1,
        "repo_id": 1,
        "branch": branch,
        "task_id": f"id-{branch}",
        "until_kind": "task_done",
        "until_at": None,
        "target_task_id": "t2",
        "target_repo_id": 1,
        "target_branch": "base-work",
        "target_pr_number": None,
        "note": "",
        "created_at": NOW - timedelta(days=1),
    }
    return Park(**{**base, **changes})


def test_a_parked_branch_with_an_issue_is_not_started_and_says_why():
    issues = {
        "ci": status(),
        "conflicts": status(ci=CiState.NONE, has_conflicts=True),
        "comments": status(ci=CiState.SUCCESS, open_comments=2, bot_comments=2),
    }
    r = rig(**{name: PrSnapshot(found, None) for name, found in issues.items()})
    r.parks = {name: parked(name) for name in issues}

    r.tick()

    for name in issues:
        assert not r.decision(name).may_start
        assert r.decision(name).reason.code == "parked"
        assert r.decision(name).reason.text == (
            "This branch is parked until base-work is merged: unpark it or wait."
        )
    assert r.launched == []


def test_a_branch_whose_park_ended_or_never_had_one_starts_as_before():
    r = rig(a=PrSnapshot(status(), None))
    r.parks = {"a": parked()}
    r.tick()
    assert r.launched == []

    r.parks = {}  # the feed ended the park (its time passed, a question, its PR)
    r.tick()

    assert r.decision("a").may_start
    assert r.launched == ["a"]


def test_a_person_can_start_a_run_on_a_parked_branch_anyway():
    r = rig(a=PrSnapshot(status(), None))
    r.parks = {"a": parked(until_kind="time", until_at=NOW + timedelta(days=2))}
    r.tick()
    assert r.decision("a").can_override is True
    assert "parked until" in r.decision("a").reason.text

    start_now(r, "a")

    assert r.launched == ["a"]


def test_a_comment_or_message_goes_to_a_parked_branch():
    r = rig(a=PrSnapshot(status(), None))
    r.parks = {"a": parked()}
    sent = chatting(r)
    begun = beginning(r)

    chat_now(r, prior_run())
    asyncio.run(r.dispatcher.begin_chat(1, "a", "Why?"))

    assert len(sent) == 1 and len(begun) == 1


def test_an_answered_question_is_not_resumed_while_the_branch_is_parked():
    r = rig(a=PrSnapshot(status(), None))
    facts = r.dispatcher._facts(
        item("a"), PrSnapshot(status(), None), "fix_ci", r.state
    )
    world = r.dispatcher._world(NOW)
    assert resume_blocker(facts, world) is None

    r.parks = {"a": parked()}
    held = r.dispatcher._facts(item("a"), PrSnapshot(status(), None), "fix_ci", r.state)

    assert resume_blocker(held, world).code == "parked"

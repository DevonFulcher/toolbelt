"""PRs queued to merge when CI passes: what may be queued, when the queue merges
and when it must not. Lookups and the merge itself are faked."""

import asyncio
import dataclasses
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState
from toolbelt.git.stack.store import MergeQueueRow
from toolbelt.ui.live_status import Fetched, TrackedBranch
from toolbelt.ui.merge_queue import (
    LandResult,
    MergeQueue,
    MergeQueueRefused,
    StackedOn,
)
from toolbelt.ui.merge_queue_pause import DEFAULT_PAUSE_HOURS, PauseHours
from toolbelt.ui.pr_activity import PrFacts

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
#: A Thursday, in working hours.
WORKING_HOURS = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)


def looked_up(*, head="h1", pr=PrState.OPEN, number=7) -> Fetched:
    status = BranchStatus(
        pr=pr,
        ci=CiState.RUNNING,
        review=ReviewState.APPROVED,
        url=f"https://github.com/o/r/pull/{number}",
    )
    facts = PrFacts(
        number=number,
        title="t",
        author="devon",
        base_ref="main",
        head_oid=head,
        state="OPEN",
        is_draft=False,
        created_at=NOW - timedelta(days=1),
        merged_at=None,
        closed_at=None,
        requested_reviewers=(),
        commit_rollups=(),
        items=(),
    )
    return Fetched(status=status, at=0.0, facts=facts)


class Rig:
    def __init__(self) -> None:
        self.rows: list[MergeQueueRow] = []
        self.tracked = ["a", "b"]
        self.fetched: dict[str, Fetched | None] = {
            "a": looked_up(number=1),
            "b": looked_up(number=2),
        }
        self.kinds: dict[str, str | None] = {"a": "wait_ci", "b": "wait_ci"}
        self.would = {"a": True, "b": True}
        self.stacked: dict[str, StackedOn | None] = {}
        self.parent_states: dict[str, PrState | None] = {}
        self.no_review: set[str] = set()
        self.ready = True
        self.base_problems: dict[str, str] = {}
        self.sync_merge = False
        self.agent_pushes = False
        self.landed: list[str] = []
        self.pinned: list[str | None] = []
        self.changed: list[set] = []
        self.result = LandResult(ok=True, output="merged")
        self.gate: asyncio.Event | None = None
        self.running = 0
        self.most_running = 0
        self.slept = 0
        self.local_now = WORKING_HOURS
        self.pause_hours: PauseHours | None = DEFAULT_PAUSE_HOURS
        self.queue = self.make_queue()

    def make_queue(self) -> MergeQueue:
        return MergeQueue(
            entries=lambda: list(self.rows),
            add=lambda row: self.rows.append(row),
            remove=lambda repo_id, branch: self.rows.__setitem__(
                slice(None),
                [r for r in self.rows if (r.repo_id, r.branch) != (repo_id, branch)],
            ),
            branches=lambda: [
                TrackedBranch(1, name, Path("/r")) for name in self.tracked
            ],
            fetched=lambda repo_id, name: self.fetched.get(name),
            next_kind=lambda repo_id, name: self.kinds.get(name),
            queueable=lambda repo_id, name: self.would.get(name, False),
            can_merge_without_review=lambda repo_id, name: name in self.no_review,
            stacked_on=lambda repo_id, name: self.stacked.get(name),
            parent_state=lambda row: self.parent_states.get(row.branch),
            ready_to_land=lambda row: self.ready,
            base_problem=lambda row: self.base_problems.get(row.branch),
            is_sync_merge=lambda row, head: self.sync_merge,
            agent_pushed=lambda row, head: self.agent_pushes,
            land=self.land,
            wall_clock=lambda: NOW,
            local_clock=lambda: self.local_now,
            pause_hours=lambda repo_id: self.pause_hours,
            changed=self.changed.append,
            sleep=self.sleep,
            tick=10,
        )

    async def land(self, repo_id: int, name: str, match_head: str | None) -> LandResult:
        self.pinned.append(match_head)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        if self.gate is not None:
            await self.gate.wait()
        self.landed.append(name)
        self.running -= 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def sleep(self, seconds: float) -> None:
        self.slept += 1
        if self.slept >= 3:
            raise asyncio.CancelledError

    def merge_now(self, *names: str) -> None:
        """Their CI passed: the next thing is to merge."""
        for name in names:
            self.kinds[name] = "merge"

    def run(self) -> None:
        """One check, and the merges it started, to the end."""

        async def go() -> None:
            self.queue.check()
            await self.queue.idle()

        asyncio.run(go())

    def info(self, name: str = "a"):
        return self.queue.info(1, name)


# ---- queueing ------------------------------------------------------------------


def test_a_pr_that_is_only_waiting_on_ci_can_be_queued():
    rig = Rig()

    info = rig.info()

    assert info is not None and info.can_queue and not info.queued


def test_a_pr_that_is_not_waiting_only_on_ci_has_nothing_to_say():
    rig = Rig()
    rig.would["a"] = False

    assert rig.info() is None


def test_queueing_records_the_head_it_was_approved_at_and_says_it_is_queued():
    rig = Rig()
    rig.fetched["a"] = looked_up(head="abc123", number=1)

    info = rig.queue.queue(1, "a")

    assert info.queued and not info.can_queue and info.queued_at == NOW.isoformat()
    assert [(r.branch, r.pr_number, r.head_oid, r.queued_at) for r in rig.rows] == [
        ("a", 1, "abc123", NOW)
    ]
    assert rig.changed == [{(1, "a")}]


def test_a_pr_that_is_not_ready_to_wait_for_ci_is_refused():
    rig = Rig()
    rig.would["a"] = False

    with pytest.raises(MergeQueueRefused, match="approved"):
        rig.queue.queue(1, "a")

    assert rig.rows == []


def test_a_pr_that_has_not_been_looked_up_is_refused():
    rig = Rig()
    rig.fetched["a"] = None

    with pytest.raises(MergeQueueRefused, match="looked up"):
        rig.queue.queue(1, "a")


def test_queueing_twice_keeps_one_entry():
    rig = Rig()

    rig.queue.queue(1, "a")
    rig.queue.queue(1, "a")

    assert len(rig.rows) == 1


def test_the_queue_survives_a_restart():
    rig = Rig()
    rig.queue.queue(1, "a")

    restarted = rig.make_queue()

    info = restarted.info(1, "a")
    assert info is not None and info.queued


def test_cancelling_takes_it_off_the_queue_without_a_note():
    rig = Rig()
    rig.queue.queue(1, "a")

    rig.queue.cancel(1, "a")

    assert rig.rows == [] and rig.info() is not None and rig.info().notice is None  # type: ignore[union-attr]
    assert rig.info().queued is False  # type: ignore[union-attr]


# ---- merging once CI has passed ---------------------------------------------------


def test_a_queued_pr_still_waiting_on_ci_is_left_alone():
    rig = Rig()
    rig.queue.queue(1, "a")

    rig.run()

    assert rig.landed == [] and len(rig.rows) == 1


def test_a_queued_pr_whose_ci_passed_is_merged_and_leaves_the_queue():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.changed.clear()

    rig.run()

    assert rig.landed == ["a"]
    assert rig.rows == []
    assert rig.changed == [{(1, "a")}, {(1, "a")}]  # merging began, then it was done
    info = rig.info()
    assert info is not None and info.notice is None and not info.queued


def test_a_queued_pr_in_a_no_review_repo_merges_while_it_only_waits_for_review():
    rig = Rig()
    rig.no_review.add("a")
    rig.queue.queue(1, "a")
    rig.kinds["a"] = "wait_review"

    rig.run()

    assert rig.landed == ["a"] and rig.rows == []


def test_a_queued_pr_waiting_for_review_stays_queued_in_a_repo_that_needs_one():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.kinds["a"] = "wait_review"

    rig.run()

    assert rig.landed == [] and len(rig.rows) == 1


def test_a_no_review_repo_still_waits_for_comments_and_failing_ci():
    rig = Rig()
    rig.no_review.add("a")
    rig.queue.queue(1, "a")
    rig.kinds["a"] = "resolve_comments"

    rig.run()

    assert rig.landed == []


def test_a_pr_that_is_not_queued_is_never_merged_by_the_queue():
    rig = Rig()
    rig.merge_now("a")

    rig.run()

    assert rig.landed == []


def test_while_it_merges_the_card_says_so():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.gate = asyncio.Event()
    seen = []

    async def go() -> None:
        rig.queue.check()
        await asyncio.sleep(0)
        seen.append(rig.info())
        rig.gate.set()  # type: ignore[union-attr]
        await rig.queue.idle()

    asyncio.run(go())

    assert seen[0] is not None and seen[0].merging and seen[0].queued


def test_a_merge_that_fails_leaves_the_queue_and_says_why():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.result = LandResult(ok=False, output="x" * 1000 + "GraphQL: not mergeable")

    rig.run()

    info = rig.info()
    assert rig.rows == []
    assert info is not None and info.notice is not None
    assert info.notice.startswith("The queued merge failed: ")
    assert info.notice.endswith("GraphQL: not mergeable") and len(info.notice) < 700


def test_a_merge_that_raises_leaves_the_queue_and_says_why():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.result = RuntimeError("boom")  # type: ignore[assignment]

    rig.run()

    info = rig.info()
    assert rig.rows == [] and info is not None and "boom" in (info.notice or "")


def test_queued_prs_merge_one_at_a_time():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.queue.queue(1, "b")
    rig.merge_now("a", "b")
    rig.gate = asyncio.Event()

    async def go() -> None:
        rig.queue.check()
        await asyncio.sleep(0)
        rig.gate.set()  # type: ignore[union-attr]
        await rig.queue.idle()

    asyncio.run(go())

    assert sorted(rig.landed) == ["a", "b"] and rig.most_running == 1


# ---- stacked PRs --------------------------------------------------------------


def stacked_rig() -> Rig:
    """Branch b is stacked on a (PR 1), which is still open; b is queued."""
    rig = Rig()
    rig.stacked["b"] = StackedOn("a", 1)
    rig.parent_states["b"] = PrState.OPEN
    rig.kinds["b"] = "blocked"
    rig.queue.queue(1, "b")
    return rig


def test_queueing_a_stacked_pr_records_the_pr_it_is_stacked_on():
    rig = stacked_rig()

    assert [(r.parent_branch, r.parent_pr) for r in rig.rows] == [("a", 1)]


def test_a_stacked_pr_whose_parent_pr_is_not_looked_up_yet_is_refused():
    rig = Rig()
    rig.stacked["b"] = StackedOn("a", None)

    with pytest.raises(MergeQueueRefused, match="stacked on"):
        rig.queue.queue(1, "b")

    assert rig.rows == []


def test_a_stacked_pr_waits_while_its_parent_is_open():
    rig = stacked_rig()

    rig.run()

    assert rig.landed == [] and len(rig.rows) == 1
    assert rig.info("b").notice is None


def test_a_stacked_pr_merges_once_its_parent_merged_and_it_is_ready():
    rig = stacked_rig()
    rig.parent_states["b"] = PrState.MERGED
    rig.merge_now("b")

    rig.run()

    assert rig.landed == ["b"] and rig.rows == []


def test_a_stacked_pr_that_is_not_on_the_trunk_with_its_parents_changes_waits():
    rig = stacked_rig()
    rig.parent_states["b"] = PrState.MERGED
    rig.merge_now("b")
    rig.ready = False

    rig.run()

    assert rig.landed == [] and len(rig.rows) == 1
    assert rig.info("b").notice is None


def test_a_stacked_pr_that_stopped_being_ready_while_waiting_for_the_lock_stays_queued():
    rig = stacked_rig()
    rig.parent_states["b"] = PrState.MERGED
    rig.merge_now("b")

    async def go() -> None:
        rig.queue.check()  # starts the merge, which has not run yet
        rig.ready = False
        await rig.queue.idle()

    asyncio.run(go())

    assert rig.landed == [] and len(rig.rows) == 1


def test_a_stacked_pr_is_taken_off_when_its_parent_closes_without_merging():
    rig = stacked_rig()
    rig.parent_states["b"] = PrState.CLOSED

    rig.run()

    assert rig.landed == [] and rig.rows == []
    assert "closed without merging" in (rig.info("b").notice or "")


def test_the_sync_after_a_parent_merged_re_pins_the_head_it_merges():
    rig = stacked_rig()
    rig.parent_states["b"] = PrState.MERGED
    rig.sync_merge = True
    rig.fetched["b"] = looked_up(head="synced", number=2)
    rig.merge_now("b")

    rig.run()

    assert rig.landed == ["b"] and rig.pinned == ["synced"]


def test_any_other_head_change_of_a_stacked_pr_drops_it():
    rig = stacked_rig()
    rig.parent_states["b"] = PrState.MERGED
    rig.fetched["b"] = looked_up(head="pushed-later", number=2)
    rig.merge_now("b")

    rig.run()

    assert rig.landed == [] and rig.rows == []
    assert "New commits" in (rig.info("b").notice or "")


def test_a_queued_merge_is_pinned_to_the_head_that_was_queued():
    rig = Rig()
    rig.fetched["a"] = looked_up(head="queued-head", number=1)
    rig.queue.queue(1, "a")
    rig.merge_now("a")

    rig.run()

    assert rig.pinned == ["queued-head"]


def test_a_pr_queued_on_the_trunk_that_is_based_on_another_branch_is_dropped():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.base_problems["a"] = "its PR is based on release, not the trunk (main)"
    rig.merge_now("a")

    rig.run()

    assert rig.landed == [] and rig.rows == []
    assert "not the trunk" in (rig.info().notice or "")


def test_the_merge_button_is_not_pinned_to_a_head():
    rig = Rig()
    rig.merge_now("a")

    async def go() -> None:
        rig.queue.merge_now(1, "a")
        await rig.queue.idle()

    asyncio.run(go())

    assert rig.pinned == [None]


# ---- what must not be merged ------------------------------------------------------


def test_new_commits_after_queueing_mean_it_is_not_merged():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.fetched["a"] = looked_up(head="pushed-later", number=1)
    rig.merge_now("a")

    rig.run()

    info = rig.info()
    assert rig.landed == [] and rig.rows == []
    assert info is not None and "New commits" in (info.notice or "")


@pytest.mark.parametrize(
    "kind",
    ["fix_ci", "resolve_conflicts", "address_review", "publish", "something_new"],
)
def test_a_pr_that_needs_work_stays_queued_and_merges_once_it_is_ready_again(kind: str):
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.kinds["a"] = kind

    rig.run()

    info = rig.info()
    assert rig.landed == [] and info is not None and info.queued and not info.notice

    rig.kinds["a"] = "merge"
    rig.run()

    assert rig.landed == ["a"]


@pytest.mark.parametrize(
    "held",
    [
        "claimed",
        "autonomous",
        "wait_review",
        "request_review",
        "post_slack",
        "bump_slack",
        "blocked",
    ],
)
def test_a_pr_that_only_needs_time_or_someone_else_stays_queued(held: str):
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.kinds["a"] = held

    rig.run()

    assert rig.landed == [] and len(rig.rows) == 1


def test_a_pr_merged_some_other_way_leaves_the_queue_quietly():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.fetched["a"] = looked_up(pr=PrState.MERGED, number=1)
    rig.would["a"] = False  # a merged PR is not waiting on anything

    rig.run()

    assert rig.landed == [] and rig.rows == []
    assert rig.info() is None  # and there is no note


def test_a_pr_closed_without_merging_leaves_the_queue_with_a_note():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.fetched["a"] = looked_up(pr=PrState.CLOSED, number=1)

    rig.run()

    info = rig.info()
    assert rig.rows == [] and info is not None and "closed" in (info.notice or "")


def test_a_branch_that_is_no_longer_tracked_leaves_the_queue_quietly():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.tracked = ["b"]

    rig.run()

    assert rig.rows == [] and rig.landed == []


def test_a_pr_not_looked_up_yet_is_left_queued():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.fetched["a"] = None
    rig.merge_now("a")

    rig.run()

    assert rig.landed == [] and len(rig.rows) == 1


def test_queueing_again_clears_the_note_of_the_last_time():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.fetched["a"] = looked_up(head="pushed-later", number=1)
    rig.run()
    assert rig.info() is not None and rig.info().notice  # type: ignore[union-attr]
    rig.fetched["a"] = looked_up(number=1)

    info = rig.queue.queue(1, "a")

    assert info.notice is None and info.queued


def test_the_watcher_checks_the_queue_every_tick():
    rig = Rig()
    rig.queue.queue(1, "a")

    async def go() -> None:
        try:
            await rig.queue.run()
        except asyncio.CancelledError:
            pass

    rig.merge_now("a")
    asyncio.run(go())

    assert rig.landed == ["a"]


# ---- the Merge button: merging now, in the background ------------------------------


def merge_now(rig: Rig, name: str = "a") -> None:
    async def go() -> None:
        rig.queue.merge_now(1, name)
        await rig.queue.idle()

    asyncio.run(go())


def test_merging_now_merges_a_pr_that_was_never_queued():
    rig = Rig()
    rig.merge_now("a")
    rig.would["a"] = False  # CI has passed: it is not waiting on CI

    merge_now(rig)

    assert rig.landed == ["a"]
    assert rig.info() is None  # nothing to say once it is done


def test_merging_now_is_refused_unless_merge_is_the_next_action():
    rig = Rig()  # "a" is waiting on CI

    with pytest.raises(MergeQueueRefused, match="not Merge"):
        merge_now(rig)

    assert rig.landed == []


def test_a_merge_in_progress_reads_merging_even_though_it_was_never_queued():
    rig = Rig()
    rig.merge_now("a")
    rig.gate = asyncio.Event()
    seen = []

    async def go() -> None:
        rig.queue.merge_now(1, "a")
        await asyncio.sleep(0)
        seen.append(rig.info())
        rig.gate.set()  # type: ignore[union-attr]
        await rig.queue.idle()

    asyncio.run(go())

    assert seen[0] is not None and seen[0].merging and not seen[0].queued


def test_a_merge_that_fails_says_so_with_its_output():
    rig = Rig()
    rig.merge_now("a")
    rig.result = LandResult(ok=False, output="GraphQL: not mergeable")

    merge_now(rig)

    info = rig.info()
    assert (
        info is not None and info.notice == "The merge failed: GraphQL: not mergeable"
    )
    assert not info.merging


def test_asking_to_merge_twice_merges_once():
    rig = Rig()
    rig.merge_now("a")
    rig.gate = asyncio.Event()

    async def go() -> None:
        rig.queue.merge_now(1, "a")
        rig.queue.merge_now(1, "a")
        await asyncio.sleep(0)
        rig.gate.set()  # type: ignore[union-attr]
        await rig.queue.idle()

    asyncio.run(go())

    assert rig.landed == ["a"]


def test_a_new_merge_clears_the_note_of_the_last_one():
    rig = Rig()
    rig.merge_now("a")
    rig.result = LandResult(ok=False, output="boom")
    merge_now(rig)
    assert rig.info() is not None and rig.info().notice  # type: ignore[union-attr]
    rig.result = LandResult(ok=True, output="merged")
    rig.would["a"] = False

    merge_now(rig)

    assert rig.info() is None


def test_a_just_published_pr_is_queued_while_it_waits_for_review():
    rig = Rig()
    rig.kinds["a"] = "request_review"
    rig.would["a"] = False

    with pytest.raises(MergeQueueRefused):
        rig.queue.queue(1, "a")
    rig.queue.queue(1, "a", just_published=True)

    assert rig.info("a").queued is True


def test_a_just_published_pr_that_needs_work_is_not_queued():
    rig = Rig()
    rig.kinds["a"] = "fix_ci"
    rig.would["a"] = False

    with pytest.raises(MergeQueueRefused):
        rig.queue.queue(1, "a", just_published=True)


def test_a_just_published_pr_waiting_for_replies_is_not_queued():
    # Like resolve_comments, await_reply is not a wait the queue skips past: its
    # threads are still open, so it cannot merge.
    rig = Rig()
    rig.kinds["a"] = "await_reply"
    rig.would["a"] = False

    with pytest.raises(MergeQueueRefused):
        rig.queue.queue(1, "a", just_published=True)


def test_a_queued_pr_waiting_for_replies_stays_queued_and_merges_once_it_is_ready():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.kinds["a"] = "await_reply"
    rig.run()
    assert rig.info() is not None and rig.info().queued
    assert rig.landed == []

    rig.kinds["a"] = "merge"
    rig.run()
    assert rig.landed == ["a"]


# ---- the daily pause -----------------------------------------------------------


def test_a_ready_pr_is_not_merged_while_the_queue_is_paused():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.local_now = datetime(2026, 10, 22, 16, 0, tzinfo=UTC)

    rig.run()

    assert rig.landed == []
    assert rig.info("a").queued is True
    assert rig.info("a").paused_until == "2026-10-23T08:00:00+00:00"


def test_a_ready_pr_is_merged_once_the_pause_is_over():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.local_now = datetime(2026, 10, 22, 16, 0, tzinfo=UTC)
    rig.run()
    rig.local_now = datetime(2026, 10, 23, 8, 0, tzinfo=UTC)

    rig.run()

    assert rig.landed == ["a"]


def test_the_cards_are_told_when_the_pause_starts_and_ends():
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.changed.clear()

    rig.local_now = datetime(2026, 10, 22, 16, 0, tzinfo=UTC)
    rig.run()
    started = len(rig.changed)
    rig.run()  # nothing changed since
    assert started >= 1 and len(rig.changed) == started

    rig.local_now = datetime(2026, 10, 23, 8, 0, tzinfo=UTC)
    rig.run()
    assert len(rig.changed) > started


def test_a_ready_pr_of_an_unbounded_repo_is_merged_in_the_evening():
    rig = Rig()
    rig.pause_hours = None
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.local_now = datetime(2026, 10, 22, 22, 0, tzinfo=UTC)

    rig.run()

    assert rig.landed == ["a"]
    assert rig.info("a").paused_until is None


def test_a_repo_with_its_own_hours_is_paused_by_them():
    rig = Rig()
    rig.pause_hours = PauseHours(
        pause_from=time(18, 0), pause_from_on_friday=time(17, 0)
    )
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.local_now = datetime(2026, 10, 22, 17, 0, tzinfo=UTC)
    rig.run()
    assert rig.landed == ["a"]

    rig = Rig()
    rig.pause_hours = PauseHours(
        pause_from=time(18, 0), pause_from_on_friday=time(17, 0)
    )
    rig.queue.queue(1, "a")
    rig.merge_now("a")
    rig.local_now = datetime(2026, 10, 22, 18, 0, tzinfo=UTC)
    rig.run()
    assert rig.landed == []
    assert rig.info("a").paused_until == "2026-10-23T08:00:00+00:00"


def test_the_merge_button_is_not_held_by_the_pause():
    rig = Rig()
    rig.merge_now("a")
    rig.local_now = datetime(2026, 10, 22, 17, 0, tzinfo=UTC)

    async def go() -> None:
        rig.queue.merge_now(1, "a")
        await rig.queue.idle()

    asyncio.run(go())

    assert rig.landed == ["a"]


# ---- unresolved comments ------------------------------------------------------


def with_open_threads(rig: Rig, *, bots: int, total: int) -> None:
    fetched = rig.fetched["a"]
    assert fetched is not None and fetched.status is not None
    rig.fetched["a"] = dataclasses.replace(
        fetched,
        status=dataclasses.replace(
            fetched.status, open_comments=total, bot_comments=bots
        ),
    )
    rig.kinds["a"] = "resolve_comments"


@pytest.mark.parametrize(("bots", "total"), [(2, 2), (2, 3), (0, 1)])
def test_a_queued_pr_with_unresolved_comments_stays_queued_and_merges_once_they_are_resolved(
    bots: int, total: int
) -> None:
    rig = Rig()
    rig.queue.queue(1, "a")
    with_open_threads(rig, bots=bots, total=total)
    rig.run()
    assert rig.info() is not None and rig.info().queued
    assert rig.landed == []

    rig.kinds["a"] = "merge"
    rig.run()
    assert rig.landed == ["a"]


def test_an_agents_fix_of_the_comments_is_merged_as_the_new_head() -> None:
    rig = Rig()
    rig.queue.queue(1, "a")
    rig.fetched["a"] = looked_up(head="h2", number=1)
    rig.agent_pushes = True
    rig.merge_now("a")
    rig.run()
    assert rig.landed == ["a"]
    assert rig.pinned == ["h2"]

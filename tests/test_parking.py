"""Parking a task: the stack store's history, the rule for when a park ends and
the feed that ends them."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from toolbelt.git.stack.store import RepoIdentity, StackStore
from toolbelt.parking.model import END_REASONS, Park, ParkWorld, end_reason
from toolbelt.ui.parking import ParkingFeed

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def make_store(tmp_path: Path) -> tuple[StackStore, int]:
    store = StackStore(tmp_path / "stacks.db")
    path = tmp_path / "repo"
    repo_id = store.ensure_repo(
        RepoIdentity(git_common_dir=path / ".git", path=path, remote_url=None)
    )
    store.set_parent(repo_id, "devon/a", "main")
    store.set_parent(repo_id, "devon/b", "main")
    return store, repo_id


def start(
    store: StackStore,
    repo_id: int,
    *,
    until_kind="time",
    until_at: datetime | None = NOW + timedelta(hours=1),
    branch="devon/a",
) -> Park:
    park = store.start_park(
        repo_id=repo_id,
        branch=branch,
        until_kind=until_kind,
        until_at=until_at,
        target_task_id="task-b" if until_kind != "time" else None,
        target_repo_id=repo_id if until_kind != "time" else None,
        target_branch="devon/b" if until_kind != "time" else None,
        target_pr_number=None,
        note="waiting",
        at=NOW,
    )
    assert park is not None
    return park


def test_time_park_ends_when_its_time_passes(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id)
    assert end_reason(park, ParkWorld(now=NOW)) is None
    assert end_reason(park, ParkWorld(now=NOW + timedelta(hours=1))) == "time"


def test_pr_park_waits_for_the_merge_not_for_the_task(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id, until_kind="pr_merged", until_at=None)
    assert end_reason(park, ParkWorld(now=NOW, target_done=True)) is None
    assert end_reason(park, ParkWorld(now=NOW, target_merged=True)) == "pr_merged"


def test_task_park_ends_when_the_task_is_done_or_its_pr_merged(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id, until_kind="task_done", until_at=None)
    assert end_reason(park, ParkWorld(now=NOW)) is None
    assert end_reason(park, ParkWorld(now=NOW, target_done=True)) == "task_done"
    assert end_reason(park, ParkWorld(now=NOW, target_merged=True)) == "task_done"


def test_a_question_or_the_task_being_done_breaks_through(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id)
    assert end_reason(park, ParkWorld(now=NOW, deciding=True)) == "deciding"
    assert end_reason(park, ParkWorld(now=NOW, own_done=True)) == "done"
    both = ParkWorld(now=NOW, own_done=True, deciding=True)
    assert end_reason(park, both) == "done"


def test_every_end_reason_is_known() -> None:
    assert set(END_REASONS) == {
        "unparked",
        "time",
        "pr_merged",
        "task_done",
        "deciding",
        "done",
    }


def test_parking_again_replaces_the_active_park_and_keeps_history(
    tmp_path: Path,
) -> None:
    store, repo_id = make_store(tmp_path)
    first = start(store, repo_id)
    second = start(store, repo_id, until_at=NOW + timedelta(days=1))
    assert store.active_parks() == [second]
    assert store.active_park(repo_id, "devon/a") == second
    history = store.parks(task_id=first.task_id)
    assert [park.id for park in history] == [first.id, second.id]
    assert history[0].ended_reason == "unparked"
    assert history[0].ended_at == NOW
    assert history[1].ended_at is None


def test_a_branch_that_is_not_tracked_cannot_be_parked(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    assert (
        store.start_park(
            repo_id=repo_id,
            branch="devon/nope",
            until_kind="time",
            until_at=NOW,
            target_task_id=None,
            target_repo_id=None,
            target_branch=None,
            target_pr_number=None,
            note="",
            at=NOW,
        )
        is None
    )


def test_ending_a_park_is_once_only(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id)
    later = NOW + timedelta(minutes=5)
    assert store.end_park(park.id, "unparked", later)
    assert not store.end_park(park.id, "time", later)
    assert store.active_park(repo_id, "devon/a") is None
    ended = store.parks(task_id=park.task_id)[0]
    assert (ended.ended_at, ended.ended_reason) == (later, "unparked")


def test_a_reused_branch_name_does_not_inherit_a_park(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id)
    store.remove_branch(repo_id, "devon/a")
    store.set_parent(repo_id, "devon/a", "main")
    assert store.active_park(repo_id, "devon/a") is None
    assert [p.id for p in store.parks(task_id=park.task_id)] == [park.id]


def feed_for(store_path: Path, clock: list[datetime], changes: list[set]):
    return ParkingFeed(
        open_store=lambda: StackStore(store_path),
        world=lambda store, park, now: ParkWorld(now=now),
        on_change=changes.append,
        wall_clock=lambda: clock[0],
    )


def test_feed_ends_over_parks_and_reports_changed_branches(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    start(store, repo_id, until_at=NOW + timedelta(minutes=10))
    start(store, repo_id, branch="devon/b", until_at=NOW + timedelta(days=1))
    clock = [NOW]
    changes: list[set] = []
    feed = feed_for(tmp_path / "stacks.db", clock, changes)

    assert feed.reload() == {(repo_id, "devon/a"), (repo_id, "devon/b")}
    assert feed.get(repo_id, "devon/a") is not None
    assert feed.reload() == set()

    clock[0] = NOW + timedelta(minutes=10)
    assert feed.reload() == {(repo_id, "devon/a")}
    assert feed.get(repo_id, "devon/a") is None
    assert feed.get(repo_id, "devon/b") is not None
    assert changes == [
        {(repo_id, "devon/a"), (repo_id, "devon/b")},
        {(repo_id, "devon/a")},
    ]
    ended = store.parks()[0]
    assert (ended.ended_reason, ended.ended_at) == ("time", clock[0])


def test_feed_sees_a_park_started_by_another_process(tmp_path: Path) -> None:
    store, repo_id = make_store(tmp_path)
    feed = feed_for(tmp_path / "stacks.db", [NOW], [])
    assert feed.reload() == set()
    start(store, repo_id)
    assert feed.reload() == {(repo_id, "devon/a")}


def test_a_park_is_a_span_of_the_park_lane_and_next_reads_parked_in_it(
    tmp_path: Path,
) -> None:
    from toolbelt.ui.aggregate import task_moments
    from toolbelt.ui.lane_history import build_lanes

    store, repo_id = make_store(tmp_path)
    park = start(store, repo_id, until_at=NOW + timedelta(hours=2))
    store.end_park(park.id, "time", NOW + timedelta(hours=2))
    start(store, repo_id, until_at=NOW + timedelta(days=9))
    now = NOW + timedelta(hours=5)

    lanes = build_lanes(store, now, lambda _: "o/x")[park.task_id]
    (lane,) = [lane for lane in lanes if lane.lane == "park"]

    assert [(p.kind, p.end, p.detail) for p in lane.phases] == [
        ("park_parked", "2026-12-14T14:00:00Z", "waiting"),
        ("park_parked", None, "waiting"),
    ]
    moments = task_moments(None, NOW - timedelta(hours=1), None, lanes, None, now)
    kinds = [(m.action.kind, m.blockers) for m in moments]
    assert kinds[0] == ("open_pr", ("me",))
    assert set(kinds[1:]) == {("parked", ("parked",))}

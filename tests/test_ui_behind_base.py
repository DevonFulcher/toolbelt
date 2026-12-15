"""How far a branch is behind its base, and syncing with it from its card
(`POST /api/sync-base`)."""

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_ui import NOW, FakeStatuses, seed_repo

from toolbelt.git.stack.store import Parents
from toolbelt.ui.app import create_app
from toolbelt.ui.behind_base import (
    BehindBaseFeed,
    BehindRequest,
    SyncBaseOutcome,
    stack_trunk,
)


class FakeGit:
    """Answers ``git`` calls from a table of commits behind, per branch."""

    def __init__(self, behind: dict[str, int]) -> None:
        self.behind = behind
        self.calls: list[tuple[Path, tuple[str, ...]]] = []
        self.fetch_works = True

    def __call__(self, directory: Path, args) -> str | None:
        args = tuple(args)
        self.calls.append((directory, args))
        if args[0] == "fetch":
            return "" if self.fetch_works else None
        assert args[:2] == ("rev-list", "--count")
        branch = args[2].split("..")[0]
        assert args[2].endswith("..origin/main")
        return f"{self.behind[branch]}\n"


def request(branch: str, repo_id: int = 1) -> BehindRequest:
    return BehindRequest(
        repo_id=repo_id, repo_path=Path("/repo"), branch=branch, base="main"
    )


def test_the_trunk_is_where_the_stack_leaves_the_tracked_branches():
    parents: Parents = {"a": "main", "b": "a", "c": "b", "x": "master"}

    assert stack_trunk(parents, "c") == "main"
    assert stack_trunk(parents, "a") == "main"
    assert stack_trunk(parents, "x") == "master"
    assert stack_trunk(parents, "unknown") is None


def test_the_base_is_fetched_once_and_each_branch_counted_against_origin():
    git = FakeGit({"a": 3, "b": 0})
    moved: list[bool] = []
    feed = BehindBaseFeed(
        requests=lambda: [request("a"), request("b")],
        git=git,
        changed=lambda: moved.append(True),
    )

    feed.refresh()

    assert feed.state(1, "a") == ("main", 3)
    assert feed.state(1, "b") == ("main", 0)
    assert feed.state(1, "unknown") is None
    fetches = [args for _, args in git.calls if args[0] == "fetch"]
    assert fetches == [("fetch", "--quiet", "--no-tags", "origin", "main")]
    assert moved == [True]


def test_a_base_fetched_for_the_review_is_not_fetched_again_within_max_age():
    git = FakeGit({})
    now = [100.0]
    feed = BehindBaseFeed(
        requests=list, git=git, changed=lambda: None, clock=lambda: now[0]
    )
    repo = Path("/repo")

    feed.fetch_base(repo, "main", max_age=60)
    now[0] += 59
    feed.fetch_base(repo, "main", max_age=60)
    now[0] += 2
    feed.fetch_base(repo, "main", max_age=60)
    feed.fetch_base(Path("/other"), "main", max_age=60)

    assert [(d, a[-1]) for d, a in git.calls] == [
        (repo, "main"),
        (repo, "main"),
        (Path("/other"), "main"),
    ]


def test_the_periodic_refresh_always_fetches():
    git = FakeGit({"a": 0})
    feed = BehindBaseFeed(
        requests=lambda: [request("a")],
        git=git,
        changed=lambda: None,
        clock=lambda: 1.0,
    )
    feed.fetch_base(Path("/repo"), "main", max_age=60)
    git.calls.clear()

    feed.refresh()

    assert [a[0] for _, a in git.calls] == ["fetch", "rev-list"]


def test_it_is_told_only_when_a_count_moves():
    git = FakeGit({"a": 3})
    moved: list[bool] = []
    feed = BehindBaseFeed(
        requests=lambda: [request("a")], git=git, changed=lambda: moved.append(True)
    )

    feed.refresh()
    feed.refresh()
    git.behind["a"] = 0
    feed.refresh()

    assert moved == [True, True]
    assert feed.state(1, "a") == ("main", 0)


def test_a_failed_fetch_still_counts_against_the_last_fetched_base():
    git = FakeGit({"a": 2})
    git.fetch_works = False
    feed = BehindBaseFeed(
        requests=lambda: [request("a")], git=git, changed=lambda: None
    )

    feed.refresh()

    assert feed.state(1, "a") == ("main", 2)


def test_refreshing_one_repo_keeps_the_others_counts():
    git = FakeGit({"a": 1, "b": 5})
    feed = BehindBaseFeed(
        requests=lambda: [request("a", 1), request("b", 2)],
        git=git,
        changed=lambda: None,
    )
    feed.refresh()
    git.behind["a"] = 0
    git.behind["b"] = 9

    feed.refresh(1)

    assert feed.state(1, "a") == ("main", 0)
    assert feed.state(2, "b") == ("main", 5)


@pytest.fixture
def make_client():
    def make(feed: BehindBaseFeed, **app_kwargs) -> TestClient:
        app_kwargs.setdefault("wall_clock", lambda: NOW)
        app_kwargs.setdefault("worktree_of", lambda repo, branch: repo / "wt" / branch)
        app = create_app(
            None,
            fetch=FakeStatuses(),
            tracker=lambda: None,
            behind_feed=feed,
            **app_kwargs,
        )
        return TestClient(app)

    return make


def wait_until(condition, what: str) -> None:
    for _ in range(300):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def behind_info(client: TestClient, repo_id: int, name: str) -> dict | None:
    extras = client.get("/api/snapshot").json()["extras"]
    if extras is None:
        return None
    found = next(b for b in extras["branches"] if b["id"] == f"{repo_id}:{name}")
    return found["behind_base"]


def settled(client: TestClient, repo_id: int, name: str, **expected) -> bool:
    info = behind_info(client, repo_id, name)
    return info is not None and all(info[k] == v for k, v in expected.items())


def feed_for(repo_id: int, git: FakeGit) -> BehindBaseFeed:
    return BehindBaseFeed(
        requests=lambda: [
            BehindRequest(
                repo_id=repo_id, repo_path=Path("/repo"), branch="devon/a", base="main"
            )
        ],
        git=git,
        changed=lambda: None,
    )


def test_the_card_carries_the_count_and_the_base(tmp_path, make_client):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})
    feed = feed_for(repo_id, FakeGit({"devon/a": 4}))
    feed.refresh()

    with make_client(feed) as client:
        wait_until(
            lambda: settled(client, repo_id, "devon/a", base="main", behind=4),
            "the count",
        )


def test_a_sync_is_accepted_at_once_run_in_the_worktree_and_the_count_read_after(
    tmp_path, make_client
):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})
    git = FakeGit({"devon/a": 4})
    feed = feed_for(repo_id, git)
    feed.refresh()
    calls: list[Path] = []
    release = threading.Event()

    def syncer(worktree: Path) -> SyncBaseOutcome:
        calls.append(worktree)
        release.wait(timeout=10)
        git.behind["devon/a"] = 0
        return SyncBaseOutcome(ok=True, output="")

    with make_client(feed, base_syncer=syncer) as client:
        response = client.post("/api/sync-base", json={"id": f"{repo_id}:devon/a"})

        assert response.status_code == 202 and response.json() == {"syncing": True}
        wait_until(lambda: calls, "the command")
        assert calls == [tmp_path / "api" / "wt" / "devon/a"]
        wait_until(
            lambda: settled(client, repo_id, "devon/a", syncing=True, behind=4),
            "it to read in progress",
        )
        again = client.post("/api/sync-base", json={"id": f"{repo_id}:devon/a"})
        assert again.status_code == 409
        release.set()
        wait_until(
            lambda: settled(
                client, repo_id, "devon/a", syncing=False, behind=0, notice=None
            ),
            "it to finish with the count read again",
        )


def test_what_the_command_stops_with_is_shown_on_the_branch(tmp_path, make_client):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})
    feed = feed_for(repo_id, FakeGit({"devon/a": 4}))
    feed.refresh()

    def syncer(worktree: Path) -> SyncBaseOutcome:
        return SyncBaseOutcome(
            ok=False, output="🔧 Merge conflict while syncing 'devon/a'."
        )

    with make_client(feed, base_syncer=syncer) as client:
        response = client.post("/api/sync-base", json={"id": f"{repo_id}:devon/a"})

        assert response.status_code == 202
        wait_until(
            lambda: settled(
                client,
                repo_id,
                "devon/a",
                syncing=False,
                behind=4,
                notice="Merge conflict while syncing 'devon/a'.",
            ),
            "the command's reason",
        )


def test_a_branch_with_no_worktree_is_refused(tmp_path, make_client):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})
    feed = feed_for(repo_id, FakeGit({"devon/a": 4}))

    with make_client(feed, worktree_of=lambda repo, branch: None) as client:
        response = client.post("/api/sync-base", json={"id": f"{repo_id}:devon/a"})

        assert response.status_code == 409
        assert "not checked out in any worktree" in response.json()["detail"]


def test_an_unknown_branch_is_refused(tmp_path, make_client):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})
    feed = feed_for(repo_id, FakeGit({"devon/a": 4}))

    with make_client(feed) as client:
        response = client.post("/api/sync-base", json={"id": f"{repo_id}:nope"})

        assert response.status_code == 404

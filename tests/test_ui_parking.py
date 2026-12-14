"""Parking through the app: `/api/park` and `/api/unpark`, what the card reads
while parked (Next, Blockers, the park's own info), and how a park ends."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_ui_decisions import POINTS, facts, wait_for

from toolbelt.decisions.book import DecisionBook
from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState
from toolbelt.git.stack.store import RepoIdentity, StackStore, default_db_path
from toolbelt.task_claims.resolution import TrackedTask
from toolbelt.ui.app import create_app
from toolbelt.ui.pr_fetch import PrSnapshot

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def rig(tmp_path: Path):
    store = StackStore(default_db_path())
    path = tmp_path / "r"
    path.mkdir()
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=path / ".git", path=path, remote_url="git@github.com:o/r.git"
        )
    )
    store.set_parent(repo_id, "a", "main")
    store.set_parent(repo_id, "b", "main")
    tasks = {f.name: f.task_id for f in store.tracked_branch_facts()}
    store.close()
    states: dict[str, PrState] = {"a": PrState.OPEN, "b": PrState.OPEN}

    async def fetch(branch: str, root: Path) -> PrSnapshot:
        status = BranchStatus(
            pr=states[branch],
            ci=CiState.FAILED,
            review=ReviewState.NONE,
            url=f"https://github.com/o/r/pull/{1 if branch == 'a' else 2}",
        )
        return PrSnapshot(status, facts())

    clock = Clock()
    app = create_app(fetch=fetch, tick=0.05, wall_clock=clock)
    asyncio.run(app.state.refresher.run_once())
    with TestClient(app) as client:
        app.state.hub.subscribe()
        yield client, repo_id, tasks, clock, states, app


def status_of(client, branch: str = "a") -> dict:
    found = {b["name"]: b for b in client.get("/api/snapshot").json()["branches"]}
    return found[branch]["status"]


def refetch(app, repo_id: int, *names: str) -> None:
    for name in names:
        app.state.refresher.refresh(repo_id, name)
    asyncio.run(app.state.refresher.run_once())


def park(client, repo_id: int, **body):
    return client.post("/api/park", json={"id": f"{repo_id}:a", **body})


def test_parking_until_a_time_reads_parked_and_replaces_me(rig):
    client, repo_id, _tasks, clock, _states, _app = rig
    assert status_of(client)["blockers"] == ["me"]

    until = (clock.now + timedelta(days=1)).isoformat()
    response = park(client, repo_id, until="time", at=until, note="API change")

    assert response.status_code == 200
    status = status_of(client)
    assert (status["next"]["kind"], status["next"]["who"]) == ("parked", "parked")
    assert status["next"]["would_be"]["kind"] == "fix_ci"
    assert status["blockers"] == ["parked"]
    assert status["park"]["until"] == "time"
    assert status["park"]["note"] == "API change"
    assert {s["lane"]: s["kind"] for s in status["lane_states"]}["park"] == (
        "park_parked"
    )


def test_unparking_gives_the_task_back(rig):
    client, repo_id, _tasks, clock, _states, _app = rig
    park(client, repo_id, until="time", at=(clock.now + timedelta(days=1)).isoformat())

    assert client.post("/api/unpark", json={"id": f"{repo_id}:a"}).status_code == 204

    status = status_of(client)
    assert (status["next"]["kind"], status["blockers"], status["park"]) == (
        "fix_ci",
        ["me"],
        None,
    )
    assert client.post("/api/unpark", json={"id": f"{repo_id}:a"}).status_code == 409


def test_a_park_ends_when_its_time_passes(rig):
    client, repo_id, _tasks, clock, _states, app = rig
    park(client, repo_id, until="time", at=(clock.now + timedelta(hours=1)).isoformat())

    clock.now += timedelta(hours=1)
    app.state.parking.reload()

    assert status_of(client)["next"]["kind"] == "fix_ci"
    store = StackStore(default_db_path())
    assert [p.ended_reason for p in store.parks()] == ["time"]


def test_a_park_waits_for_another_branchs_pr_to_merge(rig):
    client, repo_id, _tasks, _clock, states, app = rig
    response = park(client, repo_id, until="pr_merged", target=f"{repo_id}:b")
    assert response.json()["target"] == "b"
    assert response.json()["target_pr_number"] == 1
    app.state.parking.reload()
    assert status_of(client)["next"]["kind"] == "parked"

    states["b"] = PrState.MERGED
    refetch(app, repo_id, "b")
    app.state.parking.reload()

    assert status_of(client)["next"]["kind"] == "fix_ci"


def test_a_park_waits_for_another_task_to_be_done(rig):
    client, repo_id, _tasks, _clock, states, app = rig
    park(client, repo_id, until="task_done", target=f"{repo_id}:b")

    states["b"] = PrState.CLOSED
    refetch(app, repo_id, "b")
    app.state.parking.reload()

    assert status_of(client)["next"]["kind"] == "fix_ci"


def test_a_question_from_an_agent_ends_the_park(rig):
    client, repo_id, tasks, clock, _states, app = rig
    park(client, repo_id, until="time", at=(clock.now + timedelta(days=1)).isoformat())
    task = TrackedTask(repo_id, "r", "a", tasks["a"], None, None)

    DecisionBook().propose(task, proposer="interactive", title="Q", points=POINTS)
    wait_for(lambda: status_of(client)["next"]["kind"] == "deciding", "Deciding")
    app.state.parking.reload()

    store = StackStore(default_db_path())
    assert [p.ended_reason for p in store.parks()] == ["deciding"]


def test_the_park_of_a_task_whose_pr_merged_ends(rig):
    client, repo_id, _tasks, clock, states, app = rig
    park(client, repo_id, until="time", at=(clock.now + timedelta(days=1)).isoformat())

    states["a"] = PrState.MERGED
    refetch(app, repo_id, "a")
    app.state.parking.reload()

    store = StackStore(default_db_path())
    assert [p.ended_reason for p in store.parks()] == ["done"]


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        ({"until": "time"}, 422, "Choose a time."),
        ({"until": "time", "at": "2020-01-01T00:00:00+00:00"}, 422, "passed"),
        ({"until": "pr_merged"}, 422, "Choose a branch."),
        ({"until": "task_done", "target": "{repo}:a"}, 422, "itself"),
        ({"until": "task_done", "target": "{repo}:nope"}, 404, "no such branch"),
    ],
)
def test_a_park_that_makes_no_sense_is_refused(rig, body, status, detail):
    client, repo_id, *_ = rig
    body = {k: v.format(repo=repo_id) if k == "target" else v for k, v in body.items()}

    response = park(client, repo_id, **body)

    assert response.status_code == status
    assert detail in response.json()["detail"]
    assert status_of(client)["park"] is None


def test_waiting_for_a_pr_needs_the_pr_to_exist(rig):
    client, repo_id, _tasks, _clock, _states, _app = rig
    store = StackStore(default_db_path())
    store.set_parent(repo_id, "c", "main")
    store.close()

    response = park(client, repo_id, until="pr_merged", target=f"{repo_id}:c")

    assert response.status_code == 422
    assert "no PR yet" in response.json()["detail"]

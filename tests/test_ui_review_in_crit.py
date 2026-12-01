"""Opening a branch's changes against its parent in crit from its card
(`POST /api/review-in-crit`)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_ui import NOW, FakeStatuses, seed_repo

from toolbelt.ui.app import create_app
from toolbelt.ui.crit_review import CritUnavailable


@pytest.fixture
def make_client():
    def make(**app_kwargs) -> TestClient:
        app_kwargs.setdefault("wall_clock", lambda: NOW)
        app_kwargs.setdefault("worktree_of", lambda repo, branch: repo / "wt" / branch)
        app = create_app(None, fetch=FakeStatuses(), tracker=lambda: None, **app_kwargs)
        return TestClient(app)

    return make


def test_crit_opens_the_branch_against_its_parent_in_the_branchs_worktree(
    tmp_path, make_client
):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main", "devon/b": "devon/a"})
    calls: list[tuple[Path, str, str]] = []

    with make_client(crit_opener=lambda *args: calls.append(args)) as client:
        response = client.post("/api/review-in-crit", json={"id": f"{repo_id}:devon/b"})

    assert response.status_code == 202 and response.json() == {"opened": True}
    assert calls == [(tmp_path / "api" / "wt" / "devon/b", "devon/a", "devon/b")]


def test_a_branch_not_checked_out_anywhere_opens_in_the_repos_checkout(
    tmp_path, make_client
):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})
    calls: list[tuple[Path, str, str]] = []

    with make_client(
        crit_opener=lambda *args: calls.append(args),
        worktree_of=lambda repo, branch: None,
    ) as client:
        response = client.post("/api/review-in-crit", json={"id": f"{repo_id}:devon/a"})

    assert response.status_code == 202
    assert calls == [(tmp_path / "api", "main", "devon/a")]


def test_a_branch_with_no_parent_is_refused_with_the_reason(tmp_path, make_client):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})

    with make_client(crit_opener=lambda *args: None) as client:
        response = client.post("/api/review-in-crit", json={"id": f"{repo_id}:main"})

    assert response.status_code == 409
    assert "no parent" in response.json()["detail"]


def test_a_missing_crit_is_reported(tmp_path, make_client):
    repo_id = seed_repo(tmp_path, "api", {"devon/a": "main"})

    def missing(directory: Path, base: str, head: str) -> None:
        raise CritUnavailable("crit is not installed: `brew install crit`.")

    with make_client(crit_opener=missing) as client:
        response = client.post("/api/review-in-crit", json={"id": f"{repo_id}:devon/a"})

    assert response.status_code == 409
    assert "brew install crit" in response.json()["detail"]

"""A repo listed under ``merge_without_review`` in the config may merge an open PR
whatever its next action is: the status says so (``can_merge_without_review``) and
the Merge endpoint accepts it, while the next action itself is unchanged."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_ui import NOW, FakeStatuses, open_status, refresh, wait_until

from toolbelt.git.stack.status import CiState, PrState, ReviewState
from toolbelt.git.stack.store import RepoIdentity, StackStore, default_db_path
from toolbelt.ui.app import create_app
from toolbelt.ui.merge_pr import MergeOutcome
from toolbelt.ui.merge_without_review import (
    allows_merge_without_review,
    merge_without_review_repos,
)


@pytest.fixture
def fetcher() -> FakeStatuses:
    return FakeStatuses()


REMOTE = "https://github.com/dbt-labs/ai-platform.git"


def seed(root: Path, parents: dict[str, str], remote_url: str | None = REMOTE) -> int:
    path = root / "api"
    path.mkdir(parents=True)
    store = StackStore(default_db_path())
    try:
        repo_id = store.ensure_repo(
            RepoIdentity(git_common_dir=path / ".git", path=path, remote_url=remote_url)
        )
        for branch, parent in parents.items():
            store.set_parent(repo_id, branch, parent)
        return repo_id
    finally:
        store.close()


def client_for(
    fetcher: FakeStatuses, repos: tuple[str, ...] = ("dbt-labs/ai-platform",), **kwargs
) -> TestClient:
    client = TestClient(
        create_app(
            None,
            fetch=fetcher,
            tracker=lambda: None,
            wall_clock=lambda: NOW,
            merge_without_review=repos,
            **kwargs,
        )
    )
    refresh(client)
    return client


def status_of(client: TestClient, name: str) -> dict:
    branches = {b["name"]: b for b in client.get("/api/snapshot").json()["branches"]}
    return branches[name]["status"]


def test_the_config_lists_repos_and_matches_them_by_owner_and_name_or_name(
    tmp_path: Path,
):
    file = tmp_path / "config.yaml"
    file.write_text("merge_without_review:\n  - dbt-labs/ai-platform\n  - Tooling\n")

    repos = merge_without_review_repos(file)

    assert repos == ("dbt-labs/ai-platform", "Tooling")
    assert allows_merge_without_review(repos, "DBT-labs/AI-Platform")
    assert allows_merge_without_review(repos, "acme/tooling")
    assert not allows_merge_without_review(repos, "dbt-labs/other")
    assert not allows_merge_without_review(repos, None)


def test_without_the_key_or_the_file_no_repo_is_listed(tmp_path: Path):
    file = tmp_path / "config.yaml"
    file.write_text("slack:\n  channel: C1\n")

    assert merge_without_review_repos(file) == ()
    assert merge_without_review_repos(tmp_path / "missing.yaml") == ()


def test_an_open_pr_of_a_listed_repo_can_merge_and_keeps_its_next_action(
    tmp_path, fetcher
):
    seed(tmp_path, {"devon/a": "main"})
    fetcher.statuses["devon/a"] = open_status(review=ReviewState.NONE)

    status = status_of(client_for(fetcher), "devon/a")

    assert status["can_merge_without_review"] is True
    assert status["next"]["kind"] == "request_review"


def test_a_repo_that_is_not_listed_cannot(tmp_path, fetcher):
    seed(tmp_path, {"devon/a": "main"}, remote_url="https://github.com/o/r.git")
    fetcher.statuses["devon/a"] = open_status()

    assert (
        status_of(client_for(fetcher), "devon/a")["can_merge_without_review"] is False
    )


@pytest.mark.parametrize(
    "ci",
    [CiState.RUNNING, CiState.FAILED, CiState.WAITING_FOR_APPROVAL, CiState.NOT_RUN],
)
def test_a_pr_whose_ci_has_not_passed_cannot(tmp_path, fetcher, ci):
    seed(tmp_path, {"devon/a": "main"})
    fetcher.statuses["devon/a"] = open_status(review=ReviewState.NONE, ci=ci)

    status = status_of(client_for(fetcher), "devon/a")

    assert status["can_merge_without_review"] is False
    assert status["next"]["kind"] != "merge"


@pytest.mark.parametrize("state", [PrState.DRAFT, PrState.MERGED, PrState.CLOSED])
def test_only_an_open_pr_can(tmp_path, fetcher, state):
    seed(tmp_path, {"devon/a": "main"})
    fetcher.statuses["devon/a"] = open_status(pr=state)

    assert (
        status_of(client_for(fetcher), "devon/a")["can_merge_without_review"] is False
    )


def test_a_pr_blocked_on_an_unmerged_parent_cannot_but_one_on_a_merged_parent_can(
    tmp_path, fetcher
):
    seed(tmp_path, {"devon/a": "main", "devon/b": "devon/a", "devon/c": "devon/b"})
    fetcher.statuses["devon/a"] = open_status()
    fetcher.statuses["devon/b"] = open_status(pr=PrState.MERGED)
    fetcher.statuses["devon/c"] = open_status()
    client = client_for(fetcher)

    assert status_of(client, "devon/b")["can_merge_without_review"] is False
    assert status_of(client, "devon/c")["can_merge_without_review"] is True

    fetcher.statuses["devon/b"] = open_status()
    client = client_for(fetcher)

    assert status_of(client, "devon/c")["can_merge_without_review"] is False


def test_the_merge_endpoint_merges_a_pr_that_is_not_yet_reviewed(tmp_path, fetcher):
    repo_id = seed(tmp_path, {"devon/a": "main"})
    fetcher.statuses["devon/a"] = open_status(review=ReviewState.NONE)
    calls: list[str] = []

    def merger(path: Path, pr_url: str, match_head: str | None = None):
        calls.append(pr_url)
        return MergeOutcome(ok=True, output="merged")

    with client_for(fetcher, merger=merger) as client:
        response = client.post("/api/merge", json={"id": f"{repo_id}:devon/a"})

        assert response.status_code == 202
        wait_until(lambda: calls, "the merge")
    assert calls == ["https://github.com/o/r/pull/5"]


def test_the_merge_endpoint_still_refuses_where_it_does_not_apply(tmp_path, fetcher):
    repo_id = seed(tmp_path, {"devon/a": "main", "devon/b": "devon/a"})
    fetcher.statuses["devon/a"] = open_status()
    fetcher.statuses["devon/b"] = open_status()
    calls: list[str] = []
    merger = lambda path, url, match_head=None: (
        calls.append(url) or MergeOutcome(ok=True, output="")
    )

    listed = client_for(fetcher, merger=merger)
    blocked = listed.post("/api/merge", json={"id": f"{repo_id}:devon/b"})
    unlisted = client_for(fetcher, repos=(), merger=merger).post(
        "/api/merge", json={"id": f"{repo_id}:devon/a"}
    )

    assert blocked.status_code == 409 and unlisted.status_code == 409
    assert "does not allow merging without review" in unlisted.json()["detail"]
    assert calls == []

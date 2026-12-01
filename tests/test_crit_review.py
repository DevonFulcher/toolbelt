"""What crit compares a branch against, and that it is not opened twice."""

from pathlib import Path

import pytest
from conftest import git

from toolbelt.ui import crit_review
from toolbelt.ui.crit_review import CritUnavailable, comparison_base, open_in_crit


def test_the_parent_is_compared_as_github_has_it_not_as_a_stale_local_branch_has_it(
    repo: Path, tmp_path: Path, git_remote: Path
):
    git("push", "origin", "main", cwd=repo)
    other = tmp_path / "other"
    git("clone", str(git_remote), str(other), cwd=tmp_path)
    (other / "landed.txt").write_text("landed")
    git("add", "landed.txt", cwd=other)
    git("commit", "-m", "landed on the remote", cwd=other)
    git("push", "origin", "main", cwd=other)
    stale_local_main = git("rev-parse", "main", cwd=repo)

    base = comparison_base(repo, "main")

    assert base == "origin/main"
    assert git("rev-parse", base, cwd=repo) != stale_local_main
    assert git("rev-parse", base, cwd=repo) == git("rev-parse", "main", cwd=other)


def test_a_parent_with_no_remote_branch_is_compared_by_its_own_name(repo: Path):
    git("checkout", "-b", "devon/local-only", cwd=repo)

    assert comparison_base(repo, "devon/local-only") == "devon/local-only"


def test_a_repo_without_a_remote_falls_back_to_the_branch_name(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    git("init", "-b", "main", cwd=plain)

    assert comparison_base(plain, "main") == "main"


class FakeProcess:
    def __init__(self, running: bool = True) -> None:
        self.running = running

    def poll(self) -> int | None:
        return None if self.running else 0


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch):
    """The crit processes ``open_in_crit`` starts, without starting any."""
    calls: list[list[str]] = []
    processes: list[FakeProcess] = []

    def popen(args, **kwargs):
        calls.append(args)
        processes.append(FakeProcess())
        return processes[-1]

    monkeypatch.setattr(crit_review.shutil, "which", lambda name: "/bin/crit")
    monkeypatch.setattr(
        crit_review, "comparison_base", lambda directory, base: f"origin/{base}"
    )
    monkeypatch.setattr(crit_review.logged_process, "Popen", popen)
    monkeypatch.setattr(crit_review, "_started", {})
    return calls, processes


def test_crit_is_started_on_the_range_against_the_remote_parent(
    started, tmp_path: Path
):
    calls, _ = started

    open_in_crit(tmp_path, "main", "devon/a", None)

    assert calls == [["/bin/crit", "--range", "origin/main..devon/a"]]


def test_a_second_click_while_crit_is_open_does_not_start_another(
    started, tmp_path: Path
):
    calls, processes = started
    open_in_crit(tmp_path, "main", "devon/a", None)

    with pytest.raises(CritUnavailable, match="already open"):
        open_in_crit(tmp_path, "main", "devon/a", None)
    assert len(calls) == 1

    # Once that crit has ended, it can be opened again.
    processes[0].running = False
    open_in_crit(tmp_path, "main", "devon/a", None)
    assert len(calls) == 2


def test_a_pr_is_started_as_a_pr_and_never_as_a_range(started, tmp_path: Path):
    calls, _ = started

    open_in_crit(tmp_path, "main", "devon/a", "https://github.com/o/r/pull/7")

    assert calls == [["/bin/crit", "--pr", "https://github.com/o/r/pull/7"]]


def test_a_second_click_on_a_pr_is_refused_but_another_pr_opens(
    started, tmp_path: Path
):
    calls, _ = started
    open_in_crit(tmp_path, "main", "devon/a", "https://github.com/o/r/pull/7")

    with pytest.raises(CritUnavailable, match="already open"):
        open_in_crit(tmp_path, "main", "devon/a", "https://github.com/o/r/pull/7")
    open_in_crit(tmp_path, "devon/a", "devon/b", "https://github.com/o/r/pull/8")

    assert len(calls) == 2

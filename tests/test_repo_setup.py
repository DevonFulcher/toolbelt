"""``init_beads``: a beads database for a repo's main checkout, never a worktree."""

import subprocess
from pathlib import Path

import pytest

from toolbelt.bootstrap.repo_setup import init_beads


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git("init", "-q", "-b", "main", cwd=path)
    _git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
        cwd=path,
    )
    return path


@pytest.fixture
def bd_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake ``bd`` on PATH that records where it was run and with what."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "bd.log"
    bd = bin_dir / "bd"
    bd.write_text(f'#!/bin/sh\necho "$PWD: $*" >> {log}\nmkdir -p .beads\n')
    bd.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return log


def test_the_main_checkout_gets_a_stealth_database_that_leaves_agents_and_hooks_alone(
    repo: Path, bd_calls: Path
):
    init_beads(repo)

    assert bd_calls.read_text().splitlines() == [
        f"{repo.resolve()}: init --stealth --skip-agents --skip-hooks --non-interactive"
    ]


def test_a_repo_that_already_has_a_database_is_left_alone(repo: Path, bd_calls: Path):
    init_beads(repo)
    init_beads(repo)

    assert len(bd_calls.read_text().splitlines()) == 1


def test_a_linked_worktree_gets_none_of_its_own(
    repo: Path, tmp_path: Path, bd_calls: Path
):
    worktree = tmp_path / "wt"
    _git("worktree", "add", "-q", "-b", "feature", str(worktree), cwd=repo)

    init_beads(worktree)

    assert not bd_calls.exists()
    assert not (worktree / ".beads").exists()


def test_nothing_happens_without_bd(repo: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    init_beads(repo)

    assert not (repo / ".beads").exists()

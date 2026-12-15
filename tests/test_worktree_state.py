import subprocess
from pathlib import Path

from toolbelt.ui.behind_base import run_git
from toolbelt.ui.worktree_state import (
    WorktreeRequest,
    WorktreeStateFeed,
    parse_status,
    read_worktree,
)


def git(repo: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=check, capture_output=True, text=True
    ).stdout.strip()


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "T")
    (repo / "a.txt").write_text("one\n")
    (repo / "b.txt").write_text("two\n")
    (repo / "c.txt").write_text("three\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")
    return repo


def test_status_counts_what_starship_names() -> None:
    output = "# branch.oid abc\n# branch.head feature\n# branch.upstream origin/feature\n# branch.ab +2 -1\n1 M. N... 100644 100644 100644 a b staged.txt\n1 .M N... 100644 100644 100644 a b modified.txt\n1 .D N... 100644 100644 100644 a b deleted.txt\n2 R. N... 100644 100644 100644 a b R100 new.txt\told.txt\nu UU N... 100644 100644 100644 100644 a b c conflict.txt\n? untracked.txt"

    assert parse_status(output) == {
        "conflicted": 1,
        "staged": 2,
        "modified": 1,
        "deleted": 1,
        "renamed": 1,
        "untracked": 1,
        "ahead": 2,
        "behind": 1,
    }


def test_a_clean_worktree_without_an_upstream_has_nothing_to_show(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)

    state = read_worktree(run_git, repo)

    assert state is not None
    assert state.operation is None
    assert (state.staged, state.modified, state.untracked) == (0, 0, 0)
    assert (state.ahead, state.behind) == (None, None)


def test_uncommitted_changes_are_counted_by_kind(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "a.txt").write_text("changed\n")
    (repo / "b.txt").unlink()
    (repo / "new.txt").write_text("x\n")
    git(repo, "mv", "c.txt", "d.txt")

    state = read_worktree(run_git, repo)

    assert state is not None
    assert (state.modified, state.deleted, state.untracked, state.renamed) == (
        1,
        1,
        1,
        1,
    )
    assert state.staged == 1


def test_a_conflicted_merge_reads_as_a_merge_with_conflicts(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    git(repo, "switch", "-c", "feature")
    (repo / "a.txt").write_text("mine\n")
    git(repo, "commit", "-am", "mine")
    git(repo, "switch", "main")
    (repo / "a.txt").write_text("theirs\n")
    git(repo, "commit", "-am", "theirs")
    git(repo, "merge", "feature", check=False)

    state = read_worktree(run_git, repo)

    assert state is not None
    assert (state.operation, state.conflicted) == ("merge", 1)


def test_a_stopped_rebase_reads_as_a_rebase(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    git(repo, "switch", "-c", "feature")
    (repo / "a.txt").write_text("mine\n")
    git(repo, "commit", "-am", "mine")
    git(repo, "switch", "main")
    (repo / "a.txt").write_text("theirs\n")
    git(repo, "commit", "-am", "theirs")
    git(repo, "switch", "feature")
    git(repo, "rebase", "main", check=False)

    state = read_worktree(run_git, repo)

    assert state is not None
    assert state.operation == "rebase"


def test_the_feed_reads_branches_with_a_worktree_and_says_when_a_state_moves(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    moves: list[None] = []
    feed = WorktreeStateFeed(
        requests=lambda: [
            WorktreeRequest(1, repo, "main"),
            WorktreeRequest(1, repo, "no-worktree"),
        ],
        changed=lambda: moves.append(None),
    )

    feed.refresh()
    feed.refresh()
    (repo / "new.txt").write_text("x\n")
    feed.refresh()

    state = feed.state(1, "main")
    assert state is not None and state.untracked == 1
    assert feed.state(1, "no-worktree") is None
    assert len(moves) == 2


def test_a_repo_that_is_gone_does_not_stop_the_others(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    feed = WorktreeStateFeed(
        requests=lambda: [
            WorktreeRequest(1, tmp_path / "gone", "main"),
            WorktreeRequest(2, repo, "main"),
        ],
        changed=lambda: None,
    )

    feed.refresh()

    assert feed.state(1, "main") is None
    assert feed.state(2, "main") is not None

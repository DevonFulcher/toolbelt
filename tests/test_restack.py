"""Integration tests for restack-on-land (phase 4), real git in tmp."""

from pathlib import Path

import pytest
import typer
from conftest import FakeForge, git

from toolbelt.git.stack import lineage
from toolbelt.git.stack.append import create_stacked_branch
from toolbelt.git.stack.sync import sync_stack
from toolbelt.git.worktrees_ops import WorktreeInUseError


def _branches(repo: Path) -> set[str]:
    return set(git("branch", "--format=%(refname:short)", cwd=repo).splitlines())


def _build_stack(repo: Path, tmp_path: Path) -> tuple[Path, Path]:
    """main <- devon/api (adds api.txt) <- devon/api_tests (adds tests.txt)."""
    api_wt = tmp_path / "wt-api"
    create_stacked_branch("api", root=repo, wt_path=api_wt)
    (api_wt / "api.txt").write_text("api\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api work", cwd=api_wt)

    tests_wt = tmp_path / "wt-api-tests"
    create_stacked_branch("api_tests", root=api_wt, wt_path=tests_wt)
    (tests_wt / "tests.txt").write_text("tests\n")
    git("add", "-A", cwd=tests_wt)
    git("commit", "-m", "tests work", cwd=tests_wt)
    return api_wt, tests_wt


def _squash_merge_to_main(repo: Path, filename: str, content: str) -> None:
    """Simulate a squash-merge: a new commit on main+origin (fresh SHA)."""
    (repo / filename).write_text(content)
    git("add", "-A", cwd=repo)
    git("commit", "-m", f"squash {filename}", cwd=repo)
    git("push", "origin", "main", cwd=repo)


def test_restack_on_clean_squash_land(repo: Path, tmp_path: Path):
    _api_wt, tests_wt = _build_stack(repo, tmp_path)
    _squash_merge_to_main(repo, "api.txt", "api\n")

    sync_stack(root=tests_wt, forge=FakeForge(merged={"devon/api"}))

    # api_tests re-parented to the base and the landed branch removed
    assert lineage.get_parent("devon/api_tests", root=repo) == "main"
    assert "devon/api" not in _branches(repo)

    # leaf has both the landed change (via main) and its own change
    assert (tests_wt / "api.txt").read_text() == "api\n"
    assert (tests_wt / "tests.txt").read_text() == "tests\n"

    # PR diff is clean: only api_tests's own file differs from main
    diff = git("diff", "--name-only", "main", "devon/api_tests", cwd=repo)
    assert diff.splitlines() == ["tests.txt"]


def test_abandoned_parent_is_not_restacked(repo: Path, tmp_path: Path):
    _api_wt, tests_wt = _build_stack(repo, tmp_path)

    # Nothing reported merged -> normal merge sync, no restack, no deletion.
    sync_stack(root=tests_wt, forge=FakeForge())

    assert "devon/api" in _branches(repo)
    assert lineage.get_parent("devon/api_tests", root=repo) == "devon/api"


def test_cascading_lands_in_one_pass(repo: Path, tmp_path: Path):
    # main <- api (api.txt) <- mid (mid.txt) <- leaf (leaf.txt)
    api_wt = tmp_path / "wt-api"
    create_stacked_branch("api", root=repo, wt_path=api_wt)
    (api_wt / "api.txt").write_text("api\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api", cwd=api_wt)

    mid_wt = tmp_path / "wt-mid"
    create_stacked_branch("mid", root=api_wt, wt_path=mid_wt)
    (mid_wt / "mid.txt").write_text("mid\n")
    git("add", "-A", cwd=mid_wt)
    git("commit", "-m", "mid", cwd=mid_wt)

    leaf_wt = tmp_path / "wt-leaf"
    create_stacked_branch("leaf", root=mid_wt, wt_path=leaf_wt)
    (leaf_wt / "leaf.txt").write_text("leaf\n")
    git("add", "-A", cwd=leaf_wt)
    git("commit", "-m", "leaf", cwd=leaf_wt)

    # Both api and mid land (squashed) onto main in the same window.
    _squash_merge_to_main(repo, "api.txt", "api\n")
    _squash_merge_to_main(repo, "mid.txt", "mid\n")

    sync_stack(root=leaf_wt, forge=FakeForge(merged={"devon/api", "devon/mid"}))

    # leaf collapses straight onto the surviving base; both landed branches gone
    assert lineage.get_parent("devon/leaf", root=repo) == "main"
    assert "devon/api" not in _branches(repo)
    assert "devon/mid" not in _branches(repo)
    # stale lineage keys for deleted branches are cleaned up
    assert lineage.all_parents(root=repo) == {"devon/leaf": "main"}

    # PR diff is clean: only leaf's own file differs from main
    diff = git("diff", "--name-only", "main", "devon/leaf", cwd=repo)
    assert diff.splitlines() == ["leaf.txt"]


def test_sync_on_untracked_branch_errors(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # main is not part of any tracked stack, and this is a work repo (its remote
    # is not GitHub), whose default branch sync never pushes.
    monkeypatch.delenv("IS_PERSONAL", raising=False)
    with pytest.raises(typer.Exit):
        sync_stack(root=repo, forge=FakeForge())


def test_sync_refuses_to_delete_the_landed_worktree_it_runs_in(
    repo: Path, tmp_path: Path
):
    api_wt, _tests_wt = _build_stack(repo, tmp_path)
    _squash_merge_to_main(repo, "api.txt", "api\n")

    # Run sync from the landed branch's own worktree.
    with pytest.raises(WorktreeInUseError, match="inside its worktree"):
        sync_stack(root=api_wt, forge=FakeForge(merged={"devon/api"}))

    # Nothing was restacked or deleted.
    assert api_wt.exists()
    assert "devon/api" in _branches(repo)
    assert lineage.get_parent("devon/api_tests", root=repo) == "devon/api"


def test_restack_when_child_never_synced_with_parent(repo: Path, tmp_path: Path):
    # child branches off parent, then parent advances and lands WITHOUT the child
    # ever syncing -> restack must still replay only the child's own commits.
    api_wt = tmp_path / "wt-api"
    create_stacked_branch("api", root=repo, wt_path=api_wt)
    (api_wt / "api.txt").write_text("api1\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api1", cwd=api_wt)

    tests_wt = tmp_path / "wt-api-tests"
    create_stacked_branch("api_tests", root=api_wt, wt_path=tests_wt)
    (tests_wt / "tests.txt").write_text("tests\n")
    git("add", "-A", cwd=tests_wt)
    git("commit", "-m", "tests", cwd=tests_wt)

    # api gains a second commit the child never merged.
    (api_wt / "api2.txt").write_text("api2\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api2", cwd=api_wt)

    # Land api (squash of both api commits) on main.
    (repo / "api.txt").write_text("api1\n")
    (repo / "api2.txt").write_text("api2\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "squash api", cwd=repo)
    git("push", "origin", "main", cwd=repo)

    sync_stack(root=tests_wt, forge=FakeForge(merged={"devon/api"}))

    assert lineage.get_parent("devon/api_tests", root=repo) == "main"
    assert "devon/api" not in _branches(repo)
    # Only the child's own file differs from main; both api files came via main.
    diff = git("diff", "--name-only", "main", "devon/api_tests", cwd=repo)
    assert diff.splitlines() == ["tests.txt"]


def test_restack_conflict_then_resume(repo: Path, tmp_path: Path):
    # api owns shared.txt; api_tests edits it -> its own commit touches shared.txt
    api_wt = tmp_path / "wt-api"
    create_stacked_branch("api", root=repo, wt_path=api_wt)
    (api_wt / "shared.txt").write_text("from api\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api shared", cwd=api_wt)

    tests_wt = tmp_path / "wt-api-tests"
    create_stacked_branch("api_tests", root=api_wt, wt_path=tests_wt)
    (tests_wt / "shared.txt").write_text("from api + tests\n")
    git("add", "-A", cwd=tests_wt)
    git("commit", "-m", "tests shared", cwd=tests_wt)

    # Land api with DIFFERENT content on main -> rebase of api_tests conflicts.
    _squash_merge_to_main(repo, "shared.txt", "from main\n")

    forge = FakeForge(merged={"devon/api"})
    with pytest.raises(typer.Exit):
        sync_stack(root=tests_wt, forge=forge)

    # The rebase is left in progress for the user to resolve.
    assert (tests_wt / "shared.txt").read_text() != ""

    # Resolve the conflict and re-run -> rebase --continue path completes.
    (tests_wt / "shared.txt").write_text("resolved\n")
    git("add", "shared.txt", cwd=tests_wt)
    sync_stack(root=tests_wt, forge=forge)

    assert lineage.get_parent("devon/api_tests", root=repo) == "main"
    assert "devon/api" not in _branches(repo)
    assert (tests_wt / "shared.txt").read_text() == "resolved\n"


def test_restack_conflict_logs_the_conflicting_commit_and_files(
    repo: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    api_wt = tmp_path / "wt-api"
    create_stacked_branch("api", root=repo, wt_path=api_wt)
    (api_wt / "shared.txt").write_text("from api\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api shared", cwd=api_wt)

    tests_wt = tmp_path / "wt-api-tests"
    create_stacked_branch("api_tests", root=api_wt, wt_path=tests_wt)
    (tests_wt / "shared.txt").write_text("from api + tests\n")
    git("add", "-A", cwd=tests_wt)
    git("commit", "-m", "tests shared", cwd=tests_wt)
    (tests_wt / "more.txt").write_text("more\n")
    git("add", "-A", cwd=tests_wt)
    git("commit", "-m", "tests more", cwd=tests_wt)
    conflicting = git("rev-parse", "--short", "HEAD~1", cwd=tests_wt)

    _squash_merge_to_main(repo, "shared.txt", "from main\n")

    with pytest.raises(typer.Exit):
        sync_stack(root=tests_wt, forge=FakeForge(merged={"devon/api"}))

    assert f'Conflict in commit {conflicting} "tests shared" (commit 1 of 2).' in (
        caplog.text
    )
    assert "Conflicted files: shared.txt." in caplog.text
    print(caplog.text)


def _push_main_file(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text)
    git("add", "-A", cwd=repo)
    git("commit", "-m", f"main: {name} = {text.strip()}", cwd=repo)
    git("push", "origin", "main", cwd=repo)


def test_a_child_restacked_by_hand_is_restacked_again_on_only_its_own_commits(
    repo: Path, tmp_path: Path
):
    """After a restack conflict, finishing the rebase by hand left the branch
    unpushed and the lineage on the landed parent. The next sync must replay
    only the child's own commits onto the newer main: replaying everything on
    main since the parent (as the parent's tip as the base does) conflicts
    with work other people have landed since."""
    _api_wt, tests_wt = _build_stack(repo, tmp_path)
    git("push", "-u", "origin", "devon/api_tests", cwd=tests_wt)
    _squash_merge_to_main(repo, "api.txt", "api\n")
    _push_main_file(repo, "shared.txt", "one\n")
    git("fetch", "origin", cwd=tests_wt)
    git("rebase", "--onto", "origin/main", "devon/api", "devon/api_tests", cwd=tests_wt)
    stale_remote = git("rev-parse", "origin/devon/api_tests", cwd=tests_wt)
    assert stale_remote != git("rev-parse", "HEAD", cwd=tests_wt)
    # Main moves on, in the same file the replayed history would add.
    _push_main_file(repo, "shared.txt", "two\n")

    sync_stack(root=tests_wt, forge=FakeForge(merged={"devon/api"}))

    assert lineage.get_parent("devon/api_tests", root=repo) == "main"
    assert (tests_wt / "shared.txt").read_text() == "two\n"
    assert (tests_wt / "tests.txt").read_text() == "tests\n"
    assert git("rev-parse", "origin/devon/api_tests", cwd=tests_wt) == git(
        "rev-parse", "HEAD", cwd=tests_wt
    )
    assert git("rev-parse", "origin/devon/api_tests", cwd=tests_wt) != stale_remote
    assert "devon/api" not in _branches(repo)
    assert git(
        "diff", "--name-only", "main", "devon/api_tests", cwd=repo
    ).splitlines() == ["tests.txt"]
    assert (
        git(
            "log",
            "--no-merges",
            "--format=%s",
            "origin/main..devon/api_tests",
            cwd=repo,
        )
        == "tests work"
    )


def test_a_landed_stack_is_synced_from_the_main_worktree_by_naming_its_branch(
    repo: Path, tmp_path: Path
):
    api_wt, tests_wt = _build_stack(repo, tmp_path)
    _squash_merge_to_main(repo, "api.txt", "api\n")

    sync_stack(root=repo, forge=FakeForge(merged={"devon/api"}), branch="devon/api")

    assert lineage.get_parent("devon/api_tests", root=repo) == "main"
    assert "devon/api" not in _branches(repo)
    assert not api_wt.exists()
    assert (tests_wt / "tests.txt").read_text() == "tests\n"


def test_restack_continues_past_a_conflict_git_already_resolved_from_a_recorded_resolution(
    repo: Path, tmp_path: Path
):
    git("config", "rerere.enabled", "true", cwd=repo)
    git("config", "rerere.autoupdate", "true", cwd=repo)
    api_wt = tmp_path / "wt-api"
    create_stacked_branch("api", root=repo, wt_path=api_wt)
    (api_wt / "shared.txt").write_text("from api\n")
    git("add", "-A", cwd=api_wt)
    git("commit", "-m", "api shared", cwd=api_wt)

    children = []
    for name in ("first", "second"):
        wt = tmp_path / f"wt-{name}"
        create_stacked_branch(name, root=api_wt, wt_path=wt)
        (wt / "shared.txt").write_text("from api + tests\n")
        git("add", "-A", cwd=wt)
        git("commit", "-m", f"{name} shared", cwd=wt)
        children.append(wt)
    _squash_merge_to_main(repo, "shared.txt", "from main\n")
    forge = FakeForge(merged={"devon/api"})

    first, second = children
    with pytest.raises(typer.Exit):
        sync_stack(root=first, forge=forge)
    (first / "shared.txt").write_text("resolved\n")
    git("add", "shared.txt", cwd=first)
    sync_stack(root=first, forge=forge)

    sync_stack(root=second, forge=forge)  # git resolves it from the recording

    assert (second / "shared.txt").read_text() == "resolved\n"
    assert lineage.get_parent("devon/second", root=repo) == "main"

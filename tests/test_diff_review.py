"""The diff review: the files changed between revisions, their structural
diff, and language server answers, over real throwaway git repos."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from toolbelt.diff_review.difftastic import structural_diff
from toolbelt.diff_review.file_cache import FileCache, FileKey
from toolbelt.diff_review.language_servers import (
    PYTHON_SERVER,
    LanguageServer,
    language_servers,
)
from toolbelt.diff_review.lsp import LspSessions
from toolbelt.diff_review.revisions import RevisionError, RevisionPair, Side
from toolbelt.git.stack.store import RepoIdentity, StackStore, default_db_path
from toolbelt.ui.app import create_app
from toolbelt.ui.review_routes import review_router
from toolbelt.ui.review_viewed import ViewedMarks

FAKE_SERVER = Path(__file__).parent / "fake_lsp_server.py"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, message: str, **files: str | None) -> None:
    """Writes the files (``None`` deletes one) and commits everything."""
    for name, text in files.items():
        file = repo / name
        if text is None:
            file.unlink()
        else:
            file.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "T")
    commit(
        path,
        "base",
        **{"keep.py": "x = 1\n", "gone.py": "y = 2\n", "old_name.py": "z = 3\n" * 5},
    )
    git(path, "switch", "-c", "feature")
    commit(
        path,
        "feature",
        **{
            "keep.py": "x = 2\n",
            "gone.py": None,
            "added.py": "w = 4\n",
            "notes.txt": "hi\n",
        },
    )
    git(path, "mv", "old_name.py", "new_name.py")
    git(path, "commit", "-m", "rename")
    return path


def test_changed_files_lists_added_modified_deleted_and_renamed(repo: Path) -> None:
    files = RevisionPair(repo, "main", "feature").changed_files()

    assert {(f.status, f.path, f.old_path) for f in files} == {
        ("M", "keep.py", None),
        ("D", "gone.py", None),
        ("A", "added.py", None),
        ("A", "notes.txt", None),
        ("R", "new_name.py", "old_name.py"),
    }


def test_changed_files_count_lines_and_flag_binary_files(repo: Path) -> None:
    git(repo, "switch", "feature")
    (repo / "logo.png").write_bytes(b"\x00\x01\x02binary")
    commit(repo, "binary", **{"keep.py": "x = 2\ny = 3\n"})
    by_path = {f.path: f for f in RevisionPair(repo, "main", "feature").changed_files()}

    assert (by_path["keep.py"].added, by_path["keep.py"].deleted) == (2, 1)
    assert (by_path["gone.py"].added, by_path["gone.py"].deleted) == (0, 1)
    assert (by_path["new_name.py"].added, by_path["new_name.py"].deleted) == (0, 0)
    logo = by_path["logo.png"]
    assert (logo.binary, logo.added, logo.deleted) == (True, 0, 0)
    assert by_path["keep.py"].binary is False


def test_a_files_blob_changes_with_its_contents_only(repo: Path) -> None:
    before = {
        f.path: f.blob for f in RevisionPair(repo, "main", "feature").changed_files()
    }
    commit(repo, "other file", **{"notes.txt": "hello\n"})
    after = {
        f.path: f.blob for f in RevisionPair(repo, "main", "feature").changed_files()
    }

    assert before["keep.py"] == after["keep.py"]
    assert before["notes.txt"] != after["notes.txt"]


def test_the_old_side_is_where_head_forked_from_base(repo: Path) -> None:
    git(repo, "switch", "main")
    commit(repo, "main moves on", **{"keep.py": "x = 99\n"})
    pair = RevisionPair(repo, "main", "feature")

    assert pair.text(Side.OLD, "keep.py") == "x = 1\n"
    assert pair.text(Side.NEW, "keep.py") == "x = 2\n"


def test_a_revision_that_looks_like_an_option_is_refused(repo: Path) -> None:
    with pytest.raises(RevisionError):
        RevisionPair.resolve(repo, base="--output=/tmp/x", head="feature")


def test_a_branch_only_on_origin_resolves_to_its_remote_ref(repo: Path) -> None:
    git(repo, "update-ref", "refs/remotes/origin/remote-only", "feature")

    pair = RevisionPair.resolve(repo, base="main", head="remote-only")

    assert pair.head == "origin/remote-only"
    assert {f.path for f in pair.changed_files()} >= {"keep.py", "added.py"}


def test_a_local_branch_wins_over_the_one_on_origin(repo: Path) -> None:
    git(repo, "update-ref", "refs/remotes/origin/main", "feature")

    assert RevisionPair.resolve(repo, base="main", head="feature").base == "main"


@pytest.fixture
def stale_main(repo: Path) -> Path:
    """``feature`` contains a newer ``origin/main`` (it changed ``other.py`` and
    added a workflow) than the local ``main``, which nothing advanced."""
    git(repo, "switch", "-c", "upstream", "main")
    (repo / ".github").mkdir()
    commit(
        repo, "merged elsewhere", **{".github/ci.yml": "on: push\n", "other.py": "1\n"}
    )
    git(repo, "update-ref", "refs/remotes/origin/main", "upstream")
    git(repo, "switch", "feature")
    git(repo, "merge", "--no-edit", "upstream")
    git(repo, "branch", "-D", "upstream")
    return repo


def test_a_trunk_base_is_read_from_origin_not_from_the_stale_local_branch(
    stale_main: Path,
) -> None:
    stale = RevisionPair.resolve(stale_main, base="main", head="feature")
    fresh = RevisionPair.resolve(
        stale_main, base="main", head="feature", base_is_trunk=True
    )

    assert {".github/ci.yml", "other.py"} <= {f.path for f in stale.changed_files()}
    assert fresh.base == "origin/main"
    assert not {".github/ci.yml", "other.py"} & {f.path for f in fresh.changed_files()}


def test_a_trunk_base_with_no_origin_branch_is_the_local_one(repo: Path) -> None:
    pair = RevisionPair.resolve(repo, base="main", head="feature", base_is_trunk=True)

    assert pair.base == "main"


def test_a_file_acknowledged_under_the_stale_base_stays_acknowledged_under_origin(
    stale_main: Path,
) -> None:
    stale = RevisionPair.resolve(stale_main, base="main", head="feature")
    fresh = RevisionPair.resolve(
        stale_main, base="main", head="feature", base_is_trunk=True
    )
    own = {"keep.py", "gone.py", "added.py", "notes.txt", "new_name.py"}
    acknowledged = ViewedMarks(
        {f.path: f.blob for f in stale.changed_files() if f.path in own}
    )

    assert {f.path: f.diff_hash for f in stale.file_diffs() if f.path in own} == {
        f.path: f.diff_hash for f in fresh.file_diffs()
    }
    assert [
        f.path for f in fresh.changed_files() if not acknowledged.is_viewed(f)
    ] == []


def test_an_unknown_revision_is_named_in_the_error(repo: Path) -> None:
    with pytest.raises(RevisionError, match=r"'nope' is not a branch.*origin/nope"):
        RevisionPair.resolve(repo, base="main", head="nope")


def test_an_unknown_path_is_a_revision_error(repo: Path) -> None:
    with pytest.raises(RevisionError):
        RevisionPair(repo, "main", "feature").text(Side.NEW, "nope.py")


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_structural_diff_reports_the_changed_tokens() -> None:
    diff = structural_diff("a.py", old_text="x = 1\n", new_text="x = 2\n")

    assert diff.language == "Python"
    assert diff.chunks is not None
    pair = diff.chunks[0][0]
    assert pair.lhs is not None and pair.rhs is not None
    assert [(span.start, span.end) for span in pair.lhs.changes] == [(4, 5)]
    assert [(span.start, span.end) for span in pair.rhs.changes] == [(4, 5)]


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_structural_diff_of_a_created_file_has_no_line_data() -> None:
    diff = structural_diff("a.py", old_text="", new_text="x = 1\n")

    assert diff.status == "created"
    assert diff.chunks is None


@pytest.fixture
def client(repo: Path) -> TestClient:
    store = StackStore(default_db_path())
    store.ensure_repo(
        RepoIdentity(git_common_dir=repo / ".git", path=repo, remote_url=None)
    )
    store.close()
    fake = LanguageServer(
        language="fake",
        extensions=(".py",),
        command=(sys.executable, str(FAKE_SERVER)),
        settings={"python": {"pythonPath": "${repo}/.venv/bin/python"}},
    )
    return TestClient(create_app(tracker=lambda: None, review_servers=[fake]))


def repo_id() -> int:
    store = StackStore(default_db_path())
    try:
        return store.repos()[0].id
    finally:
        store.close()


def test_the_files_route_lists_the_changed_files(
    client: TestClient, repo: Path
) -> None:
    response = client.get(
        "/api/review/files",
        params={"repo": repo_id(), "base": "main", "head": "feature"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["old_commit"] == git(repo, "rev-parse", "main")
    assert body["new_commit"] == git(repo, "rev-parse", "feature")
    assert {f["path"] for f in body["files"]} == {
        "keep.py",
        "gone.py",
        "added.py",
        "notes.txt",
        "new_name.py",
    }


def test_the_files_route_says_why_a_revision_is_unknown(client: TestClient) -> None:
    response = client.get(
        "/api/review/files", params={"repo": repo_id(), "base": "main", "head": "nope"}
    )

    assert response.status_code == 400
    assert "'nope' is not a branch, tag or commit in repo" in response.json()["detail"]


def test_the_files_route_diffs_a_trunk_base_against_a_fetched_origin(
    repo: Path, stale_main: Path
) -> None:
    fetched: list[tuple[Path, str]] = []
    app = FastAPI()
    app.include_router(
        review_router(
            LspSessions([]), fetch_base=lambda path, base: fetched.append((path, base))
        )
    )
    store = StackStore(default_db_path())
    store.ensure_repo(
        RepoIdentity(git_common_dir=repo / ".git", path=repo, remote_url=None)
    )
    store.close()

    response = TestClient(app).get(
        "/api/review/files",
        params={"repo": repo_id(), "base": "main", "head": "feature"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["old_commit"] == git(repo, "rev-parse", "origin/main")
    assert ".github/ci.yml" not in {f["path"] for f in body["files"]}
    assert fetched == [(repo, "main")]


def test_an_unknown_repo_is_a_404(client: TestClient) -> None:
    response = client.get(
        "/api/review/files", params={"repo": 999, "base": "main", "head": "feature"}
    )

    assert response.status_code == 404


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_the_file_route_returns_both_texts_and_the_structural_diff(
    client: TestClient,
) -> None:
    response = client.get(
        "/api/review/file",
        params={
            "repo": repo_id(),
            "base": "main",
            "head": "feature",
            "status": "M",
            "path": "keep.py",
        },
    )

    body = response.json()
    assert (body["old_text"], body["new_text"]) == ("x = 1\n", "x = 2\n")
    assert body["difftastic"]["language"] == "Python"


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_a_file_of_two_commits_is_built_once_and_served_from_the_cache(
    client: TestClient, repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    old, new = git(repo, "rev-parse", "main"), git(repo, "rev-parse", "feature")
    params = {
        "repo": repo_id(),
        "base": old,
        "head": new,
        "status": "M",
        "path": "keep.py",
    }
    with caplog.at_level("INFO", logger="toolbelt.ui.review_routes"):
        first = client.get("/api/review/file", params=params)
        second = client.get("/api/review/file", params=params)

    assert first.json() == second.json()
    assert first.json()["new_text"] == "x = 2\n"
    built = [r for r in caplog.messages if "difftastic" in r]
    assert len(built) == 1
    assert any("cached" in m for m in caplog.messages)


def since_viewed(client: TestClient, head: str, *viewed: tuple[str, str]):
    return client.post(
        "/api/review/since-viewed",
        json={
            "repo": repo_id(),
            "base": "main",
            "head": head,
            "viewed": [{"path": path, "commit": commit} for path, commit in viewed],
        },
    )


def test_since_viewed_says_which_viewed_files_changed_and_in_how_many_commits(
    client: TestClient, repo: Path
) -> None:
    viewed_at = git(repo, "rev-parse", "feature")
    commit(repo, "touch keep", **{"keep.py": "x = 3\n"})
    commit(repo, "touch keep again", **{"keep.py": "x = 3\ny = 1\n"})
    commit(repo, "elsewhere", **{"notes.txt": "hello\n"})
    head = git(repo, "rev-parse", "feature")

    response = since_viewed(
        client, head, ("keep.py", viewed_at), ("added.py", viewed_at)
    )

    by_path = {f["path"]: f for f in response.json()["files"]}
    assert by_path["keep.py"]["state"] == "changed"
    assert by_path["keep.py"]["commits"] == 2
    assert by_path["keep.py"]["viewed_commit"] == viewed_at
    assert (
        by_path["keep.py"]["file"]["added"],
        by_path["keep.py"]["file"]["deleted"],
    ) == (2, 1)
    assert by_path["added.py"] == {
        "path": "added.py",
        "viewed_commit": viewed_at,
        "acknowledged_commit": viewed_at,
        "state": "unchanged",
        "commits": 0,
        "file": None,
    }


def test_since_viewed_has_nothing_to_diff_when_the_viewed_commit_left_the_branch(
    client: TestClient, repo: Path
) -> None:
    git(repo, "switch", "-c", "abandoned")
    commit(repo, "rewritten away", **{"keep.py": "x = 9\n"})
    abandoned = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "feature")
    head = git(repo, "rev-parse", "feature")
    unknown = "0" * 40

    response = since_viewed(client, head, ("keep.py", abandoned), ("keep.py", unknown))

    assert [
        (f["viewed_commit"], f["state"], f["file"]) for f in response.json()["files"]
    ] == [
        (abandoned, "gone", None),
        (unknown, "gone", None),
    ]


def test_since_viewed_wants_commit_ids(client: TestClient, repo: Path) -> None:
    head = git(repo, "rev-parse", "feature")

    response = since_viewed(client, head, ("keep.py", "main"))

    assert response.status_code == 400


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_a_file_since_viewed_is_diffed_from_the_viewed_commit_not_the_base(
    client: TestClient, repo: Path
) -> None:
    viewed_at = git(repo, "rev-parse", "feature")
    commit(repo, "touch keep", **{"keep.py": "x = 3\n"})
    head = git(repo, "rev-parse", "feature")
    since = since_viewed(client, head, ("keep.py", viewed_at)).json()["files"][0][
        "file"
    ]

    response = client.get(
        "/api/review/file",
        params={
            "repo": repo_id(),
            "base": viewed_at,
            "head": head,
            "status": since["status"],
            "path": since["path"],
        },
    )

    body = response.json()
    assert (body["old_text"], body["new_text"]) == ("x = 2\n", "x = 3\n")


def test_since_viewed_leaves_out_what_the_branch_merged_in_from_its_base(
    client: TestClient, repo: Path
) -> None:
    viewed_at = git(repo, "rev-parse", "feature")
    git(repo, "switch", "main")
    commit(repo, "someone else", **{"theirs.py": "t\n"})
    git(repo, "switch", "feature")
    git(repo, "merge", "--no-edit", "main")
    commit(repo, "mine", **{"notes.txt": "hi\nmore\n"})
    head = git(repo, "rev-parse", "feature")

    response = since_viewed(
        client,
        head,
        ("keep.py", viewed_at),
        ("theirs.py", viewed_at),
        ("notes.txt", viewed_at),
    )

    by_path = {f["path"]: f for f in response.json()["files"]}
    assert by_path["keep.py"]["state"] == "unchanged"
    assert by_path["theirs.py"]["state"] == "unchanged"  # arrived with the merge
    notes = by_path["notes.txt"]
    assert (notes["state"], notes["commits"], notes["acknowledged_commit"]) == (
        "changed",
        1,
        viewed_at,
    )
    assert (notes["file"]["added"], notes["file"]["deleted"]) == (1, 0)
    assert notes["viewed_commit"] != viewed_at
    again = since_viewed(client, head, ("notes.txt", viewed_at)).json()["files"][0]
    assert again["viewed_commit"] == notes["viewed_commit"]


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_a_file_since_viewed_with_a_merge_is_diffed_from_the_viewed_commit_with_the_base_merged_in(
    client: TestClient, repo: Path
) -> None:
    viewed_at = git(repo, "rev-parse", "feature")
    git(repo, "switch", "main")
    commit(repo, "someone else", **{"theirs.py": "t\n"})
    git(repo, "switch", "feature")
    git(repo, "merge", "--no-edit", "main")
    commit(repo, "mine", **{"theirs.py": "t\nmine = 1\n"})
    head = git(repo, "rev-parse", "feature")
    since = since_viewed(client, head, ("theirs.py", viewed_at)).json()["files"][0]

    response = client.get(
        "/api/review/file",
        params={
            "repo": repo_id(),
            "base": since["viewed_commit"],
            "head": head,
            "status": since["file"]["status"],
            "path": "theirs.py",
        },
    )

    body = response.json()
    assert (body["old_text"], body["new_text"]) == ("t\n", "t\nmine = 1\n")


def test_since_viewed_keeps_a_file_the_merge_conflicted_in_as_it_was_viewed(
    client: TestClient, repo: Path
) -> None:
    viewed_at = git(repo, "rev-parse", "feature")
    git(repo, "switch", "main")
    commit(repo, "someone else", **{"keep.py": "x = 1\ny = 1\n", "theirs.py": "t\n"})
    git(repo, "switch", "feature")
    subprocess.run(
        ["git", "-C", str(repo), "merge", "--no-edit", "main"],
        check=False,
        capture_output=True,
    )
    commit(repo, "resolved", **{"keep.py": "x = 2\ny = 1\n"})
    head = git(repo, "rev-parse", "feature")

    response = since_viewed(
        client, head, ("keep.py", viewed_at), ("theirs.py", viewed_at)
    )

    by_path = {f["path"]: f for f in response.json()["files"]}
    assert by_path["keep.py"]["state"] == "changed"
    assert by_path["keep.py"]["viewed_commit"] != viewed_at
    assert by_path["theirs.py"]["state"] == "unchanged"


def test_hover_comes_from_the_language_server(client: TestClient, repo: Path) -> None:
    response = client.get(
        "/api/review/hover",
        params={
            "repo": repo_id(),
            "base": "main",
            "head": "feature",
            "side": "new",
            "path": "keep.py",
            "line": 0,
            "character": 3,
        },
    )

    # The server asked for its settings and was told the repo's own interpreter.
    assert response.json() == {"text": f"hover 0:3 {repo}/.venv/bin/python"}


def test_definition_is_relative_to_the_revisions_checkout(client: TestClient) -> None:
    response = client.get(
        "/api/review/definition",
        params={
            "repo": repo_id(),
            "base": "main",
            "head": "feature",
            "side": "old",
            "path": "keep.py",
            "line": 0,
            "character": 0,
        },
    )

    target = response.json()["target"]
    assert (target["path"], target["line"], target["character"]) == ("keep.py", 2, 4)


def test_a_path_outside_the_checkout_is_refused(client: TestClient) -> None:
    response = client.get(
        "/api/review/hover",
        params={
            "repo": repo_id(),
            "base": "main",
            "head": "feature",
            "side": "new",
            "path": "../../etc/passwd",
            "line": 0,
            "character": 0,
        },
    )

    assert response.status_code == 502


@pytest.mark.skipif(shutil.which("difft") is None, reason="difftastic is not installed")
def test_a_file_says_which_language_server_answers_for_it(client: TestClient) -> None:
    def language_server(path: str) -> str | None:
        response = client.get(
            "/api/review/file",
            params={
                "repo": repo_id(),
                "base": "main",
                "head": "feature",
                "status": "A",
                "path": path,
            },
        )
        return response.json()["language_server"]

    assert language_server("added.py") == "fake"
    assert language_server("notes.txt") is None


def test_a_file_no_server_handles_has_no_hover(client: TestClient) -> None:
    response = client.get(
        "/api/review/hover",
        params={
            "repo": repo_id(),
            "base": "main",
            "head": "feature",
            "side": "new",
            "path": "notes.txt",
            "line": 0,
            "character": 0,
        },
    )

    assert response.status_code == 502


def test_language_servers_default_to_python_without_a_review_section(
    tmp_path: Path,
) -> None:
    assert language_servers(tmp_path / "missing.yaml") == (PYTHON_SERVER,)
    config = tmp_path / "config.yaml"
    config.write_text("slack:\n  channel: C1\n")
    assert language_servers(config) == (PYTHON_SERVER,)


def test_the_config_file_lists_the_language_servers(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "review:\n"
        "  language_servers:\n"
        "    - language: typescript\n"
        "      extensions: [.ts, .tsx]\n"
        "      command: [typescript-language-server, --stdio]\n"
        "      settings:\n"
        "        typescript: {tsdk: '${repo}/node_modules/typescript/lib'}\n"
    )

    (server,) = language_servers(config)

    assert server.language == "typescript"
    assert server.handles("src/app.tsx") and not server.handles("src/app.py")
    assert server.command == ("typescript-language-server", "--stdio")
    assert server.setting("typescript.tsdk", repo=Path("/r")) == (
        "/r/node_modules/typescript/lib"
    )
    assert server.setting("python", repo=Path("/r")) is None


def test_the_file_cache_drops_the_least_recently_used_diff_past_its_size() -> None:
    cache = FileCache(max_bytes=10)
    first, second, third = (FileKey(1, "o", "n", "M", p, None) for p in "abc")
    cache.put(first, b"1234")
    cache.put(second, b"5678")
    assert cache.get(first) == b"1234"
    cache.put(third, b"9012")

    assert cache.get(second) is None
    assert cache.get(first) == b"1234"
    assert cache.get(third) == b"9012"

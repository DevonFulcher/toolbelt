"""The Review view's Viewed marks kept on the server, the rules that decide
which files are viewed (the same table the web's rules are tested against), and
each branch's review progress."""

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from conftest import git
from fastapi import FastAPI
from fastapi.testclient import TestClient

from toolbelt.diff_review.revisions import RevisionPair
from toolbelt.ui import api_models as api
from toolbelt.ui.review_viewed import (
    DEFAULT_BASE,
    MAX_MARKS,
    ProgressRequest,
    ReviewProgressFeed,
    ViewedMarks,
    ViewedStore,
    diff_base,
    progress_requests,
    review_finished,
    review_gap,
)
from toolbelt.ui.review_viewed_routes import review_viewed_router

CASES = json.loads(
    (Path(__file__).parent.parent / "web/src/logic/reviewViewedCases.json").read_text()
)


def changed(
    path: str = "src/a.py",
    *,
    status: str = "M",
    added: int = 3,
    deleted: int = 1,
    binary: bool = False,
    blob: str = "a:b",
) -> api.ReviewChangedFile:
    return api.ReviewChangedFile(
        status=status,  # type: ignore[arg-type]
        path=path,
        old_path=None,
        added=added,
        deleted=deleted,
        binary=binary,
        blob=blob,
    )


@pytest.mark.parametrize("case", CASES["is_viewed"], ids=lambda c: c["name"])
def test_is_viewed_follows_the_shared_table(case: dict) -> None:
    file = api.ReviewChangedFile.model_validate(case["file"])

    assert ViewedMarks(case["marks"]).is_viewed(file) is case["viewed"]


@pytest.mark.parametrize("case", CASES["set"], ids=lambda c: c["name"])
def test_the_mark_kept_follows_the_shared_table(case: dict) -> None:
    file = api.ReviewChangedFile.model_validate(case["file"])

    assert ViewedMarks.mark_for(file, viewed=case["viewed"]) == case["mark"]


def test_progress_counts_the_lines_of_the_files_not_viewed() -> None:
    files = [
        changed("a.py", added=10, deleted=2),
        changed("tests/a.py", added=50, deleted=5),
        changed("b.py", added=3, deleted=1),
        changed("__init__.py", status="A", added=0, deleted=0),
    ]

    progress = ViewedMarks({"b.py": "a:b"}).progress(files, "main")

    assert progress == api.ReviewProgress(
        base="main",
        files=4,
        viewed_files=3,
        added=10,
        deleted=2,
        total_lines=71,
        remaining_lines=12,
    )


class TestViewedStore:
    def test_marks_and_the_commit_they_were_made_at_are_kept_per_repo_and_branch(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.set(1, "feature", "a.py", "a:b", "c1")
        store.set(2, "feature", "a.py", "x:y", None)

        assert store.marks(1, "feature").marks == {"a.py": "a:b"}
        assert store.viewed_at(1, "feature") == {"a.py": "c1"}
        assert store.marks(2, "feature").marks == {"a.py": "x:y"}
        assert store.viewed_at(2, "feature") == {}

        store.set(1, "feature", "a.py", None, None)
        assert store.marks(1, "feature").marks == {}

    def test_a_mark_on_one_branch_is_not_a_mark_on_another(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.set(1, "branch-a", "a.py", "a:b", "c1")

        assert store.marks(1, "branch-b").marks == {}
        assert store.viewed_at(1, "branch-b") == {}
        assert not ViewedMarks(store.marks(1, "branch-b").marks).is_viewed(
            changed("a.py")
        )
        assert ViewedMarks(store.marks(1, "branch-a").marks).is_viewed(changed("a.py"))

    def test_the_oldest_marks_of_a_branch_go_first_past_the_limit(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.set(1, "other", "keep.py", "a:b", None)
        for index in range(MAX_MARKS + 2):
            store.set(1, "feature", f"f{index}.py", "a:b", None)
        store.set(1, "feature", "f2.py", "c:d", None)

        paths = set(store.marks(1, "feature").marks)
        assert len(paths) == MAX_MARKS
        assert "f0.py" not in paths
        assert "f1.py" not in paths
        assert "f2.py" in paths
        assert store.marks(1, "other").marks == {"keep.py": "a:b"}

    def test_a_branch_adopts_only_the_legacy_marks_made_at_its_own_blobs(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.import_marks(
            1,
            {
                "same.py": "a:b",
                "edited.py": "a:b",
                "tests/t.py": "unviewed:a:b",
                "absent.py": "a:b",
            },
            {"same.py": "c1", "edited.py": "c1", "tests/t.py": "c1"},
        )
        files = [
            changed("same.py", blob="a:b"),
            changed("edited.py", blob="a:c"),
            changed("tests/t.py", blob="a:b"),
        ]
        assert store.needs_adoption(1, "feature")

        store.adopt_legacy(1, "feature", files)

        assert store.marks(1, "feature").marks == {
            "same.py": "a:b",
            "tests/t.py": "unviewed:a:b",
        }
        assert store.viewed_at(1, "feature") == {"same.py": "c1", "tests/t.py": "c1"}
        assert not store.needs_adoption(1, "feature")
        assert store.needs_adoption(1, "other")
        assert not store.needs_adoption(2, "feature")

    def test_the_branchs_own_marks_win_over_legacy_ones_and_are_not_adopted_twice(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.import_marks(1, {"a.py": "a:b"}, {"a.py": "old"})
        store.set(1, "feature", "a.py", "a:b", "new")

        store.adopt_legacy(1, "feature", [changed("a.py")])
        store.set(1, "feature", "a.py", None, None)

        assert store.viewed_at(1, "feature") == {}
        store.import_marks(1, {"b.py": "a:b"}, {})
        assert not store.needs_adoption(1, "feature")

    def test_legacy_marks_of_the_old_per_repo_table_wait_for_the_branches(
        self, tmp_path: Path
    ) -> None:
        db = tmp_path / "v.db"
        conn = sqlite3.connect(db)
        conn.executescript(
            """
            CREATE TABLE review_viewed (
                id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id INTEGER NOT NULL,
                path TEXT NOT NULL, mark TEXT NOT NULL, commit_id TEXT,
                UNIQUE (repo_id, path));
            INSERT INTO review_viewed (repo_id, path, mark, commit_id)
                VALUES (1, 'a.py', 'a:b', 'c1');
            PRAGMA user_version = 1;
            """
        )
        conn.close()

        store = ViewedStore(db)

        assert store.marks(1, "feature").marks == {}
        store.adopt_legacy(1, "feature", [changed("a.py", blob="a:b")])
        assert store.marks(1, "feature").marks == {"a.py": "a:b"}
        assert store.viewed_at(1, "feature") == {"a.py": "c1"}


class TestRoutes:
    def client(self, tmp_path: Path, told: list[tuple[int, str]]) -> TestClient:
        app = FastAPI()
        app.include_router(
            review_viewed_router(
                open_store=lambda: ViewedStore(tmp_path / "v.db"),
                changed=lambda repo, head: told.append((repo, head)),
            )
        )
        return TestClient(app)

    def marks(self, client: TestClient, head: str) -> dict:
        return client.get(
            "/api/review/viewed", params={"repo": 4, "base": "main", "head": head}
        ).json()

    def test_ticking_a_file_keeps_its_mark_on_that_branch_only_and_says_so(
        self, tmp_path: Path
    ) -> None:
        told: list[tuple[int, str]] = []
        client = self.client(tmp_path, told)
        file = changed("tests/a.py").model_dump()

        done = client.put(
            "/api/review/viewed",
            json={"repo": 4, "head": "a", "file": file, "viewed": True, "commit": "c1"},
        )
        assert done.status_code == 204
        assert self.marks(client, "a") == {
            "marks": {"tests/a.py": "a:b"},
            "viewed_at": {"tests/a.py": "c1"},
        }
        assert self.marks(client, "b") == {"marks": {}, "viewed_at": {}}

        client.put(
            "/api/review/viewed",
            json={
                "repo": 4,
                "head": "a",
                "file": file,
                "viewed": False,
                "commit": None,
            },
        )
        assert self.marks(client, "a") == {
            "marks": {"tests/a.py": "unviewed:a:b"},
            "viewed_at": {},
        }
        assert told == [(4, "a"), (4, "a")]

    def test_approving_all_marks_the_unviewed_files_and_keeps_the_viewed_ones(
        self, tmp_path: Path
    ) -> None:
        told: list[tuple[int, str]] = []
        client = self.client(tmp_path, told)
        store = ViewedStore(tmp_path / "v.db")
        store.set(4, "a", "done.py", "a:b", "c0")
        store.set(4, "a", "edited.py", "a:old", "c0")
        store.set(4, "a", "tests/t.py", "unviewed:a:b", "c0")
        files = [
            changed("done.py"),
            changed("edited.py"),
            changed("new.py", blob="n:1"),
            changed("tests/t.py"),
        ]

        done = client.put(
            "/api/review/viewed/all",
            json={
                "repo": 4,
                "head": "a",
                "files": [f.model_dump() for f in files],
                "commit": "c1",
            },
        )

        assert done.status_code == 204
        assert self.marks(client, "a") == {
            "marks": {
                "done.py": "a:b",
                "edited.py": "a:b",
                "new.py": "n:1",
                "tests/t.py": "a:b",
            },
            "viewed_at": {
                "done.py": "c0",
                "edited.py": "c1",
                "new.py": "c1",
                "tests/t.py": "c1",
            },
        }
        assert told == [(4, "a")]

    def test_approving_all_stores_what_ticking_each_file_stores(
        self, tmp_path: Path
    ) -> None:
        files = [changed("a.py", blob="a:1"), changed("tests/t.py", blob="t:1")]
        single = self.client(tmp_path / "single", [])
        for file in files:
            single.put(
                "/api/review/viewed",
                json={
                    "repo": 4,
                    "head": "a",
                    "file": file.model_dump(),
                    "viewed": True,
                    "commit": "c1",
                },
            )
        bulk = self.client(tmp_path / "bulk", [])

        bulk.put(
            "/api/review/viewed/all",
            json={
                "repo": 4,
                "head": "a",
                "files": [f.model_dump() for f in files],
                "commit": "c1",
            },
        )

        assert self.marks(bulk, "a") == self.marks(single, "a")
        assert self.marks(bulk, "a")["viewed_at"] == {"a.py": "c1", "tests/t.py": "c1"}

    def test_a_browsers_old_marks_wait_for_the_branches_they_match(
        self, tmp_path: Path
    ) -> None:
        told: list[tuple[int, str]] = []
        client = self.client(tmp_path, told)

        client.post(
            "/api/review/viewed/import",
            json={"repo": 4, "marks": {"a.py": "a:b"}, "viewed_at": {"a.py": "c1"}},
        )

        store = ViewedStore(tmp_path / "v.db")
        assert store.marks(4, "a").marks == {}
        assert store.needs_adoption(4, "a")


class TestProgressFeed:
    def feed(self, repo: Path, tmp_path: Path, changed_calls: list[None]):
        return ReviewProgressFeed(
            repo_paths=lambda: {1: repo},
            open_store=lambda: ViewedStore(tmp_path / "v.db"),
            changed=lambda: changed_calls.append(None),
        )

    def test_a_branch_is_summarized_once_its_diff_is_worked_out(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "feature", cwd=repo)
        commit("a.py", "1\n2\n3\n")
        commit("b.py", "x\n")
        commit("test_a.py", "t\n")
        calls: list[None] = []
        feed = self.feed(repo, tmp_path, calls)
        request = ProgressRequest(repo_id=1, branch="feature", base="main")

        async def scenario() -> None:
            worker = asyncio.create_task(feed.run())
            await asyncio.sleep(0)
            assert feed.summaries([request]) == {}
            for _ in range(200):
                if calls:
                    break
                await asyncio.sleep(0.05)
            worker.cancel()

        asyncio.run(scenario())

        found = feed.summaries([request])[(1, "feature")]
        assert (found.files, found.total_lines, found.remaining_lines) == (3, 5, 4)
        assert found.viewed_files == 1

        # A mark changes the numbers at once, with no git work.
        a_py = next(
            f
            for f in RevisionPair(repo, "main", "feature").changed_files()
            if f.path == "a.py"
        )
        ViewedStore(tmp_path / "v.db").set(1, "feature", "a.py", a_py.blob, "c")
        again = feed.summaries([request])[(1, "feature")]
        assert (again.viewed_files, again.remaining_lines) == (2, 1)

    def test_a_file_viewed_on_one_branch_is_not_viewed_on_another_that_edits_it(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "branch-a", cwd=repo)
        commit("a.py", "1\n2\n")
        git("checkout", "-b", "branch-b", cwd=repo)
        commit("a.py", "1\n2\n3\n")
        calls: list[None] = []
        feed = self.feed(repo, tmp_path, calls)
        requests = [
            ProgressRequest(repo_id=1, branch="branch-a", base="main"),
            ProgressRequest(repo_id=1, branch="branch-b", base="main"),
        ]

        async def scenario() -> None:
            worker = asyncio.create_task(feed.run())
            await asyncio.sleep(0)
            feed.summaries(requests)
            for _ in range(200):
                if calls:
                    break
                await asyncio.sleep(0.05)
            worker.cancel()

        asyncio.run(scenario())
        a_blob = next(
            f.blob
            for f in RevisionPair(repo, "main", "branch-a").changed_files()
            if f.path == "a.py"
        )
        ViewedStore(tmp_path / "v.db").set(1, "branch-a", "a.py", a_blob, "c")

        found = feed.summaries(requests)

        assert found[(1, "branch-a")].viewed_files == 1
        assert found[(1, "branch-b")].viewed_files == 0
        assert found[(1, "branch-b")].remaining_lines == 3

    def test_a_branch_adopts_a_browsers_old_marks_that_match_its_files(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "branch-a", cwd=repo)
        commit("a.py", "1\n2\n")
        git("checkout", "-b", "branch-b", cwd=repo)
        commit("a.py", "1\n2\n3\n")
        a_blob = next(
            f.blob
            for f in RevisionPair(repo, "main", "branch-a").changed_files()
            if f.path == "a.py"
        )
        ViewedStore(tmp_path / "v.db").import_marks(1, {"a.py": a_blob}, {})
        calls: list[None] = []
        feed = self.feed(repo, tmp_path, calls)
        requests = [
            ProgressRequest(repo_id=1, branch="branch-a", base="main"),
            ProgressRequest(repo_id=1, branch="branch-b", base="main"),
        ]

        async def scenario() -> None:
            worker = asyncio.create_task(feed.run())
            await asyncio.sleep(0)
            feed.summaries(requests)
            for _ in range(200):
                if calls:
                    break
                await asyncio.sleep(0.05)
            worker.cancel()

        asyncio.run(scenario())
        found = feed.summaries(requests)

        assert found[(1, "branch-a")].viewed_files == 1
        assert found[(1, "branch-b")].viewed_files == 0

    def test_a_branch_whose_head_moved_is_worked_out_again(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "feature", cwd=repo)
        commit("a.py", "1\n")
        calls: list[None] = []
        feed = self.feed(repo, tmp_path, calls)
        request = ProgressRequest(repo_id=1, branch="feature", base="main")

        async def scenario() -> None:
            worker = asyncio.create_task(feed.run())
            await asyncio.sleep(0)
            feed.summaries([request])
            for _ in range(200):
                if calls:
                    break
                await asyncio.sleep(0.05)
            calls.clear()
            assert feed.summaries([request])[(1, "feature")].total_lines == 1
            commit("c.py", "1\n2\n")
            # The old numbers show until the new head's are worked out.
            stale = feed.summaries([request])[(1, "feature")]
            assert stale.total_lines == 1
            for _ in range(200):
                if calls:
                    break
                await asyncio.sleep(0.05)
            worker.cancel()

        asyncio.run(scenario())

        assert feed.summaries([request])[(1, "feature")].total_lines == 3

    def test_an_origin_trunk_is_the_remote_branch_not_the_stale_local_one(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "feature", cwd=repo)
        commit("a.py", "1\n")
        git("checkout", "main", cwd=repo)
        commit("on_main.py", "1\n2\n3\n")
        git("update-ref", "refs/remotes/origin/main", "main", cwd=repo)
        git("reset", "--hard", "HEAD~1", cwd=repo)
        git("checkout", "feature", cwd=repo)
        git("merge", "--no-edit", "origin/main", cwd=repo)
        feed = self.feed(repo, tmp_path, [])

        stale = feed.progress_now(ProgressRequest(1, "feature", "main"))
        fresh = feed.progress_now(ProgressRequest(1, "feature", "origin/main"))

        assert stale is not None and fresh is not None
        assert (stale.files, fresh.files) == (2, 1)

    def test_an_origin_trunk_git_has_no_remote_branch_of_is_the_local_one(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "feature", cwd=repo)
        commit("a.py", "1\n")
        feed = self.feed(repo, tmp_path, [])

        found = feed.progress_now(ProgressRequest(1, "feature", "origin/main"))

        assert found is not None and found.files == 1

    def test_a_base_or_branch_git_does_not_have_has_no_summary(
        self, repo: Path, tmp_path: Path
    ) -> None:
        feed = self.feed(repo, tmp_path, [])

        assert feed.summaries([ProgressRequest(1, "nope", DEFAULT_BASE)]) == {}

    def test_progress_now_reads_the_current_tips_and_marks_without_the_worker(
        self, repo: Path, commit, tmp_path: Path
    ) -> None:
        git("checkout", "-b", "feature", cwd=repo)
        commit("a.py", "1\n")
        feed = self.feed(repo, tmp_path, [])
        request = ProgressRequest(repo_id=1, branch="feature", base="main")

        first = feed.progress_now(request)
        commit("b.py", "1\n2\n")
        second = feed.progress_now(request)

        assert first is not None and second is not None
        assert (first.files, first.remaining_lines) == (1, 1)
        assert (second.files, second.remaining_lines) == (2, 3)
        assert feed.progress_now(ProgressRequest(1, "nope", DEFAULT_BASE)) is None


def test_a_branch_is_diffed_against_its_parent_or_else_origins_trunk() -> None:
    parents = {"a": "main", "b": "a", "c": "origin/main", "d": "master"}

    assert diff_base(parents, "a") == "origin/main"
    assert diff_base(parents, "b") == "a"
    assert diff_base(parents, "c") == "origin/main"
    assert diff_base(parents, "d") == "origin/master"
    assert diff_base(parents, "unknown") == DEFAULT_BASE


def test_progress_requests_carry_the_trunk_as_origins() -> None:
    requests = progress_requests(
        [(1, "a"), (1, "b")], {1: {"a": "main", "b": "a"}}, lambda *_: None
    )

    assert [(r.branch, r.base) for r in requests] == [
        ("a", "origin/main"),
        ("b", "a"),
    ]


def progress(**over) -> api.ReviewProgress:
    base = {
        "base": "main",
        "files": 3,
        "viewed_files": 3,
        "added": 0,
        "deleted": 0,
        "total_lines": 9,
        "remaining_lines": 0,
    }
    return api.ReviewProgress(**(base | over))


def test_a_review_is_finished_when_every_file_is_viewed_and_an_empty_diff_is() -> None:
    assert review_finished(progress())
    assert review_finished(progress(files=0, viewed_files=0, total_lines=0))
    assert not review_finished(progress(viewed_files=2, added=2, remaining_lines=2))
    # A binary file has no lines to count but is still not viewed.
    assert not review_finished(progress(viewed_files=2))


def test_the_gap_says_what_is_left_or_that_nothing_could_be_worked_out() -> None:
    assert review_gap(progress()) is None
    assert review_gap(
        progress(viewed_files=2, added=2, deleted=1, remaining_lines=3)
    ) == (
        "The review is not finished: 1 file (3 lines) not acknowledged yet. "
        "Acknowledge every file in the Review tab first."
    )
    assert "could not be worked out" in (review_gap(None) or "")

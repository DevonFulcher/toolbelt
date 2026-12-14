"""The Review view's Viewed marks kept on the server, the rules that decide
which files are viewed (the same table the web's rules are tested against), and
each branch's review progress."""

import asyncio
import json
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
    def test_marks_and_the_commit_they_were_made_at_are_kept_per_repo(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.set(1, "a.py", "a:b", "c1")
        store.set(2, "a.py", "x:y", None)

        assert store.marks(1).marks == {"a.py": "a:b"}
        assert store.viewed_at(1) == {"a.py": "c1"}
        assert store.marks(2).marks == {"a.py": "x:y"}
        assert store.viewed_at(2) == {}

        store.set(1, "a.py", None, None)
        assert store.marks(1).marks == {}

    def test_the_oldest_marks_go_first_past_the_limit(self, tmp_path: Path) -> None:
        store = ViewedStore(tmp_path / "v.db")
        for index in range(MAX_MARKS + 2):
            store.set(1, f"f{index}.py", "a:b", None)
        store.set(1, "f2.py", "c:d", None)

        paths = set(store.marks(1).marks)
        assert len(paths) == MAX_MARKS
        assert "f0.py" not in paths
        assert "f1.py" not in paths
        assert "f2.py" in paths

    def test_imported_marks_do_not_replace_the_servers_own(
        self, tmp_path: Path
    ) -> None:
        store = ViewedStore(tmp_path / "v.db")
        store.set(1, "a.py", "new:new", "c2")

        store.import_marks(
            1, {"a.py": "old:old", "b.py": "b:b"}, {"a.py": "c1", "b.py": "c1"}
        )

        assert store.marks(1).marks == {"a.py": "new:new", "b.py": "b:b"}
        assert store.viewed_at(1) == {"a.py": "c2", "b.py": "c1"}


class TestRoutes:
    def client(self, tmp_path: Path, told: list[int]) -> TestClient:
        app = FastAPI()
        app.include_router(
            review_viewed_router(
                open_store=lambda: ViewedStore(tmp_path / "v.db"), changed=told.append
            )
        )
        return TestClient(app)

    def test_ticking_a_file_keeps_its_mark_and_says_so(self, tmp_path: Path) -> None:
        told: list[int] = []
        client = self.client(tmp_path, told)
        file = changed("tests/a.py").model_dump()

        done = client.put(
            "/api/review/viewed",
            json={"repo": 4, "file": file, "viewed": True, "commit": "c1"},
        )
        assert done.status_code == 204
        assert client.get("/api/review/viewed", params={"repo": 4}).json() == {
            "marks": {"tests/a.py": "a:b"},
            "viewed_at": {"tests/a.py": "c1"},
        }

        client.put(
            "/api/review/viewed",
            json={"repo": 4, "file": file, "viewed": False, "commit": None},
        )
        assert client.get("/api/review/viewed", params={"repo": 4}).json() == {
            "marks": {"tests/a.py": "unviewed:a:b"},
            "viewed_at": {},
        }
        assert told == [4, 4]

    def test_a_browsers_old_marks_are_taken_in_once(self, tmp_path: Path) -> None:
        told: list[int] = []
        client = self.client(tmp_path, told)

        client.post(
            "/api/review/viewed/import",
            json={"repo": 4, "marks": {"a.py": "a:b"}, "viewed_at": {"a.py": "c1"}},
        )

        assert client.get("/api/review/viewed", params={"repo": 4}).json() == {
            "marks": {"a.py": "a:b"},
            "viewed_at": {"a.py": "c1"},
        }
        assert told == [4]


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
        ViewedStore(tmp_path / "v.db").set(1, "a.py", a_py.blob, "c")
        again = feed.summaries([request])[(1, "feature")]
        assert (again.viewed_files, again.remaining_lines) == (2, 1)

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

    def test_a_base_or_branch_git_does_not_have_has_no_summary(
        self, repo: Path, tmp_path: Path
    ) -> None:
        feed = self.feed(repo, tmp_path, [])

        assert feed.summaries([ProgressRequest(1, "nope", DEFAULT_BASE)]) == {}

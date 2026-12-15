"""The files marked Viewed in the Review view, kept on the server, and each
branch's review progress worked out from them.

A mark is for a file's contents (its ``blob`` id): the file's diff changing
clears the mark, an unrelated commit or a rebase keeps it. Marks are per repo,
head branch and path, in ``review_viewed.db`` in toolbelt's state dir, so a
file viewed on one branch is not viewed on another, and the Branches tab can
say how much of every branch is viewed without opening its Review page.

Marks that were kept per repo (before they were per branch, and those a browser
uploads from its local storage) wait in ``review_viewed_legacy``. A branch
adopts the ones whose blob is the blob of its own file the first time its marks
are read (``ViewedStore.adopt_legacy``); the rest never apply to it.

The rules (``ViewedMarks``) are the ones ``web/src/logic/reviewViewed.ts``
applies to the page's own copy of the marks while a click is on its way to the
server; ``web/src/logic/reviewViewedCases.json`` is the table of cases both
implementations are tested against, so they cannot drift apart.

Schema versioning is ``PRAGMA user_version`` plus the ordered ``_MIGRATIONS``
list, as in ``review_comments``.
"""

import asyncio
import logging
import re
import sqlite3
import subprocess
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from toolbelt import logged_process
from toolbelt.diff_review.revisions import RevisionError, RevisionPair
from toolbelt.git.stack.store import state_dir
from toolbelt.ui import api_models as api

_log = logging.getLogger(__name__)

REVIEW_VIEWED_DB_FILENAME = "review_viewed.db"
_BUSY_TIMEOUT_MS = 30_000
#: The oldest marks of a repo go first past this many.
MAX_MARKS = 3000
#: How many branches' changed files are kept.
_MAX_CACHED_PAIRS = 512
#: How many branches' changed files are worked out at once.
_CONCURRENT_DIFFS = 3

#: The default base of a branch with no parent (as the Review link uses).
DEFAULT_BASE = "origin/main"

_UNVIEWED_PREFIX = "unviewed:"
_TEST_PATH = re.compile(r"(^|[^a-z0-9])tests?([^a-z0-9]|$)", re.IGNORECASE)

_MIGRATIONS: list[tuple[str, ...]] = [
    (
        """
        CREATE TABLE review_viewed (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            mark TEXT NOT NULL,
            commit_id TEXT,
            UNIQUE (repo_id, path)
        )
        """,
    ),
    # Marks were per repo; they are per branch now. The old rows wait as
    # ``review_viewed_legacy`` for the branches whose files they match.
    (
        "ALTER TABLE review_viewed RENAME TO review_viewed_legacy",
        """
        CREATE TABLE review_viewed (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id INTEGER NOT NULL,
            head TEXT NOT NULL,
            path TEXT NOT NULL,
            mark TEXT NOT NULL,
            commit_id TEXT,
            UNIQUE (repo_id, head, path)
        )
        """,
        "CREATE TABLE review_viewed_adopted (repo_id INTEGER NOT NULL, head TEXT NOT NULL, PRIMARY KEY (repo_id, head))",
    ),
]


def default_review_viewed_path() -> Path:
    return state_dir() / REVIEW_VIEWED_DB_FILENAME


@dataclass(frozen=True)
class ViewedMarks:
    """The blob id each viewed path was marked at (or ``unviewed:<blob>`` for
    a test or deleted file the reviewer un-viewed)."""

    marks: Mapping[str, str]

    @staticmethod
    def is_test_path(path: str) -> bool:
        """``test`` or ``tests`` is a word of the name or of a directory
        (``tests/``, ``test_x.py``, ``x.test.ts``, ``x_test.go``)."""
        return _TEST_PATH.search(path) is not None

    @classmethod
    def starts_viewed(
        cls, *, path: str, status: str, added: int, deleted: int, binary: bool
    ) -> bool:
        """A test file, a deleted one, or an empty one (no lines added or
        removed, not binary): nothing new to read in it."""
        return (
            cls.is_test_path(path)
            or status == "D"
            or (added == 0 and deleted == 0 and not binary)
        )

    @staticmethod
    def is_unviewed_mark(mark: str) -> bool:
        return mark.startswith(_UNVIEWED_PREFIX)

    @classmethod
    def mark_for(cls, file: api.ReviewChangedFile, *, viewed: bool) -> str | None:
        """The mark to keep after the reviewer ticks or unticks a file
        (``None``: keep none, the file is not viewed on its own)."""
        if viewed:
            return file.blob
        if cls.file_starts_viewed(file):
            return f"{_UNVIEWED_PREFIX}{file.blob}"
        return None

    @classmethod
    def file_starts_viewed(cls, file: api.ReviewChangedFile) -> bool:
        return cls.starts_viewed(
            path=file.path,
            status=file.status,
            added=file.added,
            deleted=file.deleted,
            binary=file.binary,
        )

    def is_viewed(self, file: api.ReviewChangedFile) -> bool:
        """Viewed at the file's current contents, or a test or deleted file
        nobody has marked (a mark of older contents, or an un-view, makes it
        not viewed)."""
        mark = self.marks.get(file.path)
        if mark is None:
            return self.file_starts_viewed(file)
        return mark == file.blob

    def progress(
        self, files: Sequence[api.ReviewChangedFile], base: str
    ) -> api.ReviewProgress:
        """The lines of the files not yet viewed, and of all of them."""
        added = deleted = total = viewed_files = 0
        for file in files:
            total += file.added + file.deleted
            if self.is_viewed(file):
                viewed_files += 1
                continue
            added += file.added
            deleted += file.deleted
        return api.ReviewProgress(
            base=base,
            files=len(files),
            viewed_files=viewed_files,
            added=added,
            deleted=deleted,
            total_lines=total,
            remaining_lines=added + deleted,
        )


class ViewedStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: autocommit, transactions are explicit.
        self._conn = sqlite3.connect(
            db_path, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def close(self) -> None:
        self._conn.close()

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for index in range(version, len(_MIGRATIONS)):
            self._conn.execute("BEGIN IMMEDIATE")
            for statement in _MIGRATIONS[index]:
                self._conn.execute(statement)
            self._conn.execute(f"PRAGMA user_version = {index + 1}")
            self._conn.execute("COMMIT")

    def marks(self, repo_id: int, head: str) -> ViewedMarks:
        rows = self._conn.execute(
            "SELECT path, mark FROM review_viewed WHERE repo_id = ? AND head = ?",
            (repo_id, head),
        ).fetchall()
        return ViewedMarks({row["path"]: row["mark"] for row in rows})

    def viewed_at(self, repo_id: int, head: str) -> dict[str, str]:
        """The branch head commit each viewed path was marked at."""
        rows = self._conn.execute(
            "SELECT path, commit_id FROM review_viewed"
            " WHERE repo_id = ? AND head = ? AND commit_id IS NOT NULL",
            (repo_id, head),
        ).fetchall()
        return {row["path"]: row["commit_id"] for row in rows}

    def set(
        self,
        repo_id: int,
        head: str,
        path: str,
        mark: str | None,
        commit_id: str | None,
    ) -> None:
        """Replace the path's mark on the branch (``None``: drop it). A
        re-marked file counts as the newest."""
        self._conn.execute("BEGIN IMMEDIATE")
        self._conn.execute(
            "DELETE FROM review_viewed WHERE repo_id = ? AND head = ? AND path = ?",
            (repo_id, head, path),
        )
        if mark is not None:
            self._conn.execute(
                "INSERT INTO review_viewed (repo_id, head, path, mark, commit_id)"
                " VALUES (?, ?, ?, ?, ?)",
                (repo_id, head, path, mark, commit_id),
            )
        self._trim(repo_id, head)
        self._conn.execute("COMMIT")

    def set_unviewed_files(
        self,
        repo_id: int,
        head: str,
        files: Sequence[api.ReviewChangedFile],
        commit_id: str,
    ) -> None:
        """Mark each file as viewed at its current blob and ``commit_id``
        (what ticking it records), in one transaction. A file already marked
        at its current blob keeps its mark and the commit it was viewed at."""
        self._conn.execute("BEGIN IMMEDIATE")
        rows = self._conn.execute(
            "SELECT path, mark FROM review_viewed WHERE repo_id = ? AND head = ?",
            (repo_id, head),
        ).fetchall()
        current = {row["path"]: row["mark"] for row in rows}
        for file in files:
            if current.get(file.path) == file.blob:
                continue
            self._conn.execute(
                "DELETE FROM review_viewed WHERE repo_id = ? AND head = ? AND path = ?",
                (repo_id, head, file.path),
            )
            self._conn.execute(
                "INSERT INTO review_viewed (repo_id, head, path, mark, commit_id)"
                " VALUES (?, ?, ?, ?, ?)",
                (repo_id, head, file.path, file.blob, commit_id),
            )
        self._trim(repo_id, head)
        self._conn.execute("COMMIT")

    def import_marks(
        self, repo_id: int, marks: Mapping[str, str], viewed_at: Mapping[str, str]
    ) -> None:
        """Keep the marks a browser had before they lived here, for the paths
        the legacy marks have none of yet. They apply to a branch only where
        its file has the blob they were made at (``adopt_legacy``)."""
        self._conn.execute("BEGIN IMMEDIATE")
        for path, mark in marks.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO review_viewed_legacy"
                " (repo_id, path, mark, commit_id) VALUES (?, ?, ?, ?)",
                (repo_id, path, mark, viewed_at.get(path)),
            )
        self._conn.execute("COMMIT")

    def needs_adoption(self, repo_id: int, head: str) -> bool:
        """Whether the branch has not looked at the legacy marks yet (and
        there are some for its repo)."""
        row = self._conn.execute(
            "SELECT 1 FROM review_viewed_adopted WHERE repo_id = ? AND head = ?",
            (repo_id, head),
        ).fetchone()
        if row is not None:
            return False
        return (
            self._conn.execute(
                "SELECT 1 FROM review_viewed_legacy WHERE repo_id = ? LIMIT 1",
                (repo_id,),
            ).fetchone()
            is not None
        )

    def adopt_legacy(
        self, repo_id: int, head: str, files: Sequence[api.ReviewChangedFile]
    ) -> None:
        """Give the branch the legacy marks of its files that were made at the
        file's current blob (a Viewed or an un-viewed mark): a mark of other
        contents was made on some other branch's version of the file and says
        nothing about this one. Done once per branch; the branch's own marks
        win."""
        self._conn.execute("BEGIN IMMEDIATE")
        for file in files:
            self._conn.execute(
                "INSERT OR IGNORE INTO review_viewed"
                " (repo_id, head, path, mark, commit_id)"
                " SELECT repo_id, ?, path, mark, commit_id FROM review_viewed_legacy"
                " WHERE repo_id = ? AND path = ? AND mark IN (?, ?)",
                (head, repo_id, file.path, file.blob, f"{_UNVIEWED_PREFIX}{file.blob}"),
            )
        self._conn.execute(
            "INSERT OR IGNORE INTO review_viewed_adopted (repo_id, head) VALUES (?, ?)",
            (repo_id, head),
        )
        self._trim(repo_id, head)
        self._conn.execute("COMMIT")

    def _trim(self, repo_id: int, head: str) -> None:
        self._conn.execute(
            "DELETE FROM review_viewed WHERE repo_id = ? AND head = ? AND id NOT IN"
            " (SELECT id FROM review_viewed WHERE repo_id = ? AND head = ?"
            " ORDER BY id DESC LIMIT ?)",
            (repo_id, head, repo_id, head, MAX_MARKS),
        )


def diff_base(parents: Mapping[str, str], name: str) -> str:
    """What the branch ``name`` is diffed against: its parent when that is a
    tracked branch, else the trunk as ``origin/<trunk>`` (the local trunk is
    often stale: nothing advances it), ``DEFAULT_BASE`` for a branch with no
    parent."""
    parent = parents.get(name)
    if parent is None:
        return DEFAULT_BASE
    if parent in parents or parent.startswith("origin/"):
        return parent
    return f"origin/{parent}"


@dataclass(frozen=True)
class ProgressRequest:
    """A branch to summarize, against its parent (or ``DEFAULT_BASE``)."""

    repo_id: int
    branch: str
    base: str


type PairKey = tuple[int, str, str]


def progress_requests(
    branches: Iterable[tuple[int, str]],
    parents: Mapping[int, Mapping[str, str]],
    pr_state: Callable[[int, str], str | None],
) -> list[ProgressRequest]:
    """The branches to summarize, each against its parent (or ``DEFAULT_BASE``).
    ``pr_state(repo_id, branch)``: the state of its PR's last lookup (``None``:
    no PR is known); a branch whose PR has landed or closed has nothing left to
    review and is left out."""
    return [
        ProgressRequest(
            repo_id=repo_id,
            branch=name,
            base=diff_base(parents[repo_id], name),
        )
        for repo_id, name in branches
        if pr_state(repo_id, name) in (None, "OPEN")
    ]


def review_finished(progress: api.ReviewProgress) -> bool:
    """Every file of the diff is viewed (an empty diff is). Opening or
    publishing a branch's PR waits for this."""
    return progress.viewed_files == progress.files and progress.remaining_lines == 0


def review_gap(progress: api.ReviewProgress | None) -> str | None:
    """Why the review is not finished, as it is shown to the user (``None``:
    it is). ``progress`` is ``None`` when the diff could not be worked out."""
    if progress is None:
        return (
            "The review progress of this branch could not be worked out: open "
            "it in the Review tab."
        )
    if review_finished(progress):
        return None
    left = progress.files - progress.viewed_files
    return (
        f"The review is not finished: {left} {'file' if left == 1 else 'files'} "
        f"({progress.remaining_lines} lines) not acknowledged yet. "
        "Acknowledge every file in the Review tab first."
    )


class ReviewProgressFeed:
    """Each branch's review progress: its diff against its base (the files
    ``changed_files`` lists, kept by the two tips' commit ids, so only a branch
    whose head or base moved is worked out again) and the repo's marks (read
    at each summary, a few rows). A branch whose files are not worked out yet
    is queued and ``run`` fills them in the background, then calls
    ``changed``; until then it has no summary (or the one for its previous
    tips)."""

    def __init__(
        self,
        *,
        repo_paths: Callable[[], dict[int, Path]],
        open_store: Callable[[], ViewedStore],
        changed: Callable[[], None],
    ) -> None:
        self._repo_paths = repo_paths
        self._open_store = open_store
        self._changed = changed
        self._lock = threading.Lock()
        self._files: OrderedDict[PairKey, tuple[api.ReviewChangedFile, ...]] = (
            OrderedDict()
        )
        #: The pair each branch was last summarized at, to keep showing it
        #: while the new one is worked out.
        self._latest: dict[tuple[int, str], PairKey] = {}
        self._wanted: dict[PairKey, Path] = {}
        self._failed: set[PairKey] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()

    def summaries(
        self, requests: Sequence[ProgressRequest]
    ) -> dict[tuple[int, str], api.ReviewProgress]:
        """The progress of each requested branch that has a diff worked out.
        Called from any thread."""
        paths = self._repo_paths()
        by_repo: dict[int, list[ProgressRequest]] = {}
        for request in requests:
            if request.repo_id in paths:
                by_repo.setdefault(request.repo_id, []).append(request)
        store = self._open_store()
        try:
            return self._summaries(store, paths, by_repo)
        finally:
            store.close()

    def _summaries(
        self,
        store: ViewedStore,
        paths: Mapping[int, Path],
        by_repo: Mapping[int, Sequence[ProgressRequest]],
    ) -> dict[tuple[int, str], api.ReviewProgress]:
        found: dict[tuple[int, str], api.ReviewProgress] = {}
        queued = False
        for repo_id, repo_requests in by_repo.items():
            tips = _tips(paths[repo_id], repo_requests)
            for request in repo_requests:
                base_tip = tips.get(request.base)
                head_tip = tips.get(request.branch)
                key = (request.repo_id, request.branch)
                with self._lock:
                    if base_tip is not None and head_tip is not None:
                        pair = (repo_id, base_tip, head_tip)
                        if pair not in self._files and pair not in self._failed:
                            if pair not in self._wanted:
                                queued = True
                            self._wanted.setdefault(pair, paths[repo_id])
                        if pair in self._files:
                            self._latest[key] = pair
                            self._files.move_to_end(pair)
                    shown = self._latest.get(key)
                    files = self._files.get(shown) if shown is not None else None
                if files is not None:
                    if store.needs_adoption(repo_id, request.branch):
                        store.adopt_legacy(repo_id, request.branch, files)
                    found[key] = store.marks(repo_id, request.branch).progress(
                        files, request.base
                    )
        if queued:
            self._wake_worker()
        return found

    def progress_now(self, request: ProgressRequest) -> api.ReviewProgress | None:
        """The branch's progress at its current tips, worked out now if need
        be (the gate before a PR is opened or published must not read a
        summary of older tips). ``None``: it cannot be worked out. Runs git, so
        not on the event loop."""
        repo = self._repo_paths().get(request.repo_id)
        if repo is None:
            return None
        tips = _tips(repo, [request])
        base_tip, head_tip = tips.get(request.base), tips.get(request.branch)
        if base_tip is None or head_tip is None:
            return None
        pair = (request.repo_id, base_tip, head_tip)
        with self._lock:
            files = self._files.get(pair)
        if files is None:
            self._compute(pair, repo)
            with self._lock:
                files = self._files.get(pair)
            if files is None:
                return None
        store = self._open_store()
        try:
            if store.needs_adoption(request.repo_id, request.branch):
                store.adopt_legacy(request.repo_id, request.branch, files)
            marks = store.marks(request.repo_id, request.branch)
        finally:
            store.close()
        return marks.progress(files, request.base)

    def _wake_worker(self) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._wake.set)

    def _compute(self, pair: PairKey, repo: Path) -> None:
        _, base_tip, head_tip = pair
        try:
            files = tuple(RevisionPair(repo, base_tip, head_tip).changed_files())
        except RevisionError as error:
            _log.warning("review progress %s: %s", pair, error)
            with self._lock:
                self._wanted.pop(pair, None)
                self._failed.add(pair)
            return
        with self._lock:
            self._wanted.pop(pair, None)
            self._files[pair] = files
            while len(self._files) > _MAX_CACHED_PAIRS:
                self._files.popitem(last=False)

    async def run(self) -> None:
        """Works the queue out as branches are queued, until shutdown."""
        self._loop = asyncio.get_running_loop()
        slots = asyncio.Semaphore(_CONCURRENT_DIFFS)

        async def one(pair: PairKey, repo: Path) -> None:
            async with slots:
                await asyncio.to_thread(self._compute, pair, repo)

        while True:
            await self._wake.wait()
            self._wake.clear()
            with self._lock:
                batch = list(self._wanted.items())
            if not batch:
                continue
            await asyncio.gather(*(one(pair, repo) for pair, repo in batch))
            self._changed()


def _tips(repo: Path, requests: Sequence[ProgressRequest]) -> dict[str, str]:
    """The commit id of each requested branch and base of ``repo``: a local
    branch, else the branch of that name on ``origin``. One git call."""
    names = {name for r in requests for name in (r.branch, r.base)}
    patterns = ["refs/heads"] + [
        f"refs/remotes/origin/{name.removeprefix('origin/')}" for name in names
    ]
    try:
        out = logged_process.run(
            [
                "git",
                "-C",
                str(repo),
                "for-each-ref",
                "--format=%(refname) %(objectname)",
                *patterns,
            ],
            capture_output=True,
            check=True,
        ).stdout.decode()
    except subprocess.CalledProcessError as error:
        _log.warning("review progress: %s", error.stderr.decode(errors="replace"))
        return {}
    refs = dict(line.split(" ", 1) for line in out.splitlines() if line)
    tips: dict[str, str] = {}
    for name in names:
        short = name.removeprefix("origin/")
        local = refs.get(f"refs/heads/{short}")
        remote = refs.get(f"refs/remotes/origin/{short}")
        # ``origin/<name>`` is the remote branch; the local one only stands in
        # for it when git has no remote branch of that name.
        tip = remote or local if name.startswith("origin/") else local or remote
        if tip is not None:
            tips[name] = tip
    return tips

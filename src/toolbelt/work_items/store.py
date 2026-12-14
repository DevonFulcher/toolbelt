"""SQLite persistence for work items (``work.db`` in toolbelt's state dir).

Schema versioning is ``PRAGMA user_version`` plus the ordered ``_MIGRATIONS``
list, as in ``git/stack/store.py``: migration ``i`` takes the database from
version ``i`` to ``i + 1``; to change the schema, append one. Connections use
WAL and a busy timeout, and every change runs in a ``BEGIN IMMEDIATE``
transaction, because several agents write at once.

Only ``blocks`` dependencies affect readiness. Whether an item is claimed is
not stored: a live claim file names it (``task_claims``).
"""

import contextlib
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

from toolbelt.git.stack.store import state_dir
from toolbelt.work_items.model import (
    DEFAULT_PRIORITY,
    DEPENDENCY_KINDS,
    Dependency,
    DependencyKind,
    ItemUpdate,
    WorkComment,
    WorkItemError,
    WorkItemRecord,
    WorkPark,
    format_id,
    parse_id,
)

WORK_DB_FILENAME = "work.db"
_BUSY_TIMEOUT_MS = 30_000

_MIGRATIONS: list[tuple[str, ...]] = [
    (
        """
        CREATE TABLE work_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed')),
            priority INTEGER NOT NULL DEFAULT 2
                CHECK (priority BETWEEN 0 AND 4),
            kind TEXT NOT NULL DEFAULT 'task'
                CHECK (kind IN ('task', 'bug', 'feature', 'chore', 'epic')),
            parent_id INTEGER REFERENCES work_item (id),
            external_ref TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            closed_at TEXT,
            close_reason TEXT,
            created_by TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE work_dependency (
            item_id INTEGER NOT NULL REFERENCES work_item (id),
            depends_on_id INTEGER NOT NULL REFERENCES work_item (id),
            kind TEXT NOT NULL
                CHECK (kind IN ('blocks', 'discovered_from', 'related')),
            created_at TEXT NOT NULL,
            PRIMARY KEY (item_id, depends_on_id),
            CHECK (item_id <> depends_on_id)
        )
        """,
        """
        CREATE TABLE work_comment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL REFERENCES work_item (id),
            author TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX work_comment_item ON work_comment (item_id)",
        "CREATE INDEX work_dependency_depends_on ON work_dependency (depends_on_id)",
    ),
    # Work items no longer have a kind, an external reference or notes. A
    # column's own CHECK does not block DROP COLUMN, so no table rebuild is
    # needed.
    (
        "ALTER TABLE work_item DROP COLUMN kind",
        "ALTER TABLE work_item DROP COLUMN external_ref",
        "ALTER TABLE work_item DROP COLUMN notes",
    ),
    # An item set aside until a time (``tt work park``). A row is one park;
    # ``ended_at`` is set by ``tt work unpark`` or by parking again. A park whose
    # ``until_at`` has passed is over without a write.
    (
        """
        CREATE TABLE work_park (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL REFERENCES work_item (id),
            until_at TEXT NOT NULL,
            note TEXT NOT NULL,
            created_at TEXT NOT NULL,
            ended_at TEXT
        )
        """,
        "CREATE INDEX work_park_item ON work_park (item_id)",
    ),
]


def default_work_db_path() -> Path:
    return state_dir() / WORK_DB_FILENAME


def _utc_now() -> datetime:
    return datetime.now(UTC)


class WorkStore:
    def __init__(
        self, db_path: Path, *, now: Callable[[], datetime] = _utc_now
    ) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        # isolation_level=None: autocommit, transactions are explicit.
        self._conn = sqlite3.connect(
            db_path, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def close(self) -> None:
        self._conn.close()

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def data_version(self) -> int:
        """Changes whenever another connection commits, so a long-lived store
        can tell that something was written."""
        return self._conn.execute("PRAGMA data_version").fetchone()["data_version"]

    def _schema_version(self) -> int:
        return self._conn.execute("PRAGMA user_version").fetchone()["user_version"]

    def _migrate(self) -> None:
        if self._schema_version() == len(_MIGRATIONS):
            return
        with self._write() as conn:
            # Re-read inside the write lock: another process may have migrated.
            for index in range(self._schema_version(), len(_MIGRATIONS)):
                for statement in _MIGRATIONS[index]:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {index + 1}")

    def _timestamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    # -- reading ---------------------------------------------------------------

    def items(self) -> list[WorkItemRecord]:
        """Every item, open and closed, in id order."""
        conn = self._conn
        rows = conn.execute("SELECT * FROM work_item ORDER BY id").fetchall()
        status = {row["id"]: row["status"] for row in rows}
        depends_on: dict[int, list[Dependency]] = {}
        blocks: dict[int, list[Dependency]] = {}
        open_blockers: dict[int, int] = {}
        for edge in conn.execute(
            "SELECT item_id, depends_on_id, kind FROM work_dependency "
            "ORDER BY depends_on_id, item_id"
        ):
            depends_on.setdefault(edge["item_id"], []).append(
                Dependency(format_id(edge["depends_on_id"]), edge["kind"])
            )
            blocks.setdefault(edge["depends_on_id"], []).append(
                Dependency(format_id(edge["item_id"]), edge["kind"])
            )
            if edge["kind"] == "blocks" and status[edge["depends_on_id"]] == "open":
                open_blockers[edge["item_id"]] = (
                    open_blockers.get(edge["item_id"], 0) + 1
                )
        comment_counts = {
            row["item_id"]: row["n"]
            for row in conn.execute(
                "SELECT item_id, COUNT(*) AS n FROM work_comment GROUP BY item_id"
            )
        }
        records: list[WorkItemRecord] = []
        for row in rows:
            is_open = row["status"] == "open"
            waiting = open_blockers.get(row["id"], 0) > 0
            records.append(
                WorkItemRecord(
                    id=format_id(row["id"]),
                    title=row["title"],
                    description=row["description"],
                    status=row["status"],
                    priority=row["priority"],
                    parent_id=(
                        None
                        if row["parent_id"] is None
                        else format_id(row["parent_id"])
                    ),
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                    closed_at=row["closed_at"],
                    close_reason=row["close_reason"],
                    created_by=row["created_by"],
                    depends_on=tuple(depends_on.get(row["id"], ())),
                    blocks=tuple(blocks.get(row["id"], ())),
                    comment_count=comment_counts.get(row["id"], 0),
                    ready=is_open and not waiting,
                    blocked=is_open and waiting,
                )
            )
        return records

    def find(self, item_id: str) -> WorkItemRecord | None:
        wanted = format_id(parse_id(item_id))
        return next((item for item in self.items() if item.id == wanted), None)

    def get(self, item_id: str) -> WorkItemRecord:
        found = self.find(item_id)
        if found is None:
            raise WorkItemError(f"no work item {item_id}")
        return found

    def comments(self, item_id: str) -> list[WorkComment]:
        row_id = self._require(parse_id(item_id))
        return [
            WorkComment(
                id=row["id"],
                item_id=format_id(row["item_id"]),
                author=row["author"],
                body=row["body"],
                created_at=row["created_at"],
            )
            for row in self._conn.execute(
                "SELECT * FROM work_comment WHERE item_id = ? ORDER BY id", (row_id,)
            )
        ]

    def _exists(self, row_id: int) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM work_item WHERE id = ?", (row_id,)
            ).fetchone()
            is not None
        )

    def _require(self, row_id: int) -> int:
        if not self._exists(row_id):
            raise WorkItemError(f"no work item {format_id(row_id)}")
        return row_id

    # -- writing ---------------------------------------------------------------

    def create(
        self,
        title: str,
        *,
        created_by: str,
        description: str = "",
        priority: int = DEFAULT_PRIORITY,
        parent_id: str | None = None,
        blocked_by: Sequence[str] = (),
        discovered_from: Sequence[str] = (),
    ) -> WorkItemRecord:
        if not title.strip():
            raise WorkItemError("a work item needs a title")
        parent = None if parent_id is None else parse_id(parent_id)
        blockers = [parse_id(text) for text in blocked_by]
        origins = [parse_id(text) for text in discovered_from]
        now = self._timestamp()
        with self._write() as conn:
            for row_id in [*blockers, *origins, *([] if parent is None else [parent])]:
                self._require(row_id)
            cursor = conn.execute(
                "INSERT INTO work_item (title, description, priority, "
                "parent_id, created_at, updated_at, created_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    title.strip(),
                    description,
                    priority,
                    parent,
                    now,
                    now,
                    created_by,
                ),
            )
            assert cursor.lastrowid is not None
            new_id = cursor.lastrowid
            # A new item has nothing depending on it, so no edge can cycle.
            edges: list[tuple[int, DependencyKind]] = [
                *((row_id, "blocks") for row_id in blockers),
                *((row_id, "discovered_from") for row_id in origins),
            ]
            for depends_on_id, kind_ in edges:
                conn.execute(
                    "INSERT OR REPLACE INTO work_dependency "
                    "(item_id, depends_on_id, kind, created_at) VALUES (?, ?, ?, ?)",
                    (new_id, depends_on_id, kind_, now),
                )
        return self.get(format_id(new_id))

    def update(self, item_id: str, update: ItemUpdate) -> WorkItemRecord:
        row_id = parse_id(item_id)
        assignments: list[str] = []
        values: list[object] = []

        def assign(column: str, value: object) -> None:
            assignments.append(f"{column} = ?")
            values.append(value)

        if update.title is not None:
            if not update.title.strip():
                raise WorkItemError("a work item needs a title")
            assign("title", update.title.strip())
        if update.description is not None:
            assign("description", update.description)
        if update.priority is not None:
            assign("priority", update.priority)
        with self._write():
            self._require(row_id)
            if update.parent_id is not None:
                parent = (
                    None
                    if update.parent_id.value is None
                    else parse_id(update.parent_id.value)
                )
                if parent is not None:
                    self._check_parent(row_id, parent)
                assign("parent_id", parent)
            assign("updated_at", self._timestamp())
            self._conn.execute(
                f"UPDATE work_item SET {', '.join(assignments)} WHERE id = ?",
                (*values, row_id),
            )
        return self.get(format_id(row_id))

    def check_parent(self, item_id: str, parent_id: str) -> None:
        """Raises unless ``parent_id`` exists and is not ``item_id`` or one of
        its descendants."""
        self._check_parent(parse_id(item_id), parse_id(parent_id))

    def check_blockers(self, item_id: str, blocker_ids: Sequence[str]) -> None:
        """Raises unless each of ``blocker_ids`` exists, is not ``item_id``
        and does not already depend on it (that would be a cycle)."""
        item = parse_id(item_id)
        for blocker in (parse_id(text) for text in blocker_ids):
            if blocker == item:
                raise WorkItemError(f"{format_id(item)} cannot depend on itself")
            self._require(blocker)
            if self._blocks_path(blocker, item):
                raise WorkItemError(
                    f"{format_id(item)} cannot depend on {format_id(blocker)}: "
                    f"{format_id(blocker)} already depends on it, directly or not"
                )

    def _check_parent(self, row_id: int, parent: int) -> None:
        self._require(parent)
        cursor: int | None = parent
        for _ in range(10_000):
            if cursor is None:
                return
            if cursor == row_id:
                raise WorkItemError(
                    f"{format_id(parent)} cannot be the parent of "
                    f"{format_id(row_id)}: that makes a parent loop"
                )
            found = self._conn.execute(
                "SELECT parent_id FROM work_item WHERE id = ?", (cursor,)
            ).fetchone()
            cursor = None if found is None else found["parent_id"]
        raise WorkItemError("the parent chain is too deep")

    def close_items(
        self, item_ids: Sequence[str], *, reason: str | None
    ) -> list[WorkItemRecord]:
        """Closes each item; one already closed is left as it is."""
        row_ids = [parse_id(text) for text in item_ids]
        now = self._timestamp()
        with self._write() as conn:
            for row_id in row_ids:
                self._require(row_id)
                conn.execute(
                    "UPDATE work_item SET status = 'closed', closed_at = ?, "
                    "close_reason = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'open'",
                    (now, reason, now, row_id),
                )
        return [self.get(format_id(row_id)) for row_id in row_ids]

    def reopen(self, item_ids: Sequence[str]) -> list[WorkItemRecord]:
        row_ids = [parse_id(text) for text in item_ids]
        now = self._timestamp()
        with self._write() as conn:
            for row_id in row_ids:
                self._require(row_id)
                conn.execute(
                    "UPDATE work_item SET status = 'open', closed_at = NULL, "
                    "close_reason = NULL, updated_at = ? "
                    "WHERE id = ? AND status = 'closed'",
                    (now, row_id),
                )
        return [self.get(format_id(row_id)) for row_id in row_ids]

    def add_dependency(
        self, item_id: str, depends_on_id: str, kind: DependencyKind
    ) -> WorkItemRecord:
        """``item_id`` depends on ``depends_on_id``. Adding an edge between
        the same two items again replaces its kind."""
        if kind not in DEPENDENCY_KINDS:
            raise WorkItemError(
                f"dependency kind {kind!r} is not one of {', '.join(DEPENDENCY_KINDS)}"
            )
        item = parse_id(item_id)
        depends_on = parse_id(depends_on_id)
        if item == depends_on:
            raise WorkItemError(f"{format_id(item)} cannot depend on itself")
        now = self._timestamp()
        with self._write() as conn:
            self._require(item)
            self._require(depends_on)
            if kind == "blocks" and self._blocks_path(depends_on, item):
                raise WorkItemError(
                    f"{format_id(item)} cannot depend on {format_id(depends_on)}: "
                    f"{format_id(depends_on)} already depends on it, directly or not"
                )
            conn.execute(
                "INSERT OR REPLACE INTO work_dependency "
                "(item_id, depends_on_id, kind, created_at) VALUES (?, ?, ?, ?)",
                (item, depends_on, kind, now),
            )
            conn.execute(
                "UPDATE work_item SET updated_at = ? WHERE id = ?", (now, item)
            )
        return self.get(format_id(item))

    def set_blockers(self, item_id: str, blocker_ids: Sequence[str]) -> WorkItemRecord:
        """Makes ``blocker_ids`` the item's ``blocks`` dependencies, adding and
        removing edges as needed. Its other dependency kinds are left alone."""
        item = parse_id(item_id)
        wanted = {parse_id(text) for text in blocker_ids}
        now = self._timestamp()
        with self._write() as conn:
            self._require(item)
            self.check_blockers(item_id, blocker_ids)
            conn.execute(
                "DELETE FROM work_dependency WHERE item_id = ? AND kind = 'blocks'",
                (item,),
            )
            for blocker in sorted(wanted):
                conn.execute(
                    "INSERT OR REPLACE INTO work_dependency "
                    "(item_id, depends_on_id, kind, created_at) "
                    "VALUES (?, ?, 'blocks', ?)",
                    (item, blocker, now),
                )
            conn.execute(
                "UPDATE work_item SET updated_at = ? WHERE id = ?", (now, item)
            )
        return self.get(format_id(item))

    def delete_items(self, item_ids: Sequence[str]) -> None:
        """Deletes each item for good, with its comments and its dependency
        edges in both directions. Its children stay, with no parent."""
        row_ids = [parse_id(text) for text in item_ids]
        with self._write() as conn:
            for row_id in row_ids:
                self._require(row_id)
            for row_id in row_ids:
                conn.execute(
                    "DELETE FROM work_dependency "
                    "WHERE item_id = ? OR depends_on_id = ?",
                    (row_id, row_id),
                )
                conn.execute("DELETE FROM work_comment WHERE item_id = ?", (row_id,))
                conn.execute("DELETE FROM work_park WHERE item_id = ?", (row_id,))
                conn.execute(
                    "UPDATE work_item SET parent_id = NULL WHERE parent_id = ?",
                    (row_id,),
                )
                conn.execute("DELETE FROM work_item WHERE id = ?", (row_id,))

    # -- parking ---------------------------------------------------------------

    def park(self, item_id: str, *, until_at: datetime, note: str) -> WorkPark:
        """Sets the item aside until ``until_at``. An item is parked at most
        once at a time: an active park of it is ended first, so parking again
        replaces the time and the note."""
        row_id = parse_id(item_id)
        now = self._timestamp()
        with self._write() as conn:
            self._require(row_id)
            conn.execute(
                "UPDATE work_park SET ended_at = ? "
                "WHERE item_id = ? AND ended_at IS NULL",
                (now, row_id),
            )
            conn.execute(
                "INSERT INTO work_park (item_id, until_at, note, created_at) "
                "VALUES (?, ?, ?, ?)",
                (row_id, until_at.isoformat(timespec="seconds"), note.strip(), now),
            )
        return WorkPark(
            item_id=format_id(row_id),
            until_at=until_at.isoformat(timespec="seconds"),
            note=note.strip(),
            created_at=now,
        )

    def unpark(self, item_id: str) -> bool:
        """Ends the item's active park; ``False`` when it was not parked."""
        row_id = parse_id(item_id)
        with self._write() as conn:
            self._require(row_id)
            changed = conn.execute(
                "UPDATE work_park SET ended_at = ? "
                "WHERE item_id = ? AND ended_at IS NULL",
                (self._timestamp(), row_id),
            ).rowcount
        return changed > 0

    def parks(self) -> dict[str, WorkPark]:
        """The parks that hold now (not unparked, ``until_at`` still ahead), by
        item id."""
        now = self._now()
        held: dict[str, WorkPark] = {}
        for row in self._conn.execute(
            "SELECT * FROM work_park WHERE ended_at IS NULL ORDER BY id"
        ):
            if datetime.fromisoformat(row["until_at"]) > now:
                item_id = format_id(row["item_id"])
                held[item_id] = WorkPark(
                    item_id=item_id,
                    until_at=row["until_at"],
                    note=row["note"],
                    created_at=row["created_at"],
                )
        return held

    def _blocks_path(self, start: int, target: int) -> bool:
        """Whether ``start`` depends on ``target`` through ``blocks`` edges."""
        seen = {start}
        frontier = [start]
        for _ in range(100_000):
            if not frontier:
                return False
            current = frontier.pop()
            for edge in self._conn.execute(
                "SELECT depends_on_id FROM work_dependency "
                "WHERE item_id = ? AND kind = 'blocks'",
                (current,),
            ):
                found = edge["depends_on_id"]
                if found == target:
                    return True
                if found not in seen:
                    seen.add(found)
                    frontier.append(found)
        raise WorkItemError("the dependency graph is too large to check")

    def remove_dependency(self, item_id: str, depends_on_id: str) -> WorkItemRecord:
        item = parse_id(item_id)
        depends_on = parse_id(depends_on_id)
        now = self._timestamp()
        with self._write() as conn:
            self._require(item)
            cursor = conn.execute(
                "DELETE FROM work_dependency WHERE item_id = ? AND depends_on_id = ?",
                (item, depends_on),
            )
            if cursor.rowcount == 0:
                raise WorkItemError(
                    f"{format_id(item)} does not depend on {format_id(depends_on)}"
                )
            conn.execute(
                "UPDATE work_item SET updated_at = ? WHERE id = ?", (now, item)
            )
        return self.get(format_id(item))

    def add_comment(self, item_id: str, *, author: str, body: str) -> WorkComment:
        if not body.strip():
            raise WorkItemError("a comment needs text")
        row_id = parse_id(item_id)
        now = self._timestamp()
        with self._write() as conn:
            self._require(row_id)
            cursor = conn.execute(
                "INSERT INTO work_comment (item_id, author, body, created_at) "
                "VALUES (?, ?, ?, ?)",
                (row_id, author, body, now),
            )
            assert cursor.lastrowid is not None
            comment_id = cursor.lastrowid
            conn.execute(
                "UPDATE work_item SET updated_at = ? WHERE id = ?", (now, row_id)
            )
        return WorkComment(
            id=comment_id,
            item_id=format_id(row_id),
            author=author,
            body=body,
            created_at=now,
        )


def known_item_ids(db_path: Path) -> set[str]:
    """The ids of the items in ``db_path`` (none when it does not exist: the
    claim commands ask this without creating the database)."""
    if not db_path.is_file():
        return set()
    store = WorkStore(db_path)
    try:
        return {item.id for item in store.items()}
    finally:
        store.close()

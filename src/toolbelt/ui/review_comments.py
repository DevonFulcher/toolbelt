"""Comments on a branch's diff, each sent to an agent as it is written.

The Review view lets you comment on a line (or a range of lines) of a file on
the old or the new side, or on a file as a whole. A comment is for an agent to
answer, so it is sent at once (``review_ask``); it lives in
``review_comments.db`` in toolbelt's state dir with how that went (``state``:
``sending``, ``sent`` with the ``run_id`` of the agent run that answers it, or
``failed`` with the ``error``), so a reload keeps it. A comment is keyed by repo,
head branch, path, side and lines, and remembers the commit of its side and the
text of its lines. When that side's commit has moved on and the file no longer
has those lines where they were, the comment is *outdated*: it is kept and
marked, never dropped.

Submitting a personal review (``review_submit``) turns the comments into the
note of its decision, and clears them.

Schema versioning is ``PRAGMA user_version`` plus the ordered ``_MIGRATIONS``
list, as in ``work_items/store.py``.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from toolbelt.git.stack.store import state_dir

REVIEW_COMMENTS_DB_FILENAME = "review_comments.db"
_BUSY_TIMEOUT_MS = 30_000

type CommentSide = Literal["old", "new", "file"]
type SendState = Literal["sending", "sent", "failed"]

_MIGRATIONS: list[tuple[str, ...]] = [
    (
        """
        CREATE TABLE review_comment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id INTEGER NOT NULL,
            head TEXT NOT NULL,
            path TEXT NOT NULL,
            old_path TEXT,
            side TEXT NOT NULL CHECK (side IN ('old', 'new', 'file')),
            start_line INTEGER NOT NULL,
            end_line INTEGER NOT NULL,
            commit_id TEXT NOT NULL,
            line_text TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX review_comment_head ON review_comment (repo_id, head)",
    ),
    # Comments were drafts kept for a review; now each is sent to an agent when
    # written. Drafts are dropped: they were never sent.
    (
        "DELETE FROM review_comment",
        "ALTER TABLE review_comment ADD COLUMN state TEXT NOT NULL DEFAULT 'sending'",
        "ALTER TABLE review_comment ADD COLUMN run_id TEXT",
        "ALTER TABLE review_comment ADD COLUMN error TEXT",
    ),
]


def default_review_comments_path() -> Path:
    return state_dir() / REVIEW_COMMENTS_DB_FILENAME


@dataclass(frozen=True)
class SentComment:
    id: int
    repo_id: int
    head: str
    path: str
    old_path: str | None
    side: CommentSide
    #: 1-based and inclusive; 0 for a comment on the file.
    start_line: int
    end_line: int
    #: The commit of the comment's side that the lines are numbered in (empty
    #: for a comment on the file).
    commit_id: str
    #: The text of the lines then, joined with ``\n``.
    line_text: str
    body: str
    #: ``sending``: not yet handed to an agent; ``sent``: ``run_id`` is the run
    #: that answers it; ``failed``: ``error`` says why it was not sent.
    state: SendState
    run_id: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime


def _comment(row: sqlite3.Row) -> SentComment:
    return SentComment(
        id=row["id"],
        repo_id=row["repo_id"],
        head=row["head"],
        path=row["path"],
        old_path=row["old_path"],
        side=row["side"],
        start_line=row["start_line"],
        end_line=row["end_line"],
        commit_id=row["commit_id"],
        line_text=row["line_text"],
        body=row["body"],
        state=row["state"],
        run_id=row["run_id"],
        error=row["error"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SentCommentStore:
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

    def add(
        self,
        *,
        repo_id: int,
        head: str,
        path: str,
        old_path: str | None,
        side: CommentSide,
        start_line: int,
        end_line: int,
        commit_id: str,
        line_text: str,
        body: str,
    ) -> SentComment:
        now = datetime.now(UTC).isoformat()
        cursor = self._conn.execute(
            "INSERT INTO review_comment (repo_id, head, path, old_path, side,"
            " start_line, end_line, commit_id, line_text, body, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                repo_id,
                head,
                path,
                old_path,
                side,
                start_line,
                end_line,
                commit_id,
                line_text,
                body,
                now,
                now,
            ),
        )
        found = self.get(cursor.lastrowid or 0)
        assert found is not None
        return found

    def get(self, comment_id: int) -> SentComment | None:
        row = self._conn.execute(
            "SELECT * FROM review_comment WHERE id = ?", (comment_id,)
        ).fetchone()
        return None if row is None else _comment(row)

    def mark(
        self,
        comment_id: int,
        state: SendState,
        *,
        run_id: str | None = None,
        error: str | None = None,
    ) -> None:
        self._conn.execute(
            "UPDATE review_comment SET state = ?, run_id = ?, error = ?,"
            " updated_at = ? WHERE id = ?",
            (state, run_id, error, datetime.now(UTC).isoformat(), comment_id),
        )

    def delete(self, comment_id: int) -> None:
        self._conn.execute("DELETE FROM review_comment WHERE id = ?", (comment_id,))

    def delete_all(self, comment_ids: Sequence[int]) -> None:
        self._conn.executemany(
            "DELETE FROM review_comment WHERE id = ?", [(i,) for i in comment_ids]
        )

    def for_head(self, repo_id: int, head: str) -> list[SentComment]:
        """The branch's comments, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM review_comment WHERE repo_id = ? AND head = ? ORDER BY id",
            (repo_id, head),
        ).fetchall()
        return [_comment(row) for row in rows]

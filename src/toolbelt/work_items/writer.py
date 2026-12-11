"""The writes the web UI makes to work items (``/api/work``): the same store
operations as ``tt work``, with the acting user the one running the server.

Each ``check_*`` method validates a request without writing, so the endpoint
can refuse it before answering ``202``; the write that follows validates again
inside its transaction."""

import getpass
import os
from collections.abc import Callable, Sequence
from pathlib import Path

from toolbelt.work_items.model import (
    WORK_KINDS,
    ItemUpdate,
    WorkItemError,
    WorkItemId,
    WorkKind,
    WorkStatus,
)
from toolbelt.work_items.store import WorkStore


def acting_user() -> str:
    return os.environ.get("TOOLBELT_ACTOR") or getpass.getuser()


class WorkWriter:
    def __init__(
        self, *, db_path: Callable[[], Path], user: Callable[[], str] = acting_user
    ) -> None:
        self._db_path = db_path
        self._user = user

    def _open(self) -> WorkStore:
        return WorkStore(self._db_path())

    # -- checks ------------------------------------------------------------

    def check_create(
        self,
        *,
        title: str,
        kind: WorkKind,
        parent_id: str | None,
        depends_on: Sequence[str],
    ) -> None:
        if not title.strip():
            raise WorkItemError("a work item needs a title")
        if kind not in WORK_KINDS:
            raise WorkItemError(f"kind {kind!r} is not one of {', '.join(WORK_KINDS)}")
        store = self._open()
        try:
            for item_id in [*depends_on, *([] if parent_id is None else [parent_id])]:
                store.get(item_id)
        finally:
            store.close()

    def check_update(
        self,
        item_id: str,
        *,
        title: str | None,
        parent_id: str | None,
    ) -> None:
        """``parent_id`` is the new parent, ``None`` when it is not set to one."""
        if title is not None and not title.strip():
            raise WorkItemError("a work item needs a title")
        store = self._open()
        try:
            store.get(item_id)
            if parent_id is not None:
                store.check_parent(item_id, parent_id)
        finally:
            store.close()

    def check_dependencies(self, item_id: str, depends_on: Sequence[str]) -> None:
        store = self._open()
        try:
            store.get(item_id)
            store.check_blockers(item_id, depends_on)
        finally:
            store.close()

    def check_exists(self, item_id: str) -> None:
        store = self._open()
        try:
            store.get(item_id)
        finally:
            store.close()

    # -- writes ------------------------------------------------------------

    def create(
        self,
        *,
        title: str,
        description: str,
        notes: str,
        priority: int,
        kind: WorkKind,
        parent_id: str | None,
        external_ref: str | None,
        depends_on: Sequence[str],
    ) -> WorkItemId:
        store = self._open()
        try:
            record = store.create(
                title,
                created_by=self._user(),
                description=description,
                priority=priority,
                kind=kind,
                parent_id=parent_id,
                blocked_by=depends_on,
                external_ref=external_ref,
            )
            if notes:
                store.update(record.id, ItemUpdate(notes=notes))
            return record.id
        finally:
            store.close()

    def update(
        self,
        item_id: str,
        update: ItemUpdate,
        *,
        status: WorkStatus | None,
        close_reason: str | None,
    ) -> None:
        store = self._open()
        try:
            store.update(item_id, update)
            match status:
                case "closed":
                    store.close_items([item_id], reason=close_reason)
                case "open":
                    store.reopen([item_id])
                case None:
                    pass
        finally:
            store.close()

    def delete(self, item_id: str) -> None:
        store = self._open()
        try:
            store.delete_items([item_id])
        finally:
            store.close()

    def comment(self, item_id: str, body: str) -> None:
        store = self._open()
        try:
            store.add_comment(item_id, author=self._user(), body=body)
        finally:
            store.close()

    def set_dependencies(self, item_id: str, depends_on: Sequence[str]) -> None:
        store = self._open()
        try:
            store.set_blockers(item_id, depends_on)
        finally:
            store.close()

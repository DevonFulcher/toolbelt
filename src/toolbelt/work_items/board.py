"""The work items as the wire models show them: the store's items with the
live claims that name them (a ref claim whose ref is the item's id, see
``task_claims.resolution.work_item_named``). Shared by ``tt work``, the API
and the live feed, so all three say the same thing."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from toolbelt.task_claims.reading import read_claims
from toolbelt.task_claims.resolution import work_item_named
from toolbelt.work_items.model import Dependency, WorkItemRecord
from toolbelt.work_items.store import WorkStore
from toolbelt.work_items.wire import (
    WorkChat,
    WorkClaim,
    WorkComment,
    WorkDependencyRef,
    WorkItem,
    WorkItemDetail,
)


def _refs(dependencies: tuple[Dependency, ...]) -> list[WorkDependencyRef]:
    return [WorkDependencyRef(id=d.id, kind=d.kind) for d in dependencies]


class WorkBoard:
    def __init__(
        self,
        *,
        db_path: Callable[[], Path],
        claims_dir: Callable[[], Path],
        now: Callable[[], datetime],
        chats: Callable[[], dict[str, list[WorkChat]]] = dict,
    ) -> None:
        #: The agent chats started from each item, by item id.
        self._chats = chats
        self._db_path = db_path
        self._claims_dir = claims_dir
        self._now = now

    def _claims(self, known_ids: set[str]) -> dict[str, list[WorkClaim]]:
        by_item: dict[str, list[WorkClaim]] = {}
        for holder in read_claims(self._claims_dir(), self._now()).live:
            named = {
                item
                for claim in holder.claims
                if (item := work_item_named(claim, known_ids)) is not None
            }
            for item in sorted(named):
                by_item.setdefault(item, []).append(
                    WorkClaim(
                        holder=holder.holder,
                        kind=holder.file.kind,
                        state=holder.file.state,
                        link=holder.file.link,
                    )
                )
        return by_item

    def _wire(
        self,
        record: WorkItemRecord,
        claims: dict[str, list[WorkClaim]],
        chats: dict[str, list[WorkChat]],
    ) -> WorkItem:
        return WorkItem(
            id=record.id,
            title=record.title,
            description=record.description,
            status=record.status,
            priority=record.priority,
            parent_id=record.parent_id,
            created_at=record.created_at,
            updated_at=record.updated_at,
            closed_at=record.closed_at,
            close_reason=record.close_reason,
            created_by=record.created_by,
            depends_on=_refs(record.depends_on),
            blocks=_refs(record.blocks),
            comment_count=record.comment_count,
            ready=record.ready,
            blocked=record.blocked,
            # A closed item's claims are ignored.
            claims=claims.get(record.id, []) if record.status == "open" else [],
            chats=chats.get(record.id, []),
        )

    def wire_items(self, records: list[WorkItemRecord]) -> list[WorkItem]:
        """``records`` (items of this board's store) with their live claims."""
        claims = self._claims({record.id for record in records})
        chats = self._chats()
        return [self._wire(record, claims, chats) for record in records]

    def items(self) -> list[WorkItem]:
        store = WorkStore(self._db_path())
        try:
            records = store.items()
        finally:
            store.close()
        return self.wire_items(records)

    def detail(self, item_id: str) -> WorkItemDetail | None:
        """The item with its comments; ``None`` when there is none."""
        store = WorkStore(self._db_path())
        try:
            records = store.items()
            found = next((r for r in records if r.id == item_id.casefold()), None)
            comments = [] if found is None else store.comments(found.id)
        finally:
            store.close()
        if found is None:
            return None
        item = self._wire(found, self._claims({r.id for r in records}), self._chats())
        return WorkItemDetail(
            **item.model_dump(),
            comments=[
                WorkComment(
                    id=c.id,
                    item_id=c.item_id,
                    author=c.author,
                    body=c.body,
                    created_at=c.created_at,
                )
                for c in comments
            ],
        )

"""``tt work``: create, list and close work items (docs/work-items.md).

Only ``typer`` is imported here at module level, so registering the group
costs ``tt`` nothing at start-up; the commands import the rest when they run.
The clock, the directories and the acting user are fields of
``WorkEnvironment``, so tests build the group with fakes.

Every command takes ``--json`` (the wire models of ``wire.py``, the same field
names the API serves); errors go to stderr with exit code 1."""

import contextlib
import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer

PRIME_TEXT = """\
## Work items (`tt work`)

Track tasks with `tt work` (a SQLite task list with dependencies and
priorities). Ids look like `w-12`. Add `--json` to any command for
machine-readable output. Always pass explicit ids.

- Find work: `tt work ready --unclaimed` (open, nothing blocking it, nobody on
  it, highest priority first). `tt work show w-12` has the full detail.
- Start: `tt work claim w-12` before you begin, so nobody else takes it and
  the Tasks tab shows it in progress. `tt work release w-12` to hand it back.
- File new work you find instead of dropping it:
  `tt work create "Title" -d "Why and what" -p 2 --discovered-from w-12`.
  Priority is 0 (highest) to 4; `-t` is task, bug, feature, chore or epic;
  `--parent w-3` groups under an epic; `--dep w-5` says it waits on w-5.
- Record progress with `tt work comment w-12 "what you learned"`; keep
  `tt work update w-12 --notes "..."` current for the next reader.
- Dependencies: `tt work dep add w-12 w-5` (w-12 waits on w-5) and
  `tt work dep rm w-12 w-5`.
- Finish: `tt work close w-12 --reason "what was done"`, which unblocks what
  waited on it. `tt work reopen w-12` undoes it.
- Only the claim marks an item in progress; a closed item is done.
"""


@dataclass(frozen=True)
class WorkEnvironment:
    now: Callable[[], datetime]
    db_path: Callable[[], Path]
    claims_dir: Callable[[], Path]
    #: Who created an item or wrote a comment, and the name of a claim.
    user: Callable[[], str]


def _real_environment() -> WorkEnvironment:
    import getpass
    import os

    from toolbelt.git.stack.store import state_dir
    from toolbelt.task_claims.claim_file import CLAIMS_DIRNAME
    from toolbelt.work_items.store import default_work_db_path

    return WorkEnvironment(
        now=lambda: datetime.now(UTC).replace(microsecond=0),
        db_path=default_work_db_path,
        claims_dir=lambda: state_dir() / CLAIMS_DIRNAME,
        user=lambda: os.environ.get("TOOLBELT_ACTOR") or getpass.getuser(),
    )


@contextlib.contextmanager
def _reporting() -> Iterator[None]:
    """A request that cannot be done is an error line on stderr and exit 1."""
    from toolbelt.work_items.model import WorkItemError

    try:
        yield
    except WorkItemError as error:
        typer.echo(f"tt work: {error}", err=True)
        raise typer.Exit(1) from error


def _json(value: Any) -> str:
    if isinstance(value, list):
        return json.dumps([item.model_dump(mode="json") for item in value], indent=2)
    return json.dumps(value.model_dump(mode="json"), indent=2)


def _summary(item: Any) -> str:
    """One line of ``list``: id, priority, kind, state, title, and why not."""
    if item.status == "closed":
        state = "closed"
    elif item.claims:
        state = "claimed"
    elif item.blocked:
        state = "blocked"
    else:
        state = "ready"
    line = f"{item.id:<6} P{item.priority}  {item.kind:<7} {state:<8} {item.title}"
    waiting = [d.id for d in item.depends_on if d.kind == "blocks"]
    if item.blocked and waiting:
        line += f"  (waits on {', '.join(waiting)})"
    if item.claims:
        line += f"  [{', '.join(c.holder for c in item.claims)}]"
    return line


def _detail_text(item: Any) -> str:
    lines = [
        f"{item.id}  {item.title}",
        f"  status: {item.status}"
        + (f" ({item.close_reason})" if item.close_reason else "")
        + f"   priority: P{item.priority}   kind: {item.kind}"
        + ("   ready" if item.ready else "")
        + ("   blocked" if item.blocked else ""),
        f"  created {item.created_at} by {item.created_by}; updated {item.updated_at}",
    ]
    if item.parent_id:
        lines.append(f"  parent: {item.parent_id}")
    if item.external_ref:
        lines.append(f"  ref: {item.external_ref}")
    for claim in item.claims:
        lines.append(f"  claimed by {claim.holder} ({claim.kind}, {claim.state})")
    if item.depends_on:
        lines.append(
            "  depends on: " + ", ".join(f"{d.id} ({d.kind})" for d in item.depends_on)
        )
    if item.blocks:
        lines.append(
            "  depended on by: " + ", ".join(f"{d.id} ({d.kind})" for d in item.blocks)
        )
    if item.description:
        lines += ["", item.description]
    if item.notes:
        lines += ["", "Notes:", item.notes]
    return "\n".join(lines)


def build_work_typer(environment: Callable[[], WorkEnvironment]) -> typer.Typer:
    work_typer = typer.Typer(
        help="Work items: tasks with dependencies and priorities (see `tt work prime`)",
        no_args_is_help=True,
    )
    dep_typer = typer.Typer(
        help="Dependencies between work items", no_args_is_help=True
    )
    work_typer.add_typer(dep_typer, name="dep")

    def board() -> Any:
        from toolbelt.work_items.board import WorkBoard

        env = environment()
        return WorkBoard(db_path=env.db_path, claims_dir=env.claims_dir, now=env.now)

    def store() -> Any:
        from toolbelt.work_items.store import WorkStore

        return WorkStore(environment().db_path(), now=environment().now)

    def wire_of(records: list[Any]) -> list[Any]:
        return board().wire_items(records)

    Json = Annotated[bool, typer.Option("--json", help="Machine-readable.")]

    @work_typer.command(help="Create a work item and print its id.")
    def create(
        title: Annotated[str, typer.Argument(help="What needs doing.")],
        description: Annotated[
            str, typer.Option("--description", "-d", help="Why and what.")
        ] = "",
        priority: Annotated[
            str, typer.Option("--priority", "-p", help="0 (highest) to 4, or P0-P4.")
        ] = "2",
        kind: Annotated[
            str,
            typer.Option("--type", "-t", help="task, bug, feature, chore or epic."),
        ] = "task",
        parent: Annotated[
            str | None, typer.Option(help="The epic or item this belongs to.")
        ] = None,
        dep: Annotated[
            list[str] | None,
            typer.Option("--dep", help="An item this waits on (repeat for several)."),
        ] = None,
        discovered_from: Annotated[
            list[str] | None,
            typer.Option(help="The item whose work turned this up (repeat)."),
        ] = None,
        ref: Annotated[
            str | None, typer.Option(help="An outside reference such as a Jira key.")
        ] = None,
        silent: Annotated[
            bool, typer.Option("--silent", help="Print only the new id.")
        ] = False,
        as_json: Json = False,
    ):
        from toolbelt.work_items.model import parse_priority

        env = environment()
        with _reporting():
            opened = store()
            try:
                record = opened.create(
                    title,
                    created_by=env.user(),
                    description=description,
                    priority=parse_priority(priority),
                    kind=kind,  # type: ignore[arg-type]  # the store checks it
                    parent_id=parent,
                    blocked_by=dep or [],
                    discovered_from=discovered_from or [],
                    external_ref=ref,
                )
            finally:
                opened.close()
        if silent:
            typer.echo(record.id)
        elif as_json:
            typer.echo(_json(wire_of([record])[0]))
        else:
            typer.echo(f"created {record.id}: {record.title}")

    def listing(
        *,
        status: str,
        ready: bool,
        blocked: bool,
        claimed: bool,
        unclaimed: bool,
        parent: str | None,
        as_json: bool,
    ) -> None:
        if status not in {"open", "closed", "all"}:
            typer.echo("tt work: --status is open, closed or all.", err=True)
            raise typer.Exit(1)
        with _reporting():
            opened = store()
            try:
                records = opened.items()
            finally:
                opened.close()
            items = wire_of(records)
        chosen = [
            item
            for item in items
            if (status == "all" or item.status == status)
            and (not ready or item.ready)
            and (not blocked or item.blocked)
            and (not claimed or item.claims)
            and (not unclaimed or not item.claims)
            and (parent is None or item.parent_id == parent.casefold())
        ]
        chosen.sort(key=lambda item: (item.priority, int(item.id.removeprefix("w-"))))
        if as_json:
            typer.echo(_json(chosen))
        elif chosen:
            typer.echo("\n".join(_summary(item) for item in chosen))
        else:
            typer.echo("no work items")

    @work_typer.command(
        name="list", help="List work items (default: open, by priority then id)."
    )
    def list_(
        status: Annotated[str, typer.Option(help="open, closed or all.")] = "open",
        ready: Annotated[bool, typer.Option("--ready", help="Only ready.")] = False,
        blocked: Annotated[
            bool, typer.Option("--blocked", help="Only blocked.")
        ] = False,
        claimed: Annotated[
            bool, typer.Option("--claimed", help="Only those someone holds.")
        ] = False,
        unclaimed: Annotated[
            bool, typer.Option("--unclaimed", help="Only those nobody holds.")
        ] = False,
        parent: Annotated[
            str | None, typer.Option(help="Only children of this item.")
        ] = None,
        as_json: Json = False,
    ):
        listing(
            status=status,
            ready=ready,
            blocked=blocked,
            claimed=claimed,
            unclaimed=unclaimed,
            parent=parent,
            as_json=as_json,
        )

    @work_typer.command(help="Ready work: `list --ready`, by priority.")
    def ready(
        unclaimed: Annotated[
            bool, typer.Option("--unclaimed", help="Leave out what someone holds.")
        ] = False,
        parent: Annotated[
            str | None, typer.Option(help="Only children of this item.")
        ] = None,
        as_json: Json = False,
    ):
        listing(
            status="open",
            ready=True,
            blocked=False,
            claimed=False,
            unclaimed=unclaimed,
            parent=parent,
            as_json=as_json,
        )

    @work_typer.command(help="Show one item in full.")
    def show(
        item_id: Annotated[str, typer.Argument(metavar="ID")], as_json: Json = False
    ):
        from toolbelt.work_items.model import WorkItemError, parse_id

        with _reporting():
            parse_id(item_id)
            detail = board().detail(item_id)
            if detail is None:
                raise WorkItemError(f"no work item {item_id}")
        if as_json:
            typer.echo(_json(detail))
            return
        text = _detail_text(detail)
        for comment in detail.comments:
            text += f"\n\n[{comment.created_at}] {comment.author}: {comment.body}"
        typer.echo(text)

    @work_typer.command(help="Change an item's fields.")
    def update(
        item_id: Annotated[str, typer.Argument(metavar="ID")],
        title: Annotated[str | None, typer.Option()] = None,
        description: Annotated[str | None, typer.Option()] = None,
        notes: Annotated[str | None, typer.Option()] = None,
        priority: Annotated[
            str | None, typer.Option(help="0 (highest) to 4, or P0-P4.")
        ] = None,
        kind: Annotated[
            str | None, typer.Option("--type", help="task, bug, feature, chore, epic.")
        ] = None,
        parent: Annotated[
            str | None, typer.Option(help="The parent's id, or `none` to clear.")
        ] = None,
        ref: Annotated[
            str | None, typer.Option(help="The outside reference, or `none` to clear.")
        ] = None,
        as_json: Json = False,
    ):
        from toolbelt.work_items.model import Change, ItemUpdate, parse_priority

        with _reporting():
            changes = ItemUpdate(
                title=title,
                description=description,
                notes=notes,
                priority=None if priority is None else parse_priority(priority),
                kind=kind,  # type: ignore[arg-type]  # the store checks it
                parent_id=(
                    None
                    if parent is None
                    else Change(None if parent.casefold() == "none" else parent)  # type: ignore[arg-type]
                ),
                external_ref=(
                    None
                    if ref is None
                    else Change(None if ref.casefold() == "none" else ref)
                ),
            )
            opened = store()
            try:
                record = opened.update(item_id, changes)
            finally:
                opened.close()
        if as_json:
            typer.echo(_json(wire_of([record])[0]))
        else:
            typer.echo(f"updated {record.id}")

    @work_typer.command(help="Close items.")
    def close(
        item_ids: Annotated[list[str], typer.Argument(metavar="ID...")],
        reason: Annotated[
            str | None, typer.Option(help="What was done, or why not.")
        ] = None,
        as_json: Json = False,
    ):
        with _reporting():
            opened = store()
            try:
                records = opened.close_items(item_ids, reason=reason)
            finally:
                opened.close()
        if as_json:
            typer.echo(_json(wire_of(records)))
        else:
            for record in records:
                typer.echo(f"closed {record.id}")

    @work_typer.command(help="Reopen closed items.")
    def reopen(
        item_ids: Annotated[list[str], typer.Argument(metavar="ID...")],
        as_json: Json = False,
    ):
        with _reporting():
            opened = store()
            try:
                records = opened.reopen(item_ids)
            finally:
                opened.close()
        if as_json:
            typer.echo(_json(wire_of(records)))
        else:
            for record in records:
                typer.echo(f"reopened {record.id}")

    @work_typer.command(
        help="Delete items for good, with their comments and dependency edges; "
        "their children stay, with no parent."
    )
    def delete(
        item_ids: Annotated[list[str], typer.Argument(metavar="ID...")],
        yes: Annotated[
            bool, typer.Option("--yes", "-y", help="Do not ask to confirm.")
        ] = False,
        as_json: Json = False,
    ):
        with _reporting():
            opened = store()
            try:
                for item_id in item_ids:
                    opened.get(item_id)
                if not yes and not as_json:
                    typer.confirm(f"Delete {', '.join(item_ids)} for good?", abort=True)
                opened.delete_items(item_ids)
            finally:
                opened.close()
        if as_json:
            typer.echo(json.dumps({"deleted": [i.casefold() for i in item_ids]}))
        else:
            for item_id in item_ids:
                typer.echo(f"deleted {item_id.casefold()}")

    @dep_typer.command(
        name="add", help="ITEM depends on DEPENDS_ON (blocks it, by default)."
    )
    def dep_add(
        item_id: Annotated[str, typer.Argument(metavar="ITEM")],
        depends_on: Annotated[str, typer.Argument(metavar="DEPENDS_ON")],
        kind: Annotated[
            str, typer.Option(help="blocks, discovered_from or related.")
        ] = "blocks",
        as_json: Json = False,
    ):
        with _reporting():
            opened = store()
            try:
                record = opened.add_dependency(item_id, depends_on, kind)  # type: ignore[arg-type]
            finally:
                opened.close()
        if as_json:
            typer.echo(_json(wire_of([record])[0]))
        else:
            typer.echo(f"{record.id} now depends on {depends_on} ({kind})")

    @dep_typer.command(name="rm", help="Remove ITEM's dependency on DEPENDS_ON.")
    def dep_rm(
        item_id: Annotated[str, typer.Argument(metavar="ITEM")],
        depends_on: Annotated[str, typer.Argument(metavar="DEPENDS_ON")],
        as_json: Json = False,
    ):
        with _reporting():
            opened = store()
            try:
                record = opened.remove_dependency(item_id, depends_on)
            finally:
                opened.close()
        if as_json:
            typer.echo(_json(wire_of([record])[0]))
        else:
            typer.echo(f"{record.id} no longer depends on {depends_on}")

    @work_typer.command(help="Add a comment (text, or -f FILE; `-f -` reads stdin).")
    def comment(
        item_id: Annotated[str, typer.Argument(metavar="ID")],
        text: Annotated[str | None, typer.Argument()] = None,
        file: Annotated[
            Path | None,
            typer.Option("-f", "--file", help="Read the comment from here."),
        ] = None,
        as_json: Json = False,
    ):
        if (text is None) == (file is None):
            typer.echo(
                "tt work: give the comment text or -f FILE (not both).", err=True
            )
            raise typer.Exit(1)
        if file is None:
            body = text or ""
        elif str(file) == "-":
            body = sys.stdin.read()
        else:
            body = file.read_text()
        with _reporting():
            opened = store()
            try:
                written = opened.add_comment(
                    item_id, author=environment().user(), body=body
                )
            finally:
                opened.close()
        if as_json:
            from toolbelt.work_items.wire import WorkComment

            typer.echo(
                _json(
                    WorkComment(
                        id=written.id,
                        item_id=written.item_id,
                        author=written.author,
                        body=written.body,
                        created_at=written.created_at,
                    )
                )
            )
        else:
            typer.echo(f"commented on {written.item_id}")

    @work_typer.command(help="An item's comments, oldest first.")
    def comments(
        item_id: Annotated[str, typer.Argument(metavar="ID")], as_json: Json = False
    ):
        from toolbelt.work_items.wire import WorkComment

        with _reporting():
            opened = store()
            try:
                found = opened.comments(item_id)
            finally:
                opened.close()
        wire = [
            WorkComment(
                id=c.id,
                item_id=c.item_id,
                author=c.author,
                body=c.body,
                created_at=c.created_at,
            )
            for c in found
        ]
        if as_json:
            typer.echo(_json(wire))
        elif wire:
            typer.echo(
                "\n\n".join(f"[{c.created_at}] {c.author}: {c.body}" for c in wire)
            )
        else:
            typer.echo("no comments")

    @work_typer.command(
        help="Claim items (what `tt task claim` does for a work item id)."
    )
    def claim(
        item_ids: Annotated[list[str], typer.Argument(metavar="ID...")],
        ttl: Annotated[
            str, typer.Option(help="How long the claim lives: 90s, 30m, 8h.")
        ] = "8h",
        as_json: Json = False,
    ):
        from toolbelt.task_claims import operations
        from toolbelt.work_items.model import WorkItemError, format_id, parse_id
        from toolbelt.work_items.store import known_item_ids

        env = environment()
        now = env.now()
        with _reporting():
            try:
                lifetime = operations.parse_duration(ttl)
                holder = operations.human_holder(env.user())
            except ValueError as error:
                raise WorkItemError(str(error)) from error
            known = known_item_ids(env.db_path())
            ids = [format_id(parse_id(text)) for text in item_ids]
            for item_id in ids:
                if item_id not in known:
                    raise WorkItemError(f"no work item {item_id}")
        operations.write_human_claims(
            env.claims_dir(),
            name=holder.removeprefix(operations.HUMAN_PREFIX),
            claims=[operations.make_claim(item_id, now=now) for item_id in ids],
            ttl=lifetime,
            now=now,
        )
        if as_json:
            typer.echo(json.dumps({"claimed": ids, "holder": holder}, indent=2))
        else:
            for item_id in ids:
                typer.echo(f"claimed {item_id}")

    @work_typer.command(
        help="Release claims on items (`tt task release` does the same)."
    )
    def release(
        item_ids: Annotated[list[str], typer.Argument(metavar="ID...")],
        force: Annotated[
            bool,
            typer.Option(
                "--force", help="Also revoke an agent that is working and heartbeating."
            ),
        ] = False,
        as_json: Json = False,
    ):
        from toolbelt.task_claims import operations
        from toolbelt.task_claims.reading import read_claims
        from toolbelt.work_items.model import format_id, parse_id

        env = environment()
        now = env.now()
        with _reporting():
            ids: set[str] = {format_id(parse_id(text)) for text in item_ids}
        reading = read_claims(env.claims_dir(), now)
        outcome = operations.release_claims(
            env.claims_dir(),
            reading,
            select=operations.select_by_resolution(set(), ids, []),
            force=force,
            now=now,
        )
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "released": [
                            {"holder": r.holder, "ref": r.claim.ref, "how": r.how}  # type: ignore[union-attr]
                            for r in outcome.released
                        ],
                        "refused": [
                            {"holder": r.holder, "reason": r.reason}
                            for r in outcome.refused
                        ],
                    },
                    indent=2,
                )
            )
        else:
            for released in outcome.released:
                typer.echo(f"{released.how} {released.holder}: {released.claim.ref}")  # type: ignore[union-attr]
            for refused in outcome.refused:
                typer.echo(f"refused {refused.holder}: {refused.reason}", err=True)
        if outcome.refused:
            raise typer.Exit(1)
        if not outcome.released:
            typer.echo("tt work: nothing to release.", err=True)
            raise typer.Exit(1)

    @work_typer.command(
        help="Print agent instructions for `tt work` (for a SessionStart hook)."
    )
    def prime():
        typer.echo(PRIME_TEXT, nl=False)

    return work_typer


work_typer = build_work_typer(_real_environment)

"""Work items (src/toolbelt/work_items, docs/work-items.md): the store, how
claims name items, the `tt work` commands, `tt task` on work item ids, and the
API with its live ``work`` event. The clock, the directories and the acting
user are injected; nothing reads the real ones."""

import json
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_task_claims import NOW, ref_claim, worktree_claim, write_holder
from typer.testing import CliRunner

from toolbelt.task_claims.cli import TaskEnvironment, build_task_typer
from toolbelt.task_claims.reading import read_claims
from toolbelt.task_claims.resolution import work_item_named
from toolbelt.task_claims.status_report import status_document, status_text
from toolbelt.ui.app import create_app
from toolbelt.ui.live_status import EventHub
from toolbelt.ui.work_feed import WorkFeed
from toolbelt.work_items.board import WorkBoard
from toolbelt.work_items.cli import WorkEnvironment, build_work_typer
from toolbelt.work_items.model import Change, ItemUpdate, WorkItemError
from toolbelt.work_items.store import WorkStore


@pytest.fixture
def store(tmp_path: Path):
    opened = WorkStore(tmp_path / "work.db", now=lambda: NOW)
    yield opened
    opened.close()


def create(store: WorkStore, title: str, **kwargs):
    return store.create(title, created_by="devon", **kwargs)


def by_id(store: WorkStore) -> dict:
    return {item.id: item for item in store.items()}


# ---- the store -------------------------------------------------------------------


def test_items_get_w_prefixed_ids_and_defaults(store):
    item = create(store, "  First  ")

    assert item.id == "w-1"
    assert (item.title, item.status, item.priority) == ("First", "open", 2)
    assert item.created_by == "devon" and item.ready and not item.blocked
    assert create(store, "Second").id == "w-2"


def test_an_item_is_ready_until_an_open_blocker_and_again_once_it_closes(store):
    blocker = create(store, "Blocker")
    waiting = create(store, "Waiting", blocked_by=[blocker.id])

    assert (waiting.ready, waiting.blocked) == (False, True)
    assert [d.id for d in waiting.depends_on] == ["w-1"]
    assert [d.id for d in by_id(store)["w-1"].blocks] == ["w-2"]

    store.close_items([blocker.id], reason="done")
    after = by_id(store)["w-2"]
    assert (after.ready, after.blocked) == (True, False)

    store.reopen([blocker.id])
    assert by_id(store)["w-2"].blocked


def test_only_blocks_edges_affect_readiness(store):
    origin = create(store, "Origin")
    found = create(store, "Found", discovered_from=[origin.id])
    store.add_dependency(found.id, origin.id, "related")

    assert by_id(store)[found.id].ready


def test_a_closed_item_is_neither_ready_nor_blocked(store):
    blocker = create(store, "Blocker")
    waiting = create(store, "Waiting", blocked_by=[blocker.id])

    (closed,) = store.close_items([waiting.id], reason="not needed")

    assert (closed.status, closed.ready, closed.blocked) == ("closed", False, False)
    assert closed.close_reason == "not needed" and closed.closed_at is not None
    (reopened,) = store.reopen([waiting.id])
    assert reopened.closed_at is None and reopened.close_reason is None


def test_dependency_cycles_and_self_edges_are_rejected(store):
    a, b, c = (create(store, name) for name in "abc")
    store.add_dependency(b.id, a.id, "blocks")
    store.add_dependency(c.id, b.id, "blocks")

    with pytest.raises(WorkItemError, match="already depends on it"):
        store.add_dependency(a.id, c.id, "blocks")
    with pytest.raises(WorkItemError, match="itself"):
        store.add_dependency(a.id, a.id, "blocks")
    # Only blocks edges cycle: a related edge back is fine.
    store.add_dependency(a.id, c.id, "related")


def test_a_dependency_is_removed_and_an_unknown_one_is_an_error(store):
    a, b = create(store, "a"), create(store, "b")
    store.add_dependency(b.id, a.id, "blocks")

    assert store.remove_dependency(b.id, a.id).depends_on == ()
    with pytest.raises(WorkItemError, match="does not depend"):
        store.remove_dependency(b.id, a.id)


def test_a_parent_must_exist_and_cannot_loop(store):
    epic = create(store, "Epic")
    child = create(store, "Child", parent_id=epic.id)

    assert child.parent_id == epic.id
    with pytest.raises(WorkItemError, match="parent loop"):
        store.update(epic.id, ItemUpdate(parent_id=Change(child.id)))
    with pytest.raises(WorkItemError, match="no work item w-9"):
        create(store, "Orphan", parent_id="w-9")
    assert store.update(child.id, ItemUpdate(parent_id=Change(None))).parent_id is None


def test_update_changes_only_the_given_fields(store):
    item = create(store, "Old", description="keep")

    changed = store.update(
        item.id,
        ItemUpdate(title="New", priority=0),
    )

    assert (changed.title, changed.priority) == ("New", 0)
    assert changed.description == "keep"


def test_comments_are_kept_in_order_and_counted(store):
    item = create(store, "Item")
    store.add_comment(item.id, author="devon", body="one")
    store.add_comment(item.id, author="agent", body="two")

    assert [c.body for c in store.comments(item.id)] == ["one", "two"]
    assert by_id(store)[item.id].comment_count == 2
    with pytest.raises(WorkItemError, match="needs text"):
        store.add_comment(item.id, author="devon", body="  ")


def test_ids_and_values_are_validated(store):
    with pytest.raises(WorkItemError, match="not a work item id"):
        store.get("3")
    with pytest.raises(WorkItemError, match="no work item w-3"):
        store.get("w-3")
    with pytest.raises(WorkItemError, match="needs a title"):
        create(store, " ")


def test_delete_removes_edges_and_comments_and_orphans_children(store):
    epic = create(store, "Epic")
    child = create(store, "Child", parent_id=epic.id)
    other = create(store, "Other")
    store.add_dependency(epic.id, other.id, "blocks")
    store.add_dependency(other.id, epic.id, "related")
    store.add_comment(epic.id, author="devon", body="hi")

    store.delete_items([epic.id])

    items = by_id(store)
    assert set(items) == {child.id, other.id}
    assert items[child.id].parent_id is None
    assert items[other.id].depends_on == () and items[other.id].blocks == ()
    with pytest.raises(WorkItemError, match="no work item w-1"):
        store.comments(epic.id)
    with pytest.raises(WorkItemError, match="no work item w-1"):
        store.delete_items([epic.id])
    # Ids are not reused.
    assert create(store, "Next").id == "w-4"


def test_set_blockers_replaces_blocks_edges_only(store):
    a, b, c, item = (create(store, name) for name in "abci")
    store.add_dependency(item.id, a.id, "blocks")
    store.add_dependency(item.id, c.id, "related")

    changed = store.set_blockers(item.id, [b.id])

    assert [(d.id, d.kind) for d in changed.depends_on] == [
        (b.id, "blocks"),
        (c.id, "related"),
    ]
    assert store.set_blockers(item.id, []).ready


def test_set_blockers_rejects_self_cycles_and_unknown_ids(store):
    a, b = create(store, "a"), create(store, "b")
    store.add_dependency(b.id, a.id, "blocks")

    with pytest.raises(WorkItemError, match="itself"):
        store.set_blockers(a.id, [a.id])
    with pytest.raises(WorkItemError, match="already depends on it"):
        store.set_blockers(a.id, [b.id])
    with pytest.raises(WorkItemError, match="no work item w-9"):
        store.set_blockers(a.id, ["w-9"])
    assert [d.id for d in by_id(store)[b.id].depends_on] == [a.id]


def test_closing_a_parent_or_blocker_leaves_readiness_derived_from_blocks_only(store):
    epic = create(store, "Epic")
    child = create(store, "Child", parent_id=epic.id)

    store.close_items([epic.id], reason=None)

    assert by_id(store)[child.id].ready


def test_the_database_is_migrated_once_and_reopened(tmp_path: Path):
    path = tmp_path / "work.db"
    first = WorkStore(path, now=lambda: NOW)
    create(first, "Kept")
    first.close()

    second = WorkStore(path, now=lambda: NOW)
    try:
        assert [item.title for item in second.items()] == ["Kept"]
    finally:
        second.close()


PREVIOUS_SCHEMA = """
    CREATE TABLE work_item (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
        priority INTEGER NOT NULL DEFAULT 2 CHECK (priority BETWEEN 0 AND 4),
        kind TEXT NOT NULL DEFAULT 'task'
            CHECK (kind IN ('task', 'bug', 'feature', 'chore', 'epic')),
        parent_id INTEGER REFERENCES work_item (id),
        external_ref TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        closed_at TEXT,
        close_reason TEXT,
        created_by TEXT NOT NULL
    );
    CREATE TABLE work_dependency (
        item_id INTEGER NOT NULL REFERENCES work_item (id),
        depends_on_id INTEGER NOT NULL REFERENCES work_item (id),
        kind TEXT NOT NULL CHECK (kind IN ('blocks', 'discovered_from', 'related')),
        created_at TEXT NOT NULL,
        PRIMARY KEY (item_id, depends_on_id),
        CHECK (item_id <> depends_on_id)
    );
    CREATE TABLE work_comment (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id INTEGER NOT NULL REFERENCES work_item (id),
        author TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX work_comment_item ON work_comment (item_id);
    CREATE INDEX work_dependency_depends_on ON work_dependency (depends_on_id);
    PRAGMA user_version = 1;
"""


def test_a_database_with_kind_ref_and_notes_is_migrated_keeping_everything(
    tmp_path: Path,
):
    path = tmp_path / "work.db"
    old = sqlite3.connect(path)
    old.executescript(PREVIOUS_SCHEMA)
    stamp = NOW.isoformat(timespec="seconds")
    for title, kind in (("Epic", "epic"), ("Child", "bug")):
        old.execute(
            "INSERT INTO work_item (title, description, notes, kind, external_ref, "
            "parent_id, created_at, updated_at, created_by) "
            "VALUES (?, 'why', 'n', ?, 'PLAT-1', ?, ?, ?, 'devon')",
            (title, kind, None if kind == "epic" else 1, stamp, stamp),
        )
    old.execute("INSERT INTO work_dependency VALUES (2, 1, 'blocks', ?)", (stamp,))
    old.execute("INSERT INTO work_comment VALUES (1, 2, 'devon', 'hi', ?)", (stamp,))
    old.commit()
    old.close()

    migrated = WorkStore(path, now=lambda: NOW)
    try:
        items = by_id(migrated)
        assert [(i.id, i.title, i.description) for i in items.values()] == [
            ("w-1", "Epic", "why"),
            ("w-2", "Child", "why"),
        ]
        assert items["w-2"].parent_id == "w-1" and items["w-2"].blocked
        assert [c.body for c in migrated.comments("w-2")] == ["hi"]
        columns = {
            row["name"]
            for row in migrated._conn.execute("PRAGMA table_info(work_item)")
        }
        assert not {"kind", "external_ref", "notes"} & columns
        assert create(migrated, "New").id == "w-3"
    finally:
        migrated.close()


# ---- claims name items --------------------------------------------------------------


def test_only_a_ref_claim_with_a_known_id_names_an_item():
    known = {"w-3"}
    ref = lambda text: ref_claim_model(text)

    assert work_item_named(ref("w-3"), known) == "w-3"
    assert work_item_named(ref("W-3"), known) == "w-3"
    assert work_item_named(ref("w-4"), known) is None
    assert work_item_named(ref("devon/branch"), known) is None


def ref_claim_model(text: str):
    from toolbelt.task_claims.claim_file import RefClaim

    return RefClaim(kind="ref", ref=text, touched_at=NOW)


def make_board(tmp_path: Path) -> WorkBoard:
    return WorkBoard(
        db_path=lambda: tmp_path / "work.db",
        claims_dir=lambda: tmp_path / "claims",
        now=lambda: NOW,
    )


def test_a_live_claim_shows_on_an_open_item_and_not_on_a_closed_one(
    tmp_path: Path, store
):
    create(store, "Open one")
    create(store, "Closed one")
    store.close_items(["w-2"], reason=None)
    write_holder(
        tmp_path / "claims",
        "agent1",
        claims=[ref_claim("w-1"), ref_claim("w-2"), worktree_claim(tmp_path)],
        link="claude://s",
    )
    write_holder(
        tmp_path / "claims", "old", ttl=1, updated_ago=60, claims=[ref_claim("w-1")]
    )

    first, second = make_board(tmp_path).items()

    assert [(c.holder, c.state, c.link) for c in first.claims] == [
        ("agent1", "working", "claude://s")
    ]
    assert second.claims == []


def test_status_lists_claims_that_resolve_to_work_items(tmp_path: Path):
    write_holder(
        tmp_path / "claims", "agent1", claims=[ref_claim("w-1"), ref_claim("w-9")]
    )
    reading = read_claims(tmp_path / "claims", NOW)

    document = status_document(reading, [], {"w-1"}, NOW)

    claims = document["holders"][0]["claims"]
    assert [c["work_items"] for c in claims] == [["w-1"], []]
    text = status_text(document, verbose=False)
    assert (
        "work item w-1" in text
        and "1 claim(s) match no tracked task or work item" in text
    )


# ---- tt work ----------------------------------------------------------------------------


@pytest.fixture
def work_cli(tmp_path: Path):
    environment = WorkEnvironment(
        now=lambda: NOW,
        db_path=lambda: tmp_path / "work.db",
        claims_dir=lambda: tmp_path / "claims",
        user=lambda: "devon",
    )
    app = build_work_typer(lambda: environment)
    runner = CliRunner()

    def invoke(*args: str, input: str | None = None):
        return runner.invoke(app, list(args), input=input)

    invoke.claims = tmp_path / "claims"  # type: ignore[attr-defined]
    return invoke


def test_create_prints_the_id_and_json_has_the_api_field_names(work_cli):
    assert work_cli("create", "First", "--silent").output.strip() == "w-1"

    result = work_cli(
        "create", "Second", "-p", "P0", "--parent", "w-1",
        "--dep", "w-1", "--json",
    )  # fmt: skip

    item = json.loads(result.output)
    assert (item["id"], item["priority"], item["parent_id"]) == ("w-2", 0, "w-1")
    assert item["blocked"]
    assert not {"kind", "external_ref", "notes"} & set(item)
    assert item["depends_on"] == [{"id": "w-1", "kind": "blocks"}]
    assert set(item) >= {"blocks", "comment_count", "ready", "claims", "created_by"}


def test_park_hides_an_item_from_list_and_ready_until_the_time_or_unpark(work_cli):
    work_cli("create", "Stays")
    work_cli("create", "Waits")

    parked = work_cli(
        "park", "w-2", "--until", "2027-01-04T09:00+00:00", "--why", "away"
    )
    assert parked.exit_code == 0 and parked.output.startswith("parked w-2 until")

    assert [i["id"] for i in json.loads(work_cli("list", "--json").output)] == ["w-1"]
    assert [i["id"] for i in json.loads(work_cli("ready", "--json").output)] == ["w-1"]
    shown = work_cli("list", "--parked")
    assert "Waits" in shown.output and "parked until 2027-01-04" in shown.output
    assert ": away)" in shown.output
    assert len(json.loads(work_cli("ready", "--parked", "--json").output)) == 2

    assert work_cli("unpark", "w-2").output.strip() == "unparked w-2"
    assert len(json.loads(work_cli("list", "--json").output)) == 2
    assert "was not parked" in work_cli("unpark", "w-2").output


def test_park_ends_by_itself_when_the_time_passes(tmp_path: Path):
    now = [NOW]
    opened = WorkStore(tmp_path / "work.db", now=lambda: now[0])
    item = create(opened, "Waits")
    opened.park(item.id, until_at=NOW + timedelta(days=1), note="")

    assert list(opened.parks()) == ["w-1"]
    now[0] = NOW + timedelta(days=1)
    assert opened.parks() == {}
    opened.close()


def test_parking_again_replaces_the_park_and_delete_removes_it(store):
    item = create(store, "Waits")
    store.park(item.id, until_at=NOW + timedelta(days=1), note="first")
    store.park(item.id, until_at=NOW + timedelta(days=2), note="second")

    assert store.parks()[item.id].note == "second"
    store.delete_items([item.id])
    assert store.parks() == {}


@pytest.mark.parametrize(
    "until", ["tomorrow", "2000-01-01T09:00+00:00"], ids=["not-a-date", "past"]
)
def test_park_rejects_a_bad_or_past_time(work_cli, until):
    work_cli("create", "Waits")

    result = work_cli("park", "w-1", "--until", until)

    assert result.exit_code == 1
    assert work_cli("unpark", "w-9").exit_code == 1


def test_list_filters_and_sorts_by_priority_then_id(work_cli):
    work_cli("create", "Low", "-p", "4")
    work_cli("create", "High", "-p", "0")
    work_cli("create", "Waits", "-p", "1", "--dep", "w-1")
    work_cli("close", "w-2")

    default = work_cli("list", "--json")
    assert [i["id"] for i in json.loads(default.output)] == ["w-3", "w-1"]
    assert [
        i["id"] for i in json.loads(work_cli("list", "--blocked", "--json").output)
    ] == ["w-3"]
    assert [i["id"] for i in json.loads(work_cli("ready", "--json").output)] == ["w-1"]
    assert [
        i["id"]
        for i in json.loads(work_cli("list", "--status", "all", "--json").output)
    ] == ["w-2", "w-3", "w-1"]
    assert [
        i["id"]
        for i in json.loads(work_cli("list", "--status", "closed", "--json").output)
    ] == ["w-2"]
    assert "depends on w-1" in work_cli("list").output


def test_show_includes_dependencies_both_ways_and_comments(work_cli):
    work_cli("create", "Blocker")
    work_cli("create", "Waiting", "--dep", "w-1")
    work_cli("comment", "w-1", "found the cause")

    text = work_cli("show", "w-1").output
    assert "depended on by: w-2 (blocks)" in text and "found the cause" in text
    detail = json.loads(work_cli("show", "w-1", "--json").output)
    assert [c["body"] for c in detail["comments"]] == ["found the cause"]
    assert detail["blocks"] == [{"id": "w-2", "kind": "blocks"}]


def test_update_close_reopen_and_dep_commands(work_cli):
    work_cli("create", "A")
    work_cli("create", "B")

    work_cli(
        "update",
        "w-1",
        "--title",
        "A2",
        "--priority",
        "P1",
    )
    assert work_cli("dep", "add", "w-2", "w-1").exit_code == 0
    updated = json.loads(work_cli("show", "w-1", "--json").output)
    assert (updated["title"], updated["priority"]) == ("A2", 1)

    closed = json.loads(
        work_cli("close", "w-1", "w-2", "--reason", "done", "--json").output
    )
    assert [i["status"] for i in closed] == ["closed", "closed"]
    assert work_cli("reopen", "w-2").output.strip() == "reopened w-2"
    assert work_cli("dep", "rm", "w-2", "w-1").exit_code == 0


def test_comment_from_a_file_and_the_comments_command(work_cli, tmp_path: Path):
    work_cli("create", "A")
    note = tmp_path / "note.txt"
    note.write_text("from a file")

    assert work_cli("comment", "w-1", "-f", str(note)).exit_code == 0
    assert work_cli("comment", "w-1", "-f", "-", input="from stdin").exit_code == 0
    assert work_cli("comment", "w-1").exit_code == 1

    listed = json.loads(work_cli("comments", "w-1", "--json").output)
    assert [(c["author"], c["body"]) for c in listed] == [
        ("devon", "from a file"),
        ("devon", "from stdin"),
    ]


@pytest.mark.parametrize(
    "args",
    [
        ("show", "w-9"),
        ("show", "nope"),
        ("close", "w-9"),
        ("create", "x", "--parent", "w-9"),
        ("create", "x", "-p", "7"),
        ("dep", "add", "w-1", "w-1"),
        ("claim", "w-9"),
        ("list", "--status", "weird"),
    ],
)
def test_errors_go_to_stderr_with_exit_code_one(work_cli, args):
    work_cli("create", "A")

    result = work_cli(*args)

    assert result.exit_code == 1
    assert result.output.startswith("tt work:") or "tt work:" in result.output


def test_a_cycle_is_an_error_from_the_command(work_cli):
    work_cli("create", "A")
    work_cli("create", "B", "--dep", "w-1")

    result = work_cli("dep", "add", "w-1", "w-2")

    assert result.exit_code == 1 and "already depends" in result.output


def test_delete_command_needs_confirmation_or_yes(work_cli):
    work_cli("create", "A")
    work_cli("create", "B")

    declined = work_cli("delete", "w-1", input="n\n")
    assert declined.exit_code == 1
    assert "w-1" in work_cli("list").stdout

    done = work_cli("delete", "w-1", "w-2", "--yes")
    assert done.exit_code == 0 and "deleted w-1" in done.stdout
    assert "no work items" in work_cli("list").stdout
    missing = work_cli("delete", "w-9", "--yes")
    assert missing.exit_code == 1 and "no work item w-9" in missing.stderr


def test_delete_command_json_lists_the_deleted_ids(work_cli):
    work_cli("create", "A")

    result = work_cli("delete", "w-1", "--json")

    assert json.loads(result.stdout) == {"deleted": ["w-1"]}


def test_claim_makes_the_item_claimed_and_release_frees_it(work_cli):
    work_cli("create", "A")
    work_cli("create", "B")

    claimed = work_cli("claim", "w-1", "--ttl", "2h")
    assert claimed.output.strip() == "claimed w-1"
    file = json.loads((work_cli.claims / "human.devon.json").read_text())
    assert file["claims"][0]["ref"] == "w-1" and file["ttl_seconds"] == 7200

    listed = json.loads(work_cli("list", "--claimed", "--json").output)
    assert [i["id"] for i in listed] == ["w-1"]
    assert listed[0]["claims"][0]["holder"] == "human.devon"
    assert [
        i["id"] for i in json.loads(work_cli("ready", "--unclaimed", "--json").output)
    ] == ["w-2"]

    assert work_cli("release", "w-1").exit_code == 0
    assert work_cli("release", "w-1").exit_code == 1
    assert json.loads(work_cli("list", "--claimed", "--json").output) == []


def test_prime_is_a_short_block_of_instructions(work_cli):
    result = work_cli("prime")

    assert result.exit_code == 0
    assert 0 < len(result.output.splitlines()) <= 40
    assert "tt work ready --unclaimed" in result.output


def test_work_group_is_registered_without_importing_the_store_or_pydantic_models():
    code = (
        "import sys, toolbelt.cli;"
        "print(any(m.startswith('toolbelt.work_items.') and m != "
        "'toolbelt.work_items.cli' for m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == "False"


# ---- tt task claim / release on a work item -----------------------------------------------


def test_task_claim_and_release_work_for_a_work_item_id(tmp_path: Path):
    items = WorkStore(tmp_path / "work.db", now=lambda: NOW)
    create(items, "A")
    items.close()
    claims = tmp_path / "claims"
    environment = TaskEnvironment(
        now=lambda: NOW,
        claims_dir=lambda: claims,
        db_path=lambda: tmp_path / "stacks.db",
        work_db_path=lambda: tmp_path / "work.db",
        list_worktrees=lambda root: {},
        user=lambda: "devon",
        pause=lambda: None,
    )
    runner = CliRunner()
    app = build_task_typer(lambda: environment)

    assert runner.invoke(app, ["claim", "w-2"]).exit_code == 1
    claimed = runner.invoke(app, ["claim", "w-1"])
    assert claimed.exit_code == 0 and "claimed work item w-1" in claimed.output
    assert "work item w-1" in runner.invoke(app, ["status"]).output
    assert make_board(tmp_path).items()[0].claims[0].holder == "human.devon"

    assert runner.invoke(app, ["release", "w-1"]).exit_code == 0
    assert make_board(tmp_path).items()[0].claims == []


# ---- the API and the live event --------------------------------------------------------------


def make_client(tmp_path: Path):
    app = create_app(
        tracker=lambda: None,
        wall_clock=lambda: NOW,
        claims_dir=lambda: tmp_path / "claims",
        claim_tasks=list,
        work_db_path=lambda: tmp_path / "work.db",
    )
    return TestClient(app)


def test_the_api_lists_every_item_and_one_with_its_comments(tmp_path: Path, store):
    create(store, "Open")
    blocked = create(store, "Waiting", blocked_by=["w-1"])
    store.close_items(["w-1"], reason="done")
    store.add_comment(blocked.id, author="devon", body="hi")
    write_holder(tmp_path / "claims", "agent1", claims=[ref_claim("w-2")])
    client = make_client(tmp_path)

    items = client.get("/api/work").json()["items"]
    assert [(i["id"], i["status"], i["ready"]) for i in items] == [
        ("w-1", "closed", False),
        ("w-2", "open", True),
    ]
    assert items[1]["claims"][0]["holder"] == "agent1"
    assert items[1]["comment_count"] == 1 and items[1]["depends_on"] == [
        {"id": "w-1", "kind": "blocks"}
    ]

    detail = client.get("/api/work/w-2").json()
    assert [c["body"] for c in detail["comments"]] == ["hi"]
    assert client.get("/api/work/w-9").status_code == 404


def test_the_feed_publishes_work_when_the_database_or_a_claim_changes(
    tmp_path: Path, store
):
    create(store, "A")
    hub = EventHub()
    queue = hub.subscribe()
    feed = WorkFeed(board=make_board(tmp_path), hub=hub)

    assert feed.poll() is False  # the baseline
    assert feed.poll() is False and queue.empty()

    create(store, "B")
    assert feed.poll() is True
    event, data = queue.get_nowait()
    assert event == "work" and [i["id"] for i in data["items"]] == ["w-1", "w-2"]

    write_holder(tmp_path / "claims", "agent1", claims=[ref_claim("w-1")])
    assert feed.poll() is True
    assert queue.get_nowait()[1]["items"][0]["claims"][0]["holder"] == "agent1"

    assert feed.poll() is False


def test_a_claim_that_expires_clears_the_item(tmp_path: Path, store):
    create(store, "A")
    write_holder(tmp_path / "claims", "agent1", ttl=30, claims=[ref_claim("w-1")])
    later = NOW + timedelta(minutes=5)
    board = WorkBoard(
        db_path=lambda: tmp_path / "work.db",
        claims_dir=lambda: tmp_path / "claims",
        now=lambda: later,
    )

    assert board.items()[0].claims == []


# ---- the write endpoints -----------------------------------------------------------------------


@pytest.fixture
def writing(tmp_path: Path, store):
    """A client in a live loop (so the background writes finish), the events
    it publishes and the app."""
    app = create_app(
        tracker=lambda: None,
        wall_clock=lambda: NOW,
        claims_dir=lambda: tmp_path / "claims",
        claim_tasks=list,
        work_db_path=lambda: tmp_path / "work.db",
    )
    hub: EventHub = app.state.hub
    queue = hub.subscribe()
    with TestClient(app) as client:
        # The first poll is the baseline: it publishes nothing.
        app.state.work_feed.poll()
        yield client, queue, store


def drain(queue) -> list:
    """The ``work`` and ``work_failed`` events so far (other feeds publish
    their own)."""
    events = []
    while not queue.empty():
        event = queue.get_nowait()
        if event[0].startswith("work"):
            events.append(event)
    return events


def wait_for_event(queue, name: str, timeout: float = 5.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for event, data in drain(queue):
            if event == name:
                return data
        time.sleep(0.02)
    raise AssertionError(f"no {name} event")


def test_post_creates_an_item_and_answers_with_its_id_and_a_work_event(writing):
    client, queue, store = writing

    response = client.post(
        "/api/work",
        json={
            "title": " New ",
            "description": "why",
            "priority": 1,
        },
    )

    assert response.status_code == 202 and response.json() == {"id": "w-1"}
    event = wait_for_event(queue, "work")
    assert [i["id"] for i in event["items"]] == ["w-1"]
    item = by_id(store)["w-1"]
    assert (item.title, item.description, item.priority) == ("New", "why", 1)
    assert item.created_by


def test_post_with_dependencies_and_parent(writing):
    client, _queue, store = writing
    create(store, "Epic")
    create(store, "Blocker")

    response = client.post(
        "/api/work",
        json={"title": "Child", "parent_id": "w-1", "depends_on": ["w-2"]},
    )

    assert response.json() == {"id": "w-3"}
    item = by_id(store)["w-3"]
    assert item.parent_id == "w-1" and item.blocked


@pytest.mark.parametrize(
    "body",
    [
        {"title": "  "},
        {"title": "x", "parent_id": "w-9"},
        {"title": "x", "depends_on": ["w-9"]},
        {"title": "x", "priority": 5},
        {},
    ],
)
def test_post_refuses_bad_bodies_without_creating(writing, body):
    client, queue, store = writing

    assert client.post("/api/work", json=body).status_code == 422
    assert store.items() == []
    assert drain(queue) == []


def test_patch_changes_fields_closes_and_reopens(writing):
    client, queue, store = writing
    create(store, "Old")
    create(store, "Parent")

    response = client.patch(
        "/api/work/w-1",
        json={"title": "New", "priority": 0, "parent_id": "w-2"},
    )
    assert response.status_code == 202 and response.json() == {"id": "w-1"}
    event = wait_for_event(queue, "work")
    item = {i["id"]: i for i in event["items"]}["w-1"]
    assert (item["title"], item["priority"], item["parent_id"]) == ("New", 0, "w-2")

    client.patch(
        "/api/work/w-1",
        json={"status": "closed", "close_reason": "done"},
    )
    event = wait_for_event(queue, "work")
    item = {i["id"]: i for i in event["items"]}["w-1"]
    assert (item["status"], item["close_reason"]) == ("closed", "done")

    client.patch("/api/work/w-1", json={"status": "open", "parent_id": None})
    item = {i["id"]: i for i in wait_for_event(queue, "work")["items"]}["w-1"]
    assert (item["status"], item["parent_id"]) == ("open", None)


def test_patch_refuses_unknown_items_parent_loops_and_bad_values(writing):
    client, queue, store = writing
    create(store, "Epic")
    create(store, "Child", parent_id="w-1")

    assert client.patch("/api/work/w-9", json={"title": "x"}).status_code == 404
    assert client.patch("/api/work/oops", json={"title": "x"}).status_code == 404
    assert client.patch("/api/work/w-1", json={"parent_id": "w-2"}).status_code == 422
    assert client.patch("/api/work/w-1", json={"parent_id": "w-1"}).status_code == 422
    assert client.patch("/api/work/w-1", json={"parent_id": "w-9"}).status_code == 422
    assert client.patch("/api/work/w-1", json={"title": " "}).status_code == 422
    assert client.patch("/api/work/w-1", json={"priority": 9}).status_code == 422
    assert client.patch("/api/work/w-1", json={"status": "done"}).status_code == 422
    assert drain(queue) == []


def test_delete_removes_the_item_and_orphans_its_children(writing):
    client, queue, store = writing
    create(store, "Epic")
    create(store, "Child", parent_id="w-1")

    response = client.delete("/api/work/w-1")

    assert response.status_code == 202 and response.json() == {"id": "w-1"}
    event = wait_for_event(queue, "work")
    assert [(i["id"], i["parent_id"]) for i in event["items"]] == [("w-2", None)]
    assert client.delete("/api/work/w-1").status_code == 404


def test_comment_is_added_and_counted(writing):
    client, queue, store = writing
    create(store, "A")

    response = client.post("/api/work/w-1/comments", json={"body": "hello"})

    assert response.status_code == 202
    assert wait_for_event(queue, "work")["items"][0]["comment_count"] == 1
    assert [c.body for c in store.comments("w-1")] == ["hello"]
    assert client.post("/api/work/w-1/comments", json={"body": " "}).status_code == 422
    assert client.post("/api/work/w-9/comments", json={"body": "x"}).status_code == 404


def test_put_dependencies_replaces_the_blocks_set(writing):
    client, queue, store = writing
    for name in "abc":
        create(store, name)
    store.add_dependency("w-3", "w-1", "blocks")

    response = client.put("/api/work/w-3/dependencies", json={"depends_on": ["w-2"]})

    assert response.status_code == 202
    item = {i["id"]: i for i in wait_for_event(queue, "work")["items"]}["w-3"]
    assert item["depends_on"] == [{"id": "w-2", "kind": "blocks"}]
    assert item["blocked"]


def test_put_dependencies_refuses_cycles_self_edges_and_unknown_ids(writing):
    client, queue, store = writing
    create(store, "a")
    create(store, "b", blocked_by=["w-1"])

    def put(item: str, depends_on: list[str]) -> int:
        return client.put(
            f"/api/work/{item}/dependencies", json={"depends_on": depends_on}
        ).status_code

    assert put("w-1", ["w-1"]) == 422
    assert put("w-1", ["w-2"]) == 422
    assert put("w-1", ["w-9"]) == 422
    assert put("w-9", []) == 404
    assert [d.id for d in by_id(store)["w-2"].depends_on] == ["w-1"]
    assert drain(queue) == []


def test_a_write_that_fails_after_the_answer_publishes_work_failed(writing):
    client, queue, store = writing
    create(store, "A")
    drain(queue)
    # The checks only read, so they pass; the write itself then fails.
    store._conn.execute(
        "CREATE TRIGGER refuse BEFORE UPDATE ON work_item "
        "BEGIN SELECT RAISE(ABORT, 'disk says no'); END"
    )

    response = client.patch("/api/work/w-1", json={"title": "B"})

    assert response.status_code == 202
    failure = wait_for_event(queue, "work_failed")
    assert failure["item_id"] == "w-1" and "disk says no" in failure["reason"]
    assert by_id(store)["w-1"].title == "A"


# ---- chats started from an item ---------------------------------------------------------------


def test_an_items_chats_come_from_the_chats_provider(tmp_path: Path, store):
    from toolbelt.work_items.wire import WorkChat

    create(store, "A")
    create(store, "B")
    chat = WorkChat(
        run_id="r1",
        state="running",
        started_at="2026-10-13T17:00:00+00:00",
        repo="toolbelt",
        branch="devon/a",
        messages=2,
    )
    board = WorkBoard(
        db_path=lambda: tmp_path / "work.db",
        claims_dir=lambda: tmp_path / "claims",
        now=lambda: NOW,
        chats=lambda: {"w-1": [chat]},
    )

    first, second = board.items()

    assert first.chats == [chat] and second.chats == []


def test_chat_on_an_unknown_item_is_404_and_on_a_closed_item_or_unknown_repo_422(
    writing,
):
    client, _queue, store = writing
    create(store, "Open")
    create(store, "Closed")
    store.close_items(["w-2"], reason=None)

    unknown = client.post("/api/work/w-9/chat", json={"repo_id": 1, "text": ""})
    closed = client.post("/api/work/w-2/chat", json={"repo_id": 1, "text": ""})
    no_repo = client.post("/api/work/w-1/chat", json={"repo_id": 99, "text": ""})

    assert unknown.status_code == 404
    assert closed.status_code == 422 and "closed" in closed.json()["detail"]
    assert no_repo.status_code == 422
    assert "99" in no_repo.json()["detail"]


def test_a_chat_that_cannot_start_publishes_work_failed_naming_the_item(
    writing, tmp_path: Path
):
    from toolbelt.git.stack.store import RepoIdentity, StackStore, default_db_path

    client, queue, store = writing
    create(store, "Open")
    checkout = tmp_path / "repo"
    checkout.mkdir()
    stacks = StackStore(default_db_path())
    repo_id = stacks.ensure_repo(
        RepoIdentity(
            git_common_dir=checkout / ".git",
            path=checkout,
            remote_url="git@github.com:o/repo.git",
        )
    )
    stacks.close()

    response = client.post("/api/work/w-1/chat", json={"repo_id": repo_id, "text": ""})

    assert response.status_code == 202 and response.json() == {"id": "w-1"}
    failure = wait_for_event(queue, "work_failed")
    assert failure["item_id"] == "w-1" and failure["reason"]

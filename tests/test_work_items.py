"""Work items (src/toolbelt/work_items, docs/work-items.md): the store, how
claims name items, the `tt work` commands, `tt task` on work item ids, and the
API with its live ``work`` event. The clock, the directories and the acting
user are injected; nothing reads the real ones."""

import json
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
    assert (item.title, item.status, item.priority, item.kind) == (
        "First",
        "open",
        2,
        "task",
    )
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
    epic = create(store, "Epic", kind="epic")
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
        ItemUpdate(title="New", priority=0, external_ref=Change("PLAT-1")),
    )

    assert (changed.title, changed.priority, changed.external_ref) == (
        "New",
        0,
        "PLAT-1",
    )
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
    with pytest.raises(WorkItemError, match="kind"):
        create(store, "x", kind="saga")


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
        "create", "Second", "-p", "P0", "-t", "bug", "--parent", "w-1",
        "--dep", "w-1", "--ref", "PLAT-1", "--json",
    )  # fmt: skip

    item = json.loads(result.output)
    assert (item["id"], item["priority"], item["kind"], item["parent_id"]) == (
        "w-2",
        0,
        "bug",
        "w-1",
    )
    assert item["blocked"] and item["external_ref"] == "PLAT-1"
    assert item["depends_on"] == [{"id": "w-1", "kind": "blocks"}]
    assert set(item) >= {"blocks", "comment_count", "ready", "claims", "created_by"}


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
    assert "waits on w-1" in work_cli("list").output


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
        "--notes",
        "n",
        "--ref",
        "X-1",
    )
    assert work_cli("dep", "add", "w-2", "w-1").exit_code == 0
    updated = json.loads(work_cli("show", "w-1", "--json").output)
    assert (updated["title"], updated["priority"], updated["notes"]) == ("A2", 1, "n")
    work_cli("update", "w-1", "--ref", "none")
    assert json.loads(work_cli("show", "w-1", "--json").output)["external_ref"] is None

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

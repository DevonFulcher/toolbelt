"""Starting an agent chat from a Tasks-page work item."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from toolbelt.autonomous_agents.dispatcher import Decision
from toolbelt.autonomous_agents.eligibility import Reason
from toolbelt.autonomous_agents.limits import WORK
from toolbelt.autonomous_agents.work_chat import (
    ChatRepo,
    WorkChatRefused,
    WorkChatStarter,
    branch_name_for,
    prompt_for,
)
from toolbelt.git.stack.store import RepoIdentity, StackStore
from toolbelt.work_items.model import WorkItemError
from toolbelt.work_items.store import WorkStore

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        *,
        blockers: list[Reason] | None = None,
        signed_in: bool = True,
        problem: str | None = None,
    ):
        self.work_db = tmp_path / "work.db"
        self.db = tmp_path / "stacks.db"
        checkout = tmp_path / "toolbelt"
        checkout.mkdir()
        stacks = StackStore(self.db)
        self.repo_id = stacks.ensure_repo(
            RepoIdentity(
                git_common_dir=checkout / ".git",
                path=checkout,
                remote_url="git@github.com:o/toolbelt.git",
            )
        )
        stacks.set_parent(self.repo_id, "devon/the-branch", "main")
        stacks.close()
        work = WorkStore(self.work_db)
        self.blocker = work.create("Write the parser", created_by="devon")
        self.item = work.create(
            "Add the CLI",
            created_by="devon",
            description="Wire `tt parse`.",
            blocked_by=[str(self.blocker.id)],
        )
        work.add_comment(str(self.item.id), author="devon", body="Use typer.")
        work.close()
        self.started: list[tuple[Decision, str]] = []
        self.appended: list[tuple[Path, str, str]] = []

        def append_branch(path: Path, name: str, task_key: str):
            self.appended.append((path, name, task_key))
            return tmp_path / "wt", "devon/the-branch"

        async def start(decision: Decision, item_id: str) -> str:
            self.started.append((decision, item_id))
            return "run-1"

        self.starter = WorkChatStarter(
            work_db_path=lambda: self.work_db,
            db_path=lambda: self.db,
            repos=lambda: [ChatRepo(id=self.repo_id, name="toolbelt", path=checkout)],
            blockers=lambda: blockers or [],
            signed_in=lambda: signed_in,
            checkout_problem=lambda path: problem,
            append_branch=append_branch,
            head_sha=lambda worktree: "abc123",
            start=start,
            wall_clock=lambda: NOW,
        )


def start(rig: Rig, text: str = "") -> str:
    return asyncio.run(rig.starter.start(str(rig.item.id), rig.repo_id, text))


def test_a_chat_gets_a_worktree_off_the_default_branch_and_a_work_run(tmp_path):
    rig = Rig(tmp_path)

    assert start(rig) == "run-1"

    ((decision, item_id),) = rig.started
    assert item_id == str(rig.item.id)
    assert (decision.trigger, decision.branch, decision.base_ref) == (
        WORK,
        "devon/the-branch",
        "main",
    )
    assert decision.work_item_id == str(rig.item.id)
    assert rig.appended[0][1] == branch_name_for(rig.item)
    assert rig.appended[0][2] == str(rig.item.id)


def test_the_first_prompt_has_title_description_dependencies_comments_and_text(
    tmp_path,
):
    rig = Rig(tmp_path)

    start(rig, "Start with the flags.")

    brief = rig.started[0][0].brief or ""
    for expected in ("Add the CLI", "Wire `tt parse`.", "Write the parser"):
        assert expected in brief
    assert "Start with the flags." in brief


def test_an_empty_first_message_is_the_default(tmp_path):
    rig = Rig(tmp_path)
    item = WorkStore(rig.work_db).get(str(rig.item.id))

    assert "Work on this task" in prompt_for(item, {}, "")


def test_a_closed_item_is_refused(tmp_path):
    rig = Rig(tmp_path)
    work = WorkStore(rig.work_db)
    work.close_items([str(rig.item.id)], reason="done")
    work.close()

    with pytest.raises(WorkChatRefused, match="closed"):
        start(rig)
    assert rig.started == []


def test_an_unknown_item_and_repo_are_refused(tmp_path):
    rig = Rig(tmp_path)

    with pytest.raises(WorkItemError):
        asyncio.run(rig.starter.start("w-999", rig.repo_id, ""))
    with pytest.raises(WorkChatRefused, match="no registered repo"):
        asyncio.run(rig.starter.start(str(rig.item.id), 999, ""))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"blockers": [Reason("hard_stop", "Spend limit reached.")]}, "Spend limit"),
        ({"signed_in": False}, "not signed in"),
        ({"problem": "it is dirty"}, "it is dirty"),
    ],
)
def test_a_blocked_start_makes_no_worktree(tmp_path, kwargs, message):
    rig = Rig(tmp_path, **kwargs)

    with pytest.raises(WorkChatRefused, match=message):
        start(rig)
    assert rig.appended == []
    assert rig.started == []

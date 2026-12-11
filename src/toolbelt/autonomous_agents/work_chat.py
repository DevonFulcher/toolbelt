"""Starts an agent chat from a work item (``docs/work-items.md``).

A work item has no repo, so the user picks one. The chat gets a worktree made
for it with ``toolbelt git append`` (a stacked branch of the repo's default
branch, with the item's id as its task, so the claim ref naming the item
resolves to the branch and to every branch made later for the same item), and
an agent session there that is a chat from its first message on: it continues
with ``AgentRunner.chat`` like any run's session.

The steps that touch git are arguments, so tests never touch git or a model.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from toolbelt.autonomous_agents.dispatcher import Decision
from toolbelt.autonomous_agents.eligibility import Reason
from toolbelt.autonomous_agents.limits import WORK
from toolbelt.git.stack.store import StackStore
from toolbelt.work_items.model import WorkItemRecord
from toolbelt.work_items.store import WorkStore

DEFAULT_FIRST_MESSAGE = "Work on this task."
_SLUG = re.compile(r"[^a-z0-9]+")


class WorkChatRefused(Exception):
    """The chat could not be started: the message says why, for the item."""


@dataclass(frozen=True)
class ChatRepo:
    id: int
    name: str
    path: Path


def branch_name_for(item: WorkItemRecord) -> str:
    """A bare name for the item's branch (``toolbelt git append`` adds the
    prefix): ``w-3-fix-the-retry-loop``."""
    words = _SLUG.sub("-", item.title.lower()).strip("-")[:40].strip("-")
    return f"{item.id}-{words}" if words else str(item.id)


def prompt_for(item: WorkItemRecord, titles: dict[str, str], text: str) -> str:
    """The first message: the user's ``text`` and the item with everything the
    agent needs to start (``titles``: the title of each item, for its
    dependencies)."""
    lines = [
        text.strip() or DEFAULT_FIRST_MESSAGE,
        "",
        f"## Task {item.id}: {item.title}",
        f"Priority P{item.priority}; {item.status}.",
    ]
    if item.description.strip():
        lines += ["", item.description.strip()]
    if item.depends_on:
        lines += ["", "Depends on:"]
        lines += [
            f"- {d.id} ({d.kind}): {titles.get(str(d.id), '?')}"
            for d in item.depends_on
        ]
    return "\n".join(lines)


class WorkChatStarter:
    def __init__(
        self,
        *,
        work_db_path: Callable[[], Path],
        db_path: Callable[[], Path],
        repos: Callable[[], list[ChatRepo]],
        blockers: Callable[[], list[Reason]],
        signed_in: Callable[[], bool],
        checkout_problem: Callable[[Path], str | None],
        append_branch: Callable[[Path, str, str], tuple[Path, str]],
        head_sha: Callable[[Path], str],
        start: Callable[[Decision, str], Awaitable[str]],
        wall_clock: Callable[[], datetime],
    ) -> None:
        self._work_db_path = work_db_path
        self._db_path = db_path
        self._repos = repos
        self._blockers = blockers
        self._signed_in = signed_in
        self._checkout_problem = checkout_problem
        self._append_branch = append_branch
        self._head_sha = head_sha
        self._start = start
        self._wall_clock = wall_clock
        self._starting: set[str] = set()

    def check(self, item_id: str, repo_id: int) -> tuple[WorkItemRecord, ChatRepo]:
        """What is cheap to check before answering ``202``. Raises
        ``WorkItemError`` for an unknown item and ``WorkChatRefused`` for the
        rest."""
        store = WorkStore(self._work_db_path())
        try:
            item = store.get(item_id)
        finally:
            store.close()
        if item.status != "open":
            raise WorkChatRefused(f"{item.id} is closed: reopen it first.")
        repo = next((r for r in self._repos() if r.id == repo_id), None)
        if repo is None:
            raise WorkChatRefused(f"no registered repo has the id {repo_id}.")
        return item, repo

    def _titles(self) -> dict[str, str]:
        store = WorkStore(self._work_db_path())
        try:
            return {str(r.id): r.title for r in store.items()}
        finally:
            store.close()

    def _refusal(self, repo: ChatRepo) -> str | None:
        blocker = next((b for b in self._blockers()), None)
        if blocker is not None:
            return blocker.text
        if not self._signed_in():
            return "Claude is not signed in: run `claude auth login`."
        problem = self._checkout_problem(repo.path)
        if problem is not None:
            return (
                f"{repo.name} cannot be branched from now: {problem}. "
                "A chat's worktree is made from the repo's default branch."
            )
        return None

    def _tracked(self, repo: ChatRepo, branch: str) -> tuple[str, str | None]:
        """The task id and stack parent of the branch just made."""
        store = StackStore(self._db_path())
        try:
            facts = next(
                (
                    t
                    for t in store.tracked_branch_facts()
                    if t.repo_id == repo.id and t.name == branch
                ),
                None,
            )
            base = store.get_parent(repo.id, branch)
        finally:
            store.close()
        if facts is None:
            raise WorkChatRefused(f"branch {branch} is not tracked after it was made")
        return facts.task_id, base

    async def start(self, item_id: str, repo_id: int, text: str) -> str:
        """Makes the worktree and starts the chat's first run; returns its id.
        Raises ``WorkChatRefused`` (or ``WorkItemError``) with the reason."""
        item, repo = await asyncio.to_thread(self.check, item_id, repo_id)
        key = f"{item.id}:{repo.id}"
        if key in self._starting:
            raise WorkChatRefused("a chat for this item is being started already.")
        self._starting.add(key)
        try:
            refusal = await asyncio.to_thread(self._refusal, repo)
            if refusal is not None:
                raise WorkChatRefused(refusal)
            titles = await asyncio.to_thread(self._titles)
            try:
                worktree, branch = await asyncio.to_thread(
                    self._append_branch, repo.path, branch_name_for(item), str(item.id)
                )
            except Exception as error:
                raise WorkChatRefused(str(error)) from error
            task_id, base = await asyncio.to_thread(self._tracked, repo, branch)
            decision = Decision(
                task_id=task_id,
                repo_id=repo.id,
                repo=repo.name,
                branch=branch,
                trigger=WORK,
                reason=None,
                head_sha=await asyncio.to_thread(self._head_sha, worktree),
                decided_at=self._wall_clock(),
                base_ref=base,
                worktree=worktree,
                brief=prompt_for(item, titles, text),
                work_item_id=str(item.id),
            )
            return await self._start(decision, str(item.id))
        finally:
            self._starting.discard(key)

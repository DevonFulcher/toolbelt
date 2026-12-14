"""``DispatcherChat``: which session a comment continues, and when (through
fakes of the dispatcher, the runner and the conversation feed)."""

import asyncio
import functools
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from toolbelt.autonomous_agents.dispatcher import OverrideRefused, Reason
from toolbelt.git.stack.store import AgentRun, StackStore
from toolbelt.ui.personal_review import ReviewRefused
from toolbelt.ui.review_ask import DispatcherChat

NOW = datetime(2026, 10, 13, 17, 0, tzinfo=UTC)


class FakeDispatcher:
    def __init__(self) -> None:
        self.chats: list[tuple[str, str]] = []
        self.begun: list[tuple[int, str, str]] = []
        self.refuse: Reason | None = None

    async def chat_now(self, prior: AgentRun, text: str) -> str:
        if self.refuse is not None:
            raise OverrideRefused(self.refuse)
        self.chats.append((prior.run_id, text))
        return "new-run"

    async def begin_chat(self, repo_id: int, branch: str, text: str) -> str:
        if self.refuse is not None:
            raise OverrideRefused(self.refuse)
        self.begun.append((repo_id, branch, text))
        return "first-run"


class FakeRunner:
    def __init__(self) -> None:
        self.running: dict[str, asyncio.Task[None]] = {}


class FakeConversations:
    """A session's latest run is the newest of the runs that share its id."""

    def __init__(self, db: Path) -> None:
        self._db = db

    def latest_run_of_session(self, run_id: str) -> tuple[AgentRun, None] | None:
        store = StackStore(self._db)
        try:
            run = store.agent_run(run_id)
            assert run is not None
            runs = [r for r in store.agent_runs() if r.session_id == run.session_id]
            return max(runs, key=lambda r: r.started_at), None
        finally:
            store.close()


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "stack.db"
        self.dispatcher = FakeDispatcher()
        self.runner = FakeRunner()
        self.chat = DispatcherChat(
            dispatcher=self.dispatcher,  # type: ignore[arg-type]
            runner=self.runner,  # type: ignore[arg-type]
            conversations=FakeConversations(self.db),  # type: ignore[arg-type]
            open_store=lambda: StackStore(self.db),
        )
        self.minutes = 0

    def run(self, branch: str = "devon/a", session: str | None = "s1", **fields):
        self.minutes += 1
        store = StackStore(self.db)
        try:
            run_id = store.start_agent_run(
                task_id="t1",
                repo_id=1,
                branch=branch,
                trigger=fields.pop("trigger", "validate"),
                head_sha="abc",
                model="m",
                at=NOW + timedelta(minutes=self.minutes),
                session_id=session,
            )
            if fields.get("state", "succeeded") != "running":
                store.finish_agent_run(
                    run_id,
                    state="succeeded",
                    ended_at=NOW + timedelta(minutes=self.minutes, seconds=30),
                    session_id=session,
                    summary="Done.",
                )
            return run_id
        finally:
            store.close()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def on_a_loop(test: Callable[[Rig], Awaitable[None]]) -> Callable[[Rig], None]:
    @functools.wraps(test)
    def wrapper(rig: Rig) -> None:
        asyncio.run(test(rig))

    return wrapper


@on_a_loop
async def test_a_comment_continues_the_branchs_newest_session(rig) -> None:
    rig.run(session="old")
    newest = rig.run(session="new")
    rig.run(branch="devon/other", session="other")

    assert await rig.chat.send(1, "devon/a", "Why?") == "new-run"

    assert rig.dispatcher.chats == [(newest, "Why?")]


@on_a_loop
async def test_the_first_comment_on_a_branch_with_no_session_starts_one(rig) -> None:
    rig.run(session=None)
    rig.run(trigger="propose", session="p")
    assert not rig.chat.has_session(1, "devon/a")

    assert await rig.chat.send(1, "devon/a", "Why?") == "first-run"

    assert rig.dispatcher.begun == [(1, "devon/a", "Why?")]
    assert rig.dispatcher.chats == []


@on_a_loop
async def test_the_second_comment_resumes_the_session_the_first_started(rig) -> None:
    first = rig.run(trigger="review", session="s")
    assert rig.chat.has_session(1, "devon/a")

    await rig.chat.send(1, "devon/a", "And this?")

    assert rig.dispatcher.chats == [(first, "And this?")]
    assert rig.dispatcher.begun == []


@on_a_loop
async def test_a_refusal_to_start_the_first_session_is_the_reason_shown(rig) -> None:
    rig.dispatcher.refuse = Reason("working", "An agent is working on this now.")

    with pytest.raises(ReviewRefused, match="An agent is working on this now."):
        await rig.chat.send(1, "devon/a", "Why?")


@on_a_loop
async def test_what_makes_the_chat_unsafe_is_the_reason_shown(rig) -> None:
    rig.run()
    rig.dispatcher.refuse = Reason("claimed", "A person holds this task.")

    with pytest.raises(ReviewRefused, match="A person holds this task."):
        await rig.chat.send(1, "devon/a", "Why?")


@on_a_loop
async def test_a_comment_waits_for_the_working_run_of_the_session(rig) -> None:
    working = rig.run(state="running")
    release = asyncio.Event()

    async def run() -> None:
        await release.wait()

    task = asyncio.create_task(run())
    rig.runner.running[working] = task
    task.add_done_callback(lambda _t: rig.runner.running.pop(working, None))

    sending = asyncio.create_task(rig.chat.send(1, "devon/a", "Why?"))
    await asyncio.sleep(0.05)
    assert rig.dispatcher.chats == []

    store = StackStore(rig.db)
    store.finish_agent_run(
        working,
        state="succeeded",
        ended_at=NOW + timedelta(hours=1),
        session_id="s1",
        summary="Done.",
    )
    store.close()
    release.set()

    assert await sending == "new-run"
    assert rig.dispatcher.chats == [(working, "Why?")]

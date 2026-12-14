"""Sending the Review view's comments to an agent.

A comment is for an agent to answer, so writing one sends it: ``ReviewAsker``
continues the branch's latest agent session with a message that says where the
comment is, the lines it is on and what it says (the same path as a message
sent in a run's chat: a new run resumes the session). A branch no agent has
worked on has no session: its first comment starts one, a new run in the
branch's worktree with the comment as its first message. The work is in the
background (see ``docs/async-ui.md``): the comment reads ``sending`` (or
``starting``, when it starts the branch's session) until its run is recorded, ``working`` while the run works, then ``answered`` (the run's
summary is the reply) or ``failed`` with the reason, and a ``review_comment``
event tells the page each time one of them changes.

Comments of a branch go one at a time: a session is continued only while no run
of it is working, so a comment written meanwhile waits for the run in front of
it.
"""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from toolbelt.autonomous_agents.dispatcher import Dispatcher, OverrideRefused
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.git.stack.store import AgentRun, StackStore
from toolbelt.logger import logger
from toolbelt.ui.conversation_feed import CONTINUABLE, ConversationFeed
from toolbelt.ui.personal_review import BranchKey, ReviewRefused
from toolbelt.ui.review_comments import SentComment
from toolbelt.ui.review_submit import ReviewComments, location

type AskState = Literal["sending", "starting", "working", "answered", "failed"]


@dataclass(frozen=True)
class AskStatus:
    """Where a comment is on its way to an answer."""

    state: AskState
    #: The agent's answer, once ``answered``.
    reply: str | None = None
    #: Why it ``failed``.
    error: str | None = None


class BranchChat(Protocol):
    """The branch's agent session, as the comments need it."""

    def has_session(self, repo_id: int, branch: str) -> bool:
        """Whether an agent has a session on the branch to continue. Blocking."""
        ...

    async def send(self, repo_id: int, branch: str, text: str) -> str:
        """Continues the branch's latest session with ``text`` once no run of it
        is working (a branch with none gets a new session that starts with
        ``text``), and returns the id of the run that answers. Raises
        ``ReviewRefused`` (its reason is shown as is) when it cannot."""
        ...

    async def finished(self, run_id: str) -> None:
        """Returns when the run is no longer working."""
        ...

    def run_of(self, run_id: str) -> AgentRun | None:
        """The run's record. Blocking."""
        ...


class DispatcherChat:
    """``BranchChat`` through the agent dispatcher, as a message sent in a run's
    chat goes."""

    def __init__(
        self,
        *,
        dispatcher: Dispatcher,
        runner: AgentRunner,
        conversations: ConversationFeed,
        open_store: Callable[[], StackStore],
    ) -> None:
        self._dispatcher = dispatcher
        self._runner = runner
        self._conversations = conversations
        self._open_store = open_store

    def _newest_session_run(self, repo_id: int, branch: str) -> AgentRun | None:
        store = self._open_store()
        try:
            newest = next(
                (
                    run
                    for run in store.agent_runs()
                    if (run.repo_id, run.branch) == (repo_id, branch)
                    and run.session_id is not None
                    and run.trigger in CONTINUABLE
                ),
                None,
            )
        finally:
            store.close()
        if newest is None:
            return None
        found = self._conversations.latest_run_of_session(newest.run_id)
        return None if found is None else found[0]

    def has_session(self, repo_id: int, branch: str) -> bool:
        return self._newest_session_run(repo_id, branch) is not None

    async def send(self, repo_id: int, branch: str, text: str) -> str:
        while True:
            prior = await asyncio.to_thread(self._newest_session_run, repo_id, branch)
            if prior is None:
                try:
                    return await self._dispatcher.begin_chat(repo_id, branch, text)
                except OverrideRefused as refused:
                    raise ReviewRefused(refused.reason.text) from refused
            working = self._runner.running.get(prior.run_id)
            if working is None:
                break
            await asyncio.wait([working])
        try:
            run_id = await self._dispatcher.chat_now(prior, text)
        except OverrideRefused as refused:
            raise ReviewRefused(refused.reason.text) from refused
        assert run_id is not None
        return run_id

    async def finished(self, run_id: str) -> None:
        working = self._runner.running.get(run_id)
        if working is not None:
            await asyncio.wait([working])

    def run_of(self, run_id: str) -> AgentRun | None:
        store = self._open_store()
        try:
            return store.agent_run(run_id)
        finally:
            store.close()


def prompt(comment: SentComment) -> str:
    """What the agent is told: where the comment is, the code it is on and what
    it says."""
    where = location(comment)
    quoted = (
        f"The lines it is on:\n```\n{comment.line_text}\n```\n\n"
        if comment.side != "file"
        else ""
    )
    return (
        "I am reviewing this branch's diff and left a comment. Answer it. "
        "Change code only if the comment asks for a change.\n\n"
        "The old side is the file as it was before this branch's changes; the new "
        "side is the file now.\n\n"
        f"Comment on {where}\n\n{quoted}Comment: {comment.body}"
    )


class ReviewAsker:
    """Sends comments to the branch's agent in the background and says where
    each is."""

    def __init__(
        self,
        *,
        comments: ReviewComments,
        chat: BranchChat,
        publish: Callable[[dict], None],
    ) -> None:
        """``publish`` sends a ``review_comment`` event's fields to the page."""
        self._comments = comments
        self._chat = chat
        self._publish = publish
        #: The comments being sent, which have no run yet.
        self._sending: set[int] = set()
        #: The part of ``_sending`` that starts the branch's session.
        self._starting: set[int] = set()
        self._locks: defaultdict[BranchKey, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._tasks: set[asyncio.Task[None]] = set()

    def ask(self, comment: SentComment) -> None:
        """Starts sending a stored comment (state ``sending``)."""
        self._sending.add(comment.id)
        task = asyncio.create_task(self._send(comment))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def status(self, comment: SentComment) -> AskStatus:
        """Where the comment is. Reads the run's record, so blocking."""
        match comment.state:
            case "sending" if comment.id in self._starting:
                return AskStatus("starting")
            case "sending" if comment.id in self._sending:
                return AskStatus("sending")
            case "sending":
                return AskStatus(
                    "failed", error="Toolbelt restarted before this was sent."
                )
            case "failed":
                return AskStatus("failed", error=comment.error)
            case "sent" if comment.run_id is not None:
                run = self._chat.run_of(comment.run_id)
                if run is None:
                    return AskStatus("failed", error="The agent's run is gone.")
                match run.state:
                    case "running":
                        return AskStatus("working")
                    case "succeeded":
                        return AskStatus("answered", reply=run.summary)
                    case _:
                        return AskStatus(
                            "failed",
                            error=run.error or f"The agent's run {run.state}.",
                        )
            case _:
                raise ValueError(comment.state)

    def _changed(self, comment: SentComment) -> None:
        self._publish({"repo_id": comment.repo_id, "head": comment.head})

    async def _send(self, comment: SentComment) -> None:
        self._changed(comment)
        async with self._locks[(comment.repo_id, comment.head)]:
            try:
                if not await asyncio.to_thread(
                    self._chat.has_session, comment.repo_id, comment.head
                ):
                    self._starting.add(comment.id)
                    self._changed(comment)
                run_id = await self._chat.send(
                    comment.repo_id, comment.head, prompt(comment)
                )
                await asyncio.to_thread(
                    self._comments.mark, comment.id, "sent", run_id=run_id
                )
            except Exception as error:  # noqa: BLE001 - shown on the comment
                if not isinstance(error, ReviewRefused):
                    logger.exception(
                        "sending a review comment on %s failed", comment.head
                    )
                await asyncio.to_thread(
                    self._comments.mark,
                    comment.id,
                    "failed",
                    error=str(error) or type(error).__name__,
                )
                return
            finally:
                self._sending.discard(comment.id)
                self._starting.discard(comment.id)
                self._changed(comment)
            await self._chat.finished(run_id)
        self._changed(comment)

    async def idle(self) -> None:
        """Returns when no comment is being sent or waited on."""
        while self._tasks:
            await asyncio.gather(*self._tasks)

"""Starts the act agent: it carries out the recommendation of a Self finding.

It is a chat from its first message (an ``act`` run of the shared
``AgentRunner``: it may read and change files and run commands, uses the user's
own settings, follows the repo's rules, and stops with a short report), so the
user steers it from the run's chat page like a ``work`` chat. Unlike a work
chat it belongs to no branch and no repo: it starts in ``ACT_WORKDIR``.

Only the Act on this button starts it (``POST /api/self/findings/{id}/act``);
no feed does. The run that acted on a finding is kept on the finding
(``self_findings.act_run_id``); the run itself is in ``agent_runs`` with its
trigger ``act``.
"""

import asyncio
import dataclasses
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import toolbelt
from toolbelt.autonomous_agents.dispatcher import Decision
from toolbelt.autonomous_agents.eligibility import MANUAL_IGNORES, Reason
from toolbelt.autonomous_agents.limits import ACT
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.git.stack.store import AgentRun, StackStore
from toolbelt.logger import logger
from toolbelt.self_review.model import Finding

#: Where an act run starts, and so which repo's CLAUDE.md applies first: the
#: toolbelt checkout this code runs from. The recommendation may concern
#: toolbelt itself (its instructions, limits, code) or the user's own
#: configuration; the agent may go beyond this directory when it needs to. To
#: start somewhere else, change this one path (``create_app`` takes it as
#: ``act_workdir``).
ACT_WORKDIR = Path(toolbelt.__file__).resolve().parents[2]
#: The task id of every act run: they belong to no branch.
ACT_TASK = "self-act"
#: The runs after which a finding may be acted on again: the last one did not
#: finish what it was asked to.
RETRYABLE_STATES = ("failed", "stopped", "timed_out")


def act_prompt(finding: Finding) -> str:
    """The first message: the recommendation, with the finding it follows
    from."""
    content = dataclasses.asdict(finding.content)
    recommendation = str(content.pop("recommendation"))
    lines = ["Carry out this recommendation from the Self review.", ""]
    for name, value in content.items():
        lines.append(f"## {name.replace('_', ' ').capitalize()}")
        if isinstance(value, tuple):
            lines.extend(f"- {item}" for item in value)
        else:
            lines.append(str(value))
        lines.append("")
    lines += ["## Recommendation to carry out", recommendation]
    return "\n".join(lines)


class ActRunner:
    def __init__(
        self,
        *,
        runner: AgentRunner,
        db_path: Callable[[], Path],
        workdir: Callable[[], Path],
        blockers: Callable[[], list[Reason]],
        wall_clock: Callable[[], datetime],
    ) -> None:
        self._runner = runner
        self._db_path = db_path
        self._workdir = workdir
        self._blockers = blockers
        self._wall_clock = wall_clock
        #: Findings whose run is being recorded.
        self._starting: set[str] = set()
        #: Called with a run's id and the reason a message to it failed.
        self.on_message_failed: Callable[[str, str], None] | None = None
        self._chats: set[asyncio.Task[None]] = set()

    def _decision(self) -> Decision:
        return Decision(
            task_id=ACT_TASK,
            repo_id=0,
            repo="",
            branch="",
            trigger=ACT,
            reason=None,
            head_sha="",
            decided_at=self._wall_clock(),
            worktree=self._workdir(),
        )

    def blocker(self) -> str | None:
        """Why no act run may start or continue now (``None``: none is held
        back): the agents' shared blockers, except the ones a person starting a
        run by hand gets past."""
        blocker = next(
            (b for b in self._blockers() if b.code not in MANUAL_IGNORES), None
        )
        return blocker.text if blocker else None

    def refusal(self, finding_id: str) -> str | None:
        """Why the finding may not be acted on now (``None``: it may). Blocking:
        it reads the database. One act run works at a time: they share a
        checkout."""
        if self._starting:
            return "An act run is working already."
        store = StackStore(self._db_path())
        try:
            if store.get_finding(finding_id) is None:
                return "There is no such finding."
            if any(
                r.trigger == ACT and r.state == "running" for r in store.agent_runs()
            ):
                return "An act run is working already."
            last = store.finding_act_run(finding_id)
        finally:
            store.close()
        if last is not None and last.state not in RETRYABLE_STATES:
            return "This finding was acted on already."
        return self.blocker()

    async def start(self, finding_id: str) -> str:
        """Records the run, starts it in the background and keeps it on the
        finding. Returns the run's id. The caller has checked ``refusal``."""
        self._starting.add(finding_id)
        try:
            finding = await asyncio.to_thread(self._finding, finding_id)
            decision = dataclasses.replace(self._decision(), brief=act_prompt(finding))
            run_id = await self._runner.start(decision)
            await asyncio.to_thread(self._link, finding_id, run_id)
            return run_id
        finally:
            self._starting.discard(finding_id)

    def _finding(self, finding_id: str) -> Finding:
        store = StackStore(self._db_path())
        try:
            finding = store.get_finding(finding_id)
        finally:
            store.close()
        assert finding is not None, finding_id
        return finding

    def _link(self, finding_id: str, run_id: str) -> None:
        store = StackStore(self._db_path())
        try:
            store.set_finding_act_run(finding_id, run_id)
        finally:
            store.close()

    def request_chat(self, prior: AgentRun, text: str) -> None:
        """Continues the act run's session with the user's ``text`` in the
        background (``prior`` is the session's latest run): the new run appears
        when it is recorded, and a failure goes to ``on_message_failed``."""
        task = asyncio.create_task(self._chat(prior, text))
        self._chats.add(task)
        task.add_done_callback(self._chats.discard)

    async def _chat(self, prior: AgentRun, text: str) -> None:
        try:
            await self._runner.chat(text, self._decision(), prior)
        except Exception as error:  # noqa: BLE001 - shown in the chat
            logger.exception("sending a message to %s failed", prior.run_id)
            if self.on_message_failed is not None:
                self.on_message_failed(
                    prior.run_id, f"Could not send the message: {error}"
                )

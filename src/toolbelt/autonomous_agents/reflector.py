"""Runs the self-review agent: one Claude Agent SDK ``query`` with no tools that
turns the last day's transcripts (pre-digested by ``self_review.digest``) into
a finding about how the user worked with agents. Its run is recorded like any
agent's (trigger ``reflect``, no task), so it counts toward the spend limits
and shows on the Agents page.

A day with no sessions records a succeeded run and no finding, without asking
a model. ``query`` is injectable so tests never start a model.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

lazy from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage
lazy from claude_agent_sdk import query as sdk_query

from toolbelt.autonomous_agents.instructions import report_summary
from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.proposer import DISALLOWED_TOOLS
from toolbelt.autonomous_agents.runner import (
    SUMMARY_LIMIT,
    AgentRunner,
    Query,
    _is_auth_failure,
    _Spend,
)
from toolbelt.git.stack.store import StackStore
from toolbelt.logger import logger
from toolbelt.self_review.digest import (
    DEFAULT_MAX_CHARS,
    REFLECT_TRIGGER,
    TranscriptDigester,
)
from toolbelt.self_review.instructions import build_reflect_instructions
from toolbelt.self_review.model import Finding, FindingContent, InvalidFinding
from toolbelt.token_spend.transcripts import tokens_of

REFLECT = REFLECT_TRIGGER
#: The task id of every self-review run: they belong to no branch.
REFLECT_TASK = "self"
#: The span a review covers, and how often one runs.
WINDOW = timedelta(hours=24)
#: Tools the agent never gets (it has none to begin with).
REFLECT_DISALLOWED_TOOLS = DISALLOWED_TOOLS


class ReflectRunner:
    def __init__(
        self,
        *,
        db_path: Callable[[], Path],
        workdir: Callable[[], Path],
        projects: Callable[[], Path],
        limits: AgentLimits,
        wall_clock: Callable[[], datetime],
        query: Query | None = None,
    ) -> None:
        self._db_path = db_path
        self._workdir = workdir
        self._projects = projects
        self._limits = limits
        self._wall_clock = wall_clock
        self._query = query
        self.running: asyncio.Task[None] | None = None
        self.on_change: Callable[[], None] | None = None

    def _store(self) -> StackStore:
        return StackStore(self._db_path())

    async def start(self) -> str:
        now = self._wall_clock()

        def create() -> str:
            store = self._store()
            try:
                return store.start_agent_run(
                    task_id=REFLECT_TASK,
                    repo_id=0,
                    branch="",
                    trigger=REFLECT,
                    head_sha="",
                    model=self._limits.reflect_model,
                    at=now,
                )
            finally:
                store.close()

        run_id = await asyncio.to_thread(create)
        task = asyncio.create_task(self._run(run_id, now))
        self.running = task
        task.add_done_callback(lambda _t: setattr(self, "running", None))
        if self.on_change is not None:
            self.on_change()
        return run_id

    def _digest(self, end: datetime) -> tuple[str, str] | None:
        """The period and the digest text, or ``None`` when nothing happened."""
        start = end - WINDOW
        store = self._store()
        try:
            runs = store.agent_runs(since=start)
        finally:
            store.close()
        digest = TranscriptDigester(projects=self._projects(), runs=runs).digest(
            start, end
        )
        if digest.is_empty():
            return None
        period = f"{start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC"
        return period, digest.render(DEFAULT_MAX_CHARS)

    async def _run(self, run_id: str, started: datetime) -> None:
        spend = _Spend()
        result: Any = None
        state = "failed"
        error: str | None = "the run ended without a result"
        summary: str | None = None
        try:
            found = await asyncio.to_thread(self._digest, started.astimezone(UTC))
            if found is None:
                state, error = "succeeded", None
                summary = "No agent sessions in the last 24 hours: no finding."
            else:
                period, text = found
                workdir = self._workdir()
                workdir.mkdir(parents=True, exist_ok=True)
                options = ClaudeAgentOptions(
                    model=self._limits.reflect_model,
                    cwd=str(workdir),
                    max_turns=self._limits.reflect_run_turns,
                    max_budget_usd=self._limits.reflect_run_usd,
                    disallowed_tools=REFLECT_DISALLOWED_TOOLS,
                    setting_sources=[],
                    system_prompt=build_reflect_instructions(period),
                )
                async with asyncio.timeout(self._limits.reflect_timeout_seconds):
                    async for message in (self._query or sdk_query)(
                        prompt=text, options=options
                    ):
                        if isinstance(message, AssistantMessage):
                            spend.add(message)
                        elif isinstance(message, ResultMessage):
                            result = message
                state, error = AgentRunner._classify(result)
                if state == "succeeded":
                    final = result.result or ""
                    content = FindingContent.from_report(final)
                    await asyncio.to_thread(
                        self._store_finding, run_id, content, started
                    )
                    summary = report_summary(final)
        except InvalidFinding as invalid:
            state, error = "failed", f"the report is not a finding: {invalid}"
        except TimeoutError:
            state, error = "timed_out", "ran too long"
        except asyncio.CancelledError:
            state, error = "stopped", "stopped by request"
        except Exception as failure:  # noqa: BLE001 - recorded on the run
            logger.exception("a self-review run failed")
            text = f"{type(failure).__name__}: {failure}"
            state = "failed"
            error = (
                "Claude is not signed in: run `claude auth login`. " + text
                if _is_auth_failure(text)
                else text
            )
        finally:
            await asyncio.shield(
                asyncio.to_thread(
                    self._finish, run_id, state, error, result, spend, summary
                )
            )
            if self.on_change is not None:
                self.on_change()

    def _store_finding(
        self, run_id: str, content: FindingContent, at: datetime
    ) -> None:
        store = self._store()
        try:
            store.add_finding(
                Finding(
                    id=uuid.uuid4().hex,
                    created_at=at.astimezone(UTC).isoformat(),
                    content=content,
                    run_id=run_id,
                    model=self._limits.reflect_model,
                )
            )
        finally:
            store.close()

    def _finish(
        self,
        run_id: str,
        state: str,
        error: str | None,
        result: Any,
        spend: _Spend,
        summary: str | None,
    ) -> None:
        store = self._store()
        try:
            store.finish_agent_run(
                run_id,
                state=state,
                ended_at=self._wall_clock(),
                session_id=result.session_id if result else None,
                turns=result.num_turns if result else spend.turns,
                cost_usd=result.total_cost_usd
                if result and result.total_cost_usd is not None
                else spend.cost_usd,
                tokens=tokens_of(result.usage)
                if result and result.usage
                else spend.tokens,
                summary=summary[:SUMMARY_LIMIT] if summary else None,
                error=None if state == "succeeded" else error,
            )
        finally:
            store.close()

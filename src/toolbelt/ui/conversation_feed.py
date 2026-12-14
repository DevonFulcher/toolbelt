"""The chat of an autonomous run: what the page fetches and what it is pushed.

A chat is a Claude session. Its first run did the job; each message the user
sends continues the same session as a new run (``agent_runs.resumed_from``
links it to the one before), so every run of a session shares one transcript
and one conversation. This module keeps a ``TranscriptReader`` per session
that is looked at, builds the page's ``Conversation``, and, while a run
works, tails its transcript and publishes the new entries as
``run_conversation`` events.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from toolbelt.autonomous_agents.conversation import TranscriptReader, find_transcript
from toolbelt.autonomous_agents.limits import (
    IMPLEMENT,
    REVIEW_CHAT,
    TRIGGERS,
    VALIDATE,
    WORK,
)
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.git.stack.store import AgentRun, StackStore
from toolbelt.ui import api_models as api
from toolbelt.ui.live_status import EventHub
from toolbelt.ui.snapshot import row_id

#: How often the transcripts of the runs that are working are looked at.
CONVERSATION_TICK_SECONDS = 0.5
#: Entries in one response when the page does not say.
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
#: Sessions whose transcripts are kept parsed in memory.
KEPT_SESSIONS = 12

#: The jobs whose session a message can continue.
CONTINUABLE = (*TRIGGERS, VALIDATE, IMPLEMENT, WORK, REVIEW_CHAT)


def stop_reason(run: AgentRun) -> str | None:
    match run.state:
        case "cap_reached":
            return "max_turns" if run.error == "error_max_turns" else "max_budget"
        case "timed_out":
            return "timeout"
        case "stopped":
            return "stopped"
        case "failed":
            return "error"
        case _:
            return None


class ConversationFeed:
    def __init__(
        self,
        *,
        hub: EventHub,
        runner: AgentRunner,
        db_path: Callable[[], Path],
        projects: Callable[[], Path],
        repo_slug: Callable[[int], str | None] = lambda repo_id: None,
        tick: float = CONVERSATION_TICK_SECONDS,
    ) -> None:
        self._hub = hub
        self._runner = runner
        self._db_path = db_path
        self._projects = projects
        self._repo_slug = repo_slug
        self._tick = tick
        self._readers: OrderedDict[str, TranscriptReader] = OrderedDict()

    # ---- reading ----

    def _reader(self, session_id: str) -> TranscriptReader | None:
        """The session's reader, once its transcript exists."""
        reader = self._readers.get(session_id)
        if reader is None:
            path = find_transcript(session_id, self._projects())
            if path is None:
                return None
            reader = self._readers[session_id] = TranscriptReader(path)
            while len(self._readers) > KEPT_SESSIONS:
                self._readers.popitem(last=False)
        self._readers.move_to_end(session_id)
        return reader

    def session_runs(self, store: StackStore, run: AgentRun) -> list[AgentRun]:
        """The runs of ``run``'s session, oldest first."""
        if run.session_id is None:
            return [run]
        return sorted(
            (r for r in store.agent_runs() if r.session_id == run.session_id),
            key=lambda r: (r.started_at, r.run_id),
        )

    def _header(
        self, store: StackStore, run: AgentRun, cwd: str | None
    ) -> api.RunHeader:
        names = {repo.id: repo.name for repo in store.repos()}
        link = store.get_pr_link(run.repo_id, run.branch)
        slug = self._repo_slug(run.repo_id)
        working = run.state == "running"
        return api.RunHeader(
            run_id=run.run_id,
            id=row_id(run.repo_id, run.branch),
            repo="proposals"
            if run.trigger == "propose"
            else names.get(run.repo_id, "?"),
            branch=run.branch,
            job=run.trigger,  # type: ignore[arg-type]
            resumed_from=run.resumed_from,
            work_item_id=run.work_item_id,
            model=run.model,
            state=run.state,  # type: ignore[arg-type]
            started_at=run.started_at.isoformat(),
            ended_at=run.ended_at.isoformat() if run.ended_at else None,
            duration_seconds=(run.ended_at - run.started_at).total_seconds()
            if run.ended_at
            else None,
            cost_usd=run.cost_usd,
            turns=run.turns,
            tokens=api.RunUsage(
                input=run.tokens.input,
                output=run.tokens.output,
                cache_read=run.tokens.cache_read,
                cache_creation=run.tokens.cache_write_5m + run.tokens.cache_write_1h,
            ),
            session_id=run.session_id,
            worktree=cwd,
            pr_url=f"https://github.com/{slug}/pull/{link.number}"
            if link is not None and slug
            else None,
            claim=f"auto.{run.run_id}" if working else None,
            stop_reason=stop_reason(run),
            summary=run.summary,
            error=run.error,
            activity=run.activity,
        )

    def cannot_message(self, runs: list[AgentRun]) -> str | None:
        """Why the session cannot be sent a message now, from what the records
        say (``None``: it can). What needs git and GitHub is checked when the
        message is sent."""
        latest = runs[-1]
        if latest.session_id is None:
            return "This run never started a session."
        if latest.trigger not in CONTINUABLE:
            return "A proposer's session cannot be continued."
        if any(r.state == "running" or r.run_id in self._runner.running for r in runs):
            return "An agent is working on this now: stop it first."
        return None

    def latest_run_of_session(self, run_id: str) -> tuple[AgentRun, str | None] | None:
        """The latest run of ``run_id``'s session, which a message continues,
        and why one cannot be sent now (``None``: it can). ``None``: no such
        run. Blocking."""
        store = StackStore(self._db_path())
        try:
            run = store.agent_run(run_id)
            if run is None:
                return None
            runs = self.session_runs(store, run)
            return runs[-1], self.cannot_message(runs)
        finally:
            store.close()

    def conversation(
        self,
        run_id: str,
        *,
        before: int | None = None,
        after: int | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> api.Conversation | None:
        """The chat of the run's session (``None``: no such run). Blocking."""
        limit = min(max(limit, 1), MAX_LIMIT)
        store = StackStore(self._db_path())
        try:
            run = store.agent_run(run_id)
            if run is None:
                return None
            runs = self.session_runs(store, run)
            reader = self._reader(run.session_id) if run.session_id else None
            if reader is not None:
                reader.poll()
                entries, total, has_earlier = reader.window(
                    before=before, after=after, limit=limit
                )
            else:
                entries, total, has_earlier = [], 0, False
            cwd = reader.cwd if reader is not None else None
            reason = self.cannot_message(runs)
            return api.Conversation(
                run=self._header(store, run, cwd),
                runs=[self._header(store, r, cwd) for r in runs],
                session_id=run.session_id,
                running=any(r.state == "running" for r in runs),
                can_message=reason is None,
                cannot_message=reason,
                total=total,
                has_earlier=has_earlier,
                entries=entries,
            )
        finally:
            store.close()

    # ---- pushing ----

    def _changes(
        self, run_id: str, reader_for: dict[str, str]
    ) -> api.RunConversationEvent | None:
        """What a working run's session wrote since the last look, as an
        event. Blocking."""
        store = StackStore(self._db_path())
        try:
            run = store.agent_run(run_id)
            if run is None or run.session_id is None:
                return None
            reader = self._reader(run.session_id)
            if reader is None:
                return None
            changed = reader.poll()
            settled = reader_for.get(run_id) != run.state
            reader_for[run_id] = run.state
            if changed is None and not settled:
                return None
            runs = self.session_runs(store, run)
            entries, total = reader.from_index(
                changed if changed is not None else reader.total
            )
            return api.RunConversationEvent(
                type="run_conversation",
                v=0,
                run_id=run_id,
                run_ids=[r.run_id for r in runs],
                session_id=run.session_id,
                from_index=total - len(entries),
                entries=entries,
                total=total,
                running=run.state == "running",
                run=self._header(store, run, reader.cwd),
            )
        finally:
            store.close()

    async def watch(self) -> None:
        """While runs are working, publish what their transcripts gain, and
        once more when each ends. A server loop: runs until the app stops."""
        watching: set[str] = set()
        states: dict[str, str] = {}
        while True:
            working = set(self._runner.running)
            for run_id in sorted(working | watching):
                event = await asyncio.to_thread(self._changes, run_id, states)
                if event is not None:
                    payload = event.model_dump(mode="json", exclude={"type", "v"})
                    self._hub.publish("run_conversation", payload)
            for run_id in watching - working:
                states.pop(run_id, None)
            watching = working
            await asyncio.sleep(self._tick)

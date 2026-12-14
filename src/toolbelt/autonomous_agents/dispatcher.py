"""Decides, for every tracked task, whether an autonomous agent should be
working on it, and why not when it should not.

A pass reads each tracked branch's PR as the status refresher last saved it
(``fetch``; it keeps no copy and has no PR poll interval of its own)
and, for the ones whose next action is something an agent does, gathers what git
and the claims say and applies ``eligibility.decide``. The decisions are what the
Agents view shows.

A pass runs as soon as the refresher sees a PR change (``wake``, called from the
refresher's ``on_change``), so an agent is told at once about a conflict or a
failed check. The tick (``DEFAULT_TICK_SECONDS``) is not a PR poll: it is for
what changes without a PR change, such as claims, worktree state, back-offs and
limits, the screen and sign-in. A pass the dispatcher itself caused ends there:
its read looks the PR up only when the saved lookup is older than
``DEFAULT_MAX_PR_AGE_SECONDS``, and only a lookup that finds a change wakes it
again, so the pass after it finds nothing new.

The dispatcher only decides. Starting a run is ``launch``'s job (None: a dry
run, the decision "may start" is recorded and nothing happens).
"""

import asyncio
import dataclasses
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from toolbelt.autonomous_agents.branch_state import BranchState
from toolbelt.autonomous_agents.ci_history import CiExplainer
from toolbelt.autonomous_agents.eligibility import (
    Reason,
    TaskFacts,
    World,
    agent_issues,
    agent_trigger,
    chat_blocker,
    decide,
    global_blockers,
    resume_blocker,
    validate_blocker,
)
from toolbelt.autonomous_agents.limits import (
    IMPLEMENT,
    REVIEW_CHAT,
    VALIDATE,
    WORK,
    AgentLimits,
)
from toolbelt.autonomous_agents.questions import RunQuestions
from toolbelt.autonomous_agents.screen import ScreenState
from toolbelt.decisions.model import Decision as AskedDecision
from toolbelt.git.stack.status import BranchStatus, PrState, ReviewState
from toolbelt.git.stack.store import AgentRun
from toolbelt.logger import logger
from toolbelt.parking.model import Park, condition_text
from toolbelt.task_claims.resolution import TrackedTask
from toolbelt.ui.claims_feed import BranchHolder
from toolbelt.ui.live_status import SavedStatusReader, StatusFetcher
from toolbelt.ui.next_action import RESOLVE_CONFLICTS
from toolbelt.ui.pr_activity import CI_FAILED_ROLLUPS, COMMIT, REVIEW, PrFacts
from toolbelt.ui.pr_fetch import PrSnapshot

#: How old a saved PR lookup may be when a task is decided on it. The refresher
#: keeps lookups current while a browser watches (and on webhooks); with none
#: open, a lookup older than this is looked up again, through the refresher's
#: gate, when the dispatcher asks (see ``Dispatcher._refresh``). It is handed to
#: the refresher by ``app.py``; the dispatcher does not use it itself.
DEFAULT_MAX_PR_AGE_SECONDS = 300.0
DEFAULT_TICK_SECONDS = 15.0
DEFAULT_CONCURRENCY = 4
#: How long a sign-in check is trusted.
AUTH_CHECK_SECONDS = 300.0


@dataclass(frozen=True)
class DispatchTask:
    """A tracked task and where its repo is checked out."""

    task: TrackedTask
    repo_path: Path


@dataclass(frozen=True)
class FetchFailure:
    """Why a task's PR could not be fetched, so it has no decision this tick."""

    error: str
    #: When GitHub's rate limit lets the lookup through again; None: it is not
    #: rate limited, and the lookup is tried again next tick.
    retry_at: datetime | None


@dataclass(frozen=True)
class Decision:
    """What the dispatcher concluded about one task."""

    task_id: str
    repo_id: int
    repo: str
    branch: str
    #: The next action an agent would do (``fix_ci``, ``resolve_conflicts``,
    #: ``resolve_comments``). Decisions exist only for tasks that have one.
    trigger: str
    #: Why no agent is on it; None: one may start.
    reason: Reason | None
    #: The branch's head when decided (what a run would be launched on).
    head_sha: str
    decided_at: datetime
    #: Set when the PR could not be fetched and this was decided on its saved
    #: lookup: how many seconds old that lookup is.
    from_saved_lookup_seconds: float | None = None
    #: The PR, as of the last fetch: what an agent is told about it.
    pr_number: int | None = None
    pr_url: str | None = None
    base_ref: str | None = None
    approved: bool = False
    #: Where the branch is checked out (None: nowhere).
    worktree: Path | None = None
    #: A person starting a run by hand would get past ``reason``.
    can_override: bool = False
    #: What an implement run is asked to do (the approved proposal, as text), or
    #: the first message of a chat started from a work item.
    brief: str | None = None
    #: The work item a chat is for (``WORK`` runs).
    work_item_id: str | None = None
    #: Every issue the run covers, in the order the agent works them
    #: (``trigger`` is the first): conflicts, comments, CI. Empty for a run of
    #: another job (validate, implement, work).
    issues: tuple[str, ...] = ()

    @property
    def may_start(self) -> bool:
        return self.reason is None


def _is_bot(login: str) -> bool:
    folded = login.casefold()
    return folded.endswith("[bot]") or "copilot" in folded


def bot_reviews(facts: PrFacts | None) -> int:
    """Reviews on the PR by bots (Copilot and similar)."""
    if facts is None:
        return 0
    return sum(1 for item in facts.items if item.kind == REVIEW and _is_bot(item.actor))


def failed_ci_commits(facts: PrFacts | None) -> int:
    """Distinct commits of the PR whose CI failed."""
    if facts is None:
        return 0
    return len(
        {
            item.oid
            for item in facts.items
            if item.kind == COMMIT and item.ci in CI_FAILED_ROLLUPS
        }
    )


def pr_is_open(status: BranchStatus) -> bool:
    return status.pr in (PrState.OPEN, PrState.DRAFT)


class OverrideRefused(Exception):
    """A run could not be started by hand: ``reason`` is still true."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.text)
        self.reason = reason


class Dispatcher:
    def __init__(
        self,
        *,
        tasks: Callable[[], list[DispatchTask]],
        fetch: StatusFetcher,
        holders: Callable[[int, str], tuple[BranchHolder, ...]],
        inspect: Callable[[DispatchTask], BranchState],
        runs: Callable[[], list[AgentRun]],
        enabled: Callable[[], bool],
        limits: AgentLimits,
        screen: Callable[[], ScreenState | None],
        signed_in: Callable[[], bool],
        wall_clock: Callable[[], datetime],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tick: float = DEFAULT_TICK_SECONDS,
        concurrency: int = DEFAULT_CONCURRENCY,
        launch: Callable[[Decision], Awaitable[None]] | None = None,
        launching: Callable[[], bool] = lambda: True,
        explain_ci: CiExplainer | None = None,
        questions: RunQuestions | None = None,
        chat: Callable[[str, Decision, AgentRun], Awaitable[str]] | None = None,
        begin: Callable[[Decision], Awaitable[str]] | None = None,
        resume: Callable[[AskedDecision, Decision, AgentRun], Awaitable[None]]
        | None = None,
        parent_of: Callable[[int, str], str | None] = lambda repo_id, branch: None,
        github_wait: Callable[[], float] = lambda: 0.0,
        saved: SavedStatusReader = lambda branch, root: None,
        park: Callable[[int, str], Park | None] = lambda repo_id, branch: None,
    ) -> None:
        #: A branch's active park (see ``toolbelt.parking``): autonomous runs
        #: leave a parked branch alone; a person's own actions do not.
        self._park = park
        #: A task's last good lookup, for a fetch that failed (see ``_refresh``).
        self._saved = saved
        #: Seconds until GitHub's rate limit allows a PR lookup again (0: it
        #: does). The lookup's failure reaches ``fetch`` as a message only, so
        #: this is how a failure learns when it is worth retrying.
        self._github_wait = github_wait
        #: The branch a task is stacked on (a validate run reviews the diff
        #: against it).
        self._parent_of = parent_of
        self._questions = questions
        self._chat = chat
        #: Starts a branch's first chat run (see ``begin_chat``).
        self._begin = begin
        #: Called with the run and why when a message sent to it could not be
        #: delivered.
        self.on_message_failed: Callable[[str, str], None] | None = None
        self._resume = resume
        #: The tasks an agent's question holds (see ``RunQuestions.holding``),
        #: as of the last pass.
        self._holding: set[str] = set()
        #: The part of ``_holding`` whose question is answered.
        self._answered_waiting: set[str] = set()
        self._tasks = tasks
        self._fetch = fetch
        self._holders = holders
        self._inspect = inspect
        self._runs = runs
        self._enabled = enabled
        self.limits = limits
        self._read_screen = screen
        self._check_signed_in = signed_in
        self._wall_clock = wall_clock
        self._clock = clock
        self._sleep = sleep
        self._tick = tick
        self._wake_up = asyncio.Event()
        self._concurrency = concurrency
        self._launch = launch
        self._launching = launching
        self._explain_ci = explain_ci
        #: Why CI keeps failing on a PR that trips the guard, by task, for the
        #: head commit it was looked up at: a new commit looks it up again.
        self._ci_history: dict[tuple[int, str], tuple[str, str | None]] = {}
        self._launching_now = False
        #: Called at the end of every pass, once the decisions are current.
        self.on_tick: Callable[[], None] | None = None
        self._auth: tuple[float, bool] | None = None
        #: The newest decisions, by (repo id, branch).
        self.decisions: dict[tuple[int, str], Decision] = {}
        #: The tasks whose PR could not be fetched in the last pass. They are
        #: left out of ``decisions`` (a decision on an older snapshot could
        #: start an agent on what GitHub no longer says); the others are
        #: decided as usual, and these are fetched again next tick.
        self.fetch_failures: dict[tuple[int, str], FetchFailure] = {}
        #: The tasks in ``fetch_failures`` that are decided anyway, on their
        #: saved lookup (merge conflicts only), with how old it is in seconds.
        self.saved_ages: dict[tuple[int, str], float] = {}
        #: Tasks a person asked to start a run on that has not started yet (the
        #: decision it needs takes seconds), and why one that did not start did
        #: not (shown until the next request for that task).
        self.starting: set[tuple[int, str]] = set()
        self.start_errors: dict[tuple[int, str], str] = {}
        self._starts: set[asyncio.Task[None]] = set()
        #: What stops every agent right now, as of the last tick.
        self.blockers: list[Reason] = []
        #: When the last tick ended (None: none yet).
        self.ticked_at: datetime | None = None
        #: Why the last tick failed (None: it did not).
        self.last_error: str | None = None
        #: The screen and sign-in as of the last tick (None: unknown).
        self.screen: ScreenState | None = None
        self.signed_in: bool | None = None

    @property
    def dry_run(self) -> bool:
        """Nothing starts runs: tasks are decided and no more (there is no
        launcher, or the switch for starting runs is off)."""
        return self._launch is None or not self._launching_now

    def _auth_ok(self) -> bool:
        now = self._clock()
        if self._auth is None or now - self._auth[0] >= AUTH_CHECK_SECONDS:
            self._auth = (now, self._check_signed_in())
        return self._auth[1]

    async def _refresh(
        self, tasks: list[DispatchTask]
    ) -> dict[tuple[int, str], PrSnapshot]:
        """Asks ``fetch`` for every task's PR, as it is saved right now (it
        looks the PR up again only when the saved lookup is too old). Nothing is
        kept between ticks, so a decision is never made on a copy older than the
        saved lookup. A fetch that fails (GitHub rate limited or down, the PR
        gone) fails only its own task: it is recorded in ``fetch_failures`` and
        asked again next tick. The one thing decided on the saved lookup of such
        a task is merge conflicts: resolving them is local git and a plain push,
        and the run checks the conflict itself and does nothing when there is
        none, so a stale flag is safe. Anything else (CI, comments) needs a
        fresh lookup."""
        gate = asyncio.Semaphore(self._concurrency)
        snapshots: dict[tuple[int, str], PrSnapshot] = {}
        failures: dict[tuple[int, str], FetchFailure] = {}
        ages: dict[tuple[int, str], float] = {}

        async def one(item: DispatchTask) -> None:
            key = item.task.key
            try:
                async with gate:
                    snapshot = await self._fetch(item.task.branch, item.repo_path)
            except Exception as error:  # noqa: BLE001 - only this task goes undecided
                logger.warning("fetching %s's PR failed: %s", item.task.branch, error)
                wait = self._github_wait()
                text = str(error)
                failures[key] = FetchFailure(
                    # A card shows it: GitHub's answers can be long.
                    text if len(text) <= 160 else f"{text[:160]}…",
                    self._wall_clock() + timedelta(seconds=wait) if wait > 0 else None,
                )
                saved = await asyncio.to_thread(
                    self._saved, item.task.branch, item.repo_path
                )
                if (
                    saved is not None
                    and agent_trigger(saved.snapshot.status, self._wall_clock())
                    == RESOLVE_CONFLICTS
                ):
                    snapshots[key] = saved.snapshot
                    ages[key] = saved.age_seconds
            else:
                snapshots[key] = snapshot

        await asyncio.gather(*(one(item) for item in tasks))
        self.fetch_failures = failures
        self.saved_ages = ages
        return snapshots

    async def _look_into_ci(
        self,
        tasks: list[DispatchTask],
        snapshots: dict[tuple[int, str], PrSnapshot],
    ) -> None:
        """For each PR that trips the guard against re-blocked PRs, find out why
        its CI keeps failing (once per head commit)."""
        if self._explain_ci is None:
            return
        for item in tasks:
            key = item.task.key
            snapshot = snapshots.get(key)
            if snapshot is None or snapshot.facts is None:
                continue
            facts = snapshot.facts
            if (
                facts.state != "OPEN"
                or failed_ci_commits(facts) < self.limits.thrash_failed_commits
                or self._ci_history.get(key, ("", None))[0] == facts.head_oid
            ):
                continue
            try:
                explained = await self._explain_ci(item.repo_path, facts.number)
            except Exception:  # noqa: BLE001 - optional: the decision stands without it
                logger.exception("looking into %s's CI failed", item.task.branch)
                explained = None
            self._ci_history[key] = (facts.head_oid, explained)

    def _world(self, now: datetime) -> World:
        enabled = self._enabled()
        return World(
            now=now,
            enabled=enabled,
            limits=self.limits,
            screen=self._read_screen(),
            # Not worth asking while agents are off.
            auth_ok=self._auth_ok() if enabled else None,
            runs=self._runs(),
        )

    async def tick(self) -> None:
        """One pass: read every task's PR, then decide every task.
        While agents are switched off nothing is fetched or decided: the only
        thing to say is that they are off. The blocking parts (database,
        sign-in check, git) run off the event loop."""
        now = self._wall_clock()
        world = await asyncio.to_thread(self._world, now)
        self.screen = world.screen
        self.signed_in = world.auth_ok
        self._launching_now = world.enabled and self._launching()
        if not world.enabled:
            self.decisions = {}
            self.fetch_failures = {}
            self.saved_ages = {}
            self.blockers = global_blockers(world)
            self.ticked_at = now
            if self.on_tick is not None:
                self.on_tick()
            return
        tasks = await asyncio.to_thread(self._tasks)
        snapshots = await self._refresh(tasks)
        await self._look_into_ci(tasks, snapshots)
        if self._questions is not None:
            await asyncio.to_thread(self._questions.settle_orphans)
            self._holding = await asyncio.to_thread(self._questions.holding)
            self._answered_waiting = await asyncio.to_thread(
                self._questions.answered_waiting
            )
        self.decisions = await asyncio.to_thread(
            self._decide_all, tasks, snapshots, world
        )
        self.blockers = global_blockers(world)
        self.ticked_at = now
        if self._launch is not None and self._launching_now:
            await self._resume_answered(tasks, snapshots, world)
            await self._launch_ready(tasks, snapshots)
        if self.on_tick is not None:
            self.on_tick()

    async def _resume_answered(
        self,
        tasks: list[DispatchTask],
        snapshots: dict[tuple[int, str], PrSnapshot],
        world: World,
    ) -> None:
        """Resumes the runs whose question the user has answered, each with the
        answer. A run is resumed only when it is safe (``resume_blocker``); the
        task stays held until then."""
        if self._questions is None or self._resume is None:
            return
        by_task = {item.task.task_id: item for item in tasks}
        for answered, prior in await asyncio.to_thread(self._questions.answered):
            item = by_task.get(answered.task_id)
            snapshot = snapshots.get(item.task.key) if item else None
            if item is None or snapshot is None:
                continue
            # Validate and implement runs work on a branch with no PR.
            on_branch = prior.trigger in (VALIDATE, IMPLEMENT, WORK, REVIEW_CHAT)
            issues = (
                () if on_branch else agent_issues(snapshot.status, self._wall_clock())
            )
            trigger = prior.trigger if on_branch else next(iter(issues), None)
            if not on_branch and (
                snapshot.status.pr is not PrState.OPEN or trigger != prior.trigger
            ):
                # The answer was for another job than the PR needs now (the
                # branch may have moved on): settle it so the hold ends and a
                # new run decides on the PR as it is.
                await asyncio.to_thread(
                    self._questions.settle_stale, answered, prior, self._wall_clock()
                )
                continue
            if trigger is None:
                continue
            state = await asyncio.to_thread(self._inspect, item)
            if not state.exists:
                continue
            facts = self._facts(item, snapshot, trigger, state)
            if resume_blocker(facts, world) is not None:
                continue
            decision = (
                dataclasses.replace(
                    self._validate_decision(item, snapshot, state, world),
                    trigger=prior.trigger,
                )
                if on_branch
                else await asyncio.to_thread(self._decide, item, snapshot, world, True)
            )
            if decision is None:
                continue
            await self._resume(answered, decision, prior)
            world = await asyncio.to_thread(self._world, self._wall_clock())

    async def _launch_ready(
        self,
        tasks: list[DispatchTask],
        snapshots: dict[tuple[int, str], PrSnapshot],
    ) -> None:
        """Starts a run on every task an agent may take. Each decision was made
        against the runs before this pass started, so after a start the next
        task is decided again against the runs now (the spend limits count the
        run just started)."""
        launch = self._launch
        assert launch is not None
        by_key = {item.task.key: item for item in tasks}
        launched = False
        for key, decision in list(self.decisions.items()):
            if not decision.may_start:
                continue
            if launched:
                world = await asyncio.to_thread(self._world, self._wall_clock())
                snapshot = snapshots.get(key)
                fresh = (
                    await asyncio.to_thread(self._decide, by_key[key], snapshot, world)
                    if snapshot is not None
                    else None
                )
                if fresh is None:
                    continue
                self.decisions[key] = decision = fresh
                if not decision.may_start:
                    continue
            await launch(decision)
            launched = True

    def _decide_all(
        self,
        tasks: list[DispatchTask],
        snapshots: dict[tuple[int, str], PrSnapshot],
        world: World,
    ) -> dict[tuple[int, str], Decision]:
        decisions: dict[tuple[int, str], Decision] = {}
        for item in tasks:
            snapshot = snapshots.get(item.task.key)
            if snapshot is None:
                continue
            decision = self._decide(item, snapshot, world)
            if decision is not None:
                decisions[item.task.key] = decision
        return decisions

    def request_start(self, key: tuple[int, str]) -> None:
        """Starts a run on the task by hand, in the background: the decision it
        needs (git, the sign-in check) takes seconds, so this returns at once,
        the task reads ``starting`` until its run is recorded, and a refusal or
        failure is in ``start_errors``. Raises ``KeyError`` for a task with
        nothing an agent does."""
        if key not in self.decisions:
            raise KeyError(key)
        if key in self.starting:
            return
        self.starting.add(key)
        self.start_errors.pop(key, None)
        self._changed()
        task = asyncio.create_task(self._start_requested(key))
        self._starts.add(task)
        task.add_done_callback(self._starts.discard)

    def request_validate(self, key: tuple[int, str]) -> None:
        """Starts a validate run on the task by hand, in the background like
        ``request_start`` (the task reads ``starting`` until its run is
        recorded; a refusal is in ``start_errors``). Raises ``KeyError`` for a
        task that is not tracked."""
        if not any(item.task.key == key for item in self._tasks()):
            raise KeyError(key)
        if key in self.starting:
            return
        self.starting.add(key)
        self.start_errors.pop(key, None)
        self._changed()
        task = asyncio.create_task(self._start_requested(key, self.validate_now))
        self._starts.add(task)
        task.add_done_callback(self._starts.discard)

    async def _start_requested(
        self,
        key: tuple[int, str],
        start: Callable[[tuple[int, str]], Awaitable[None]] | None = None,
    ) -> None:
        try:
            await (start or self.start_now)(key)
        except OverrideRefused as refused:
            self.start_errors[key] = refused.reason.text
        except KeyError:
            self.start_errors[key] = "There is nothing for an agent to do on this task."
        except Exception as error:  # noqa: BLE001 - shown on the task's card
            logger.exception("starting a run on %s failed", key[1])
            self.start_errors[key] = f"Could not start a run: {error}"
        finally:
            self.starting.discard(key)
            self._changed()

    def _changed(self) -> None:
        if self.on_tick is not None:
            self.on_tick()

    async def idle(self) -> None:
        """Returns when no requested start is in flight."""
        while self._starts:
            await asyncio.gather(*self._starts)

    async def start_now(self, key: tuple[int, str]) -> None:
        """Start a run on the task by hand, past the reasons a person may
        override (``eligibility.OVERRIDABLE``), against the PR as saved now.
        Raises ``KeyError`` for a task with nothing an
        agent does, and ``OverrideRefused`` when a reason that stays is true."""
        if self._launch is None:
            raise OverrideRefused(Reason("disabled", "Nothing can start runs here."))
        tasks = await asyncio.to_thread(self._tasks)
        item = next((t for t in tasks if t.task.key == key), None)
        if item is None:
            raise KeyError(key)
        # A failed lookup raises: never decide on a PR that may be out of date.
        snapshot = await self._fetch(item.task.branch, item.repo_path)
        now = self._wall_clock()
        world = await asyncio.to_thread(self._world, now)
        decision = await asyncio.to_thread(self._decide, item, snapshot, world, True)
        if decision is None:
            raise KeyError(key)
        if decision.reason is not None:
            raise OverrideRefused(decision.reason)
        await self._launch(decision)

    def _validate_decision(
        self, item: DispatchTask, snapshot: PrSnapshot, state: BranchState, world: World
    ) -> Decision:
        task = item.task
        return Decision(
            task_id=task.task_id,
            repo_id=task.repo_id,
            repo=task.repo_name,
            branch=task.branch,
            trigger=VALIDATE,
            reason=None,
            head_sha=state.head_sha,
            decided_at=world.now,
            base_ref=self._parent_of(task.repo_id, task.branch),
            worktree=task.worktree,
        )

    async def validate_now(self, key: tuple[int, str]) -> None:
        """Start a validate run on the task by hand. It does not depend on the
        agents' switches or on a PR (the task has none): see
        ``eligibility.validate_blocker``. Raises ``KeyError`` for a task that is
        not tracked and ``OverrideRefused`` when a reason that stays is true."""
        if self._launch is None:
            raise OverrideRefused(Reason("disabled", "Nothing can start runs here."))
        tasks = await asyncio.to_thread(self._tasks)
        item = next((t for t in tasks if t.task.key == key), None)
        if item is None:
            raise KeyError(key)
        # The PR is looked up now: a validate run is for a branch with none.
        snapshot = await self._fetch(item.task.branch, item.repo_path)
        world = await asyncio.to_thread(self._world, self._wall_clock())
        world = dataclasses.replace(world, auth_ok=self._auth_ok())
        state = await asyncio.to_thread(self._inspect, item)
        if not state.exists:
            raise OverrideRefused(
                Reason(
                    "no_worktree", "There is no local branch of this name to work on."
                )
            )
        facts = self._facts(item, snapshot, VALIDATE, state)
        reason = validate_blocker(facts, world)
        if reason is not None:
            raise OverrideRefused(reason)
        await self._launch(self._validate_decision(item, snapshot, state, world))

    def request_chat(self, prior: AgentRun, text: str) -> None:
        """Continues ``prior``'s session with the user's ``text``, in the
        background (the checks it needs take seconds): the new run appears when
        it is recorded, and a refusal or failure goes to ``on_message_failed``
        with the run's id."""
        task = asyncio.create_task(self._chat_requested(prior, text))
        self._starts.add(task)
        task.add_done_callback(self._starts.discard)

    async def _chat_requested(self, prior: AgentRun, text: str) -> None:
        try:
            await self.chat_now(prior, text)
        except OverrideRefused as refused:
            self._message_failed(prior, refused.reason.text)
        except Exception as error:  # noqa: BLE001 - shown in the chat
            logger.exception("sending a message to %s failed", prior.run_id)
            self._message_failed(prior, f"Could not send the message: {error}")

    def _message_failed(self, prior: AgentRun, reason: str) -> None:
        if self.on_message_failed is not None:
            self.on_message_failed(prior.run_id, reason)

    async def chat_now(self, prior: AgentRun, text: str) -> str:
        """Continue ``prior``'s session with ``text`` as the next user turn,
        past everything but what makes it unsafe or impossible (see
        ``eligibility.chat_blocker``), and return the id of the run that
        answers. ``prior`` is the session's latest run. Raises
        ``OverrideRefused`` when a reason that stays is true."""
        if self._chat is None:
            raise OverrideRefused(Reason("disabled", "Nothing can start runs here."))
        decision = await self._chat_decision(
            (prior.repo_id, prior.branch),
            prior.trigger,
            work_item_id=prior.work_item_id,
        )
        return await self._chat(text, decision, prior)

    async def begin_chat(self, repo_id: int, branch: str, text: str) -> str:
        """Start a branch's first agent session: a ``REVIEW_CHAT`` run in its
        worktree with ``text`` as its first message, under the same checks as
        a message sent to a session (``eligibility.chat_blocker``), and return
        the run's id. Raises ``OverrideRefused`` when a reason that stays is
        true."""
        if self._begin is None:
            raise OverrideRefused(Reason("disabled", "Nothing can start runs here."))
        decision = await self._chat_decision((repo_id, branch), REVIEW_CHAT)
        return await self._begin(dataclasses.replace(decision, brief=text))

    async def _chat_decision(
        self, key: tuple[int, str], trigger: str, *, work_item_id: str | None = None
    ) -> Decision:
        """The decision for a chat on the task, once ``chat_blocker`` allows it
        (``OverrideRefused`` otherwise)."""
        tasks = await asyncio.to_thread(self._tasks)
        item = next((t for t in tasks if t.task.key == key), None)
        if item is None:
            raise OverrideRefused(
                Reason("no_worktree", "This branch is no longer tracked: no worktree.")
            )
        state = await asyncio.to_thread(self._inspect, item)
        if not state.exists:
            raise OverrideRefused(
                Reason(
                    "no_worktree", "There is no local branch of this name to work on."
                )
            )
        # The PR (it may be merged or closed by now) only tells the agent what
        # it is about: a lookup that fails does not stop the chat.
        try:
            snapshot: PrSnapshot | None = await self._fetch(
                item.task.branch, item.repo_path
            )
        except Exception:  # noqa: BLE001 - optional here
            logger.warning("looking up %s's PR for a chat failed", item.task.branch)
            snapshot = None
        world = await asyncio.to_thread(self._world, self._wall_clock())
        world = dataclasses.replace(world, auth_ok=self._auth_ok())
        facts = self._facts(item, snapshot, trigger, state)
        reason = chat_blocker(facts, world)
        if reason is not None:
            raise OverrideRefused(reason)
        task = item.task
        return Decision(
            task_id=task.task_id,
            repo_id=task.repo_id,
            repo=task.repo_name,
            branch=task.branch,
            trigger=trigger,
            reason=None,
            head_sha=state.head_sha,
            decided_at=world.now,
            work_item_id=work_item_id,
            pr_number=snapshot.facts.number if snapshot and snapshot.facts else None,
            pr_url=snapshot.status.url if snapshot else None,
            base_ref=(snapshot.facts.base_ref if snapshot and snapshot.facts else None)
            or self._parent_of(task.repo_id, task.branch),
            approved=snapshot is not None
            and snapshot.status.review is ReviewState.APPROVED,
            worktree=task.worktree,
        )

    def _ci_history_of(self, key: tuple[int, str], snapshot: PrSnapshot) -> str | None:
        """Why CI keeps failing, if it was looked into at the PR's current head."""
        held = self._ci_history.get(key)
        if held is None or snapshot.facts is None or held[0] != snapshot.facts.head_oid:
            return None
        return held[1]

    def _facts(
        self,
        item: DispatchTask,
        snapshot: PrSnapshot | None,
        action_kind: str,
        state: BranchState,
    ) -> TaskFacts:
        task = item.task
        holders = self._holders(task.repo_id, task.branch)
        # No snapshot (a lookup that failed): nothing is known of the PR.
        facts = snapshot.facts if snapshot is not None else None
        return TaskFacts(
            task_id=task.task_id,
            action_kind=action_kind,
            pr_open=snapshot is not None and pr_is_open(snapshot.status),
            pr_draft=snapshot is not None and snapshot.status.pr is PrState.DRAFT,
            head_sha=state.head_sha,
            last_commit_at=state.last_commit_at,
            has_worktree=task.worktree is not None,
            worktree_clean=state.clean,
            worktree_busy=state.busy,
            claimed_by_other=any(h.kind != "autonomous" for h in holders),
            bot_reviews=bot_reviews(facts),
            failed_ci_commits=failed_ci_commits(facts),
            ci_history=self._ci_history_of(item.task.key, snapshot)
            if snapshot is not None
            else None,
            deciding=task.task_id in self._holding,
            parked=self._parked_until(task.repo_id, task.branch),
            answered=task.task_id in self._answered_waiting,
            has_pr=snapshot is not None and snapshot.status.pr is not PrState.NONE,
        )

    def _parked_until(self, repo_id: int, branch: str) -> str | None:
        parked = self._park(repo_id, branch)
        return None if parked is None else condition_text(parked)

    def _decide(
        self,
        item: DispatchTask,
        snapshot: PrSnapshot,
        world: World,
        override: bool = False,
    ) -> Decision | None:
        # The action the branch has on its own, whoever holds it.
        issues = agent_issues(snapshot.status, self._wall_clock())
        if not issues:
            return None
        trigger = issues[0]
        task = item.task
        state = self._inspect(item)
        if not state.exists:
            return Decision(
                task_id=task.task_id,
                repo_id=task.repo_id,
                repo=task.repo_name,
                branch=task.branch,
                trigger=trigger,
                issues=issues,
                reason=Reason(
                    "no_worktree",
                    "There is no local branch of this name to work on.",
                ),
                head_sha="",
                decided_at=world.now,
            )
        facts = self._facts(item, snapshot, trigger, state)
        reason = decide(facts, world, override=override)
        return Decision(
            task_id=task.task_id,
            repo_id=task.repo_id,
            repo=task.repo_name,
            branch=task.branch,
            trigger=trigger,
            issues=issues,
            reason=reason,
            can_override=reason is not None
            and decide(facts, world, override=True) is None,
            head_sha=state.head_sha,
            decided_at=world.now,
            from_saved_lookup_seconds=self.saved_ages.get(task.key),
            pr_number=snapshot.facts.number if snapshot.facts else None,
            pr_url=snapshot.status.url,
            base_ref=snapshot.facts.base_ref if snapshot.facts else None,
            approved=snapshot.status.review is ReviewState.APPROVED,
            worktree=task.worktree,
        )

    def wake(self) -> None:
        """Runs a pass now, without waiting out the tick (the refresher saw a PR
        change). Wakes that come while a pass is running or close together
        count once."""
        self._wake_up.set()

    async def _pause(self) -> None:
        """Waits one tick, or less when ``wake`` is called."""
        woken = asyncio.ensure_future(self._wake_up.wait())
        nap = asyncio.ensure_future(self._sleep(self._tick))
        _, pending = await asyncio.wait(
            {woken, nap}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()

    async def run(self) -> None:
        # A server loop: runs until the app shuts down.
        while True:
            # Cleared before the pass: a wake during it makes the pause end at
            # once, for a pass that sees what changed meanwhile.
            self._wake_up.clear()
            try:
                await self.tick()
                self.last_error = None
            except Exception as error:  # noqa: BLE001 - a background loop must survive
                # GitHub, git and the claude CLI can all fail: say so, and
                # try again next tick instead of ending the dispatcher.
                logger.exception("the agent dispatcher's pass failed")
                self.last_error = f"{type(error).__name__}: {error}"
            await self._pause()

"""The views that are pushed to the page instead of asked for: what the task
cards show beyond their PR status, the Agents view, the Spend view and the
conversation of a run that is working.

Each is worked out in the background when something that changes it happens
(the agents decided, a run started or ended, the transcripts were read, the
stack changed, a switch was flipped), kept in memory for the snapshot, and
published as an event when it differs from the last one. Nothing here polls an
API: what polls is the sources (GitHub, the transcripts), and the page hears of
each change as it is found.
"""

import asyncio
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from toolbelt.autonomous_agents.dispatcher import Dispatcher
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.finish_estimate.model import Prior
from toolbelt.finish_estimate.working_hours import WorkingHours
from toolbelt.git.stack.store import StackStore
from toolbelt.ui import api_models as api
from toolbelt.ui.agents_view import build_agents
from toolbelt.ui.card_extras import build_card_extras
from toolbelt.ui.conversation_feed import CONVERSATION_TICK_SECONDS, ConversationFeed
from toolbelt.ui.estimate_feed import ModelHub
from toolbelt.ui.live_status import EventHub
from toolbelt.ui.pr_activity import PrFacts
from toolbelt.ui.review_viewed import ProgressRequest
from toolbelt.ui.spend_feed import BREAKDOWN_DAYS, SpendFeed


class PushedViews:
    def __init__(
        self,
        *,
        hub: EventHub,
        dispatcher: Dispatcher,
        runner: AgentRunner,
        spend: SpendFeed,
        db_path: Callable[[], Path],
        projects: Callable[[], Path],
        enabled: Callable[[], bool],
        launching: Callable[[], bool],
        wall_clock: Callable[[], datetime],
        conversation_tick: float = CONVERSATION_TICK_SECONDS,
        repo_slug: Callable[[int], str | None] = lambda repo_id: None,
        pr_facts: Callable[[int, str], tuple[PrFacts, str] | None] = lambda *_: None,
        opening_pr: Callable[[int, str], tuple[bool, str | None]] = lambda *_: (
            False,
            None,
        ),
        set_parent: Callable[[int, str], tuple[str | None, str | None]] = lambda *_: (
            None,
            None,
        ),
        remove: Callable[[int, str], tuple[bool, str | None]] = lambda *_: (
            False,
            None,
        ),
        behind_base: Callable[[int, str], api.BehindBaseInfo | None] = lambda *_: None,
        worktree_state: Callable[[int, str], api.WorktreeGitState | None] = lambda *_: (
            None
        ),
        review_progress: Callable[
            [Sequence[ProgressRequest]], dict[tuple[int, str], api.ReviewProgress]
        ] = lambda _: {},
        working_hours: Callable[[], WorkingHours] = WorkingHours,
        estimate_hub: ModelHub | None = None,
        priors: Callable[[], dict[str, Prior]] = dict,
        build_proposals: Callable[[], api.ProposalList] | None = None,
        build_self_review: Callable[[], api.SelfReview] | None = None,
    ) -> None:
        self._build_proposals = build_proposals
        self._build_self_review = build_self_review
        self._estimate_hub = estimate_hub
        self._priors = priors
        #: Every model's answer for each task in flight, by card id: what the
        #: estimate popup reads (worked out with the card extras).
        self.breakdowns: dict[str, api.EstimateBreakdown] = {}
        self._opening_pr = opening_pr
        self._set_parent = set_parent
        self._remove = remove
        self._behind_base = behind_base
        self._worktree_state = worktree_state
        self._review_progress = review_progress
        self._working_hours = working_hours
        self._repo_slug = repo_slug
        self._pr_facts = pr_facts
        self._hub = hub
        self._dispatcher = dispatcher
        self._runner = runner
        self._spend = spend
        self._db_path = db_path
        self._projects = projects
        self._enabled = enabled
        self._launching = launching
        self._wall_clock = wall_clock
        #: The chat of every run: fetched by the page, and pushed while a run
        #: works.
        self.conversations = ConversationFeed(
            hub=hub,
            runner=runner,
            db_path=db_path,
            projects=projects,
            repo_slug=repo_slug,
            tick=conversation_tick,
        )
        self.extras: api.CardExtras | None = None
        self.agents: api.Agents | None = None
        self.proposals: api.ProposalList | None = None
        self.self_review: api.SelfReview | None = None
        self.spend: list[api.Spend] = []
        self._last: dict[str, str] = {}
        self._running: set[str] = set()
        self._again: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    # ---- working the views out ----

    def _compute_extras(self) -> api.CardExtras:
        store = StackStore(self._db_path())
        try:
            return build_card_extras(
                self._dispatcher,
                store,
                self._wall_clock(),
                self._spend.ingested_at,
                self._repo_slug,
                self._pr_facts,
                self._opening_pr,
                self._working_hours(),
                self._estimate_hub,
                self._priors(),
                self.breakdowns,
                self._set_parent,
                self._remove,
                self._behind_base,
                self._review_progress,
                self._worktree_state,
            )
        finally:
            store.close()

    def _compute_agents(self) -> api.Agents:
        store = StackStore(self._db_path())
        try:
            return build_agents(
                self._dispatcher,
                store,
                enabled=self._enabled(),
                launching=self._launching(),
                now=self._wall_clock(),
            )
        finally:
            store.close()

    def _compute_proposals(self) -> api.ProposalList:
        assert self._build_proposals is not None
        return self._build_proposals()

    def _compute_self_review(self) -> api.SelfReview:
        assert self._build_self_review is not None
        return self._build_self_review()

    def _compute_spend(self) -> list[api.Spend]:
        return [self._spend.spend(days) for days in BREAKDOWN_DAYS]

    async def _refresh(self, kind: str) -> None:
        compute = {
            "extras": self._compute_extras,
            "agents": self._compute_agents,
            "proposals": self._compute_proposals,
            "self_review": self._compute_self_review,
            "spend": self._compute_spend,
        }[kind]
        value = await asyncio.to_thread(compute)
        if kind == "spend":
            assert isinstance(value, list)
            text = "[" + ",".join(item.model_dump_json() for item in value) + "]"
        else:
            assert isinstance(value, BaseModel)
            text = value.model_dump_json()
        setattr(self, kind, value)
        if text == self._last.get(kind):
            return
        self._last[kind] = text
        payload = (
            [item.model_dump(mode="json") for item in value]
            if isinstance(value, list)
            else value.model_dump(mode="json")
        )
        self._hub.publish(kind, {kind: payload})

    async def _run(self, kind: str) -> None:
        try:
            while True:
                self._again.discard(kind)
                await self._refresh(kind)
                if kind not in self._again:
                    return
        finally:
            self._running.discard(kind)

    def notify(self, *kinds: str) -> None:
        """Something changed that ``kinds`` (``extras``, ``agents``, ``spend``)
        show: work them out again, off the event loop, once at a time each. A
        change that arrives meanwhile is picked up by a second pass. Outside
        the event loop (nothing is serving) there is nobody to tell."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for kind in kinds:
            if kind in self._running:
                self._again.add(kind)
                continue
            self._running.add(kind)
            task = loop.create_task(self._run(kind))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def everything_changed(self) -> None:
        self.notify(
            "extras",
            "agents",
            "spend",
            *(("proposals",) if self._build_proposals else ()),
            *(("self_review",) if self._build_self_review else ()),
        )

    async def run(self) -> None:
        self.everything_changed()
        await self.conversations.watch()

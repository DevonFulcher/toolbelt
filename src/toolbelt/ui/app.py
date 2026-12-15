"""The `tt ui` web app: every known repo's stacks, live, read-only.

The server is a JSON API plus the built web client (``web/``, served from
``static/dist``):

* ``GET /api/snapshot``: every tracked branch of every repo (stack structure,
  links, live status, the state catalog), straight from the stack DB plus the
  in-memory caches (no network on the request path); see ``snapshot.py`` and
  ``api_models.py``;
* ``GET /api/spend?days=N``: spend on this machine, from the transcripts
  ``spend_feed.py`` keeps ingested, by window, model and task;
* ``GET /api/aggregate?weeks=N[&repo=<id or name>]``: how work has flowed over the last N weeks
  (throughput, lead times, status mix), computed from cached history; see
  ``aggregate.py`` and ``aggregate_feed.py``;
* ``GET /api/events``: a Server-Sent Events stream of typed events that keep a
  snapshot current:

  - ``hello``: sent on connect with the current event version, so a browser
    that reconnects knows whether it missed anything;
  - ``status``: one branch's new live status (also sent for the branches
    stacked on it, whose next action depends on it);
  - ``task``: a branch's task title/status was (re)fetched;
  - ``structure``: the stack DB was written (new branch, re-parenting, new
    links), so the page re-fetches the snapshot;
  - ``claims``: some branches' claim holders changed (an agent started or
    stopped working on them, or a claim expired); carries each affected
    branch's claim and re-derived status, including the branches stacked on
    it (see ``claims_feed.py``, ``task_claims``);
  - ``refreshed``: a polling pass finished (drives "updated Ns ago");
  - ``untracked``: the list of the user's open PRs that are not tracked
    branches changed (see ``untracked_prs.py``).

A background ``StatusRefresher`` (``live_status.py``) keeps the status cache
current by polling GitHub (one GraphQL call per branch, see ``pr_fetch.py``)
while any browser is connected; a ``TaskFeed`` does the same for tasks and
an ``UntrackedPrFeed`` (slowly) for the PRs toolbelt does not track.
``AggregateService`` warms 12 weeks, then refreshes the widest requested
window every fifteen minutes.

The status lookup (``fetch``), the task tracker and the clocks are
``create_app`` arguments, so tests can inject them.
"""

import asyncio
import contextlib
import functools
import json
import time
from collections.abc import AsyncIterator, Callable, Hashable, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from httpx import HTTPError

from toolbelt.agent_activity.chunks import ACTIVITY_DIRNAME
from toolbelt.agent_activity.ingest import ActivityIngest
from toolbelt.agent_activity.run_transcripts import RunTranscripts
from toolbelt.autonomous_agents import implement_setup
from toolbelt.autonomous_agents.actor import ACT_WORKDIR, ActRunner
from toolbelt.autonomous_agents.auth import claude_signed_in
from toolbelt.autonomous_agents.branch_state import RepoFactsCache, inspect_branch
from toolbelt.autonomous_agents.ci_history import ci_explainer
from toolbelt.autonomous_agents.curator import CuratorRunner
from toolbelt.autonomous_agents.dispatcher import (
    DEFAULT_MAX_PR_AGE_SECONDS,
    Dispatcher,
    DispatchTask,
)
from toolbelt.autonomous_agents.eligibility import MANUAL_IGNORES
from toolbelt.autonomous_agents.limits import (
    ACT,
    AGENTS_ENABLED_SETTING,
    AGENTS_LAUNCH_SETTING,
    TRIGGERS,
    VALIDATE,
    load_limits,
)
from toolbelt.autonomous_agents.proposer import ProposerRunner
from toolbelt.autonomous_agents.questions import RunQuestions
from toolbelt.autonomous_agents.reflector import ReflectRunner
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.autonomous_agents.runner import Query as AgentQuery
from toolbelt.autonomous_agents.screen import read_screen_state
from toolbelt.autonomous_agents.work_chat import (
    ChatRepo,
    WorkChatRefused,
    WorkChatStarter,
)
from toolbelt.decisions.book import AlreadyAnswered, DecisionBook, NoSuchDecision
from toolbelt.decisions.model import Decision, InvalidDecision
from toolbelt.diff_review.language_servers import PYTHON_SERVER, LanguageServer
from toolbelt.diff_review.lsp import LspSessions
from toolbelt.diff_review.revisions import FileDiff, RevisionPair
from toolbelt.finish_estimate.config import configured_priors, configured_working_hours
from toolbelt.finish_estimate.working_hours import WorkingHours
from toolbelt.git.repo_pull import default_config_path
from toolbelt.git.stack.status import PrState
from toolbelt.git.stack.store import (
    AgentRun,
    MergeQueueRow,
    Parents,
    SlackPostRow,
    SlackSessionRow,
    StackStore,
    default_db_path,
    state_dir,
)
from toolbelt.proposals.book import (
    AlreadyDecided,
    NoSuchProposal,
    ProposalBook,
)
from toolbelt.proposals.model import InvalidProposal
from toolbelt.proposals.settings import load_settings as load_proposal_settings
from toolbelt.task_claims.claim_file import CLAIMS_DIRNAME
from toolbelt.task_claims.resolution import TrackedTask, git_worktrees, tracked_tasks
from toolbelt.tasks.config import configured_tracker
from toolbelt.tasks.tracker import TaskStatusHistory, TaskTracker
from toolbelt.token_spend.transcripts import projects_dir
from toolbelt.ui import aggregate as aggregate_view
from toolbelt.ui import api_models as api
from toolbelt.ui import branch_links
from toolbelt.ui import personal_review as personal_review_module
from toolbelt.ui import spend_feed as spend_module
from toolbelt.ui.agents_view import (
    build_agent_definitions,
    build_agents,
    runs_window_start,
)
from toolbelt.ui.aggregate_feed import (
    AggregateService,
    PageRunner,
    StoredHistory,
    page_runner,
    read_history,
)
from toolbelt.ui.behind_base import (
    REVIEW_FETCH_MAX_AGE_SECONDS,
    BehindBaseFeed,
    BehindRequest,
    SyncBaseOutcome,
    SyncBaseTracker,
    behind_base_info,
    run_toolbelt_sync_base,
    stack_trunk,
)
from toolbelt.ui.claims_feed import (
    CLAIMS_TICK_SECONDS,
    SPAN_MAX_GAP,
    BranchKey,
    ClaimObservation,
    ClaimsFeed,
)
from toolbelt.ui.client_build import CLIENT_DIST, served_build
from toolbelt.ui.comment_authors import (
    CLASSIFY_COMMENTS_SETTING,
    CommentAuthors,
    CommentLabels,
    SdkCommentModel,
    default_comment_authors_path,
)
from toolbelt.ui.conflict_commit import conflict_for
from toolbelt.ui.conversation_feed import DEFAULT_LIMIT
from toolbelt.ui.estimate_feed import EstimateJob, ModelHub
from toolbelt.ui.estimate_feed import accuracy as estimate_track_record
from toolbelt.ui.forwarder_ledger import SettingsLedger
from toolbelt.ui.github_requests import (
    ConditionalAnswer,
    GithubRequests,
    RateLimited,
)
from toolbelt.ui.github_webhooks import affected
from toolbelt.ui.landed_prs import LandedBranch, LandedPrFeed
from toolbelt.ui.live_status import (
    DEFAULT_CONCURRENCY,
    DEFAULT_FULL_INTERVAL_SECONDS,
    DEFAULT_GRACE_SECONDS,
    DEFAULT_HINT_GAP_SECONDS,
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_SETTLED_INTERVAL_SECONDS,
    DEFAULT_TICK_SECONDS,
    EventHub,
    Fetched,
    SavedSnapshot,
    StatusFetcher,
    StatusRefresher,
    StructureWatcher,
    TrackedBranch,
)
from toolbelt.ui.lookup_cache import LookupCache
from toolbelt.ui.merge_pr import MergeOutcome, run_toolbelt_merge
from toolbelt.ui.merge_queue import (
    DEFAULT_TICK_SECONDS as DEFAULT_MERGE_QUEUE_TICK_SECONDS,
)
from toolbelt.ui.merge_queue import (
    LandResult,
    MergeQueue,
    MergeQueueRefused,
    StackedOn,
)
from toolbelt.ui.merge_queue_git import (
    contains_commit,
    is_sync_merge,
    pr_merge_state,
)
from toolbelt.ui.merge_queue_pause import PauseHours, pause_hours_for
from toolbelt.ui.merge_without_review import allows_merge_without_review
from toolbelt.ui.next_action import (
    BLOCKED,
    POST_SLACK,
    PUBLISH,
    PUBLISHING,
    WAIT_CI,
)
from toolbelt.ui.parking import ParkingFeed, park_world
from toolbelt.ui.parking_routes import parking_router
from toolbelt.ui.personal_review import (
    OpenPr,
    PersonalReview,
    ReviewRefused,
    validated_tasks,
)
from toolbelt.ui.pr_activity import PrFacts
from toolbelt.ui.pr_fetch import (
    CommentsRunner,
    GraphqlRunner,
    PrComments,
    PrSnapshot,
    comments_runner,
    fetch_snapshot,
    graphql_runner,
    parse_comments,
)
from toolbelt.ui.pr_gate import GithubChangeGate, PrGate
from toolbelt.ui.proposal_feed import ProposalFeed
from toolbelt.ui.proposal_worker import ProposalWorker, RepoRef
from toolbelt.ui.proposals_view import build_proposals, proposal_info
from toolbelt.ui.publish_pr import PublishRunner, publish_pr
from toolbelt.ui.pushed_views import PushedViews
from toolbelt.ui.remove_branch import (
    RemoveOutcome,
    RemoveRequest,
    RemoveTracker,
    run_toolbelt_remove,
)
from toolbelt.ui.repo_visibility import visible_repos
from toolbelt.ui.review_ask import BranchChat, DispatcherChat, ReviewAsker
from toolbelt.ui.review_comment_routes import review_comment_router
from toolbelt.ui.review_comments import SentCommentStore, default_review_comments_path
from toolbelt.ui.review_routes import review_router
from toolbelt.ui.review_submit import (
    GithubReviews,
    NoTarget,
    PersonalTarget,
    PrTarget,
    ReviewComments,
    ReviewSubmitter,
    ReviewTarget,
)
from toolbelt.ui.review_viewed import (
    ProgressRequest,
    ReviewProgressFeed,
    ViewedStore,
    default_review_viewed_path,
    diff_base,
    review_finished,
    review_gap,
)
from toolbelt.ui.review_viewed_routes import review_viewed_router
from toolbelt.ui.self_feed import SelfFeed, build_self_review
from toolbelt.ui.set_parent import (
    SetParentOutcome,
    SetParentTracker,
    checked_out_worktree,
    run_toolbelt_set_parent,
)
from toolbelt.ui.sibling_conflicts import SiblingConflictTracker
from toolbelt.ui.slack_config import SlackConfig
from toolbelt.ui.slack_proxy import SlackProxy
from toolbelt.ui.slack_service import (
    SlackNotApplicable,
    SlackPr,
    SlackService,
    SlackUnknown,
)
from toolbelt.ui.slack_tracker import (
    NO_SLACK,
    BumpWatcher,
    SlackLookup,
    SlackTracker,
)
from toolbelt.ui.snapshot import (
    branch_claim,
    build_snapshot,
    descendants,
    live_lane_inputs,
    live_status,
    parent_context,
    row_id,
)
from toolbelt.ui.status_transitions import StatusTransitionRecorder
from toolbelt.ui.task_cache import TaskInfoCache
from toolbelt.ui.task_feed import LinkedTask, TaskFeed
from toolbelt.ui.task_status_sync import TaskStatusSync
from toolbelt.ui.timeline_lanes import NO_LANE_INPUTS, LaneInputs
from toolbelt.ui.untracked_prs import (
    DEFAULT_INTERVAL_SECONDS as DEFAULT_UNTRACKED_INTERVAL_SECONDS,
)
from toolbelt.ui.untracked_prs import (
    RemoteLookup,
    SearchRunner,
    TrackedRepo,
    UntrackedPrFeed,
    origin_remote,
    repo_slug,
    search_runner,
)
from toolbelt.ui.webhook_forwarders import GithubHooks, WebhookForwarders
from toolbelt.ui.work_feed import WorkFeed
from toolbelt.ui.worktree_state import WorktreeRequest, WorktreeStateFeed
from toolbelt.work_items.board import WorkBoard
from toolbelt.work_items.model import Change, ItemUpdate, WorkItemError, WorkItemId
from toolbelt.work_items.store import default_work_db_path
from toolbelt.work_items.wire import WorkChat
from toolbelt.work_items.writer import WorkWriter

# Sent when no event has gone out for this long, so intermediaries keep the
# stream open and a dead client is noticed.
_KEEPALIVE_SECONDS = 15.0


async def fetch_status(
    branch: str,
    root: Path,
    graphql: GraphqlRunner,
    *,
    authors: CommentAuthors | None = None,
    classifying: Callable[[], bool] = lambda: True,
) -> PrSnapshot:
    """``authors`` labels comments an AI wrote under a person's login while
    ``classifying()`` is true; with it false the lookup counts them as people's."""
    snapshot = await fetch_snapshot(
        branch, root, graphql=graphql, authors=authors if classifying() else None
    )
    facts = snapshot.facts
    conflict = await asyncio.to_thread(
        conflict_for,
        root,
        branch,
        base_ref=facts.base_ref if facts else None,
        head_oid=facts.head_oid if facts else None,
        pr_conflicts=snapshot.status.has_conflicts,
    )
    return replace(snapshot, conflict=conflict)


@functools.cache
def _tracker_from_config(config_file: Path) -> TaskTracker | None:
    # Built once per config path so the tracker's HTTP client and resolved
    # token are reused across requests.
    return configured_tracker(config_file)


def task_tracker() -> TaskTracker | None:
    return _tracker_from_config(default_config_path())


def _all_parents(repo_id: int) -> Parents:
    store = StackStore(default_db_path())
    try:
        return store.all_parents(repo_id)
    finally:
        store.close()


def _acknowledged_prs(repo_id: int) -> frozenset[int]:
    store = StackStore(default_db_path())
    try:
        return store.acknowledged_prs(repo_id)
    finally:
        store.close()


def _acknowledge_pr(repo_id: int, pr_number: int) -> None:
    store = StackStore(default_db_path())
    try:
        store.acknowledge_pr(repo_id, pr_number)
    finally:
        store.close()


def _landed_branches(since: datetime) -> list[LandedBranch]:
    store = StackStore(default_db_path())
    try:
        names = {repo.id: repo.name for repo in visible_repos(store.repos())}
        return [
            (branch, names[branch.repo_id])
            for branch in store.landed_prs_since(since)
            if branch.repo_id in names
        ]
    finally:
        store.close()


def _repo_path(repo_id: int) -> Path | None:
    store = StackStore(default_db_path())
    try:
        return next((r.path for r in store.repos() if r.id == repo_id), None)
    finally:
        store.close()


def _tracked_branches() -> list[TrackedBranch]:
    """Every tracked branch whose checkout exists: what is worth polling."""
    store = StackStore(default_db_path())
    try:
        return [
            TrackedBranch(repo_id=repo.id, branch=name, path=repo.path)
            for repo in visible_repos(store.repos())
            if repo.path.is_dir()
            for name in store.all_parents(repo.id)
        ]
    finally:
        store.close()


def _save_slack_posts(rows: list[SlackPostRow]) -> None:
    store = StackStore(default_db_path())
    try:
        store.save_slack_posts(rows)
    finally:
        store.close()


def _slack_skipped_prs() -> set[tuple[str, int]]:
    store = StackStore(default_db_path())
    try:
        return store.slack_skipped_prs()
    finally:
        store.close()


def _skip_slack(repo: str, pr_number: int) -> None:
    store = StackStore(default_db_path())
    try:
        store.skip_slack(repo, pr_number)
    finally:
        store.close()


def _unskip_slack(repo: str, pr_number: int) -> None:
    store = StackStore(default_db_path())
    try:
        store.unskip_slack(repo, pr_number)
    finally:
        store.close()


def _record_slack_session(row: SlackSessionRow) -> None:
    store = StackStore(default_db_path())
    try:
        store.add_slack_session(row)
    finally:
        store.close()


class LandRefused(Exception):
    """The branch's PR cannot be merged now; ``status`` is the HTTP status the
    Merge button's request answers with."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _merge_queue_entries() -> list[MergeQueueRow]:
    store = StackStore(default_db_path())
    try:
        return store.merge_queue()
    finally:
        store.close()


class _StoredConflictCache:
    """The ``sibling_conflicts`` table as the tracker's cache (see
    ``sibling_conflicts``)."""

    def load(self, repo_id: int) -> dict[tuple[str, str], tuple[str, ...]]:
        store = StackStore(default_db_path())
        try:
            return store.sibling_conflicts(repo_id)
        finally:
            store.close()

    def save(self, repo_id: int, pairs: dict[tuple[str, str], tuple[str, ...]]) -> None:
        store = StackStore(default_db_path())
        try:
            store.save_sibling_conflicts(repo_id, pairs)
        finally:
            store.close()

    def prune(self, repo_id: int, heads: set[str]) -> None:
        store = StackStore(default_db_path())
        try:
            store.prune_sibling_conflicts(repo_id, heads)
        finally:
            store.close()


def _add_to_merge_queue(row: MergeQueueRow) -> None:
    store = StackStore(default_db_path())
    try:
        store.add_to_merge_queue(row)
    finally:
        store.close()


def _remove_from_merge_queue(repo_id: int, branch: str) -> None:
    store = StackStore(default_db_path())
    try:
        store.remove_from_merge_queue(repo_id, branch)
    finally:
        store.close()


def _slack_posts() -> list[SlackPostRow]:
    store = StackStore(default_db_path())
    try:
        return store.slack_posts()
    finally:
        store.close()


def _registered_repos() -> list[tuple[int, Path, str | None]]:
    """Every registered repo as ``(id, checkout path, remote URL)``."""
    store = StackStore(default_db_path())
    try:
        return [
            (repo.id, repo.path, repo.remote_url)
            for repo in visible_repos(store.repos())
        ]
    finally:
        store.close()


def _chat_repos() -> list[ChatRepo]:
    """The repos a chat can be started in."""
    store = StackStore(default_db_path())
    try:
        return [
            ChatRepo(id=repo.id, name=repo.name, path=repo.path)
            for repo in visible_repos(store.repos())
        ]
    finally:
        store.close()


def _work_chats() -> dict[str, list[WorkChat]]:
    """The chats started from each work item, newest first. A chat is a
    session: the runs that share its ``session_id``."""
    store = StackStore(default_db_path())
    try:
        runs = store.work_item_runs()
        names = {repo.id: repo.name for repo in store.repos()}
    finally:
        store.close()
    sessions: dict[str, list[AgentRun]] = {}
    for run in runs:
        sessions.setdefault(run.session_id or run.run_id, []).append(run)
    by_item: dict[str, list[WorkChat]] = {}
    for turns in sessions.values():
        first, latest = turns[0], turns[-1]
        assert first.work_item_id is not None
        by_item.setdefault(first.work_item_id, []).append(
            WorkChat(
                run_id=latest.run_id,
                state=latest.state,
                started_at=first.started_at.isoformat(),
                repo=names.get(first.repo_id, "?"),
                branch=first.branch,
                messages=len(turns),
            )
        )
    return {
        item: sorted(chats, key=lambda c: c.started_at, reverse=True)
        for item, chats in by_item.items()
    }


def _tracked_repos() -> list[TrackedRepo]:
    """Every registered repo with its tracked branches (what the callout of
    untracked PRs excludes)."""
    store = StackStore(default_db_path())
    try:
        return [
            TrackedRepo(
                path=repo.path,
                remote_url=repo.remote_url,
                branches=frozenset(store.all_parents(repo.id)),
            )
            for repo in visible_repos(store.repos())
        ]
    finally:
        store.close()


def _linked_tasks(tracker: TaskTracker | None) -> list[LinkedTask]:
    """Every tracked branch's stored task ref that the configured tracker
    owns: the only refs that ever reach a tracker."""
    if tracker is None:
        return []
    store = StackStore(default_db_path())
    try:
        tasks = []
        for repo in visible_repos(store.repos()):
            for name in store.all_parents(repo.id):
                links = store.get_links(repo.id, name)
                if links is None or not links.task:
                    continue
                owner = branch_links.owning_tracker(links.task_tracker, tracker)
                if owner is not None:
                    tasks.append(LinkedTask(repo.id, name, links.task, owner))
        return tasks
    finally:
        store.close()


def _linked_tracker(
    tracker: TaskTracker | None, repo_id: int, branch: str
) -> tuple[str, TaskTracker] | None:
    """The branch's task ref and the configured tracker that owns it."""
    if tracker is None:
        return None
    store = StackStore(default_db_path())
    try:
        links = store.get_links(repo_id, branch)
    finally:
        store.close()
    if links is None or not links.task:
        return None
    owner = branch_links.owning_tracker(links.task_tracker, tracker)
    return (links.task, owner) if owner is not None else None


def _task_status_moved(repo_id: int, branch: str, stage: str, pr_number: int) -> bool:
    store = StackStore(default_db_path())
    try:
        return store.task_status_moved(repo_id, branch, stage, pr_number)
    finally:
        store.close()


def _record_task_status_move(
    repo_id: int, branch: str, stage: str, pr_number: int, at: datetime
) -> None:
    store = StackStore(default_db_path())
    try:
        store.record_task_status_move(repo_id, branch, stage, pr_number, at)
    finally:
        store.close()


def _looked_up_facts(
    refresher: StatusRefresher, repo_id: int, name: str
) -> tuple[PrFacts, str] | None:
    """The PR facts of the branch's last lookup with its review state (what
    the card timeline's "next" lane is folded from)."""
    looked_up = refresher.get(repo_id, name)
    if looked_up is None or looked_up.facts is None or looked_up.status is None:
        return None
    return looked_up.facts, looked_up.status.review.value


def _claims_dir() -> Path:
    return state_dir() / CLAIMS_DIRNAME


def _activity_dir() -> Path:
    return state_dir() / ACTIVITY_DIRNAME


def _record_claim(observation: ClaimObservation) -> None:
    store = StackStore(default_db_path())
    try:
        store.record_claim_seen(
            holder=observation.holder,
            session_id=observation.session_id,
            agent_id=observation.agent_id,
            holder_kind=observation.holder_kind,
            claim_kind=observation.claim_kind,
            target=observation.target,
            task_id=observation.task_id,
            touched_at=observation.touched_at,
            seen_at=observation.seen_at,
            max_gap=SPAN_MAX_GAP,
            state=observation.state,
        )
    finally:
        store.close()


def _dispatch_tasks() -> list[DispatchTask]:
    store = StackStore(default_db_path())
    try:
        paths = {repo.id: repo.path for repo in visible_repos(store.repos())}
        return [
            DispatchTask(task=task, repo_path=paths[task.repo_id])
            for task in tracked_tasks(store, git_worktrees)
            if task.repo_id in paths and paths[task.repo_id].is_dir()
        ]
    finally:
        store.close()


def _agent_runs(now: datetime) -> list[AgentRun]:
    store = StackStore(default_db_path())
    try:
        return store.agent_runs(since=runs_window_start(now))
    finally:
        store.close()


async def _start_run(runner: AgentRunner, decision) -> None:
    await runner.start(decision)


async def _resume_run(runner: AgentRunner, answered, decision, prior) -> None:
    await runner.resume(answered, decision, prior)


async def _chat_run(runner: AgentRunner, text: str, decision, prior) -> str:
    return await runner.chat(text, decision, prior)


def _abandon_agent_runs(now: datetime) -> None:
    """Runs still marked running belong to a toolbelt that stopped."""
    store = StackStore(default_db_path())
    try:
        store.abandon_running_agent_runs(now)
    finally:
        store.close()


def _setting_on(key: str) -> bool:
    store = StackStore(default_db_path())
    try:
        return store.get_setting(key, "false") == "true"
    finally:
        store.close()


def _classify_comments_on() -> bool:
    """Whether comments are read to tell a person's from an AI's (on unless the
    ``classify_comments`` setting is ``false``)."""
    store = StackStore(default_db_path())
    try:
        return store.get_setting(CLASSIFY_COMMENTS_SETTING, "true") != "false"
    finally:
        store.close()


def _write_setting(key: str, value: str) -> None:
    store = StackStore(default_db_path())
    try:
        store.set_setting(key, value)
    finally:
        store.close()


def _agents_enabled() -> bool:
    return _setting_on(AGENTS_ENABLED_SETTING)


def _agents_launching() -> bool:
    return _setting_on(AGENTS_LAUNCH_SETTING)


def _claim_tasks() -> list[TrackedTask]:
    store = StackStore(default_db_path())
    try:
        return tracked_tasks(store, git_worktrees)
    finally:
        store.close()


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps({'type': event, **data})}\n\n"


def create_app(
    cwd_root: Path | None = None,
    *,
    fetch: StatusFetcher | None = None,
    tracker: Callable[[], TaskTracker | None] = task_tracker,
    task_ttl_seconds: float = 60.0,
    clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    local_clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    refresh_interval: float = DEFAULT_INTERVAL_SECONDS,
    settled_refresh_interval: float = DEFAULT_SETTLED_INTERVAL_SECONDS,
    concurrency: int = DEFAULT_CONCURRENCY,
    tick: float = DEFAULT_TICK_SECONDS,
    grace_seconds: float = DEFAULT_GRACE_SECONDS,
    db_version: Callable[[], int] | None = None,
    keepalive_seconds: float = _KEEPALIVE_SECONDS,
    client_dist: Path = CLIENT_DIST,
    search_open_prs: SearchRunner | None = None,
    remote_of: RemoteLookup = origin_remote,
    untracked_interval: float = DEFAULT_UNTRACKED_INTERVAL_SECONDS,
    search_history: PageRunner | None = None,
    pr_comments: CommentsRunner | None = None,
    stored_history: Callable[[], StoredHistory] = read_history,
    claims_dir: Callable[[], Path] = _claims_dir,
    activity_dir: Callable[[], Path] = _activity_dir,
    claim_tasks: Callable[[], list[TrackedTask]] = _claim_tasks,
    record_claim: Callable[[ClaimObservation], None] = _record_claim,
    claims_tick: float | None = None,
    work_db_path: Callable[[], Path] = default_work_db_path,
    transcripts_dir: Callable[[], Path] = projects_dir,
    spend_interval: float = spend_module.DEFAULT_INTERVAL_SECONDS,
    dispatcher: Dispatcher | None = None,
    branch_chat: BranchChat | None = None,
    merger: Callable[[Path, str, str | None], MergeOutcome] = run_toolbelt_merge,
    publisher: PublishRunner = publish_pr,
    set_parenter: Callable[[Path, str], SetParentOutcome] = run_toolbelt_set_parent,
    remover: Callable[[RemoveRequest], RemoveOutcome] = run_toolbelt_remove,
    base_syncer: Callable[[Path], SyncBaseOutcome] = run_toolbelt_sync_base,
    behind_feed: BehindBaseFeed | None = None,
    worktree_state_feed: WorktreeStateFeed | None = None,
    worktree_of: Callable[[Path, str], Path | None] = checked_out_worktree,
    github: GithubRequests | None = None,
    slack_settings: SlackConfig | None = None,
    merge_without_review: Sequence[str] = (),
    merge_queue_pause: Mapping[str, PauseHours | None] | None = None,
    review_progress_feed: ReviewProgressFeed | None = None,
    slack_proxy: SlackProxy | None = None,
    merge_queue_tick: float = DEFAULT_MERGE_QUEUE_TICK_SECONDS,
    change_gate: bool = False,
    lookup_cache: LookupCache | None = None,
    transitions: StatusTransitionRecorder | None = None,
    full_refresh_interval: float = DEFAULT_FULL_INTERVAL_SECONDS,
    hint_gap: float = DEFAULT_HINT_GAP_SECONDS,
    webhook_url: str | None = None,
    forwarders: WebhookForwarders | None = None,
    decisions: DecisionBook | None = None,
    proposals: ProposalBook | None = None,
    self_query: AgentQuery | None = None,
    agent_query: AgentQuery | None = None,
    act_workdir: Path = ACT_WORKDIR,
    review_servers: Sequence[LanguageServer] = (PYTHON_SERVER,),
    open_pr: OpenPr = personal_review_module.open_pr,
) -> FastAPI:
    """``cwd_root``: the repo `tt ui` was launched from; its checked-out
    branch is marked current, as `tt g tree` does. ``fetch`` looks up a
    branch's PR status; ``tracker`` returns the configured task tracker;
    ``db_version`` reports when the stack DB changes (default: ``PRAGMA
    data_version`` on a connection held while serving). ``clock`` times the
    polling and caches; ``wall_clock`` (UTC) dates the ages shown; ``local_clock`` is the
    time the merge queue's daily pause hours are read in. Fetched
    task info is cached for ``task_ttl_seconds``. Polling carries on for
    ``grace_seconds`` after the last browser disconnects. The background
    pollers start with the app's lifespan, so an app that is not served (a
    bare ``TestClient``) never polls; tests drive ``app.state.refresher``,
    ``app.state.task_feed`` and ``app.state.structure_watcher`` directly.
    ``client_dist`` is the built web client. ``search_open_prs`` lists the
    user's open PRs (one GitHub call per ``untracked_interval``) and
    ``remote_of`` looks up a checkout's origin: see ``untracked_prs.py``.
    ``slack_settings`` is the ``slack`` section of the config (``None``:
    Slack is off and a task's next action ignores it; see ``slack_config.py``);
    ``merge_without_review`` lists the repos with a no-review policy, whose open
    PRs the Merge button may merge whatever their next action is (see
    ``merge_without_review.py``); ``merge_queue_pause`` the per-repo hours the merge
    queue is paused (a repo that is not listed keeps the default; see
    ``merge_queue_pause.py``); ``slack_proxy`` posts the messages (default: a Haiku session, see
    ``slack_proxy.py``); ``merge_queue_tick`` is how often queued merges are
    checked (see ``merge_queue.py``).
    ``github`` is the client every GitHub request goes through (default: one
    over the signed-in ``gh``'s token, see ``github_requests.py``).
    ``change_gate`` lets a status poll skip the full lookup of a PR GitHub says
    is unchanged (see ``pr_gate.py``); without it every poll is a full lookup.
    ``lookup_cache`` keeps each branch's last good lookup across restarts (see
    ``lookup_cache.py``); without it they are only in memory. ``transitions``
    records when a branch's conflict and CI status change (see
    ``status_transitions.py``); without it nothing is recorded.
    ``webhook_url`` is where ``gh webhook forward`` replays GitHub's webhooks
    to (this server's ``/api/github-webhook``): given, webhooks are forwarded
    for the repos the user administers (see ``webhook_forwarders.py``);
    ``forwarders`` replaces that manager (tests).
    ``search_history`` pages through the user's PRs for the aggregate view
    (kept fresh incrementally, see ``AggregateService``) and
    ``stored_history`` reads the
    stack DB's tracked and archived branches: see ``aggregate_feed.py``.
    ``claims_dir`` is where agents' claim files are (re-read every
    ``claims_tick`` seconds, browser or not; default: ``tick``),
    ``claim_tasks`` lists the tracked branches a claim can resolve to, and
    ``record_claim`` stores each claim read: see ``claims_feed.py``.
    ``work_db_path`` is the work items database, re-read every ``claims_tick``
    seconds with the claims that name its items: see ``work_feed.py``.
    ``transcripts_dir`` is where Claude Code's session transcripts are, read
    every ``spend_interval`` seconds for the spend view: see
    ``spend_feed.py``. ``dispatcher`` decides which tasks an autonomous agent
    should be on (default: one over the real PR lookups, git, claims, screen
    and sign-in; it only decides, see ``autonomous_agents``).
    ``review_servers`` are the language servers the diff review's hover and
    go-to-definition ask (see ``diff_review.language_servers``)."""
    review_sessions = LspSessions(review_servers)
    task_cache = TaskInfoCache(ttl_seconds=task_ttl_seconds, clock=clock)
    hub = EventHub(clock=clock, grace=grace_seconds)

    def repo_merges_without_review(repo_id: int) -> bool:
        return bool(merge_without_review) and allows_merge_without_review(
            tuple(merge_without_review), slug_of_repo(repo_id)
        )

    def branch_status(
        repo_id: int,
        parents: Parents,
        name: str,
        now: datetime,
        lanes: LaneInputs = NO_LANE_INPUTS,
    ):
        """The branch's status; ``lanes`` carries what the claim, Slack, merge
        queue and siblings lanes read (left out where only its next action is
        wanted: the merge queue asks for that to say what can be queued)."""
        fetched = refresher.get(repo_id, name)
        return live_status(
            fetched,
            parent_context(repo_id, parents, name, refresher, now, claims, slack),
            now,
            claims.working(repo_id, name),
            claims.autonomous(repo_id, name),
            slack.context(repo_id, name, fetched, now),
            claims.deciding(repo_id, name),
            claims.validated(repo_id, name),
            _acknowledged_prs(repo_id),
            repo_merges_without_review(repo_id),
            lanes,
            claims.review_pending(repo_id, name),
            claims.park(repo_id, name),
        )

    def publish_claims(changed: set[BranchKey]) -> None:
        """One event for every changed branch and the branches stacked on
        them: whether a branch is claimed decides its next action, and a
        child's follows its parent's."""
        now = wall_clock()
        affected: dict[BranchKey, Parents] = {}
        for repo_id, branch in sorted(changed):
            parents = _all_parents(repo_id)
            for name in descendants(parents, branch):
                affected[(repo_id, name)] = parents
        if not affected:
            return
        hub.publish(
            "claims",
            {
                "branches": [
                    {
                        "branch_id": row_id(repo_id, name),
                        "claim": branch_claim(
                            claims.holders(repo_id, name), now
                        ).model_dump(mode="json"),
                        "status": branch_status(
                            repo_id,
                            parents,
                            name,
                            now,
                            live_lane_inputs(
                                claims.holders(repo_id, name),
                                slack.info(
                                    repo_id, name, refresher.get(repo_id, name), now
                                ),
                                merge_queue.info(repo_id, name),
                                sibling_conflicts.info(repo_id, name),
                            ),
                        ).model_dump(mode="json"),
                    }
                    for (repo_id, name), parents in affected.items()
                ]
            },
        )

    def publish_branches(repo_id: int, parents: Parents, names: list[str]) -> None:
        """A ``status`` event (with its Slack and merge-queue standing) for each
        of ``names``."""
        now = wall_clock()
        for name in names:
            looked_up = refresher.get(repo_id, name)
            info = slack.info(repo_id, name, looked_up, now)
            queue_info = merge_queue.info(repo_id, name)
            sibling_info = sibling_conflicts.info(repo_id, name)
            hub.publish(
                "status",
                {
                    "branch_id": row_id(repo_id, name),
                    "status": branch_status(
                        repo_id,
                        parents,
                        name,
                        now,
                        live_lane_inputs(
                            claims.holders(repo_id, name),
                            info,
                            queue_info,
                            sibling_info,
                        ),
                    ).model_dump(mode="json"),
                    "slack": info.model_dump(mode="json") if info else None,
                    "merge_queue": queue_info.model_dump(mode="json")
                    if queue_info
                    else None,
                    "sibling_conflicts": sibling_info.model_dump(mode="json")
                    if sibling_info
                    else None,
                },
            )

    def publish_status(branch: TrackedBranch, fetched: Fetched) -> None:
        # The cache already holds ``fetched``, so parent contexts see it.
        parents = _all_parents(branch.repo_id)
        publish_branches(branch.repo_id, parents, descendants(parents, branch.branch))
        # The card timeline's "next" lane is folded from the PR's history.
        views.notify("extras")

    def publish_slack(changed: set[BranchKey]) -> None:
        """What a branch's PR is to do next in Slack changes its own status
        and, through its parent, that of the branches stacked on it."""
        for repo_id, branch in sorted(changed):
            parents = _all_parents(repo_id)
            publish_branches(repo_id, parents, descendants(parents, branch))

    decision_book = decisions or DecisionBook(wall_clock=wall_clock)

    def worker_run_states() -> dict[str, str]:
        store = StackStore(default_db_path())
        try:
            return {r.run_id: r.state for r in store.agent_runs() if r.proposal_id}
        finally:
            store.close()

    proposal_settings = load_proposal_settings(default_config_path())
    proposal_book = proposals or ProposalBook(
        wall_clock=wall_clock, max_pending=proposal_settings.max_pending
    )
    #: What the proposer is doing, for the Proposals view (see ``proposal_feed``).
    proposer_status = {"text": ""}
    #: The branches that have a question the user has not answered.
    deciding_keys: set[BranchKey] = set()

    def reload_decisions() -> set[BranchKey]:
        """Reads which branches have an unanswered question; returns those
        that changed."""
        pending = {
            (d.repo_id, d.branch) for d in decision_book.all() if d.status == "pending"
        }
        changed = pending ^ deciding_keys
        deciding_keys.clear()
        deciding_keys.update(pending)
        return changed

    def refresh_decisions() -> None:
        """Updates the cards of the branches whose questions changed (a decision
        was proposed, answered or deleted, here or by another process)."""
        changed = reload_decisions()
        if changed:
            publish_slack(changed)

    reload_decisions()

    #: The branches a validate run reviewed and nothing sent back (the task
    #: reads Personal review, see ``personal_review``).
    validated_keys: set[BranchKey] = set()

    def reload_validated() -> set[BranchKey]:
        """Reads which branches are validated; returns those that changed."""
        store = StackStore(default_db_path())
        try:
            ids = validated_tasks(store)
            found = {
                (t.repo_id, t.name)
                for t in store.tracked_branch_facts()
                if t.task_id in ids
            }
        finally:
            store.close()
        changed = found ^ validated_keys
        validated_keys.clear()
        validated_keys.update(found)
        return changed

    def refresh_validated() -> None:
        changed = reload_validated()
        if changed:
            publish_slack(changed)

    reload_validated()

    #: The branches whose diff is fully viewed in the Review view. Every other
    #: branch reads Review until it is (see ``review_viewed``): one not worked
    #: out yet is not finished, so opening or publishing never gets ahead of it.
    review_finished_keys: set[BranchKey] = set()

    claims = ClaimsFeed(
        directory=claims_dir,
        tasks=claim_tasks,
        on_change=publish_claims,
        record=record_claim,
        wall_clock=wall_clock,
        tick=min(tick, CLAIMS_TICK_SECONDS) if claims_tick is None else claims_tick,
        deciding=lambda repo_id, branch: (repo_id, branch) in deciding_keys,
        validated=lambda repo_id, branch: (repo_id, branch) in validated_keys,
        review_pending=lambda repo_id, branch: (
            (repo_id, branch) not in review_finished_keys
        ),
        park=lambda repo_id, branch: parking.get(repo_id, branch),
    )

    def _park_status(repo_id: int, branch: str):
        fetched = refresher.get(repo_id, branch)
        return fetched.status if fetched is not None else None

    def _park_task_status(repo_id: int, branch: str) -> str | None:
        live = task_feed.get(repo_id, branch)
        return live.status if isinstance(live, api.TaskDetails) else None

    #: Ends the parks that are over and tells the cards (see ``parking``).
    parking = ParkingFeed(
        open_store=lambda: StackStore(default_db_path()),
        world=park_world(
            status=_park_status,
            task_status=_park_task_status,
            deciding=lambda repo_id, branch: (repo_id, branch) in deciding_keys,
        ),
        on_change=publish_claims,
        wall_clock=wall_clock,
        tick=min(tick, CLAIMS_TICK_SECONDS) if claims_tick is None else claims_tick,
    )

    work_board = WorkBoard(
        db_path=work_db_path,
        claims_dir=claims_dir,
        now=wall_clock,
        chats=_work_chats,
    )
    work = WorkFeed(
        board=work_board,
        hub=hub,
        tick=min(tick, CLAIMS_TICK_SECONDS) if claims_tick is None else claims_tick,
    )
    work_writer = WorkWriter(db_path=work_db_path)
    work_write_tasks: set[asyncio.Task[None]] = set()

    activity = ActivityIngest(
        directory=activity_dir, tasks=claim_tasks, wall_clock=wall_clock
    )
    run_transcripts = RunTranscripts(
        ingest=activity, projects=transcripts_dir, wall_clock=wall_clock
    )

    spend = spend_module.SpendFeed(
        db_path=default_db_path,
        projects=transcripts_dir,
        wall_clock=wall_clock,
        interval=spend_interval,
    )

    limits = load_limits(default_config_path())
    requests = github or GithubRequests(clock=clock, wall_clock=wall_clock)
    repo_slugs: dict[int, str | None] = {}

    async def slug_of(repo_id: int) -> str | None:
        """``owner/name`` of a registered repo's GitHub remote."""
        if repo_id not in repo_slugs:
            for registered_id, path, remote_url in _registered_repos():
                repo_slugs[registered_id] = repo_slug(remote_url) or repo_slug(
                    await remote_of(path)
                )
        return repo_slugs.get(repo_id)

    async def slug_of_path(path: Path) -> str | None:
        for repo_id, repo_path, _ in _registered_repos():
            if repo_path == path:
                return await slug_of(repo_id)
        return repo_slug(await remote_of(path))

    async def is_admin(slug: str) -> bool:
        try:
            repo = await requests.get_json(f"repos/{slug}", caller="admin")
        except RateLimited:
            raise
        except RuntimeError:
            return False  # a repo the token cannot see is not one to forward
        return bool(repo.get("permissions", {}).get("admin"))

    async def conditional_get(path: str, etag: str | None) -> ConditionalAnswer:
        return await requests.conditional_get(path, etag, caller="gate")

    if fetch is None:
        pr_graphql = graphql_runner(requests, slug_of_path)

        def look_up_again(owner: Hashable) -> None:
            # A comment was labelled AI-written: look its branch up again now
            # so the card moves the thread to the bots' side. The labels are
            # kept, so this lookup judges nothing.
            branch, root = cast(tuple[str, Path], owner)
            for repo_id, repo_path, _ in _registered_repos():
                if repo_path == root:
                    refresher.refresh(repo_id, branch)

        comment_authors = CommentAuthors(
            CommentLabels(default_comment_authors_path()),
            SdkCommentModel(limits, workdir=state_dir() / "comment_authors"),
            limits,
            wall_clock,
            on_labeled=look_up_again,
            enabled=_classify_comments_on,
        )

        async def fetch_with_runner(branch: str, root: Path) -> PrSnapshot:
            return await fetch_status(
                branch,
                root,
                pr_graphql,
                authors=comment_authors,
                classifying=_classify_comments_on,
            )

        fetch = fetch_with_runner
    search_open_prs = search_open_prs or search_runner(requests)
    search_history = search_history or page_runner(requests)
    pr_comments = pr_comments or comments_runner(requests)

    async def landed_comments(repo_id: int, number: int) -> PrComments:
        slug = await slug_of(repo_id)
        if slug is None:
            raise RuntimeError(f"repo {repo_id} has no GitHub remote")
        return parse_comments(await pr_comments(slug, number))

    runner = AgentRunner(
        db_path=default_db_path,
        claims_dir=claims_dir,
        limits=limits,
        wall_clock=wall_clock,
        query=agent_query,
    )

    async def shared_lookup(branch: str, root: Path) -> PrSnapshot:
        # The agents read PRs through the status refresher, so a task is looked
        # up once however many ask: with the same gate, saved lookups and
        # rate-limit handling, and no second cache of GitHub's answers.
        for repo_id, repo_path, _ in _registered_repos():
            if repo_path == root:
                return await refresher.snapshot(
                    TrackedBranch(repo_id=repo_id, branch=branch, path=root),
                    max_age=DEFAULT_MAX_PR_AGE_SECONDS,
                )
        raise LookupError(f"{root} is not a registered repo")

    def saved_lookup(branch: str, root: Path) -> SavedSnapshot | None:
        for repo_id, repo_path, _ in _registered_repos():
            if repo_path == root:
                return refresher.saved_snapshot(
                    TrackedBranch(repo_id=repo_id, branch=branch, path=root)
                )
        return None

    if dispatcher is None:
        repo_facts = RepoFactsCache()
        dispatcher = Dispatcher(
            tasks=_dispatch_tasks,
            fetch=shared_lookup,
            holders=claims.holders,
            inspect=lambda item: inspect_branch(
                item.repo_path, item.task.branch, item.task.worktree, repo_facts
            ),
            runs=lambda: _agent_runs(wall_clock()),
            enabled=_agents_enabled,
            limits=limits,
            screen=read_screen_state,
            signed_in=claude_signed_in,
            wall_clock=wall_clock,
            launch=lambda decision: _start_run(runner, decision),
            launching=_agents_launching,
            questions=RunQuestions(lambda: StackStore(default_db_path())),
            chat=lambda text, decision, prior: _chat_run(runner, text, decision, prior),
            begin=runner.start,
            resume=lambda answered, decision, prior: _resume_run(
                runner, answered, decision, prior
            ),
            parent_of=lambda repo_id, branch: _all_parents(repo_id).get(branch),
            github_wait=lambda: requests.blocked("graphql"),
            saved=saved_lookup,
            park=lambda repo_id, branch: parking.get(repo_id, branch),
            explain_ci=ci_explainer(
                lambda query, variables: requests.graphql(
                    query, variables, caller="ci_history"
                ),
                slug_of_path,
            ),
        )

    def working_hours() -> WorkingHours:
        return configured_working_hours(default_config_path())

    estimate_hub = ModelHub()

    def set_parent_changed() -> None:
        """A parent change started or ended: tell the card, and publish the
        stack's new shape when the command has written it."""
        views.notify("extras")
        watcher.check()

    set_parents = SetParentTracker(runner=set_parenter, changed=set_parent_changed)

    def remove_changed() -> None:
        """A removal started or ended: tell the card, and publish the stack
        without the branch when the command has dropped it."""
        views.notify("extras")
        watcher.check()

    removals = RemoveTracker(runner=remover, changed=remove_changed)

    def behind_requests() -> list[BehindRequest]:
        """Every tracked branch with the base its stack hangs off."""
        store = StackStore(default_db_path())
        try:
            found = []
            for repo in store.repos():
                parents = store.all_parents(repo.id)
                for name in parents:
                    trunk = stack_trunk(parents, name)
                    if trunk is not None:
                        found.append(
                            BehindRequest(
                                repo_id=repo.id,
                                repo_path=repo.path,
                                branch=name,
                                base=trunk.removeprefix("origin/"),
                            )
                        )
            return found
        finally:
            store.close()

    behind = behind_feed or BehindBaseFeed(
        requests=behind_requests, changed=lambda: views.notify("extras")
    )

    def worktree_requests() -> list[WorktreeRequest]:
        """Every tracked branch."""
        store = StackStore(default_db_path())
        try:
            return [
                WorktreeRequest(repo_id=repo.id, repo_path=repo.path, branch=name)
                for repo in store.repos()
                for name in store.all_parents(repo.id)
            ]
        finally:
            store.close()

    worktree_states = worktree_state_feed or WorktreeStateFeed(
        requests=worktree_requests, changed=lambda: views.notify("extras")
    )

    def base_sync_changed() -> None:
        """A sync with the base started or ended: tell the card, and publish
        the stack's branches when the command has moved them."""
        views.notify("extras")
        watcher.check()

    base_syncs = SyncBaseTracker(
        runner=base_syncer, settled=behind.refresh, changed=base_sync_changed
    )

    def _repo_paths() -> dict[int, Path]:
        store = StackStore(default_db_path())
        try:
            return {repo.id: repo.path for repo in store.repos()}
        finally:
            store.close()

    review_progress = review_progress_feed or ReviewProgressFeed(
        repo_paths=_repo_paths,
        open_store=lambda: ViewedStore(default_review_viewed_path()),
        changed=lambda: views.notify("extras"),
    )

    def tracked_review_progress(
        requests: Sequence[ProgressRequest],
    ) -> dict[BranchKey, api.ReviewProgress]:
        """``review_progress.summaries``, and the branches that reach or leave a
        fully viewed diff are told to their cards (their next action reads
        Review until it is)."""
        found = review_progress.summaries(requests)
        asked = {(request.repo_id, request.branch) for request in requests}
        finished = {key for key, progress in found.items() if review_finished(progress)}
        changed = (finished ^ review_finished_keys) & asked
        review_finished_keys.difference_update(asked)
        review_finished_keys.update(finished)
        if changed:
            publish_slack(changed)
        return found

    def review_gap_of(repo_id: int, branch: str) -> str | None:
        """Why the branch's review is not finished (``None``: it is), read at
        its current tips: the gate before a PR is opened or published. Runs
        git, so not on the event loop."""
        base = diff_base(_all_parents(repo_id), branch)
        return review_gap(
            review_progress.progress_now(ProgressRequest(repo_id, branch, base))
        )

    views = PushedViews(
        hub=hub,
        dispatcher=dispatcher,
        runner=runner,
        spend=spend,
        db_path=default_db_path,
        projects=transcripts_dir,
        enabled=_agents_enabled,
        launching=_agents_launching,
        wall_clock=wall_clock,
        repo_slug=lambda repo_id: slug_of_repo(repo_id),
        pr_facts=lambda repo_id, name: _looked_up_facts(refresher, repo_id, name),
        opening_pr=lambda repo_id, name: (
            (repo_id, name) in personal_review.opening,
            personal_review.notices.get((repo_id, name)),
        ),
        set_parent=set_parents.state,
        remove=removals.state,
        behind_base=behind_base_info(behind, base_syncs),
        worktree_state=worktree_states.state,
        review_progress=tracked_review_progress,
        working_hours=working_hours,
        estimate_hub=estimate_hub,
        priors=lambda: configured_priors(default_config_path()),
        build_proposals=lambda: build_proposals(
            proposal_book, lambda: proposer_status["text"], worker_run_states
        ),
        build_self_review=lambda: build_self_review(
            db_path=default_db_path,
            running=reflector.running is not None,
            blockers=dispatcher.blockers,
            launching=_agents_launching(),
            now=wall_clock(),
        ),
    )

    def set_proposer_status(text: str) -> None:
        if text != proposer_status["text"]:
            proposer_status["text"] = text
            views.notify("proposals")

    def proposer_repos() -> list[str]:
        return [
            repo_slug(remote_url) or path.name
            for _, path, remote_url in _registered_repos()
        ]

    proposer = ProposerRunner(
        db_path=default_db_path,
        workdir=lambda: state_dir() / "proposer",
        limits=limits,
        book=proposal_book,
        repos=proposer_repos,
        history=lambda: proposal_book.all()[-proposal_settings.history_shown :],
        guidelines=lambda: getattr(proposal_book.guidelines(), "body", ""),
        wall_clock=wall_clock,
    )
    curator = CuratorRunner(
        db_path=default_db_path,
        workdir=lambda: state_dir() / "proposer",
        limits=limits,
        book=proposal_book,
        wall_clock=wall_clock,
    )
    curator.on_change = lambda: views.notify("agents", "proposals")
    reflector = ReflectRunner(
        db_path=default_db_path,
        workdir=lambda: state_dir() / "self",
        projects=transcripts_dir,
        limits=limits,
        wall_clock=wall_clock,
        query=self_query,
    )
    reflector.on_change = lambda: views.notify("agents", "self_review")
    actor = ActRunner(
        runner=runner,
        db_path=default_db_path,
        workdir=lambda: act_workdir,
        blockers=lambda: dispatcher.blockers,
        wall_clock=wall_clock,
    )
    self_feed = SelfFeed(
        runner=reflector,
        db_path=default_db_path,
        blockers=lambda: dispatcher.blockers,
        launching=_agents_launching,
        wall_clock=wall_clock,
    )
    proposer.on_change = lambda: views.notify("agents", "proposals")
    proposal_feed = ProposalFeed(
        book=proposal_book,
        runner=proposer,
        db_path=default_db_path,
        settings=proposal_settings,
        blockers=lambda: dispatcher.blockers,
        launching=_agents_launching,
        set_status=set_proposer_status,
        wall_clock=wall_clock,
        curator=curator,
    )

    def worker_repos() -> list[RepoRef]:
        return [
            RepoRef(
                id=repo_id,
                name=path.name,
                slug=repo_slug(remote_url),
                path=path,
            )
            for repo_id, path, remote_url in _registered_repos()
        ]

    async def create_proposal_ticket(proposal, project: str) -> str:
        return await implement_setup.create_ticket(
            proposal,
            project=project,
            limits=limits,
            workdir=state_dir() / "proposer",
        )

    proposal_worker = ProposalWorker(
        book=proposal_book,
        db_path=default_db_path,
        settings=proposal_settings,
        repos=worker_repos,
        blockers=lambda: dispatcher.blockers,
        launching=_agents_launching,
        checkout_problem=implement_setup.checkout_problem,
        create_ticket=create_proposal_ticket,
        append_branch=implement_setup.append_branch,
        head_sha=implement_setup.head_sha,
        start=lambda decision, proposal_id: runner.start(decision, proposal_id),
        wall_clock=wall_clock,
        changed=lambda: views.notify("agents", "proposals"),
    )
    work_chats = WorkChatStarter(
        work_db_path=work_db_path,
        db_path=default_db_path,
        repos=_chat_repos,
        blockers=lambda: [
            b for b in dispatcher.blockers if b.code not in MANUAL_IGNORES
        ],
        signed_in=claude_signed_in,
        checkout_problem=implement_setup.checkout_problem,
        append_branch=implement_setup.append_named_branch,
        head_sha=implement_setup.head_sha,
        start=lambda decision, item_id: runner.start(decision, work_item_id=item_id),
        wall_clock=wall_clock,
    )
    dispatcher.on_tick = lambda: views.notify("agents", "extras")
    dispatcher.on_message_failed = lambda run_id, reason: hub.publish(
        "run_message_failed", {"run_id": run_id, "reason": reason}
    )
    actor.on_message_failed = dispatcher.on_message_failed
    runner.on_change = lambda: views.notify(
        "agents", "extras", "proposals", "self_review"
    )
    spend.on_ingest = lambda: views.notify("spend", "extras")

    async def forwarded_slugs() -> set[str]:
        resolved = {await slug_of(repo_id) for repo_id, _, _ in _registered_repos()}
        return {slug for slug in resolved if slug}

    if forwarders is None and webhook_url is not None:
        forwarders = WebhookForwarders(
            slugs=forwarded_slugs,
            url=webhook_url,
            is_admin=is_admin,
            hooks=GithubHooks(requests),
            ledger=SettingsLedger(),
        )

    sync_slugs: dict[int, str | None] = {}

    def slug_of_repo(repo_id: int) -> str | None:
        """``owner/name`` of a registered repo's remote, from the database."""
        if repo_id not in sync_slugs:
            for registered_id, _, remote_url in _registered_repos():
                sync_slugs[registered_id] = repo_slug(remote_url)
        return sync_slugs.get(repo_id)

    slack: SlackLookup = NO_SLACK
    if slack_settings is not None:
        slack = SlackTracker(
            posts=_slack_posts,
            skipped=_slack_skipped_prs,
            slug_of=slug_of_repo,
            bump_after=slack_settings.bump_after,
            permalink=slack_settings.permalink,
        )

    def webhook_problems() -> list[api.RepoWebhook]:
        """The repos the user administers whose webhook is not working."""
        if forwarders is None:
            return []
        problems = []
        for repo_id, _, remote_url in _registered_repos():
            slug = repo_slugs.get(repo_id) or repo_slug(remote_url)
            problem = forwarders.problem(slug) if slug else None
            if problem is not None:
                problems.append(
                    api.RepoWebhook(
                        repo_id=repo_id, state=problem.state, problem=problem.text
                    )
                )
        return problems

    if forwarders is not None:
        forwarders.on_change = lambda: hub.publish(
            "webhooks",
            {
                "webhooks": [
                    problem.model_dump(mode="json") for problem in webhook_problems()
                ]
            },
        )

    def webhooks_live(repo_id: int) -> bool:
        slug = repo_slugs.get(repo_id)
        return forwarders is not None and slug is not None and forwarders.is_live(slug)

    def on_status_change(branch: TrackedBranch, fetched: Fetched) -> None:
        """A lookup changed a branch's PR: update the cards, and let the agents'
        dispatcher decide on it now instead of at its next tick."""
        publish_status(branch, fetched)
        dispatcher.wake()

    refresher = StatusRefresher(
        branches=_tracked_branches,
        fetch=fetch,
        hub=hub,
        on_change=on_status_change,
        clock=clock,
        interval=refresh_interval,
        settled_interval=settled_refresh_interval,
        concurrency=concurrency,
        tick=tick,
        wall_clock=wall_clock,
        branch_id=row_id,
        gate=(
            GithubChangeGate(PrGate(conditional_get), slug_of) if change_gate else None
        ),
        persist=lookup_cache,
        observe=transitions.observe if transitions else None,
        full_interval=full_refresh_interval,
        hint_gap=hint_gap,
        pushed=webhooks_live,
    )

    def record_task_status_history(
        task: LinkedTask, history: TaskStatusHistory
    ) -> bool:
        store = StackStore(default_db_path())
        try:
            return store.record_task_status_history(task.repo_id, task.branch, history)
        finally:
            store.close()

    task_feed = TaskFeed(
        tasks=lambda: _linked_tasks(tracker()),
        cache=task_cache,
        hub=hub,
        tick=tick,
        record_history=record_task_status_history,
        on_history_change=lambda: views.notify("extras"),
    )

    untracked_feed = UntrackedPrFeed(
        repos=_tracked_repos,
        search=search_open_prs,
        hub=hub,
        remote_of=remote_of,
        clock=clock,
        interval=untracked_interval,
        tick=tick,
    )

    landed_feed = LandedPrFeed(
        landed=_landed_branches,
        acknowledged=_acknowledged_prs,
        acknowledge=_acknowledge_pr,
        comments=landed_comments,
        hub=hub,
        wall_clock=wall_clock,
        clock=clock,
        tick=tick,
    )

    def pr_finished(repo_id: int, branch: str) -> bool:
        fetched = refresher.get(repo_id, branch)
        return (
            fetched is not None
            and fetched.status is not None
            and fetched.status.pr in (PrState.MERGED, PrState.CLOSED)
        )

    def estimate_accuracy() -> api.EstimateAccuracy:
        store = StackStore(default_db_path())
        try:
            return estimate_track_record(store, working_hours())
        finally:
            store.close()

    aggregates = AggregateService(
        search=search_history,
        history=stored_history,
        remote_of=remote_of,
        finished=pr_finished,
        wall_clock=wall_clock,
        estimate_accuracy=estimate_accuracy,
    )
    estimate_job = EstimateJob(
        db_path=default_db_path,
        lives=aggregates.lives,
        hours=working_hours,
        wall_clock=wall_clock,
        changed=lambda: views.notify("extras"),
        hub=estimate_hub,
        priors=lambda: configured_priors(default_config_path()),
    )

    # The default change signal needs a connection held for as long as the app
    # serves (``data_version`` is per connection), opened on the event loop's
    # thread, which is where the watcher reads it.
    held_store: list[StackStore] = []

    def held_data_version() -> int:
        if not held_store:
            held_store.append(StackStore(default_db_path()))
        return held_store[0].data_version()

    watcher = StructureWatcher(
        version=db_version or held_data_version, hub=hub, tick=tick
    )

    # Tracked branches, runs and settings live in the stack DB: when it
    # changes, what the cards and the Agents view show may have too.
    def reload_slack_posts() -> None:
        """Another process recorded a post (``toolbelt slack link``): read the
        posts again and update the cards of the PRs whose posts changed."""
        if not isinstance(slack, SlackTracker):
            return
        changed_prs = slack.reload()
        if not changed_prs:
            return
        affected: set[BranchKey] = set()
        for tracked in _tracked_branches():
            looked_up = refresher.get(tracked.repo_id, tracked.branch)
            if (
                looked_up is not None
                and looked_up.facts is not None
                and (slug_of_repo(tracked.repo_id), looked_up.facts.number)
                in changed_prs
            ):
                affected.add(tracked.key)
        if affected:
            publish_slack(affected)

    def on_database_change() -> None:
        views.notify("agents", "extras")
        reload_slack_posts()
        refresh_decisions()
        refresh_validated()

    watcher.on_change = on_database_change

    def branch_next(repo_id: int, name: str) -> api.NextActionInfo | None:
        status = branch_status(repo_id, _all_parents(repo_id), name, wall_clock())
        return status.next if isinstance(status, api.LoadedStatus) else None

    def next_kind(repo_id: int, name: str) -> str | None:
        action = branch_next(repo_id, name)
        return action.kind if action else None

    def can_merge_without_review(repo_id: int, name: str) -> bool:
        status = branch_status(repo_id, _all_parents(repo_id), name, wall_clock())
        return isinstance(status, api.LoadedStatus) and status.can_merge_without_review

    def queueable(repo_id: int, name: str) -> bool:
        """Its next action is Waiting on CI, or it is approved and blocked on a
        parent PR that is still open (a claimed or deciding branch reads
        differently, so it is not queueable)."""
        if next_kind(repo_id, name) not in (WAIT_CI, BLOCKED):
            return False
        on = stacked_on(repo_id, name)
        if on is None:
            return True
        fetched = refresher.get(repo_id, on.branch)
        return (
            fetched is not None
            and fetched.status is not None
            and fetched.status.pr in (PrState.OPEN, PrState.DRAFT)
        )

    def stacked_on(repo_id: int, name: str) -> StackedOn | None:
        parent = _all_parents(repo_id).get(name)
        if parent is None or parent not in _all_parents(repo_id):
            return None
        fetched = refresher.get(repo_id, parent)
        number = fetched.facts.number if fetched and fetched.facts else None
        return StackedOn(parent, number)

    def repo_path_of(repo_id: int) -> Path | None:
        store = StackStore(default_db_path())
        try:
            return next((r.path for r in store.repos() if r.id == repo_id), None)
        finally:
            store.close()

    # GitHub's word on a PR that has merged or closed (it never changes), by
    # repo and PR number.
    parent_prs: dict[tuple[int, int], tuple[str, str | None]] = {}

    def parent_pr(row: MergeQueueRow) -> tuple[str, str | None] | None:
        """``(state, squash commit)`` of the PR ``row`` was stacked on."""
        assert row.parent_pr is not None
        key = (row.repo_id, row.parent_pr)
        if key not in parent_prs:
            path = repo_path_of(row.repo_id)
            found = pr_merge_state(path, row.parent_pr) if path else None
            if found is None or found[0] == "OPEN":
                return found
            parent_prs[key] = found
        return parent_prs[key]

    def parent_state(row: MergeQueueRow) -> PrState | None:
        if row.parent_branch is None:
            return None
        if row.parent_branch in _all_parents(row.repo_id):
            fetched = refresher.get(row.repo_id, row.parent_branch)
            return fetched.status.pr if fetched and fetched.status else PrState.NONE
        found = parent_pr(row)  # merged: ``sync`` forgot the branch
        return {
            "MERGED": PrState.MERGED,
            "CLOSED": PrState.CLOSED,
            "OPEN": PrState.OPEN,
        }.get(found[0] if found else "", PrState.NONE)

    def trunk_of(repo_id: int, name: str) -> str | None:
        parents = _all_parents(repo_id)
        while parents.get(name) in parents:
            name = parents[name]
        return parents.get(name)

    def on_trunk(row: MergeQueueRow) -> bool:
        fetched = refresher.get(row.repo_id, row.branch)
        return (
            fetched is not None
            and fetched.facts is not None
            and fetched.facts.base_ref == trunk_of(row.repo_id, row.branch)
        )

    def base_problem(row: MergeQueueRow) -> str | None:
        """Why a PR queued on the trunk is not based on it: the queue only ever
        merges into the trunk."""
        if row.parent_branch is not None or on_trunk(row):
            return None
        fetched = refresher.get(row.repo_id, row.branch)
        base = fetched.facts.base_ref if fetched and fetched.facts else "unknown"
        return (
            f"its PR is based on {base}, not the trunk "
            f"({trunk_of(row.repo_id, row.branch)}), and the queue only merges "
            "into the trunk."
        )

    def ready_to_land(row: MergeQueueRow) -> bool:
        """The PR is based on the trunk and, when it was stacked, only with what
        its parent landed: its parent has merged, GitHub has retargeted it onto
        the trunk, and its head contains the parent's squash commit."""
        if row.parent_branch is None:
            return on_trunk(row)
        fetched = refresher.get(row.repo_id, row.branch)
        found = parent_pr(row)
        path = repo_path_of(row.repo_id)
        return (
            parent_state(row) is PrState.MERGED
            and on_trunk(row)
            and fetched is not None
            and fetched.facts is not None
            and found is not None
            and found[1] is not None
            and path is not None
            and contains_commit(path, found[1], fetched.facts.head_oid)
        )

    def follows_sync(row: MergeQueueRow, head: str) -> bool:
        trunk = trunk_of(row.repo_id, row.branch)
        path = repo_path_of(row.repo_id)
        if row.parent_branch is None or trunk is None or path is None:
            return False
        return is_sync_merge(path, row.head_oid, head, refs=(row.parent_branch, trunk))

    def agent_pushed(row: MergeQueueRow, head: str) -> bool:
        """An autonomous agent run started on the queued head: the new head is
        what it pushed."""
        store = StackStore(default_db_path())
        try:
            runs = store.agent_runs(since=row.queued_at)
        finally:
            store.close()
        return any(
            r.repo_id == row.repo_id
            and r.branch == row.branch
            and r.trigger in TRIGGERS
            and r.head_sha == row.head_oid
            for r in runs
        )

    async def land(
        repo_id: int, name: str, match_head: str | None = None
    ) -> LandResult:
        """Merges the branch's PR when its next action is Merge (or its repo has
        a no-review policy and the PR can be merged now): what the Merge
        button and the merge queue do (the queue only if the PR's head is still
        ``match_head``). Raises ``LandRefused`` when it cannot."""
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise LandRefused(404, "no such branch")
        status = branch_status(repo_id, parents, name, wall_clock())
        if (
            not isinstance(status, api.LoadedStatus)
            or not (status.next.kind == "merge" or status.can_merge_without_review)
            or status.pr_url is None
        ):
            raise LandRefused(
                409,
                "Nothing to merge: the branch's next action is not Merge, and its "
                "repo does not allow merging without review.",
            )

        def repo_path() -> Path | None:
            store = StackStore(default_db_path())
            try:
                return next((r.path for r in store.repos() if r.id == repo_id), None)
            finally:
                store.close()

        path = await asyncio.to_thread(repo_path)
        if path is None:
            raise LandRefused(404, "no such repo")
        outcome = await asyncio.to_thread(merger, path, status.pr_url, match_head)
        return LandResult(ok=outcome.ok, output=outcome.output)

    async def land_queued(
        repo_id: int, name: str, match_head: str | None
    ) -> LandResult:
        try:
            return await land(repo_id, name, match_head)
        except LandRefused as refused:
            return LandResult(ok=False, output=refused.detail)

    merge_queue = MergeQueue(
        entries=_merge_queue_entries,
        add=_add_to_merge_queue,
        remove=_remove_from_merge_queue,
        branches=_tracked_branches,
        fetched=refresher.get,
        next_kind=next_kind,
        can_merge_without_review=can_merge_without_review,
        queueable=queueable,
        stacked_on=stacked_on,
        parent_state=parent_state,
        ready_to_land=ready_to_land,
        base_problem=base_problem,
        is_sync_merge=follows_sync,
        agent_pushed=agent_pushed,
        land=land_queued,
        wall_clock=wall_clock,
        local_clock=local_clock,
        pause_hours=lambda repo_id: pause_hours_for(
            merge_queue_pause or {}, slug_of_repo(repo_id)
        ),
        changed=publish_slack,
        tick=merge_queue_tick,
    )

    def publish_sibling_conflicts(changed: set[BranchKey]) -> None:
        """Only the branches themselves change: their conflicts do not move any
        other branch's next action."""
        for repo_id, branch in sorted(changed):
            publish_branches(repo_id, _all_parents(repo_id), [branch])

    sibling_conflicts = SiblingConflictTracker(
        branches=_tracked_branches,
        parents=_all_parents,
        fetched=refresher.get,
        cache=_StoredConflictCache(),
        on_change=publish_sibling_conflicts,
        hub=hub,
        branch_id=row_id,
    )

    slack_service = (
        SlackService(
            config=slack_settings,
            tracker=slack,
            send_message=(slack_proxy or SlackProxy()).send,
            branches=_tracked_branches,
            fetched=refresher.get,
            parents=_all_parents,
            slug_of=slug_of_repo,
            next_action=branch_next,
            posts=_slack_posts,
            save=_save_slack_posts,
            skip=_skip_slack,
            unskip=_unskip_slack,
            record_session=_record_slack_session,
            wall_clock=wall_clock,
            changed=publish_slack,
        )
        if slack_settings is not None and isinstance(slack, SlackTracker)
        else None
    )
    bump_watcher = (
        BumpWatcher(
            tracker=slack,
            branches=_tracked_branches,
            fetched=refresher.get,
            wall_clock=wall_clock,
            on_change=publish_slack,
        )
        if isinstance(slack, SlackTracker)
        else None
    )

    async def pr_opened(repo_id: int, branch: str, post_in_slack: bool) -> None:
        """The approved branch's PR exists: look it up (the card reads
        its Next from it), and post it in Slack when asked."""
        path = next((p for r, p, _ in _registered_repos() if r == repo_id), None)
        assert path is not None
        await refresher.snapshot(
            TrackedBranch(repo_id=repo_id, branch=branch, path=path), max_age=0
        )
        if not post_in_slack:
            return
        if slack_service is None:
            raise ReviewRefused("The PR is open, but Slack is not configured.")
        try:
            draft = await asyncio.to_thread(slack_service.draft, repo_id, branch, None)
            await slack_service.send(
                api.SlackSendRequest(
                    id=row_id(repo_id, branch),
                    kind="post",
                    thread_ts=None,
                    groups=[
                        api.SlackPostGroup(
                            channel=group.channel.id,
                            text=group.text,
                            assignee_id=group.assignee.id if group.assignee else None,
                            prs=[
                                api.SlackPrRef(
                                    repo=pr.repo,
                                    number=pr.number,
                                    assignee_id=pr.assignee.id if pr.assignee else None,
                                )
                                for pr in group.prs
                                if pr.included
                            ],
                        )
                        for group in draft.groups
                        if any(pr.included for pr in group.prs)
                    ],
                )
            )
        except (SlackNotApplicable, SlackUnknown) as error:
            raise ReviewRefused(
                f"The PR is open, but not posted in Slack: {error}"
            ) from error

    def reviewed_diffs(repo: Path, base: str, branch: str) -> list[FileDiff]:
        tracked = next(
            (
                set(_all_parents(r))
                for r, path, _ in _registered_repos()
                if path == repo
            ),
            set(),
        )
        return RevisionPair.resolve(
            repo, base=base, head=branch, base_is_trunk=base not in tracked
        ).file_diffs()

    def review_changed(key: BranchKey) -> None:
        """A branch's personal review changed (a verdict, its PR opening)."""
        refresh_validated()
        publish_slack({key})
        views.notify("extras")

    personal_review = PersonalReview(
        open_store=lambda: StackStore(default_db_path()),
        repo_path=lambda repo_id: next(
            (p for r, p, _ in _registered_repos() if r == repo_id), None
        ),
        file_diffs=reviewed_diffs,
        base_of=lambda repo_id, branch: _all_parents(repo_id).get(branch),
        open_pr=open_pr,
        opened=pr_opened,
        wall_clock=wall_clock,
        changed=review_changed,
        review_gap=review_gap_of,
    )

    async def pr_target(repo_id: int, branch: str) -> PrTarget | None:
        """The branch's open PR, whose existing review threads the Review view
        shows (a review is never posted to it)."""
        looked_up = refresher.get(repo_id, branch)
        status = looked_up.status if looked_up is not None else None
        facts = looked_up.facts if looked_up is not None else None
        if status is None or status.pr is PrState.NONE or facts is None:
            return None
        slug = await slug_of(repo_id)
        if facts.state != "OPEN" or status.url is None or slug is None:
            return None
        return PrTarget(slug=slug, number=facts.number, url=status.url)

    async def review_target(repo_id: int, branch: str) -> ReviewTarget:
        """Where a review of the branch goes: its personal review (a validated
        task with no PR yet). It is never posted to GitHub."""
        looked_up = refresher.get(repo_id, branch)
        status = looked_up.status if looked_up is not None else None
        if status is not None and status.pr is not PrState.NONE:
            return NoTarget(
                "Request changes is not available: this branch has a PR, and "
                "nothing is posted to GitHub. Your comments are kept."
            )
        if (repo_id, branch) in validated_keys:
            return PersonalTarget()
        return NoTarget(
            "Request changes is not available: this branch is not awaiting its "
            "personal review. Your comments are kept."
        )

    review_comments = ReviewComments(
        lambda: SentCommentStore(default_review_comments_path())
    )
    github_reviews = GithubReviews(requests)
    review_submitter = ReviewSubmitter(
        comments=review_comments,
        personal=personal_review,
        publish=lambda event: hub.publish("review_submit", event),
    )
    review_asker = ReviewAsker(
        comments=review_comments,
        chat=branch_chat
        or DispatcherChat(
            dispatcher=dispatcher,
            runner=runner,
            conversations=views.conversations,
            open_store=lambda: StackStore(default_db_path()),
        ),
        publish=lambda event: hub.publish("review_comment", event),
    )

    task_status_sync = TaskStatusSync(
        branches=_tracked_branches,
        fetched=refresher.get,
        linked=lambda repo_id, branch: _linked_tracker(tracker(), repo_id, branch),
        moved=_task_status_moved,
        record=_record_task_status_move,
        wall_clock=wall_clock,
    )

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        watcher.check()  # baseline: only later writes are changes
        _abandon_agent_runs(wall_clock())
        await refresher.restore()
        tasks = [
            asyncio.create_task(refresher.run()),
            asyncio.create_task(review_progress.run()),
            asyncio.create_task(task_feed.run()),
            asyncio.create_task(claims.run()),
            asyncio.create_task(parking.run()),
            asyncio.create_task(work.run()),
            asyncio.create_task(activity.run()),
            asyncio.create_task(run_transcripts.run()),
            asyncio.create_task(spend.run()),
            asyncio.create_task(dispatcher.run()),
            asyncio.create_task(untracked_feed.run()),
            asyncio.create_task(landed_feed.run()),
            asyncio.create_task(watcher.run()),
            asyncio.create_task(aggregates.run()),
            asyncio.create_task(estimate_job.run()),
            asyncio.create_task(views.run()),
            asyncio.create_task(proposal_feed.run()),
            asyncio.create_task(proposal_worker.run()),
            asyncio.create_task(self_feed.run()),
        ]
        if forwarders is not None:
            tasks.append(asyncio.create_task(forwarders.run()))
        if bump_watcher is not None:
            tasks.append(asyncio.create_task(bump_watcher.run()))
        tasks.append(asyncio.create_task(merge_queue.run()))
        tasks.append(asyncio.create_task(sibling_conflicts.run()))
        tasks.append(asyncio.create_task(behind.run(hub)))
        tasks.append(asyncio.create_task(worktree_states.run(hub)))
        tasks.append(asyncio.create_task(task_status_sync.run()))
        try:
            yield
        finally:
            hub.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.to_thread(review_sessions.close)
            for store in held_store:
                store.close()

    app = FastAPI(
        title="toolbelt",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.hub = hub
    app.state.refresher = refresher
    # The parks' world reads the status refresher and the task feed, so it is read once they exist.
    parking.reload()
    app.state.task_feed = task_feed
    app.state.parking = parking
    app.state.claims_feed = claims
    app.state.work_feed = work
    app.state.untracked_feed = untracked_feed
    app.state.landed_feed = landed_feed
    app.state.structure_watcher = watcher
    app.state.aggregates = aggregates
    app.state.spend_feed = spend
    app.state.dispatcher = dispatcher
    app.state.personal_review = personal_review
    app.state.agent_runner = runner
    app.state.forwarders = forwarders
    app.state.slack = slack
    app.state.merge_queue = merge_queue
    #: ``await app.state.sibling_conflicts.fresh_conflicts_for(repo_id, branch)``
    #: before a review starts or a merge runs.
    app.state.sibling_conflicts = sibling_conflicts
    app.state.github = requests
    app.state.views = views
    app.state.review_progress = review_progress
    app.include_router(
        review_router(
            review_sessions,
            fetch_base=lambda repo, base: behind.fetch_base(
                repo, base, max_age=REVIEW_FETCH_MAX_AGE_SECONDS
            ),
        )
    )

    def review_viewed_changed(repo_id: int, head: str) -> None:
        hub.publish("review_viewed", {"repo_id": repo_id, "head": head})
        views.notify("extras")

    def _park_pr_number(repo_id: int, branch: str) -> int | None:
        fetched = refresher.get(repo_id, branch)
        return fetched.facts.number if fetched and fetched.facts else None

    app.include_router(
        parking_router(
            open_store=lambda: StackStore(default_db_path()),
            branch_ref=lambda row: branch_ref(row),
            pr_number=_park_pr_number,
            reload=parking.reload,
            wall_clock=wall_clock,
        )
    )
    app.include_router(
        review_viewed_router(
            open_store=lambda: ViewedStore(default_review_viewed_path()),
            changed=review_viewed_changed,
        )
    )
    app.include_router(
        review_comment_router(
            comments_of=review_comments,
            asker=review_asker,
            reviews=github_reviews,
            submitter=review_submitter,
            target_of=review_target,
            pr_of=pr_target,
        )
    )

    @app.get("/assets/{path:path}", include_in_schema=False, response_model=None)
    def asset(path: str) -> FileResponse:
        root = (client_dist / "assets").resolve()
        file = (root / path).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise HTTPException(status_code=404)
        # Content-hashed file names: cacheable for good.
        return FileResponse(
            file, headers={"Cache-Control": "public, max-age=31536000, immutable"}
        )

    # The mark is linked from index.html; `/favicon.ico` is what browsers ask
    # for without looking at the page, so it serves the same SVG.
    @app.get("/favicon.svg", include_in_schema=False, response_model=None)
    @app.get("/favicon.ico", include_in_schema=False, response_model=None)
    def favicon() -> FileResponse:
        file = client_dist / "favicon.svg"
        if not file.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(
            file,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/", include_in_schema=False, response_model=None)
    def index() -> FileResponse | PlainTextResponse:
        page = client_dist / "index.html"
        if not page.is_file():
            return PlainTextResponse(
                "The web client is not built: run `pnpm install && pnpm build` "
                "in web/ (`tt ui` does this itself).",
                status_code=503,
            )
        # The page's assets are content-hashed; the shell must not be cached.
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/api/snapshot", response_model=api.Snapshot)
    async def snapshot() -> api.Snapshot:
        # The claims loop ticks about once a second; bring the claims up to
        # date first, so a page that asks for the snapshot before its stream
        # opens never sees them older than its own request (on the event
        # loop, where the feed lives; a change is published before the
        # version is read, so it is in this snapshot).
        claims.poll()
        # Questions asked by another process are read from the database here
        # too: its watcher only runs while a page is connected.
        await asyncio.to_thread(reload_decisions)
        await asyncio.to_thread(reload_validated)
        # Read before the branches: an event published meanwhile then makes
        # the snapshot look stale to /api/events, never the other way round.
        version = hub.version
        return build_snapshot(
            cwd_root,
            tracker=tracker(),
            refresher=refresher,
            task_feed=task_feed,
            untracked=untracked_feed.get(),
            landed_prs=landed_feed.get(),
            now=wall_clock(),
            version=version,
            claims=claims,
            extras=views.extras,
            agents=views.agents,
            proposals=views.proposals,
            spend=views.spend,
            webhooks=webhook_problems(),
            slack=slack,
            merge_queue=merge_queue,
            sibling_conflicts=sibling_conflicts,
            merge_without_review=repo_merges_without_review,
        )

    @app.get("/api/estimate", response_model=api.EstimateBreakdown)
    async def estimate_breakdown(id: str = Query(...)) -> api.EstimateBreakdown:
        """What the estimate popup of a card shows: every model's answer,
        read from what the background computation stored."""
        found = views.breakdowns.get(id)
        if found is None:
            raise HTTPException(status_code=404, detail="no estimate for this task")
        return found

    @app.get("/api/aggregate", response_model=api.Aggregate)
    async def aggregate(
        weeks: int = Query(aggregate_view.DEFAULT_WEEKS),
        repo: str | None = Query(None),
        refresh: bool = Query(False),
    ) -> api.Aggregate:
        # Use the background-refreshed history; an early request can warm it.
        if weeks not in aggregate_view.WINDOWS:
            raise HTTPException(
                status_code=400,
                detail=f"weeks must be one of {list(aggregate_view.WINDOWS)}",
            )
        try:
            return await aggregates.get(weeks, repo or None, refresh=refresh)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/spend", response_model=api.Spend)
    async def spend_view(
        days: int = Query(spend_module.DEFAULT_BREAKDOWN_DAYS),
    ) -> api.Spend:
        if days not in spend_module.BREAKDOWN_DAYS:
            raise HTTPException(
                status_code=400,
                detail=f"days must be one of {list(spend_module.BREAKDOWN_DAYS)}",
            )
        return await asyncio.to_thread(spend.spend, days)

    @app.get("/api/work", response_model=api.WorkList)
    async def work_items() -> api.WorkList:
        return api.WorkList(items=await asyncio.to_thread(work_board.items))

    async def work_checked(item_id: str, *checks: Callable[[], None]) -> None:
        """Runs the cheap checks of a work item write: 404 when the item does
        not exist, 422 when a check refuses."""
        try:
            await asyncio.to_thread(work_writer.check_exists, item_id)
        except WorkItemError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        for check in checks:
            try:
                await asyncio.to_thread(check)
            except WorkItemError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

    def work_write_in_background(item_id: str, write: Callable[[], None]) -> None:
        """Does the write after the request has been answered; the ``work``
        event follows it, or ``work_failed`` says why it did not happen."""

        async def run() -> None:
            try:
                await asyncio.to_thread(write)
            except Exception as error:  # noqa: BLE001 - reported on the item
                hub.publish("work_failed", {"item_id": item_id, "reason": str(error)})
                return
            await asyncio.to_thread(work.poll)

        task = asyncio.create_task(run())
        work_write_tasks.add(task)
        task.add_done_callback(work_write_tasks.discard)

    @app.post("/api/work", status_code=202, response_model=api.WorkWriteAccepted)
    async def create_work_item(body: api.WorkCreate) -> api.WorkWriteAccepted:
        """Create an item. Answers ``202`` with the new id once the row is in
        (the id comes from the insert, a local write of milliseconds); the
        ``work`` event carries the item."""
        try:
            await asyncio.to_thread(
                lambda: work_writer.check_create(
                    title=body.title,
                    parent_id=body.parent_id,
                    depends_on=body.depends_on,
                )
            )
            item_id = await asyncio.to_thread(
                lambda: work_writer.create(
                    title=body.title,
                    description=body.description,
                    priority=body.priority,
                    parent_id=body.parent_id,
                    depends_on=body.depends_on,
                )
            )
        except WorkItemError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        await asyncio.to_thread(work.poll)
        return api.WorkWriteAccepted(id=item_id)

    @app.patch(
        "/api/work/{item_id}", status_code=202, response_model=api.WorkWriteAccepted
    )
    async def update_work_item(
        item_id: str, body: api.WorkUpdate
    ) -> api.WorkWriteAccepted:
        """Change the fields the body names; ``status`` closes (with
        ``close_reason``) or reopens."""
        sent = body.model_fields_set
        update = ItemUpdate(
            title=body.title,
            description=body.description,
            priority=body.priority,
            parent_id=Change(
                None if body.parent_id is None else WorkItemId(body.parent_id)
            )
            if "parent_id" in sent
            else None,
        )
        await work_checked(
            item_id,
            lambda: work_writer.check_update(
                item_id, title=body.title, parent_id=body.parent_id
            ),
        )
        work_write_in_background(
            item_id,
            lambda: work_writer.update(
                item_id,
                update,
                status=body.status,
                close_reason=body.close_reason,
            ),
        )
        return api.WorkWriteAccepted(id=item_id)

    @app.delete(
        "/api/work/{item_id}", status_code=202, response_model=api.WorkWriteAccepted
    )
    async def delete_work_item(item_id: str) -> api.WorkWriteAccepted:
        """Delete the item for good; its children stay, with no parent."""
        await work_checked(item_id)
        work_write_in_background(item_id, lambda: work_writer.delete(item_id))
        return api.WorkWriteAccepted(id=item_id)

    @app.post(
        "/api/work/{item_id}/comments",
        status_code=202,
        response_model=api.WorkWriteAccepted,
    )
    async def comment_on_work_item(
        item_id: str, body: api.WorkCommentCreate
    ) -> api.WorkWriteAccepted:
        if not body.body.strip():
            raise HTTPException(status_code=422, detail="a comment needs text")
        await work_checked(item_id)
        work_write_in_background(
            item_id, lambda: work_writer.comment(item_id, body.body)
        )
        return api.WorkWriteAccepted(id=item_id)

    @app.post(
        "/api/work/{item_id}/chat",
        status_code=202,
        response_model=api.WorkWriteAccepted,
    )
    async def chat_about_work_item(
        item_id: str, body: api.WorkChatStart
    ) -> api.WorkWriteAccepted:
        """Start an agent chat for the item in a new worktree of the repo. The
        worktree and the agent's first run are made in the background (seconds:
        branching, installing, starting); the item's ``chats`` and ``claims``
        show it, and ``work_failed`` says why it did not start."""
        try:
            item, _ = await asyncio.to_thread(work_chats.check, item_id, body.repo_id)
        except WorkItemError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except WorkChatRefused as refused:
            raise HTTPException(status_code=422, detail=str(refused)) from refused

        async def start() -> None:
            try:
                await work_chats.start(str(item.id), body.repo_id, body.text)
            except Exception as error:  # noqa: BLE001 - reported on the item
                hub.publish(
                    "work_failed", {"item_id": str(item.id), "reason": str(error)}
                )
            await asyncio.to_thread(work.poll)

        task = asyncio.create_task(start())
        work_write_tasks.add(task)
        task.add_done_callback(work_write_tasks.discard)
        return api.WorkWriteAccepted(id=str(item.id))

    @app.put(
        "/api/work/{item_id}/dependencies",
        status_code=202,
        response_model=api.WorkWriteAccepted,
    )
    async def set_work_item_dependencies(
        item_id: str, body: api.WorkDependenciesSet
    ) -> api.WorkWriteAccepted:
        """Replace the items it depends on (its ``blocks`` dependencies)."""
        await work_checked(
            item_id, lambda: work_writer.check_dependencies(item_id, body.depends_on)
        )
        work_write_in_background(
            item_id, lambda: work_writer.set_dependencies(item_id, body.depends_on)
        )
        return api.WorkWriteAccepted(id=item_id)

    @app.get("/api/work/{item_id}", response_model=api.WorkItemDetail)
    async def work_item(item_id: str) -> api.WorkItemDetail:
        detail = await asyncio.to_thread(work_board.detail, item_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"no work item {item_id}")
        return detail

    @app.get("/api/agents", response_model=api.Agents)
    async def agents_view() -> api.Agents:
        def build() -> api.Agents:
            store = StackStore(default_db_path())
            try:
                enabled = store.get_setting(AGENTS_ENABLED_SETTING, "false") == "true"
                launching = store.get_setting(AGENTS_LAUNCH_SETTING, "false") == "true"
                return build_agents(
                    dispatcher,
                    store,
                    enabled=enabled,
                    launching=launching,
                    now=wall_clock(),
                )
            finally:
                store.close()

        return await asyncio.to_thread(build)

    @app.get("/api/agents/definitions", response_model=api.AgentDefinitions)
    async def agent_definitions_view() -> api.AgentDefinitions:
        return build_agent_definitions(limits)

    @app.post("/api/merge", status_code=202)
    async def merge_branch(body: api.MergeRequest) -> dict[str, bool]:
        """Merge the branch's PR. It is merged in the background: the PR reads
        ``merging`` until done, and a failure is its merge-queue ``notice``."""
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")
        try:
            merge_queue.merge_now(repo_id, name)
        except MergeQueueRefused as refused:
            raise HTTPException(status_code=409, detail=str(refused)) from refused
        return {"merging": True}

    @app.post("/api/set-parent", status_code=202)
    async def set_branch_parent(body: api.SetParentRequest) -> dict[str, bool]:
        """Repoint the branch's stack parent with `toolbelt git set-parent`, run
        in the branch's worktree in the background: the card reads
        ``setting`` until done, and the command's reason for refusing (an
        unknown branch, a cycle, the branch itself) is its ``notice``."""
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")
        if body.parent == parents[name]:
            raise HTTPException(
                status_code=409, detail=f"'{body.parent}' is already its parent."
            )
        repo_path = await asyncio.to_thread(_repo_path, repo_id)
        if repo_path is None:
            raise HTTPException(status_code=404, detail="no such repo")
        worktree = await asyncio.to_thread(worktree_of, repo_path, name)
        if worktree is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"'{name}' is not checked out in any worktree: "
                    "`toolbelt git set-parent` runs in the branch's worktree."
                ),
            )
        if not set_parents.start(
            repo_id, name, worktree=worktree, new_parent=body.parent
        ):
            raise HTTPException(
                status_code=409, detail="Its parent is already being set."
            )
        return {"setting": True}

    @app.post("/api/sync-base", status_code=202)
    async def sync_with_base(body: api.SyncBaseRequest) -> dict[str, bool]:
        """Merge the base branch into the branch's stack and push, with
        `toolbelt git sync --merge-base-branch` run in the branch's worktree
        in the background: the card reads ``syncing`` until done, and the
        command's reason for stopping (a conflict, a stack branch with no
        worktree) is its ``notice``."""
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")
        repo_path = await asyncio.to_thread(_repo_path, repo_id)
        if repo_path is None:
            raise HTTPException(status_code=404, detail="no such repo")
        worktree = await asyncio.to_thread(worktree_of, repo_path, name)
        if worktree is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"'{name}' is not checked out in any worktree: "
                    "`toolbelt git sync` runs in the branch's worktree."
                ),
            )
        if removals.state(repo_id, name)[0]:
            raise HTTPException(status_code=409, detail="It is being removed.")
        if not base_syncs.start(repo_id, name, worktree=worktree):
            raise HTTPException(status_code=409, detail="It is already syncing.")
        return {"syncing": True}

    @app.post("/api/remove-branch", status_code=202)
    async def remove_branch(body: api.RemoveBranchRequest) -> dict[str, bool]:
        """Remove the branch with `toolbelt git remove`, run in the repo's main
        checkout in the background: the card reads ``removing`` until done and
        the branch then leaves the page; the command's reason for refusing (a
        worktree with uncommitted files, a branch with children but no parent)
        is its ``notice``."""
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")
        repo_path = await asyncio.to_thread(_repo_path, repo_id)
        if repo_path is None:
            raise HTTPException(status_code=404, detail="no such repo")
        merging = merge_queue.info(repo_id, name)
        if merging is not None and merging.merging:
            raise HTTPException(status_code=409, detail="Its PR is being merged.")
        started = removals.start(
            repo_id,
            RemoveRequest(
                repo_id=repo_id,
                repo_path=repo_path,
                branch=name,
                force=body.force,
                reason=(body.reason or "").strip() or None,
            ),
        )
        if not started:
            raise HTTPException(status_code=409, detail="It is already being removed.")
        return {"removing": True}

    @app.post("/api/merge/queue", response_model=api.MergeQueueInfo)
    async def queue_merge(body: api.MergeQueueRequest) -> api.MergeQueueInfo:
        """Merge the branch's PR as soon as its CI has passed."""
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")
        try:
            return merge_queue.queue(repo_id, name)
        except MergeQueueRefused as refused:
            raise HTTPException(status_code=409, detail=str(refused)) from refused

    @app.post("/api/acknowledge", status_code=204)
    async def acknowledge(body: api.AcknowledgeRequest) -> None:
        """The user has read the comments a merged PR received: its card goes
        away like any other merged one. Quick, so it answers once the
        acknowledgement is stored; the card's ``status`` event follows."""
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            # A removed branch's card (``Branch.removed``, see
            # ``landed_prs.py``) is found by its PR's number.
            shown = [
                card
                for card in landed_feed.get()
                if (card.repo_id, card.pr_number) == (repo_id, body.pr_number)
            ]
            if body.pr_number is None or not shown:
                raise HTTPException(status_code=404, detail="no such branch")
            await asyncio.to_thread(_acknowledge_pr, repo_id, body.pr_number)
            landed_feed.acknowledged(repo_id, body.pr_number)
            return
        fetched = refresher.get(repo_id, name)
        if (
            fetched is None
            or fetched.status is None
            or fetched.facts is None
            or fetched.status.pr is not PrState.MERGED
        ):
            raise HTTPException(status_code=409, detail="Its PR is not merged.")
        await asyncio.to_thread(_acknowledge_pr, repo_id, fetched.facts.number)
        publish_branches(repo_id, parents, [name])

    @app.post("/api/merge/unqueue", status_code=204)
    async def unqueue_merge(body: api.MergeQueueRequest) -> None:
        repo_id, name = branch_ref(body.id)
        merge_queue.cancel(repo_id, name)

    def branch_ref(row_id_: str) -> tuple[int, str]:
        repo_part, _, name = row_id_.partition(":")
        try:
            return int(repo_part), name
        except ValueError as error:
            raise HTTPException(status_code=404, detail="no such branch") from error

    def slack_on() -> SlackService:
        if slack_service is None:
            raise HTTPException(status_code=404, detail="Slack is not configured.")
        return slack_service

    def decision_info(decision: Decision) -> api.DecisionInfo:
        return api.DecisionInfo(
            id=decision.id,
            branch=decision.branch,
            proposer=decision.proposer,  # type: ignore[arg-type]
            session_id=decision.session_id,
            run_id=decision.run_id,
            title=decision.title,
            points=[
                api.DecisionPointInfo(
                    id=point.id,
                    title=point.title,
                    context=point.context,
                    options=[
                        api.DecisionOptionInfo(**asdict(option))
                        for option in point.options
                    ],
                    recommendation=api.DecisionRecommendationInfo(
                        option_id=point.recommendation.option_id,
                        reasoning=point.recommendation.reasoning,
                    )
                    if point.recommendation
                    else None,
                )
                for point in decision.points
            ],
            status=decision.status,  # type: ignore[arg-type]
            answers=[api.DecisionAnswerInfo(**asdict(a)) for a in decision.answers],
            created_at=decision.created_at,
            answered_at=decision.answered_at,
            delivered_at=decision.delivered_at,
        )

    @app.get("/api/proposals", response_model=api.ProposalList)
    async def list_proposals() -> api.ProposalList:
        return await asyncio.to_thread(
            build_proposals,
            proposal_book,
            lambda: proposer_status["text"],
            worker_run_states,
        )

    @app.get("/api/self", response_model=api.SelfReview)
    async def get_self_review() -> api.SelfReview:
        return await asyncio.to_thread(
            build_self_review,
            db_path=default_db_path,
            running=reflector.running is not None,
            blockers=dispatcher.blockers,
            launching=_agents_launching(),
            now=wall_clock(),
        )

    @app.post("/api/self/run", status_code=202, response_model=api.SelfRunAccepted)
    async def run_self_review() -> api.SelfRunAccepted:
        """Start a review by hand. The run is recorded and started in the
        background: the view reads ``running`` until it ends, and what it found
        arrives as a ``self_review`` event."""
        reason = self_feed.refusal()
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
        return api.SelfRunAccepted(run_id=await self_feed.run_now())

    @app.post(
        "/api/self/findings/{finding_id}/act",
        status_code=202,
        response_model=api.SelfRunAccepted,
    )
    async def act_on_finding(finding_id: str) -> api.SelfRunAccepted:
        """Start the act agent on the finding's recommendation. What is cheap
        to check is checked here (the finding exists, no act run is working,
        the last one did not finish or there is none, the agents may run); the
        run itself goes on in the background and its state reaches the finding
        as a ``self_review`` event."""
        reason = await asyncio.to_thread(actor.refusal, finding_id)
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
        run_id = await actor.start(finding_id)
        views.notify("self_review")
        return api.SelfRunAccepted(run_id=run_id)

    @app.post("/api/proposals/approve", response_model=api.ProposalInfo)
    async def approve_proposal(body: api.ProposalApproveRequest) -> api.ProposalInfo:
        try:
            decided = await asyncio.to_thread(proposal_book.approve, body.proposal_id)
        except NoSuchProposal as error:
            raise HTTPException(status_code=404, detail="no such proposal") from error
        except AlreadyDecided as error:
            raise HTTPException(
                status_code=409, detail="This proposal was decided already."
            ) from error
        views.notify("proposals")
        return proposal_info(decided)

    @app.post("/api/proposals/reject", response_model=api.ProposalInfo)
    async def reject_proposal(body: api.ProposalRejectRequest) -> api.ProposalInfo:
        try:
            decided = await asyncio.to_thread(
                lambda: proposal_book.reject(
                    body.proposal_id, reason=body.reason, tags=list(body.tags)
                )
            )
        except NoSuchProposal as error:
            raise HTTPException(status_code=404, detail="no such proposal") from error
        except AlreadyDecided as error:
            raise HTTPException(
                status_code=409, detail="This proposal was decided already."
            ) from error
        except InvalidProposal as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        views.notify("proposals")
        return proposal_info(decided)

    @app.post("/api/proposals/guidelines", response_model=api.ProposalList)
    async def write_proposal_guidelines(
        body: api.ProposalGuidelinesRequest,
    ) -> api.ProposalList:
        await asyncio.to_thread(
            lambda: proposal_book.write_guidelines(body.body, author="user")
        )
        views.notify("proposals")
        return await asyncio.to_thread(
            build_proposals,
            proposal_book,
            lambda: proposer_status["text"],
            worker_run_states,
        )

    @app.get("/api/decisions", response_model=api.DecisionList)
    async def list_decisions(id: str) -> api.DecisionList:
        repo_id, name = branch_ref(id)
        found = await asyncio.to_thread(decision_book.all)
        return api.DecisionList(
            decisions=[
                decision_info(d)
                for d in found
                if (d.repo_id, d.branch) == (repo_id, name)
            ]
        )

    @app.post("/api/decisions/answer", response_model=api.DecisionInfo)
    async def answer_decision(body: api.DecisionAnswerRequest) -> api.DecisionInfo:
        try:
            answered = await asyncio.to_thread(
                decision_book.answer,
                body.decision_id,
                [a.model_dump() for a in body.answers],
            )
        except NoSuchDecision as error:
            raise HTTPException(status_code=404, detail="no such decision") from error
        except AlreadyAnswered as error:
            raise HTTPException(
                status_code=409, detail="This decision was answered already."
            ) from error
        except InvalidDecision as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        refresh_decisions()
        return decision_info(answered)

    @app.post("/api/decisions/delete", response_model=api.DecisionInfo)
    async def delete_decision(body: api.DecisionDeleteRequest) -> api.DecisionInfo:
        try:
            deleted = await asyncio.to_thread(decision_book.delete, body.decision_id)
        except NoSuchDecision as error:
            raise HTTPException(status_code=404, detail="no such decision") from error
        refresh_decisions()
        return decision_info(deleted)

    @app.post("/api/slack/draft", response_model=api.SlackDraft)
    async def slack_draft(body: api.SlackDraftRequest) -> api.SlackDraft:
        service = slack_on()
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")
        try:
            return await asyncio.to_thread(
                service.draft,
                repo_id,
                name,
                body.assignee_id,
                body.selection,
                body.reassign,
            )
        except SlackNotApplicable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/slack/send", response_model=api.SlackAccepted, status_code=202)
    async def slack_send(body: api.SlackSendRequest) -> api.SlackAccepted:
        service = slack_on()
        try:
            return await service.send(body)
        except SlackNotApplicable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except SlackUnknown as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    async def publish_branch(
        repo_id: int, name: str, pr_number: int
    ) -> tuple[str | None, str | None]:
        """Compress the branch, mark its draft PR ready, enable Copilot agent
        merge and queue it to merge once ready. Returns why it failed (``None``:
        it did not) and what is worth telling about Copilot (``None``: all well)."""
        repo = next(
            (
                path
                for registered, path, _ in _registered_repos()
                if registered == repo_id
            ),
            None,
        )
        slug = slug_of_repo(repo_id)
        assert repo is not None and slug is not None
        tracked = TrackedBranch(repo_id=repo_id, branch=name, path=repo)
        try:
            snapshot = await refresher.snapshot(tracked, max_age=0)
            if snapshot.facts is None or snapshot.status.pr not in (
                PrState.OPEN,
                PrState.DRAFT,
            ):
                raise RuntimeError("This branch has no open PR.")
            if snapshot.facts.number != pr_number:
                raise RuntimeError("The branch's PR changed before publishing.")
            outcome = await asyncio.to_thread(
                publisher,
                repo,
                name,
                snapshot.facts.number,
                is_draft=snapshot.status.pr is PrState.DRAFT,
            )
            if not outcome.ok:
                raise RuntimeError(
                    outcome.output or "The branch could not be prepared for review."
                )
            await refresher.snapshot(tracked, max_age=0)
        except Exception as error:  # noqa: BLE001 - reported on the PR's Slack info
            return f"Publishing PR failed: {error}", None

        copilot_notice = None
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if parents[name] in parents:
            copilot_notice = (
                f"Copilot Agent Merge was not enabled for "
                f"{slug}#{snapshot.facts.number}: "
                "GitHub does not support stacked pull requests."
            )
        else:
            try:
                await requests.put_json(
                    f"agents/repos/{slug}/pulls/{snapshot.facts.number}/agent-merge",
                    {"allowed_actions": ["fix_ci", "resolve_merge_conflicts"]},
                    caller="publish",
                )
            except (RuntimeError, HTTPError) as error:
                copilot_notice = (
                    f"Copilot Agent Merge was not enabled for "
                    f"{slug}#{snapshot.facts.number}: {error}"
                )

        # Publishing queues the PR to merge once it is ready. A PR that is
        # already ready to merge (or in a state the queue does not take)
        # is left for the Merge button.
        with contextlib.suppress(MergeQueueRefused):
            merge_queue.queue(repo_id, name, just_published=True)
        return None, copilot_notice

    async def require_reviewed(repo_id: int, name: str) -> None:
        """Refuses (409) while the branch's diff is not fully viewed in the
        Review view: a draft is not published before it is reviewed."""
        gap = await asyncio.to_thread(review_gap_of, repo_id, name)
        if gap is not None:
            raise HTTPException(status_code=409, detail=gap)

    def require_publishable(repo_id: int, name: str) -> int:
        """The number of the branch's open PR; refuses (409, 404) when it has none
        or no GitHub remote can be named."""
        if not any(registered == repo_id for registered, _, _ in _registered_repos()):
            raise HTTPException(status_code=404, detail="no such repo")
        current = refresher.get(repo_id, name)
        if (
            current is None
            or current.facts is None
            or current.status is None
            or current.status.pr not in (PrState.OPEN, PrState.DRAFT)
        ):
            raise HTTPException(status_code=409, detail="This branch has no open PR.")
        if slug_of_repo(repo_id) is None:
            raise HTTPException(
                status_code=404, detail="no GitHub remote for this repo"
            )
        return current.facts.number

    @app.post("/api/slack/publish", response_model=api.SlackAccepted, status_code=202)
    async def slack_publish(
        body: api.SlackPublishRequest, background_tasks: BackgroundTasks
    ) -> api.SlackAccepted:
        """Publish PRs (compress them, mark a draft ready) in the background
        and, when ``post_in_slack``, post the confirmed messages after, one per
        channel and once every PR of that message is published: the PRs of a
        stack publish bottom first, stacks side by side. Without a post the PR
        of ``id`` is published and remembered as not for Slack (see
        ``SlackTracker``)."""
        service = slack_on()
        if body.post_in_slack and body.kind != "post":
            raise HTTPException(
                status_code=409, detail="Publishing sends a new Slack post."
            )
        repo_id, name = branch_ref(body.id)
        parents = await asyncio.to_thread(_all_parents, repo_id)
        if name not in parents:
            raise HTTPException(status_code=404, detail="no such branch")

        if not body.post_in_slack:
            action = branch_next(repo_id, name)
            if (
                action is None or action.kind not in (POST_SLACK, PUBLISH, PUBLISHING)
            ) and not service.is_draft_to_publish(repo_id, name):
                raise HTTPException(
                    status_code=409,
                    detail="This PR is no longer ready to publish.",
                )
            pr_number = require_publishable(repo_id, name)
            await require_reviewed(repo_id, name)
            try:
                alone = service.begin_publish_without_post(repo_id, name)
            except SlackNotApplicable as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
            except SlackUnknown as error:
                raise HTTPException(status_code=404, detail=str(error)) from error

            async def publish_only() -> None:
                failure, notice = await publish_branch(repo_id, name, pr_number)
                service.end_publish_without_post(
                    alone, failed=failure is not None, notice=failure or notice
                )

            background_tasks.add_task(publish_only)
            return api.SlackAccepted(prs=[])

        try:
            groups = service.validate_send(body)
            to_publish = [
                pr for group in groups for pr in group.prs if service.needs_publish(pr)
            ]
        except SlackNotApplicable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except SlackUnknown as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        numbers = {
            (pr.repo_id, pr.branch): require_publishable(pr.repo_id, pr.branch)
            for pr in to_publish
        }
        for pr in to_publish:
            await require_reviewed(pr.repo_id, pr.branch)
        parents_of = {
            repo: await asyncio.to_thread(_all_parents, repo)
            for repo in {pr.repo_id for pr in to_publish}
        }
        try:
            groups = service.begin_publish(body)
        except SlackNotApplicable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except SlackUnknown as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

        def stack_of(pr: SlackPr) -> tuple[int, str]:
            """The PR's stack: its repo and the bottom branch it is stacked on."""
            tree, root = parents_of[pr.repo_id], pr.branch
            while tree.get(root) in tree:
                root = tree[root]
            return pr.repo_id, root

        def depth(pr: SlackPr) -> int:
            tree, branch, steps = parents_of[pr.repo_id], pr.branch, 0
            while tree.get(branch) in tree:
                branch, steps = tree[branch], steps + 1
            return steps

        async def publish_stack(stack: list[SlackPr]) -> None:
            """Publishes the stack's PRs bottom first; one that fails leaves the
            PRs above it unpublished."""
            for index, pr in enumerate(stack):
                key = (pr.repo, pr.number)
                failure, notice = await publish_branch(
                    pr.repo_id, pr.branch, numbers[(pr.repo_id, pr.branch)]
                )
                if failure is not None:
                    failures[key] = failure
                    for above in stack[index + 1 :]:
                        failures[(above.repo, above.number)] = (
                            f"Not published: {pr.repo}#{pr.number} failed to publish "
                            "first."
                        )
                    return
                if notice is not None:
                    notices[key] = notice

        failures: dict[tuple[str, int], str] = {}
        notices: dict[tuple[str, int], str] = {}

        async def publish_and_post() -> None:
            stacks: dict[tuple[int, str], list[SlackPr]] = {}
            for pr in sorted(to_publish, key=depth):
                stacks.setdefault(stack_of(pr), []).append(pr)
            await asyncio.gather(*(publish_stack(stack) for stack in stacks.values()))
            for group in groups:
                broken = next(
                    (pr for pr in group.prs if (pr.repo, pr.number) in failures),
                    None,
                )
                for pr in group.prs:
                    key = (pr.repo, pr.number)
                    if broken is not None:
                        service.fail_publish(
                            [pr],
                            failures.get(key)
                            or (
                                f"Published, but not posted in Slack: "
                                f"{broken.repo}#{broken.number} failed to publish."
                            ),
                        )
                if broken is None:
                    service.send_published(
                        body,
                        group,
                        publish_notices={
                            (pr.repo, pr.number): notices[(pr.repo, pr.number)]
                            for pr in group.prs
                            if (pr.repo, pr.number) in notices
                        },
                    )

        background_tasks.add_task(publish_and_post)
        return api.SlackAccepted(
            prs=[ref for group in body.groups for ref in group.prs]
        )

    @app.post("/api/agents/enabled", response_model=api.AgentsEnabled)
    async def set_agents_enabled(body: api.AgentsEnabled) -> api.AgentsEnabled:
        await asyncio.to_thread(
            _write_setting, AGENTS_ENABLED_SETTING, "true" if body.enabled else "false"
        )
        views.notify("agents")
        return body

    @app.post("/api/agents/launching", response_model=api.AgentsLaunching)
    async def set_agents_launching(
        body: api.AgentsLaunching,
    ) -> api.AgentsLaunching:
        await asyncio.to_thread(
            _write_setting,
            AGENTS_LAUNCH_SETTING,
            "true" if body.launching else "false",
        )
        views.notify("agents")
        return body

    @app.post("/api/agents/runs/{run_id}/stop")
    async def stop_agent_run(run_id: str) -> dict[str, bool]:
        if not runner.stop(run_id):
            raise HTTPException(status_code=404, detail="no such run is working")
        return {"stopping": True}

    @app.get("/api/agents/runs/{run_id}/conversation", response_model=api.Conversation)
    async def agent_conversation(
        run_id: str,
        before: int | None = None,
        after: int | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> api.Conversation:
        """The chat of the run's session: the last ``limit`` entries, or the
        ``limit`` before entry ``before`` (earlier ones), or those after entry
        ``after`` (a page catching up)."""
        conversation = await asyncio.to_thread(
            views.conversations.conversation,
            run_id,
            before=before,
            after=after,
            limit=limit,
        )
        if conversation is None:
            raise HTTPException(status_code=404, detail="no such run")
        return conversation

    @app.post(
        "/api/agents/runs/{run_id}/messages",
        status_code=202,
        response_model=api.RunMessageAccepted,
    )
    async def send_run_message(
        run_id: str, body: api.RunMessage
    ) -> api.RunMessageAccepted:
        """Continue the run's session with the user's message as its next turn.
        What is cheap to check is checked here; the checks that need git and
        GitHub, and the run itself, happen in the background and a failure is
        a ``run_message_failed`` event naming the run."""
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=422, detail="the message is empty")
        found = await asyncio.to_thread(
            views.conversations.latest_run_of_session, run_id
        )
        if found is None:
            raise HTTPException(status_code=404, detail="no such run")
        latest, reason = found
        if reason is None and latest.trigger == ACT:
            # An act run belongs to no branch: the dispatcher cannot continue it.
            reason = actor.blocker()
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
        if latest.trigger == ACT:
            actor.request_chat(latest, text)
        else:
            dispatcher.request_chat(latest, text)
        return api.RunMessageAccepted(run_id=run_id, sending=True)

    @app.post("/api/agents/start", status_code=202)
    async def start_agent_run(body: api.AgentStart) -> dict[str, bool]:
        """Start a run on a task by hand. The run is started in the background:
        the task reads ``starting`` until it is recorded, and a refusal is
        reported on the task."""
        repo_id, _, branch = body.id.partition(":")
        try:
            dispatcher.request_start((int(repo_id), branch))
        except (KeyError, ValueError) as error:
            raise HTTPException(
                status_code=404, detail="no such task for an agent"
            ) from error
        return {"starting": True}

    @app.post("/api/agents/validate", status_code=202)
    async def validate_task(body: api.AgentStart) -> dict[str, bool]:
        """Start a validate run on a task by hand (see ``docs/personal-review.md``):
        in the background, like a run started by hand, so the task reads
        ``starting`` and a refusal is reported on it."""
        repo_id, _, branch = body.id.partition(":")
        try:
            dispatcher.request_validate((int(repo_id), branch))
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=404, detail="no such task") from error
        return {"starting": True}

    def personal_key(task_id: str) -> BranchKey:
        repo_id, name = branch_ref(task_id)
        return (repo_id, name)

    @app.get("/api/review/personal", response_model=api.PersonalReviewState | None)
    async def personal_review_state(
        repo: int, head: str
    ) -> api.PersonalReviewState | None:
        """The personal review of the tracked branch the Review view shows
        (``null``: it is not one that awaits a review)."""
        looked_up = refresher.get(repo, head)
        if (repo, head) not in validated_keys or (
            looked_up is not None
            and looked_up.status is not None
            and looked_up.status.pr is not PrState.NONE
        ):
            return None

        def read() -> api.PersonalReviewState | None:
            store = StackStore(default_db_path())
            try:
                task = next(
                    (
                        t
                        for t in store.tracked_branch_facts()
                        if (t.repo_id, t.name) == (repo, head)
                    ),
                    None,
                )
                if task is None or task.pr is not None:
                    return None
                runs = [
                    r
                    for r in store.agent_runs()
                    if r.task_id == task.task_id
                    and r.trigger == VALIDATE
                    and r.state == "succeeded"
                ]
            finally:
                store.close()
            return api.PersonalReviewState(
                id=row_id(repo, head),
                files=[
                    api.FileReviewInfo(
                        path=review.diff.path,
                        old_path=review.diff.old_path,
                        status=review.diff.status,  # type: ignore[arg-type]
                        diff_hash=review.diff.diff_hash,
                        state=review.state,  # type: ignore[arg-type]
                        note=review.note,
                    )
                    for review in personal_review.reviews((repo, head))
                ],
                result=runs[0].result if runs else None,  # type: ignore[arg-type]
                summary=runs[0].summary if runs else None,
                opening_pr=(repo, head) in personal_review.opening,
                notice=personal_review.notices.get((repo, head)),
                can_post_in_slack=slack_service is not None,
            )

        try:
            return await asyncio.to_thread(read)
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/review/file", status_code=202)
    async def decide_file(body: api.FileApprovalRequest) -> dict[str, bool]:
        """Approve one file's diff, or request changes to it. Approving the last
        unapproved file opens the PR (and posts it in Slack) in the background."""
        key = personal_key(body.id)
        try:
            complete = await asyncio.to_thread(
                personal_review.decide,
                key,
                body.path,
                body.diff_hash,
                body.state,
                body.note,
            )
            personal_review.finish(
                key, complete and body.state == "approved", body.post_in_slack
            )
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"recorded": True}

    @app.post("/api/review/approve-all", status_code=202)
    async def approve_all_files(body: api.ApproveAllRequest) -> dict[str, bool]:
        """Approve every file's diff as the page showed it, which opens the PR."""
        key = personal_key(body.id)
        try:
            complete = await asyncio.to_thread(
                personal_review.approve_all,
                key,
                body.files,
                body.note,
            )
            personal_review.finish(key, complete, body.post_in_slack)
        except ReviewRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"recorded": True}

    # Webhooks received since the server started, by event, and how many of
    # them named a tracked branch.
    webhook_counts = {"received": 0, "hinted": 0}

    @app.get("/api/github-requests")
    async def github_requests() -> dict:
        """Each GitHub budget as last reported, the requests each caller has
        made since the server started, and why the status polls ran a full
        (GraphQL) lookup."""
        return {
            **requests.usage(),
            "webhooks": webhook_counts,
            "lookups": dict(refresher.lookups),
        }

    @app.post("/api/github-webhook", status_code=204)
    async def github_webhook(request: Request) -> Response:
        # A hint only (see github_webhooks.py): refetch the branches it names.
        hit = affected(request.headers.get("x-github-event", ""), await request.json())
        webhook_counts["received"] += 1
        if hit is not None:
            keys = set()
            for branch in _tracked_branches():
                if await slug_of(branch.repo_id) != hit.repo:
                    continue
                fetched = refresher.get(branch.repo_id, branch.branch)
                number = fetched.facts.number if fetched and fetched.facts else None
                if branch.branch in hit.branches or number in hit.numbers:
                    keys.add(branch.key)
            webhook_counts["hinted"] += len(keys)
            refresher.hint(keys)
        return Response(status_code=204)

    @app.post("/api/refresh", response_model=api.RefreshAccepted, status_code=202)
    async def refresh_branch(body: api.RefreshRequest) -> api.RefreshAccepted:
        repo_id, name = branch_ref(body.id)
        if not refresher.refresh(repo_id, name):
            raise HTTPException(status_code=404, detail="no such branch")
        return api.RefreshAccepted(refreshing=True)

    @app.get("/api/events")
    async def events() -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            queue = hub.subscribe()
            try:
                yield _sse(
                    "hello",
                    {
                        "v": hub.version,
                        "age": refresher.seconds_since_refresh(),
                        "build": served_build(client_dist),
                    },
                )
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), keepalive_seconds)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if item is None:
                        return
                    yield _sse(*item)
            finally:
                hub.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app

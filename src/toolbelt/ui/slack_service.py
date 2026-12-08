"""Drafts and sends the Slack messages for PRs: what the card's Post in Slack
and Bump in Slack buttons do.

``draft`` writes the messages toolbelt would post (a post lists every PR that
is ready to be published or posted, in any repo, checks those of the opening
branch's stack and writes one message per channel; or a bump for the PRs of one
thread that nobody has looked at) and who to ask. ``send`` posts the texts the
user confirmed (possibly edited), one message per channel, through
``SlackProxy``, and records them so the PRs read as posted and their post age
starts: the posts are the source of truth, so nothing reads Slack to find out.

A channel is always one the config lists (``SlackConfig.channels``): the client
may move a PR to another of them, never name any other.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from toolbelt.git.stack.status import PrState
from toolbelt.git.stack.store import Parents, SlackPostRow, SlackSessionRow
from toolbelt.ui import api_models as api
from toolbelt.ui.live_status import Fetched, TrackedBranch
from toolbelt.ui.slack_assignee import choose_assignee
from toolbelt.ui.slack_compose import (
    BumpPr,
    Person,
    PostPr,
    compose_bump,
    compose_direct_bump,
    compose_post,
    compose_reassign,
    to_slack,
)
from toolbelt.ui.slack_config import SlackConfig
from toolbelt.ui.slack_proxy import SentMessage
from toolbelt.ui.slack_tracker import SlackTracker
from toolbelt.ui.snapshot import descendants

LOGGER = logging.getLogger(__name__)

#: A destination ``dm:<Slack user ID>`` is a direct message to that reviewer.
DM_PREFIX = "dm:"


class SlackNotApplicable(Exception):
    """The branch has nothing to post or bump (or already has it)."""


class SlackUnknown(Exception):
    """A branch or PR the message names is not tracked."""


@dataclass(frozen=True)
class SlackPr:
    """A tracked branch's PR, as the message needs it."""

    repo_id: int
    branch: str
    repo: str
    number: int
    url: str
    title: str
    additions: int
    deletions: int


@dataclass(frozen=True)
class _Candidate:
    """A PR a post can cover, and whether it is ready to be in it."""

    pr: SlackPr
    #: Its next action is to post it in Slack or to publish it (its card reads
    #: Publish PR): posting it publishes it first. Not one an agent holds.
    ready: bool


@dataclass(frozen=True)
class PostMessage:
    """One confirmed message and the tracked PRs it covers."""

    group: api.SlackPostGroup
    prs: list[SlackPr]


Sender = Callable[..., Awaitable[SentMessage]]


class SlackService:
    def __init__(
        self,
        *,
        config: SlackConfig,
        tracker: SlackTracker,
        send_message: Sender,
        branches: Callable[[], list[TrackedBranch]],
        fetched: Callable[[int, str], Fetched | None],
        parents: Callable[[int], Parents],
        slug_of: Callable[[int], str | None],
        next_action: Callable[[int, str], api.NextActionInfo | None],
        posts: Callable[[], list[SlackPostRow]],
        save: Callable[[list[SlackPostRow]], None],
        skip: Callable[[str, int], None],
        unskip: Callable[[str, int], None],
        record_session: Callable[[SlackSessionRow], None],
        wall_clock: Callable[[], datetime],
        changed: Callable[[set[tuple[int, str]]], None],
    ) -> None:
        """``send_message(channel=, text=, thread_ts=)`` posts (``SlackProxy.send``);
        ``next_action`` is a branch's
        next action; ``record_session`` is given each session that read or
        posted, for the spend figures; ``changed`` is told which branches'
        Slack standing changed."""
        self._config = config
        self._tracker = tracker
        self._send = send_message
        self._branches = branches
        self._fetched = fetched
        self._parents = parents
        self._slug_of = slug_of
        self._next_action = next_action
        self._posts = posts
        self._save = save
        self._skip = skip
        self._unskip = unskip
        self._record_session = record_session
        self._tasks: set[asyncio.Task[None]] = set()
        self._wall_clock = wall_clock
        self._changed = changed

    # ---- reading what is tracked -------------------------------------------

    def _pr(self, repo_id: int, branch: str) -> SlackPr | None:
        fetched = self._fetched(repo_id, branch)
        slug = self._slug_of(repo_id)
        if (
            fetched is None
            or fetched.facts is None
            or fetched.status is None
            or not slug
        ):
            return None
        facts = fetched.facts
        return SlackPr(
            repo_id=repo_id,
            branch=branch,
            repo=slug,
            number=facts.number,
            url=fetched.status.url or f"https://github.com/{slug}/pull/{facts.number}",
            title=facts.title,
            additions=facts.additions,
            deletions=facts.deletions,
        )

    def _pr_of(self, ref: api.SlackPrRef) -> SlackPr:
        for branch in self._branches():
            pr = self._pr(branch.repo_id, branch.branch)
            if pr is not None and (pr.repo, pr.number) == (ref.repo, ref.number):
                return pr
        raise SlackUnknown(f"{ref.repo}#{ref.number} is not a tracked PR")

    def _person(
        self, person_id: str | None, reviewers: SlackConfig | tuple[Person, ...]
    ) -> Person | None:
        """The reviewer with this id among ``reviewers`` (or those of a config)."""
        people = (
            reviewers.reviewers if isinstance(reviewers, SlackConfig) else reviewers
        )
        return next((p for p in people if p.id == person_id), None)

    def _channel_options(self) -> list[api.SlackChannel]:
        return [
            api.SlackChannel(id=config.channel, name=config.name)
            for config in self._config.channels()
        ]

    def _recipient(self, channel: str) -> Person | None:
        """Who a ``dm:<user id>`` destination goes to; ``None`` for a channel.
        Refuses a user the config does not list as a reviewer."""
        if not channel.startswith(DM_PREFIX):
            return None
        user = channel.removeprefix(DM_PREFIX)
        person = next((p for p in self._config.all_reviewers() if p.id == user), None)
        if person is None:
            raise SlackNotApplicable(f"{user} is not a reviewer Slack is set up for.")
        return person

    def _is_dm_we_posted(self, last: SlackPostRow) -> Person | None:
        """Who the thread of ``last`` is a direct message to: a channel the
        config does not list, named ``D...``, whose post asked a reviewer. A
        post found in any other unlisted channel is not one of ours."""
        if last.channel in {c.channel for c in self._config.channels()}:
            return None
        if not last.channel.startswith("D"):
            return None
        return next(
            (p for p in self._config.all_reviewers() if p.id == last.assignee_id), None
        )

    def _config_of_channel(self, channel: str, repo: str) -> SlackConfig:
        """The settings for a PR of ``repo`` posted in ``channel``; refuses a
        channel the config does not list."""
        if channel not in {config.channel for config in self._config.channels()}:
            raise SlackNotApplicable(f"{channel} is not a channel Slack is set up for.")
        return self._config.for_channel(channel, repo)

    # ---- the draft -----------------------------------------------------------

    def _next_kind(self, repo_id: int, branch: str) -> str | None:
        action = self._next_action(repo_id, branch)
        return action.kind if action else None

    def draft(
        self,
        repo_id: int,
        branch: str,
        assignee_id: str | None,
        selection: list[api.SlackDraftSelection] | None = None,
        reassign: bool = False,
    ) -> api.SlackDraft:
        """``selection`` is every PR a post lists, as the user left it (``None``:
        check the ready PRs of the branch's stack). ``reassign`` drafts moving
        the posted PR to another reviewer."""
        if reassign:
            return self._draft_reassign(repo_id, branch, assignee_id)
        kind = self._next_kind(repo_id, branch)
        if kind in ("post_slack", "publish") or self.is_draft_to_publish(
            repo_id, branch
        ):
            return self._draft_post(repo_id, branch, assignee_id, selection)
        if kind == "bump_slack":
            return self._draft_bump(repo_id, branch, assignee_id)
        raise SlackNotApplicable(
            "Nothing to post or bump: the branch's next action is not about Slack."
        )

    def is_draft_to_publish(self, repo_id: int, branch: str) -> bool:
        """The branch's PR is a draft that is not being published already: it
        can be published whatever its next action is (failing CI, comments or
        conflicts come first there, and do not stop a publish)."""
        fetched = self._fetched(repo_id, branch)
        return (
            fetched is not None
            and fetched.status is not None
            and fetched.status.pr is PrState.DRAFT
            and self._next_kind(repo_id, branch) != "publishing"
        )

    def _stack_root(self, repo_id: int, branch: str) -> str:
        parents = self._parents(repo_id)
        while parents.get(branch) in parents:
            branch = parents[branch]
        return branch

    def _candidates(
        self, draft_to_publish: tuple[int, str] | None = None
    ) -> list[_Candidate]:
        """Every PR a post can cover, in any repo: those whose next action is
        to post (or publish) it, those an agent holds whose task would be to
        post it, and ``draft_to_publish`` when it is a draft to publish whatever
        its next action. A stack's PRs come bottom first."""
        repo_ids = list(dict.fromkeys(tracked.repo_id for tracked in self._branches()))
        found = []
        for repo_id in repo_ids:
            parents = self._parents(repo_id)
            roots = [name for name in parents if parents.get(name) not in parents]
            for name in (n for root in roots for n in descendants(parents, root)):
                action = self._next_action(repo_id, name)
                if action is None or (pr := self._pr(repo_id, name)) is None:
                    continue
                if action.kind in ("post_slack", "publish") or (
                    (repo_id, name) == draft_to_publish
                    and self.is_draft_to_publish(repo_id, name)
                ):
                    found.append(_Candidate(pr, True))
                elif _held_post(action):
                    found.append(_Candidate(pr, False))
        return found

    def _draft_post(
        self,
        repo_id: int,
        branch: str,
        assignee_id: str | None,
        selection: list[api.SlackDraftSelection] | None,
    ) -> api.SlackDraft:
        candidates = self._candidates(draft_to_publish=(repo_id, branch))
        picked = {(sel.repo, sel.number): sel for sel in selection or []}
        opener = self._next_kind(repo_id, branch)
        if opener not in ("post_slack", "publish"):
            # A draft whose next action is something else (see
            # ``is_draft_to_publish``): it is published on its own.
            opener = "publish"
        stack = self._stack_root(repo_id, branch)

        def checked(candidate: _Candidate) -> bool:
            pr = candidate.pr
            if selection is not None:
                sel = picked.get((pr.repo, pr.number))
                return sel is not None and sel.included
            if not candidate.ready or pr.repo_id != repo_id:
                return False
            if opener == "publish":  # a draft is published on its own
                return pr.branch == branch
            return self._stack_root(repo_id, pr.branch) == stack

        included = {(c.pr.repo, c.pr.number) for c in candidates if checked(c)}
        if not included:
            raise SlackNotApplicable("Pick at least one PR to post.")
        channel_of: dict[tuple[str, int], str] = {}
        for candidate in candidates:
            pr = candidate.pr
            sel = picked.get((pr.repo, pr.number))
            channel_of[(pr.repo, pr.number)] = (
                sel.channel
                if sel is not None and sel.channel
                else self._config.for_repo(pr.repo).channel
            )

        history = self._posts()
        groups = []
        for key, channel in channel_of.items():  # a destination the config lacks
            if self._recipient(channel) is None:
                self._config_of_channel(channel, key[0])
        for config in self._config.channels():
            members = [
                c
                for c in candidates
                if channel_of[(c.pr.repo, c.pr.number)] == config.channel
            ]
            if members:
                group, history = self._post_group(
                    config.channel, members, included, picked, assignee_id, history
                )
                groups.append(group)
        for channel in dict.fromkeys(channel_of.values()):
            recipient = self._recipient(channel)
            if recipient is not None:
                members = [
                    c
                    for c in candidates
                    if channel_of[(c.pr.repo, c.pr.number)] == channel
                ]
                groups.append(self._dm_group(channel, recipient, members, included))
        return api.SlackDraft(
            kind="post",
            groups=groups,
            channels=self._channel_options(),
            thread_ts=None,
            thread_link=None,
        )

    def _post_group(
        self,
        channel: str,
        members: list[_Candidate],
        included: set[tuple[str, int]],
        picked: dict[tuple[str, int], api.SlackDraftSelection],
        assignee_id: str | None,
        history: list[SlackPostRow],
    ) -> tuple[api.SlackDraftGroup, list[SlackPostRow]]:
        """The message for one channel. One person is asked about a whole stack
        (the rules choose; a stack asked about after another prefers someone
        else), unless the user picked who to ask about a PR. Returns the
        history with who this group asked added, for the next group to avoid."""
        config_of = {
            (c.pr.repo, c.pr.number): self._config_of_channel(channel, c.pr.repo)
            for c in members
        }
        stacks: dict[tuple[int, str], list[_Candidate]] = {}
        for candidate in members:
            root = self._stack_root(candidate.pr.repo_id, candidate.pr.branch)
            stacks.setdefault((candidate.pr.repo_id, root), []).append(candidate)
        stack_person: dict[tuple[int, str], Person | None] = {}
        for stack, stack_members in stacks.items():
            covered = [
                c for c in stack_members if (c.pr.repo, c.pr.number) in included
            ] or stack_members
            first = covered[0].pr
            config = config_of[(first.repo, first.number)]
            person = self._person(assignee_id, config) or choose_assignee(
                config,
                repo=first.repo,
                lines=sum(c.pr.additions + c.pr.deletions for c in covered),
                history=history,
            )
            stack_person[stack] = person
            if person is not None:
                history = [
                    *history,
                    SlackPostRow(
                        channel=channel,
                        ts="",
                        thread_ts="",
                        repo=first.repo,
                        pr_number=first.number,
                        kind="post",
                        posted_at=self._wall_clock(),
                        assignee_id=person.id,
                        assignee_name=person.name,
                    ),
                ]
        asked: dict[tuple[str, int], Person | None] = {}
        for stack, stack_members in stacks.items():
            for candidate in stack_members:
                key = (candidate.pr.repo, candidate.pr.number)
                sel = picked.get(key)
                asked[key] = (
                    self._person(sel.assignee_id if sel else None, config_of[key])
                    or stack_person[stack]
                )
        covered_prs = [c.pr for c in members if (c.pr.repo, c.pr.number) in included]
        text = self._post_text(covered_prs, asked)
        first_config = config_of[(members[0].pr.repo, members[0].pr.number)]
        return (
            self._group_of(
                api.SlackChannel(id=first_config.channel, name=first_config.name),
                first_config.reviewers,
                text,
                asked[(covered_prs[0].repo, covered_prs[0].number)]
                if covered_prs
                else None,
                [
                    self._draft_pr(
                        c.pr,
                        (c.pr.repo, c.pr.number) in included,
                        asked[(c.pr.repo, c.pr.number)],
                        channel,
                        c.ready,
                    )
                    for c in members
                ],
            ),
            history,
        )

    def _post_text(
        self,
        covered: list[SlackPr],
        asked: dict[tuple[str, int], Person | None] | None,
    ) -> str:
        """The post for ``covered`` (bottom of a stack first); each PR line asks
        the person ``asked`` names (``None``: nobody is mentioned)."""
        if not covered:
            return ""
        numbers = {(pr.repo_id, pr.branch): pr.number for pr in covered}
        return compose_post(
            [
                PostPr(
                    number=pr.number,
                    url=pr.url,
                    title=pr.title,
                    additions=pr.additions,
                    deletions=pr.deletions,
                    assignee=asked[(pr.repo, pr.number)] if asked else None,
                    parent_number=numbers.get(
                        (pr.repo_id, self._parents(pr.repo_id).get(pr.branch, ""))
                    ),
                )
                for pr in covered
            ]
        )

    def _dm_group(
        self,
        channel: str,
        recipient: Person,
        members: list[_Candidate],
        included: set[tuple[str, int]],
    ) -> api.SlackDraftGroup:
        """A direct message to ``recipient`` about the PRs headed for it. They
        are the one asked about each PR, so the message mentions nobody. Whoever
        else a PR could ask is offered per PR: choosing one moves it to that
        person's message."""
        covered = [c.pr for c in members if (c.pr.repo, c.pr.number) in included]
        return api.SlackDraftGroup(
            channel=api.SlackChannel(id=channel, name=f"DM to {recipient.name}"),
            text=self._post_text(covered, None),
            assignee=_person_model(recipient),
            candidates=[
                api.SlackPerson(id=p.id, name=p.name)
                for p in self._config.all_reviewers()
            ],
            prs=[
                self._draft_pr(
                    c.pr,
                    (c.pr.repo, c.pr.number) in included,
                    recipient,
                    channel,
                    c.ready,
                )
                for c in members
            ],
        )

    def _draft_bump(
        self, repo_id: int, branch: str, assignee_id: str | None
    ) -> api.SlackDraft:
        pr = self._pr(repo_id, branch)
        assert pr is not None
        history = self._posts()
        last = _last_post(history, pr)
        assert last is not None
        config = self._require_configured_channel(last, pr)
        recipient = self._is_dm_we_posted(last)
        due = self._bump_due_in_thread(last.channel, last.thread_ts, history)
        asked = frozenset(
            row.assignee_name
            for row in history
            if row.assignee_name
            and row.channel == last.channel
            and row.thread_ts == last.thread_ts
        )
        bumped = [
            BumpPr(p.repo, p.number, p.url, p.additions, p.deletions) for p in due
        ]
        if recipient is not None:  # a direct message asks its one recipient again
            return self._thread_draft(
                "bump",
                compose_direct_bump(bumped),
                recipient,
                due,
                last,
                config,
                recipient,
            )
        chosen = self._person(assignee_id, config) or choose_assignee(
            config,
            repo=pr.repo,
            lines=pr.additions + pr.deletions,
            history=history,
            bump=True,
            exclude=asked,
        )
        return self._thread_draft(
            "bump", compose_bump(bumped, chosen), chosen, due, last, config, None
        )

    def _draft_reassign(
        self, repo_id: int, branch: str, assignee_id: str | None
    ) -> api.SlackDraft:
        """Asks someone else about the posted PR, in its thread, at any time
        while the PR is open: not only once its bump is due."""
        pr = self._pr(repo_id, branch)
        fetched = self._fetched(repo_id, branch)
        if pr is None:
            raise SlackNotApplicable("The branch has no PR to reassign.")
        assert fetched is not None and fetched.status is not None
        if fetched.status.pr not in (PrState.OPEN, PrState.DRAFT):
            raise SlackNotApplicable(f"{pr.repo}#{pr.number} is not open.")
        history = self._posts()
        last = _last_post(history, pr)
        if last is None:
            raise SlackNotApplicable(
                f"{pr.repo}#{pr.number} is not posted in Slack: post it first."
            )
        config = self._require_configured_channel(last, pr)
        if self._is_dm_we_posted(last) is not None:
            raise SlackNotApplicable(
                f"{pr.repo}#{pr.number} was posted as a direct message: it cannot be "
                "reassigned. Bump it to ask the same reviewer again."
            )
        asked = frozenset(
            row.assignee_name
            for row in history
            if (row.repo, row.pr_number) == (pr.repo, pr.number) and row.assignee_name
        )
        chosen = self._person(assignee_id, config) or choose_assignee(
            config,
            repo=pr.repo,
            lines=pr.additions + pr.deletions,
            history=history,
            bump=True,
            exclude=asked,
        )
        text = compose_reassign(
            BumpPr(pr.repo, pr.number, pr.url, pr.additions, pr.deletions),
            chosen,
        )
        return self._thread_draft("reassign", text, chosen, [pr], last, config, None)

    def _bump_due_in_thread(
        self, channel: str, thread_ts: str, history: list[SlackPostRow]
    ) -> list[SlackPr]:
        """The PRs whose latest post is in this thread and whose bump is due."""
        now = self._wall_clock()
        due = []
        for tracked in self._branches():
            pr = self._pr(tracked.repo_id, tracked.branch)
            if pr is None:
                continue
            last = _last_post(history, pr)
            state = self._tracker.state(
                tracked.repo_id, tracked.branch, self._fetched(*tracked.key), now
            )
            if (
                last is not None
                and (last.channel, last.thread_ts) == (channel, thread_ts)
                and state is not None
                and state.bump_due
            ):
                due.append(pr)
        return due

    def _thread_draft(
        self,
        kind: Literal["bump", "reassign"],
        text: str,
        chosen: Person | None,
        prs: list[SlackPr],
        last: SlackPostRow,
        config: SlackConfig,
        recipient: Person | None,
    ) -> api.SlackDraft:
        """A reply in the thread of ``last``: one message, in its channel (a
        direct message to ``recipient`` when it is one)."""
        channel = api.SlackChannel(
            id=last.channel,
            name=f"DM to {recipient.name}" if recipient else config.name,
        )
        return api.SlackDraft(
            kind=kind,
            groups=[
                self._group_of(
                    channel,
                    (recipient,) if recipient else config.reviewers,
                    text,
                    chosen,
                    [
                        self._draft_pr(pr, True, chosen, last.channel, False)
                        for pr in prs
                    ],
                )
            ],
            channels=self._channel_options(),
            thread_ts=last.thread_ts,
            thread_link=config.permalink(last.channel, last.thread_ts),
        )

    def _group_of(
        self,
        channel: api.SlackChannel,
        reviewers: tuple[Person, ...],
        text: str,
        chosen: Person | None,
        prs: list[api.SlackDraftPr],
    ) -> api.SlackDraftGroup:
        return api.SlackDraftGroup(
            channel=channel,
            text=text,
            assignee=_person_model(chosen),
            candidates=[api.SlackPerson(id=p.id, name=p.name) for p in reviewers],
            prs=prs,
        )

    def _draft_pr(
        self,
        pr: SlackPr,
        included: bool,
        asked: Person | None,
        channel: str,
        needs_publish: bool,
    ) -> api.SlackDraftPr:
        fetched = self._fetched(pr.repo_id, pr.branch)
        assert fetched is not None and fetched.status is not None
        status = fetched.status
        return api.SlackDraftPr(
            repo=pr.repo,
            number=pr.number,
            url=pr.url,
            title=pr.title,
            additions=pr.additions,
            deletions=pr.deletions,
            branch_id=f"{pr.repo_id}:{pr.branch}",
            channel=channel,
            assignee=_person_model(asked),
            included=included,
            pr=status.pr,
            ci=status.ci,
            review=status.review,
            open_comments=status.open_comments,
            has_conflicts=status.has_conflicts,
            next=self._next_action(pr.repo_id, pr.branch),
            needs_publish=needs_publish,
        )

    def _require_configured_channel(
        self, last: SlackPostRow, pr: SlackPr
    ) -> SlackConfig:
        """A bump replies in the thread of the last post, which must be in a
        channel the config lists or a direct message we posted: a thread
        elsewhere (an imported post in another channel) is never replied to.
        Returns the settings that apply (a direct message: those of the repo)."""
        if last.channel in {config.channel for config in self._config.channels()}:
            return self._config.for_channel(last.channel, pr.repo)
        if self._is_dm_we_posted(last) is not None:
            return self._config.for_repo(pr.repo)
        raise SlackNotApplicable(
            f"{pr.repo}#{pr.number} was last posted in {last.channel}, not in "
            "a channel Slack is set up for."
        )

    def _record(self, session_id: str | None, purpose: str, cost_usd: float) -> None:
        """Records what a session cost under its id (a session with no id stays
        in the interactive spend, which counts its calls like any other's)."""
        if session_id:
            self._record_session(
                SlackSessionRow(session_id, self._wall_clock(), purpose, cost_usd)
            )

    # ---- sending ---------------------------------------------------------------

    async def send(self, request: api.SlackSendRequest) -> api.SlackAccepted:
        """Checks the messages can go, then posts them in the background (one
        post per channel): the Slack session takes tens of seconds, so this
        returns at once and the PRs read ``posting`` (see ``SlackTracker``)
        until it is done. Raises when they cannot go (already posted or being
        posted, not that thread, not a channel the config lists)."""
        groups = self.validate_send(request)
        self._begin_posting([pr for group in groups for pr in group.prs])
        for group in groups:
            self._start_post(request, group)
        return _accepted(request)

    def needs_publish(self, pr: SlackPr) -> bool:
        """Whether posting the PR publishes it first: its next action is to post
        or publish it, or it is a draft. Refuses one that is neither that nor held by an agent
        that would do so (it changed since it was drafted)."""
        action = self._next_action(pr.repo_id, pr.branch)
        if action is not None and action.kind in ("post_slack", "publish"):
            return True
        if self.is_draft_to_publish(pr.repo_id, pr.branch):
            return True
        if action is not None and _held_post(action):
            return False
        raise SlackNotApplicable(
            f"{pr.repo}#{pr.number} is no longer ready to publish."
        )

    def begin_publish(self, request: api.SlackSendRequest) -> list[PostMessage]:
        """Reserve the selected PRs while compression and GitHub run."""
        groups = self.validate_send(request)
        self._begin_posting([pr for group in groups for pr in group.prs])
        return groups

    def begin_publish_without_post(self, repo_id: int, branch: str) -> SlackPr:
        """Reserve the PR for a publish that posts nothing, and remember that
        Slack does not apply to it (so its card has no Post or Bump step, not
        even for the moment between the publish and its next lookup). Raises
        when it is being posted or published already."""
        pr = self._pr(repo_id, branch)
        if pr is None:
            raise SlackUnknown(f"{branch} has no tracked PR")
        if self._tracker.is_posting(pr.repo, pr.number):
            raise SlackNotApplicable(
                f"{pr.repo}#{pr.number} is already being posted in Slack."
            )
        if self._tracker.is_publishing(pr.repo, pr.number):
            raise SlackNotApplicable(
                f"{pr.repo}#{pr.number} is already being published."
            )
        self._skip(pr.repo, pr.number)
        self._tracker.reload()
        self._tracker.begin_publishing([(pr.repo, pr.number)])
        self._changed({(pr.repo_id, pr.branch)})
        return pr

    def end_publish_without_post(
        self, pr: SlackPr, *, failed: bool, notice: str | None
    ) -> None:
        """The publish is over; ``notice`` shows on the card. A failed one gives
        the PR its Slack step back (it was not published)."""
        if failed:
            self._unskip(pr.repo, pr.number)
            self._tracker.reload()
        self._tracker.end_publishing([(pr.repo, pr.number)], notice)
        self._changed({(pr.repo_id, pr.branch)})

    def fail_publish(self, prs: list[SlackPr], notice: str) -> None:
        """Release a publish reservation and show its failure on the cards."""
        keys = [(pr.repo, pr.number) for pr in prs]
        branches = {(pr.repo_id, pr.branch) for pr in prs}
        self._tracker.end_posting(keys, notice)
        self._changed(branches)

    def send_published(
        self,
        request: api.SlackSendRequest,
        group: PostMessage,
        *,
        publish_notices: dict[tuple[str, int], str] | None = None,
    ) -> None:
        """Start Slack posting of one message after the publish reservation did
        its preparation. ``publish_notices`` is what the publish had to say about
        each PR; it shows on that PR's card beside what the post has to say."""
        self._start_post(request, group, notices=publish_notices or {})

    def _begin_posting(self, prs: list[SlackPr]) -> None:
        keys = [(pr.repo, pr.number) for pr in prs]
        branches = {(pr.repo_id, pr.branch) for pr in prs}
        self._tracker.begin_posting(keys)
        self._changed(branches)

    def _start_post(
        self,
        request: api.SlackSendRequest,
        group: PostMessage,
        *,
        notices: dict[tuple[str, int], str] | None = None,
    ) -> None:
        task = asyncio.create_task(
            self._post(request.kind, request.thread_ts, group, notices or {})
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def validate_send(self, request: api.SlackSendRequest) -> list[PostMessage]:
        """Check the posts before any publish preparation rewrites a branch."""
        if not request.groups:
            raise SlackNotApplicable("The message names no PR.")
        if request.kind != "post" and len(request.groups) != 1:
            raise SlackNotApplicable("A bump or reassignment is one message.")
        channels = {config.channel for config in self._config.channels()}
        history = self._posts()
        groups = []
        seen: set[tuple[str, int]] = set()
        for message in request.groups:
            prs = [self._pr_of(ref) for ref in message.prs]
            if not prs:
                raise SlackNotApplicable("The message names no PR.")
            if (
                request.kind == "post"
                and self._recipient(message.channel) is None
                and message.channel not in channels
            ):
                raise SlackNotApplicable(
                    f"{message.channel} is not a channel Slack is set up for."
                )
            for pr in prs:
                if (pr.repo, pr.number) in seen:
                    raise SlackNotApplicable(
                        f"{pr.repo}#{pr.number} is in more than one message."
                    )
                seen.add((pr.repo, pr.number))
                last = _last_post(history, pr)
                if self._tracker.is_posting(pr.repo, pr.number):
                    raise SlackNotApplicable(
                        f"{pr.repo}#{pr.number} is already being posted in Slack."
                    )
                if request.kind == "post" and last is not None:
                    raise SlackNotApplicable(
                        f"{pr.repo}#{pr.number} is already posted in Slack."
                    )
                if request.kind != "post" and (
                    last is None or last.thread_ts != request.thread_ts
                ):
                    raise SlackNotApplicable(
                        f"{pr.repo}#{pr.number} was not posted in that thread."
                    )
                if request.kind != "post" and last is not None:
                    self._require_configured_channel(last, pr)
                    if request.kind == "reassign" and self._is_dm_we_posted(last):
                        raise SlackNotApplicable(
                            f"{pr.repo}#{pr.number} was posted as a direct message: "
                            "it cannot be reassigned."
                        )
                    if last.channel != message.channel:
                        raise SlackNotApplicable(
                            f"{pr.repo}#{pr.number} was posted in {last.channel}, "
                            f"not in {message.channel}."
                        )
            if request.kind == "reassign" and len(prs) != 1:
                raise SlackNotApplicable("A reassignment is about one PR.")
            groups.append(PostMessage(message, prs))
        return groups

    async def idle(self) -> None:
        """Returns when no post is in flight."""
        while self._tasks:
            await asyncio.gather(*self._tasks)

    async def _post(
        self,
        kind: str,
        thread_ts: str | None,
        group: PostMessage,
        notices: dict[tuple[str, int], str],
    ) -> None:
        branches = {(pr.repo_id, pr.branch) for pr in group.prs}
        slack_notice: str | None = None
        try:
            slack_notice = await self._post_and_record(kind, thread_ts, group)
        except Exception as error:  # a failed post says why, and records nothing
            LOGGER.exception("posting in Slack failed")
            slack_notice = f"Posting in Slack failed: {error}"
        finally:
            for pr in group.prs:
                key = (pr.repo, pr.number)
                self._tracker.end_posting(
                    [key], _join_notices(notices.get(key), slack_notice)
                )
            self._changed(branches)

    async def _post_and_record(
        self, kind: str, thread_ts: str | None, group: PostMessage
    ) -> str | None:
        """Posts and records it; returns what Slack's copy lacked, if anything."""
        message = group.group
        recipient = self._recipient(message.channel) if kind == "post" else None
        listed = {config.channel for config in self._config.channels()}
        direct = recipient is not None or message.channel not in listed
        # A direct message may ask any reviewer of the config, a channel its own.
        people = {
            (pr.repo, pr.number): (
                self._config.all_reviewers()
                if direct
                else self._config.for_channel(message.channel, pr.repo).reviewers
            )
            for pr in group.prs
        }
        mentions = {p.name: p.id for reviewers in people.values() for p in reviewers}
        text = to_slack(message.text, mentions)
        sent = await self._send(
            # Slack takes a user ID where it takes a channel for a first direct message.
            channel=recipient.id if recipient is not None else message.channel,
            text=text,
            thread_ts=thread_ts if kind != "post" else None,
        )
        self._record(sent.session_id, kind, sent.cost_usd)
        posted_in = message.channel
        if recipient is not None:
            if sent.channel is None:
                raise RuntimeError(
                    "Slack posted the direct message but its link names no channel: "
                    f"it cannot be recorded ({sent.link})"
                )
            posted_in = sent.channel
        asked = {(ref.repo, ref.number): ref.assignee_id for ref in message.prs}

        def person_for(pr: SlackPr) -> Person | None:
            """Who was asked about this PR: the recipient of a direct message,
            else its own assignee, else the message's."""
            if recipient is not None:
                return recipient
            return self._person(
                asked.get((pr.repo, pr.number)) or message.assignee_id,
                people[(pr.repo, pr.number)],
            )

        self._save(
            [
                SlackPostRow(
                    channel=posted_in,
                    ts=sent.ts,
                    thread_ts=sent.thread_ts,
                    repo=pr.repo,
                    pr_number=pr.number,
                    kind=kind,
                    posted_at=self._wall_clock(),
                    assignee_id=asked_of.id if asked_of else None,
                    assignee_name=asked_of.name if asked_of else None,
                )
                for pr in group.prs
                for asked_of in [person_for(pr)]
            ]
        )
        self._tracker.reload()
        return _verify(text, sent)


def _accepted(request: api.SlackSendRequest) -> api.SlackAccepted:
    return api.SlackAccepted(
        prs=[ref for message in request.groups for ref in message.prs]
    )


def _held_post(action: api.NextActionInfo) -> bool:
    """An agent holds the task, and the post is what it would be doing next
    if it did not."""
    return (
        action.kind in ("claimed", "autonomous", "deciding")
        and action.would_be is not None
        and action.would_be.kind == "post_slack"
    )


def _last_post(history: list[SlackPostRow], pr: SlackPr) -> SlackPostRow | None:
    rows = [r for r in history if (r.repo, r.pr_number) == (pr.repo, pr.number)]
    return max(rows, key=lambda r: r.posted_at) if rows else None


def _person_model(person: Person | None) -> api.SlackPerson | None:
    return api.SlackPerson(id=person.id, name=person.name) if person else None


def _verify(text: str, sent: SentMessage) -> str | None:
    """``None`` when Slack's copy holds every PR link and mention of the text
    that was sent, else why it is not known to."""
    if not sent.read_back:
        return "Posted, but the message could not be read back to check it."
    expected = sorted(
        set(re.findall(r"https://github\.com/[^\s|>)]+/pull/\d+", text))
    ) + sorted(set(re.findall(r"<@(\w+)>", text)))
    missing = [token for token in expected if token not in sent.read_back]
    if missing:
        return f"Posted, but Slack's copy is missing: {', '.join(missing)}"
    return None


def _join_notices(first: str | None, second: str | None) -> str | None:
    if first is not None and second is not None:
        return f"{first} {second}"
    if first is not None:
        return first
    return second

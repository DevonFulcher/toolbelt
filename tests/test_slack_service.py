"""Drafting and sending the Slack messages for PRs. The sender is faked:
nothing here reaches Slack."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState
from toolbelt.git.stack.store import SlackPostRow, SlackSessionRow
from toolbelt.ui import api_models as api
from toolbelt.ui.live_status import Fetched, TrackedBranch
from toolbelt.ui.pr_activity import PrFacts
from toolbelt.ui.slack_compose import Person
from toolbelt.ui.slack_config import AssignRule, SlackConfig
from toolbelt.ui.slack_proxy import SentMessage
from toolbelt.ui.slack_service import (
    SlackNotApplicable,
    SlackService,
    SlackUnknown,
)
from toolbelt.ui.slack_tracker import SlackTracker

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
WILL, ALAN, DAN = Person("will", "UW"), Person("alan", "UA"), Person("dan", "UD")
CONFIG = SlackConfig(
    channel="DTEST",
    reviewers=(WILL, ALAN, DAN),
    rules=(AssignRule(to="alan"),),
)


def fetched(
    number: int,
    title: str,
    lines=(10, 2),
    *,
    pr_state: PrState = PrState.OPEN,
    is_draft: bool = False,
) -> Fetched:
    status = BranchStatus(
        pr=pr_state,
        ci=CiState.SUCCESS,
        review=ReviewState.REQUESTED,
        url=f"https://github.com/o/r/pull/{number}",
    )
    facts = PrFacts(
        number=number,
        title=title,
        author="devon",
        base_ref="main",
        head_oid="abc",
        state="OPEN",
        is_draft=is_draft,
        created_at=NOW - timedelta(days=3),
        merged_at=None,
        closed_at=None,
        requested_reviewers=(),
        commit_rollups=(),
        items=(),
        additions=lines[0],
        deletions=lines[1],
    )
    return Fetched(status=status, at=0.0, facts=facts)


class Rig:
    """Branches a (bottom of a stack, PR 1), b (on a, PR 2) and c (separate, PR 3)."""

    def __init__(self) -> None:
        self.rows: list[SlackPostRow] = []
        self.parents = {"a": "main", "b": "a", "c": "main"}
        self.looked_up = {
            "a": fetched(1, "DI-1: Bottom", (100, 10)),
            "b": fetched(2, "DI-2: Top", (50, 5)),
            "c": fetched(3, "DI-3: Alone"),
        }
        self.kinds = {"a": "post_slack", "b": "post_slack", "c": "post_slack"}
        #: Branches an agent holds: they read "With an agent", their kind is
        #: what they would be doing otherwise.
        self.held: set[str] = set()
        self.sent: list[dict] = []
        self.read: list[dict] = []
        self.sessions: list[SlackSessionRow] = []
        self.changed: list[set] = []
        self.read_back: str | None = "OK"
        self.skipped: set[tuple[str, int]] = set()
        #: Branches of a second repo (id 2, ``o/other``): none until a test adds some.
        self.other_parents: dict[str, str] = {}
        self.tracker = SlackTracker(
            posts=lambda: list(self.rows),
            skipped=lambda: set(self.skipped),
            slug_of=lambda repo_id: "o/r" if repo_id == 1 else "o/other",
            bump_after=timedelta(hours=24),
        )
        self.service = SlackService(
            config=CONFIG,
            tracker=self.tracker,
            send_message=self.send_message,
            branches=lambda: [
                *(TrackedBranch(1, name, Path("/r")) for name in self.parents),
                *(TrackedBranch(2, name, Path("/o")) for name in self.other_parents),
            ],
            fetched=lambda repo_id, name: self.looked_up.get(name),
            parents=lambda repo_id: (
                self.parents if repo_id == 1 else self.other_parents
            ),
            slug_of=lambda repo_id: "o/r" if repo_id == 1 else "o/other",
            next_action=self.next_action,
            posts=lambda: list(self.rows),
            save=self.rows.extend,
            skip=lambda repo, number: self.skipped.add((repo, number)),
            unskip=lambda repo, number: self.skipped.discard((repo, number)),
            record_session=self.sessions.append,
            wall_clock=lambda: NOW,
            changed=self.changed.append,
        )

    def next_action(self, repo_id: int, name: str) -> api.NextActionInfo | None:
        kind = self.kinds.get(name)
        if kind is None:
            return None
        if name in self.held:
            return api.NextActionInfo(
                label="With an agent",
                who="agent",
                kind="claimed",
                would_be=api.WouldBeAction(label="Post in Slack", who="you", kind=kind),
            )
        return api.NextActionInfo(label=kind, who="you", kind=kind)

    async def send_message(self, **kwargs) -> SentMessage:
        self.sent.append(kwargs)
        ts = f"17926000{len(self.sent):02d}.000100"
        read_back = self.read_back if self.read_back != "OK" else kwargs["text"]
        return SentMessage(
            link=f"https://s.slack.com/archives/DTEST/p{ts.replace('.', '')}",
            ts=ts,
            thread_ts=kwargs.get("thread_ts") or ts,
            read_back=read_back,
            cost_usd=0.05,
            session_id=f"send-session-{len(self.sent)}",
        )

    def post_row(
        self, number: int, hours_ago: float, kind="post", thread="1.0", assignee="will"
    ):
        row = SlackPostRow(
            channel="DTEST",
            ts=f"{hours_ago}.{number}",
            thread_ts=thread,
            repo="o/r",
            pr_number=number,
            kind=kind,
            posted_at=NOW - timedelta(hours=hours_ago),
            assignee_id={"will": "UW", "alan": "UA", "dan": "UD"}[assignee],
            assignee_name=assignee,
        )
        self.rows.append(row)
        self.tracker.reload()


def request(
    kind="post",
    text=None,
    numbers=(1,),
    *,
    channel="DTEST",
    assignee_id="UA",
    thread_ts=None,
) -> api.SlackSendRequest:
    if text is None:
        links = " ".join(f"https://github.com/o/r/pull/{n}" for n in numbers)
        text = f"hello @alan {links}".strip()
    return api.SlackSendRequest(
        id="1:a",
        kind=kind,  # type: ignore[arg-type]
        thread_ts=thread_ts,
        groups=[
            api.SlackPostGroup(
                channel=channel,
                text=text,
                assignee_id=assignee_id,
                prs=[api.SlackPrRef(repo="o/r", number=n) for n in numbers],
            )
        ],
    )


def selected(number: int, **fields) -> api.SlackDraftSelection:
    """A PR of the draft's dialog, checked (``included=False`` to uncheck)."""
    return api.SlackDraftSelection(
        repo="o/r", number=number, **{"included": True, **fields}
    )


def post(rig: Rig, send_request: api.SlackSendRequest) -> api.SlackAccepted:
    """Sends and waits for the background post to finish."""

    async def go() -> api.SlackAccepted:
        accepted = await rig.service.send(send_request)
        await rig.service.idle()
        return accepted

    return asyncio.run(go())


def notice(rig: Rig, number: int) -> str | None:
    """What the PR's card says about the last post that finished."""
    info = rig.tracker.info(
        1,
        {1: "a", 2: "b", 3: "c"}[number],
        rig.looked_up[{1: "a", 2: "b", 3: "c"}[number]],
        NOW,
    )
    assert info is not None
    return info.notice


# ---- the draft of a post -----------------------------------------------------


def test_a_post_covers_the_branch_and_its_stack_bottom_first_with_one_assignee():
    rig = Rig()

    draft = rig.service.draft(1, "b", None)  # asked from the top of the stack

    assert draft.kind == "post" and draft.groups[0].channel.id == "DTEST"
    # the separate branch c is listed too, unchecked
    assert [(pr.number, pr.included) for pr in draft.groups[0].prs] == [
        (1, True),
        (2, True),
        (3, False),
    ]
    assert draft.groups[0].assignee == api.SlackPerson(id="UA", name="alan")
    assert draft.groups[0].text.splitlines()[0:2] == [
        "- [Bottom](https://github.com/o/r/pull/1) @alan `+100/-10`",
        "  - [Top](https://github.com/o/r/pull/2) @alan `+50/-5`",
    ]
    assert draft.thread_ts is None
    assert [c.name for c in draft.groups[0].candidates] == ["will", "alan", "dan"]


def test_a_publish_draft_contains_only_the_selected_draft_pr():
    rig = Rig()
    rig.kinds["b"] = "publish"
    rig.looked_up["b"] = fetched(2, "DI-2: Top", pr_state=PrState.DRAFT, is_draft=True)

    draft = rig.service.draft(1, "b", None)

    assert draft.kind == "post"
    assert [(pr.number, pr.pr, pr.included) for pr in draft.groups[0].prs] == [
        (1, "open", False),
        (2, "draft", True),
        (3, "open", False),
    ]


def test_a_stack_member_an_agent_holds_is_listed_unchecked_and_left_out_of_the_text():
    rig = Rig()
    rig.held.add("a")

    draft = rig.service.draft(1, "b", None)

    assert [(pr.number, pr.included) for pr in draft.groups[0].prs] == [
        (1, False),
        (2, True),
        (3, False),
    ]
    assert "Bottom" not in draft.groups[0].text and "Top" in draft.groups[0].text
    held = draft.groups[0].prs[0]
    assert held.next is not None
    assert (held.next.label, held.next.would_be.label) == (  # type: ignore[union-attr]
        "With an agent",
        "Post in Slack",
    )


def test_a_held_member_is_not_listed_when_it_would_do_something_else():
    rig = Rig()
    rig.held.add("a")
    rig.kinds["a"] = "fix_ci"

    draft = rig.service.draft(1, "b", None)

    assert [pr.number for pr in draft.groups[0].prs] == [2, 3]


def test_each_listed_pr_says_where_it_stands():
    rig = Rig()
    rig.looked_up["a"] = Fetched(
        status=BranchStatus(
            pr=PrState.OPEN,
            ci=CiState.FAILED,
            review=ReviewState.APPROVED,
            url="https://github.com/o/r/pull/1",
            open_comments=2,
            has_conflicts=True,
            additions=100,
            deletions=10,
        ),
        at=0.0,
        facts=rig.looked_up["a"].facts,
    )

    bottom = rig.service.draft(1, "b", None).groups[0].prs[0]

    assert (bottom.pr, bottom.ci, bottom.review) == (
        PrState.OPEN,
        CiState.FAILED,
        ReviewState.APPROVED,
    )
    assert (bottom.open_comments, bottom.has_conflicts) == (2, True)


def test_a_post_covers_the_prs_asked_for_including_one_an_agent_holds():
    rig = Rig()
    rig.held.add("a")

    draft = rig.service.draft(
        1,
        "b",
        None,
        [selected(1), selected(2)],
    )

    assert [(pr.number, pr.included) for pr in draft.groups[0].prs] == [
        (1, True),
        (2, True),
        (3, False),
    ]
    assert draft.groups[0].text.splitlines()[0:2] == [
        "- [Bottom](https://github.com/o/r/pull/1) @alan `+100/-10`",
        "  - [Top](https://github.com/o/r/pull/2) @alan `+50/-5`",
    ]


def test_unchecking_a_pr_leaves_it_listed_but_out_of_the_text():
    rig = Rig()

    draft = rig.service.draft(1, "b", None, [selected(2)])

    assert [(pr.number, pr.included) for pr in draft.groups[0].prs] == [
        (1, False),
        (2, True),
        (3, False),
    ]
    assert (
        draft.groups[0].text.splitlines()[0].startswith("[Top]")
    )  # no parent: top level


def test_the_person_asked_about_each_pr_of_a_redraft_is_kept():
    rig = Rig()

    draft = rig.service.draft(
        1,
        "b",
        None,
        [selected(1, assignee_id="UW"), selected(2, assignee_id="UD")],
    )

    assert [pr.assignee.name for pr in draft.groups[0].prs[:2]] == ["will", "dan"]  # type: ignore[union-attr]
    assert "@will" in draft.groups[0].text.splitlines()[0]
    assert "@dan" in draft.groups[0].text.splitlines()[1]


def test_a_post_of_no_pr_is_refused():
    rig = Rig()

    with pytest.raises(SlackNotApplicable, match="at least one"):
        rig.service.draft(1, "b", None, [])


def test_a_post_leaves_out_stack_members_that_are_not_ready():
    rig = Rig()
    rig.kinds["a"] = "fix_ci"

    draft = rig.service.draft(1, "b", None)

    assert [(pr.number, pr.included) for pr in draft.groups[0].prs] == [
        (2, True),
        (3, False),
    ]
    assert (
        draft.groups[0].text.splitlines()[0].startswith("[Top]")
    )  # no parent in the post: top level


def test_the_assignee_can_be_chosen_instead_of_the_rules():
    rig = Rig()

    draft = rig.service.draft(1, "c", "UD")

    assert draft.groups[0].assignee == api.SlackPerson(id="UD", name="dan")
    assert "@dan" in draft.groups[0].text


def test_a_branch_whose_next_action_is_not_about_slack_has_no_draft():
    rig = Rig()
    rig.kinds["c"] = "wait_review"

    with pytest.raises(SlackNotApplicable):
        rig.service.draft(1, "c", None)


def test_a_draft_can_be_published_whatever_its_next_action_is():
    rig = Rig()
    rig.kinds["b"] = "fix_ci"
    rig.looked_up["b"] = fetched(2, "DI-2: Top", pr_state=PrState.DRAFT, is_draft=True)

    draft = rig.service.draft(1, "b", None)

    assert draft.kind == "post"
    assert [(pr.number, pr.pr, pr.included) for pr in draft.groups[0].prs] == [
        (1, "open", False),
        (2, "draft", True),
        (3, "open", False),
    ]
    assert rig.service.needs_publish(rig.service._pr(1, "b")) is True


def test_an_open_pr_with_failing_ci_still_has_no_draft():
    rig = Rig()
    rig.kinds["c"] = "fix_ci"

    with pytest.raises(SlackNotApplicable):
        rig.service.draft(1, "c", None)


def test_a_draft_already_being_published_is_not_published_again():
    rig = Rig()
    rig.kinds["b"] = "publishing"
    rig.looked_up["b"] = fetched(2, "DI-2: Top", pr_state=PrState.DRAFT, is_draft=True)

    assert rig.service.is_draft_to_publish(1, "b") is False


# ---- the draft of a bump -----------------------------------------------------


def test_a_bump_replies_in_the_thread_and_asks_someone_other_than_who_was_asked():
    rig = Rig()
    rig.post_row(3, 30, thread="1.0", assignee="alan")
    rig.kinds["c"] = "bump_slack"

    draft = rig.service.draft(1, "c", None)

    assert draft.kind == "bump" and draft.thread_ts == "1.0"
    assert (
        draft.groups[0].assignee is not None and draft.groups[0].assignee.name != "alan"
    )
    assert "has no comments or reviews yet" in draft.groups[0].text
    assert "https://github.com/o/r/pull/3" in draft.groups[0].text
    assert [pr.number for pr in draft.groups[0].prs] == [3]


def test_a_bump_names_every_pr_of_the_thread_that_is_due_and_only_those():
    rig = Rig()
    rig.post_row(1, 30, thread="1.0")
    rig.post_row(2, 30, thread="1.0")
    rig.post_row(3, 30, thread="9.0")  # another thread
    rig.kinds["a"] = "bump_slack"

    draft = rig.service.draft(1, "a", None)

    assert [pr.number for pr in draft.groups[0].prs] == [1, 2]


# ---- sending -------------------------------------------------------------------


def test_sending_posts_the_text_to_the_configured_channel_with_mentions_and_records_it():
    rig = Rig()

    accepted = post(rig, request(numbers=(1, 2)))

    (call,) = rig.sent
    assert call["channel"] == "DTEST"
    assert call["thread_ts"] is None
    assert call["text"] == (
        "hello <@UA> https://github.com/o/r/pull/1 https://github.com/o/r/pull/2"
    )
    assert accepted.prs == request(numbers=(1, 2)).groups[0].prs
    assert notice(rig, 1) is None and notice(rig, 2) is None  # verified
    assert {(r.repo, r.pr_number, r.kind, r.assignee_name) for r in rig.rows} == {
        ("o/r", 1, "post", "alan"),
        ("o/r", 2, "post", "alan"),
    }
    assert {r.channel for r in rig.rows} == {"DTEST"}
    assert all(r.posted_at == NOW for r in rig.rows)
    # told once when it starts (the PRs read posting) and once when it is done
    assert rig.changed == [{(1, "a"), (1, "b")}, {(1, "a"), (1, "b")}]


def test_after_sending_the_tracker_sees_the_pr_as_posted():
    rig = Rig()

    post(rig, request())

    info = rig.tracker.info(1, "a", rig.looked_up["a"], NOW)
    assert info is not None and info.posted and info.last_kind == "post"


def test_a_channel_the_config_does_not_list_is_refused():
    rig = Rig()

    with pytest.raises(SlackNotApplicable, match="CFORGED"):
        post(rig, request(channel="CFORGED"))

    assert rig.sent == []
    assert rig.rows == []


def test_a_pr_already_posted_is_not_posted_again():
    rig = Rig()
    rig.post_row(1, 2)

    with pytest.raises(SlackNotApplicable, match="already posted"):
        post(rig, request())
    assert rig.sent == []


def test_a_bump_is_sent_only_as_a_reply_in_the_thread_the_pr_was_posted_in():
    rig = Rig()
    rig.post_row(1, 30, thread="1.0")

    post(rig, request("bump", thread_ts="1.0"))

    assert rig.sent[0]["thread_ts"] == "1.0"
    assert [r.kind for r in rig.rows if r.ts != "30.1"] == ["bump"]
    assert rig.rows[-1].thread_ts == "1.0"


def test_a_bump_with_the_wrong_thread_or_for_a_pr_never_posted_is_refused():
    rig = Rig()
    rig.post_row(1, 30, thread="1.0")

    with pytest.raises(SlackNotApplicable, match="not posted in that thread"):
        post(rig, request("bump", thread_ts="2.0"))
    with pytest.raises(SlackNotApplicable, match="not posted in that thread"):
        post(rig, request("bump", numbers=(3,), thread_ts="1.0"))
    assert rig.sent == []


def test_a_pr_that_is_not_tracked_is_refused():
    rig = Rig()

    with pytest.raises(SlackUnknown):
        post(rig, request(numbers=(99,)))
    with pytest.raises(SlackNotApplicable, match="names no PR"):
        post(rig, request(numbers=()))


def test_a_message_missing_a_link_in_slacks_copy_is_posted_with_a_warning():
    rig = Rig()
    rig.read_back = "something else entirely"

    post(rig, request())

    warning = notice(rig, 1)
    assert warning is not None and "https://github.com/o/r/pull/1" in warning
    assert len(rig.rows) == 1  # it was posted, so it is recorded


def test_a_message_that_could_not_be_read_back_is_posted_with_a_warning():
    rig = Rig()
    rig.read_back = None

    post(rig, request())

    warning = notice(rig, 1)
    assert warning is not None and "could not be read back" in warning


def test_a_failed_send_records_nothing():
    rig = Rig()

    async def failing(**kwargs):
        raise RuntimeError("Slack refused")

    rig.service._send = failing

    post(rig, request())  # accepted: the failure comes later, on the PR

    assert rig.rows == []
    assert notice(rig, 1) == "Posting in Slack failed: Slack refused"
    info = rig.tracker.info(1, "a", rig.looked_up["a"], NOW)
    assert info is not None and not info.posted and not info.posting
    assert rig.changed == [{(1, "a")}, {(1, "a")}]  # posting began, then ended


def test_while_a_post_is_in_flight_the_pr_reads_posting_and_cannot_be_posted_again():
    rig = Rig()
    release = asyncio.Event()
    gate = rig.send_message

    async def slow(**kwargs):
        await release.wait()
        return await gate(**kwargs)

    rig.service._send = slow

    async def go():
        await rig.service.send(request())
        during = rig.tracker.info(1, "a", rig.looked_up["a"], NOW)
        with pytest.raises(SlackNotApplicable, match="already being posted"):
            await rig.service.send(request())
        release.set()
        await rig.service.idle()
        return during

    during = asyncio.run(go())

    assert during is not None and during.posting and not during.posted
    after = rig.tracker.info(1, "a", rig.looked_up["a"], NOW)
    assert after is not None and after.posted and not after.posting
    assert len(rig.sent) == 1


def test_a_new_post_clears_the_notice_of_the_one_before():
    rig = Rig()
    rig.read_back = None
    post(rig, request())
    assert notice(rig, 1) is not None
    rig.rows.clear()  # forget the post, as a failed one would have
    rig.tracker.reload()
    rig.read_back = "OK"

    post(rig, request())

    assert notice(rig, 1) is None


def test_the_person_asked_is_recorded_only_when_they_are_a_configured_reviewer():
    rig = Rig()

    post(rig, request(assignee_id="UNKNOWN"))

    assert rig.rows[0].assignee_id is None and rig.rows[0].assignee_name is None


# ---- a thread in another channel is never replied to -------------------------


def test_a_post_found_in_another_channel_is_not_bumped():
    rig = Rig()
    rig.kinds["a"] = "bump_slack"
    rig.post_row(1, hours_ago=30)
    rig.rows[0] = SlackPostRow(**{**rig.rows[0].__dict__, "channel": "CREVIEW"})
    rig.tracker.reload()

    with pytest.raises(SlackNotApplicable, match="CREVIEW"):
        rig.service.draft(1, "a", None)
    with pytest.raises(SlackNotApplicable, match="CREVIEW"):
        post(rig, request("bump", thread_ts="1.0"))

    assert rig.sent == []


# ---- what the sessions cost --------------------------------------------------


def test_a_post_records_the_session_that_sent_it_with_its_cost():
    rig = Rig()

    post(rig, request())

    assert rig.sessions == [SlackSessionRow("send-session-1", NOW, "post", 0.05)]


def test_a_bump_records_its_session_as_a_bump():
    rig = Rig()
    rig.post_row(1, hours_ago=30, thread="1.0")

    post(rig, request("bump", thread_ts="1.0"))

    assert [s.purpose for s in rig.sessions] == ["bump"]


def test_a_session_with_no_id_is_not_recorded():
    rig = Rig()

    async def anonymous(**kwargs):
        return SentMessage(
            link="https://s.slack.com/archives/DTEST/p1792600000000100",
            ts="1792600000.000100",
            thread_ts="1792600000.000100",
            read_back="x",
            cost_usd=0.05,
        )

    rig.service._send = anonymous

    post(rig, request())

    assert rig.sessions == []


# ---- reassigning a posted PR before its bump is due ---------------------------


def test_a_posted_pr_can_be_reassigned_in_its_thread_before_a_bump_is_due():
    rig = Rig()
    rig.post_row(1, hours_ago=2, thread="1.0", assignee="will")  # not yet bump_due

    draft = rig.service.draft(1, "a", None, reassign=True)

    assert draft.kind == "reassign" and draft.thread_ts == "1.0"
    assert (
        draft.groups[0].assignee is not None and draft.groups[0].assignee.name != "will"
    )
    assert [pr.number for pr in draft.groups[0].prs] == [1]
    name = draft.groups[0].assignee.name
    assert draft.groups[0].text == (
        f"@{name}, would you mind if I reassign "
        "[r#1](https://github.com/o/r/pull/1) to you? Thanks!"
    )


def test_a_reassignment_skips_everyone_this_pr_has_been_asked_of():
    rig = Rig()
    rig.post_row(1, hours_ago=3, thread="1.0", assignee="will")
    rig.post_row(1, hours_ago=2, thread="1.0", assignee="alan", kind="reassign")

    draft = rig.service.draft(1, "a", None, reassign=True)

    assert (
        draft.groups[0].assignee is not None and draft.groups[0].assignee.name == "dan"
    )


def test_a_reassignment_can_name_who_to_ask():
    rig = Rig()
    rig.post_row(1, hours_ago=2, thread="1.0", assignee="will")

    draft = rig.service.draft(1, "a", "UD", reassign=True)

    assert draft.groups[0].assignee == api.SlackPerson(id="UD", name="dan")
    assert "@dan, would you mind" in draft.groups[0].text


@pytest.mark.parametrize(
    ("branch", "message"),
    [("c", "not posted in Slack"), ("zzz", "no PR")],
)
def test_a_pr_that_is_not_posted_cannot_be_reassigned(branch, message):
    rig = Rig()
    rig.post_row(1, hours_ago=2, thread="1.0")

    with pytest.raises(SlackNotApplicable, match=message):
        rig.service.draft(1, branch, None, reassign=True)


def test_a_merged_pr_cannot_be_reassigned():
    rig = Rig()
    rig.post_row(1, hours_ago=2, thread="1.0")
    looked = rig.looked_up["a"]
    assert looked.status is not None
    rig.looked_up["a"] = Fetched(
        status=BranchStatus(
            pr=PrState.MERGED,
            ci=looked.status.ci,
            review=looked.status.review,
            url=looked.status.url,
        ),
        at=0.0,
        facts=looked.facts,
    )

    with pytest.raises(SlackNotApplicable, match="not open"):
        rig.service.draft(1, "a", None, reassign=True)


def test_a_reassignment_replies_in_the_thread_records_who_was_asked_and_restarts_the_window():
    rig = Rig()
    rig.post_row(1, hours_ago=20, thread="1.0", assignee="will")

    post(rig, request("reassign", thread_ts="1.0", assignee_id="UA", text="@alan hi"))

    assert rig.sent[0]["thread_ts"] == "1.0"
    row = rig.rows[-1]
    assert (row.kind, row.assignee_name, row.thread_ts) == ("reassign", "alan", "1.0")
    assert [s.purpose for s in rig.sessions] == ["reassign"]
    info = rig.tracker.info(1, "a", rig.looked_up["a"], NOW)
    assert info is not None
    assert (info.last_kind, info.assignee, info.bump_due) == ("reassign", "alan", False)


def test_a_reassignment_is_about_one_pr_in_the_thread_it_was_posted_in():
    rig = Rig()
    rig.post_row(1, hours_ago=2, thread="1.0")
    rig.post_row(2, hours_ago=2, thread="1.0")

    with pytest.raises(SlackNotApplicable, match="one PR"):
        post(rig, request("reassign", numbers=(1, 2), thread_ts="1.0"))
    with pytest.raises(SlackNotApplicable, match="not posted in that thread"):
        post(rig, request("reassign", thread_ts="2.0"))
    assert rig.sent == []


def test_a_repo_with_its_own_channel_posts_there_and_asks_only_its_reviewers():
    rig = Rig()
    ANA = Person("ana", "UN")
    rig.service._config = SlackConfig(
        channel="DTEST",
        reviewers=(WILL, ALAN, DAN),
        repos=(("o/r", SlackConfig(channel="DTEAM", reviewers=(ANA,))),),
    )

    draft = rig.service.draft(1, "a", None)
    assert draft.groups[0].channel.id == "DTEAM"
    assert [p.name for p in draft.groups[0].candidates] == ["ana"]
    assert (
        draft.groups[0].assignee is not None and draft.groups[0].assignee.name == "ana"
    )

    post(rig, request(text="hi @ana", numbers=(1,), channel="DTEAM"))

    (call,) = rig.sent
    assert call["channel"] == "DTEAM" and "<@UN>" in call["text"]
    assert {r.channel for r in rig.rows} == {"DTEAM"}


# ---- the link to the original post -------------------------------------------


def test_a_bump_links_to_the_post_it_replies_to():
    rig = Rig()
    rig.kinds["a"] = "bump_slack"
    rig.post_row(1, hours_ago=30, thread="1792500000.000100")
    rig.service._config = SlackConfig(
        channel="DTEST", reviewers=(WILL, ALAN, DAN), workspace="acme"
    )

    draft = rig.service.draft(1, "a", None)

    assert (
        draft.thread_link == "https://acme.slack.com/archives/DTEST/p1792500000000100"
    )


def test_a_bump_has_no_link_without_a_workspace_and_a_post_never_has_one():
    rig = Rig()
    rig.kinds["a"] = "bump_slack"
    rig.post_row(1, hours_ago=30, thread="1792500000.000100")

    assert rig.service.draft(1, "a", None).thread_link is None  # no workspace set
    assert rig.service.draft(1, "c", None).thread_link is None  # c is a post


# ---- asking a different person about each PR ---------------------------------


def test_every_pr_of_a_draft_carries_who_it_asks():
    rig = Rig()

    draft = rig.service.draft(1, "b", None)

    assert [pr.assignee for pr in draft.groups[0].prs[:2]] == [
        api.SlackPerson(id="UA", name="alan")
    ] * 2


def with_assignees(send_request: api.SlackSendRequest, *ids: str | None):
    """The request with each of its PRs asking the person ``ids`` names."""
    return send_request.model_copy(
        update={
            "groups": [
                send_request.groups[0].model_copy(
                    update={
                        "prs": [
                            ref.model_copy(update={"assignee_id": person})
                            for ref, person in zip(
                                send_request.groups[0].prs, ids, strict=True
                            )
                        ]
                    }
                )
            ]
        }
    )


def test_a_post_of_two_prs_can_ask_a_different_person_about_each():
    rig = Rig()

    post(rig, with_assignees(request(numbers=(1, 2)), "UW", "UD"))

    assert {(r.pr_number, r.assignee_name) for r in rig.rows} == {
        (1, "will"),
        (2, "dan"),
    }


def test_a_pr_with_no_assignee_of_its_own_is_asked_the_messages_assignee():
    rig = Rig()

    post(rig, with_assignees(request(numbers=(1, 2), assignee_id="UD"), "UW", None))

    assert {(r.pr_number, r.assignee_name) for r in rig.rows} == {
        (1, "will"),
        (2, "dan"),
    }


# ---- several PRs and channels in one dialog ------------------------------------

ANA = Person("ana", "UN")
TWO_CHANNELS = SlackConfig(
    channel="DTEST",
    name="reviews",
    reviewers=(WILL, ALAN, DAN),
    rules=(AssignRule(to="alan"),),
    repos=(("o/other", SlackConfig(channel="DOTHER", reviewers=(ANA,))),),
)


def two_repo_rig() -> Rig:
    """Stack a-b and c in o/r (channel DTEST), and x in o/other (channel DOTHER)."""
    rig = Rig()
    rig.service._config = TWO_CHANNELS
    rig.other_parents = {"x": "main"}
    rig.looked_up["x"] = fetched(10, "DI-10: Elsewhere")
    rig.kinds["x"] = "post_slack"
    return rig


def test_a_post_lists_every_ready_pr_of_every_repo_in_a_section_per_channel():
    rig = two_repo_rig()

    draft = rig.service.draft(1, "c", None)

    assert [g.channel for g in draft.groups] == [
        api.SlackChannel(id="DTEST", name="reviews"),
        api.SlackChannel(id="DOTHER", name=None),
    ]
    assert [(pr.number, pr.included) for pr in draft.groups[0].prs] == [
        (1, False),
        (2, False),
        (3, True),  # only the stack of the branch the dialog was opened from
    ]
    other = draft.groups[1]
    assert [(pr.number, pr.included, pr.channel) for pr in other.prs] == [
        (10, False, "DOTHER")
    ]
    assert other.text == "" and [p.name for p in other.candidates] == ["ana"]
    assert [c.id for c in draft.channels] == ["DTEST", "DOTHER"]


def test_prs_going_to_the_same_channel_are_one_message_and_one_post_per_channel():
    rig = two_repo_rig()
    everything = [selected(1), selected(2), selected(3)]
    everything.append(api.SlackDraftSelection(repo="o/other", number=10, included=True))

    draft = rig.service.draft(1, "a", None, everything)

    assert [g.text.count("/pull/") for g in draft.groups] == [3, 1]
    request_ = api.SlackSendRequest(
        id="1:a",
        kind="post",
        thread_ts=None,
        groups=[
            api.SlackPostGroup(
                channel=g.channel.id,
                text=g.text,
                assignee_id=g.assignee.id if g.assignee else None,
                prs=[
                    api.SlackPrRef(repo=pr.repo, number=pr.number)
                    for pr in g.prs
                    if pr.included
                ],
            )
            for g in draft.groups
        ],
    )

    accepted = post(rig, request_)

    assert sorted(call["channel"] for call in rig.sent) == ["DOTHER", "DTEST"]
    assert {(r.channel, r.pr_number) for r in rig.rows} == {
        ("DTEST", 1),
        ("DTEST", 2),
        ("DTEST", 3),
        ("DOTHER", 10),
    }
    assert [(r.repo, r.number) for r in accepted.prs] == [
        ("o/r", 1),
        ("o/r", 2),
        ("o/r", 3),
        ("o/other", 10),
    ]


def test_a_pr_moved_to_another_channel_is_in_its_message_and_asks_its_reviewers():
    rig = two_repo_rig()

    draft = rig.service.draft(
        1, "c", None, [selected(3, channel="DOTHER"), selected(1, included=False)]
    )

    assert [(pr.number, pr.channel) for pr in draft.groups[0].prs] == [
        (1, "DTEST"),
        (2, "DTEST"),
    ]
    moved = draft.groups[1]
    assert [pr.number for pr in moved.prs] == [3, 10]
    assert moved.text.startswith("[Alone](https://github.com/o/r/pull/3) @ana")
    assert [p.name for p in moved.candidates] == ["ana"]
    assert [pr.included for pr in moved.prs] == [True, False]


def test_the_person_chosen_for_a_pr_who_does_not_review_its_new_channel_is_replaced():
    rig = two_repo_rig()

    draft = rig.service.draft(
        1, "c", None, [selected(3, channel="DOTHER", assignee_id="UW")]
    )

    assert draft.groups[1].prs[0].assignee == api.SlackPerson(id="UN", name="ana")


def test_a_draft_into_a_channel_the_config_does_not_list_is_refused():
    rig = two_repo_rig()

    with pytest.raises(SlackNotApplicable, match="CFORGED"):
        rig.service.draft(1, "c", None, [selected(3, channel="CFORGED")])


def test_one_person_is_asked_about_a_stack_and_another_about_the_next_stack():
    rig = Rig()
    rig.service._config = SlackConfig(channel="DTEST", reviewers=(WILL, ALAN, DAN))

    draft = rig.service.draft(1, "a", None, [selected(1), selected(2), selected(3)])

    asked_about = {pr.number: pr.assignee.name for pr in draft.groups[0].prs}  # type: ignore[union-attr]
    assert asked_about[1] == asked_about[2]  # a stack asks one person
    assert asked_about[3] != asked_about[1]  # the next stack asks someone else


def test_a_failed_post_in_one_channel_leaves_the_other_posted():
    rig = two_repo_rig()
    gate = rig.send_message

    async def refuses_dother(**kwargs):
        if kwargs["channel"] == "DOTHER":
            raise RuntimeError("Slack refused")
        return await gate(**kwargs)

    rig.service._send = refuses_dother
    request_ = api.SlackSendRequest(
        id="1:a",
        kind="post",
        thread_ts=None,
        groups=[
            api.SlackPostGroup(
                channel="DTEST",
                text="one https://github.com/o/r/pull/1",
                assignee_id=None,
                prs=[api.SlackPrRef(repo="o/r", number=1)],
            ),
            api.SlackPostGroup(
                channel="DOTHER",
                text="two",
                assignee_id=None,
                prs=[api.SlackPrRef(repo="o/other", number=10)],
            ),
        ],
    )

    post(rig, request_)

    assert [r.pr_number for r in rig.rows] == [1]
    assert notice(rig, 1) is None
    other = rig.tracker.info(2, "x", rig.looked_up["x"], NOW)
    assert (
        other is not None and other.notice == "Posting in Slack failed: Slack refused"
    )
    assert not other.posting


def test_a_pr_is_in_one_message_only():
    rig = Rig()
    twice = request(numbers=(1,))
    twice.groups.append(twice.groups[0])

    with pytest.raises(SlackNotApplicable, match="more than one message"):
        post(rig, twice)


def test_a_pr_posted_in_another_listed_channel_can_still_be_bumped_there():
    rig = two_repo_rig()
    rig.kinds["a"] = "bump_slack"
    rig.post_row(1, hours_ago=30, thread="1.0")
    rig.rows[0] = SlackPostRow(**{**rig.rows[0].__dict__, "channel": "DOTHER"})
    rig.tracker.reload()

    draft = rig.service.draft(1, "a", None)

    assert draft.groups[0].channel.id == "DOTHER"
    assert [p.name for p in draft.groups[0].candidates] == ["ana"]
    post(rig, request("bump", thread_ts="1.0", channel="DOTHER", text="@ana hi"))
    assert rig.sent[0]["channel"] == "DOTHER"
    with pytest.raises(SlackNotApplicable, match="not in DTEST"):
        post(rig, request("bump", thread_ts="1.0", channel="DTEST"))


def test_publishing_posts_a_pr_an_agent_holds_without_publishing_it():
    rig = Rig()
    rig.held.add("a")
    pr_a, pr_b = (rig.service._pr(1, name) for name in ("a", "b"))
    assert pr_a is not None and pr_b is not None

    assert rig.service.needs_publish(pr_b) is True
    assert rig.service.needs_publish(pr_a) is False
    rig.kinds["b"] = "wait_review"
    with pytest.raises(SlackNotApplicable, match="no longer ready"):
        rig.service.needs_publish(pr_b)


# ---- direct messages ------------------------------------------------------------


def dm_rig() -> Rig:
    """Posts go to a DM channel D123 when sent to a user ID (as Slack does)."""
    rig = Rig()
    gate = rig.send_message

    async def send_to_user(**kwargs):
        sent = await gate(**kwargs)
        if kwargs["channel"].startswith("U"):
            return SentMessage(
                link=f"https://s.slack.com/archives/D123/p{sent.ts.replace('.', '')}",
                ts=sent.ts,
                thread_ts=sent.thread_ts,
                read_back=sent.read_back,
                cost_usd=sent.cost_usd,
                session_id=sent.session_id,
                channel="D123",
            )
        return sent

    rig.service._send = send_to_user
    return rig


def to_dm(number: int, user: str = "UD") -> api.SlackDraftSelection:
    return selected(number, channel=f"dm:{user}")


def test_prs_headed_for_the_same_reviewers_dm_are_one_message_without_a_mention():
    rig = Rig()

    draft = rig.service.draft(1, "c", None, [to_dm(1), to_dm(2), to_dm(3, "UW")])

    assert [g.channel.id for g in draft.groups] == ["dm:UD", "dm:UW"]
    dan, will = draft.groups
    assert dan.channel.name == "DM to dan" and will.channel.name == "DM to will"
    assert [pr.number for pr in dan.prs] == [1, 2]
    assert [pr.number for pr in will.prs] == [3]
    assert "@" not in dan.text and dan.text.count("/pull/") == 2
    assert dan.assignee == api.SlackPerson(id="UD", name="dan")
    assert {pr.assignee.name for pr in dan.prs} == {"dan"}  # type: ignore[union-attr]
    assert [p.name for p in dan.candidates] == [
        "will",
        "alan",
        "dan",
    ]  # who a PR could move to


def test_a_dm_may_go_to_a_reviewer_of_any_configured_entry():
    rig = two_repo_rig()

    rig.service._config = SlackConfig(
        channel="DTEST",
        reviewers=(WILL,),
        repos=(("o/other", SlackConfig(channel="DOTHER", reviewers=(ANA,))),),
    )
    draft = rig.service.draft(1, "c", None, [to_dm(3, "UN")])

    assert draft.groups[-1].channel == api.SlackChannel(id="dm:UN", name="DM to ana")


def test_a_dm_to_someone_who_is_not_a_configured_reviewer_is_refused():
    rig = Rig()

    with pytest.raises(SlackNotApplicable, match="UNKNOWN"):
        rig.service.draft(1, "c", None, [to_dm(3, "UNKNOWN")])
    with pytest.raises(SlackNotApplicable, match="UNKNOWN"):
        post(rig, request(channel="dm:UNKNOWN"))
    assert rig.sent == []


def test_a_post_to_a_dm_goes_to_the_user_and_records_the_dm_channel_slack_posted_in():
    rig = dm_rig()

    post(
        rig,
        request(channel="dm:UD", text="hi https://github.com/o/r/pull/3", numbers=(3,)),
    )

    (call,) = rig.sent
    assert call["channel"] == "UD" and call["thread_ts"] is None
    (row,) = rig.rows
    assert (row.channel, row.pr_number, row.assignee_name) == ("D123", 3, "dan")
    assert rig.sessions[0].purpose == "post"


def test_a_dm_whose_link_names_no_channel_is_not_recorded():
    rig = Rig()  # its sender answers with a DTEST link and no channel

    post(rig, request(channel="dm:UD", numbers=(3,)))

    assert rig.rows == []
    assert "names no channel" in (notice(rig, 3) or "")


def dm_thread(rig: Rig, number=1, hours_ago=30):
    rig.post_row(number, hours_ago, thread="1.0", assignee="dan")
    rig.rows[-1] = SlackPostRow(**{**rig.rows[-1].__dict__, "channel": "D123"})
    rig.tracker.reload()


def test_a_post_in_a_dm_is_bumped_in_that_dm_thread_asking_the_same_reviewer():
    rig = dm_rig()
    rig.kinds["a"] = "bump_slack"
    dm_thread(rig)

    draft = rig.service.draft(1, "a", None)

    group = draft.groups[0]
    assert group.channel == api.SlackChannel(id="D123", name="DM to dan")
    assert group.assignee == api.SlackPerson(id="UD", name="dan")
    assert "Would you mind taking a look" in group.text and "someone" not in group.text
    post(
        rig,
        request(
            "bump", thread_ts="1.0", channel="D123", text=group.text, assignee_id="UD"
        ),
    )
    assert rig.sent[0]["channel"] == "D123" and rig.sent[0]["thread_ts"] == "1.0"
    assert rig.rows[-1].assignee_name == "dan" and rig.rows[-1].channel == "D123"


def test_a_dm_thread_cannot_be_reassigned():
    rig = dm_rig()
    dm_thread(rig)

    with pytest.raises(SlackNotApplicable, match="direct message"):
        rig.service.draft(1, "a", None, reassign=True)
    with pytest.raises(SlackNotApplicable, match="direct message"):
        post(rig, request("reassign", thread_ts="1.0", channel="D123"))


def test_a_dm_that_asked_nobody_we_know_is_not_replied_to_like_any_unlisted_channel():
    rig = dm_rig()
    rig.kinds["a"] = "bump_slack"
    dm_thread(rig)
    rig.rows[-1] = SlackPostRow(**{**rig.rows[-1].__dict__, "assignee_id": "UNKNOWN"})
    rig.tracker.reload()

    with pytest.raises(SlackNotApplicable, match="D123"):
        rig.service.draft(1, "a", None)

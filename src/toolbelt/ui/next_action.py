"""The single "what happens next on this branch, and who is it waiting on".

``next_action`` is a pure function of a branch's PR status and its stack
context. Rules are checked in priority order; the first that applies wins, so a
PR with conflicts *and* failing CI says "Resolve conflicts" (fix the thing
that blocks the others first).

========================  =========================  ======
condition                 label                      who
========================  =========================  ======
no PR, review not         Review                     you
finished
no PR                     Open PR                    you
no PR, validated          Personal review            you
merged, review comments   Acknowledge                you
merged / closed           Done                       none
merge conflicts           Resolve conflicts          you
changes requested         Address review             you
CI failed                 Fix / re-run CI            you
open, not approved,       Post in Slack              you
not posted in Slack
open, not approved,       Bump in Slack              you
posted, nobody looked
for a day
draft, review not         Review                     you
finished
draft, CI not failed      Publish PR in GitHub       you
draft, being published    Publishing PR…             others
open, being posted in     Posting in Slack…          others
Slack (a publish that
goes on to post)
open, CI waiting for      Approve CI run             you
approval
open, a required check    Required check not run     you
has not reported
open, CI running          Waiting on CI              ci
approved, parent PR not   Blocked on <parent>        you if the parent's own
merged (stacked)                                     next action is yours,
                                                     else others
approved                  Merge                      you
review requested          Waiting for review         others
otherwise                 Request review             you
========================  =========================  ======

The two Slack rows apply only when Slack is configured (``slack`` is given):
posting a ready PR in the review channel is how a review gets asked for. They
come after CI failed so an agent still sees a failing CI first, and before CI
running so a PR is posted while its checks run.

The two CI rows that come before "Waiting on CI" (``CiState.WAITING_FOR_APPROVAL``
and ``NOT_RUN``) are what a green CI hides: a workflow run that waits for
someone to approve it, or a required check that never reported. They keep the
``wait_ci`` kind (the PR is waiting on CI all the same, so the merge queue
holds it) but stand in front of Merge and of the no-review repo's merge, which
a PR with such a check cannot do.

"Publishing PR…" replaces "Publish PR in GitHub" while the publish started from
the card is running (``slack.publishing``, also while it goes on to post): nothing is waiting on you, because
the publish is assumed to succeed. A failed publish clears the flag and the
next lookup reads "Publish PR in GitHub" again, with the failure as a notice.

Unresolved review threads are not a next action: a PR with them still reaches
Merge once it is approved and CI has passed.

"Review" (``review_pending=True``: the share of the branch's diff marked Viewed
in the Review view is not 100%, see ``review_viewed``) comes before a PR is
opened or published: it replaces "Open PR" and "Personal review" for a branch
with no PR, and "Publish PR in GitHub" for a draft. It is the human gate: the
card's button opens the Review view, and the publish (and the approval that
opens a PR) is refused until the review is finished. It comes after the rules
that read the PR's own state (conflicts, changes requested, failing CI), as
"Publish PR in GitHub" does, and a publish already under way keeps reading
"Publishing PR…". A PR that is already open is not held by it.

"Personal review" replaces "Open PR" for a branch a validate run has reviewed
(``validated=True``, see ``personal_review``) once its review is finished: you
approve its files, which opens the PR. It needs no PR, so it never applies to a
branch that has one.

"Acknowledge" replaces "Done" for a merged PR that received review comments
(see ``pr_fetch.review_comments``) the user has not acknowledged yet: the card
stays until the user reads them and acknowledges, whatever else holds the branch
(a claim does not replace it, as it does not replace Done). Merging itself is
never held up by comments.

A branch with a question an agent asked the user (``deciding=True``) reads
**Deciding**, whatever else holds it: the agent cannot go on until the user
answers. The action it replaced travels with it as ``would_be``.

A branch an agent has claimed (``claimed=True``: a live ``working`` holder in
the claims directory, see ``task_claims``) reads **With an agent** instead,
whatever the table says, except when its PR is merged/closed (Done: the claim
is ignored). The action it replaced travels with it as ``would_be``. A branch
one of toolbelt's own autonomous agents holds (``autonomous=True``) reads
**Autonomous agent** the same way, unless an interactive agent or a person has
claimed it too: whoever is working at the keyboard takes precedence. A child
whose parent reads either is "Blocked on <parent>" waiting on ``others``: the
agent has it, not you.

"Blocked on <parent>" replaces "Merge" only: a child's review can proceed
while its parent is open, but it must not be merged before the parent. Who it
waits on follows the parent's own next action: when that is yours (the parent
needs you to fix CI, merge, ...) the stack is work for you, so the child reads
``you`` too; when the parent waits on others or CI, so does the child. A chain
inherits this transitively.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from toolbelt.git.stack.status import BranchStatus, CiState, PrState, ReviewState

#: How long a PR whose threads you all replied to waits for answers before it is
#: yours again.
REPLY_WAIT = timedelta(hours=24)

WHO_YOU = "you"
WHO_OTHERS = "others"
WHO_CI = "ci"
WHO_NONE = "none"
#: An agent session has claimed the task and is working on it.
WHO_AGENT = "agent"
#: One of toolbelt's own autonomous agents holds the task.
WHO_AUTO = "auto"
#: The task is parked: set aside, nobody's turn until the park ends.
WHO_PARKED = "parked"

#: Who-values in the order "needs me first" sorts them.
WHO_ORDER = [WHO_YOU, WHO_AGENT, WHO_AUTO, WHO_CI, WHO_OTHERS, WHO_PARKED, WHO_NONE]

#: The values above as a type, for the API's wire models (a test keeps the
#: two in step).
type Who = Literal["you", "agent", "auto", "others", "ci", "parked", "none"]

#: What a branch can be blocked on (see ``blockers``), in the order they sort
#: and in which the first is a blocker set's main one: "needs me" first.
BLOCKER_ME: Blocker = "me"
#: An interactive agent session has claimed the task.
BLOCKER_AGENT: Blocker = "agent"
#: One of toolbelt's own autonomous agents holds the task.
BLOCKER_AUTONOMOUS: Blocker = "autonomous"
BLOCKER_CI: Blocker = "ci"
#: A reviewer, Slack, or a parent PR that is waiting on one.
BLOCKER_TEAMMATES: Blocker = "teammates"
#: The task is parked (see ``docs/parking.md``): what would wait on you is set
#: aside until the park ends. It replaces ``me`` while the park lasts.
BLOCKER_PARKED: Blocker = "parked"
BLOCKER_ORDER = (
    BLOCKER_ME,
    BLOCKER_PARKED,
    BLOCKER_AGENT,
    BLOCKER_AUTONOMOUS,
    BLOCKER_CI,
    BLOCKER_TEAMMATES,
)

#: The values above as a type, for the API's wire models (a test keeps the
#: two in step).
type Blocker = Literal["me", "parked", "agent", "autonomous", "ci", "teammates"]


# The rule identifiers a ``NextAction.kind`` can take (see the table above).
# ``timeline_lanes`` must give each one a timeline representation; a test checks
# that these are exactly the kinds ``next_action`` can return.
OPEN_PR = "open_pr"
REVIEW = "review"
PERSONAL_REVIEW = "personal_review"
DONE = "done"
ACKNOWLEDGE = "acknowledge"
RESOLVE_CONFLICTS = "resolve_conflicts"
ADDRESS_REVIEW = "address_review"
RESOLVE_COMMENTS = "resolve_comments"
AWAIT_REPLY = "await_reply"
FIX_CI = "fix_ci"
WAIT_CI = "wait_ci"
PUBLISH = "publish"
PUBLISHING = "publishing"
BLOCKED = "blocked"
MERGE = "merge"
WAIT_REVIEW = "wait_review"
REQUEST_REVIEW = "request_review"
POST_SLACK = "post_slack"
BUMP_SLACK = "bump_slack"
CLAIMED = "claimed"
AUTONOMOUS = "autonomous"
DECIDING = "deciding"
PARKED = "parked"
KINDS = (
    OPEN_PR,
    REVIEW,
    PERSONAL_REVIEW,
    DONE,
    ACKNOWLEDGE,
    RESOLVE_CONFLICTS,
    ADDRESS_REVIEW,
    RESOLVE_COMMENTS,
    AWAIT_REPLY,
    FIX_CI,
    WAIT_CI,
    PUBLISH,
    PUBLISHING,
    BLOCKED,
    MERGE,
    WAIT_REVIEW,
    REQUEST_REVIEW,
    POST_SLACK,
    BUMP_SLACK,
    CLAIMED,
    AUTONOMOUS,
    DECIDING,
    PARKED,
)

#: ``KINDS`` as a type, for the API's wire models (a test keeps the two in
#: step).
type NextKind = Literal[
    "open_pr",
    "review",
    "personal_review",
    "done",
    "acknowledge",
    "resolve_conflicts",
    "address_review",
    "resolve_comments",
    "await_reply",
    "fix_ci",
    "wait_ci",
    "publish",
    "publishing",
    "blocked",
    "merge",
    "wait_review",
    "request_review",
    "post_slack",
    "bump_slack",
    "claimed",
    "autonomous",
    "deciding",
    "parked",
]


@dataclass(frozen=True)
class NextAction:
    label: str
    #: Who is blocking progress: ``you``, ``agent``, ``others``, ``ci`` or
    #: ``none``.
    who: str
    #: A stable identifier for the rule that fired (for styling and tests).
    kind: str
    #: For "With an agent": the action that would show without the claim.
    would_be: NextAction | None = None


@dataclass(frozen=True)
class SlackContext:
    """Where the PR stands in Slack (see ``slack_posts``). Not given when
    Slack is not configured."""

    posted: bool
    #: Posted over a day ago and nobody has looked since.
    bump_due: bool = False
    #: The PR is being published (marked ready) in the background, with or
    #: without a Slack post after it.
    publishing: bool = False


@dataclass(frozen=True)
class ParentContext:
    """The tracked branch this one is stacked on. ``pr`` is its PR state."""

    name: str
    pr: PrState
    #: Who the parent's own next action waits on (``WHO_*``).
    next_who: str = WHO_OTHERS


def next_action(
    status: BranchStatus,
    parent: ParentContext | None,
    claimed: bool = False,
    autonomous: bool = False,
    slack: SlackContext | None = None,
    deciding: bool = False,
    validated: bool = False,
    unacknowledged_comments: bool = False,
    now: datetime | None = None,
    review_pending: bool = False,
    parked: bool = False,
) -> NextAction:
    """``parent`` is ``None`` for a branch on the base branch (or whose
    parent's status is not known yet). ``claimed``: a live working holder has
    claimed the branch; ``autonomous``: a live working autonomous agent
    holds it. ``slack``: where the PR stands in Slack (``None``: Slack is not
    configured, so it plays no part). ``deciding``: an agent asked the user a
    question about the task that is not answered yet: nothing can go on until
    it is, so it comes before whoever holds the task. ``validated``: a validate run
    reviewed the branch and you have not requested changes since.
    ``unacknowledged_comments``: the PR is merged and has review comments the
    user has not acknowledged. ``now``: the wall clock, for "Waiting for
    replies" (``None``: the PR never reads it). ``review_pending``: the branch's
    diff is not fully viewed in the Review view yet, which holds back opening or
    publishing its PR. ``parked``: the task is parked (see
    ``docs/parking.md``): an action that is yours reads **Parked** (nobody's
    turn, ``who`` parked, the action in ``would_be``), unless a question for you or an agent
    holds the task; what waits on others or CI reads as it would."""
    underlying = _underlying_action(
        status, parent, slack, validated, unacknowledged_comments, now, review_pending
    )
    if underlying.kind in (DONE, ACKNOWLEDGE):
        return underlying
    if deciding:
        return NextAction("Deciding", WHO_YOU, DECIDING, would_be=underlying)
    if claimed:
        return NextAction("With an agent", WHO_AGENT, CLAIMED, would_be=underlying)
    if autonomous:
        return NextAction("Autonomous agent", WHO_AUTO, AUTONOMOUS, would_be=underlying)
    if parked and underlying.who == WHO_YOU:
        return NextAction("Parked", WHO_PARKED, PARKED, would_be=underlying)
    return underlying


def _underlying_action(
    status: BranchStatus,
    parent: ParentContext | None,
    slack: SlackContext | None,
    validated: bool = False,
    unacknowledged_comments: bool = False,
    now: datetime | None = None,
    review_pending: bool = False,
) -> NextAction:
    if status.pr is PrState.NONE:
        if review_pending:
            return NextAction("Review", WHO_YOU, REVIEW)
        if validated:
            return NextAction("Personal review", WHO_YOU, PERSONAL_REVIEW)
        return NextAction("Open PR", WHO_YOU, OPEN_PR)
    if status.pr is PrState.MERGED and unacknowledged_comments:
        return NextAction("Acknowledge", WHO_YOU, ACKNOWLEDGE)
    if status.pr in (PrState.MERGED, PrState.CLOSED):
        return NextAction("Done", WHO_NONE, DONE)
    if status.has_conflicts:
        return NextAction("Resolve conflicts", WHO_YOU, RESOLVE_CONFLICTS)
    if status.review is ReviewState.REVIEWED:
        return NextAction("Address review", WHO_YOU, ADDRESS_REVIEW)
    if status.ci is CiState.FAILED:
        return NextAction("Fix / re-run CI", WHO_YOU, FIX_CI)
    if (
        slack is not None
        and status.pr is PrState.OPEN
        and status.review is not ReviewState.APPROVED
    ):
        if slack.publishing:
            # The PR is already open, but the publish (or a post) is still on its
            # way to Slack in the background: nothing is waiting on you.
            return NextAction("Posting in Slack…", WHO_OTHERS, PUBLISHING)
        if not slack.posted:
            return NextAction("Post in Slack", WHO_YOU, POST_SLACK)
        if slack.bump_due:
            return NextAction("Bump in Slack", WHO_YOU, BUMP_SLACK)
    if status.pr is PrState.DRAFT:
        if slack is not None and slack.publishing:
            return NextAction("Publishing PR…", WHO_OTHERS, PUBLISHING)
        if review_pending:
            return NextAction("Review", WHO_YOU, REVIEW)
        return NextAction("Publish PR in GitHub", WHO_YOU, PUBLISH)
    if status.ci is CiState.WAITING_FOR_APPROVAL:
        return NextAction("Approve CI run", WHO_YOU, WAIT_CI)
    if status.ci is CiState.NOT_RUN:
        return NextAction("Required check not run", WHO_YOU, WAIT_CI)
    if status.ci is CiState.RUNNING:
        return NextAction("Waiting on CI", WHO_CI, WAIT_CI)
    if status.review is ReviewState.APPROVED:
        if parent is not None and parent.pr is not PrState.MERGED:
            who = WHO_YOU if parent.next_who == WHO_YOU else WHO_OTHERS
            return NextAction(f"Blocked on {parent.name}", who, BLOCKED)
        return NextAction("Merge", WHO_YOU, MERGE)
    if status.review is ReviewState.REQUESTED:
        return NextAction("Waiting for review", WHO_OTHERS, WAIT_REVIEW)
    return NextAction("Request review", WHO_YOU, REQUEST_REVIEW)


def blockers(
    status: BranchStatus,
    parent: ParentContext | None,
    claimed: bool = False,
    autonomous: bool = False,
    slack: SlackContext | None = None,
    deciding: bool = False,
    validated: bool = False,
    unacknowledged_comments: bool = False,
    now: datetime | None = None,
    parked: bool = False,
) -> tuple[Blocker, ...]:
    """Everything the branch is blocked on, in ``BLOCKER_ORDER``: the set
    behind ``next_action``'s one winner, from the same inputs. Next picks the
    first rule that applies; this adds every one that does, so failing CI with a
    reviewer pending is ``(me, teammates)`` where Next reads "Fix / re-run CI"
    (you). ``validated`` and ``now`` are accepted so both functions take the same
    arguments; neither changes the set (a no-PR branch is on you either way,
    and nothing here waits out a clock).

    ========================  ===========================================
    fact                      blocked on
    ========================  ===========================================
    no PR                     me (Review, Open PR, Personal review)
    merged, review comments   me (Acknowledge)
    merged / closed           nothing (Done), whatever else holds it
    merge conflicts           me
    changes requested         me
    CI failed                 me
    CI waiting for approval,  me
    a required check not run
    CI running                ci
    draft                     me (Review, Publish PR in GitHub), teammates
                              while it is being published
    open, not approved,       me (Post / Bump in Slack), teammates while
    Slack configured          it is being posted
    open, review requested,   teammates
    not approved
    open, no review           me (Request review), unless a post that asks
    requested yet             for one is on its way
    approved, parent PR not   me when the parent's own next action is
    merged                    yours, else teammates (Blocked on <parent>)
    approved, nothing else    me (Merge)
    in the way
    a pending question for    me (Deciding)
    you (``deciding``)
    a live interactive claim  agent, and not me: the agent has the work
    an autonomous agent run   autonomous, unless an interactive agent or a
                              person has claimed it too (as in Next)
    ========================  ===========================================

    The facts co-occur (a PR with failing CI and a requested review is on me
    and on teammates; with CI running and a requested review it is on ci and
    on teammates). An autonomous agent run adds its own blocker without erasing
    the rest. A live interactive claim takes the work from you: it replaces
    ``me`` with ``agent`` and leaves the other facts (ci, teammates): an agent
    fixing CI leaves ``(agent)``, where Next reads "With an agent" (a pending
    question for you keeps ``me``). An approved PR whose parent is unmerged is
    blocked on the parent even while its own CI runs (Next shows "Waiting on CI"
    first). Merge counts only when nothing else is in the way. A merged / closed
    PR is blocked on nothing (a claim on it is ignored), except Acknowledge, which is on me.
    ``parked`` (an open or draft PR, or none yet) replaces ``me`` with
    ``parked`` and leaves the rest, unless a pending question for you keeps
    ``me`` (it breaks through the park)."""
    if status.pr is PrState.NONE:
        found: set[Blocker] = {BLOCKER_ME}
    elif status.pr is PrState.MERGED and unacknowledged_comments:
        return (BLOCKER_ME,)
    elif status.pr in (PrState.MERGED, PrState.CLOSED):
        return ()
    else:
        found = _open_pr_blockers(status, parent, slack)
    if claimed:
        # The agent has the work: nothing waits on you for it (a question it
        # asked you, below, still does).
        found.discard(BLOCKER_ME)
        found.add(BLOCKER_AGENT)
    if parked and not deciding:
        found.discard(BLOCKER_ME)
        found.add(BLOCKER_PARKED)
    if deciding:
        found.add(BLOCKER_ME)
    if autonomous and not claimed:
        found.add(BLOCKER_AUTONOMOUS)
    return tuple(kind for kind in BLOCKER_ORDER if kind in found)


def _open_pr_blockers(
    status: BranchStatus, parent: ParentContext | None, slack: SlackContext | None
) -> set[Blocker]:
    """What an open or draft PR is blocked on by its own state (see
    ``blockers``)."""
    found: set[Blocker] = set()
    if (
        status.has_conflicts
        or status.review is ReviewState.REVIEWED
        or status.ci in (CiState.FAILED, CiState.WAITING_FOR_APPROVAL, CiState.NOT_RUN)
    ):
        found.add(BLOCKER_ME)
    if status.ci is CiState.RUNNING:
        found.add(BLOCKER_CI)
    publishing = slack is not None and slack.publishing
    if status.pr is PrState.DRAFT:
        found.add(BLOCKER_TEAMMATES if publishing else BLOCKER_ME)
    elif status.review is not ReviewState.APPROVED:
        if slack is not None:
            if publishing:
                found.add(BLOCKER_TEAMMATES)
            elif not slack.posted or slack.bump_due:
                found.add(BLOCKER_ME)
        if status.review is ReviewState.REQUESTED:
            found.add(BLOCKER_TEAMMATES)
        elif status.review is ReviewState.NONE and not publishing:
            found.add(BLOCKER_ME)
    elif parent is not None and parent.pr is not PrState.MERGED:
        found.add(BLOCKER_ME if parent.next_who == WHO_YOU else BLOCKER_TEAMMATES)
    elif not found:
        found.add(BLOCKER_ME)
    return found

"""The single "what happens next on this branch, and who is it waiting on".

``next_action`` is a pure function of a branch's PR status and its stack
context. Rules are checked in priority order; the first that applies wins, so a
PR with conflicts *and* failing CI says "Resolve conflicts" (fix the thing
that blocks the others first).

========================  =========================  ======
condition                 label                      who
========================  =========================  ======
no PR                     Open PR                    you
no PR, validated          Personal review            you
merged, review comments   Acknowledge                you
merged / closed           Done                       none
merge conflicts           Resolve conflicts          you
changes requested         Address review             you
unresolved threads, all   Waiting for replies        others
last answered by you
less than a day ago,
CI not failed
unresolved threads, all   Fix / re-run CI            you
last answered by you
less than a day ago,
CI failed
unresolved threads        Resolve comments           you
CI failed                 Fix / re-run CI            you
open, not approved,       Post in Slack              you
not posted in Slack
open, not approved,       Bump in Slack              you
posted, nobody looked
for a day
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

"Waiting for replies" replaces "Resolve comments" while every unresolved thread's
last comment is yours (a bot's thread you answered counts) and the newest of
them is under ``REPLY_WAIT`` old: you replied, so nothing is left for you until
a reviewer answers. With CI failed it reads "Fix / re-run CI" instead (the
failure is still yours, and the threads are not what is left to do). It needs ``now``; a caller that gives none never sees
it. After ``REPLY_WAIT`` without an answer the PR reads "Resolve comments"
again. Replied is not resolved: the threads stay open on GitHub.

"Personal review" replaces "Open PR" for a branch a validate run has reviewed
(``validated=True``, see ``personal_review``): you read its diff and approve it,
which opens the PR. It needs no PR, so it never applies to a branch that has one.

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

#: Who-values in the order "needs me first" sorts them.
WHO_ORDER = [WHO_YOU, WHO_AGENT, WHO_AUTO, WHO_CI, WHO_OTHERS, WHO_NONE]

#: The values above as a type, for the API's wire models (a test keeps the
#: two in step).
type Who = Literal["you", "agent", "auto", "others", "ci", "none"]


# The rule identifiers a ``NextAction.kind`` can take (see the table above).
# ``timeline_lanes`` must give each one a timeline representation; a test checks
# that these are exactly the kinds ``next_action`` can return.
OPEN_PR = "open_pr"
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
KINDS = (
    OPEN_PR,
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
)

#: ``KINDS`` as a type, for the API's wire models (a test keeps the two in
#: step).
type NextKind = Literal[
    "open_pr",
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
    replies" (``None``: the PR never reads it)."""
    underlying = _underlying_action(
        status, parent, slack, validated, unacknowledged_comments, now
    )
    if underlying.kind in (DONE, ACKNOWLEDGE):
        return underlying
    if deciding:
        return NextAction("Deciding", WHO_YOU, DECIDING, would_be=underlying)
    if claimed:
        return NextAction("With an agent", WHO_AGENT, CLAIMED, would_be=underlying)
    if autonomous:
        return NextAction("Autonomous agent", WHO_AUTO, AUTONOMOUS, would_be=underlying)
    return underlying


def _underlying_action(
    status: BranchStatus,
    parent: ParentContext | None,
    slack: SlackContext | None,
    validated: bool = False,
    unacknowledged_comments: bool = False,
    now: datetime | None = None,
) -> NextAction:
    if status.pr is PrState.NONE:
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
    if (
        status.open_comments > 0
        and status.replied_at is not None
        and now is not None
        and now - status.replied_at < REPLY_WAIT
    ):
        # Nothing to resolve while the replies are waiting, but failing CI is
        # still yours to fix.
        if status.ci is CiState.FAILED:
            return NextAction("Fix / re-run CI", WHO_YOU, FIX_CI)
        return NextAction("Waiting for replies", WHO_OTHERS, AWAIT_REPLY)
    if status.open_comments > 0:
        return NextAction("Resolve comments", WHO_YOU, RESOLVE_COMMENTS)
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

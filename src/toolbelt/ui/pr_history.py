"""A PR's state over time, replayed from GitHub's timeline events.

``replay`` turns a PR's events into the flags holding after each one (draft,
waiting for a reviewer, approved, changes requested, CI running / failing /
passed). The PR, Review and CI lanes draw their spans from it
(``timeline_lanes``), and the aggregate view folds the same flags into each
task's Next (``aggregate.task_segments``), so a card and the aggregate cannot
disagree about what the PR looked like at any moment. Nothing here does I/O.
"""

from dataclasses import dataclass
from datetime import datetime

from toolbelt.git.stack.status import CiState, ReviewState
from toolbelt.ui import pr_activity as act
from toolbelt.ui.pr_activity import PrFacts, TimelineItem


@dataclass(frozen=True)
class Flags:
    draft: bool = False
    #: A review request is outstanding and the PR is not a draft.
    waiting: bool = False
    approved: bool = False
    #: A reviewer's latest review (not dismissed or superseded by an
    #: approval) requests changes.
    changes: bool = False
    failing: bool = False
    running: bool = False
    #: The head commit's checks completed and passed.
    passed: bool = False
    #: The head commit's checks passed but CI is not whole (see
    #: ``PrFacts.head_ci_gap``); then ``passed`` is false.
    ci_gap: CiState | None = None

    def ci(self) -> CiState:
        """The CI state these flags amount to."""
        if self.failing:
            return CiState.FAILED
        if self.running:
            return CiState.RUNNING
        if self.ci_gap is not None:
            return self.ci_gap
        return CiState.SUCCESS

    def review(self) -> ReviewState:
        """The review state these flags amount to (changes requested wins over
        an approval, which wins over a pending request)."""
        if self.changes:
            return ReviewState.REVIEWED
        if self.approved:
            return ReviewState.APPROVED
        if self.waiting:
            return ReviewState.REQUESTED
        return ReviewState.NONE


_CI_DONE = "ci_done"  # a synthetic event: a commit's checks completed


def ci_result(rollup: str | None) -> str:
    if rollup is None:
        return ""
    if rollup in act.CI_FAILED_ROLLUPS:
        return "failed"
    return "success" if rollup == "SUCCESS" else "pending"


def replay(
    facts: PrFacts,
    *,
    review_now: str,
    until: datetime,
) -> list[tuple[datetime, Flags]]:
    """The PR's flags after each event, in time order (the state holding from
    that time until the next entry). ``running`` and ``failing`` follow
    ``act.commit_ci_phases``; an approval that is no longer standing now
    (``review_now``) ends at the next push. Events after ``until`` are
    ignored."""
    items = [item for item in facts.items if item.time <= until]
    done = facts.state in ("MERGED", "CLOSED")
    # An approval that is no longer standing now ended at the next push.
    stale_on_push = not done and review_now not in ("approved", "")
    toggles = [
        item
        for item in items
        if item.kind in (act.READY_FOR_REVIEW, act.CONVERTED_TO_DRAFT)
    ]
    draft = toggles[0].kind == act.READY_FOR_REVIEW if toggles else facts.is_draft

    # Each commit's checks completing is an event of its own.
    synthetic = [
        TimelineItem(time=item.ci_done, kind=_CI_DONE, actor="", oid=item.oid)
        for item in items
        if item.kind == act.COMMIT
        and item.ci_done is not None
        and item.time < item.ci_done <= until
    ]
    events = sorted([*items, *synthetic], key=lambda item: item.time)

    pending: set[str] = set()
    approvers: set[str] = set()
    changes: set[str] = set()
    failing = False
    running = False
    passed = False
    #: Whether the head commit's checks fail / pass once they complete.
    fails_when_done = False
    passes_when_done = False
    #: ``facts.head_ci_gap`` while the head commit is the latest one seen.
    ci_gap: CiState | None = None
    head: str | None = None
    points: list[tuple[datetime, Flags]] = [(facts.created_at, Flags(draft=draft))]
    for event in events:
        who = event.subject or event.actor
        if event.kind == act.READY_FOR_REVIEW:
            draft = False
        elif event.kind == act.CONVERTED_TO_DRAFT:
            draft = True
        elif event.kind == act.REVIEW_REQUESTED:
            pending.add(who)
            changes.discard(who)  # asked again: the PR waits for their review
        elif event.kind == act.REVIEW_REQUEST_REMOVED:
            pending.discard(who)
        elif event.kind == act.REVIEW:
            pending.discard(who)
            if event.detail == "approved":
                approvers.add(who)
                changes.discard(who)
            elif event.detail == "requested changes":
                approvers.discard(who)
                changes.add(who)
            elif event.detail == "review dismissed":
                approvers.discard(who)
                changes.discard(who)
        elif event.kind == act.COMMIT:
            if stale_on_push:
                approvers.clear()
            result = ci_result(event.ci)
            phases = act.commit_ci_phases(result, event.time, event.ci_done)
            first = phases[0].kind if phases else ""
            running = first == "running"
            failing = first == "failing"
            fails_when_done = len(phases) > 1 and phases[1].kind == "failing"
            passes_when_done = result == "success"
            ci_gap = (
                facts.head_ci_gap
                if passes_when_done and event.oid == facts.head_oid
                else None
            )
            passed = passes_when_done and not running and ci_gap is None
            head = event.oid
        elif event.kind == _CI_DONE:
            if event.oid == head:
                running = False
                failing = fails_when_done
                passed = passes_when_done and ci_gap is None
        else:
            continue
        points.append(
            (
                # A commit can predate the PR; the state holds from its
                # creation.
                max(event.time, facts.created_at),
                Flags(
                    draft=draft,
                    waiting=bool(pending) and not draft,
                    approved=bool(approvers),
                    changes=bool(changes),
                    failing=failing,
                    running=running,
                    passed=passed,
                    ci_gap=None if running or failing else ci_gap,
                ),
            )
        )
    return points

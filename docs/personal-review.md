# Validate, personal review, publish

A task (a tracked branch) goes from "work done" to "PR open for review" in three
steps. Nothing here is inferred or automatic: you decide when a branch
is ready, and no PR or CI is involved until you approve.

```
Review  --every file acknowledged-->  Open PR  --Validate-->  (agent run)  -->  Personal review  --every file approved-->  PR open
```

**Review comes first.** The branch's Next is **Review** (kind `review`, who:
you; a link to the Review view) until every file of its diff is acknowledged
([review progress](diff-review.md#review-is-the-gate-before-a-pr-is-opened-or-published)),
for a branch with no PR and for a draft PR alike (a draft then reads Publish PR
in GitHub, as before). Validate stays an optional agent step; the human gate is
the finished review, and the per-file approvals below do not bypass it.

## 1. Validate

The **Validate** button is in the card's *Autonomous agent* slot while the task
has no PR. It starts an autonomous agent run by hand, on the task's worktree.
The run does what the `validate` skill does: a production-quality review of the
branch's diff against its parent (`git diff <parent>...HEAD`) across code
quality, performance, security, maintainability, tests and operations, ending
with a numbered list of issues and whether it would approve. It is read-only: it
may run the tests, but it must not edit, commit or push, and it is not given the
`Edit` and `Write` tools.

`validate` is its own job, not a next action (`limits.TRIGGERS` is unchanged;
`limits.VALIDATE`), so the dispatcher never starts it. Its rules are
`eligibility.validate_blocker`, not the PR-driven ones:

| Reason | |
| --- | --- |
| has PR | the task already has a PR (any state): validate runs before one |
| working | a run is already on the task |
| deciding | an agent asked a question about the task: answer it first |
| claimed | a person, or an interactive agent session, holds the task |
| no worktree / dirty / busy | the worktree must exist, have no uncommitted changes, and not be mid-merge or mid-rebase |
| task spend / runs per day | `task_usd_per_day`, `task_runs_per_day` |
| global spend, signed out | the same limits as every agent |

It ignores the "Autonomous agents" and "Start runs" switches, the screen, how old
the branch is, and the back-off: you pressed the button. The run is recorded in
`agent_runs` with trigger `validate`, uses the per-run dollar, turn and time
limits of [autonomous agents](autonomous-agents.md), and ends with a **result**
(`agent_runs.result`): `pass` when the agent would approve, `fail` when it would
ask for changes (from the `verdict` of its final JSON line). A refusal appears
on the card as the run's `start_error`. A run that asks you a question ends as
*waiting for you* and is resumed with the answer like any other
([decisions](decisions.md); resuming needs the agents switches on).

## 2. Personal review

When a validate run **succeeds** (not failed, timed out, capped or stopped), no
question is pending and the review is finished, the task's Next becomes **Personal review** (kind
`personal_review`, who: you), replacing **Open PR**. A pending question still
reads **Deciding** first. The pass/fail result does not decide this: a `fail`
means the agent would ask for changes, and you read its summary and decide. The
task stays in personal review until its PR exists; Jira stays "In Progress".

The card's **Review progress** slot shows how much of the branch's diff is acknowledged (see [diff review](diff-review.md#review-progress-on-the-branches-tab)); it is there for every branch, validated or not. The card's Next is a link to the **Review** view of the branch against its
parent. Above the diff, the personal review bar shows the run's result, how many
files are approved, and for the file you have open: **Approve `<file>`** and
**Request changes** (a note is required). **Approve all** approves every file's
current diff. The file list marks each file ✓ (approved) or ✎ (changes
requested).

**A decision is for one file and the hash of that file's own diff**, not for a
commit (`file_approvals`: task, path, hash, state, note, time). The hash is
`git patch-id --stable` of the file's patch between the parent and the head,
with its status and paths (`RevisionPair.file_diffs`). So:

| Change | Approval |
| --- | --- |
| a commit that does not touch the file | kept |
| a rebase onto a moved parent that leaves the file's diff identical | kept |
| the trunk base read as `origin/<trunk>` instead of a stale local one (see [the Review view's base](diff-review.md)) | kept for every file whose own diff is the same |
| any edit that changes the file's diff | dropped (unreviewed) |
| the file leaves the diff | dropped out |
| a file enters the diff | starts unreviewed |
| a rename | one file, as git's rename detection says |

The page sends the hash it showed; a decision for a diff that has changed since
is refused ("reload it"). The task is approved when **every file of its current
diff is approved** (an empty diff is not). A request for changes to one file
blocks only that file: the task stays in personal review.

The Review view's **summary panel** (see [diff review](diff-review.md#comments-and-a-verdict))
extends this without a new endpoint family: you can comment on lines of the diff (each comment goes to an agent to answer),
and **Request changes** there goes through the same
decisions as the bar above, with the panel's summary and the comments composed
into the note (`path:line: text`, one per comment). **Acknowledge all files**
there only marks every file acknowledged (see diff review): it submits no
verdict. Request changes goes to each file that has comments, or to the file in view
when none has one. The comments are cleared once the verdict is recorded. The
decisions are still per file and per diff hash; the comments are only text in the
note.

## 3. Publish

Approving the last unapproved file (or **Approve all**) opens the PR for review
in the background, once the branch's review is finished too. If it is not, the
approval is refused ("Every file is approved, but the review is not finished:
..."), the approvals stay recorded, and approving again after the rest is acknowledged
opens the PR. The PR opens in the background (the Next reads *Opening PR…*, the outcome comes through the
live stream, a failure is the card's notice, and **Approve all** again retries).
`personal_review.open_pr`:

1. `git push -u origin <branch>` (never forced);
2. `gh pr create --base <parent> --head <branch> --fill` (not a draft).

The PR's lookup is refreshed at once, so the card moves on to the PR's own
rules (`Post in Slack`, `Request review`, ...). The PR link is recorded in the
stack database by the next sync, as for any PR.

**Slack.** By default the PR then reads **Post in Slack**, with the dialog that
shows the message for you to confirm, exactly as in [slack posts](slack-posts.md).
With *Post in Slack once it is open* ticked on the decision that completes the
approval, toolbelt drafts the same message and posts it straight away, as if you
had pressed Post in that dialog. If Slack is not configured or the post fails,
the PR is still open and the card says so.

## What is recorded

| Input | Recorded in | Read by |
| --- | --- | --- |
| a validate run and its result | `agent_runs` (`trigger = 'validate'`, `result`) | `personal_review.validated_since` |
| your decision on a file | `file_approvals` | `personal_review.file_reviews` |

A task is *validated* from the end of its first succeeded validate run until its
PR exists. That is the `personal_review` lane (a *Validated* span, plus a *file
approved* / *changes requested* marker per decision), which
`aggregate.task_segments` replays so the aggregate view and the card's "next"
lane show Personal review too ([timeline lanes](timeline-lanes.md)). Whether a
file is approved depends on the branch's current diff, so it is read from git
when the Review view asks, not stored on the card. The agent lane's span for a
validate run carries its result in the tooltip.

## Not included

Triggering validation automatically, inferring that a branch is ready, and CI.
A comment's lines are not kept with a decision: they are in its note.

# Autonomous agents

While `tt ui` runs, toolbelt can start an agent on a task as soon as its PR
needs one of three things an agent can do: **resolve merge conflicts**,
**resolve review comments**, or **fix failing CI**. The agent works in the
task's own worktree with the Claude Agent SDK, which uses Claude Code's login:
its spend counts against the same account limits as an interactive session.

Nothing runs until you turn it on, in two steps in the **Agents** view:

1. **Autonomous agents: on.** Every few seconds toolbelt decides, for each
   task whose next action is one of the three, whether an agent may take it,
   and why not when not. This is a *dry run*: nothing is started.
2. **Start runs.** Only then does an agent start, on every task that may be
   taken. Runs do not queue behind each other: each works in its own task's
   worktree and holds the task with a claim. When several start in one pass each
   is decided again after the one before it started, so the spend limits count
   it.

Both switches are stored (`stacks.db`, `settings`) and off by default.

## When an agent may take a task

Checked in this order; the first that fails is the reason shown on the task's
card (with when it clears, if it clears by itself):

| Reason | |
| --- | --- |
| agents off | the first switch |
| PR not open | merged and closed PRs are left alone |
| working | a run is already on the task: it shows under "An agent is on these", whatever else its run changes (a dirty worktree) |
| deciding | an agent asked a question about the task (or its answer is waiting for the run to be resumed): answer or delete it first, see [decisions](decisions.md) |
| parked | the branch is parked (see [parking](parking.md)): the dispatcher starts no run on it and no answered question is resumed until the park ends (its time, its awaited branch, a pending decision or its own PR merging) or you unpark it. "Run an agent anyway", a message to a run and a review comment still work |
| draft | agents only work on PRs that are ready for review; a draft is left to you, and sits under "No agent is on these" |
| inactive | the branch was not committed to within 3 working days (weekends do not count) |
| claimed | a person, or an interactive agent session, holds the task |
| no worktree / dirty / busy | the worktree must exist, have no uncommitted changes, and not be mid-merge or mid-rebase |
| thrash | 3 or more reviews by bots, or CI failed on 3 or more commits: left to you |
| runs per commit / per day, spend per day | per-task limits |
| global spend | the daily and monthly dollar limits for all agents |
| signed out | `claude auth status` says it is not signed in |
| screen asleep / locked | agents only run while you are at the laptop |
| back-off | a pause after a task's run |

### Bots' comments are picked up whatever the card says

An open PR (not a draft) with unresolved review threads that a bot started
(Copilot and similar, or an AI-written comment under a person's login, see
[comment authors](comment-authors.md)) is an agent's to resolve even when the
card's Next is something else: "Approve CI run", "Waiting on CI", "Waiting for
review" or "Merge". The card's Next does not change; its Agent section reads
"Resolve comments" with the reason an agent is not on it, or that one may start.
Conflicts and failing CI still come first when they are the Next. Every reason
in the table above holds back this work too: a question you have not answered
(deciding), a dirty or mid-merge worktree, no worktree, a claim, thrash (3 or
more bot reviews, or CI failed on 3 or more commits) and the limits.

### All of a branch's issues go to one run

A branch can have several issues at once: merge conflicts, a bot's unresolved
comments, failing CI. The dispatcher gathers every one of them before it
starts (`eligibility.agent_issues`) and starts **one** run that is told about
all of them, in this order: conflicts, then comments, then CI. The decision's
`trigger` is the first of them (what the run is recorded under and what the
per-commit limit counts); `issues` lists all. The agent makes every fix first
and saves once, and for an issue it cannot fix (a CI failure the diff did not
cause and the repo does not own, say) it follows that issue's rules once, says
why in its report (`needs_human`) and goes on to the rest, instead of looping on
it. So a CI failure no agent can fix does not use up the run budget before the
bot comments are reached. The card, the Agents view and the run dialog show
every issue a run covers ("Resolve comments + Fix / re-run CI"). Limits and
thrash are counted per run, as before. A branch whose only trouble is one thing
(CI alone) behaves exactly as before.

A branch whose CI keeps failing is still held back as a whole by the thrash
guard. Nothing yet records that an earlier run reported a failing CI as not
fixable, so a CI failure alone is not skipped for that reason; that would need
the run's `needs_human` stored.

### When GitHub cannot be asked

A task whose PR lookup fails (GitHub rate limited or down) is normally left
undecided, because an agent must not act on a status that may be out of date.
Merge conflicts are the exception: resolving them is local git and a plain
push, and the run checks the conflict itself and does nothing when there is
none, so a task whose saved lookup says it conflicts is decided on that lookup.
The card says the decision is from a saved lookup of N minutes ago and no longer
reads "Can't check GitHub" for that task. Fixing CI and resolving comments need
a fresh lookup and wait for one.

### Running one by hand

With "Start runs" off, a task nothing holds back reads "An agent could take this, but Start runs is off" and has a **Run an agent now** button.

A held-back task whose reason is one of parked, draft, inactive, thrash, runs per
commit / per day, spend per task per day, screen asleep / locked or back-off has
a **Run an agent anyway** button. It starts a run on that task right away, even
with "Start runs" off, and the run counts toward the limits like any other.
Everything else stays: a closed PR, a task someone holds, a missing, dirty or
mid-merge worktree, the global spend limits and signed out. If one of those is true the button says which.

A branch an agent holds reads **Autonomous agent** instead of **Needs me** (the
action it replaced is in the tooltip). An interactive claim on the same task
wins. A run that is working when the screen locks is allowed to finish, within
its time limit.

A **Validate** run is a fourth job, started only by hand on a task with no PR
(a review of the branch before it is published); see
[personal review](personal-review.md).

## All agent definitions

The **Agents** view ends with "All agents": one card per kind of agent toolbelt
can run (the three PR jobs, validate, review comment, chat on a task, implement,
create ticket, propose, curate guidelines, classify comment authors, self review, act on a self finding). Each shows
what it does, what starts it (automatic, on demand or daily), the tools it may
use and whether it is read-only, its model and per-run caps, and its
instruction text, collapsed, where that is a fixed template (the `{...}` fields
are filled per run); an agent whose instructions are built per run says what
from instead. The list is `autonomous_agents/definitions.py`, served by
`GET /api/agents/definitions`; the tool lists, models and text are the ones the
runners use, so a new kind of agent is added there and nowhere in the web.

## Limits

Defaults are conservative; override any of them in `agents:` of
`~/.config/toolbelt/config.yaml` (see `autonomous_agents/limits.py`).

| | default |
| --- | --- |
| model | `claude-sonnet-5-5` (no escalation, no subagents); the comment-author classifier uses `classify_model`, `claude-haiku-5-5` |
| one run | $1.50, 40 turns, 15 minutes |
| one act run (`act_model`, `act_run_usd`, `act_run_turns`, `act_timeout_seconds`; each chat turn too) | $3, 120 turns, 45 minutes |
| one task | 2 runs of the same job per commit, 3 per 24 hours, $3 per 24 hours |
| all agents | $3 per 24 hours, $30 per month (separate from the account's own limit) |
| back-off | 10 minutes after a task's run |
| one chat turn | $0.50, 40 turns, 15 minutes (`chat_turn_usd`, `chat_turn_turns`, `chat_turn_timeout_seconds`) |

A run that reaches its dollar or turn limit ends as *hit its cap*; one that runs
past the time limit ends as *timed out* (and keeps the cost it had accrued).

## What an agent is told

`autonomous_agents/instructions.py` adapts the `pr-shepherd` skill for one
unattended PR: where a fix goes by the PR's state (critical on the branch, a
ready PR only if minimal, an approved PR always stacked; agents never get a
draft),
commit and push only with `toolbelt git save` (never plain git: it syncs the
stack, and a case toolbelt cannot handle is reported in `needs_human`, not
worked around), run the repo's checks before every save, never force-push, resolve conflicts
with `toolbelt git sync` and never abort them, the full flaky-CI protocol, and
careful review-thread rules (bot threads may be answered and resolved; a human's
thread is never resolved, and only a clear nit is replied to). A thread counts as
a bot's when a bot account started it, or when its first comment begins by saying
an AI wrote it under a person's account (for example "**Codex (AI) review:**" or
"🤖 AI-generated"): the card counts those as bot comments and the agent treats
them as its work. It ends with a one-line JSON report.

## What is recorded

* Each run is a row in `agent_runs`: the task, the trigger and every issue it
  was started for (`issues`), the head commit,
  state, turns, the SDK's own cost and tokens, the agent's summary or the
  error. Runs still marked running when `tt ui` stops are marked abandoned.
* While it works, a run holds a claim file (`auto.<run id>`, contract v2, see
  `task-claims.md`); the **Spend** view lists autonomous spend separately, and
  an agent's session is left out of the interactive figures.
* A **Stop** button on a working run ends it as *stopped*.
* A run that asked the user a question ends as *waiting for you* (`deciding`)
  and is resumed with the answer: see [decisions](decisions.md).
* A run's **chat** shows its whole Claude session, read from the session
  transcript (`<projects>/<project>/<session id>.jsonl`) and filling in live
  while it works. See [Chat](#chat).
* On the task card, an **Agent** group holds the branch's interactive session
  and the autonomous agents' view of it: what an agent would do or why none is
  on it (with Run an agent now / anyway and Stop buttons), and the latest run
  with its conversation. A **Spend** group shows what the task has cost:
  interactive (estimated from transcripts) and autonomous (each run's own
  cost). The Agents view keeps the log of every run.

## Chat

A run's session is a chat: everything the harness wrote is shown (the prompt,
the agent's text and thinking, each tool call with its whole input and its
result, the session's setup such as environment, model, instructions and
budget, queued messages, the session's cost, subagent rows, compactions), and
a row toolbelt does not know is kept as an `other` entry with its JSON. The
server never clips text; the page folds what is long. `GET
/api/agents/runs/{id}/conversation` returns the session's header facts (job,
model, state, cost, turns, tokens, duration, worktree, PR, claim, stop reason,
one header per run of the session) and a window of entries (the last 200, or
`before=<index>` / `after=<index>`). The transcript is read incrementally (only
the lines written since the last look), and while a run works the server tails
it every half second and pushes the new entries as `run_conversation` events.

**Sending a message.** `POST /api/agents/runs/{id}/messages {text}` continues
the run's Claude session with the text as the next user turn. It is a new run
record (`resumed_from` links it to the session's latest run; no schema change:
a session is the runs that share `session_id`), in the same worktree, with the
job's own tool list and instructions (a validate run stays read-only), holding
a claim like any run, and its own caps (see Limits). It is a manual action
like "Run an agent anyway": "Start runs" off, a draft, an inactive branch, the
per-task limits, the screen and a closed or merged PR do not stop it. What
does: the session has a run working (409 at once, with the reason), no session
(a run that never started; a review comment on a branch with none starts one, see
`docs/diff-review.md`), a proposer run, and, answered after the 202 by a
`run_message_failed {run_id, reason}` event, someone else holding the task, a
missing or mid-merge worktree, signed out, or the daily or monthly dollar
limit of all agents. A dirty worktree is not refused: the session's own
earlier turns leave it dirty, and who made a change cannot be told. A chat turn
does not count as another try at the job (it has `resumed_from`) but its cost
counts toward the global dollar limits.

### Chat from a work item

`POST /api/work/{id}/chat {repo_id, text}` (see `docs/work-items.md`) starts a
session for a work item: a `work` run (a job of its own, treated like an
implement run for the model, tool list, caps and setting sources, but with no
PR to start from). Decisions:

- The worktree is made by the same machinery as a proposal's: a new branch
  off the repo's default branch, appended with the item id as its task key, so
  the task page and the branches page show it like any branch. No plain git.
- The run record keeps `work_item_id`. The run holds a `ref` claim on the
  item and a worktree claim, so the item shows as in progress and a branch the
  agent appends later (with `--task <item id>`) stays linked to the same chat.
  A continuation (`POST .../messages`) keeps the item.
- The first prompt is the item's title, description, dependencies (id, kind,
  title) and comments, then the optional text, else "Work on this task." The
  agent is told it can use `tt work` for the item (comment, create follow-ups,
  close).
- A start is refused up front like a manual run: agents off or a dollar
  limit, not signed in, or a checkout that cannot be branched from; a closed
  item or an unknown repo is `422`. The refusal that is known only after the
  `202` arrives as `work_failed` naming the item. The screen and the "Start
  runs" switch do not stop it.
- A chat is a session, so the item lists one chat per session (not per run),
  and a branch card shows the session's runs next to its own.

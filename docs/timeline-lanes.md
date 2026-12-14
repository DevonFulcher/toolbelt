# Lanes

A card shows one thing per source of status, twice: a **slot** with its latest
state, and a **timeline row** with its history, both under the same name and
in the same colour. A status *is* the latest state of its lane.

Every lane is a `Lane` in `src/toolbelt/ui/timeline_lanes.py`: `pr`, `review`,
`ci`, `git` (labelled Merge), `comments` (Review threads), `agent`, `claim`,
`slack`, `merge_queue`, `decision`, `personal_review`, `task` (tracker moves),
`jira`, `siblings` (other tasks' conflicts) and `next`. A lane holds:

- `label`: the slot's name and the row's.
- `events` (markers) and `phases` (shaded spans) its history draws, and
  `resting` states that are drawn as nothing ("No conflict"): a pill on the
  card, no row.
- `covers`: each status type it draws, mapping each value to the kinds that
  show it (`()`: shown by not drawing).
- `current(inputs)`: the lane's latest phase for a live branch (a
  `LaneState`: kind, label, detail). The card's slot is a pill with that
  label in the tone of `catalog.lane_phases[kind]`.
- `history(ctx)`: what `tt ui` recorded (the stack database), and
  `pr_history(pr)`: what GitHub's timeline of the PR says.

`current` and the history go through one table of kinds (`covers` and
`resting`), so the slot and the newest entry of the row cannot disagree.
For the observed lanes (`ObservedLane`: git, comments, ci) a single
`observe(status)` is what the recorder stores and what `current` reads.

Where a state travels: `LoadedStatus.lane_states` (every lane the status
refresher or the claim, Slack, merge-queue and sibling trackers can answer) and
`BranchExtras.lane_states` (agent runs, the task's Jira status).

## Which lanes come from where

| Lane | History |
| --- | --- |
| pr, review | GitHub's timeline of the PR on every load (`pr_history.replay`): complete for old tasks, nothing recorded. `pr` also draws the working span before the PR, from the task's start. Review draws waiting, approved (ending at the first push after it when the approval no longer stands) and changes requested. |
| ci | GitHub's per-commit CI history (waiting on CI, failed, passed; `pr_activity.commit_ci_phases`). What `tt ui` saw (`status_transitions`, dimension `ci`) is the row only of a task whose PR is not known: GitHub's per-commit result is complete, and a re-run of a commit is not an event, so merging the two would double the spans. |
| git, comments | `status_transitions` (written by the status refresher when a lookup differs from the last one recorded; the first lookup records a baseline, so history starts when `tt ui` first saw the branch). GitHub has no event for either. |
| agent | `agent_runs` |
| claim | `claim_spans` (the claim kind and holder kind pick the span) |
| slack | `slack_posts` (matched to the branch by repo and PR number) |
| merge_queue | `merge_queue` (only while queued) |
| decision | `decisions` |
| personal_review | `agent_runs` (validate runs) and `review_verdicts` |
| task | `task_status_moves` (markers only; no slot) |
| jira | `task_status_histories` |
| siblings | none: whether two heads merge cleanly is recomputed whenever a head moves |
| next | none: folded from the other lanes (below) |

Every recorded item belongs to a task by its `task_id` (a branch name is
reused, a task id is not): the store resolves it from the tracked branch when a
row is written, and `agent_runs`, `decisions` and `claim_spans` carry it. Slack
posts belong to the task through its PR. A span still open when its task was
archived ends at the archiving. History is not backfilled: a lane that records
begins when it was first recorded.

## Adding a status

1. Add the status type (a `Literal` alias or enum) to `api_models.py` as usual.
2. Add its values to a lane's `covers` (the kinds that show each value, or `()`
   for "shown by not drawing", with a `resting` kind for the pill), adding the
   marker or span kinds to that lane, or a whole new `Lane` subclass with its
   `current` and `history`.
3. `pnpm --dir web gen:types`.

`tests/test_timeline_lanes.py` fails until step 2 is done: every status type
in `api_models` must be covered by a lane or listed in `NOT_TIMELINE_STATUS`
with the reason it has no lane. The wire's `LaneEventKind` / `LanePhaseKind`
and the client's `catalog.lane_events` / `catalog.lane_phases` are built from
the registry, so the card slot, the row (`web/src/logic/lanes.ts`,
`Timeline.tsx`) and the key need no per-kind code. Plain attributes (lines
changed, ages, the PR title, CI failure count, repo, branch) are not statuses
and stay ordinary slots.

Lanes reach the page in `BranchExtras.lanes`, rebuilt whenever the database
or a PR lookup changes (`PushedViews`).

## Next is a lane, and the aggregate view aggregates lanes

A task's status over time is its **Next** (`next_action.py`), the same one the
card shows. `aggregate.task_segments` runs `next_action` itself at every moment
something it reads changed, on the PR's replayed state (`pr_history.replay`)
plus the recorded lanes (conflicts, open review threads, working claims,
pending decisions, Slack posts, validated branches). The result is the "next"
lane: first on the card, and the status chart of the aggregate view. A new
Next rule is a new kind of the "next" lane (the registry test makes sure), and
the aggregate and the card both fold the same function.

## Blockers is Next's inputs seen as a set

Next is one winner of a priority list with a single `who`; a PR with failing CI
and a pending reviewer reads "Fix / re-run CI" (you) and says nothing of the
reviewer. **Blockers** (`next_action.blockers`, the same arguments as
`next_action`) is the set of everything a branch is blocked on: `me`, `agent`
(an interactive claim), `autonomous` (one of toolbelt's agent runs), `ci` and
`teammates`. They are not exclusive: failing CI with a reviewer requested is
`me + teammates`, CI running with a reviewer requested is `ci + teammates`, and
an autonomous run adds its blocker without erasing the others, but a live
interactive claim takes the work from you: it replaces `me` with `agent` and
keeps the rest (an agent fixing failing CI is `agent`; a question it asked you
keeps `me`). A merged or closed PR is blocked on nothing,
except Acknowledge (`me`). The full table is in the docstring of `blockers`;
Next and its `who` are unchanged, and the aggregate and finish estimate still
read `who`.

The "blockers" lane (`BlockersLane`, derived, nothing recorded) comes second on
the card. Its history is folded in the same replay as Next's
(`aggregate.task_moments` yields both), with one span per distinct set. A span
has the kind (and so the tone) of the first blocker of its set in
`next_action.BLOCKER_ORDER`, and the whole set ("Me + CI") as its detail on the
timeline and as its pill's text on the card. Blocked-on-a-parent is overlaid by
`aggregate.with_blocked_blockers` only where Next itself reads "Blocked on
parent" (the parent's state now is not recorded). The aggregate view draws no
layer for it (`aggregate_skip`): it counts the lanes the set comes from.

The **Branches** view's **Blockers** filter reads `LoadedStatus.blockers`
(`Row.blockers`): it matches the branches whose set includes the chosen kind
(Me, With an agent, Autonomous agent, CI, Teammates), or, for Done, the
branches with no blockers. A branch blocked on several things matches each of
those. The saved filters above the cards (Priorities = Me, With an agent,
Autonomous agent, Waiting on CI, Waiting on teammates, Done, and All to clear)
just set that filter, which is in the URL (`?blockers=me`). A branch the
filters leave out stays in its stack as a slim stub.

Every stacked card has a small collapse button at the right. Collapsing a
branch (a leaf too) turns it into the same slim stub, at its depth with its
rails, with an expand button; if branches are stacked below it, the stub also
says how many it stands for and, in chips, what they wait on (the Next lane's
who and label: needs you, with an agent, CI, ...). The collapsed ids are saved in
the browser (`tt-ui-folded`).

The aggregate view is an aggregation of the lanes:

- `Aggregate.lanes` has one layer per lane without an `aggregate_skip` reason
  (`siblings`, which records nothing, and `blockers`, a set of other lanes' states). Each layer is, per sampled instant,
  how many tasks in flight had a span of each kind of the lane, plus the times
  of its markers. The PR, Review and CI lanes come from GitHub's timeline of
  each PR (`lane_history.with_pr_lanes`), the same rows the card draws.
- `Aggregate.waiting_on` groups the "next" lane by who its next action waits on.
- `Aggregate.samples` are the instants everything is sampled at (every change
  of a task or lane) and how many tasks were in flight.
- "Blocked on a parent" needs the other tasks (`aggregate.with_blocked`): the
  card's lane and the aggregate's use the PR's base-branch changes
  (`PrFacts.base_changes`) the same way.
- Recorded lane history covers tasks that were tracked branches and begins when
  each source was first recorded; before that Next is what the PR's own
  timeline gives. The Slack rules apply from the first recorded post. It is
  joined to a task by `task_id`.

## The key ("?")

The "?" button on a card's timeline opens its key. The key is not written
anywhere: `Lane.legend()` yields one `LegendEntry` per span kind the lane can
show (kind, label, tone, meaning from its `Span`, and `drawn`: `False` for a
`resting` state, which is a pill on the card and has no bar). The catalog
carries it per lane (`LaneSpec.legend`) together with `derivation`, the text a
derived lane (Next, Blockers) sets to say how its spans come about instead of
being recorded. `Legend` in `Timeline.tsx` renders it with the same
`tone-<tone>` class the bars use, adds the weekday/weekend decoration
(`DAY_GRID_KEY`, beside the `DayGrid` that draws it) and the list below.
Events are not drawn, so the key has no entries for them.
`tests/test_timeline_lanes.py` fails when a lane's key and its phases and
resting states differ, or when the catalog's key differs from the lane's.
Whether the key is open is local to the card's timeline.

## Not on the timeline

`NOT_REPRESENTED` in `timeline_lanes.py` lists what is deliberately absent and
is shown in the key: comment threads opening or resolving (GitHub has no
event), a PR becoming conflicting, CI progress between commits, individual
commits and force pushes (the CI lane shows what each push's checks did),
stale approvals, the history of being blocked on a parent, conversation
comments.

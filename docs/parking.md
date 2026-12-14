# Parking

Parking sets a branch aside: what waits on you is not yours until a time passes
or another branch is merged. Parking changes only whose
turn it is. CI, the PR and reviewers carry on as before. Autonomous agents do
not: the dispatcher starts no run on a parked branch (reason `parked`, "This
branch is parked until ...: unpark it or wait"), and does not resume an answered
question, until the park ends. What you start yourself still works: **Run an
agent anyway**, a message to a run and a review comment.

## What a parked branch looks like

- The card's **Next** reads **Parked** (nobody's turn: `who` is `none`) with
  the condition ("until Mon 9:00", "until <branch> is merged")
  and the note you gave. The action Parked replaced is its tooltip, as it is for
  "With an agent". An **Unpark** button ends the park. A branch that an agent has
  claimed (or an autonomous agent holds) reads "With an agent" as before: you
  are working with it, so the park stays on the card as a chip and ends nothing.
- **Blockers**: `parked` replaces `me`. The rest of the set (`ci`, `teammates`,
  an agent) is untouched, so a parked PR whose CI is running is `parked + ci`.
  The **Priorities** saved filter (`blockers=me`) leaves it out, and the
  **Parked** saved filter (`blockers=parked`) lists parked branches, with a count
  in the rollups.
- A chip on the card says when and why it unparks. A park that was cut short
  says so on the next card.

## Parking a branch

The Task box on a card has a **Park** button (a parked card has **Unpark**
there too). It opens a dialog:

- **Until a time**: quick picks (tomorrow 9am, next Monday 9am, in 1 week) or
  a date and time (your time zone).
- **Until a branch is merged**: pick a tracked branch. It counts as merged
  when its PR is merged or closed, its tracker status is done
  (`DONE_TASK_STATUSES`), or it was removed after its PR merged. The dialog
  sends the `task_done` kind. The `pr_merged` kind (the awaited branch's PR
  merged) is still accepted by the API and honoured for parks already stored,
  but the dialog no longer offers it.
- An optional **why**, shown on the card.

Parking is a quick action (a write of a few milliseconds): the button is
disabled and says "Parking…" while the request is out, there is no background
work, and the card changes through the live stream like any other.

## When a park ends

`ParkingFeed` (`src/toolbelt/ui/parking.py`) runs whenever `tt ui` does, browser
or not. Every tick it asks `end_reason` about each active park, from what the
app already has in memory (the status lookups, the tracker's last answers, the
pending decisions): it ends the parks that are over and the card is re-derived
and pushed (a `claims` event, the one a claim uses).

| Ends because | `ended_reason` |
| --- | --- |
| You pressed Unpark, or parked the branch again | `unparked` |
| The time passed | `time` |
| The awaited PR merged (its branch landed or its PR reads merged) | `pr_merged` |
| The awaited branch is merged (see above) | `task_done` |
| An agent asked you something about the branch (a pending decision) | `deciding` |
| The parked branch's own PR merged or closed | `done` |

Merge conflicts, failing CI and requested changes do **not** end a park. They
show as a **needs you** chip on the parked card (the action Parked replaced, in
red), because a park is "don't ask me yet", not "do not tell me the PR is
broken". The default can be changed in `end_reason`: add the condition there
and it ends the park instead. A pending decision does end it: an agent that
cannot go on until you answer would otherwise sit behind a card you chose not
to look at.

The PR and branch conditions are read from the status lookups the app keeps in
memory, so they are as fresh as those (the refresher polls while a page is
open). A park whose awaited branch was removed from the stack without its PR
merging stays until you unpark it.

## Where it is kept

The `parks` table of the stack database (`StackStore`). A row is a park of a
task (by `task_id`, not the branch name), with its condition, note, when it
began and when and why it ended. Rows are never deleted: the ended ones are the
history.

## Work items

A work item (`w-6`, see `docs/work-items.md`) can be parked from the CLI:
`tt work park w-6 --until 2027-01-04T09:00 --why "note"`, and `tt work unpark
w-6`. This is separate from the branch parks above: work items live in
`work.db`, not the stack database, so the park is a `work_park` row there
(time condition only; it ends at the time or on unpark, with no feed involved).
`tt work list` and `ready` leave parked items out unless `--parked` is given.
The Tasks tab does not show parks yet.

## History

The `park` lane (`timeline_lanes.ParkLane`) draws each park as a span from when
it began to when it ended. `aggregate.task_moments` reads the same spans, so
Next and Blockers over time show Parked and `parked` for them, like a pending
decision shows Deciding.

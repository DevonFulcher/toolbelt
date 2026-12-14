# Parking

Parking sets a task aside: what waits on you is not yours until a time passes,
another task's PR merges, or another task is done. Parking changes only whose
turn it is. CI, the PR, reviewers and agents carry on as before.

## What a parked task looks like

- The card's **Next** reads **Parked** (nobody's turn: `who` is `none`) with
  the condition ("until Mon 9:00", "until #123 merges", "until <task> is done")
  and the note you gave. The action Parked replaced is its tooltip, as it is for
  "With an agent". An **Unpark** button ends the park. A task that an agent has
  claimed (or an autonomous agent holds) reads "With an agent" as before: you
  are working with it, so the park stays on the card as a chip and ends nothing.
- **Blockers**: `parked` replaces `me`. The rest of the set (`ci`, `teammates`,
  an agent) is untouched, so a parked PR whose CI is running is `parked + ci`.
  The **Priorities** saved filter (`blockers=me`) leaves it out, and the
  **Parked** saved filter (`blockers=parked`) lists parked tasks, with a count
  in the rollups.
- A chip on the card says when and why it unparks. A park that was cut short
  says so on the next card.

## Parking a task

The Task box on a card has a **Park** button (a parked card has **Unpark**
there too). It opens a dialog:

- **Until a time**: quick picks (tomorrow 9am, next Monday 9am, in 1 week) or
  a date and time (your time zone).
- **Until a PR is merged**: pick a tracked branch with an open PR.
- **Until a task is done**: pick a tracked task. Done is the task's PR merged
  or closed, or its tracker status done (`DONE_TASK_STATUSES`).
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
| You pressed Unpark, or parked the task again | `unparked` |
| The time passed | `time` |
| The awaited PR merged (its branch landed or its PR reads merged) | `pr_merged` |
| The awaited task is done | `task_done` |
| An agent asked you something about the task (a pending decision) | `deciding` |
| The parked task's own PR merged or closed | `done` |

Merge conflicts, failing CI and requested changes do **not** end a park. They
show as a **needs you** chip on the parked card (the action Parked replaced, in
red), because a park is "don't ask me yet", not "do not tell me the PR is
broken". The default can be changed in `end_reason`: add the condition there
and it ends the park instead. A pending decision does end it: an agent that
cannot go on until you answer would otherwise sit behind a card you chose not
to look at.

The PR and task conditions are read from the status lookups the app keeps in
memory, so they are as fresh as those (the refresher polls while a page is
open). A park whose awaited task was removed from the stack without its PR
merging stays until you unpark it.

## Where it is kept

The `parks` table of the stack database (`StackStore`). A row is a park of a
task (by `task_id`, not the branch name), with its condition, note, when it
began and when and why it ended. Rows are never deleted: the ended ones are the
history.

## History

The `park` lane (`timeline_lanes.ParkLane`) draws each park as a span from when
it began to when it ended. `aggregate.task_moments` reads the same spans, so
Next and Blockers over time show Parked and `parked` for them, like a pending
decision shows Deciding.

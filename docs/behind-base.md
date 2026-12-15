# Commits behind the base branch

A branch card shows **commits behind main: N** (the stack's own base branch
name, `master` where that is it) when the branch lacks N commits of
`origin/<base>`. It is hidden at 0. The tooltip says what a click does: **Merge
main into this stack and push**.

## The count

`BehindBaseFeed` (`src/toolbelt/ui/behind_base.py`) runs while a page is open.
Every 5 minutes it runs `git fetch origin <base>` once per repo and base, then
`git rev-list --count <branch>..origin/<base>` for each tracked branch. The base
is the trunk the branch's stack hangs off (`stack_trunk`: the topmost recorded
parent, which is not a tracked branch). It is always `origin/<base>`, never the
local `main`, which can be stale. A failed fetch (offline) still counts against
the last fetched `origin/<base>`. The count is on the card's extras
(`BranchExtras.behind_base`), pushed with the other extras when it moves.

The Review view's files list uses the same fetch (`BehindBaseFeed.fetch_base`,
at most once a minute per repo and base) before it diffs a trunk base, so the
chip and the diff both read `origin/<base>` (see `docs/diff-review.md`).

A branch deeper in a stack counts against the trunk as well, so every branch of
a stack that has not taken the base's commits yet shows a count until a sync
flows them down.

## The click

`POST /api/sync-base` (`{"id": "<repo id>:<branch>"}`) runs
`toolbelt git sync --merge-base-branch` in the branch's worktree, in the
background, like set-parent and remove (see `docs/async-ui.md`). The command
merges `origin/<base>` into the top branch of the stack, flows it down the
parent merges and pushes; it writes to branches and to origin, which is why the
button says so. Its rules are the command's: a stack branch with no worktree, or
a merge conflict (which it stops on, leaving the merge in progress in that
worktree to resolve), is refused or stopped and the reason is the card's
`notice`.

| State | On the card |
| --- | --- |
| In progress | `syncing` on `behind_base`; the button is disabled and reads "Syncing…" |
| Failed | `notice` on `behind_base` under the button, which is enabled to try again |
| Done | the feed recounts (and refetches) the repo, so the chip disappears at 0 |

A second click while one runs, a branch being removed, an unknown branch or one
with no worktree answer `409` / `404` with the reason, shown on the card.

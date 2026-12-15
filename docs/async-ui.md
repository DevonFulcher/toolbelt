# Async UI

An action in the web page responds at once. Nothing makes the user wait on a
request to know whether something is happening.

- **Immediate feedback.** The button that was pressed is disabled and says what
  it is doing ("Starting…", "Posting in Slack…", "Merging…").
- **Slow work runs on the server, in the background.** Git, GitHub, Jira, Slack,
  starting an agent and merging all take seconds. The endpoint validates what is
  cheap to validate (the thing exists, it is allowed), marks it in progress and
  answers `202`; the work happens after the answer.
- **The outcome arrives through the live stream.** The card reads in progress,
  then done, or carries a note saying why it failed (and the button to try
  again). The request's own answer is never where the result is.
- **State that must survive a reload is on the server**, so a page opened in the
  middle of an action shows it in progress.

## How each slow action does it

| Action | In progress | Failure |
| --- | --- | --- |
| Post or bump in Slack (one message per channel) | `posting` on the PR's Slack info | `notice` on the PR's Slack info (a channel's or DM's failed post leaves the other messages' posts standing) |
| Publish PRs and post in Slack (any ready PRs, across repos) | `posting` on every selected PR's Slack info; a draft among them reads "Publishing PR…" and waits on others, like the no-post publish below. The server publishes each stack bottom first (stacks side by side), then posts one message per channel (or per reviewer's DM) once every PR of that message is published | `notice` on each PR's Slack info: a PR that fails to publish says why, the PRs above it in its stack say they were not published, and the PRs of its message (not posted) say so; other channels' messages still go |
| Publish a PR without a Slack post | `publishing` on the PR's Slack info; its Next reads "Publishing PR…" and waits on others, so the card leaves the Priorities saved filter (the publish is assumed to succeed) | `notice` on the same (the PR is then for Slack again) |
| Run an agent by hand | `starting` on the task's agent info | `start_error` on the same |
| Validate a task | `starting` on the task's agent info | `start_error` on the same |
| Approve a branch (opens its PR) | `opening_pr` on the task's validation info | `notice` on the same |
| Submit a review from the Review view | `submitting` on the branch's drafts (and a `review_submit` event, `started`) | a `review_submit` event, `failed`, with the reason shown on the review panel |
| Comment on the diff in the Review view (sent to the branch's agent) | the comment's `state` is `sending` (the box's button says "Sending…"), then `working` | `state` `failed` with the `error` on the comment, and Try again; `review_comment` events say each change |
| Tick Acknowledge on a file in the Review view | the box is ticked at once (the page's copy is the truth while the save is out) | a notice above the files; the server's marks come back |
| Merge, and merge when ready | `merging` on the PR's merge-queue info | `notice` on the same |
| Change a branch's stack parent | `setting` on the branch's parent info (in its card extras) | `notice` on the same |
| Merge the base branch into a branch's stack (commits behind) | `syncing` on the branch's behind-base info (in its card extras) | `notice` on the same |
| Remove a branch | `removing` on the branch's remove info (in its card extras) | `notice` on the same |

Quick actions (queueing a merge, taking it off the queue, acknowledging the
comments of a merged PR, the Agents switches)
answer in a few milliseconds and need no background work, but still disable their
button while the request is out.

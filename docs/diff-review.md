# Diff review

The **Review** view of `tt ui` shows what changed between two revisions of a
tracked repo (`base...head`: from where `head` forked off `base`, to `head`).
A base that is a tracked branch (the parent a stacked branch is diffed against)
is that local branch. Any other base is a trunk (`main`, `master`): it is read as
`origin/<base>` when git has that branch, never as the local trunk, which is
often stale (it is checked out in the primary worktree and nothing advances it),
so the diff matches GitHub's and the card's "commits behind" count. The files
list first fetches `origin <base>` (`BehindBaseFeed.fetch_base`, the fetch the
behind-base count uses, skipped if it ran in the last minute); a failed fetch
leaves the last fetched `origin/<base>`, and with no `origin/<base>` at all the
local branch is used. The review links and the progress numbers name the trunk
as `origin/main`; a link that still says `main` is read the same way.

Acknowledged files survive the move to `origin/<base>`: a file's mark is its old
and new blob ids, and a file's approval is the hash of its own diff, neither of
which depends on the base commit, so only a file whose own diff changed (the
trunk had touched it) is back to unacknowledged.

The page is laid out as a top bar (the branch, `N / M files acknowledged`, a
Split | Unified toggle), a file tree on
the left (directories nested, each file's `+added -deleted`, a mark on the one
in view and on acknowledged ones), and one card per file with its path, kind of
change and an **Acknowledge** checkbox. Each file is
[difftastic](https://difftastic.wilfred.dev)'s structural diff in a read-only
merge view. You can comment and give a verdict in the view itself (see
[Comments and a verdict](#comments-and-a-verdict)). A branch card's **review changes →** opens the view
for that branch against its parent.

**Acknowledge** marks are kept on the server (`review_viewed.db` in the state dir),
per repo, **head branch** and file *contents*: a file acknowledged on one branch is
not acknowledged on another (stacked branches share paths and ancestors, so a mark
or an acknowledged-at commit from a sibling would otherwise show a stale "changed since
acknowledged" diff). A new commit that changes the file clears its mark, an unrelated
commit or a rebase keeps it. Ticking the box shows at once and is saved in the
background (`PUT /api/review/viewed`, with the branch; a failure is shown above
the files and the server's marks come back). The summary panel's
**Acknowledge all files** acknowledges every file in one request
(`PUT /api/review/viewed/all`, on any branch with or without a PR; it posts
nothing; files already acknowledged keep their marks and acknowledged-at commit; the cards
do not collapse). A `review_viewed` event (repo and
branch) tells other open pages of that branch to read the marks again
(`GET /api/review/viewed?repo=&base=&head=`).

Marks kept per repo before marks were per branch, and those an older version of
the page kept in the browser's local storage (uploaded once by
`POST /api/review/viewed/import`), wait in a per-repo pool. A branch takes from
it, the first time its marks are read (by the Review view or the Branches
tab), only the marks made at the blob its own file has now (an acknowledged or an
un-acknowledged mark): a mark made at other contents was made on some other branch's
version of the file and is dropped for this branch. The branch's own marks
always win, and a branch takes from the pool once.

A file **starts acknowledged** (no mark counts as acknowledged) when it is a test file (a
`test` or `tests` word in its name or a directory), a deleted file, or an empty
file (no lines added or removed and not binary, such as a new empty
`__init__.py`): there is nothing to read in it. Un-viewing one keeps an
`unviewed:<blob>` mark so it is not marked again; an edit (its blob changes)
clears either kind. The rules are in `ViewedMarks` (`review_viewed.py`) and
`web/src/logic/reviewViewed.ts`; both are tested against the same table,
`web/src/logic/reviewViewedCases.json`.

## Review progress on the Branches tab

Every tracked branch whose PR has not landed or closed shows a **Review
progress** slot on its card (Task box, after the personal review slot): the
same `+added -deleted left`, progress bar and percent as the Review view's top
bar, for the branch against its parent (a stack root against `origin/<trunk>`), as
a link that opens the Review view. `BranchExtras.review_progress` carries the
numbers.

The server works them out in `ReviewProgressFeed`: the branch's changed files
(`RevisionPair.changed_files`, with blob ids and line counts) are kept by the
commit ids of the two tips (one `git for-each-ref` per repo finds them), so
only a branch whose head or base moved is diffed again, in the background, at
most three at a time; the marks (a few rows) are applied at each summary. A
branch whose files are not worked out yet reads "–" (or keeps the numbers of
its previous tips until the new ones are in). Ticking a file in the Review view
changes the card's numbers through the same `extras` event.

### Review is the gate before a PR is opened or published

A branch's review is **finished** when every file of its diff is acknowledged
(`review_viewed.review_finished`: each file acknowledged under the rules above, so
an empty diff, or only test, deleted and empty files, counts; 0 lines left).
Until it is, the card's **Next reads Review** (kind `review`, who: you) for a
branch with no PR (instead of Open PR or Personal review) and for a draft PR
(instead of Publish PR in GitHub), and the button opens this view on the
branch. Once it is finished Next goes back to those rules. A PR that is already
open is not held by it, and a draft with failing CI or conflicts still reads
Fix CI / Resolve conflicts first; its Publish PR button is hidden until the
review is finished.

The server enforces it, not only the card. `POST /api/slack/publish` (with or
without a Slack post) answers `409` with the reason ("The review is not
finished: 2 files (140 lines) not acknowledged yet...") for a draft whose review is
not finished, and the personal review's last approval does not open the PR
(see [personal review](personal-review.md#3-publish)). Both read the diff at the
branch's current tips and the current marks, not the card's last summary. A
branch whose diff is not worked out yet counts as not finished. The card
flips between Review and the rest when a mark, the branch's head or its PR
changes (through the same status events); the card timeline's history of Next
is not replayed with it: past spans read as before.

## Diff since reviewed

Ticking **Acknowledge** also records the branch head commit the file was acknowledged at
(on the server, beside the mark; un-viewing forgets it). When a later commit
changes the file, its mark is cleared (the card reopens, as above), and the
card says what happened since: *Changed since acknowledged · abc1234..def5678 (N
commits)*, with N the commits between the two that touch the file.

The **Branch | Since reviewed** toggle in the top bar (kept in the browser)
picks what such a file shows:

- *Branch*: the file against where the branch left its base, as before.
- *Since reviewed*: the file from the revision you acknowledged (that commit's version
  of it; a file that did not exist then is a new file) to the current head. The
  card's `+N -M` are the lines of that diff.

Every card's header says which pair it shows: `vs base` or `vs acknowledged abc1234`.
The button in the card's *Changed since acknowledged* line turns that one file to the
other diff, whatever the toggle says (until the page is reloaded). A file that
was not acknowledged, or reads as it did when acknowledged, always shows the base diff.
If the acknowledged commit is no longer on the branch's history (a rebase or
force-push rewrote it), the card says *Acknowledged revision no longer on the branch*
and shows the base diff.

The `+N -M left` counts, the progress bar and `N / M files acknowledged` stay against
the base: they say how much of the branch is acknowledged. In a diff since acknowledged the
old side is an earlier revision of the file, not the branch's base, so it takes
no comments (comments are kept against the base); comments already on the old
side are listed on the card. Hover and definitions on the old side read that
earlier revision.

`POST /api/review/since-viewed` takes the review's head commit and the
`(path, viewed commit)` pairs (only files whose contents changed since viewing)
and answers for each `changed` (with the file's change since, as a
`ReviewChangedFile`, and the commit count), `unchanged` or `gone`. The diff
itself is the ordinary `/api/review/file` request with the acknowledged commit as
`base`, so it is built by difftastic once and kept in the file cache like any
other (the cache key is the two commit ids and the file).

## Comments and a verdict

Click a line number in a file's diff, on the old or the new side, to write a
comment in a box under that line; shift-click another line number (or drag down
the numbers) to comment on the range between them. **Comment on file** in a
card's header comments on the file as a whole.

A comment is for an agent to answer, so it is sent as soon as it is written: the
server continues the branch's latest agent session with a message that names the
file, the side, the lines, quotes them and gives the comment, and asks the agent
to answer (and to change code only if the comment asks for it). It is the same
path as a message sent in a run's chat (a new run resumes the session, under the
same limits and refusals: signed out, a person holding the task, the dollar
limits). A branch no agent has worked on has no session, so its first comment
starts one: a new run (trigger `review`) in the branch's worktree, with the
agent's usual model and run limits, whose first message is the comment. The
checks are those of a message sent to a session, not the autonomous agents'
(thrash, CI state, a draft, the switches do not count): it is refused when the
branch has no worktree, a run is already working on the task, someone else
holds it, Claude is signed out or a dollar limit is reached, and the comment
fails with that reason. Later comments continue that session.

The comment shows under its line (the line is tinted) with where it is on its
way to an answer: *Sending…* (also while it waits for a run of the session in
front of it: a session takes one message at a time) or *Starting an agent…* (the
comment starts the branch's first session), *Agent working…*, then
*Answered* with the agent's reply (the run's summary) under it, or *Failed* with
the reason and **Try again**. **Dismiss** removes an answered or failed comment.
In the unified layout there is one editor, of the new side, so a comment on an
old line is listed on the file's card instead of under a line.

Comments are kept on the server (`review_comments.db` in the state dir), by repo,
head branch, file path, side, lines and the commit of that side, with how sending
went, so a reload keeps them. A comment found still *sending* after toolbelt
restarted reads as failed. When the commit has moved on and the file no longer
has those lines where the comment was written, it is marked *Outdated* (and
listed on the card, not under a line); it is never dropped.

A comment answers `202` and the work happens in the background; `review_comment`
events say each time one moved on (sent to a run, answered, failed) and the page
reads the comments again.

The panel at the top of the view is the review's summary: the comments by file
(click a line to jump to it), an overall summary, and the actions that say what
they are doing while the server works (`docs/async-ui.md`):

A review is a personal review: it is never posted to GitHub.

**Acknowledge all files** works on every branch, with or without a PR: it
acknowledges every file's current diff and posts nothing. **Request changes**
is only for a branch awaiting its [personal review](personal-review.md) (no PR
yet): it goes to the files with comments (or to the file in view when none has
one), the summary and that file's comments are the note. On a branch with a PR,
or one not awaiting its review, it is disabled and the panel says why.

A submit answers `202` and the work happens in the background. A `review_submit`
event says it `started`, then `done` (the comments are cleared) or `failed` (the
reason is shown on the panel and the comments stay, so it can be tried again). A
review on its way shows in progress after a reload.

The review threads already on the branch's PR
(author, text, resolved) are shown read-only under their lines, or on the file's
card when their line is gone.

## Speed

Opening the view lists the changed files (`git diff --raw` and `--numstat`,
one request that also resolves `base` and `head` to commits; later requests name
those commits). A file's diff is fetched, and its editor built, only when its
card is within about a screen and a half of the viewport, at most four at a time
and the newest wish first; a card scrolled past before its turn is cancelled,
and the server drops a request whose client has left before difftastic starts.
A collapsed or acknowledged card builds no editor. Language servers and their
checkouts start on the first hover or Cmd/Ctrl-click, never on opening.

The server keeps each file's serialized diff by (repo, old commit, new commit,
status, paths), which never changes, so scrolling back, reopening and
reloading cost a lookup (`FileCache`, 256 MB, least recently used first).
difftastic is the slow part (a large file takes about a second), so at most
four run at once and two requests for the same file build it once. The log
shows `review file <path>: git .. ms, difftastic .. ms, serialize .. ms`,
`built .. ms (.. ms queued)` or `cached`, and `review files: N files in .. ms`.

Hover shows what a language server says about the code under the pointer;
Cmd/Ctrl-click opens its definition below.

## Language servers

Hover and definitions come from language servers listed in
`~/.config/toolbelt/config.yaml`. Without a `review` section there is one, for
Python; a `language_servers` list replaces it, so list every language wanted.
A file with no server for its extension still gets the structural diff.

```yaml
review:
  language_servers:
    - language: python            # the LSP language id sent with each file
      extensions: [.py]
      command: [uvx, --from, basedpyright, basedpyright-langserver, --stdio]
      settings:                   # what the server is told when it asks for its settings
        python:
          pythonPath: ${repo}/.venv/bin/python   # ${repo}: the tracked repo's checkout
```

`settings` answers the server's `workspace/configuration` requests, by section
name (`python`, or dotted: `python.analysis`). The Python default points the
server at the repo's own `.venv`, so installed packages resolve (the
interpreter of the working tree, which may differ from the commit under
review).

## Why a checkout per revision

A language server reads its project from disk. Each revision (the old side is
the merge base, the new side is `head`) gets its own read-only copy, made with
`git archive` into a temp directory, with one server per language running on
it. This leaves the repo's own checkout, index and worktree list alone, can
show a revision that is not checked out, and is deleted when the server stops
(at most four run at once; the least recently used stops first). Files git does
not track (a `.venv`, `.env`) are not in the copy, which is why settings can
name paths in the repo's checkout through `${repo}`.

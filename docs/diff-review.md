# Diff review

The **Review** view of `tt ui` shows what changed between two revisions of a
tracked repo (`base...head`: from where `head` forked off `base`, to `head`).
The page is laid out like Crit: a top bar (the branch, `N / M files viewed`, a
Split | Unified toggle, a button that opens the branch in Crit), a file tree on
the left (directories nested, each file's `+added -deleted`, a mark on the one
in view and on viewed ones), and one card per file with its path, kind of
change and a **Viewed** checkbox. Each file is
[difftastic](https://difftastic.wilfred.dev)'s structural diff in a read-only
merge view. You can comment and give a verdict in the view itself (see
[Comments and a verdict](#comments-and-a-verdict)); **Review in crit** still
opens the branch in Crit. A branch card's **review changes →** opens the view
for that branch against its parent.

**Viewed** marks are kept in the browser, per repo and per file *contents*: a
new commit that changes the file clears its mark, an unrelated commit or a
rebase keeps it.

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
limits). A branch no agent has worked on has no session, so its comments fail
saying so; start a run on it first.

The comment shows under its line (the line is tinted) with where it is on its
way to an answer: *Sending…* (also while it waits for a run of the session in
front of it: a session takes one message at a time), *Agent working…*, then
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

| Branch | Approve | Request changes | Comment |
| --- | --- | --- | --- |
| awaiting its [personal review](personal-review.md) (no PR yet) | approves every file's current diff, the summary and comments are the note | requests changes to the files with comments (or to the file in view when none has one), the summary and that file's comments are the note | not offered |
| has a PR, or is not awaiting its review | disabled: the panel says why | | |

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
A collapsed or viewed card builds no editor. Language servers and their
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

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
comment in a box under that line; shift-click another line number to comment on
the range between them. **Comment on file** in a card's header comments on the
file as a whole. A comment is a *draft*: it shows under its line (the line is
tinted), can be edited and deleted, and stays until the review is submitted.
In the unified layout there is one editor, of the new side, so a draft on an old
line is listed on the file's card instead of under a line.

Drafts are kept on the server (`review_comments.db` in the state dir), by repo,
head branch, file path, side, lines and the commit of that side, so a reload
keeps them. When the commit has moved on and the file no longer has those lines
where the draft was written, it is marked *Outdated* (and listed on the card, not
under a line); it is never dropped.

The panel at the top of the view is the review's summary: the drafts by file
(click a line to jump to it), an overall summary, and three actions that say what
they are doing while the server works (`docs/async-ui.md`):

| Branch | Approve | Request changes | Comment |
| --- | --- | --- | --- |
| has an open or draft PR | a GitHub review, event `APPROVE` | `REQUEST_CHANGES` (needs a summary or a comment) | `COMMENT` (needs a summary or a comment) |
| no PR, awaiting its [personal review](personal-review.md) | approves every file's current diff, the summary and comments are the note | requests changes to the files with comments (or to the file in view when none has one), the summary and that file's comments are the note | not offered |
| neither | disabled: the panel says why, and the drafts are kept | | |

A submit answers `202` and the work happens in the background. A `review_submit`
event says it `started`, then `done` (the drafts are cleared; for a PR the review's
link is shown) or `failed` (the reason is shown on the panel and the drafts stay,
so it can be tried again). A review on its way shows in progress after a reload.

For a PR the server posts **one** review (`POST
/repos/{owner}/{repo}/pulls/{number}/reviews`, through the same GitHub client and
token as the status lookups, caller `review`) with `commit_id` the head commit the
page showed. Drafts on lines go in its `comments` (`line`, `side` `LEFT` for the
old side and `RIGHT` for the new, `start_line` for a range); drafts GitHub cannot
place (on a whole file, or outdated) are written into the review's body after the
summary. GitHub refuses a line that is not in the PR's diff, or your own PR's
approval; its message is the failure shown. The review threads already on the PR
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

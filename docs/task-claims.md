# Task claims

A *claim* says "this agent session is working on this task right now". `tt ui`
shows a claimed task as **With an agent** instead of **Needs me**, so what the
agents are on is not mistaken for work waiting on you.

Claims are **files**. The Claude Code integration and Codex hooks write them;
`tt` reads them (the UI, `tt task status`) and offers manual commands. The
integrations write the file contract below directly without starting `tt`.

## Who does what

| | integrations (writer) | `tt` (reader) |
| --- | --- | --- |
| Claim files `<holder>.json` | writes and heartbeats | reads; writes only `human.*` ones (`tt task claim`) |
| Revocations `revoked/<holder>.json` | reads its own before each write, drops what was revoked | writes (`tt task release`), deletes orphans (`tt task gc`) |
| Expired files | stops refreshing | ignores; `tt task gc` deletes |
| Which task a claim is about | names a worktree path or a ref | resolves it against the stack store and `git worktree list` |

## Contract v1

Directory: `$TOOLBELT_HOME/claims/` (`TOOLBELT_HOME` is the override the stack
store already uses, default `~/.toolbelt`; this is DATA, not config).

One JSON file per holder: `<holder>.json`. The holder is the agent session id,
plus `.<agent_id>` for a subagent; human/CLI holders are `human.<name>`.
Holder characters are `[A-Za-z0-9._-]` only. The `holder` field must equal the
file name without `.json` (a file that disagrees is ignored).

```json
{
  "version": 1,
  "holder": "<holder>",
  "kind": "agent",                // "agent" | "human" | "autonomous" (v2 only)
  "session_id": "<agent session id or null>",
  "agent_id": null,               // subagent id or null
  "link": "<provider session link>",                       // or null
  "state": "working",             // "working" | "idle" | "blocked"
  "started_at": "2026-10-12T20:00:00Z",
  "updated_at": "2026-10-12T20:00:30Z",
  "ttl_seconds": 180,
  "pid": 41234,                   // optional, with process_started_at: the writer's process
  "process_started_at": "2026-10-12T19:58:02Z",
  "claims": [
    {"kind": "worktree", "path": "/Users/devon/git/wt/toolbelt/my-branch", "touched_at": "2026-10-12T20:00:10Z"},
    {"kind": "ref", "ref": "PLAT-412", "touched_at": "2026-10-12T20:00:12Z"}
  ]
}
```

- **Live** iff `now < updated_at + ttl_seconds` and, when the file has `pid`
  and `process_started_at`, that process still exists with that start time
  (see "Writer process" below). Claude uses working 180 (heartbeat every
  30 seconds), idle 1800, and blocked 1800. Codex uses working 1800 and idle
  1800, renewing on hook events. Expired files, and files
  whose writer process is gone, are ignored by readers and deleted by
  `tt task gc`.
- **Writer process** (optional fields `pid`, an integer >= 1, and
  `process_started_at`, an ISO timestamp, written together or not at all).
  They record the process that writes the file (when the integration can
  identify its agent process) so a reader can tell that the writer died
  without waiting for the ttl. The start time is what defeats pid reuse: a pid that exists but
  started at another time (more than 2 s apart) is a different process, so
  the holder is dead. A reader checks this on the local machine only: claim
  files are local, and a pid means nothing on another host. macOS and Linux
  only (`kill -0` and `ps -o lstart=`); Windows is not supported. If the
  check cannot be made (no `ps`, a pid it may not probe) the holder is live
  by its ttl. Files without the fields (`human.*` files written by `tt`,
  older plugin versions, a plugin that could not determine its process) are
  live by their ttl alone, exactly as before. A holder whose process is gone
  is handled like an expired one: ignored, listed by `tt task status
  --verbose` ("its process is gone"), and deleted by `tt task gc` and by
  `tt ui` (at once rather than after the 10 s grace: a dead writer cannot
  heartbeat). The check is not a substitute for a subagent's end: a subagent
  orphaned inside a live agent process keeps its holder alive until
  SubagentStop, its own `turn.complete`, or the session ends.
- **Semantics.** `working` live claims make the task "With an agent". `idle` =
  the agent's turn ended and it waits for the user: the holder is written with
  `claims: []`, so it claims no worktree or ref and nothing is derived from it
  (a tool call that touches a worktree or ref while idle claims it again, as
  `working`). `blocked` = it waits on a permission prompt/question and keeps its
  claims; a blocked live holder does NOT change the task's status, the UI shows
  a chip ("agent blocked on you") with the session link. The main holder's claims are TURN-SCOPED: at a new main
  turn the writer starts with an empty claims list. A subagent holder's claims
  live until the subagent stops, independent of the main turn: a background
  subagent keeps working, and keeps its claims and heartbeat, after the main
  turn ends. The end is SubagentStop or, because the engine can pass
  `classic.*` events over a plugin without running it (Claude Code's built-in
  sec-default plugin does, for SubagentStart, SubagentStop and the tool-result
  events), the subagent's own `turn.complete` (the event carries its `agentId`).
  A tool call it makes after that claims again.
- **Writes** were specified as atomic (a temp file in the same directory,
  then rename), but the plugin's mod API only has a plain overwrite: see
  "Amendments" below. Readers tolerate empty/unreadable/partial/unknown-version
  files either way: they are ignored for that read, and listed under
  `tt task status --verbose`.
- **Revocation.** `$TOOLBELT_HOME/claims/revoked/<holder>.json` =
  `{"version":1,"holder":"<holder>","revoked":[{"kind":"worktree","path":"...","at":"<ISO>","by":"tt task release"},{"kind":"ref","ref":"...","at":"<ISO>","by":"..."}]}`,
  written ONLY by `tt`. The writer reads its own revocation file before each
  write and drops claims whose `touched_at <= at`; a claim touched after the
  revocation stands. (This is how a force-release of a slow-but-alive holder
  sticks without write races.)
- **Resolution (tt side).** A `worktree` claim maps to the tracked branch
  whose worktree path it is (worktrees live at
  `$GIT_PROJECTS_WORKDIR/wt/<repo>/<name>`; resolved robustly through
  `git worktree list --porcelain` of each registered repo, cached per read,
  rather than by string layout alone); a `ref` claim resolves by branch name,
  task ref (the stored ticket) or task id. Unresolvable claims are ignored
  (and shown in verbose status).

### Amendments from the writer (binding)

The plugin's mod API has no delete, rename or atomic write, so:

1. **No delete on session end.** At session end (and when a subagent stops)
   the writer *rewrites its file already dead*: `state: "idle"`,
   `ttl_seconds: 0`, `claims: []`. `ttl_seconds` is therefore `>= 0`; a file
   with `ttl_seconds == 0`, like any expired file, is dead/released: never
   shown, deleted by `tt task gc`.
2. **Writes are a plain overwrite, not atomic.** A reader may see an empty or
   partial file. It skips that file for that read (the next poll sees the
   whole file) and must never error or flap the UI on one bad read. A file is
   *reported* (verbose status, `ClaimsFeed.unreadable`) only when it is
   invalid on two consecutive reads: `tt ui` keeps a holder's last good state
   across one unreadable poll, and `tt task status` re-reads 0.2 s later.
   (`tt` itself still writes `human.*` files and revocations atomically.)
7. **`tt` deletes what is dead.** The mod never deletes or renames. `tt ui`
   deletes a holder file once it has been expired (or a `ttl_seconds: 0`
   tombstone) for 10 seconds (the grace keeps a heartbeat that races the
   deletion from losing a claim; the file is re-read right before it is
   removed), and a revocation file whose holder file is gone.
   `tt task gc` does the same on demand, without the grace.
3. `link` is `null` when `CLAUDE_CODE_HOST_SESSION_ID` is unset, otherwise
   `claude://claude.ai/epitaxy/<that id>`.
4. **Machine-readable schema**: `claude-plugin/schema/claim.schema.json`
   (`additionalProperties: false` at the top level and on claims,
   `ttl_seconds >= 0`, optional `pid` and `process_started_at`). `tests/test_task_claims.py` validates files produced
   by the test helpers, and `tt`'s own `human.*` files (apart from `kind`),
   against a copy of it (`tests/claim_schema/`).
5. Agent worktrees made by the Claude harness under
   `<repo>/.claude/worktrees/<name>` are not tracked toolbelt worktrees and
   are not claimed by the plugin; only `<GIT_PROJECTS_WORKDIR>/wt/<repo>/<name>`
   is. A worktree claim that resolves to nothing stays ignored (listed by
   `--verbose`).
6. Subagent holders are named `<session>.<agent_id>`, and are released (a
   ttl-0 rewrite) when the subagent stops or the session ends, not when the
   main turn ends. While a subagent works its file is heartbeated like the main
   one. There is no quiet timeout: a subagent that never stops while the
   Claude process lives stays claimed until the session ends. If the process
   dies, readers see it by the file's `pid` and `process_started_at` at once
   (or, for a file without them, the file expires by its ttl).

### Details this implementation fixes (clarifications of v1)

These are not new fields; they pin down what the contract left open.

- **Temp files** are named so they cannot be mistaken for a claim file: start
  with `.` and end with `.tmp` (e.g. `.<holder>.json.<pid>.tmp`) if a writer
  ever uses one. Readers only consider `<holder>.json` and skip dotfiles.
- **Worktree claims match exactly**: the `path` must be the worktree's root
  (what `git worktree list` prints; symlinks are resolved on both sides), not
  a subdirectory of it.
- **Ref claims** match a tracked branch name exactly, a task ref
  case-insensitively, and a task id exactly. One ref may match several
  branches (a ticket on a whole stack); each is claimed.
- **Work items**: a ref claim whose ref is a work item id (`w-3`, see
  `docs/work-items.md`) names that item, case-insensitively, when the item
  exists. This is the contract for claiming one: writers need nothing new,
  they write a `ref` claim with the id. `tt task claim w-3` and
  `tt task release w-3` work for it, `tt task status` lists it, and the Tasks
  tab shows the item as in progress while the holder is live. A closed
  item's claims are ignored (closing does not release them).
- **Timestamps** are ISO 8601 with an explicit offset (`Z` for UTC). A
  timestamp without one makes the file unreadable.
- **Stale**: a `working` holder that has not written for 90 seconds (three
  heartbeats) is *stale*: still live by its ttl (so still "With an agent"),
  flagged in `tt task status`, and revocable without `--force`.
- **Unknown extra fields** in a v1 file are ignored (so a writer may add
  fields without a version bump, as `pid` and `process_started_at` were
  added); an unknown `version` is unreadable.
- **`activity`** (optional, no version bump): what the holder is running, as
  `{"tool", "detail", "since", "open"}`: the tool call in flight (`open`
  true; `detail` is the command or path, cut to 200 characters), else the last
  that ended. It is written with the heartbeat, so it can be up to 30 s old.
  Readers that do not know it ignore it; it plays no part in liveness. The
  card shows it on the holder's chip. See [agent activity](agent-activity.md)
  for the history.
- **A human holder counts as a holder**: a live `working` `human.*` claim
  also makes the task "With an agent" (it is how an agent without the plugin
  is marked).

## Commands

`tt task` (the claim machinery is only imported when you run it, so it adds
nothing to `tt`'s start-up):

```sh
tt task claim PLAT-412 devon/auth-api   # human claim: human.<user>.json, working, 8h
tt task claim . --ttl 30m               # a worktree directory works too
tt task status                          # who holds what, state, age, ttl left, STALE
tt task status --verbose                # + expired holders, revoked and unresolved claims, ignored files
tt task status --json                   # the same, machine-readable
tt task release PLAT-412                # a human claim is removed; an agent's is revoked
tt task release --holder <holder>       # all of one holder's claims
tt task release --all
tt task release PLAT-412 --force        # also an agent that is working and heartbeating
tt task gc                              # delete expired files, orphaned revocations, dead temp files
```

`release` of an agent's claim never edits the agent's file: it records a
revocation the writer honours (see above). An agent that is `working` and
heartbeating is refused without `--force`; a stale or blocked one is
not. `release` exits 1 when it released nothing or refused something.

## In `tt ui`

- **Next** gains a value: `With an agent` (`who: "agent"`, `kind: "claimed"`),
  shown when a live `working` holder claims the branch. It carries the action
  it replaced (`would_be`, "would be: Resolve comments"). A merged/closed PR
  stays *Done* (the claim is ignored there, but still shown as a chip).
- A child that is approved but waits on a parent that reads "With an agent"
  is "Blocked on <parent>", waiting on *others* (the agent has the parent).
- A `blocked` holder does not change the status: the card gets a chip
  ("agent blocked on you") linking the session; an `idle` holder has no claims,
  so nothing is derived from it; a stale working
  holder is flagged.
- The Branches view's **With an agent** saved filter (Blockers: agent) lists a
  claimed branch whatever else blocks it; a claim takes `me` out of the
  branch's blockers, so **Priorities** (Blockers: me) leaves it out (unless an
  agent's question waits on you); the Next filter has the value; a rolled-up stacked card counts them.
- **Live**: while `tt ui` runs, with or without a browser (unlike the GitHub
  polling, which waits for one), the server re-reads the directory about once
  a second, re-evaluates TTL expiry and the writers' processes (cached, no subprocess per tick) on each tick, and pushes a `claims` event
  listing the branches whose holders changed *and* the branches stacked on
  them with their re-derived status. `git worktree list` is asked only when
  the set of claims changed (or every 15 s), never on a heartbeat.
- **Recorded**: each live claim the server reads is also written to the
  `claim_spans` table of `stacks.db` (at most every 5 s per claim): holder,
  session id, the claim, the tracked task it resolved to (null if none), and
  the first and last time it was seen live. A claim's first time is its
  `touched_at` when that is earlier than the first read. A gap of more than 30
  s starts a new span. The record covers only the time `tt ui` was running.
- Each `/api/snapshot` first brings the claims up to date, so a page never
  sees them older than its own request.
- The **aggregate view** is unchanged: claims have no history. Its notes say
  so.
- The snapshot's `Branch.claim.holders[]` has `holder`, `kind`, `state`,
  `link`, `age` and `stale`; only live holders are sent.

## Contract v2: autonomous holders

Version 2 is v1 plus one holder kind. A file with `"kind": "autonomous"` is
written by one of toolbelt's own agents (`auto.<run id>`, with `"version": 2`
and `"run_id"`: the id of its run), never by the plugin, which keeps writing
v1. `kind: "autonomous"` is exactly version 2 (a file that says otherwise is
ignored), and readers accept both versions. Everything else (ttl, heartbeat,
claims, revocation) is as in v1.

A live `working` autonomous holder makes the task **Autonomous agent**
instead of **Needs me**, the same way a `working` interactive holder makes it
**With an agent**. If both hold the task, the interactive one wins: whoever
is at the keyboard takes precedence. A child of such a task is "Blocked on
<parent>" waiting on *others*. The Next filter, the Stacked view's Blockers filter
and the rollup counts have it as its own value (an autonomous run is its own
blocker, `autonomous`, beside `agent`), and the Priorities saved filter
(Blockers: me) leaves it out, since there is nothing for you to do on it.

## Failure modes

- **The agent died without cleaning up** (no ttl-0 rewrite): a file with
  `pid` and `process_started_at` is dead at the next poll (about a second in
  `tt ui`); one without them expires within `ttl` (180s for working). The
  task goes back to "Needs me" by itself.
- **`ps` cannot be run, or a recorded pid cannot be probed**: that holder is
  live by its ttl, as if the fields were absent.
- **The agent is hung but its file is still live**: `tt task status` shows it
  `STALE`; `tt task release <ref>` revokes its claims at once; `tt task gc`
  removes the file when it expires.
- **A claim is wrong or a slow-but-alive holder re-claims**: a revocation
  only drops claims touched at or before it, so a deliberate re-claim after a
  release stands.
- **Clock skew**: liveness compares the writer's `updated_at` with this
  machine's clock; both are the same machine, so there is none in practice.
- **A claim matches no tracked branch**: ignored by the UI, listed by
  `tt task status --verbose`.
- **Partial or future-version files**: ignored, listed by `--verbose`, never
  deleted by `gc` (a writer may be mid-way, or newer than this `tt`).

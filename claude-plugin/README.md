# toolbelt Claude Code mods

This folder is a plugin marketplace (`toolbelt`) holding two independent mods.
`install.sh` installs both; either can be disabled on its own.

## Mods

| Mod | Folder | What it does |
| --- | --- | --- |
| `toolbelt-claims` | this folder | writes claim files so `tt` knows which worktrees an agent is using, and activity files with what each turn did (below) |
| `toolbelt-usage` | `mods/usage-limits/` | draws the account's usage limits above the prompt as a bar per window with a pace line; see `mods/usage-limits/README.md` |

## toolbelt-claims

A Claude Code mod (function hooks) that tells toolbelt which tracked
branches and worktrees an agent session is working on. It does this by writing
**claim files**; `tt` reads them. The files are the only interface: the mod
never spawns `tt` or any other process, because `tt` takes about two seconds to
start and the mod runs on the tool-call path.

The file format is contract v1, documented in `docs/task-claims.md`. A JSON
Schema for one file is in `schema/claim.schema.json`.

## What it records

One file per holder at `$TOOLBELT_HOME/claims/<holder>.json` (default
`~/.toolbelt/claims`). The holder is the session id, plus `.<agent_id>` for a
subagent.

| Signal | Claim |
| --- | --- |
| `Edit`, `Write`, `NotebookEdit` of a file under `$GIT_PROJECTS_WORKDIR/wt/<repo>/<name>/` | worktree `<root>/<repo>/<name>` |
| `Bash` whose working directory (or leading `cd`, or `git -C`) is in such a worktree | the same worktree |
| the `task_claim` tool, `refs: string[]` | one `ref` claim per ref |

Reads claim nothing. Paths outside `$GIT_PROJECTS_WORKDIR/wt` claim nothing
(if the variable is not visible to the mod, the first `/wt/` path segment is
used instead).

State and lifetime:

- `working` while a turn runs: `ttl_seconds` 180, rewritten every 30 s.
- `idle` when the turn ends (also when it fails or is interrupted): ttl 1800,
  `claims: []`. A tool call that touches a worktree or ref while idle claims it
  again (state `working`).
- `blocked` on a permission prompt or input dialog: ttl 1800. The next tool
  result puts it back to `working`.
- The main holder's claims are turn-scoped: every turn starts with an empty list.
- A subagent gets its own file, live from its first claim until it stops (or the
  session ends), also while the main turn is over. It stops at SubagentStop or at
  its own `turn.complete` (the engine can pass `classic.*` events over this
  plugin, so SubagentStop alone is not reliable). If neither comes, the claim
  ends when the Claude process dies (see below), or at session end.
- Before each write the mod reads `claims/revoked/<holder>.json` (written by
  `tt`) and drops any claim touched at or before its revocation time.
- The status line shows `claimed: N` while working and something is claimed.

Files are written only on a state change, the first touch of a new worktree or
ref in a turn, and the heartbeat, never per tool call. Write errors are swallowed
(debug log only).

## What each turn did

The same mod times every tool call (the hook wraps the call; it never changes
what the call does or returns) and keeps them in memory for the turn. At turn
end (and every five minutes or 200 calls in a long turn) it writes a chunk file
to `$TOOLBELT_HOME/activity/<holder>.<turn>.<seq>.json`: for each call the tool,
its command or path, start, duration, time blocked on a permission prompt,
whether it succeeded, the worktree it was about and whether it was a background
or delegated (subagent) call; the final chunk adds the turn's totals: the wall
time split into tool, delegated, blocked and model time, which add up to it.
`tt ui` reads and removes the files. The contract and how the totals are worked
out are in `docs/agent-activity.md`. The claim file also says what the holder is
running now (`activity`, optional).

Nothing is written from the call itself, and the mod still never spawns `tt`.
Reads claim nothing, but a read is attributed to a worktree in the activity
(its path, or where the session is).

## Install

```sh
claude-plugin/install.sh
```

That is `claude plugin marketplace add <this folder>` followed by
`claude plugin install <mod>@toolbelt --scope user` for each of
`toolbelt-claims` and `toolbelt-usage`, made idempotent (a second run updates). It also registers the decisions MCP server
(`claude mcp add --scope user toolbelt-decisions -- toolbelt decisions mcp`, see
[decisions](../docs/decisions.md)) unless it is already registered. The dotfiles `bootstrap.sh` runs it. It exits 0 with a
message when `claude` is not on PATH, and honours `CLAUDE_CONFIG_DIR`.

Start a new session afterwards; the mod loads at session start. A user-scope
install is also what makes it load in the desktop app's Code tab.

## Uninstall

```sh
claude plugin uninstall toolbelt-claims@toolbelt
claude plugin uninstall toolbelt-usage@toolbelt
claude plugin marketplace remove toolbelt
claude mcp remove toolbelt-decisions --scope user
```

Leftover claim files expire by themselves.

## When the process is killed

Nothing runs at a kill, so the file stays. Every file records the Claude
process (`pid` and `process_started_at`, looked up once at load with `sh` and
`ps`); `tt` on the same machine sees that the process is gone, or its pid was
reused, and treats the holder as dead at once. Where the mod could not
determine them it omits both fields, and the file expires at `updated_at +
ttl_seconds` (180 s if it died mid-turn, up to 1800 s if idle). Nothing needs
recovering: claims are turn-scoped.

## Known limits

- The function-hooks API is early access and moves between releases. The events
  used are: `session.start`,
  `turn.start`, `turn.complete`, `session.end`, `tool.call`, and the classic
  `SubagentStart`, `SubagentStop`, `PermissionRequest`, `Notification`,
  `PostToolUse`, `PostToolUseFailure`, `PermissionDenied`, `CwdChanged`.
- The mod API has no delete or rename. Session end therefore rewrites the file
  already expired (`ttl_seconds` 0, no claims) instead of deleting it, and
  writes are a plain overwrite rather than temp file plus rename. Readers must
  skip a file that fails to parse and may garbage-collect expired files.
- A claim from Bash is judged by the tracked working directory, a leading
  `cd <path> &&`, and `git -C <path>`. A path computed inside the command is not
  seen. (The activity attribution reads the whole chain: a `cd` anywhere moves
  the rest, and `-C`, `--dir`, `--project` name where a command runs.)
- Loaded per session: sessions that started before the install do not have it.
- The `.claude/worktrees/<name>` layout is not recognised, only `wt/<repo>/<name>`.

## Development

```sh
claude plugin validate claude-plugin
claude plugin test claude-plugin
claude plugin validate claude-plugin/mods/usage-limits
claude plugin test claude-plugin/mods/usage-limits
```

`claude plugin test claude-plugin` also finds the tests under `mods/` and runs
them against the claims plugin; the usage mod's band tests detect that (the
engine stamps the plugin's folder as the session `cwd`) and return early, so
the claims run stays green.

Tests use the engine's test kit (`claude plugin test` needs Claude Code 2.1.295
or newer). `tests/claims.test.ts` carries an inline copy of
`schema/claim.schema.json` because a test cannot import a `.json` file; keep
them identical.

# Work items

A small task system in the spirit of beads (`bd`) on SQLite: tasks with
priorities and dependencies that agents drive through `tt work` and that
`tt ui` shows and edits as the **Tasks** tab. In code they are *work items*
(`src/toolbelt/work_items/`), because "task" already means a tracked branch or
ticket elsewhere in toolbelt (`tt task` is the claims CLI).

## Data model

`$TOOLBELT_HOME/work.db` (default `~/.toolbelt/work.db`), WAL, its own schema
version (`PRAGMA user_version` and ordered migrations, as `stacks.db` does).

- **work_item**: `id` (`w-1`, `w-2`, ...: the autoincrement integer with a
  `w-` prefix), `title`, `description`, `notes`, `status` (`open` or `closed`),
  `priority` 0-4 (0 highest, default 2), `kind` (`task` default, `bug`,
  `feature`, `chore`, `epic`), `parent_id` (an epic and its children),
  `external_ref` (a Jira key or other plain text, never synced), `created_at`,
  `updated_at`, `closed_at`, `close_reason`, `created_by`.
- **work_dependency**: `item_id` depends on `depends_on_id`, with a kind:
  `blocks`, `discovered_from` or `related`. One edge per pair; adding it
  again replaces the kind. Self-edges and cycles among `blocks` edges are
  rejected.
- **work_comment**: `item_id`, `author`, `body`, `created_at`.

There is no stored in-progress status. Derived per item:

- `ready`: open and every `blocks` dependency is closed.
- `blocked`: open with at least one open `blocks` dependency.
- `claims`: the live claims naming it (below). A non-empty list reads as in
  progress; a closed item's claims are ignored.

`created_by` and a comment's author are `$TOOLBELT_ACTOR`, else the login
name.

## `tt work`

Every command takes `--json` (the wire models in `work_items/wire.py`, the
same field names as the API). Errors print `tt work: <why>` on stderr and exit
1. An explicit id is always required.

```
tt work create "Fix the retry loop" -d "Why and what" -p P1 -t bug \
    --parent w-3 --dep w-5 --discovered-from w-7 --ref PLAT-412   # prints the id; --silent: only the id
tt work list [--status open|closed|all] [--ready] [--blocked] [--claimed] [--unclaimed] [--parent w-3]
tt work ready [--unclaimed]          # list --ready, by priority then id
tt work show w-12                    # fields, dependencies both ways, comments, claim holders
tt work update w-12 [--title --description --notes --priority --type --parent --ref]   # `none` clears --parent / --ref
tt work close w-12 w-13 --reason "done"
tt work reopen w-12
tt work delete w-12 w-13 [--yes]    # hard delete; asks first without --yes
tt work dep add w-12 w-5 [--kind blocks|discovered_from|related]   # w-12 depends on w-5
tt work dep rm w-12 w-5
tt work comment w-12 "text"          # or -f FILE (`-f -` reads stdin)
tt work comments w-12
tt work claim w-12 [--ttl 8h]        # the same as `tt task claim w-12`
tt work release w-12 [--force]       # the same as `tt task release w-12`
tt work prime                        # agent instructions, for a SessionStart hook
```

`list` shows open items by default, sorted by priority then id. `ready
--unclaimed` is the queue an agent picks from.

## The claim contract

Claims reuse the file-based claim system (`docs/task-claims.md`): a claim on a
work item is a `ref` claim whose ref is the item id. Agents and the Claude and
Codex integrations already write ref claims, so nothing new is needed to
claim one; `tt work claim` writes a `human.<user>` file like `tt task claim`.
`tt task status` lists claims that resolve to items, and a live holder shows
on the item in `tt ui`.

## `tt ui`

- `GET /api/work`: `{items: WorkItem[]}`, every item, open and closed.
- `GET /api/work/{id}`: `WorkItemDetail` (a `WorkItem` and its `comments`);
  404 for an unknown id.
- The event stream carries `work` events (`{type: "work", v, items}`, every
  item) whenever the database or the claims naming items change. A feed
  re-reads both about once a second (`ui/work_feed.py`), browser or not,
  because `tt work` writes them from other processes.

The write endpoints follow `docs/async-ui.md`: they check what is cheap
(the item exists, priority 0-4, kind, a parent that exists and is not the item
or a descendant of it, no self-edge or `blocks` cycle) and answer `202
{id}`; the write runs after, and the outcome is the next `work` event. A write
that fails after the answer publishes `{type: "work_failed", v, item_id,
reason}`. A refused request is `404` (unknown item) or `422` (`{detail}`). The
actor of a write (`created_by`, a comment's author) is the user running the
server (`$TOOLBELT_ACTOR`, else the login name).

- `POST /api/work` (`WorkCreate`: `title`, `description`, `notes`, `priority`,
  `kind`, `parent_id`, `external_ref`, `depends_on`): `202 {id}`. The row is
  inserted before the answer, because the id comes from the insert; the `work`
  event follows.
- `PATCH /api/work/{id}` (`WorkUpdate`: any of `title`, `description`, `notes`,
  `priority`, `kind`, `parent_id` and `external_ref` (`null` clears them),
  `status` `open|closed` with `close_reason`).
- `DELETE /api/work/{id}`: a hard delete, as `tt work delete`.
- `POST /api/work/{id}/comments` (`WorkCommentCreate`: `body`).
- `PUT /api/work/{id}/dependencies` (`WorkDependenciesSet`: `depends_on`):
  replaces the item's `blocks` dependencies; its other kinds are left alone.

Deleting an item removes its comments and its dependency edges in both
directions; its children keep existing with no parent. A claim file that names
a deleted item is left alone and ignored, because the id is no longer known
(ids are not reused). Closing, reopening or deleting an item never rewrites
other items: whether they are `ready` or `blocked` is derived each read from
the `blocks` edges and the status of what they depend on, and a closed parent
changes nothing.

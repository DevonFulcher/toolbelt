# Self

The Self tab (`?view=self`) holds a table of findings: once a day an agent
reads what the last 24 hours of your work with agents looked like and writes a
report on how the system behaved (agents, toolbelt, hooks, claims, instructions,
tooling, autonomous runs, how you and the agents interact), with a
recommendation. It does not report what topics were discussed.

## The agent

`autonomous_agents/reflector.py` (`ReflectRunner`) is modeled on the curator:
one Claude Agent SDK `query`, no tools, no settings, 3 turns by default. Its run is
recorded like any agent's, with trigger `reflect` and no task, so it counts
toward the spend limits and shows on the Agents tab and in the run chat. It uses
its own model, dollar cap, turns and timeout (`agents.reflect_*`).

It is not given raw transcripts. `self_review/digest.py` reads every session
transcript with rows in the window, interactive ones and the sessions of
autonomous runs (told apart by the session ids on the run records; the
self-review's own session is left out), and keeps per session: the user's
messages, interruptions (`[Request interrupted by user`) and corrections
(pushback phrases), failed tool calls, identical calls made three or more times,
files edited four or more times, active time (gaps over 30 minutes count as
idle), compactions and cost (subagents included). The autonomous runs are listed with state, turns and cost
(costliest first), and failed ones with their error. The text is cut to about
50,000 characters, costliest sessions first. A window with no sessions records
a succeeded run and no finding, without asking a model.

The instructions are `REFLECT_INSTRUCTIONS` in `self_review/instructions.py`.
The agent ends its message with one JSON line (the same report pattern as
`instructions.report_summary`):
`{"summary", "period", "worked_well", "did_not_work", "recommendation"}`.
`worked_well` and `did_not_work` are lists of short observations about system
behavior, each citing its evidence; at least one is not empty. `recommendation`
is one specific change to the system, written so another agent can carry it out.
`FindingContent.from_report` validates it; a report that does not fit fails the
run and stores nothing. Findings stored before this shape keep their
frustrations and unproductivity as `did_not_work` (a store migration) and have an
empty `worked_well`.

## When it runs

`ui/self_feed.py` ticks every minute. It starts a review when the agents'
shared blockers are clear (switches, spend limits, sign-in, the screen) and no
`reflect` run has started in the last 24 hours. The time of the last review is
the start of the last `reflect` run in the stack database, so it survives
restarts; a failed run counts too, so a failure is retried at the next 24 hours,
not on every tick. **Run now** (`POST /api/self/run`) ignores the cadence, the
agents' switch and the screen, like other runs started by hand.

## Storage and API

Findings are rows of `self_findings` in the stack database (migration in
`git/stack/store.py`), never edited or deleted.

- `GET /api/self`: `SelfReview` (findings newest first, `status`, `running`, last
  and next run).
- `POST /api/self/run`: starts a review; answers `202` with the run id, or `409`
  with the reason it may not start (one is running, a limit is reached, not
  signed in).
- The `self_review` live event carries the same `SelfReview` whenever a review
  starts or ends.

Per `async-ui.md`, the button is disabled and reads "Starting…" while the request
is out, then "Reviewing…" while the server reports `running`; that state is on
the server, so a reload shows it too. The result arrives as the event.

## Acting on a finding

**Act on this** on a finding (`POST /api/self/findings/{id}/act`) starts the act
agent (`autonomous_agents/actor.py`, trigger `act`) on the finding's
recommendation. It is never started automatically.

- It is a chat from its first message, like a work chat: an `act` run of the
  shared `AgentRunner` with `implement`-like tools (no `propose_decisions`: a
  question goes in its message and the user answers in the run's chat page) and
  the user's own settings (`user` and `project` CLAUDE.md and skills). Each
  turn has `act_model`, `act_run_usd`, `act_run_turns` and `act_timeout_seconds`
  of `agents:`; its cost counts toward the spend limits like any run.
- It starts in `ACT_WORKDIR` (`actor.py`), the toolbelt checkout this code runs
  from: the recommendation may concern toolbelt's own instructions, limits or
  code, or the user's own configuration (`~/.claude` is added as a directory it
  may change). That one path is the default to change (`create_app`'s
  `act_workdir`). The run belongs to no repo or branch (`repo_id` 0, shown with a
  null repo).
- Its instructions (`_ACT` in `autonomous_agents/instructions.py`) say: do only
  what the recommendation says, follow each repo's rules (work on `main` and
  `toolbelt git save` in toolbelt and dotfiles), and stop with a short report
  (`summary`, `acted`, `needs_human`) or say why it did not act.
- The finding keeps the run: `self_findings.act_run_id`. The finding's `act`
  (`SelfAct`) is the latest run of that chat (a message to it is a later run of
  the same session): `state`, `summary`, `error` and `can_retry`.
- The answer is `202` with the run id, or `409` with the reason: no such finding,
  an act run is working (they share one checkout), the finding was acted on
  already (its last run did not fail, time out or get stopped; those can be
  retried), or a limit or sign-in blocks the agents. The run's state reaches the
  card as a `self_review` event. The button reads "Starting…" while the request
  is out and "Acting…" while the run works, then shows the run's report with a
  Chat link.

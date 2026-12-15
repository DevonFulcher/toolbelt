# Self

The Self tab (`?view=self`) holds a table of findings: once a day an agent
reads what the last 24 hours of your work with agents looked like and writes a
report on it, with a recommendation.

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
idle), compactions and cost (subagents included). The text is cut to about
50,000 characters, costliest sessions first. A window with no sessions records
a succeeded run and no finding, without asking a model.

The instructions are `REFLECT_INSTRUCTIONS` in `self_review/instructions.py`.
The agent ends its message with one JSON line (the same report pattern as
`instructions.report_summary`):
`{"summary", "period", "themes", "frustrations", "unproductivity", "recommendation"}`.
`FindingContent.from_report` validates it; a report that does not fit fails the
run and stores nothing.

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

# Comment authors: a person's comments and an AI's

A card counts a PR's unresolved review threads as "N from people, M from bots".
A thread is a bot's when:

1. a bot account started it (`is_bot` on the login, or GitHub's `Bot` account
   type), or
2. its first comment begins by saying an AI wrote it (`is_ai_comment`: for
   example "**Codex (AI) review:**"), or
3. a small model read its first comment and labelled it `ai`.

The third rule catches comments an AI wrote under a person's own login (for
example a teammate's Codex review pasted as comments). It lives in
`ui/comment_authors.py`.

## How a comment gets its label

* Only the first comment of each unresolved thread is judged, and only when
  rules 1 and 2 do not already settle it. The model is given the login, the
  account type, GitHub's `authorAssociation` and the body (cut to 1500
  characters). Nothing else leaves the machine, and bodies are never logged.
* The model answers `human` or `ai` with a `confidence`. A comment is `ai` only
  for `ai` with `high` confidence. Every other answer, and every failure (an
  error, a timeout, a spent budget, output that cannot be parsed), is `human`:
  when in doubt a comment stays a person's.
* A label is kept per comment id and a hash of its body in `comment_authors.db`
  in the state dir, so each comment is judged once and an edited comment is
  judged again. A failed judgement is kept nowhere and is tried again after 10
  minutes.
* Nothing waits on the model (see [async UI](async-ui.md)). The PR lookup uses the
  labels already kept; a comment with none counts as `human`. The comments with
  no label are judged in the background, all of one PR's in one request. When
  one turns out `ai`, that branch is looked up again at once and the card
  moves the thread to the bots' side through the live stream.

## What it affects

Everything that reads `BranchStatus.bot_comments`: the card's chips, the timeline
lane's "from people / from bots" detail, the Next rules that tell a person's
unresolved comments from a bot's (Resolve comments, Acknowledge), the Slack post
rules (`someone_looked`), the comments listed for a merged PR, and the
autonomous agents' own view of whose threads they may answer. Without labels
the counts are what they were before.

The agents' count of reviews by bots (`bot_reviews`, a PR's "thrash" limit) reads
the timeline's review events, which carry no text, so it still goes by the
login.

## Cost and switches

The model is the agents' classify model (`agents.classify_model`, `claude-haiku-5-5`), asked through the
Claude Agent SDK with no tools and signed in as Claude Code is: no new secret.
A request costs a fraction of a cent for a few comments.

| | default | |
| --- | --- | --- |
| `agents.classify_call_usd` | $0.10 | what the SDK lets one request spend |
| `agents.classify_timeout_seconds` | 60 | one request |
| `agents.classify_usd_per_day` | $0.25 | spend in the last 24 hours, kept in `comment_authors.db`; past it no request is made |
| setting `classify_comments` | on | `false` in the `settings` table of the stack db turns it off |

Spend here is not part of the agents' own `agent_runs` totals or the Spend view.

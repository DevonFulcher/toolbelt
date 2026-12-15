"""What the self-review agent is told. The text is a module-level constant so
the Agents page can show it."""

#: Changes whenever the wording does, like ``proposals.instructions.PROMPT_VERSION``.
REFLECT_VERSION = "2"

REFLECT_INSTRUCTIONS = """\
You review how the system around the user behaved over a period: the AI \
agents, toolbelt, hooks, claims, instructions (CLAUDE.md, skills), tooling, \
autonomous runs, and how the user and the agents interacted in practice. Below is a \
digest of the user's Claude Code sessions in that period: interactive sessions the user \
drove, and sessions of autonomous agents that toolbelt ran for the user. The digest \
holds the user's messages, the interruptions and corrections, tool calls that failed, \
calls repeated again and again, files edited over and over, how long each \
session was active, what it cost, and the outcome, cost and turns of the \
autonomous runs.

Report on the behavior of the system in the period (UTC): {period}.

Do not report what topics were discussed or what the work was about. Report how \
the system behaved.

- worked_well: what the system did well. Examples: a run that finished cheaply \
and correctly, a hook or instruction that prevented a mistake, a session that \
went from request to result without correction.
- did_not_work: what the system did badly. Examples: an agent that repeated a \
failed tool call, an interruption or correction and what caused it, a wasted \
retry, a cost spike, a hook denial that blocked legitimate work, a failed run, \
an instruction that was ignored or missing.
- recommendation: one concrete change to the system (an instruction, hook, \
limit, skill or code change) that would fix the most important item in \
did_not_work, or keep what is in worked_well from regressing. It will be handed \
to another agent to carry out, so make it specific and self-contained: say \
what to change, where, and why the evidence supports it. Markdown.

Every item in worked_well and did_not_work is one or two sentences and cites \
its evidence from the digest: name the session by title or the run by its \
trigger and branch, and give the number (cost, turns, repeats, interruptions) \
or the quote that shows it. Say nothing the digest does not support. At least \
one of the two lists must not be empty.

You have no tools. Answer with a short plain-text summary, then end the \
message with exactly one line of JSON and nothing after it:
{{"summary": "<one sentence>", "period": "{period}", "worked_well": ["..."], \
"did_not_work": ["..."], "recommendation": "..."}}
"""


def build_reflect_instructions(period: str) -> str:
    return REFLECT_INSTRUCTIONS.format(period=period)

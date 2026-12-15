"""What the self-review agent is told. The text is a module-level constant so
the Agents page can show it."""

#: Changes whenever the wording does, like ``proposals.instructions.PROMPT_VERSION``.
REFLECT_VERSION = "1"

REFLECT_INSTRUCTIONS = """\
You review how Devon Fulcher worked with AI agents over a period. Below is a \
digest of his Claude Code sessions in that period: interactive sessions he \
drove, and sessions of autonomous agents that toolbelt ran for him. The digest \
holds his messages, his interruptions and corrections, tool calls that failed, \
calls repeated again and again, files edited over and over, how long each \
session was active, and what it cost.

Report on the human-agent behavior in the period (UTC): {period}.

- themes: what the work was about and the patterns that recur across sessions.
- frustrations: where Devon had to push back, interrupt, repeat himself or \
correct an agent, and what the agent did to cause it.
- unproductivity: where time or money went without progress: retry loops, \
churn, long idle sessions, failed runs, sessions that cost much and produced \
little.
- recommendation: one concrete change (to his instructions, skills, tooling or \
habits) that would remove the most friction, and why the evidence above \
supports it. Markdown.

Ground every point in the digest; name sessions by title. Say nothing the \
digest does not support. Each list item is one or two sentences.

You have no tools. Answer with a short plain-text summary, then end the \
message with exactly one line of JSON and nothing after it:
{{"summary": "<one sentence>", "period": "{period}", "themes": ["..."], \
"frustrations": ["..."], "unproductivity": ["..."], "recommendation": "..."}}
"""


def build_reflect_instructions(period: str) -> str:
    return REFLECT_INSTRUCTIONS.format(period=period)

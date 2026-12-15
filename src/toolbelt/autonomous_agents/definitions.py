"""Every kind of autonomous agent toolbelt can run, in one registry.

The Agents view lists these: what each does, what it may use, what starts it,
its model and the instruction text it is given. The tool lists, models and
instruction text are the ones the runners use, so this cannot drift from them.
"""

from dataclasses import dataclass
from enum import StrEnum

from toolbelt.autonomous_agents.implement_setup import TICKET_DISALLOWED_TOOLS
from toolbelt.autonomous_agents.instructions import template_for
from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.proposer import DISALLOWED_TOOLS as PROPOSER_DISALLOWED
from toolbelt.autonomous_agents.reflector import REFLECT_DISALLOWED_TOOLS
from toolbelt.autonomous_agents.runner import (
    ACT_TOOLS,
    ALLOWED_TOOLS,
    DISALLOWED_TOOLS,
    IMPLEMENT_TOOLS,
    VALIDATE_TOOLS,
)
from toolbelt.self_review.instructions import REFLECT_INSTRUCTIONS
from toolbelt.ui.comment_authors import SYSTEM_PROMPT as CLASSIFY_SYSTEM_PROMPT


class StartedBy(StrEnum):
    #: The dispatcher or a feed starts it when its conditions hold.
    AUTOMATIC = "automatic"
    #: A person starts it (a button, a comment, an approval).
    ON_DEMAND = "on_demand"
    #: Once a day.
    DAILY = "daily"


@dataclass(frozen=True)
class AgentCaps:
    usd: float
    #: ``None``: not capped.
    turns: int | None
    timeout_seconds: int | None
    #: A cap on all of the agent's calls in 24 hours, when it has one.
    usd_per_day: float | None = None


@dataclass(frozen=True)
class AgentDefinition:
    #: The trigger name a run of it is recorded under (or a name for an agent
    #: that records no run).
    id: str
    name: str
    description: str
    #: ``None``: every tool not in ``tools_disallowed`` (the user's MCP servers
    #: are whatever is installed).
    tools_allowed: tuple[str, ...] | None
    tools_disallowed: tuple[str, ...]
    #: It cannot change files or run commands.
    read_only: bool
    started_by: StartedBy
    started_text: str
    model: str
    #: What one run may spend.
    caps: AgentCaps
    #: What each later turn of a chat may spend, when it differs from ``caps``.
    later_turn_caps: AgentCaps | None
    #: The instruction text as a template (``{...}`` fields are filled per
    #: run); ``None`` when it is built per run from other data.
    instructions: str | None
    #: What the instructions are built from, when ``instructions`` is ``None``.
    instructions_note: str | None


def _pr_caps(limits: AgentLimits) -> AgentCaps:
    return AgentCaps(limits.run_usd, limits.run_turns, limits.run_timeout_seconds)


def _implement_caps(limits: AgentLimits) -> AgentCaps:
    return AgentCaps(
        limits.implement_run_usd,
        limits.implement_run_turns,
        limits.implement_timeout_seconds,
    )


def _pr_run(
    trigger: str, name: str, description: str, limits: AgentLimits
) -> AgentDefinition:
    return AgentDefinition(
        id=trigger,
        name=name,
        description=description,
        tools_allowed=tuple(ALLOWED_TOOLS),
        tools_disallowed=tuple(DISALLOWED_TOOLS),
        read_only=False,
        started_by=StartedBy.AUTOMATIC,
        started_text=(
            "Automatically when the PR needs it and the task is eligible (Start "
            "runs on); by hand with Run an agent now or anyway. One run covers "
            "every issue a branch has."
        ),
        model=limits.model,
        caps=_pr_caps(limits),
        later_turn_caps=None,
        instructions=template_for(trigger),
        instructions_note=None,
    )


def agent_definitions(limits: AgentLimits) -> list[AgentDefinition]:
    """All agent definitions, with the models and caps ``limits`` gives them."""
    return [
        _pr_run(
            "resolve_conflicts",
            "Resolve conflicts",
            "Merges the parent or base branch into a PR's branch, resolves the "
            "conflicts keeping both sides' intent, and pushes.",
            limits,
        ),
        _pr_run(
            "resolve_comments",
            "Resolve comments",
            "Reads a PR's unresolved review threads, fixes what they ask for, "
            "and replies to and resolves bots' threads. A person's thread is "
            "never resolved.",
            limits,
        ),
        _pr_run(
            "fix_ci",
            "Fix / re-run CI",
            "Reads the failing checks of a PR, fixes what the PR broke and "
            "re-runs flaky jobs, and reports a failure it cannot own.",
            limits,
        ),
        AgentDefinition(
            id="validate",
            name="Validate",
            description="Reviews a branch that has no PR yet for correctness, design "
            "and fit with the repo, and gives a verdict (approve or changes).",
            tools_allowed=tuple(VALIDATE_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=True,
            started_by=StartedBy.ON_DEMAND,
            started_text="By hand, with Validate on a task that has no PR.",
            model=limits.model,
            caps=_pr_caps(limits),
            later_turn_caps=None,
            instructions=template_for("validate"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="review",
            name="Review comment",
            description="Answers a comment you leave on a branch's diff in the Review "
            "view from the code, and makes the change when the comment asks "
            "for one. Later comments continue the same session.",
            tools_allowed=tuple(ALLOWED_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            started_by=StartedBy.ON_DEMAND,
            started_text="By your comment on the diff when no agent has worked "
            "on the branch yet.",
            model=limits.model,
            caps=_pr_caps(limits),
            later_turn_caps=AgentCaps(
                limits.chat_turn_usd,
                limits.chat_turn_turns,
                limits.chat_turn_timeout_seconds,
            ),
            instructions=template_for("review"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="work",
            name="Chat on a task",
            description="Works with you in a chat on one task (a work item) in a "
            "worktree made for it, reports to the item with `tt work`, and "
            "files follow-up work it finds.",
            tools_allowed=tuple(IMPLEMENT_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            started_by=StartedBy.ON_DEMAND,
            started_text="By hand, from a task in the Tasks tab; you steer it "
            "by messages.",
            model=limits.implement_model,
            caps=_implement_caps(limits),
            later_turn_caps=None,
            instructions=template_for("work"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="implement",
            name="Implement",
            description="Implements an approved proposal on a new stacked branch, runs "
            "the repo's checks and commits. It opens no PR: you review the "
            "branch first.",
            tools_allowed=tuple(IMPLEMENT_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            started_by=StartedBy.ON_DEMAND,
            started_text="When you approve a proposal.",
            model=limits.implement_model,
            caps=_implement_caps(limits),
            later_turn_caps=None,
            instructions=template_for("implement"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="ticket",
            name="Create ticket",
            description="Creates the one Jira ticket for an approved proposal with "
            "your Jira MCP server and answers its key.",
            tools_allowed=None,
            tools_disallowed=tuple(TICKET_DISALLOWED_TOOLS),
            read_only=False,
            started_by=StartedBy.ON_DEMAND,
            started_text="When you approve a proposal that needs a ticket.",
            model=limits.model,
            caps=AgentCaps(0.25, 12, None),
            later_turn_caps=None,
            instructions=None,
            instructions_note="A short prompt built from the proposal's brief; "
            "no standing instruction text.",
        ),
        AgentDefinition(
            id="propose",
            name="Propose",
            description="Reads your systems (Jira, GitHub, Slack and the like) and "
            "proposes software work worth doing, as structured proposals.",
            tools_allowed=None,
            tools_disallowed=tuple(PROPOSER_DISALLOWED),
            read_only=True,
            started_by=StartedBy.AUTOMATIC,
            started_text="Automatically when a slot is free, on a cadence and "
            "after you decide proposals (while agents run).",
            model=limits.propose_model,
            caps=AgentCaps(
                limits.propose_run_usd,
                limits.propose_run_turns,
                limits.propose_timeout_seconds,
            ),
            later_turn_caps=None,
            instructions=None,
            instructions_note="Built per run from the tracked repos, the "
            "proposals so far and the curated guidelines.",
        ),
        AgentDefinition(
            id="curate",
            name="Curate guidelines",
            description="Rewrites the guidelines the proposer follows from every "
            "proposal you approved or declined.",
            tools_allowed=None,
            tools_disallowed=tuple(PROPOSER_DISALLOWED),
            read_only=True,
            started_by=StartedBy.AUTOMATIC,
            started_text="Automatically after you decide proposals.",
            model=limits.propose_model,
            caps=AgentCaps(limits.propose_run_usd, 3, limits.propose_timeout_seconds),
            later_turn_caps=None,
            instructions=None,
            instructions_note="Built per run from the decided proposals and the "
            "guidelines as they stand.",
        ),
        AgentDefinition(
            id="classify",
            name="Classify comment authors",
            description="Judges whether review comments on a PR were written by a "
            "person or an AI, so the card counts bots' comments right.",
            tools_allowed=(),
            tools_disallowed=(),
            read_only=True,
            started_by=StartedBy.AUTOMATIC,
            started_text="Automatically for comments not yet judged, when "
            "classifying is on.",
            model=limits.classify_model,
            caps=AgentCaps(
                limits.classify_call_usd,
                1,
                limits.classify_timeout_seconds,
                usd_per_day=limits.classify_usd_per_day,
            ),
            later_turn_caps=None,
            instructions=CLASSIFY_SYSTEM_PROMPT,
            instructions_note=None,
        ),
        AgentDefinition(
            id="reflect",
            name="Self review",
            description="Reads a digest of the last 24 hours of interactive and "
            "autonomous sessions and adds a finding (what worked well and "
            "what did not in the system's behavior, with evidence, and one "
            "recommended change) to the Self tab.",
            tools_allowed=(),
            tools_disallowed=tuple(REFLECT_DISALLOWED_TOOLS),
            read_only=True,
            started_by=StartedBy.DAILY,
            started_text="Once every 24 hours while the agents may run, and "
            "from the Run now button on the Self tab.",
            model=limits.reflect_model,
            caps=AgentCaps(
                limits.reflect_run_usd,
                limits.reflect_run_turns,
                limits.reflect_timeout_seconds,
            ),
            later_turn_caps=None,
            instructions=REFLECT_INSTRUCTIONS,
            instructions_note=None,
        ),
        AgentDefinition(
            id="act",
            name="Act on a finding",
            description="Carries out the recommendation of a Self finding: it may "
            "read and change files and run commands (in the toolbelt checkout "
            "to start with, and in your own configuration when the "
            "recommendation needs it), follows each repo's rules, does nothing "
            "outside the recommendation and stops with a short report. A chat "
            "you can steer by message.",
            tools_allowed=tuple(ACT_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            started_by=StartedBy.ON_DEMAND,
            started_text="By hand, with Act on this on a finding of the Self tab "
            "(never automatically).",
            model=limits.act_model,
            caps=AgentCaps(
                limits.act_run_usd, limits.act_run_turns, limits.act_timeout_seconds
            ),
            later_turn_caps=None,
            instructions=template_for("act"),
            instructions_note=None,
        ),
    ]

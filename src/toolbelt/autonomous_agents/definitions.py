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
class AgentDefinition:
    #: The trigger name a run of it is recorded under (or a name for an agent
    #: that records no run).
    id: str
    name: str
    does: str
    #: ``None``: every tool not in ``tools_disallowed`` (the user's MCP servers
    #: are whatever is installed).
    tools_allowed: tuple[str, ...] | None
    tools_disallowed: tuple[str, ...]
    #: It cannot change files or run commands.
    read_only: bool
    #: What else bounds it: where it works, whose settings it follows.
    scope: str
    started_by: StartedBy
    started_text: str
    model: str
    #: One run's caps, in words.
    caps: str
    #: The instruction text as a template (``{...}`` fields are filled per
    #: run); ``None`` when it is built per run from other data.
    instructions: str | None
    #: What the instructions are built from, when ``instructions`` is ``None``.
    instructions_note: str | None


def _pr_caps(limits: AgentLimits) -> str:
    return (
        f"${limits.run_usd:.2f}, {limits.run_turns} turns, "
        f"{limits.run_timeout_seconds // 60} minutes"
    )


def _implement_caps(limits: AgentLimits) -> str:
    return (
        f"${limits.implement_run_usd:.2f}, {limits.implement_run_turns} turns, "
        f"{limits.implement_timeout_seconds // 60} minutes"
    )


def _pr_run(trigger: str, name: str, does: str, limits: AgentLimits) -> AgentDefinition:
    return AgentDefinition(
        id=trigger,
        name=name,
        does=does,
        tools_allowed=tuple(ALLOWED_TOOLS),
        tools_disallowed=tuple(DISALLOWED_TOOLS),
        read_only=False,
        scope=(
            "Only the task's own worktree; the repo's CLAUDE.md applies. "
            "Commits and pushes with `toolbelt git save`, never force-pushes."
        ),
        started_by=StartedBy.AUTOMATIC,
        started_text=(
            "Automatically when the PR needs it and the task is eligible (Start "
            "runs on); by hand with Run an agent now or anyway. One run covers "
            "every issue a branch has."
        ),
        model=limits.model,
        caps=_pr_caps(limits),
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
            does="Reviews a branch that has no PR yet for correctness, design "
            "and fit with the repo, and gives a verdict (approve or changes).",
            tools_allowed=tuple(VALIDATE_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=True,
            scope="The branch's worktree; it changes nothing and posts nowhere.",
            started_by=StartedBy.ON_DEMAND,
            started_text="By hand, with Validate on a task that has no PR.",
            model=limits.model,
            caps=_pr_caps(limits),
            instructions=template_for("validate"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="review",
            name="Review comment",
            does="Answers a comment you leave on a branch's diff in the Review "
            "view from the code, and makes the change when the comment asks "
            "for one. Later comments continue the same session.",
            tools_allowed=tuple(ALLOWED_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            scope="The branch's worktree; it does not commit, push or open a PR.",
            started_by=StartedBy.ON_DEMAND,
            started_text="By your comment on the diff when no agent has worked "
            "on the branch yet.",
            model=limits.model,
            caps=(
                f"{_pr_caps(limits)} for the first answer; each later turn "
                f"${limits.chat_turn_usd:.2f}, {limits.chat_turn_turns} turns, "
                f"{limits.chat_turn_timeout_seconds // 60} minutes"
            ),
            instructions=template_for("review"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="work",
            name="Chat on a task",
            does="Works with you in a chat on one task (a work item) in a "
            "worktree made for it, reports to the item with `tt work`, and "
            "files follow-up work it finds.",
            tools_allowed=tuple(IMPLEMENT_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            scope="The task's worktree; it follows your own CLAUDE.md and "
            "skills as well as the repo's.",
            started_by=StartedBy.ON_DEMAND,
            started_text="By hand, from a task in the Tasks tab; you steer it "
            "by messages.",
            model=limits.implement_model,
            caps=f"{_implement_caps(limits)} per turn",
            instructions=template_for("work"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="implement",
            name="Implement",
            does="Implements an approved proposal on a new stacked branch, runs "
            "the repo's checks and commits. It opens no PR: you review the "
            "branch first.",
            tools_allowed=tuple(IMPLEMENT_TOOLS),
            tools_disallowed=tuple(DISALLOWED_TOOLS),
            read_only=False,
            scope="The new branch's worktree; it follows your own CLAUDE.md "
            "and skills as well as the repo's.",
            started_by=StartedBy.ON_DEMAND,
            started_text="When you approve a proposal.",
            model=limits.implement_model,
            caps=_implement_caps(limits),
            instructions=template_for("implement"),
            instructions_note=None,
        ),
        AgentDefinition(
            id="ticket",
            name="Create ticket",
            does="Creates the one Jira ticket for an approved proposal with "
            "your Jira MCP server and answers its key.",
            tools_allowed=None,
            tools_disallowed=tuple(TICKET_DISALLOWED_TOOLS),
            read_only=False,
            scope="Your user-level MCP servers; no shell and no file edits.",
            started_by=StartedBy.ON_DEMAND,
            started_text="When you approve a proposal that needs a ticket.",
            model=limits.model,
            caps="$0.25, 12 turns",
            instructions=None,
            instructions_note="A short prompt built from the proposal's brief; "
            "no standing instruction text.",
        ),
        AgentDefinition(
            id="propose",
            name="Propose",
            does="Reads your systems (Jira, GitHub, Slack and the like) and "
            "proposes software work worth doing, as structured proposals.",
            tools_allowed=None,
            tools_disallowed=tuple(PROPOSER_DISALLOWED),
            read_only=True,
            scope="Your user-level MCP servers, skills and plugins; it cannot "
            "run commands or edit files.",
            started_by=StartedBy.AUTOMATIC,
            started_text="Automatically when a slot is free, on a cadence and "
            "after you decide proposals (while agents run).",
            model=limits.propose_model,
            caps=(
                f"${limits.propose_run_usd:.2f}, {limits.propose_run_turns} "
                f"turns, {limits.propose_timeout_seconds // 60} minutes"
            ),
            instructions=None,
            instructions_note="Built per run from the tracked repos, the "
            "proposals so far and the curated guidelines.",
        ),
        AgentDefinition(
            id="curate",
            name="Curate guidelines",
            does="Rewrites the guidelines the proposer follows from every "
            "proposal you approved or declined.",
            tools_allowed=None,
            tools_disallowed=tuple(PROPOSER_DISALLOWED),
            read_only=True,
            scope="No settings, skills or MCP servers; it only writes text.",
            started_by=StartedBy.AUTOMATIC,
            started_text="Automatically after you decide proposals.",
            model=limits.propose_model,
            caps=f"${limits.propose_run_usd:.2f}, 3 turns, "
            f"{limits.propose_timeout_seconds // 60} minutes",
            instructions=None,
            instructions_note="Built per run from the decided proposals and the "
            "guidelines as they stand.",
        ),
        AgentDefinition(
            id="classify",
            name="Classify comment authors",
            does="Judges whether review comments on a PR were written by a "
            "person or an AI, so the card counts bots' comments right.",
            tools_allowed=(),
            tools_disallowed=(),
            read_only=True,
            scope="No tools, settings or files: one turn over the comments' text.",
            started_by=StartedBy.AUTOMATIC,
            started_text="Automatically for comments not yet judged, when "
            "classifying is on.",
            model=limits.classify_model,
            caps=f"${limits.classify_call_usd:.2f} per call, 1 turn, "
            f"{limits.classify_timeout_seconds} seconds; "
            f"${limits.classify_usd_per_day:.2f} per day in all",
            instructions=CLASSIFY_SYSTEM_PROMPT,
            instructions_note=None,
        ),
        AgentDefinition(
            id="reflect",
            name="Self review",
            does="Reads a digest of the last 24 hours of interactive and "
            "autonomous sessions and adds a finding (themes, frustrations, "
            "unproductivity, recommendation) to the Self tab.",
            tools_allowed=(),
            tools_disallowed=tuple(REFLECT_DISALLOWED_TOOLS),
            read_only=True,
            scope="No settings, skills or MCP servers; it only writes text, "
            "from a digest toolbelt builds of the transcripts.",
            started_by=StartedBy.DAILY,
            started_text="Once every 24 hours while the agents may run, and "
            "from the Run now button on the Self tab.",
            model=limits.propose_model,
            caps=f"${limits.propose_run_usd:.2f}, 3 turns, "
            f"{limits.propose_timeout_seconds // 60} minutes",
            instructions=REFLECT_INSTRUCTIONS,
            instructions_note=None,
        ),
    ]

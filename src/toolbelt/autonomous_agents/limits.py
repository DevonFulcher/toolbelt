"""The limits autonomous agents run under, with conservative defaults.

Override any of them in ``agents:`` of ``$XDG_CONFIG_HOME/toolbelt/config.yaml``
(default ``~/.config/toolbelt``)::

    agents:
      run_usd: 0.50
      global_usd_per_day: 5

Whether agents run at all, and whether they start runs or only decide, are not
configuration: they are switches in the UI, off until turned on (see
``AGENTS_ENABLED_SETTING`` and ``AGENTS_LAUNCH_SETTING``).
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

AGENTS_ENABLED_SETTING = "agents_enabled"
#: Whether decided tasks actually get a run. Off, agents are in a dry run:
#: tasks are decided and nothing is started.
AGENTS_LAUNCH_SETTING = "agents_launch"

#: The next actions an agent is started for: what a run is for.
TRIGGERS = ("resolve_conflicts", "resolve_comments", "fix_ci")

#: The trigger recorded for a validate run: a review of a branch with no PR,
#: started by hand. Not one of ``TRIGGERS``: the dispatcher never starts it.
VALIDATE = "validate"

#: The trigger recorded for a worker run: it implements an approved proposal on
#: a branch made for it (see ``toolbelt.proposals``). Not one of ``TRIGGERS``:
#: the dispatcher never starts it, ``ui.proposal_worker`` does.
IMPLEMENT = "implement"

#: The trigger recorded for a chat started from a work item (``tt work``, the
#: Tasks tab): open-ended work the user steers by messages, in a worktree made
#: for it. Not one of ``TRIGGERS``: only a person starts it.
WORK = "work"

#: The trigger recorded for a chat that a comment on a branch's diff starts when
#: no agent has worked on the branch yet (``toolbelt.ui.review_ask``): the
#: comment is the first message and later comments continue the session. Not
#: one of ``TRIGGERS``: only a person starts it.
REVIEW_CHAT = "review"

#: The trigger recorded for a run that carries out a Self finding's
#: recommendation (``autonomous_agents.actor``). Not one of ``TRIGGERS``: only
#: the Act on this button on the Self tab starts it, never a feed.
ACT = "act"


class AgentLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = "claude-sonnet-5-5"
    #: The model that classifies who wrote a PR comment (``ui.comment_authors``):
    #: a short judgement of a few comments, so the cheaper one.
    classify_model: str = "claude-haiku-5-5"
    #: A proposer run reads several systems and writes long proposals, so it
    #: gets a better model and more room than a run on one PR.
    propose_model: str = "claude-sonnet-5-5"
    propose_run_usd: float = Field(default=1.0, gt=0)
    propose_run_turns: int = Field(default=60, gt=0)
    propose_timeout_seconds: int = Field(default=20 * 60, gt=0)
    #: A self review (``reflect``) reads one digest and writes one finding: no
    #: tools, so a few turns; the model, dollars, turns and seconds are its own,
    #: shown on its definition in the Agents view.
    reflect_model: str = "claude-sonnet-5-5"
    reflect_run_usd: float = Field(default=1.0, gt=0)
    reflect_run_turns: int = Field(default=3, gt=0)
    reflect_timeout_seconds: int = Field(default=10 * 60, gt=0)
    #: An act run carries out a Self finding's recommendation (it may change
    #: files and run commands, like an implement run) and is a chat the user can
    #: steer, so each turn gets these caps.
    act_model: str = "claude-sonnet-5-5"
    act_run_usd: float = Field(default=3.0, gt=0)
    act_run_turns: int = Field(default=120, gt=0)
    act_timeout_seconds: int = Field(default=45 * 60, gt=0)
    #: A worker run implements an approved proposal on a new branch.
    implement_model: str = "claude-sonnet-5-5"
    implement_run_usd: float = Field(default=3.0, gt=0)
    implement_run_turns: int = Field(default=120, gt=0)
    implement_timeout_seconds: int = Field(default=45 * 60, gt=0)
    #: Reading review comments to tell a person's from an AI's (see
    #: ``toolbelt.ui.comment_authors``), with the model above: dollars for one
    #: request, seconds for one request, and dollars in 24 hours for all.
    classify_call_usd: float = Field(default=0.10, gt=0)
    classify_timeout_seconds: int = Field(default=60, gt=0)
    classify_usd_per_day: float = Field(default=0.25, gt=0)
    #: One run: dollars (the SDK stops it), turns, and wall-clock seconds.
    run_usd: float = Field(default=1.50, gt=0)
    run_turns: int = Field(default=40, gt=0)
    run_timeout_seconds: int = Field(default=15 * 60, gt=0)
    #: One chat turn: a message the user sends to a run's session continues it
    #: for this many dollars, turns and seconds (each turn has its own).
    chat_turn_usd: float = Field(default=0.50, gt=0)
    chat_turn_turns: int = Field(default=40, gt=0)
    chat_turn_timeout_seconds: int = Field(default=15 * 60, gt=0)
    #: One task: runs on the same head commit, runs in 24 hours, and dollars
    #: in 24 hours.
    task_runs_per_head: int = Field(default=2, gt=0)
    task_runs_per_day: int = Field(default=3, gt=0)
    task_usd_per_day: float = Field(default=3.0, gt=0)
    #: All agents: dollars in the last 24 hours and in the calendar month
    #: (UTC), separate from the account's own limit.
    global_usd_per_day: float = Field(default=3.0, gt=0)
    global_usd_per_month: float = Field(default=30.0, gt=0)
    #: Wait this long after a task's run ends before starting another.
    backoff_seconds: int = Field(default=10 * 60, ge=0)
    #: A task is picked up only if its branch was committed to within this
    #: many working days (weekends do not count).
    active_working_days: int = Field(default=3, gt=0)
    #: A PR that keeps getting re-blocked is left to you: this many reviews
    #: by bots, or this many commits whose CI failed.
    thrash_bot_reviews: int = Field(default=3, gt=0)
    thrash_failed_commits: int = Field(default=3, gt=0)


def load_limits(config_file: Path) -> AgentLimits:
    """The limits in ``agents:`` of ``config_file`` over the defaults."""
    if not config_file.exists():
        return AgentLimits()
    config = yaml.safe_load(config_file.read_text()) or {}
    return AgentLimits.model_validate(config.get("agents") or {})

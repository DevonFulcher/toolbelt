"""What the daily self-review agent reports: one finding about how the system
(agents, toolbelt, hooks, claims, instructions, tooling and the way the user
and agents work together) behaved over a period: what worked well, what did
not, each backed by evidence, and one recommended change.

The agent ends its final message with one JSON line, like every agent's report
(see ``instructions.report_summary``): ``summary`` is the sentence the run
shows, the rest is the finding. ``FindingContent.from_report`` validates it. A
finding is stored in the stack database and never edited or deleted.

The shapes are plain dataclasses so that reading them back from the database
stays cheap at start-up.
"""

import json
from dataclasses import dataclass


class InvalidFinding(ValueError):
    """The agent's report does not fit the shape of a finding."""


@dataclass(frozen=True)
class FindingContent:
    #: The span the finding covers, as the agent wrote it.
    period: str
    #: Short observations about system behavior, each with its evidence. At
    #: least one of ``worked_well`` and ``did_not_work`` is not empty.
    worked_well: tuple[str, ...]
    did_not_work: tuple[str, ...]
    #: One specific change to the system, written so that another agent can
    #: carry it out without more context.
    recommendation: str

    @staticmethod
    def from_report(final_message: str) -> FindingContent:
        """The finding in the JSON line that ends ``final_message``."""
        lines = final_message.strip().splitlines()
        try:
            report = json.loads(lines[-1]) if lines else None
        except json.JSONDecodeError as error:
            raise InvalidFinding("the message does not end in a JSON line") from error
        if not isinstance(report, dict):
            raise InvalidFinding("the message does not end in a JSON object")
        worked_well = _texts(report, "worked_well")
        did_not_work = _texts(report, "did_not_work")
        if not worked_well and not did_not_work:
            raise InvalidFinding("worked_well and did_not_work must not both be empty")
        return FindingContent(
            period=_text(report, "period"),
            worked_well=worked_well,
            did_not_work=did_not_work,
            recommendation=_text(report, "recommendation"),
        )


@dataclass(frozen=True)
class Finding:
    id: str
    #: When it was written (UTC, ISO 8601): the end of the period.
    created_at: str
    content: FindingContent
    #: The run that wrote it.
    run_id: str | None
    model: str


def _text(report: dict, key: str) -> str:
    value = report.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InvalidFinding(f"{key} must be non-empty text")
    return value.strip()


def _texts(report: dict, key: str) -> tuple[str, ...]:
    value = report.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise InvalidFinding(f"{key} must be a list of text")
    return tuple(v.strip() for v in value if v.strip())

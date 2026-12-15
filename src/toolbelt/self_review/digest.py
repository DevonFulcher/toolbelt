"""Reads the last day's Claude Code transcripts into the bounded text the
self-review agent is given, instead of the raw transcripts.

Every session transcript under the projects directory that has rows in the
window is read: interactive sessions, and the sessions of autonomous runs (told
apart by the session ids on the run records). For each session it keeps what
shows how the work went: the user's own messages, the interruptions and
corrections among them, tool calls that failed, identical calls made again and
again, files edited over and over, how long the session was active against
idle, and what it cost. The result is cut to a character budget, the costliest
sessions first.
"""

import itertools
import json
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from toolbelt.git.stack.store import AgentRun
from toolbelt.token_spend.pricing import price_usage

#: A gap between two rows longer than this is the user away, not working.
IDLE_GAP = timedelta(minutes=30)
#: The run record's trigger of the self-review itself: its own session is not
#: reviewed.
REFLECT_TRIGGER = "reflect"

DEFAULT_MAX_CHARS = 50_000
_MESSAGE_CHARS = 240
_FIRST_PROMPT_CHARS = 400
_MAX_CORRECTIONS = 8
_MAX_OTHER_MESSAGES = 6
_MAX_ERROR_SAMPLES = 5
_MAX_REPEATS = 4
#: The same call this many times in a session is a retry loop.
_REPEAT_THRESHOLD = 3
#: A file edited this many times in a session is churn.
_CHURN_THRESHOLD = 4
_MAX_FAILED_RUNS = 5
_MAX_COSTLY_RUNS = 8

#: Phrases with which a person corrects or pushes back on an agent.
_CORRECTION = re.compile(
    r"\b(no[,.!]|don'?t|do not|stop|wrong|not what|that'?s not|i said|i asked|"
    r"again|why (did|are|is|do)|revert|undo|you (forgot|missed|didn'?t|ignored)|"
    r"still (not|broken|fails|failing)|instead)\b",
    re.IGNORECASE,
)
_INTERRUPTED = "[Request interrupted by user"
#: Rows that are not part of the conversation and can be very large.
_SKIPPED_ROW_PREFIX = '{"type":"api-request'
#: What names a tool call's target, the first the call's input has.
_TARGET_KEYS = ("command", "file_path", "path", "pattern", "url", "query")
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


def _cut(text: str, limit: int) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1] + "…"


def _duration(span: timedelta) -> str:
    minutes = int(span.total_seconds() // 60)
    return f"{minutes // 60}h{minutes % 60:02d}m"


def _target_of(tool_input: dict[str, Any]) -> str:
    for key in _TARGET_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return _cut(value, 120)
    return ""


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


@dataclass
class SessionDigest:
    session_id: str
    #: The title Claude Code gave the session, when it has one.
    title: str
    #: The last part of the working directory the session ran in.
    project: str
    #: ``interactive``, or the autonomous runs the session belongs to.
    kind: str
    first_at: datetime
    last_at: datetime
    active: timedelta
    cost_usd: float
    prompts: int
    interruptions: int
    compactions: int
    tool_calls: int
    first_prompt: str
    corrections: list[str]
    other_messages: list[str]
    #: Tool errors by tool name, and a few distinct samples.
    tool_errors: Counter[str]
    error_samples: list[str]
    #: Identical calls made at least ``_REPEAT_THRESHOLD`` times: ``(tool,
    #: target, times)``.
    repeated_calls: list[tuple[str, str, int]]
    #: Files edited at least ``_CHURN_THRESHOLD`` times: ``(path, times)``.
    edit_churn: list[tuple[str, int]]

    def render(self) -> str:
        span = f"{self.first_at:%H:%M}-{self.last_at:%H:%M} UTC"
        head = (
            f"### [{self.kind}] {self.title or '(untitled)'}: {self.project}, "
            f"{_duration(self.active)} active ({span}), ${self.cost_usd:.2f}"
        )
        errors = sum(self.tool_errors.values())
        by_tool = ", ".join(f"{t} {n}" for t, n in self.tool_errors.most_common(4))
        lines = [
            head,
            f"- {self.prompts} prompts, {self.interruptions} interruptions, "
            f"{len(self.corrections)} corrections, {self.compactions} "
            f"compactions; {self.tool_calls} tool calls, {errors} failed"
            + (f" ({by_tool})" if by_tool else ""),
        ]
        if self.first_prompt:
            lines.append(f'- First prompt: "{self.first_prompt}"')
        if self.corrections:
            lines.append("- Interruptions and corrections:")
            lines += [f'  - "{m}"' for m in self.corrections]
        if self.other_messages:
            lines.append("- Other messages from the user:")
            lines += [f'  - "{m}"' for m in self.other_messages]
        if self.error_samples:
            lines.append("- Failed tool calls:")
            lines += [f"  - {m}" for m in self.error_samples]
        if self.repeated_calls:
            lines.append("- The same call again and again:")
            lines += [f"  - {t} {x} ({n} times)" for t, x, n in self.repeated_calls]
        if self.edit_churn:
            lines.append("- Files edited over and over:")
            lines += [f"  - {path} ({n} edits)" for path, n in self.edit_churn]
        return "\n".join(lines)


@dataclass
class Digest:
    start: datetime
    end: datetime
    sessions: list[SessionDigest]
    #: Every autonomous run that started in the window.
    runs: list[AgentRun]

    def is_empty(self) -> bool:
        return not self.sessions

    def render(self, max_chars: int = DEFAULT_MAX_CHARS) -> str:
        """The digest as text of at most about ``max_chars`` characters: the
        totals, the autonomous runs, then the sessions, costliest first, as many
        as fit."""
        autonomous = [s for s in self.sessions if s.kind != "interactive"]
        header = [
            (
                f"# Sessions from {self.start:%Y-%m-%d %H:%M} to "
                f"{self.end:%Y-%m-%d %H:%M} UTC"
            ),
            (
                f"{len(self.sessions) - len(autonomous)} interactive sessions and "
                f"{len(autonomous)} autonomous ones; "
                f"{sum(s.prompts for s in self.sessions)} prompts, "
                f"{sum(s.interruptions for s in self.sessions)} interruptions, "
                f"{sum(sum(s.tool_errors.values()) for s in self.sessions)} failed "
                f"tool calls; ${sum(s.cost_usd for s in self.sessions):.2f} in all "
                "(subagents included)."
            ),
            self._runs_text(),
        ]
        text = "\n".join(line for line in header if line)
        shown = 0
        for session in sorted(self.sessions, key=lambda s: -s.cost_usd):
            block = session.render()
            if len(text) + len(block) + 2 > max_chars:
                break
            text += "\n\n" + block
            shown += 1
        if shown < len(self.sessions):
            text += (
                f"\n\n({len(self.sessions) - shown} cheaper sessions are left out "
                "to keep this short.)"
            )
        return text

    def _runs_text(self) -> str:
        if not self.runs:
            return ""
        states = Counter(run.state for run in self.runs)
        counts = ", ".join(f"{n} {state}" for state, n in states.most_common())
        lines = [
            (
                f"Autonomous runs started in the window: {len(self.runs)} ({counts}); "
                f"${sum(run.cost_usd for run in self.runs):.2f}."
            )
        ]
        for run in sorted(self.runs, key=lambda r: -r.cost_usd)[:_MAX_COSTLY_RUNS]:
            lines.append(
                f"- {run.trigger} on {run.branch or run.task_id}: {run.state}, "
                f"{run.turns} turns, ${run.cost_usd:.2f}"
            )
        failed = [r for r in self.runs if r.state not in ("succeeded", "running")]
        for run in failed[:_MAX_FAILED_RUNS]:
            lines.append(
                f"- {run.trigger} on {run.branch or run.task_id} {run.state}: "
                f"{_cut(run.error or 'no error recorded', 160)}"
            )
        return "\n".join(lines)


@dataclass
class _SessionReader:
    """Accumulates one session's rows (and its subagents' costs)."""

    window: tuple[datetime, datetime]
    session_id: str = ""
    title: str = ""
    cwd: str = ""
    stamps: list[datetime] = field(default_factory=list)
    prompts: int = 0
    interruptions: int = 0
    compactions: int = 0
    tool_calls: int = 0
    first_prompt: str = ""
    corrections: list[str] = field(default_factory=list)
    other_messages: list[str] = field(default_factory=list)
    tool_errors: Counter[str] = field(default_factory=Counter)
    error_samples: list[str] = field(default_factory=list)
    calls: Counter[tuple[str, str]] = field(default_factory=Counter)
    edits: Counter[str] = field(default_factory=Counter)
    _tool_of_use: dict[str, str] = field(default_factory=dict)
    _usage: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)

    def read(self, lines: Iterable[str], *, conversation: bool = True) -> None:
        """Takes in the rows of a transcript; a subagent's are read for what
        they cost only (``conversation=False``)."""
        for line in lines:
            if line.startswith(_SKIPPED_ROW_PREFIX):
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("type") == "custom-title" and conversation:
                self.title = str(row.get("customTitle", ""))
                continue
            at = self._time_of(row)
            if at is None or not self.window[0] <= at < self.window[1]:
                continue
            match row.get("type"):
                case "assistant":
                    self._assistant(row, conversation)
                case "user" if conversation:
                    self._user(row)
                case "system" if conversation:
                    if row.get("subtype") == "compact_boundary":
                        self.compactions += 1
                case _:
                    continue
            if conversation:
                self.session_id = self.session_id or str(row.get("sessionId", ""))
                self.cwd = self.cwd or str(row.get("cwd") or "")
                if not row.get("isSidechain"):
                    self.stamps.append(at)

    @staticmethod
    def _time_of(row: dict[str, Any]) -> datetime | None:
        stamp = row.get("timestamp")
        if not isinstance(stamp, str):
            return None
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            return None

    def _assistant(self, row: dict[str, Any], conversation: bool) -> None:
        message = row.get("message") or {}
        if message.get("id") and message.get("usage") and message.get("model"):
            # A response is written on several rows: the last one's usage wins.
            self._usage[message["id"]] = (message["model"], message["usage"])
        if not conversation or row.get("isSidechain"):
            return
        for block in message.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = str(block.get("name", ""))
            tool_input = block.get("input") or {}
            self._tool_of_use[str(block.get("id"))] = name
            self.tool_calls += 1
            target = _target_of(tool_input)
            self.calls[(name, target)] += 1
            if name in _EDIT_TOOLS and target:
                self.edits[target] += 1

    def _user(self, row: dict[str, Any]) -> None:
        if row.get("isSidechain"):
            return
        content = (row.get("message") or {}).get("content")
        blocks = (
            [{"type": "text", "text": content}] if isinstance(content, str) else content
        )
        texts: list[str] = []
        for block in blocks or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                self._tool_result(block)
            elif block.get("type") == "text":
                texts.append(str(block.get("text", "")))
        if row.get("isMeta") or row.get("isCompactSummary") or not texts:
            return
        text = "\n".join(texts).strip()
        # The harness's own notes (reminders, command output) are not the user.
        if not text or text.startswith("<"):
            return
        if _INTERRUPTED in text:
            self.interruptions += 1
            self.corrections.append(_cut(text, _MESSAGE_CHARS))
            return
        self.prompts += 1
        if not self.first_prompt:
            self.first_prompt = _cut(text, _FIRST_PROMPT_CHARS)
        elif _CORRECTION.search(text):
            self.corrections.append(_cut(text, _MESSAGE_CHARS))
        else:
            self.other_messages.append(_cut(text, _MESSAGE_CHARS))

    def _tool_result(self, block: dict[str, Any]) -> None:
        if not block.get("is_error"):
            return
        tool = self._tool_of_use.get(str(block.get("tool_use_id")), "?")
        self.tool_errors[tool] += 1
        sample = f'{tool}: "{_cut(_result_text(block.get("content")), 160)}"'
        if (
            sample not in self.error_samples
            and len(self.error_samples) < _MAX_ERROR_SAMPLES
        ):
            self.error_samples.append(sample)

    def active_time(self) -> timedelta:
        stamps = sorted(self.stamps)
        return sum(
            (b - a for a, b in itertools.pairwise(stamps) if b - a <= IDLE_GAP),
            timedelta(),
        )

    def cost_usd(self) -> float:
        return sum(
            price_usage(model, usage) or 0.0 for model, usage in self._usage.values()
        )

    def finish(self, kind: str) -> SessionDigest | None:
        if not self.stamps:
            return None
        spread = _evenly(self.other_messages, _MAX_OTHER_MESSAGES)
        return SessionDigest(
            session_id=self.session_id,
            title=self.title,
            project=Path(self.cwd).name if self.cwd else "",
            kind=kind,
            first_at=min(self.stamps),
            last_at=max(self.stamps),
            active=self.active_time(),
            cost_usd=self.cost_usd(),
            prompts=self.prompts,
            interruptions=self.interruptions,
            compactions=self.compactions,
            tool_calls=self.tool_calls,
            first_prompt=self.first_prompt,
            corrections=self.corrections[:_MAX_CORRECTIONS],
            other_messages=spread,
            tool_errors=self.tool_errors,
            error_samples=self.error_samples,
            repeated_calls=[
                (tool, target, n)
                for (tool, target), n in self.calls.most_common(_MAX_REPEATS)
                if n >= _REPEAT_THRESHOLD and target
            ],
            edit_churn=[
                (path, n)
                for path, n in self.edits.most_common(_MAX_REPEATS)
                if n >= _CHURN_THRESHOLD
            ],
        )


def _evenly(items: Sequence[str], count: int) -> list[str]:
    """At most ``count`` of ``items``, spread across them."""
    if len(items) <= count:
        return list(items)
    step = len(items) / count
    return [items[int(i * step)] for i in range(count)]


class TranscriptDigester:
    def __init__(self, *, projects: Path, runs: Sequence[AgentRun]) -> None:
        """``projects``: where Claude Code keeps transcripts; ``runs``: the
        autonomous runs on record (their sessions are labelled as theirs)."""
        self._projects = projects
        self._runs = runs

    def digest(self, start: datetime, end: datetime) -> Digest:
        """What happened in the sessions between ``start`` and ``end``."""
        runs_of: dict[str, list[AgentRun]] = {}
        for run in self._runs:
            if run.session_id:
                runs_of.setdefault(run.session_id, []).append(run)
        sessions: list[SessionDigest] = []
        for path in sorted(self._projects.glob("*/*.jsonl")):
            if datetime.fromtimestamp(path.stat().st_mtime, start.tzinfo) < start:
                continue
            runs = runs_of.get(path.stem, [])
            if any(run.trigger == REFLECT_TRIGGER for run in runs):
                continue
            reader = _SessionReader((start, end))
            reader.read(path.read_text(errors="replace").splitlines())
            for subagent in sorted(path.parent.glob(f"{path.stem}/subagents/*.jsonl")):
                reader.read(
                    subagent.read_text(errors="replace").splitlines(),
                    conversation=False,
                )
            digested = reader.finish(_kind_of(runs))
            if digested is not None:
                digested.session_id = digested.session_id or path.stem
                sessions.append(digested)
        in_window = [r for r in self._runs if start <= r.started_at < end]
        return Digest(
            start=start,
            end=end,
            sessions=sessions,
            runs=[r for r in in_window if r.trigger != REFLECT_TRIGGER],
        )


def _kind_of(runs: Sequence[AgentRun]) -> str:
    if not runs:
        return "interactive"
    jobs = ", ".join(sorted({f"{r.trigger} {r.branch}".strip() for r in runs}))
    return f"autonomous {jobs} ({runs[-1].state})"

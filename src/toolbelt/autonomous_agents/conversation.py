"""What an autonomous run said and did, read from its Claude session.

A run uses a session id chosen up front (``agent_runs.session_id``), so its
transcript is ``<projects>/<project>/<session id>.jsonl`` from the first
message on. Every row of it becomes an entry of the conversation, whole: text
is never clipped here (the page folds what is long), a tool call and its result
are one entry, and a row this module does not know is kept as an ``other``
entry with its JSON.

``TranscriptReader`` reads a transcript incrementally: it remembers how far it
read and parses only the lines written since, so following a run costs what the
run wrote, not the transcript's size.
"""

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from toolbelt.ui import api_models as api

#: The start of the prompt a run is resumed with once the user answered its
#: question (``instructions.build_resume_prompt``).
ANSWER_PROMPT_START = "The user answered your question."


def find_transcript(session_id: str, projects: Path) -> Path | None:
    return next(iter(projects.glob(f"*/{session_id}.jsonl")), None)


def _first_line(text: str) -> str:
    return text.strip().split("\n", 1)[0].strip()


def _tool_summary(name: str, tool_input: dict[str, Any]) -> str:
    """A tool call in a line: the command, or the file, or the pattern."""
    if name == "Bash":
        description = tool_input.get("description")
        command = _first_line(str(tool_input.get("command", "")))
        return str(description) if description else command
    for key in ("file_path", "pattern", "path", "url", "query"):
        if key in tool_input:
            return str(tool_input[key])
    return _first_line(json.dumps(tool_input))


def _tool_detail(name: str, tool_input: dict[str, Any]) -> api.ToolDetail | None:
    """The fields of a call to a tool toolbelt knows (``None``: another tool,
    or an input that does not have the fields)."""
    try:
        match name:
            case "Bash":
                return api.BashDetail(
                    tool="Bash",
                    command=str(tool_input["command"]),
                    description=tool_input.get("description"),
                    timeout=tool_input.get("timeout"),
                    run_in_background=bool(tool_input.get("run_in_background")),
                )
            case "Read":
                return api.ReadDetail(
                    tool="Read",
                    file_path=str(tool_input["file_path"]),
                    offset=tool_input.get("offset"),
                    limit=tool_input.get("limit"),
                )
            case "Edit":
                return api.EditDetail(
                    tool="Edit",
                    file_path=str(tool_input["file_path"]),
                    old_string=str(tool_input["old_string"]),
                    new_string=str(tool_input["new_string"]),
                    replace_all=bool(tool_input.get("replace_all")),
                )
            case "Write":
                return api.WriteDetail(
                    tool="Write",
                    file_path=str(tool_input["file_path"]),
                    content=str(tool_input["content"]),
                )
            case "Grep":
                return api.GrepDetail(
                    tool="Grep",
                    pattern=str(tool_input["pattern"]),
                    path=tool_input.get("path"),
                    glob=tool_input.get("glob"),
                )
            case "Glob":
                return api.GlobDetail(
                    tool="Glob",
                    pattern=str(tool_input["pattern"]),
                    path=tool_input.get("path"),
                )
            case _:
                return None
    except KeyError, ValueError:
        # A call missing a field a tool needs is shown by its ``input``.
        return None


def _usage(usage: Any) -> api.RunUsage | None:
    if not isinstance(usage, dict):
        return None
    return api.RunUsage(
        input=int(usage.get("input_tokens") or 0),
        output=int(usage.get("output_tokens") or 0),
        cache_read=int(usage.get("cache_read_input_tokens") or 0),
        cache_creation=int(usage.get("cache_creation_input_tokens") or 0),
    )


def _result_text(content: Any) -> tuple[str, int]:
    """The text of a tool result and how many image blocks it has."""
    if isinstance(content, str):
        return content, 0
    texts: list[str] = []
    images = 0
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image":
            images += 1
        elif "text" in block:
            texts.append(str(block["text"]))
    return "\n".join(texts), images


class TranscriptReader:
    """The entries of one session transcript, read as it grows.

    Thread-safe: the page's requests and the live feed read the same reader.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        #: The working directory of the session (from its first row that has one).
        self.cwd: str | None = None
        self._entries: list[api.ConversationEntry] = []
        self._offset = 0
        #: Where each tool entry is, by ``tool_use_id``, until its result came.
        self._pending: dict[str, int] = {}
        self._prompts = 0
        self._lock = threading.Lock()

    @property
    def total(self) -> int:
        with self._lock:
            return len(self._entries)

    def poll(self) -> int | None:
        """Reads what was written since the last call. Returns the index of the
        first entry that is new or changed (a pending tool call that got its
        result), ``None`` when nothing was."""
        with self._lock:
            return self._poll()

    def window(
        self, *, before: int | None, after: int | None, limit: int
    ) -> tuple[list[api.ConversationEntry], int, bool]:
        """Entries after ``after`` (the page is catching up), else the last
        ``limit`` before ``before`` (everything: the end). Returns them, the
        total, and whether there are entries before the first returned."""
        with self._lock:
            total = len(self._entries)
            if after is not None:
                start = max(after + 1, 0)
                return self._entries[start : start + limit], total, start > 0
            end = total if before is None else max(min(before, total), 0)
            start = max(end - limit, 0)
            return self._entries[start:end], total, start > 0

    def from_index(self, index: int) -> tuple[list[api.ConversationEntry], int]:
        with self._lock:
            return self._entries[index:], len(self._entries)

    def _poll(self) -> int | None:
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return None
        if size < self._offset:
            # Rewritten, not appended to: read it all again.
            self._entries, self._pending, self._offset, self._prompts = [], {}, 0, 0
        if size == self._offset:
            return None
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            data = handle.read(size - self._offset)
        end = data.rfind(b"\n") + 1
        if end == 0:
            # A row still being written.
            return None
        self._offset += end
        changed = len(self._entries)
        for line in data[:end].splitlines():
            if line.strip():
                changed = min(changed, self._read_line(line))
        return changed if changed < len(self._entries) else None

    def _read_line(self, line: bytes) -> int:
        """Reads one row; returns the lowest index it added or changed."""
        before = len(self._entries)
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            row = None
        if not isinstance(row, dict):
            self._add(
                lambda i: api.OtherEntry(
                    kind="other",
                    index=i,
                    at=None,
                    uuid=None,
                    sidechain=False,
                    raw={"unparsed": line.decode(errors="replace")},
                    row_type=None,
                )
            )
            return before
        if self.cwd is None and isinstance(row.get("cwd"), str):
            self.cwd = row["cwd"]
        lowest = before
        match row.get("type"):
            case "user":
                lowest = self._user(row)
            case "assistant":
                self._assistant(row)
            case "attachment":
                self._system(row, str((row.get("attachment") or {}).get("type")))
            case "system":
                self._system(row, str(row.get("subtype") or "system"))
            case "summary":
                self._system(row, "summary")
            case "queue-operation":
                self._system(row, f"queue_{row.get('operation')}")
            case "ai-title":
                self._system(row, "ai_title")
            case "cost-state":
                self._system(row, "cost_state")
            case _:
                self._add(lambda i: self._other(i, row))
        return min(lowest, before)

    def _common(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "at": row.get("timestamp"),
            "uuid": row.get("uuid"),
            "sidechain": bool(row.get("isSidechain")),
        }

    def _add(self, make: Callable[[int], api.ConversationEntry]) -> None:
        self._entries.append(make(len(self._entries)))

    def _other(self, index: int, row: dict[str, Any]) -> api.OtherEntry:
        return api.OtherEntry(
            kind="other",
            index=index,
            **self._common(row),
            raw=row,
            row_type=row.get("type") if isinstance(row.get("type"), str) else None,
        )

    def _system(self, row: dict[str, Any], subtype: str) -> None:
        data = row["attachment"] if row.get("type") == "attachment" else row
        self._add(
            lambda i: api.SystemEntry(
                kind="system",
                index=i,
                **self._common(row),
                raw=None,
                subtype=subtype,
                data=data,
            )
        )

    def _assistant(self, row: dict[str, Any]) -> None:
        message = row.get("message") or {}
        content = message.get("content")
        blocks = (
            [{"type": "text", "text": content}] if isinstance(content, str) else content
        )
        shared: dict[str, Any] = {
            "message_id": message.get("id"),
            "model": message.get("model"),
            "usage": _usage(message.get("usage")),
            "stop_reason": message.get("stop_reason"),
        }
        for block in blocks or []:
            if not isinstance(block, dict):
                continue
            self._entries.append(
                self._assistant_block(len(self._entries), row, shared, block)
            )

    def _assistant_block(
        self, index: int, row: dict[str, Any], shared: dict[str, Any], block: Any
    ) -> api.ConversationEntry:
        common = {"index": index, **self._common(row), **shared}
        match block.get("type"):
            case "text":
                text = str(block.get("text", ""))
                return api.TextEntry(
                    kind="text",
                    raw=block,
                    text=text,
                    text_length=len(text),
                    **common,
                )
            case "thinking":
                text = str(block.get("thinking", ""))
                return api.ThinkingEntry(
                    kind="thinking",
                    # The signature is the API's proof of the block, not
                    # something to read.
                    raw={k: v for k, v in block.items() if k != "signature"},
                    text=text,
                    text_length=len(text),
                    redacted=text == "" and bool(block.get("signature")),
                    **common,
                )
            case "tool_use":
                name = str(block.get("name", ""))
                tool_input = block.get("input") or {}
                tool_use_id = str(block.get("id", ""))
                self._pending[tool_use_id] = index
                return api.ToolEntry(
                    kind="tool",
                    raw={"use": block, "result": None},
                    tool_use_id=tool_use_id,
                    name=name,
                    input=tool_input,
                    summary=_tool_summary(name, tool_input),
                    detail=_tool_detail(name, tool_input),
                    result=None,
                    result_length=0,
                    result_images=0,
                    result_at=None,
                    is_error=False,
                    pending=True,
                    **common,
                )
            case _:
                entry = self._other(index, row)
                kind = block.get("type")
                return entry.model_copy(
                    update={
                        "raw": block,
                        "row_type": kind if isinstance(kind, str) else None,
                    }
                )

    def _user(self, row: dict[str, Any]) -> int:
        """A user row: the turn's text and images, and the results of tool
        calls. Returns the lowest index changed (a result fills an earlier
        tool entry)."""
        content = (row.get("message") or {}).get("content")
        blocks = (
            [{"type": "text", "text": content}] if isinstance(content, str) else content
        )
        texts: list[str] = []
        images = 0
        lowest = len(self._entries)
        results = [
            b
            for b in blocks or []
            if isinstance(b, dict) and b.get("type") == "tool_result"
        ]
        for block in blocks or []:
            if not isinstance(block, dict):
                continue
            match block.get("type"):
                case "tool_result":
                    lowest = min(lowest, self._result(row, block, len(results) == 1))
                case "text":
                    texts.append(str(block.get("text", "")))
                case "image":
                    images += 1
        if row.get("isCompactSummary") or row.get("isMeta"):
            self._system(
                row, "compact_summary" if row.get("isCompactSummary") else "meta"
            )
        elif texts or images:
            text = "\n".join(texts)
            self._add(lambda i: self._prompt(i, row, text, images))
        return lowest

    def _prompt(
        self, index: int, row: dict[str, Any], text: str, images: int
    ) -> api.PromptEntry:
        sidechain = bool(row.get("isSidechain"))
        origin: Literal["task", "answer", "user", "subagent"]
        if sidechain:
            origin = "subagent"
        elif self._prompts == 0:
            origin = "task"
        elif text.startswith(ANSWER_PROMPT_START):
            origin = "answer"
        else:
            origin = "user"
        if not sidechain:
            self._prompts += 1
        return api.PromptEntry(
            kind="prompt",
            index=index,
            **self._common(row),
            raw=row.get("message"),
            text=text,
            text_length=len(text),
            origin=origin,
            images=images,
        )

    def _result(self, row: dict[str, Any], block: dict[str, Any], alone: bool) -> int:
        index = self._pending.pop(str(block.get("tool_use_id")), None)
        if index is None:
            self._add(lambda i: self._other(i, row).model_copy(update={"raw": block}))
            return len(self._entries) - 1
        entry = self._entries[index]
        assert isinstance(entry, api.ToolEntry)
        text, images = _result_text(block.get("content"))
        self._entries[index] = entry.model_copy(
            update={
                "result": text,
                "result_length": len(text),
                "result_images": images,
                "result_at": row.get("timestamp"),
                "is_error": bool(block.get("is_error")),
                "pending": False,
                "raw": {
                    "use": entry.raw["use"],
                    "result": block,
                    # The harness's structured result of the call, when the row
                    # holds just that one.
                    **(
                        {"tool_use_result": row["toolUseResult"]}
                        if alone and "toolUseResult" in row
                        else {}
                    ),
                },
            }
        )
        return index

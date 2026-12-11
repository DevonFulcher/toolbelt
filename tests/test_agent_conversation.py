"""A run's conversation, read whole from its Claude session transcript."""

import json
from pathlib import Path

from toolbelt.autonomous_agents.conversation import TranscriptReader, find_transcript
from toolbelt.ui import api_models as api

AT = "2026-10-14T15:00:00Z"


def write(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def append(path: Path, rows: list[dict]) -> None:
    with path.open("a") as out:
        out.write("".join(json.dumps(row) + "\n" for row in rows))


def user(content, **extra) -> dict:
    return {
        "type": "user",
        "timestamp": AT,
        "uuid": "u",
        "message": {"role": "user", "content": content},
        **extra,
    }


def assistant(blocks: list[dict], **extra) -> dict:
    return {
        "type": "assistant",
        "timestamp": AT,
        "uuid": "a",
        "message": {
            "id": "msg_1",
            "model": "claude-haiku-5-5",
            "stop_reason": "tool_use",
            "usage": {
                "input_tokens": 3,
                "output_tokens": 400,
                "cache_read_input_tokens": 50_000,
                "cache_creation_input_tokens": 700,
            },
            "role": "assistant",
            "content": blocks,
        },
        **extra,
    }


def tool_use(tool_id: str, name: str, tool_input: dict) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def tool_result(tool_id: str, content, **extra) -> dict:
    return {
        "type": "tool_result",
        "tool_use_id": tool_id,
        "content": content,
        **extra,
    }


def read_all(path: Path) -> list[api.ConversationEntry]:
    reader = TranscriptReader(path)
    reader.poll()
    return reader.window(before=None, after=None, limit=1000)[0]


def test_every_kind_of_row_becomes_an_entry_and_nothing_is_dropped(tmp_path: Path):
    long_text = "x" * 10_000
    path = write(
        tmp_path / "p" / "s.jsonl",
        [
            {"type": "queue-operation", "operation": "enqueue", "content": "Fix CI."},
            user("Fix CI.", cwd="/wt/a"),
            {
                "type": "attachment",
                "timestamp": AT,
                "attachment": {"type": "budget_usd", "used": 0, "total": 0.25},
            },
            assistant(
                [
                    {"type": "thinking", "thinking": "", "signature": "SIG"},
                    {"type": "text", "text": long_text},
                    tool_use(
                        "t1",
                        "Bash",
                        {"command": "gh pr view 1\nmore", "description": "View"},
                    ),
                    tool_use(
                        "t2",
                        "Edit",
                        {"file_path": "a.py", "old_string": "a", "new_string": "b"},
                    ),
                    tool_use("t3", "Bash", {"command": "false"}),
                    tool_use("t4", "Mystery", {"x": 1}),
                    {"type": "server_tool_use", "id": "s", "name": "web"},
                ]
            ),
            user(
                [
                    tool_result("t1", "OPEN"),
                    tool_result("t2", [{"type": "text", "text": "edited"}]),
                    tool_result("t3", "exit 1", is_error=True),
                    tool_result(
                        "t4",
                        [
                            {"type": "image", "source": {}},
                            {"type": "text", "text": "pic"},
                        ],
                    ),
                ]
            ),
            user("sub task", isSidechain=True),
            {"type": "system", "subtype": "compact_boundary", "content": "compacted"},
            {"type": "summary", "summary": "earlier work"},
            {"type": "ai-title", "aiTitle": "Fix CI"},
            {"type": "cost-state", "totalCostUSD": 0.1},
            {"type": "last-prompt", "lastPrompt": "Fix CI."},
            {"type": "from-the-future", "x": 1},
        ],
    )

    entries = read_all(path)

    assert [e.index for e in entries] == list(range(len(entries)))
    assert [e.kind for e in entries] == [
        "system",  # queue_enqueue
        "prompt",
        "system",  # budget_usd
        "thinking",
        "text",
        "tool",
        "tool",
        "tool",
        "tool",
        "other",  # server_tool_use
        "prompt",  # sidechain
        "system",  # compact_boundary
        "system",  # summary
        "system",  # ai_title
        "system",  # cost_state
        "other",  # last-prompt
        "other",  # unknown
    ]
    by_kind = {}
    for e in entries:
        by_kind.setdefault(e.kind, []).append(e)
    thinking = by_kind["thinking"][0]
    assert thinking.redacted is True and "signature" not in thinking.raw
    text = by_kind["text"][0]
    assert text.text == "x" * 10_000 and text.text_length == 10_000  # not clipped
    assert text.model == "claude-haiku-5-5" and text.message_id == "msg_1"
    assert text.usage == api.RunUsage(
        input=3, output=400, cache_read=50_000, cache_creation=700
    )
    assert [s.subtype for s in by_kind["system"]] == [
        "queue_enqueue",
        "budget_usd",
        "compact_boundary",
        "summary",
        "ai_title",
        "cost_state",
    ]
    assert by_kind["system"][1].data == {"type": "budget_usd", "used": 0, "total": 0.25}
    assert [(p.origin, p.sidechain) for p in by_kind["prompt"]] == [
        ("task", False),
        ("subagent", True),
    ]
    assert [o.row_type for o in by_kind["other"]] == [
        "server_tool_use",
        "last-prompt",
        "from-the-future",
    ]
    assert by_kind["other"][2].raw == {"type": "from-the-future", "x": 1}


def test_a_tool_call_and_its_result_are_one_entry_with_the_full_input(tmp_path: Path):
    path = write(
        tmp_path / "s.jsonl",
        [
            assistant(
                [
                    tool_use(
                        "t1", "Bash", {"command": "gh pr view 1", "description": "View"}
                    ),
                    tool_use(
                        "t2",
                        "Edit",
                        {
                            "file_path": "a.py",
                            "old_string": "a",
                            "new_string": "b",
                            "replace_all": True,
                        },
                    ),
                    tool_use("t3", "Bash", {"command": "false"}),
                    tool_use("t4", "Mystery", {"x": 1}),
                    tool_use("t5", "Read", {"file_path": "r.py", "offset": 3}),
                ]
            ),
            user(
                [
                    tool_result("t1", "OPEN"),
                    tool_result("t3", "exit 1", is_error=True),
                    tool_result(
                        "t4",
                        [
                            {"type": "image", "source": {}},
                            {"type": "text", "text": "pic"},
                        ],
                    ),
                ],
                toolUseResult="structured",
            ),
        ],
    )

    bash, edit, failed, mystery, read = read_all(path)

    assert bash.name == "Bash" and bash.input == {
        "command": "gh pr view 1",
        "description": "View",
    }
    assert bash.summary == "View"
    assert (
        isinstance(bash.detail, api.BashDetail)
        and bash.detail.command == "gh pr view 1"
    )
    assert (bash.result, bash.pending, bash.is_error, bash.result_at) == (
        "OPEN",
        False,
        False,
        AT,
    )
    assert isinstance(edit.detail, api.EditDetail)
    assert (
        edit.detail.old_string,
        edit.detail.new_string,
        edit.detail.replace_all,
    ) == ("a", "b", True)
    assert edit.pending is True and edit.result is None  # no result yet
    assert (failed.result, failed.is_error) == ("exit 1", True)
    assert (
        mystery.detail is None
        and mystery.result == "pic"
        and mystery.result_images == 1
    )
    assert mystery.summary == '{"x": 1}'
    assert isinstance(read.detail, api.ReadDetail) and read.detail.offset == 3
    # The row held three results, so no single structured result is attached.
    assert set(bash.raw) == {"use", "result"}


def test_a_lone_result_keeps_the_harness_structured_result(tmp_path: Path):
    path = write(
        tmp_path / "s.jsonl",
        [
            assistant([tool_use("t1", "Read", {"file_path": "a"})]),
            user([tool_result("t1", "body")], toolUseResult={"file": {"path": "a"}}),
        ],
    )

    (entry,) = read_all(path)

    assert entry.raw["tool_use_result"] == {"file": {"path": "a"}}


def test_a_prompt_with_images_counts_them_and_an_answer_is_told_from_a_message(
    tmp_path: Path,
):
    path = write(
        tmp_path / "s.jsonl",
        [
            user("Task."),
            user("The user answered your question.\n\nA"),
            user([{"type": "text", "text": "Look:"}, {"type": "image", "source": {}}]),
        ],
    )

    prompts = read_all(path)

    assert [(p.origin, p.images) for p in prompts] == [
        ("task", 0),
        ("answer", 0),
        ("user", 1),
    ]
    assert prompts[2].text == "Look:"


def test_reading_is_incremental_and_a_result_changes_the_entry_it_answers(
    tmp_path: Path,
):
    path = write(
        tmp_path / "s.jsonl",
        [user("Go."), assistant([tool_use("t1", "Bash", {"command": "ls"})])],
    )
    reader = TranscriptReader(path)

    assert reader.poll() == 0
    assert reader.poll() is None  # nothing new: no read
    append(
        path,
        [
            user([tool_result("t1", "a b")]),
            assistant([{"type": "text", "text": "Done."}]),
        ],
    )

    # The tool entry (index 1) changed and one entry was added.
    assert reader.poll() == 1
    entries, total = reader.from_index(1)
    assert total == 3
    assert [e.kind for e in entries] == ["tool", "text"]
    assert entries[0].result == "a b" and entries[0].pending is False
    assert [e.index for e in reader.window(before=None, after=None, limit=10)[0]] == [
        0,
        1,
        2,
    ]


def test_a_row_still_being_written_waits_for_its_newline(tmp_path: Path):
    path = tmp_path / "s.jsonl"
    whole = json.dumps(user("Go.")) + "\n"
    path.write_text(whole + json.dumps(user("Half."))[:20])
    reader = TranscriptReader(path)

    assert reader.poll() == 0
    assert reader.total == 1
    with path.open("a") as out:
        out.write(json.dumps(user("Half."))[20:] + "\n")

    assert reader.poll() == 1
    assert reader.total == 2


def test_a_missing_transcript_reads_nothing_until_it_is_written(tmp_path: Path):
    reader = TranscriptReader(tmp_path / "s.jsonl")

    assert reader.poll() is None and reader.total == 0


def test_a_big_transcript_is_paged_from_the_end_with_earlier_and_later_cursors(
    tmp_path: Path,
):
    path = write(tmp_path / "s.jsonl", [user(f"m{i}") for i in range(10)])
    reader = TranscriptReader(path)
    reader.poll()

    last, total, earlier = reader.window(before=None, after=None, limit=3)
    assert ([e.index for e in last], total, earlier) == ([7, 8, 9], 10, True)
    before, _, earlier = reader.window(before=7, after=None, limit=3)
    assert ([e.index for e in before], earlier) == ([4, 5, 6], True)
    first, _, earlier = reader.window(before=4, after=None, limit=10)
    assert ([e.index for e in first], earlier) == ([0, 1, 2, 3], False)
    later, _, _ = reader.window(before=None, after=7, limit=10)
    assert [e.index for e in later] == [8, 9]


def test_a_garbled_line_is_kept_as_an_other_entry(tmp_path: Path):
    path = tmp_path / "s.jsonl"
    path.write_text("not json\n" + json.dumps(user("Go.")) + "\n")

    garbled, prompt = read_all(path)

    assert garbled.kind == "other" and garbled.raw == {"unparsed": "not json"}
    assert prompt.kind == "prompt"


def test_the_transcript_is_found_by_session_id_in_any_project(tmp_path: Path):
    write(tmp_path / "-wt-a" / "s1.jsonl", [])

    assert find_transcript("s1", tmp_path) == tmp_path / "-wt-a" / "s1.jsonl"
    assert find_transcript("nope", tmp_path) is None

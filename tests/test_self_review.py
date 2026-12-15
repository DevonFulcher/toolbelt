"""The self-review: the finding's shape, the transcript digest, a run of the
agent (with a fake model), when the feed starts one and ``/api/self``."""

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage
from fastapi.testclient import TestClient

from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.reflector import ReflectRunner
from toolbelt.git.stack import store as store_module
from toolbelt.git.stack.store import AgentRun, StackStore, TokenCounts
from toolbelt.self_review.digest import TranscriptDigester
from toolbelt.self_review.model import FindingContent, InvalidFinding
from toolbelt.ui.app import create_app
from toolbelt.ui.pr_fetch import PrSnapshot
from toolbelt.ui.self_feed import SelfFeed, self_wait

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

REPORT = {
    "summary": "Quiet day with one retry loop.",
    "period": "2026-12-14 12:00 to 2026-12-15 12:00 UTC",
    "worked_well": ["The validate run on devon/a passed in 4 turns for $0.30"],
    "did_not_work": ["Had to repeat the restart rule", "pnpm test ran six times"],
    "recommendation": "Add the restart rule to **AGENTS.md**.",
}


def final_message(report: dict) -> str:
    return "Summary text.\n" + json.dumps(report)


def row(kind: str, at: datetime, **fields) -> str:
    return json.dumps(
        {"type": kind, "timestamp": at.isoformat(), "sessionId": "s1", **fields}
    )


def user(at: datetime, content) -> str:
    return row(
        "user", at, cwd="/w/toolbelt", message={"role": "user", "content": content}
    )


def assistant(at: datetime, blocks: list, message_id: str = "m1") -> str:
    return row(
        "assistant",
        at,
        cwd="/w/toolbelt",
        message={
            "id": message_id,
            "model": "claude-sonnet-5-5",
            "content": blocks,
            "usage": {"input_tokens": 1000, "output_tokens": 500},
        },
    )


def tool_use(tool_id: str, name: str, **tool_input) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def write_session(projects: Path, session_id: str, lines: list[str]) -> None:
    folder = projects / "-w-toolbelt"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session_id}.jsonl").write_text("\n".join(lines) + "\n")


def busy_session(at: datetime) -> list[str]:
    lines = [
        json.dumps({"type": "custom-title", "customTitle": "Fix the tab"}),
        user(at, "Add a tab"),
        user(at + timedelta(minutes=1), "no, I said use the existing view"),
        user(at + timedelta(minutes=2), "[Request interrupted by user]"),
        user(at + timedelta(minutes=2), "<system-reminder>ignore me</system-reminder>"),
    ]
    for n in range(4):
        base = at + timedelta(minutes=3 + n)
        lines.append(
            assistant(
                base,
                [tool_use(f"t{n}", "Bash", command="pnpm test")],
                message_id=f"a{n}",
            )
        )
        lines.append(
            user(
                base + timedelta(seconds=10),
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": f"t{n}",
                        "is_error": True,
                        "content": "Exit code 1\nboom",
                    }
                ],
            )
        )
    # A long idle gap, then more work.
    lines.append(user(at + timedelta(hours=3), "thanks, ship it"))
    return lines


def test_a_finding_is_read_from_the_json_line_that_ends_the_message():
    content = FindingContent.from_report(final_message(REPORT))

    assert content.worked_well == (
        "The validate run on devon/a passed in 4 turns for $0.30",
    )
    assert content.recommendation.startswith("Add the restart rule")


@pytest.mark.parametrize(
    "message",
    [
        "no json here",
        final_message({**REPORT, "worked_well": [], "did_not_work": []}),
        final_message({"x": 1}),
    ],
)
def test_a_report_that_does_not_fit_is_refused(message):
    with pytest.raises(InvalidFinding):
        FindingContent.from_report(message)


def test_the_digest_keeps_what_shows_how_the_session_went(tmp_path):
    start = NOW - timedelta(hours=24)
    write_session(tmp_path, "s1", busy_session(NOW - timedelta(hours=6)))

    digest = TranscriptDigester(projects=tmp_path, runs=[]).digest(start, NOW)
    (session,) = digest.sessions
    text = digest.render()

    assert (session.prompts, session.interruptions) == (3, 1)
    assert sum(session.tool_errors.values()) == 4
    assert session.repeated_calls == [("Bash", "pnpm test", 4)]
    assert session.cost_usd > 0
    # The three hours of silence are idle, not active.
    assert session.active < timedelta(minutes=30)
    assert '"no, I said use the existing view"' in text
    assert "Fix the tab" in text
    assert "ignore me" not in text


def test_rows_outside_the_window_are_left_out(tmp_path):
    write_session(tmp_path, "s1", busy_session(NOW - timedelta(hours=40)))

    digest = TranscriptDigester(projects=tmp_path, runs=[]).digest(
        NOW - timedelta(hours=24), NOW
    )

    assert digest.is_empty()


def run_record(**changes) -> AgentRun:
    base = {
        "run_id": "r1",
        "task_id": "t",
        "repo_id": 1,
        "branch": "feat",
        "trigger": "fix_ci",
        "head_sha": "",
        "model": "m",
        "state": "failed",
        "started_at": NOW - timedelta(hours=5),
        "ended_at": NOW - timedelta(hours=4),
        "session_id": "s1",
        "turns": 1,
        "cost_usd": 0.5,
        "tokens": TokenCounts(),
        "summary": None,
        "error": "CI would not pass",
    }
    return AgentRun(**{**base, **changes})


def test_an_autonomous_runs_session_is_labelled_and_its_run_listed(tmp_path):
    write_session(tmp_path, "s1", busy_session(NOW - timedelta(hours=6)))

    digest = TranscriptDigester(projects=tmp_path, runs=[run_record()]).digest(
        NOW - timedelta(hours=24), NOW
    )
    text = digest.render()

    assert "[autonomous fix_ci feat (failed)]" in text
    assert "CI would not pass" in text


def test_the_self_reviews_own_session_is_not_reviewed(tmp_path):
    write_session(tmp_path, "s1", busy_session(NOW - timedelta(hours=6)))
    runs = [run_record(trigger="reflect")]

    digest = TranscriptDigester(projects=tmp_path, runs=runs).digest(
        NOW - timedelta(hours=24), NOW
    )

    assert digest.is_empty()


def test_the_digest_is_cut_to_its_budget_keeping_the_costliest(tmp_path):
    for n in range(5):
        write_session(tmp_path, f"s{n}", busy_session(NOW - timedelta(hours=6)))

    digest = TranscriptDigester(projects=tmp_path, runs=[]).digest(
        NOW - timedelta(hours=24), NOW
    )

    assert len(digest.render(max_chars=1500)) < 2000
    assert "cheaper sessions are left out" in digest.render(max_chars=1500)


def result_message(text: str) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="reflect-session",
        total_cost_usd=0.1,
        usage={"input_tokens": 1, "output_tokens": 1},
        result=text,
    )


class Rig:
    def __init__(
        self, tmp_path: Path, text: str = final_message(REPORT), *, sessions=True
    ):
        self.db = tmp_path / "stacks.db"
        self.projects = tmp_path / "projects"
        self.projects.mkdir()
        if sessions:
            write_session(self.projects, "s1", busy_session(NOW - timedelta(hours=6)))
        self.calls: list[dict] = []

        async def query(*, prompt: str, options) -> AsyncIterator:
            self.calls.append({"prompt": prompt, "options": options})
            yield AssistantMessage(content=[], model="m", usage={}, message_id="m1")
            yield result_message(text)

        self.runner = ReflectRunner(
            db_path=lambda: self.db,
            workdir=lambda: tmp_path / "self",
            projects=lambda: self.projects,
            limits=AgentLimits(),
            wall_clock=lambda: NOW,
            query=query,
        )

    async def run(self) -> None:
        await self.runner.start()
        assert self.runner.running is not None
        await self.runner.running

    def read(self):
        store = StackStore(self.db)
        try:
            return store.agent_runs(), store.findings()
        finally:
            store.close()


def test_a_run_stores_the_finding_and_records_itself(tmp_path):
    rig = Rig(tmp_path)

    asyncio.run(rig.run())

    (run,), (finding,) = rig.read()
    assert (run.trigger, run.state, run.task_id) == ("reflect", "succeeded", "self")
    assert run.summary == "Quiet day with one retry loop."
    assert finding.run_id == run.run_id
    assert finding.content.did_not_work == (
        "Had to repeat the restart rule",
        "pnpm test ran six times",
    )
    options = rig.calls[0]["options"]
    assert options.setting_sources == [] and "Bash" in options.disallowed_tools
    assert "Fix the tab" in rig.calls[0]["prompt"]


def test_a_report_that_is_not_a_finding_fails_the_run_and_stores_nothing(tmp_path):
    rig = Rig(tmp_path, "just prose")

    asyncio.run(rig.run())

    (run,), findings = rig.read()
    assert run.state == "failed" and "not a finding" in (run.error or "")
    assert findings == []


def test_a_day_with_no_sessions_asks_no_model_and_adds_no_finding(tmp_path):
    rig = Rig(tmp_path, sessions=False)

    asyncio.run(rig.run())

    (run,), findings = rig.read()
    assert run.state == "succeeded" and findings == []
    assert rig.calls == []


def test_a_review_is_due_once_every_24_hours_after_the_last_one_started():
    def last(**changes) -> AgentRun:
        return run_record(trigger="reflect", state="succeeded", **changes)

    assert self_wait(now=NOW, running=False, last_run=None) is None
    assert (
        self_wait(
            now=NOW, running=False, last_run=last(started_at=NOW - timedelta(hours=25))
        )
        is None
    )
    waiting = self_wait(
        now=NOW, running=False, last_run=last(started_at=NOW - timedelta(hours=2))
    )
    assert waiting is not None
    assert waiting.until == NOW - timedelta(hours=2) + timedelta(hours=24)
    assert self_wait(now=NOW, running=True, last_run=None) is not None


class FakeReflect:
    def __init__(self):
        self.running = None
        self.started = 0

    async def start(self) -> str:
        self.started += 1
        return "r"


def feed(tmp_path, *, blockers=(), launching=True):
    fake = FakeReflect()
    return fake, SelfFeed(
        runner=fake,  # type: ignore[arg-type]
        db_path=lambda: tmp_path / "stacks.db",
        blockers=lambda: list(blockers),
        launching=lambda: launching,
        wall_clock=lambda: NOW,
    )


def test_the_feed_starts_a_review_when_none_has_run(tmp_path):
    fake, self_feed = feed(tmp_path)

    asyncio.run(self_feed.step())

    assert fake.started == 1


def test_the_feed_does_not_start_while_agents_may_not_launch(tmp_path):
    fake, self_feed = feed(tmp_path, launching=False)

    asyncio.run(self_feed.step())

    assert fake.started == 0


def test_the_feed_does_not_start_a_second_review_within_24_hours(tmp_path):
    store = StackStore(tmp_path / "stacks.db")
    store.start_agent_run(
        task_id="self",
        repo_id=0,
        branch="",
        trigger="reflect",
        head_sha="",
        model="m",
        at=NOW - timedelta(hours=3),
    )
    store.close()
    fake, self_feed = feed(tmp_path)

    asyncio.run(self_feed.step())

    assert fake.started == 0


async def no_pr(branch: str, root) -> PrSnapshot:
    raise RuntimeError("no network in this test")


def test_the_api_lists_findings_newest_first_and_run_now_adds_one(tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir()
    write_session(projects, "s1", busy_session(datetime.now(UTC) - timedelta(hours=2)))

    async def query(*, prompt: str, options) -> AsyncIterator:
        yield result_message(final_message(REPORT))

    app = create_app(
        fetch=no_pr, tick=0.05, transcripts_dir=lambda: projects, self_query=query
    )
    with TestClient(app) as client:
        assert client.get("/api/self").json()["findings"] == []

        response = client.post("/api/self/run")
        assert response.status_code == 202
        for _ in range(100):
            body = client.get("/api/self").json()
            if body["findings"]:
                break
            asyncio.run(asyncio.sleep(0.05))

    (finding,) = body["findings"]
    assert finding["recommendation"].startswith("Add the restart rule")
    assert finding["run_id"] == response.json()["run_id"]
    assert body["last_run_state"] == "succeeded"
    assert body["running"] is False


def test_findings_stored_with_themes_are_read_with_their_problems_as_did_not_work(
    tmp_path,
):
    created = next(
        i
        for i, migration in enumerate(store_module._MIGRATIONS)
        if any("CREATE TABLE self_findings" in s for s in migration)
    )
    before = store_module._MIGRATIONS[: created + 1]
    db = tmp_path / "stacks.db"
    with sqlite3.connect(db) as conn:
        for migration in before:
            for statement in migration:
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {len(before)}")
        conn.execute(
            "INSERT INTO self_findings (id, created_at, period, themes, "
            "frustrations, unproductivity, recommendation, run_id, model) "
            "VALUES ('old', '2026-12-14T12:00:00+00:00', 'p', '[\"t\"]', "
            "'[\"pushed back\"]', '[\"six retries\"]', 'rec', NULL, 'm')"
        )

    s = StackStore(db)
    try:
        (finding,) = s.findings()
    finally:
        s.close()

    assert finding.content.worked_well == ()
    assert finding.content.did_not_work == ("pushed back", "six retries")
    assert finding.content.recommendation == "rec"

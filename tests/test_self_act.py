"""Acting on a Self finding's recommendation: the prompt, the run (with a fake
model), what the endpoint refuses, the finding's link to its run and the
migration that adds it."""

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from claude_agent_sdk import AssistantMessage, ResultMessage
from fastapi.testclient import TestClient

from toolbelt.autonomous_agents.actor import ACT_TASK, ActRunner, act_prompt
from toolbelt.autonomous_agents.eligibility import Reason
from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.git.stack import store as store_module
from toolbelt.git.stack.store import StackStore, default_db_path
from toolbelt.self_review.model import Finding, FindingContent
from toolbelt.ui.app import create_app
from toolbelt.ui.pr_fetch import PrSnapshot

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
CONTENT = FindingContent(
    period="2026-12-14 12:00 to 2026-12-15 12:00 UTC",
    worked_well=("Run a finished for $0.40",),
    did_not_work=("pnpm test ran six times",),
    recommendation="Add the restart rule to **AGENTS.md**.",
)
REPORT = {"summary": "Added the rule to AGENTS.md.", "acted": True, "needs_human": ""}


def finding(finding_id: str = "f1") -> Finding:
    return Finding(
        id=finding_id,
        created_at=NOW.isoformat(),
        content=CONTENT,
        run_id=None,
        model="m",
    )


def result_message(text: str, *, error: bool = False) -> ResultMessage:
    return ResultMessage(
        subtype="error_during_execution" if error else "success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=error,
        num_turns=1,
        session_id="act-session",
        total_cost_usd=0.2,
        usage={"input_tokens": 1, "output_tokens": 1},
        result=text,
    )


class Rig:
    def __init__(self, tmp_path: Path, *, fail: bool = False, blockers=()):
        self.db = tmp_path / "stacks.db"
        self.workdir = tmp_path / "checkout"
        self.workdir.mkdir()
        self.calls: list[dict] = []
        self.fail = fail
        self.ticks = 0
        #: When set, the fake model waits for it before it answers.
        self.gate: asyncio.Event | None = None
        store = StackStore(self.db)
        store.add_finding(finding())
        store.close()

        async def query(*, prompt: str, options) -> AsyncIterator:
            self.calls.append({"prompt": prompt, "options": options})
            yield AssistantMessage(content=[], model="m", usage={}, message_id="m1")
            if self.gate is not None:
                await self.gate.wait()
            if self.fail:
                yield result_message("boom", error=True)
            else:
                yield result_message("Done.\n" + json.dumps(REPORT))

        self.runner = AgentRunner(
            db_path=lambda: self.db,
            claims_dir=lambda: tmp_path / "claims",
            limits=AgentLimits(act_model="m-act", act_run_usd=2.5),
            wall_clock=self.clock,
            query=query,
        )
        self.actor = ActRunner(
            runner=self.runner,
            db_path=lambda: self.db,
            workdir=lambda: self.workdir,
            blockers=lambda: list(blockers),
            wall_clock=lambda: NOW,
        )

    def clock(self) -> datetime:
        self.ticks += 1
        return NOW + timedelta(seconds=self.ticks)

    async def act(self) -> str:
        run_id = await self.actor.start("f1")
        await self.settled()
        return run_id

    async def settled(self) -> None:
        for task in list(self.runner.running.values()):
            await task

    def read(self):
        store = StackStore(self.db)
        try:
            return store.agent_runs(), store.finding_act_runs()
        finally:
            store.close()


def test_the_prompt_gives_the_finding_and_ends_with_the_recommendation():
    text = act_prompt(finding())

    assert "- Run a finished for $0.40" in text
    assert "- pnpm test ran six times" in text
    assert text.endswith(
        "## Recommendation to carry out\nAdd the restart rule to **AGENTS.md**."
    )


def test_a_run_acts_in_the_checkout_with_the_users_settings_and_is_kept_on_the_finding(
    tmp_path,
):
    rig = Rig(tmp_path)

    run_id = asyncio.run(rig.act())

    (run,), acts = rig.read()
    assert (run.trigger, run.task_id, run.repo_id, run.state) == (
        "act",
        ACT_TASK,
        0,
        "succeeded",
    )
    assert run.model == "m-act"
    assert acts["f1"].run_id == run_id
    assert acts["f1"].summary == "Added the rule to AGENTS.md."
    options = rig.calls[0]["options"]
    assert options.cwd == str(rig.workdir)
    assert options.setting_sources == ["user", "project"]
    assert options.max_budget_usd == 2.5
    assert "Edit" in options.allowed_tools and "Bash" in options.allowed_tools
    assert not any(tool.startswith("mcp__") for tool in options.allowed_tools)
    assert options.mcp_servers == {}
    assert "Add the restart rule" in rig.calls[0]["prompt"]
    assert "Do only what the recommendation says" in options.system_prompt["append"]


def test_it_is_refused_for_an_unknown_finding_a_finished_run_and_a_blocker(tmp_path):
    rig = Rig(tmp_path)
    assert rig.actor.refusal("nope") == "There is no such finding."
    assert rig.actor.refusal("f1") is None

    asyncio.run(rig.act())

    assert rig.actor.refusal("f1") == "This finding was acted on already."


def test_a_blocker_of_the_agents_refuses_it(tmp_path):
    rig = Rig(
        tmp_path, blockers=[Reason("global_spend", "The daily limit is reached.")]
    )

    assert rig.actor.refusal("f1") == "The daily limit is reached."


def test_a_failed_run_may_be_acted_on_again_and_the_new_run_replaces_it(tmp_path):
    rig = Rig(tmp_path, fail=True)
    asyncio.run(rig.act())

    assert rig.actor.refusal("f1") is None
    (_run,), acts = rig.read()
    assert acts["f1"].state == "failed"

    rig.fail = False
    second = asyncio.run(rig.act())

    _, acts = rig.read()
    assert acts["f1"].state == "succeeded" and acts["f1"].run_id == second


def test_the_act_run_is_refused_while_one_is_working(tmp_path):
    rig = Rig(tmp_path)

    async def scenario() -> str | None:
        rig.gate = asyncio.Event()
        await rig.actor.start("f1")
        refused = await asyncio.to_thread(rig.actor.refusal, "f1")
        rig.gate.set()
        await rig.settled()
        return refused

    assert asyncio.run(scenario()) == "An act run is working already."


def test_a_message_continues_the_act_chat_as_a_later_run_of_its_session(tmp_path):
    rig = Rig(tmp_path)

    async def scenario() -> None:
        run_id = await rig.act()
        (first,), _ = rig.read()
        await rig.runner.chat("Also update the docs.", rig.actor._decision(), first)
        await rig.settled()
        assert run_id

    asyncio.run(scenario())

    runs, acts = rig.read()
    assert len(runs) == 2
    assert rig.calls[1]["prompt"] == "Also update the docs."
    assert rig.calls[1]["options"].resume is not None
    # The finding shows the latest run of the chat.
    assert acts["f1"].resumed_from is not None


async def no_pr(branch: str, root) -> PrSnapshot:
    raise RuntimeError("no network in this test")


def wait_for(client: TestClient, done) -> dict:
    for _ in range(200):
        body = client.get("/api/self").json()
        if done(body):
            return body
        time.sleep(0.05)
    raise AssertionError("the view never reached the state")


def test_the_endpoint_answers_202_the_outcome_arrives_on_the_finding_and_a_second_act_is_409(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("TOOLBELT_HOME", str(tmp_path / "home"))

    async def query(*, prompt: str, options) -> AsyncIterator:
        yield result_message("Done.\n" + json.dumps(REPORT))

    store = StackStore(default_db_path())
    store.add_finding(finding())
    store.close()
    app = create_app(
        fetch=no_pr,
        tick=0.05,
        agent_query=query,
        act_workdir=tmp_path,
        claims_dir=lambda: tmp_path / "claims",
    )
    with TestClient(app) as client:
        first = client.post("/api/self/findings/f1/act")
        assert first.status_code == 202
        body = wait_for(
            client,
            lambda b: (
                b["findings"][0]["act"] is not None
                and b["findings"][0]["act"]["state"] == "succeeded"
            ),
        )
        act = body["findings"][0]["act"]
        assert act["run_id"] == first.json()["run_id"]
        assert act["summary"] == "Added the rule to AGENTS.md."
        assert act["can_retry"] is False

        again = client.post("/api/self/findings/f1/act")
        assert again.status_code == 409
        assert "acted on already" in again.json()["detail"]
        assert client.post("/api/self/findings/nope/act").status_code == 409


def test_the_migration_adds_act_run_id_to_existing_findings(tmp_path):
    added = next(
        i
        for i, migration in enumerate(store_module._MIGRATIONS)
        if any("act_run_id" in s for s in migration)
    )
    before = store_module._MIGRATIONS[:added]
    db = tmp_path / "stacks.db"
    with sqlite3.connect(db) as conn:
        for migration in before:
            for statement in migration:
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {len(before)}")
        conn.execute(
            "INSERT INTO self_findings (id, created_at, period, worked_well, "
            "did_not_work, recommendation, run_id, model) "
            "VALUES ('old', '2026-12-14T12:00:00+00:00', 'p', '[]', '[\"x\"]', "
            "'rec', NULL, 'm')"
        )

    s = StackStore(db)
    try:
        assert s.finding_act_runs() == {}
        s.set_finding_act_run("old", "no-such-run")
        assert s.get_finding("old") is not None
    finally:
        s.close()

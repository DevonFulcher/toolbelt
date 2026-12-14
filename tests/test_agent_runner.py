"""One autonomous run: the run record, the claim file, the limits, and how it
ends. The SDK's `query` is a fake that yields real SDK message objects."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

from toolbelt.autonomous_agents.dispatcher import Decision
from toolbelt.autonomous_agents.instructions import (
    build_instructions,
    build_prompt,
)
from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.runner import AgentRunner
from toolbelt.git.stack.store import StackStore
from toolbelt.task_claims.claim_file import parse_claim_file

NOW = datetime(2026, 10, 13, 17, 0, tzinfo=UTC)
LIMITS = AgentLimits(run_timeout_seconds=1)


def decision(trigger: str = "fix_ci", **changes) -> Decision:
    base = {
        "task_id": "t1",
        "repo_id": 1,
        "repo": "api",
        "branch": "devon/a",
        "trigger": trigger,
        "reason": None,
        "head_sha": "abc",
        "decided_at": NOW,
        "pr_number": 7,
        "pr_url": "https://github.com/o/api/pull/7",
        "base_ref": "main",
        "approved": False,
        "worktree": Path("/wt/api/a"),
    }
    return Decision(**{**base, **changes})


USAGE = {"input_tokens": 3, "output_tokens": 400, "cache_read_input_tokens": 50_000}


def assistant(
    message_id: str = "m1", usage: dict | None = None, content: list | None = None
) -> AssistantMessage:
    return AssistantMessage(
        content=content or [],
        model="claude-haiku-5-5",
        usage=usage or USAGE,
        message_id=message_id,
    )


def result(**changes) -> ResultMessage:
    base = {
        "subtype": "success",
        "duration_ms": 1000,
        "duration_api_ms": 800,
        "is_error": False,
        "num_turns": 6,
        "session_id": "sdk-session",
        "total_cost_usd": 0.0412,
        "usage": USAGE,
        "result": 'Fixed the lint error.\n{"pushed": true}',
    }
    return ResultMessage(**{**base, **changes})


class Rig:
    def __init__(
        self, tmp_path: Path, messages=(), *, hang=False, raises=None, clock=None
    ):
        self.db = tmp_path / "stacks.db"
        self.changed = 0
        self.seen_while_working: list = []
        self.claims = tmp_path / "claims"
        self.calls: list[dict] = []
        self.claim_seen_during: dict | None = None
        self.hang = hang

        async def query(*, prompt: str, options) -> AsyncIterator:
            self.calls.append({"prompt": prompt, "options": options})
            self.claim_seen_during = self.read_claim()
            if raises:
                raise raises
            for message in messages:
                yield message
                self.seen_while_working.append(self.runs_now())
            if hang:
                await asyncio.sleep(60)

        self.runner = AgentRunner(
            db_path=lambda: self.db,
            claims_dir=lambda: self.claims,
            limits=LIMITS,
            wall_clock=lambda: NOW,
            query=query,
            heartbeat_seconds=0.05,
            **({"clock": clock} if clock else {}),
        )
        self.runner.on_change = self.count_change

    def count_change(self) -> None:
        self.changed += 1

    def runs_now(self) -> list:
        store = StackStore(self.db)
        try:
            return store.agent_runs()
        finally:
            store.close()

    def read_claim(self) -> dict | None:
        files = list(self.claims.glob("auto.*.json")) if self.claims.exists() else []
        return json.loads(files[0].read_text()) if files else None

    def run(self, d: Decision | None = None):
        async def scenario():
            run_id = await self.runner.start(d or decision())
            await self.runner.running[run_id]
            return run_id

        run_id = asyncio.run(scenario())
        store = StackStore(self.db)
        try:
            (run,) = [r for r in store.agent_runs() if r.run_id == run_id]
        finally:
            store.close()
        return run


def test_a_successful_run_records_what_the_sdk_reports(tmp_path: Path):
    rig = Rig(tmp_path, [assistant(), result()])

    run = rig.run()

    assert (run.state, run.error) == ("succeeded", None)
    assert (run.turns, run.session_id) == (6, "sdk-session")
    assert run.cost_usd == 0.0412
    assert run.tokens.output == 400 and run.tokens.cache_read == 50_000
    assert run.summary and run.summary.startswith("Fixed the lint error.")
    assert (run.task_id, run.trigger, run.head_sha) == ("t1", "fix_ci", "abc")
    assert run.model == LIMITS.model


def test_the_run_is_claimed_the_moment_it_is_recorded(tmp_path: Path):
    rig = Rig(tmp_path, [result()], hang=True)

    async def scenario():
        run_id = await rig.runner.start(decision())
        claim = rig.read_claim()  # before its task has run at all
        await asyncio.sleep(
            0
        )  # let the task begin, as a later request to stop it would
        rig.runner.stop(run_id)
        await rig.runner.running[run_id]
        return run_id, claim

    run_id, claim = asyncio.run(scenario())

    assert claim is not None and claim["holder"] == f"auto.{run_id}"
    assert claim["state"] == "working"


def ticking(step: float = 10.0):
    """A clock that moves ``step`` seconds each time it is read."""
    now = [0.0]

    def clock() -> float:
        now[0] += step
        return now[0]

    return clock


def test_a_working_run_saves_its_turns_cost_and_what_it_is_doing(tmp_path: Path):
    bash = ToolUseBlock(
        id="t1", name="Bash", input={"command": "gh run view 123\nsecond line"}
    )
    rig = Rig(
        tmp_path,
        [
            assistant("m1", content=[TextBlock(text="Looking at the failing job")]),
            assistant("m2", content=[bash]),
            result(),
        ],
        clock=ticking(),
    )

    rig.run()

    first, second, _ = rig.seen_while_working
    assert (first[0].state, first[0].turns, first[0].activity) == (
        "running",
        1,
        "Looking at the failing job",
    )
    assert first[0].cost_usd > 0
    assert (second[0].turns, second[0].activity) == (2, "Running: gh run view 123")


def test_progress_is_saved_at_most_every_few_seconds(tmp_path: Path):
    messages = [
        assistant(f"m{i}", content=[TextBlock(text=f"step {i}")]) for i in range(4)
    ]
    rig = Rig(tmp_path, [*messages, result()], clock=ticking(step=1.0))

    rig.run()

    activities = [seen[0].activity for seen in rig.seen_while_working[:4]]
    assert activities[0] is None  # 1 second after the run began: too soon to save
    assert any(a for a in activities)  # but later messages were saved


def test_the_page_is_told_each_time_progress_is_saved(tmp_path: Path):
    rig = Rig(tmp_path, [assistant(), assistant("m2"), result()], clock=ticking())

    rig.run()

    assert rig.changed >= 3  # two saves while working, one when it ended


def test_a_finished_run_no_longer_has_an_activity(tmp_path: Path):
    rig = Rig(
        tmp_path,
        [assistant(content=[TextBlock(text="working")]), result()],
        clock=ticking(),
    )

    run = rig.run()

    assert run.state == "succeeded" and run.activity is None
    assert run.turns == 6  # the SDK's own total replaces the running count


def test_a_message_with_nothing_to_say_keeps_the_last_activity(tmp_path: Path):
    rig = Rig(
        tmp_path,
        [
            assistant("m1", content=[TextBlock(text="Reading the workflow")]),
            assistant("m2"),
            result(),
        ],
        clock=ticking(),
    )

    rig.run()

    assert rig.seen_while_working[1][0].activity == "Reading the workflow"


def test_the_run_holds_a_v2_claim_while_working_and_releases_it_after(tmp_path: Path):
    rig = Rig(tmp_path, [assistant(), result()])

    run = rig.run()

    during = rig.claim_seen_during
    assert during is not None
    assert (during["version"], during["kind"], during["state"]) == (
        2,
        "autonomous",
        "working",
    )
    assert during["holder"] == f"auto.{run.run_id}" and during["run_id"] == run.run_id
    assert during["claims"][0] == {
        "kind": "worktree",
        "path": "/wt/api/a",
        "touched_at": during["claims"][0]["touched_at"],
    }
    after = rig.read_claim()
    assert after is not None and after["ttl_seconds"] == 0 and after["claims"] == []
    # Both files are ones the reader accepts.
    for document in (during, after):
        parsed = parse_claim_file(
            json.dumps(document), expected_holder=f"auto.{run.run_id}"
        )
        assert (parsed.kind, parsed.version) == ("autonomous", 2)


def test_the_sdk_is_given_the_run_limits_the_worktree_and_the_instructions(
    tmp_path: Path,
):
    rig = Rig(tmp_path, [result()])

    rig.run()

    (call,) = rig.calls
    options = call["options"]
    assert options.model == LIMITS.model
    assert options.cwd == "/wt/api/a"
    assert options.max_turns == LIMITS.run_turns
    assert options.max_budget_usd == LIMITS.run_usd
    assert "Task" in options.disallowed_tools
    assert options.setting_sources == ["project"]
    assert options.system_prompt["preset"] == "claude_code"
    assert "fix the failing CI" in call["prompt"]
    assert "devon/a" in options.system_prompt["append"]
    assert options.session_id


def test_a_run_that_hits_its_turn_or_dollar_cap_says_so(tmp_path: Path):
    for subtype in ("error_max_turns", "error_max_budget_usd"):
        rig = Rig(tmp_path, [result(subtype=subtype, is_error=True)])

        run = rig.run()

        assert (run.state, run.error) == ("cap_reached", subtype)


def test_an_error_result_is_a_failed_run_with_its_text(tmp_path: Path):
    rig = Rig(
        tmp_path,
        [result(subtype="error_during_execution", is_error=True, result="boom")],
    )

    run = rig.run()

    assert (run.state, run.error) == ("failed", "boom")


def test_a_sign_in_failure_says_to_log_in(tmp_path: Path):
    rig = Rig(
        tmp_path,
        [
            result(
                subtype="error_during_execution",
                is_error=True,
                result="Failed to authenticate: OAuth session expired",
            )
        ],
    )

    run = rig.run()

    assert run.state == "failed"
    assert "claude auth login" in (run.error or "")


def test_an_exception_from_the_sdk_is_a_failed_run_not_a_crash(tmp_path: Path):
    rig = Rig(tmp_path, raises=RuntimeError("cli not found"))

    run = rig.run()

    assert (run.state, run.error) == ("failed", "RuntimeError: cli not found")
    claim = rig.read_claim()
    assert claim is not None and claim["ttl_seconds"] == 0


def test_a_run_past_the_time_limit_is_timed_out_and_keeps_what_it_spent(tmp_path: Path):
    rig = Rig(tmp_path, [assistant("m1"), assistant("m1"), assistant("m2")], hang=True)

    run = rig.run()

    assert run.state == "timed_out"
    assert "minutes" in (run.error or "")
    assert run.turns == 2
    assert run.cost_usd > 0
    assert run.tokens.output == 800


def test_stopping_a_run_ends_it_as_stopped(tmp_path: Path):
    rig = Rig(tmp_path, [assistant()], hang=True)
    rig.runner._limits = AgentLimits(run_timeout_seconds=60)

    async def scenario():
        run_id = await rig.runner.start(decision())
        for _ in range(20):
            await asyncio.sleep(0.01)
        task = rig.runner.running[run_id]
        assert rig.runner.stop(run_id) is True
        await task
        return run_id

    run_id = asyncio.run(scenario())
    store = StackStore(rig.db)
    (run,) = [r for r in store.agent_runs() if r.run_id == run_id]
    store.close()

    assert run.state == "stopped"
    assert rig.runner.stop("nope") is False


def test_a_run_ending_without_a_result_is_failed(tmp_path: Path):
    rig = Rig(tmp_path, [assistant()])

    run = rig.run()

    assert (run.state, run.error) == ("failed", "the run ended without a result")


def test_a_decision_without_a_worktree_cannot_start(tmp_path: Path):
    rig = Rig(tmp_path, [result()])

    async def scenario():
        await rig.runner.start(decision(worktree=None))

    try:
        asyncio.run(scenario())
    except ValueError as error:
        assert "worktree" in str(error)
    else:
        raise AssertionError("expected a ValueError")


# ---- the instructions ------------------------------------------------------------------------------


def test_instructions_carry_the_pr_the_worktree_and_the_ground_rules():
    text = build_instructions(decision(), LIMITS)

    assert "https://github.com/o/api/pull/7" in text
    assert "/wt/api/a" in text
    assert "Co-Authored-By: AI Assistant" in text
    assert "Never force-push" in text
    assert 'toolbelt git save -m "<message>"' in text
    assert "never plain `git`" in text and "`needs_human`" in text
    assert (
        "15 minutes" not in text and "about 0 minutes" in text
    )  # LIMITS has a 1 s limit


def test_a_review_chat_is_told_to_answer_the_comment_and_its_prompt_is_the_comment():
    review = decision("review", brief="Comment on a.py:3\n\nWhy?")

    text = build_instructions(review, LIMITS)

    assert "answering the review comments" in text and "/wt/api/a" in text
    assert "Do not commit, push or open a pull request" in text
    assert build_prompt(review) == "Comment on a.py:3\n\nWhy?"


def test_where_a_fix_goes_depends_on_the_prs_state():
    ready = build_instructions(decision(approved=False), LIMITS)
    approved = build_instructions(decision(approved=True), LIMITS)

    assert "draft has no reviewers" not in ready
    assert "not approved yet: commit a non-critical fix" in ready
    assert "however small, is stacked" in approved


def test_each_trigger_has_its_own_task_and_prompt():
    conflicts = build_instructions(decision("resolve_conflicts"), LIMITS)
    ci = build_instructions(decision("fix_ci"), LIMITS)
    comments = build_instructions(decision("resolve_comments"), LIMITS)

    assert "toolbelt git sync" in conflicts and "git merge --abort" in conflicts
    assert "flake" in ci and "CODEOWNERS" in ci and "DRAFT PR" in ci
    assert "NEVER resolve a thread a human started" in comments
    assert "resolve the merge conflicts" in build_prompt(decision("resolve_conflicts"))


def test_a_run_for_several_issues_gets_every_task_in_order_and_a_prompt_naming_all():
    several = decision(
        "resolve_conflicts",
        issues=("resolve_conflicts", "resolve_comments", "fix_ci"),
    )

    text = build_instructions(several, LIMITS)
    prompt = build_prompt(several)

    assert "this PR has 3 issues" in text
    assert "save` once" in text or "single `toolbelt git save`" in text
    assert "why (and what a person must do)" in text
    positions = [
        text.index("resolve the merge conflicts"),
        text.index("deal with the unresolved review comments"),
        text.index("fix the failing CI"),
    ]
    assert positions == sorted(positions)
    assert (
        "resolve the merge conflicts" in prompt
        and "deal with the unresolved review comments" in prompt
        and "fix the failing CI" in prompt
    )


def test_a_run_for_one_issue_is_told_nothing_about_several():
    text = build_instructions(decision("fix_ci", issues=("fix_ci",)), LIMITS)

    assert "Your tasks:" not in text
    assert "fix the failing CI on this PR: branch" in build_prompt(
        decision("fix_ci", issues=("fix_ci",))
    )


def test_a_report_with_a_summary_is_recorded_as_that_summary(tmp_path: Path):
    message = (
        "Long account of everything.\n"
        '{"summary": "Fixed the lint error and pushed.", "pushed": true}'
    )
    rig = Rig(tmp_path, [assistant(), result(result=message)])

    assert rig.run().summary == "Fixed the lint error and pushed."


# ---- chat: the user's message continues the run's session ---------------------------------


def finished_prior(rig: Rig, trigger: str = "fix_ci", state: str = "succeeded"):
    store = StackStore(rig.db)
    run_id = store.start_agent_run(
        task_id="t1",
        repo_id=1,
        branch="devon/a",
        trigger=trigger,
        head_sha="abc",
        model="m",
        at=NOW,
        session_id="first-session",
    )
    store.finish_agent_run(
        run_id, state=state, ended_at=NOW, session_id="first-session", cost_usd=0.1
    )
    prior = store.agent_run(run_id)
    store.close()
    return prior


def chat(rig: Rig, text: str, prior, d: Decision | None = None) -> str:
    async def scenario():
        run_id = await rig.runner.chat(text, d or decision(), prior)
        await rig.runner.running[run_id]
        return run_id

    return asyncio.run(scenario())


def test_a_chat_message_resumes_the_same_session_as_a_linked_run_with_the_text_as_prompt(
    tmp_path: Path,
):
    rig = Rig(tmp_path, [assistant(), result()])
    prior = finished_prior(rig)

    run_id = chat(rig, "Why did you skip the lint rule?", prior)

    (call,) = rig.calls
    assert call["prompt"] == "Why did you skip the lint rule?"
    assert call["options"].resume == "first-session"
    assert call["options"].session_id is None
    assert str(call["options"].cwd) == "/wt/api/a"
    runs = {r.run_id: r for r in rig.runs_now()}
    turn = runs[run_id]
    assert (turn.resumed_from, turn.trigger, turn.state) == (
        prior.run_id,
        "fix_ci",
        "succeeded",
    )
    assert turn.session_id == "sdk-session"  # what the SDK reported
    assert runs[prior.run_id].state == "succeeded"  # the earlier run is left as it is


def test_a_chat_turn_has_its_own_caps_and_the_jobs_tools_and_instructions(
    tmp_path: Path,
):
    rig = Rig(tmp_path, [assistant(), result()])

    chat(rig, "hi", finished_prior(rig))
    chat(rig, "hi", finished_prior(rig, "validate"), decision("validate"))

    fix_ci, validate = (c["options"] for c in rig.calls)
    assert (fix_ci.max_budget_usd, fix_ci.max_turns) == (0.50, 40)
    assert "Edit" in fix_ci.allowed_tools
    assert "Edit" not in validate.allowed_tools  # a validate run stays read-only
    assert "toolbelt git save" in fix_ci.system_prompt["append"]


def test_a_chat_turn_holds_a_claim_while_it_works(
    tmp_path: Path,
):
    rig = Rig(tmp_path, [assistant(), result()])

    chat(rig, "hi", finished_prior(rig))

    assert rig.claim_seen_during is not None
    assert rig.claim_seen_during["claims"][0]["path"] == "/wt/api/a"
    after = rig.read_claim()
    assert after is not None and after["claims"] == []  # released at the end


def test_a_chat_turn_that_runs_past_its_time_cap_is_timed_out(tmp_path: Path):
    rig = Rig(tmp_path, [assistant()], hang=True)
    rig.runner._limits = AgentLimits(chat_turn_timeout_seconds=1)

    run_id = chat(rig, "hi", finished_prior(rig))

    turn = next(r for r in rig.runs_now() if r.run_id == run_id)
    assert turn.state == "timed_out"


def test_a_work_item_chat_run_records_the_item_and_claims_it_by_ref(tmp_path: Path):
    rig = Rig(tmp_path, [result()], hang=True)

    async def scenario():
        run_id = await rig.runner.start(
            decision("work", brief="Do it.", pr_number=None, pr_url=None),
            work_item_id="w-4",
        )
        claim = rig.read_claim()
        await asyncio.sleep(0)
        rig.runner.stop(run_id)
        await rig.runner.running[run_id]
        return run_id, claim

    run_id, claim = asyncio.run(scenario())

    assert claim is not None
    assert [c["kind"] for c in claim["claims"] if c.get("ref") == "w-4"] == ["ref"]
    (run,) = rig.runs_now()
    assert run.run_id == run_id and run.work_item_id == "w-4"


def test_a_work_run_is_told_the_task_and_that_tt_work_is_available():
    d = decision("work", brief="Add the CLI.", pr_number=None, pr_url=None)

    assert "tt work" in build_instructions(d, LIMITS)
    assert "Add the CLI." in build_prompt(d)

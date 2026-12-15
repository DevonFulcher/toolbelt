import time

"""The Agents view's server side: `/api/agents` and the on/off switch."""

import json
from dataclasses import replace
from datetime import timedelta

from fastapi.testclient import TestClient
from test_dispatcher import NOW, PrSnapshot, Rig, holder, rig, status

from toolbelt.autonomous_agents.limits import AGENTS_ENABLED_SETTING
from toolbelt.git.stack.status import PrState
from toolbelt.git.stack.store import (
    RepoIdentity,
    StackStore,
    TokenCounts,
    default_db_path,
)
from toolbelt.ui import api_models as api
from toolbelt.ui.app import create_app


def client_for(r: Rig) -> TestClient:
    app = create_app(
        tracker=lambda: None, wall_clock=lambda: NOW, dispatcher=r.dispatcher
    )
    return TestClient(app)


def set_enabled(value: bool) -> None:
    store = StackStore(default_db_path())
    store.set_setting(AGENTS_ENABLED_SETTING, "true" if value else "false")
    store.close()


def test_agents_are_off_until_switched_on():
    r = rig(a=PrSnapshot(status(), None))
    r.enabled = False
    r.tick()
    client = client_for(r)

    body = api.Agents.model_validate(client.get("/api/agents").json())

    assert (body.enabled, body.launching, body.error) == (False, False, None)
    assert body.dry_run is True
    assert [b.code for b in body.blockers] == ["disabled"]
    assert body.decisions == []
    assert body.limits.run_usd == 1.5


def test_decisions_list_tasks_an_agent_may_take_first_then_those_it_may_not():
    r = rig(
        a=PrSnapshot(status(), None),
        b=PrSnapshot(status(), None),
    )
    r.holders["b"] = (holder("agent", "idle"),)
    r.tick()
    set_enabled(True)

    body = api.Agents.model_validate(client_for(r).get("/api/agents").json())

    assert body.enabled and body.ticked_at is not None
    assert [
        (d.branch, d.trigger, d.reason and d.reason.code) for d in body.decisions
    ] == [
        ("a", "fix_ci", None),
        ("b", "fix_ci", "claimed"),
    ]
    assert body.decisions[0].id == "1:a"


def test_screen_and_sign_in_are_reported_with_the_blockers():
    r = rig(a=PrSnapshot(status(), None))
    r.signed_in = False
    r.tick()

    body = api.Agents.model_validate(client_for(r).get("/api/agents").json())

    assert body.signed_in is False
    assert (body.screen.awake, body.screen.locked) == (True, False)
    assert [b.code for b in body.blockers] == ["auth"]


def test_runs_and_spend_against_the_limits_come_from_the_run_records():
    r = rig(a=PrSnapshot(status(), None))
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "x" / ".git",
            path=default_db_path().parent / "x",
            remote_url=None,
        )
    )
    run_id = store.start_agent_run(
        task_id="id-a",
        repo_id=repo_id,
        branch="a",
        trigger="fix_ci",
        head_sha="abc",
        model="claude-haiku-5-5",
        at=NOW - timedelta(hours=2),
    )
    store.finish_agent_run(
        run_id,
        state="succeeded",
        ended_at=NOW - timedelta(hours=2) + timedelta(minutes=3),
        turns=7,
        cost_usd=0.12,
        tokens=TokenCounts(input=1, output=2),
        summary="Fixed the lint error.",
    )
    store.close()
    r.tick()

    body = api.Agents.model_validate(client_for(r).get("/api/agents").json())

    assert body.spend.last_24_hours_usd == 0.12
    assert body.spend.this_month_usd == 0.12
    (run,) = body.runs
    assert (run.state, run.turns, run.cost_usd) == ("succeeded", 7, 0.12)
    assert (run.branch, run.trigger, run.summary) == (
        "a",
        "fix_ci",
        "Fixed the lint error.",
    )


def test_the_switch_is_stored_and_read_back():
    r = rig(a=PrSnapshot(status(), None))
    client = client_for(r)

    assert client.get("/api/agents").json()["enabled"] is False
    assert client.post("/api/agents/enabled", json={"enabled": True}).json() == {
        "enabled": True
    }
    assert client.get("/api/agents").json()["enabled"] is True
    client.post("/api/agents/enabled", json={"enabled": False})
    assert client.get("/api/agents").json()["enabled"] is False


def test_a_bad_switch_body_is_rejected():
    client = client_for(rig(a=PrSnapshot(status(), None)))

    assert (
        client.post("/api/agents/enabled", json={"enabled": "maybe"}).status_code == 422
    )
    assert client.post("/api/agents/enabled", json={}).status_code == 422


def test_starting_runs_is_a_second_switch_that_is_off_until_turned_on():
    client = client_for(rig(a=PrSnapshot(status(), None)))

    assert client.get("/api/agents").json()["launching"] is False
    assert client.post("/api/agents/launching", json={"launching": True}).json() == {
        "launching": True
    }
    assert client.get("/api/agents").json()["launching"] is True
    assert client.post("/api/agents/launching", json={}).status_code == 422


def test_a_working_run_can_be_stopped_and_an_unknown_one_is_a_404():
    app = create_app(
        tracker=lambda: None,
        wall_clock=lambda: NOW,
        dispatcher=rig(a=PrSnapshot(status(), None)).dispatcher,
    )
    client = TestClient(app)

    class Task:
        cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    task = Task()
    app.state.agent_runner.running["r1"] = task

    assert client.post("/api/agents/runs/r1/stop").json() == {"stopping": True}
    assert task.cancelled is True
    assert client.post("/api/agents/runs/nope/stop").status_code == 404


def _record_run(session_id: str | None, state: str = "succeeded") -> str:
    store = StackStore(default_db_path())
    repo_id = store.ensure_repo(
        RepoIdentity(
            git_common_dir=default_db_path().parent / "x" / ".git",
            path=default_db_path().parent / "x",
            remote_url=None,
        )
    )
    run_id = store.start_agent_run(
        task_id="id-a",
        repo_id=repo_id,
        branch="a",
        trigger="fix_ci",
        head_sha="abc",
        model="claude-haiku-5-5",
        at=NOW,
        session_id=session_id,
    )
    if state != "running":
        store.finish_agent_run(
            run_id,
            state=state,
            ended_at=NOW,
            session_id=session_id,
            turns=1,
            cost_usd=0.0,
            tokens=TokenCounts(),
        )
    store.close()
    return run_id


def _write_transcript(session_id: str, rows: list[dict]) -> None:
    from toolbelt.token_spend.transcripts import projects_dir

    path = projects_dir() / "-wt-a" / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")


def _user_row(text: str, at: str = "2026-10-14T15:00:00Z") -> dict:
    return {
        "type": "user",
        "timestamp": at,
        "cwd": "/wt/a",
        "message": {"role": "user", "content": text},
    }


def test_a_runs_conversation_is_read_from_its_session_transcript():
    r = rig(a=PrSnapshot(status(), None))
    _write_transcript("s-conv", [_user_row("Fix CI.")])
    run_id = _record_run("s-conv", state="running")

    body = api.Conversation.model_validate(
        client_for(r).get(f"/api/agents/runs/{run_id}/conversation").json()
    )

    assert body.running is True and body.total == 1 and body.has_earlier is False
    (entry,) = body.entries
    assert (entry.kind, entry.text, entry.origin) == ("prompt", "Fix CI.", "task")
    assert body.run.run_id == run_id and body.run.job == "fix_ci"
    assert body.run.claim == f"auto.{run_id}" and body.run.worktree == "/wt/a"
    assert body.can_message is False and "working" in (body.cannot_message or "")


def test_the_header_has_what_the_run_cost_and_why_it_stopped():
    r = rig(a=PrSnapshot(status(), None))
    run_id = _record_run("s-hdr", state="cap_reached")

    body = client_for(r).get(f"/api/agents/runs/{run_id}/conversation").json()

    assert body["run"]["state"] == "cap_reached"
    assert body["run"]["duration_seconds"] == 0
    assert body["run"]["claim"] is None
    assert body["run"]["tokens"] == {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_creation": 0,
    }


def test_a_run_whose_transcript_is_not_written_yet_has_an_empty_conversation():
    r = rig(a=PrSnapshot(status(), None))
    run_id = _record_run("not-written-yet", state="running")

    body = client_for(r).get(f"/api/agents/runs/{run_id}/conversation").json()

    assert body["entries"] == [] and body["total"] == 0


def test_the_conversation_of_an_unknown_run_is_a_404():
    r = rig(a=PrSnapshot(status(), None))

    assert client_for(r).get("/api/agents/runs/nope/conversation").status_code == 404


def test_the_conversation_is_paged_from_the_end():
    r = rig(a=PrSnapshot(status(), None))
    _write_transcript("s-page", [_user_row(f"m{i}") for i in range(5)])
    run_id = _record_run("s-page")
    client = client_for(r)

    last = client.get(f"/api/agents/runs/{run_id}/conversation?limit=2").json()
    earlier = client.get(
        f"/api/agents/runs/{run_id}/conversation?limit=2&before=3"
    ).json()

    assert [e["index"] for e in last["entries"]] == [3, 4] and last["has_earlier"]
    assert [e["index"] for e in earlier["entries"]] == [1, 2]


def _continue(session_id: str, prior_run_id: str, state: str = "succeeded") -> str:
    """A later run of the same session, as a sent message records it."""
    store = StackStore(default_db_path())
    run_id = store.start_agent_run(
        task_id="id-a",
        repo_id=1,
        branch="a",
        trigger="fix_ci",
        head_sha="abc",
        model="claude-haiku-5-5",
        at=NOW + timedelta(minutes=5),
        session_id=session_id,
        resumed_from=prior_run_id,
    )
    if state != "running":
        store.finish_agent_run(
            run_id,
            state=state,
            ended_at=NOW + timedelta(minutes=6),
            session_id=session_id,
            turns=1,
            tokens=TokenCounts(),
        )
    store.close()
    return run_id


def test_any_run_of_a_session_shows_the_whole_chat_with_its_turns_in_order():
    r = rig(a=PrSnapshot(status(), None))
    _write_transcript(
        "s-chat",
        [_user_row("Fix CI."), _user_row("Why?", at="2026-10-14T15:06:00Z")],
    )
    first = _record_run("s-chat")
    second = _continue("s-chat", first)
    client = client_for(r)

    for asked in (first, second):
        body = client.get(f"/api/agents/runs/{asked}/conversation").json()
        assert [h["run_id"] for h in body["runs"]] == [first, second]
        assert [e["origin"] for e in body["entries"]] == ["task", "user"]
        assert body["run"]["run_id"] == asked
    assert body["runs"][1]["resumed_from"] == first
    assert body["can_message"] is True


def sent_messages(r: Rig) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def chat(text, decision, prior) -> None:
        sent.append((text, prior.run_id))

    r.dispatcher._chat = chat
    return sent


def test_a_message_is_accepted_at_once_and_continues_the_latest_run_of_the_session():
    r = rig(a=PrSnapshot(status(), None))
    sent = sent_messages(r)
    first = _record_run("s-msg")
    second = _continue("s-msg", first)

    with client_for(r) as client:
        accepted = client.post(
            f"/api/agents/runs/{first}/messages", json={"text": "  Why the skip?\n"}
        )

        assert accepted.status_code == 202
        assert accepted.json() == {"run_id": first, "sending": True}
        wait_until(lambda: sent, "the message to be sent")
    assert sent == [("Why the skip?", second)]


def test_a_message_to_a_run_that_ended_in_any_state_is_accepted():
    for state in ("failed", "timed_out", "cap_reached", "stopped", "deciding"):
        r = rig(a=PrSnapshot(status(), None))
        sent = sent_messages(r)
        run_id = _record_run(f"s-{state}", state=state)

        with client_for(r) as client:
            code = client.post(
                f"/api/agents/runs/{run_id}/messages", json={"text": "hi"}
            ).status_code

            assert code == 202, state
            wait_until(lambda s=sent: s, "the message to be sent")


def test_a_message_while_the_run_works_is_a_409_with_the_reason():
    r = rig(a=PrSnapshot(status(), None))
    sent = sent_messages(r)
    run_id = _record_run("s-busy", state="running")

    response = client_for(r).post(
        f"/api/agents/runs/{run_id}/messages", json={"text": "hi"}
    )

    assert response.status_code == 409 and "working" in response.json()["detail"]
    assert sent == []


def test_a_message_to_a_run_that_never_started_a_session_is_a_409():
    r = rig(a=PrSnapshot(status(), None))
    run_id = _record_run(None)

    response = client_for(r).post(
        f"/api/agents/runs/{run_id}/messages", json={"text": "hi"}
    )

    assert response.status_code == 409 and "never started" in response.json()["detail"]


def test_an_empty_message_is_a_422_and_an_unknown_run_a_404():
    r = rig(a=PrSnapshot(status(), None))
    run_id = _record_run("s-empty")
    client = client_for(r)

    assert (
        client.post(
            f"/api/agents/runs/{run_id}/messages", json={"text": " \n"}
        ).status_code
        == 422
    )
    assert (
        client.post("/api/agents/runs/nope/messages", json={"text": "hi"}).status_code
        == 404
    )


def test_a_message_that_is_refused_later_is_reported_as_an_event_naming_the_run():
    r = rig(a=PrSnapshot(status(), None))
    r.state = replace(r.state, busy=True)
    r.tick()
    sent = sent_messages(r)
    run_id = _record_run("s-held")
    app = create_app(
        tracker=lambda: None, wall_clock=lambda: NOW, dispatcher=r.dispatcher
    )

    with TestClient(app) as client:
        events = app.state.hub.subscribe()
        accepted = client.post(
            f"/api/agents/runs/{run_id}/messages", json={"text": "hi"}
        )

        assert accepted.status_code == 202
        seen: list[tuple[str, dict]] = []

        def failed() -> bool:
            while not events.empty():
                seen.append(events.get_nowait())
            return any(name == "run_message_failed" for name, _ in seen)

        wait_until(failed, "the failure event")
    (failure,) = [data for name, data in seen if name == "run_message_failed"]
    assert failure["run_id"] == run_id
    assert "merge or rebase" in failure["reason"]
    assert sent == []


def wait_until(condition, what: str) -> None:
    for _ in range(300):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def test_a_run_can_be_started_by_hand_past_a_reason_a_person_may_override():
    r = rig(draft=PrSnapshot(status(pr=PrState.DRAFT), None))
    r.tick()
    set_enabled(True)

    with client_for(r) as client:
        (decision,) = client.get("/api/agents").json()["decisions"]
        assert decision["can_override"] is True

        accepted = client.post("/api/agents/start", json={"id": decision["id"]})

        assert accepted.status_code == 202 and accepted.json() == {"starting": True}
        wait_until(lambda: r.launched == ["draft"], "the run to start")


def test_starting_a_run_by_hand_is_accepted_at_once_and_a_refusal_is_shown_on_the_task():
    r = rig(a=PrSnapshot(status(), None))
    r.holders["a"] = (holder("agent", "idle"),)
    r.tick()
    set_enabled(True)

    with client_for(r) as client:
        accepted = client.post("/api/agents/start", json={"id": "1:a"})

        assert accepted.status_code == 202  # not 409: the decision is made after
        wait_until(
            lambda: client.get("/api/agents").json()["decisions"][0]["start_error"],
            "the refusal",
        )
        (decision,) = client.get("/api/agents").json()["decisions"]
        assert "holds this task" in decision["start_error"]
        assert decision["starting"] is False
    assert r.launched == []


def test_starting_a_run_on_an_unknown_task_is_a_404():
    r = rig(a=PrSnapshot(status(), None))
    r.tick()
    client = client_for(r)

    assert client.post("/api/agents/start", json={"id": "1:nope"}).status_code == 404
    assert client.post("/api/agents/start", json={"id": "garbage"}).status_code == 404

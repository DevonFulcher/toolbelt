from fastapi.testclient import TestClient
from test_dispatcher import NOW, PrSnapshot, rig, status

from toolbelt.autonomous_agents.definitions import StartedBy, agent_definitions
from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.autonomous_agents.runner import ALLOWED_TOOLS, VALIDATE_TOOLS
from toolbelt.ui import api_models as api
from toolbelt.ui.app import create_app


def test_every_trigger_a_run_is_recorded_under_has_a_definition():
    ids = [d.id for d in agent_definitions(AgentLimits())]

    assert len(ids) == len(set(ids))
    assert {
        "resolve_conflicts",
        "resolve_comments",
        "fix_ci",
        "validate",
        "review",
        "work",
        "implement",
        "propose",
        "curate",
        "reflect",
        "act",
    } <= set(ids)


def test_models_and_caps_come_from_the_limits():
    limits = AgentLimits(model="m-pr", implement_model="m-impl", run_usd=0.75)

    by_id = {d.id: d for d in agent_definitions(limits)}

    assert by_id["fix_ci"].model == "m-pr"
    assert by_id["work"].model == "m-impl"
    assert by_id["fix_ci"].caps.usd == 0.75
    assert by_id["fix_ci"].caps.turns == 40
    assert by_id["act"].model == limits.act_model
    assert by_id["act"].caps.usd == limits.act_run_usd
    assert by_id["act"].started_by is StartedBy.ON_DEMAND
    assert not by_id["act"].read_only
    assert by_id["classify"].model == limits.classify_model


def test_tools_are_the_lists_the_runner_uses():
    by_id = {d.id: d for d in agent_definitions(AgentLimits())}

    assert by_id["fix_ci"].tools_allowed == tuple(ALLOWED_TOOLS)
    assert by_id["validate"].tools_allowed == tuple(VALIDATE_TOOLS)
    assert by_id["validate"].read_only
    assert "Edit" not in (by_id["validate"].tools_allowed or ())
    assert by_id["classify"].tools_allowed == ()


def test_a_fixed_template_is_shown_and_a_built_instruction_says_what_it_is_built_from():
    by_id = {d.id: d for d in agent_definitions(AgentLimits())}

    assert "## Your task: fix the failing CI" in (by_id["fix_ci"].instructions or "")
    assert by_id["propose"].instructions is None
    assert by_id["propose"].instructions_note
    for definition in by_id.values():
        assert (definition.instructions is None) == bool(definition.instructions_note)


def test_started_by_says_which_run_on_their_own():
    by_id = {d.id: d for d in agent_definitions(AgentLimits())}

    assert by_id["fix_ci"].started_by is StartedBy.AUTOMATIC
    assert by_id["validate"].started_by is StartedBy.ON_DEMAND


def test_the_endpoint_serves_the_registry():
    r = rig(a=PrSnapshot(status(), None))
    client = TestClient(
        create_app(
            tracker=lambda: None, wall_clock=lambda: NOW, dispatcher=r.dispatcher
        )
    )

    body = api.AgentDefinitions.model_validate(
        client.get("/api/agents/definitions").json()
    )

    assert [d.id for d in body.definitions] == [
        d.id for d in agent_definitions(AgentLimits())
    ]

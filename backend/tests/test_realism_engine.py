"""End-to-end tests: the real round loop with in-memory persistence."""

from __future__ import annotations

import subprocess
import sys
from copy import deepcopy
from pathlib import Path

from data.presets import PRESET_AGENTS
from data.world_state import GENERIC_HIDDEN_AGENDAS, assign_hidden_agendas, get_hidden_agenda
from evaluation.harness import run_offline_simulation_sync
from evaluation.persona_policy import PersonaPolicy
from models.schemas import CreateSimulationRequest
from services.demo_simulation import build_demo_simulation_request
from services.llm_service import _build_agent_system_prompt

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _request(weeks=6, scenario="rnd1"):
    return CreateSimulationRequest.model_validate({
        "company": {"name": "Acme", "culture": "Fast-moving SaaS company"},
        "agents": [deepcopy(agent) for agent in PRESET_AGENTS[:4]],
        "crisis": {"scenario": scenario},
        "params": {"duration_weeks": weeks, "pacing": "fast"},
    })


class RecordingPolicy(PersonaPolicy):
    def __init__(self):
        super().__init__(seed=3, team_names=[agent["name"] for agent in PRESET_AGENTS[:4]])
        self.requests: list[dict] = []

    async def __call__(self, **kwargs):
        self.requests.append(kwargs)
        return await super().__call__(**kwargs)


def test_realistic_run_evolves_relationships_and_records_causes():
    policy = RecordingPolicy()
    trace = run_offline_simulation_sync(_request(), dynamics="realistic", policy=policy, seed=3)

    assert trace.status == "completed"
    first, last = trace.metrics_history[0], trace.metrics_history[-1]
    assert first["relationships"] and last["relationships"]
    assert "world" in last and "relational_cohesion" in last
    moved = [
        abs(last["relationships"][observer][other]["alignment"] - edge["alignment"])
        for observer, row in first["relationships"].items()
        for other, edge in row.items()
        if other in last["relationships"].get(observer, {})
    ]
    assert max(moved) >= 3

    ledger_types = {entry["type"] for entry in trace.tracker["ledger"]}
    assert {"interaction", "pressure", "self_report", "tick"} <= ledger_types
    assert all(entry["deltas"] for entry in trace.tracker["ledger"])

    # The model sees who it has history with and what its plan is doing.
    later = [r for r in policy.requests if r["round_num"] >= 3]
    assert all(r.get("relationship_context") for r in later)
    assert all(r.get("organization_context") for r in later)


def test_legacy_run_keeps_the_old_engine_path():
    policy = RecordingPolicy()
    trace = run_offline_simulation_sync(_request(), dynamics="legacy", policy=policy, seed=3)
    assert trace.status == "completed"
    assert "relationships" not in trace.metrics_history[-1]
    assert trace.tracker.get("relationships") is None
    assert all("relationship_context" not in r for r in policy.requests)


def test_decisions_become_initiatives_that_change_the_world():
    trace = run_offline_simulation_sync(
        _request(weeks=8), dynamics="realistic",
        policy=PersonaPolicy(seed=1, team_names=[a["name"] for a in PRESET_AGENTS[:4]]), seed=1,
    )
    initiatives = trace.tracker["initiatives"]
    assert initiatives, "a team decision should create an executing initiative"
    assert initiatives[0]["history"][0]["event"] == "decided"
    assert any(entry["type"] == "initiative" for entry in trace.tracker["ledger"])
    decided = [p for p in trace.tracker["proposals"] if p["status"] in ("decided", "failed")]
    assert all([name for name in p["supporters"] if name != p["proposer"]] for p in decided)


def test_public_demo_stays_coherent_and_never_calls_a_model():
    async def forbidden(**_kwargs):
        raise AssertionError("demo must not call a model")

    trace = run_offline_simulation_sync(
        build_demo_simulation_request(), dynamics="realistic", policy=forbidden, seed=0, mode="demo",
    )
    contents = " ".join(m["content"] for m in trace.messages if m["type"] == "system")
    assert trace.outcome["id"] == "team_triumph"
    assert "TEAM DECISION REACHED" in contents
    assert "DEADLINE MISSED" not in contents
    assert "PLAN FAILED" not in contents


def test_hidden_agendas_are_stable_across_processes_and_distinct_within_a_team():
    script = (
        "import sys; sys.path.insert(0, '.');"
        "from data.world_state import get_hidden_agenda;"
        "print(get_hidden_agenda('custom-agent-42')[:40])"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", script], cwd=BACKEND_ROOT, capture_output=True, text=True,
            env={"PYTHONHASHSEED": seed, "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")},
            check=True,
        ).stdout.strip()
        for seed in ("1", "2", "3")
    }
    assert len(outputs) == 1

    team = [f"custom-{index}" for index in range(len(GENERIC_HIDDEN_AGENDAS))]
    agendas = assign_hidden_agendas(team)
    assert len(set(agendas.values())) == len(team)
    assert get_hidden_agenda("custom-3", team) == agendas["custom-3"]
    assert get_hidden_agenda("preset-1").startswith("You secretly want")


def test_prompt_carries_relationship_and_execution_context_without_extra_json_keys():
    prompt = _build_agent_system_prompt(
        {"name": "Sam", "role": "Junior Dev", "type": "Test", "personality": {}, "state": {}},
        {"name": "Acme", "culture": "SaaS"},
        "Database deleted",
        agenda={"expected_actions": ["support_proposal"], "available_action_descriptions": {}},
        relationship_context="- Alex (Tech Lead): STRAINED (trust 30, respect 60, tension 62)",
        organization_context="TEAM PLAN (IN EXECUTION, decided Week 2, proposed by Alex): \"Restore\"",
    )
    assert "YOUR WORKING RELATIONSHIPS" in prompt
    assert "STRAINED" in prompt
    assert "EXECUTION STATUS" in prompt
    assert "do not double count" in prompt
    assert '"state_changes (' not in prompt

from __future__ import annotations

import asyncio
from copy import deepcopy

from fastapi import FastAPI
from fastapi.testclient import TestClient

from data.presets import PRESET_AGENTS
from evaluation.harness import run_offline_simulation_sync
from evaluation.persona_policy import PersonaPolicy
from models.schemas import CreateSimulationRequest
from routers import simulation as simulation_router
from services import decision_engine, report_generator
from services.rate_limiter import limiter


def _trace():
    request = CreateSimulationRequest.model_validate({
        "company": {"name": "Acme", "culture": "Fast-moving SaaS company"},
        "agents": [deepcopy(agent) for agent in PRESET_AGENTS[:4]],
        "crisis": {"scenario": "rnd2"},
        "params": {"duration_weeks": 6, "pacing": "fast"},
    })
    policy = PersonaPolicy(seed=5, team_names=[agent["name"] for agent in PRESET_AGENTS[:4]])
    return run_offline_simulation_sync(request, dynamics="realistic", policy=policy, seed=5)


def _state(trace):
    return {
        "id": trace.sim_id,
        "status": "completed",
        "current_round": 6,
        "total_rounds": 6,
        "company": {"name": "Acme", "culture": "SaaS"},
        "crisis_scenario": "rnd2",
        "crisis_description": "Layoffs",
        "agents": trace.agents,
        "messages": trace.messages,
        "metrics_history": trace.metrics_history,
        "mode": "standard",
        "dynamics": "realistic",
    }


def test_report_includes_realism_scorecard_and_dynamics(monkeypatch):
    trace = _trace()
    captured = {}

    async def fake_insights(**kwargs):
        captured.update(kwargs)
        return {
            "executive_summary": "s", "critical_finding": "c", "simulation_overview": "o",
            "analysis_insights": "a", "conclusion": "z",
            "recommendations": ["1", "2", "3", "4", "5"],
        }

    monkeypatch.setattr(report_generator, "generate_report_insights", fake_insights)
    state = _state(trace)
    state["tracker_snapshot"] = trace.tracker
    report = asyncio.run(report_generator.generate_report(state))

    assert report.realism["overall"] is not None
    assert {d["key"] for d in report.realism["dimensions"]} >= {"relationship_memory", "emotional_grounding"}
    assert report.dynamics["relationships"]["edges"]
    assert "Relational cohesion" in captured["dynamics_summary"]


def test_realism_endpoint_scores_a_simulation(monkeypatch):
    trace = _trace()
    state = _state(trace)

    async def fake_state(_sim_id):
        return state

    async def fake_snapshot(_sim_id):
        return trace.tracker

    monkeypatch.setattr(simulation_router, "get_simulation_state", fake_state)
    monkeypatch.setattr(simulation_router, "get_metrics_history", lambda _sim_id: trace.metrics_history)
    monkeypatch.setattr(decision_engine, "load_tracker_snapshot", fake_snapshot)

    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(simulation_router.router)
    response = TestClient(app).get(f"/api/simulation/{trace.sim_id}/realism")

    assert response.status_code == 200
    body = response.json()
    assert body["dynamics_mode"] == "realistic"
    assert body["scorecard"]["grade"] in {"A", "B", "C", "D", "E"}
    assert body["scorecard"]["length_controls"]["public_messages"] > 0
    assert body["dynamics"]["initiative"] is None or "progress" in body["dynamics"]["initiative"]


def test_realism_endpoint_returns_404_for_unknown_simulation(monkeypatch):
    async def missing(_sim_id):
        return None

    monkeypatch.setattr(simulation_router, "get_simulation_state", missing)
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(simulation_router.router)
    assert TestClient(app).get("/api/simulation/nope/realism").status_code == 404

"""
Offline harness — runs the real simulation engine end-to-end in memory.

Database and cache calls are replaced by an in-memory store, pacing delays
are removed and agent responses come from a supplied policy. Everything else
(agenda, decision engine, world state, random events, relationships,
initiatives, outcome) is the production code path.
"""

from __future__ import annotations

import asyncio
import json
import random
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable

from models import database
from models.schemas import CreateSimulationRequest
from services import decision_engine, simulation_engine


@dataclass
class SimulationTrace:
    sim_id: str
    dynamics: str
    agents: list[Any]
    messages: list[dict]
    metrics_history: list[dict]
    tracker: dict
    status: str
    outcome: dict | None = None
    world: dict | None = None
    extra: dict = field(default_factory=dict)


class InMemoryStore:
    def __init__(self) -> None:
        self.messages: dict[str, list[dict]] = {}
        self.memory: dict[tuple[str, str], str] = {}
        self.trackers: dict[str, str] = {}
        self.worlds: dict[str, dict] = {}
        self.metrics: dict[str, str] = {}
        self.next_id = 1

    # ── simulation_engine collaborators ─────────────────────────────
    async def save_simulation(self, **_kwargs):
        return None

    async def update_simulation_status(self, *_args, **_kwargs):
        return None

    async def get_simulation(self, _sim_id):
        return None

    async def save_agent(self, **_kwargs):
        return None

    async def update_agent_state(self, *_args, **_kwargs):
        return None

    async def get_agents(self, _sim_id):
        return []

    async def save_message(self, sim_id, round_num, agent_id, agent_name, msg_type, content, **kwargs):
        message_id = self.next_id
        self.next_id += 1
        self.messages.setdefault(sim_id, []).append({
            "id": message_id, "round": round_num, "agent_id": agent_id,
            "agent_name": agent_name, "type": msg_type, "content": content, **kwargs,
        })
        return message_id

    async def get_messages(self, sim_id):
        return list(self.messages.get(sim_id, []))

    async def update_agent_memory(self, sim_id, agent_id, memory_json):
        self.memory[(sim_id, agent_id)] = memory_json

    async def get_agent_memory(self, sim_id, agent_id):
        return self.memory.get((sim_id, agent_id), "[]")

    async def save_world_state(self, sim_id, world_data, fired):
        self.worlds[sim_id] = {**world_data, "fired_events_json": json.dumps(fired)}

    async def get_world_state(self, sim_id):
        return self.worlds.get(sim_id)

    async def save_metrics_history(self, sim_id, metrics_json):
        self.metrics[sim_id] = metrics_json

    async def get_metrics_history(self, sim_id):
        return self.metrics.get(sim_id)

    # ── decision tracker persistence ────────────────────────────────
    async def save_decision_tracker(self, sim_id, tracker_json):
        self.trackers[sim_id] = tracker_json

    async def get_decision_tracker(self, sim_id):
        return self.trackers.get(sim_id)


@contextmanager
def offline_engine(store: InMemoryStore, policy: Callable):
    """Patch persistence + the model call for the duration of the block."""
    patches = {
        (simulation_engine, "save_simulation"): store.save_simulation,
        (simulation_engine, "update_simulation_status"): store.update_simulation_status,
        (simulation_engine, "get_simulation"): store.get_simulation,
        (simulation_engine, "save_agent"): store.save_agent,
        (simulation_engine, "update_agent_state"): store.update_agent_state,
        (simulation_engine, "get_agents"): store.get_agents,
        (simulation_engine, "save_message"): store.save_message,
        (simulation_engine, "get_messages"): store.get_messages,
        (simulation_engine, "update_agent_memory"): store.update_agent_memory,
        (simulation_engine, "get_agent_memory"): store.get_agent_memory,
        (simulation_engine, "db_save_world_state"): store.save_world_state,
        (simulation_engine, "db_get_world_state"): store.get_world_state,
        (simulation_engine, "db_save_metrics_history"): store.save_metrics_history,
        (simulation_engine, "db_get_metrics_history"): store.get_metrics_history,
        (simulation_engine, "generate_agent_response"): policy,
        (simulation_engine, "PACING_DELAY_SECONDS"): {"slow": 0, "normal": 0, "fast": 0},
        (database, "save_decision_tracker"): store.save_decision_tracker,
        (database, "get_decision_tracker"): store.get_decision_tracker,
    }
    originals = {key: getattr(key[0], key[1]) for key in patches}
    try:
        for (module, name), value in patches.items():
            setattr(module, name, value)
        yield store
    finally:
        for (module, name), value in originals.items():
            setattr(module, name, value)


async def run_offline_simulation(
    request: CreateSimulationRequest,
    *,
    dynamics: str,
    policy: Callable,
    seed: int = 0,
    mode: str = "standard",
) -> SimulationTrace:
    """Run every round of a simulation in memory and return its trace."""
    store = InMemoryStore()
    random.seed(seed)  # random events use the global RNG — same seed for every arm
    with offline_engine(store, policy):
        sim_id = await simulation_engine.create_simulation(
            request, mode=mode, dynamics=dynamics,
        )
        state = await simulation_engine.get_simulation_state(sim_id)
        tracker_snapshot: dict = {}
        while True:
            await simulation_engine.run_simulation_round(sim_id)
            live = decision_engine._decision_trackers.get(sim_id)
            if live is not None:
                tracker_snapshot = live.to_dict()
            status = state["status"]
            status = status.value if hasattr(status, "value") else status
            if status == "completed" or state["current_round"] >= state["total_rounds"]:
                break
        if store.trackers.get(sim_id):
            tracker_snapshot = json.loads(store.trackers[sim_id])
        outcome = None
        for message in reversed(state["messages"]):
            changes = message.get("state_changes") or {}
            if isinstance(changes, dict) and changes.get("outcome"):
                outcome = changes["outcome"]
                break
        history = list(simulation_engine.get_metrics_history(sim_id))
        trace = SimulationTrace(
            sim_id=sim_id,
            dynamics=dynamics,
            agents=list(state["agents"]),
            messages=list(state["messages"]),
            metrics_history=history,
            tracker=tracker_snapshot,
            status=status,
            outcome=outcome,
            world=history[-1].get("world") if history else None,
        )
        # Release module-level caches so repeated runs stay independent.
        simulation_engine._active_simulations.pop(sim_id, None)
        simulation_engine._metrics_history.pop(sim_id, None)
        simulation_engine._world_states.pop(sim_id, None)
        decision_engine._decision_trackers.pop(sim_id, None)
        return trace


def run_offline_simulation_sync(*args, **kwargs) -> SimulationTrace:
    return asyncio.run(run_offline_simulation(*args, **kwargs))

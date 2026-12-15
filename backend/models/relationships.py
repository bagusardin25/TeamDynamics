"""
Relationship graph — directed, experience-driven working relationships.

Every agent holds a *view* of every teammate (an edge ``observer -> other``):

- ``trust``       does this person keep their word and have my back?
- ``respect``     is this person competent; do their calls work out?
- ``tension``     unresolved friction between us
- ``familiarity`` how much we have actually interacted

Edges start from a personality/hierarchy prior and then move only because
of recorded interactions (support, opposition, blame, help, decisions that
succeed or fail...). Updates are saturating (values approach the bounds
asymptotically), personality-modulated (agreeable people forgive faster,
empathetic people warm up faster) and remembered as short episodes so the
agents — and the report — can say *why* a relationship is what it is.

This module is pure: no I/O, no randomness, fully deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

EPISODE_LIMIT = 5
EPISODE_MIN_DIRECTNESS = 0.6
NEUTRAL_ALIGNMENT = 55.0

# How an interaction changes the observer's view of the actor.
INTERACTION_EFFECTS: dict[str, dict[str, float]] = {
    "supported_me": {"trust": 6, "respect": 2, "tension": -4},
    "opposed_me": {"trust": -3, "tension": 8},
    "blamed_me": {"trust": -10, "respect": -2, "tension": 14},
    "blamed_colleague": {"trust": -4, "tension": 4},
    "helped_me": {"trust": 9, "tension": -5},
    "rallied_team": {"trust": 2, "tension": -2},
    "acknowledged_me": {"trust": 3, "respect": 1, "tension": -2},
    "mediated": {"respect": 3, "tension": -5},
    "overruled_me": {"trust": -4, "tension": 6},
    "backed_winner": {"trust": 3, "respect": 3},
    "plan_delivered": {"trust": 3, "respect": 8},
    "plan_failed": {"trust": -4, "respect": -8, "tension": 3},
    "plan_slipped": {"respect": -4, "tension": 2},
    "threatened_to_quit": {"trust": -4},
    "raised_alarm": {"respect": 2},
    "reported_progress": {"trust": 1, "respect": 2},
    "escalated_over_me": {"trust": -3, "tension": 4},
    "mentioned": {},
}

POSITIVE_KINDS = {
    "supported_me", "helped_me", "rallied_team", "acknowledged_me",
    "mediated", "backed_winner", "plan_delivered", "reported_progress",
    "raised_alarm",
}


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def traits_of(agent: Any) -> dict[str, int]:
    """Normalize personality traits from an AgentFullState or a plain dict."""
    personality = getattr(agent, "personality", None)
    if personality is None and isinstance(agent, dict):
        personality = agent.get("personality", {})
    if hasattr(personality, "model_dump"):
        personality = personality.model_dump(by_alias=True)
    personality = personality or {}
    return {
        "empathy": int(personality.get("empathy", 50)),
        "ambition": int(personality.get("ambition", 50)),
        "stress_tolerance": int(
            personality.get("stressTolerance", personality.get("stress_tolerance", 50))
        ),
        "agreeableness": int(personality.get("agreeableness", 50)),
        "assertiveness": int(personality.get("assertiveness", 50)),
    }


def _agent_field(agent: Any, name: str, default: Any = None) -> Any:
    if isinstance(agent, dict):
        return agent.get(name, default)
    return getattr(agent, name, default)


def _saturating(value: float, delta: float) -> float:
    """Move toward a bound with diminishing returns (full step at 50)."""
    if delta > 0:
        return _clamp(value + delta * (100.0 - value) / 50.0)
    if delta < 0:
        return _clamp(value + delta * value / 50.0)
    return value


@dataclass
class RelationshipEdge:
    trust: float = 55.0
    respect: float = 55.0
    tension: float = 15.0
    familiarity: float = 30.0
    baseline_tension: float = 15.0
    interactions: int = 0
    episodes: list[dict] = field(default_factory=list)

    @property
    def alignment(self) -> float:
        """0-100 summary of how favourably the observer sees the other."""
        return round(
            0.45 * self.trust + 0.35 * self.respect + 0.20 * (100.0 - self.tension),
            1,
        )

    @property
    def stance(self) -> str:
        if self.tension >= 60:
            return "rival"
        alignment = self.alignment
        if alignment >= 70:
            return "ally"
        if alignment >= 55:
            return "cooperative"
        if alignment >= 42:
            return "guarded"
        return "strained"

    def to_dict(self) -> dict:
        return {
            "trust": round(self.trust, 2),
            "respect": round(self.respect, 2),
            "tension": round(self.tension, 2),
            "familiarity": round(self.familiarity, 2),
            "baseline_tension": round(self.baseline_tension, 2),
            "interactions": self.interactions,
            "episodes": list(self.episodes),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RelationshipEdge":
        return cls(
            trust=float(data.get("trust", 55.0)),
            respect=float(data.get("respect", 55.0)),
            tension=float(data.get("tension", 15.0)),
            familiarity=float(data.get("familiarity", 30.0)),
            baseline_tension=float(data.get("baseline_tension", 15.0)),
            interactions=int(data.get("interactions", 0)),
            episodes=list(data.get("episodes", []))[-EPISODE_LIMIT:],
        )


def initial_edge(
    observer_traits: dict[str, int],
    other_traits: dict[str, int],
    other_influence: float,
    observer_influence: float,
) -> RelationshipEdge:
    """Personality and hierarchy prior for a working relationship."""
    trust = (
        50
        + (observer_traits["agreeableness"] - 50) * 0.15
        + (other_traits["agreeableness"] - 50) * 0.10
        + (observer_traits["empathy"] - 50) * 0.05
    )
    respect = (
        50
        + (other_influence - 1.0) * 7
        + (other_traits["assertiveness"] - 50) * 0.05
    )
    rivalry = 0.0
    if observer_traits["ambition"] > 65 and other_traits["ambition"] > 65:
        rivalry += 8  # two climbers competing for the same spotlight
    if observer_traits["assertiveness"] > 65 and other_traits["assertiveness"] > 65:
        rivalry += 6  # two people who both want to steer
    if observer_traits["ambition"] > 65 and abs(other_influence - observer_influence) < 0.6:
        rivalry += 4  # peer-level status competition
    tension = 12 + (100 - observer_traits["agreeableness"]) * 0.08 + rivalry
    tension = _clamp(tension, 5, 95)
    return RelationshipEdge(
        trust=_clamp(trust, 5, 95),
        respect=_clamp(respect, 5, 95),
        tension=tension,
        familiarity=30.0,
        baseline_tension=tension,
    )


@dataclass
class RelationshipGraph:
    edges: dict[str, dict[str, RelationshipEdge]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)

    # ── Construction ──────────────────────────────────────────────

    @classmethod
    def seed(cls, agents: Iterable[Any], influence_of=None) -> "RelationshipGraph":
        """Build the initial graph from personalities and role influence."""
        if influence_of is None:
            from data.world_state import get_role_influence as influence_of

        agents = list(agents)
        graph = cls()
        for agent in agents:
            agent_id = _agent_field(agent, "id")
            graph.names[agent_id] = _agent_field(agent, "name", agent_id)
        for observer in agents:
            observer_id = _agent_field(observer, "id")
            observer_traits = traits_of(observer)
            observer_influence = influence_of(_agent_field(observer, "role", ""))
            row: dict[str, RelationshipEdge] = {}
            for other in agents:
                other_id = _agent_field(other, "id")
                if other_id == observer_id:
                    continue
                row[other_id] = initial_edge(
                    observer_traits,
                    traits_of(other),
                    influence_of(_agent_field(other, "role", "")),
                    observer_influence,
                )
            graph.edges[observer_id] = row
        return graph

    # ── Queries ───────────────────────────────────────────────────

    def edge(self, observer_id: str, other_id: str) -> RelationshipEdge | None:
        return self.edges.get(observer_id, {}).get(other_id)

    def alignment(self, observer_id: str, other_id: str) -> float:
        edge = self.edge(observer_id, other_id)
        return edge.alignment if edge else NEUTRAL_ALIGNMENT

    def _active(self, active_ids: Iterable[str] | None) -> set[str]:
        return set(active_ids) if active_ids is not None else set(self.edges)

    def peer_respect(self, agent_id: str, active_ids: Iterable[str] | None = None) -> float:
        """Average respect teammates hold for this agent (informal authority)."""
        active = self._active(active_ids)
        values = [
            row[agent_id].respect
            for observer_id, row in self.edges.items()
            if observer_id != agent_id and observer_id in active and agent_id in row
        ]
        return sum(values) / len(values) if values else 50.0

    def embeddedness(self, agent_id: str, active_ids: Iterable[str] | None = None) -> float:
        """How connected an agent feels to the people who are still here."""
        active = self._active(active_ids)
        row = self.edges.get(agent_id, {})
        values = [edge.alignment for other_id, edge in row.items() if other_id in active]
        return sum(values) / len(values) if values else NEUTRAL_ALIGNMENT

    def cohesion(self, active_ids: Iterable[str] | None = None) -> dict:
        """Team-level relational health: mean mutual alignment and polarization."""
        active = sorted(self._active(active_ids))
        mutual: list[tuple[str, str, float, float]] = []
        for index, first in enumerate(active):
            for second in active[index + 1:]:
                a_to_b = self.edge(first, second)
                b_to_a = self.edge(second, first)
                if not a_to_b or not b_to_a:
                    continue
                mutual.append((
                    first,
                    second,
                    (a_to_b.alignment + b_to_a.alignment) / 2,
                    (a_to_b.tension + b_to_a.tension) / 2,
                ))
        if not mutual:
            return {"index": None, "polarization": 0.0, "alliances": [], "rivalries": []}
        values = [item[2] for item in mutual]
        mean = sum(values) / len(values)
        variance = sum((value - mean) ** 2 for value in values) / len(values)
        polarization = variance ** 0.5
        alliances = sorted(
            ([a, b, round(score, 1)] for a, b, score, _t in mutual if score >= 68),
            key=lambda item: -item[2],
        )
        rivalries = sorted(
            ([a, b, round(tension, 1)] for a, b, score, tension in mutual if score < 45 or tension >= 55),
            key=lambda item: -item[2],
        )
        return {
            "index": round(_clamp(mean - polarization * 0.5), 1),
            "mean_alignment": round(mean, 1),
            "polarization": round(polarization, 1),
            "alliances": alliances[:4],
            "rivalries": rivalries[:4],
        }

    # ── Updates ───────────────────────────────────────────────────

    def record(
        self,
        observer_id: str,
        actor_id: str,
        kind: str,
        round_num: int,
        observer_traits: dict[str, int],
        *,
        directness: float = 1.0,
        note: str = "",
    ) -> dict[str, float]:
        """Apply one experienced interaction; returns the edge deltas."""
        if observer_id == actor_id:
            return {}
        edge = self.edge(observer_id, actor_id)
        if edge is None:
            edge = RelationshipEdge()
            self.edges.setdefault(observer_id, {})[actor_id] = edge

        effects = INTERACTION_EFFECTS.get(kind, {})
        warmth = 0.75 + observer_traits["empathy"] / 100 * 0.5       # 0.75-1.25
        grudge = 1.3 - observer_traits["agreeableness"] / 100 * 0.6  # 1.3-0.7
        deltas: dict[str, float] = {}
        for dimension, base in effects.items():
            improving = base > 0 if dimension != "tension" else base < 0
            scale = warmth if improving else grudge
            before = getattr(edge, dimension)
            after = _saturating(before, base * scale * directness)
            setattr(edge, dimension, after)
            deltas[dimension] = round(after - before, 2)

        familiarity_gain = 3.0 * directness if directness >= 0.5 else 1.0
        edge.familiarity = _saturating(edge.familiarity, familiarity_gain)
        edge.interactions += 1
        # Only personal, salient moments become memories; team-wide pep talks
        # and passing mentions shift the relationship but are not remembered.
        if note and directness >= EPISODE_MIN_DIRECTNESS:
            edge.episodes.append({"round": round_num, "kind": kind, "note": note[:160]})
            edge.episodes = edge.episodes[-EPISODE_LIMIT:]
        return deltas

    def decay(self, traits_by_id: dict[str, dict[str, int]]) -> None:
        """Weekly drift: tension relaxes (forgiveness), extremes fade slowly."""
        for observer_id, row in self.edges.items():
            traits = traits_by_id.get(observer_id)
            agreeableness = traits["agreeableness"] if traits else 50
            forgive = 0.05 + agreeableness / 100 * 0.12
            for edge in row.values():
                edge.tension -= (edge.tension - edge.baseline_tension) * forgive
                edge.trust += (NEUTRAL_ALIGNMENT - edge.trust) * 0.03
                edge.respect += (NEUTRAL_ALIGNMENT - edge.respect) * 0.02

    # ── Presentation ──────────────────────────────────────────────

    def describe_for(
        self,
        agent_id: str,
        display_names: dict[str, str],
        active_ids: Iterable[str] | None = None,
        limit: int = 4,
    ) -> str:
        """Prompt-ready summary of an agent's most salient relationships."""
        active = self._active(active_ids)
        row = self.edges.get(agent_id, {})
        ranked = sorted(
            ((other_id, edge) for other_id, edge in row.items() if other_id in active),
            key=lambda item: (
                -abs(item[1].alignment - NEUTRAL_ALIGNMENT) - item[1].tension * 0.3,
                item[0],
            ),
        )[:limit]
        lines = []
        for other_id, edge in ranked:
            name = display_names.get(other_id, self.names.get(other_id, other_id))
            history = "; ".join(
                f"Week {episode['round']}: {episode['note']}"
                for episode in edge.episodes[-2:]
            )
            line = (
                f"- {name}: {edge.stance.upper()} "
                f"(trust {round(edge.trust)}, respect {round(edge.respect)}, "
                f"tension {round(edge.tension)})"
            )
            if history:
                line += f" — remembered: {history}"
            lines.append(line)
        return "\n".join(lines)

    def snapshot(self, active_ids: Iterable[str] | None = None) -> dict:
        """Compact per-round snapshot for metrics history and the UI."""
        active = self._active(active_ids)
        return {
            observer_id: {
                other_id: {
                    "trust": round(edge.trust),
                    "respect": round(edge.respect),
                    "tension": round(edge.tension),
                    "alignment": round(edge.alignment),
                }
                for other_id, edge in row.items()
                if other_id in active
            }
            for observer_id, row in self.edges.items()
            if observer_id in active
        }

    def to_dict(self) -> dict:
        return {
            "names": dict(self.names),
            "edges": {
                observer_id: {other_id: edge.to_dict() for other_id, edge in row.items()}
                for observer_id, row in self.edges.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "RelationshipGraph | None":
        if not data:
            return None
        return cls(
            edges={
                observer_id: {
                    other_id: RelationshipEdge.from_dict(edge)
                    for other_id, edge in row.items()
                }
                for observer_id, row in data.get("edges", {}).items()
            },
            names=dict(data.get("names", {})),
        )

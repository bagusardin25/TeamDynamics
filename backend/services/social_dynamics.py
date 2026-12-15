"""
Social dynamics — what each action means to the *people* involved.

Bridges agent turns to the relationship graph and to emotional state:

1. ``resolve_mentions`` finds which teammates an agent is talking about.
2. ``derive_turn_interactions`` turns an action (support, oppose, blame,
   help, rally, negotiate, threaten to quit, ...) plus its resolved target
   into concrete interactions ``observer <- actor``.
3. ``apply_interactions`` updates the observer's view of the actor and
   applies an *event-grounded* emotional appraisal to the observer: being
   backed lifts morale, being blamed hurts, being overruled erodes loyalty,
   a close colleague resigning shakes everyone who was close to them.

Emotional effects are what make state changes traceable to events instead
of being self-reported by the language model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from models.agent import apply_state_changes
from models.relationships import INTERACTION_EFFECTS, POSITIVE_KINDS, RelationshipGraph, traits_of
from models.schemas import StateChanges

# Emotional impact on the person who experiences the interaction.
APPRAISAL: dict[str, dict[str, int]] = {
    "supported_me": {"morale": 4, "stress": -2, "loyalty": 1},
    "opposed_me": {"morale": -3, "stress": 3},
    "blamed_me": {"morale": -7, "stress": 6, "loyalty": -2},
    "helped_me": {"morale": 5, "stress": -5},
    "rallied_team": {"morale": 2, "stress": -1},   # team-wide: applied at half strength
    "acknowledged_me": {"morale": 2, "loyalty": 1},  # team-wide: applied at half strength
    "mediated": {"stress": -2},
    "overruled_me": {"morale": -5, "stress": 2, "loyalty": -4},
    "backed_winner": {"morale": 3, "loyalty": 2},
    "proposal_adopted": {"morale": 6, "stress": -2, "loyalty": 3},
    "plan_delivered": {"morale": 4, "stress": -4, "loyalty": 2},
    "plan_failed": {"morale": -6, "stress": 5, "loyalty": -3},
    "plan_slipped": {"morale": -3, "stress": 3},
    "threatened_to_quit": {"stress": 2},
    "escalated_over_me": {"morale": -2, "stress": 2},
}

NEGATIVE_APPRAISALS = {
    "opposed_me", "blamed_me", "overruled_me", "plan_failed", "plan_slipped",
    "threatened_to_quit", "escalated_over_me", "teammate_resigned",
}


@dataclass
class Interaction:
    observer_id: str
    actor_id: str
    kind: str
    directness: float = 1.0
    note: str = ""
    appraise: bool = True
    appraisal_scale: float = 1.0


def _field(agent: Any, name: str, default: Any = None) -> Any:
    if isinstance(agent, dict):
        return agent.get(name, default)
    return getattr(agent, name, default)


def _short(text: str, limit: int = 60) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def resolve_mentions(text: str, agents: Iterable[Any], exclude_id: str | None = None) -> list[str]:
    """Return ids of teammates referred to by full or first name, in order of appearance."""
    if not text:
        return []
    found: list[tuple[int, str]] = []
    for agent in agents:
        agent_id = _field(agent, "id")
        if agent_id == exclude_id:
            continue
        name = (_field(agent, "name", "") or "").strip()
        if not name:
            continue
        candidates = [name]
        first = name.split()[0]
        if len(first) >= 3 and first != name:
            candidates.append(first)
        positions = []
        for candidate in candidates:
            match = re.search(rf"(?<![\w]){re.escape(candidate)}(?![\w])", text, flags=re.IGNORECASE)
            if match:
                positions.append(match.start())
        if positions:
            found.append((min(positions), agent_id))
    return [agent_id for _position, agent_id in sorted(found)]


def _most_strained_teammate(actor_id: str, agents: Iterable[Any]) -> str | None:
    candidates = [
        agent for agent in agents
        if _field(agent, "id") != actor_id and not _field(agent, "has_resigned", False)
    ]
    if not candidates:
        return None

    def strain(agent: Any) -> float:
        state = _field(agent, "state")
        state = state.model_dump() if hasattr(state, "model_dump") else (state or {})
        return state.get("stress", 30) - state.get("morale", 70) * 0.5

    return _field(max(candidates, key=strain), "id")


def derive_turn_interactions(
    *,
    actor: Any,
    action: str,
    turn: Any,
    mentioned_ids: list[str],
    agents: list[Any],
    graph: RelationshipGraph | None,
    decided_proposal: Any = None,
) -> list[Interaction]:
    """Interactions produced by one agent's turn (excluding decision fallout)."""
    actor_id = _field(actor, "id")
    actor_name = _field(actor, "name", "A colleague")
    others = [
        _field(agent, "id") for agent in agents
        if _field(agent, "id") != actor_id and not _field(agent, "has_resigned", False)
    ]
    interactions: list[Interaction] = []
    target = getattr(turn, "target_proposal", None)

    if action in ("support_proposal", "oppose_proposal") and target is not None:
        proposer_id = getattr(target, "proposer_id", None)
        if proposer_id and proposer_id != actor_id:
            kind = "supported_me" if action == "support_proposal" else "opposed_me"
            verb = "backed" if kind == "supported_me" else "opposed"
            interactions.append(Interaction(
                observer_id=proposer_id,
                actor_id=actor_id,
                kind=kind,
                note=f"{actor_name} {verb} your proposal \"{_short(target.summary)}\"",
            ))

    elif action == "blame":
        targets = [agent_id for agent_id in mentioned_ids if agent_id in others]
        if not targets and decided_proposal is not None:
            proposer_id = getattr(decided_proposal, "proposer_id", None)
            if proposer_id in others:
                targets = [proposer_id]
        for target_id in targets[:2]:
            interactions.append(Interaction(
                observer_id=target_id,
                actor_id=actor_id,
                kind="blamed_me",
                note=f"{actor_name} blamed you in front of the team",
            ))
            if graph is not None:
                for bystander in others:
                    if bystander in targets:
                        continue
                    if graph.alignment(bystander, target_id) >= 65:
                        interactions.append(Interaction(
                            observer_id=bystander,
                            actor_id=actor_id,
                            kind="blamed_colleague",
                            directness=0.5,
                            note=f"{actor_name} blamed a colleague you trust",
                            appraise=False,
                        ))

    elif action == "support_colleague":
        target_id = next((agent_id for agent_id in mentioned_ids if agent_id in others), None)
        target_id = target_id or _most_strained_teammate(actor_id, agents)
        if target_id:
            interactions.append(Interaction(
                observer_id=target_id,
                actor_id=actor_id,
                kind="helped_me",
                note=f"{actor_name} stepped in to help you",
            ))

    elif action in ("rally_team", "acknowledge_team"):
        kind = "rallied_team" if action == "rally_team" else "acknowledged_me"
        for observer_id in others:
            interactions.append(Interaction(
                observer_id=observer_id,
                actor_id=actor_id,
                kind=kind,
                directness=0.5,
                note=f"{actor_name} {'rallied the team' if kind == 'rallied_team' else 'credited your work'}",
                appraisal_scale=0.5,  # a speech to everyone lands softer than personal help
            ))

    elif action == "negotiate":
        parties: list[str] = []
        if target is not None:
            parties.append(getattr(target, "proposer_id", None))
            parties.extend(getattr(target, "opponent_ids", []) or [])
        parties.extend(mentioned_ids)
        for observer_id in dict.fromkeys(p for p in parties if p in others):
            interactions.append(Interaction(
                observer_id=observer_id,
                actor_id=actor_id,
                kind="mediated",
                directness=0.7,
                note=f"{actor_name} tried to broker a compromise",
            ))

    elif action == "escalate":
        targets = [agent_id for agent_id in mentioned_ids if agent_id in others]
        if not targets and decided_proposal is not None:
            proposer_id = getattr(decided_proposal, "proposer_id", None)
            if proposer_id in others:
                targets = [proposer_id]
        for target_id in targets[:1]:
            interactions.append(Interaction(
                observer_id=target_id,
                actor_id=actor_id,
                kind="escalated_over_me",
                note=f"{actor_name} went over your head to management",
            ))

    elif action == "resign_threat":
        for observer_id in others:
            closeness = graph.alignment(observer_id, actor_id) if graph else 55
            interactions.append(Interaction(
                observer_id=observer_id,
                actor_id=actor_id,
                kind="threatened_to_quit",
                directness=0.6,
                note=f"{actor_name} hinted they might quit",
                appraisal_scale=max(0.0, (closeness - 40) / 30),
            ))

    elif action in ("raise_alarm", "report_progress"):
        kind = "raised_alarm" if action == "raise_alarm" else "reported_progress"
        for observer_id in others:
            interactions.append(Interaction(
                observer_id=observer_id,
                actor_id=actor_id,
                kind=kind,
                directness=0.3,
                appraise=False,
            ))

    handled = {interaction.observer_id for interaction in interactions}
    for agent_id in mentioned_ids:
        if agent_id in others and agent_id not in handled:
            interactions.append(Interaction(
                observer_id=agent_id,
                actor_id=actor_id,
                kind="mentioned",
                directness=0.5,
                appraise=False,
            ))
    return interactions


def decision_interactions(proposal: Any) -> list[Interaction]:
    """Fallout of a decision: winners, the overruled, and the proposer."""
    proposer_id = getattr(proposal, "proposer_id", None)
    if not proposer_id:
        return []
    summary = _short(proposal.summary)
    interactions = [Interaction(
        observer_id=proposer_id,
        actor_id=proposer_id,
        kind="proposal_adopted",
        note=f"your proposal \"{summary}\" was adopted",
    )]
    for supporter_id in getattr(proposal, "supporter_ids", []) or []:
        if supporter_id and supporter_id != proposer_id:
            interactions.append(Interaction(
                observer_id=supporter_id,
                actor_id=proposer_id,
                kind="backed_winner",
                note=f"the plan you backed (\"{summary}\") was adopted",
            ))
    for opponent_id in getattr(proposal, "opponent_ids", []) or []:
        if opponent_id and opponent_id != proposer_id:
            interactions.append(Interaction(
                observer_id=opponent_id,
                actor_id=proposer_id,
                kind="overruled_me",
                note=f"overruled your objection to \"{summary}\"",
            ))
    return interactions


def initiative_interactions(initiative: Any, event: str, agents: list[Any]) -> list[Interaction]:
    """Everyone reacts to a plan being delivered, slipping or failing."""
    kind = {"delivered": "plan_delivered", "failed": "plan_failed", "slipped": "plan_slipped"}.get(event)
    proposer_id = getattr(initiative, "proposer_id", None)
    if not kind or not proposer_id:
        return []
    summary = _short(initiative.summary)
    verb = {"plan_delivered": "delivered", "plan_failed": "failed", "plan_slipped": "missed its deadline"}[kind]
    interactions = []
    for agent in agents:
        if _field(agent, "has_resigned", False):
            continue
        agent_id = _field(agent, "id")
        scale = 1.0
        if kind != "plan_delivered" and agent_id in (getattr(initiative, "opponents", []) or []):
            scale = 0.6  # "I warned you" softens the blow
        interactions.append(Interaction(
            observer_id=agent_id,
            actor_id=proposer_id,
            kind=kind,
            note=f"the plan \"{summary}\" {verb}",
            appraisal_scale=scale * (1.3 if agent_id == proposer_id else 1.0),
        ))
    return interactions


def resignation_interactions(resigned: Any, agents: list[Any], graph: RelationshipGraph | None) -> list[Interaction]:
    """Turnover contagion: people close to the leaver are hit hardest."""
    resigned_id = _field(resigned, "id")
    interactions = []
    for agent in agents:
        agent_id = _field(agent, "id")
        if agent_id == resigned_id or _field(agent, "has_resigned", False):
            continue
        closeness = graph.alignment(agent_id, resigned_id) if graph else 55
        interactions.append(Interaction(
            observer_id=agent_id,
            actor_id=resigned_id,
            kind="teammate_resigned",
            note=f"{_field(resigned, 'name', 'A colleague')} resigned",
            appraisal_scale=closeness,
        ))
    return interactions


def _appraisal(kind: str, interaction: Interaction, prior_alignment: float) -> dict[str, int]:
    if kind == "teammate_resigned":
        closeness = interaction.appraisal_scale
        bond = max(0.0, closeness - 50)
        return {
            "morale": -int(round(2 + bond / 10)),
            "stress": 3,
            "loyalty": -int(round(1 + bond / 12)),
        }
    base = APPRAISAL.get(kind)
    if not base:
        return {}
    if kind in NEGATIVE_APPRAISALS:
        relational = 0.85 + prior_alignment / 400  # betrayal by an ally stings a bit more
    else:
        relational = 0.6 + prior_alignment / 100 * 0.8  # warmth from people you trust lands
    if interaction.observer_id == interaction.actor_id:
        relational = 1.0
    scale = relational * interaction.appraisal_scale
    return {key: int(round(value * scale)) for key, value in base.items() if int(round(value * scale))}


def apply_interactions(
    graph: RelationshipGraph | None,
    interactions: Iterable[Interaction],
    agents_by_id: dict[str, Any],
    round_num: int,
) -> list[dict]:
    """Update relationships and observers' emotions; returns effect records."""
    records: list[dict] = []
    for interaction in interactions:
        observer = agents_by_id.get(interaction.observer_id)
        if observer is None or _field(observer, "has_resigned", False):
            continue
        prior = graph.alignment(interaction.observer_id, interaction.actor_id) if graph else 55.0
        relationship_deltas: dict[str, float] = {}
        if (
            graph is not None
            and interaction.observer_id != interaction.actor_id
            and interaction.kind in INTERACTION_EFFECTS
            and interaction.actor_id in agents_by_id
        ):
            relationship_deltas = graph.record(
                interaction.observer_id,
                interaction.actor_id,
                interaction.kind,
                round_num,
                traits_of(observer),
                directness=interaction.directness,
                note=interaction.note,
            )
        emotion: dict[str, int] = {}
        if interaction.appraise:
            planned = _appraisal(interaction.kind, interaction, prior)
            if planned:
                before = observer.state.model_dump()
                apply_state_changes(observer, StateChanges(**planned), natural_recovery=False)
                after = observer.state.model_dump()
                emotion = {key: after[key] - before[key] for key in after if after[key] != before[key]}
        if relationship_deltas or emotion:
            records.append({
                "round": round_num,
                "observer": interaction.observer_id,
                "actor": interaction.actor_id,
                "kind": interaction.kind,
                "positive": interaction.kind in POSITIVE_KINDS or interaction.kind in ("proposal_adopted",),
                "prior_alignment": round(prior, 1),
                "relationship": relationship_deltas,
                "emotion": emotion,
                "note": interaction.note,
            })
    return records

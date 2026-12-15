"""
Public view of social and organizational dynamics for the UI and reports.

Builds a compact, JSON-safe summary from a decision tracker (live object or
persisted dict): who trusts whom and why, alliances and rivalries, the plan
in execution, the decision history and the most recent cause → effect links.
"""

from __future__ import annotations

from typing import Any

from models.relationships import RelationshipGraph

CAUSE_LABELS = {
    "interaction": "Interaction",
    "pressure": "Organizational pressure",
    "self_report": "Self-reported",
    "initiative": "Plan execution",
    "decision": "Decision",
    "event": "Unexpected event",
    "tick": "Time passing",
    "capacity": "Capacity",
    "indecision": "No agreed plan",
    "deadline": "Deadline",
    "resignation": "Resignation",
    "exhaustion": "Exhaustion",
    "burnout": "Burnout",
    "intervention": "Management",
    "critical": "Critical state",
    "adaptation": "Adaptation",
    "action": "Action",
}


# Background drift that would drown out the events people care about.
ROUTINE_CAUSES = {"self_report", "adaptation", "tick", "capacity"}


def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _tracker_dict(tracker: Any) -> dict:
    if tracker is None:
        return {}
    if hasattr(tracker, "to_dict"):
        return tracker.to_dict()
    return tracker


def build_dynamics_view(tracker: Any, agents: list[Any], *, ledger_limit: int = 12) -> dict | None:
    data = _tracker_dict(tracker)
    if not data or data.get("dynamics") != "realistic":
        return None
    names = {
        _field(agent, "id"): f"{_field(agent, 'name')} ({_field(agent, 'role')})"
        for agent in agents
    }
    active_ids = [
        _field(agent, "id") for agent in agents if not _field(agent, "has_resigned", False)
    ]

    relationships = None
    graph = RelationshipGraph.from_dict(data.get("relationships"))
    if graph is not None:
        cohesion = graph.cohesion(active_ids)
        edges = []
        for observer_id in active_ids:
            for other_id, edge in graph.edges.get(observer_id, {}).items():
                if other_id not in active_ids:
                    continue
                last = edge.episodes[-1] if edge.episodes else None
                edges.append({
                    "from": observer_id,
                    "to": other_id,
                    "trust": round(edge.trust),
                    "respect": round(edge.respect),
                    "tension": round(edge.tension),
                    "alignment": round(edge.alignment),
                    "stance": edge.stance,
                    "interactions": edge.interactions,
                    "last": f"Week {last['round']}: {last['note']}" if last else None,
                })
        relationships = {
            "cohesion": {
                "index": round(cohesion["index"]) if cohesion.get("index") is not None else None,
                "polarization": cohesion.get("polarization"),
                "alliances": [
                    {"a": names.get(a, a), "b": names.get(b, b), "score": score}
                    for a, b, score in cohesion.get("alliances", [])
                ],
                "rivalries": [
                    {"a": names.get(a, a), "b": names.get(b, b), "tension": tension}
                    for a, b, tension in cohesion.get("rivalries", [])
                ],
            },
            "edges": edges,
        }

    initiatives = data.get("initiatives") or []
    latest = initiatives[-1] if initiatives else None
    initiative = None
    if latest:
        initiative = {
            key: latest.get(key)
            for key in (
                "summary", "proposer", "round_decided", "labels", "status", "progress",
                "commitment", "feasibility", "feasibility_notes", "late", "last_progress_delta",
            )
        }
        initiative["progress_history"] = [
            {"round": item.get("round"), "progress": item.get("progress")}
            for item in latest.get("history", [])
        ]

    ledger = data.get("ledger") or []
    notable = [entry for entry in ledger if entry.get("type") not in ROUTINE_CAUSES]
    causes = []
    for entry in (notable or ledger)[-ledger_limit:]:
        target = entry.get("target")
        causes.append({
            "round": entry.get("round"),
            "type": entry.get("type"),
            "label": CAUSE_LABELS.get(entry.get("type"), entry.get("type")),
            "cause": entry.get("cause"),
            "target": "Organization" if target == "world" else names.get(target, target),
            "deltas": entry.get("deltas", {}),
        })

    return {
        "mode": "realistic",
        "relationships": relationships,
        "initiative": initiative,
        "plans": [
            {
                "summary": item.get("summary"),
                "status": item.get("status"),
                "progress": item.get("progress"),
                "round_decided": item.get("round_decided"),
            }
            for item in initiatives
        ],
        "decisionHistory": data.get("decision_history") or [],
        "recentCauses": causes,
    }


def dynamics_summary_text(view: dict | None) -> str:
    """Plain-text digest for the report-writing model."""
    if not view:
        return ""
    lines = []
    relationships = view.get("relationships") or {}
    cohesion = relationships.get("cohesion") or {}
    if cohesion.get("index") is not None:
        lines.append(
            f"Relational cohesion {cohesion['index']}/100 (polarization {cohesion.get('polarization')})."
        )
    for alliance in cohesion.get("alliances", [])[:2]:
        lines.append(f"Alliance: {alliance['a']} & {alliance['b']} (alignment {alliance['score']}).")
    for rivalry in cohesion.get("rivalries", [])[:2]:
        lines.append(f"Rivalry: {rivalry['a']} vs {rivalry['b']} (tension {rivalry['tension']}).")
    for plan in view.get("plans", []):
        lines.append(
            f"Plan decided Week {plan.get('round_decided')}: \"{plan.get('summary')}\" — "
            f"{plan.get('status')} at {plan.get('progress')}% progress."
        )
    return "\n".join(lines)

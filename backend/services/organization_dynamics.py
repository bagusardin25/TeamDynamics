"""
Organization dynamics — turns team decisions into organizational consequences.

A decision is no longer a one-off bonus. When the team agrees on a proposal
it becomes an *initiative* that has to be executed week after week:

- its content (crunch, quality, communication, resourcing, descoping, ...)
  determines which organizational levers it moves and what it costs people;
- its speed depends on effective team capacity (headcount x productivity x
  strain), on the team's commitment (supporters work harder than people who
  were overruled) and on feasibility given the current world constraints;
- it can be delivered (customers and reputation recover, the proposer earns
  respect), slip past the deadline, or fail (stall or run out of budget),
  which reopens the decision.

The world also pushes back on people: deadline, budget and workload pressure
raise stress, stalled plans hurt morale and visible progress lifts it.

Everything here is deterministic and free of I/O so it can be unit-tested and
replayed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from data.world_state import WorldState, clamp

WORLD_KEYS = (
    "budget_remaining",
    "deadline_weeks_left",
    "team_capacity",
    "customer_satisfaction",
    "technical_debt",
    "company_reputation",
)

PLAN_PROFILES: dict[str, dict[str, Any]] = {
    "crunch": {
        "label": "Crunch / overtime push",
        "keywords": (
            "overtime", "weekend", "all-nighter", "all nighter", "24-hour",
            "24 hour", "crunch", "around the clock", "tonight", "asap",
            "double shift", "work late", "push through",
        ),
        "world_per_round": {"technical_debt": 2},
        "team_per_round": {"stress": 4, "morale": -1},
        "speed": 1.35,
    },
    "quality": {
        "label": "Verification & quality gates",
        "keywords": (
            "validat", "test", "checks", "verify", "verif", "review", "audit",
            "phased", "integrity", "checksum", "sign-off", "sign off",
            "post-mortem", "postmortem", "root cause", "qa",
        ),
        "world_per_round": {"technical_debt": -2},
        "team_per_round": {},
        "speed": 0.85,
    },
    "communication": {
        "label": "Stakeholder communication",
        "keywords": (
            "customer", "client", "communicat", "transparen", "status update",
            "disclos", "announce", "stakeholder", "notify", "update the board",
            "publish", "verified updates",
        ),
        "world_per_round": {"customer_satisfaction": 2, "company_reputation": 1},
        "team_per_round": {},
        "speed": 1.0,
    },
    "resourcing": {
        "label": "Add resources",
        "keywords": (
            "hire", "hiring", "contractor", "consultant", "vendor", "outsourc",
            "external help", "backfill", "temporary staff", "extra headcount",
        ),
        "world_per_round": {"budget_remaining": -4},
        "team_per_round": {"stress": -1},
        "on_activate": {"team_capacity": 5},
        "speed": 1.2,
    },
    "descoping": {
        "label": "Descope / renegotiate timeline",
        "keywords": (
            "cut scope", "descope", "reduce scope", "delay", "postpone",
            "extend the deadline", "extend deadline", "push back the",
            "renegotiat", "defer", "phase two", "mvp", "minimum viable",
        ),
        "world_per_round": {"customer_satisfaction": -1},
        "team_per_round": {"stress": -2},
        "on_activate": {"deadline_weeks_left": 1},
        "speed": 1.1,
    },
    "containment": {
        "label": "Contain & stabilize",
        "keywords": (
            "freeze", "rollback", "roll back", "restore", "isolat", "contain",
            "stabiliz", "hotfix", "patch", "shut down", "kill switch", "read-only",
        ),
        "world_per_round": {"technical_debt": 1, "customer_satisfaction": 1},
        "team_per_round": {},
        "speed": 1.1,
    },
    "people": {
        "label": "Protect the people",
        "keywords": (
            "comp time", "time off", "rotate", "rotation", "wellbeing",
            "well-being", "burnout", "mentor", "pair", "on-call schedule",
            "rest", "sustainable pace",
        ),
        "world_per_round": {},
        "team_per_round": {"stress": -2, "loyalty": 1},
        "speed": 0.95,
    },
    "cost_cutting": {
        "label": "Cut costs",
        "keywords": (
            "cut cost", "budget cut", "hiring freeze", "freeze hiring", "layoff",
            "reduce spend", "savings", "cost reduction",
        ),
        "world_per_round": {"budget_remaining": 3, "company_reputation": -1},
        "team_per_round": {"morale": -2, "loyalty": -1},
        "speed": 0.9,
    },
}

ANNOUNCEMENT_EFFECTS = {"budget_remaining": -3, "customer_satisfaction": 2, "company_reputation": 2}
DELIVERY_EFFECTS = {"customer_satisfaction": 8, "company_reputation": 5}
SLIP_EFFECTS = {"customer_satisfaction": -5, "company_reputation": -3}
FAILURE_EFFECTS = {"customer_satisfaction": -6, "company_reputation": -4}
NO_PLAN_DEADLINE_EFFECTS = {"customer_satisfaction": -6, "company_reputation": -4}
INDECISION_EFFECTS = {"customer_satisfaction": -2, "company_reputation": -1}

BASE_PROGRESS_PER_ROUND = 30.0
STALL_THRESHOLD = 4.0


def _field(agent: Any, name: str, default: Any = None) -> Any:
    if isinstance(agent, dict):
        return agent.get(name, default)
    return getattr(agent, name, default)


def _state(agent: Any) -> dict:
    state = _field(agent, "state", {})
    if hasattr(state, "model_dump"):
        return state.model_dump()
    return dict(state or {})


def classify_plan(text: str) -> list[str]:
    """Deterministically tag a proposal by the organizational levers it pulls."""
    lowered = (text or "").lower()
    tags = [
        tag
        for tag, profile in PLAN_PROFILES.items()
        if any(keyword in lowered for keyword in profile["keywords"])
    ]
    return tags or ["general"]


def plan_profile(tags: Iterable[str]) -> dict[str, Any]:
    """Combine the profiles of every tag a plan carries."""
    world: dict[str, int] = {}
    team: dict[str, int] = {}
    activate: dict[str, int] = {}
    speed = 1.0
    labels = []
    for tag in tags:
        profile = PLAN_PROFILES.get(tag)
        if not profile:
            continue
        labels.append(profile["label"])
        speed *= profile.get("speed", 1.0)
        for key, value in profile.get("world_per_round", {}).items():
            world[key] = world.get(key, 0) + value
        for key, value in profile.get("team_per_round", {}).items():
            team[key] = team.get(key, 0) + value
        for key, value in profile.get("on_activate", {}).items():
            activate[key] = activate.get(key, 0) + value
    return {
        "labels": labels or ["General plan"],
        "speed": max(0.6, min(1.6, speed)),
        "world_per_round": world,
        "team_per_round": team,
        "on_activate": activate,
    }


def apply_world_changes(world: WorldState, changes: dict[str, float]) -> dict[str, int]:
    """Apply integer deltas with clamping; returns the deltas actually applied."""
    applied: dict[str, int] = {}
    for key, delta in changes.items():
        if key not in WORLD_KEYS or not delta:
            continue
        before = getattr(world, key)
        if key == "deadline_weeks_left":
            after = max(0, before + int(round(delta)))
        else:
            after = clamp(before + int(round(delta)))
        setattr(world, key, after)
        if after != before:
            applied[key] = after - before
    return applied


def _active(agents: Iterable[Any]) -> list[Any]:
    return [agent for agent in agents if not _field(agent, "has_resigned", False)]


def effective_capacity(world: WorldState, agents: Iterable[Any]) -> float:
    """0-1.2 share of nominal throughput the team can actually deliver."""
    active = _active(agents)
    if not active:
        return 0.0
    states = [_state(agent) for agent in active]
    avg_productivity = sum(state.get("productivity", 75) for state in states) / len(states)
    avg_stress = sum(state.get("stress", 30) for state in states) / len(states)
    strain = max(0.0, avg_stress - 60) / 100
    value = (world.team_capacity / 100) * (avg_productivity / 80) * (1 - strain)
    return round(max(0.0, min(1.2, value)), 3)


def people_capacity(agents: Iterable[Any]) -> int:
    """Capacity implied by headcount and the productivity of who is left."""
    agents = list(agents)
    if not agents:
        return 0
    active = _active(agents)
    if not active:
        return 0
    headcount_ratio = len(active) / len(agents)
    avg_productivity = sum(_state(agent).get("productivity", 75) for agent in active) / len(active)
    factor = max(0.4, min(1.1, avg_productivity / 80))
    return clamp(int(round(100 * headcount_ratio * factor)))


def couple_capacity(world: WorldState, agents: Iterable[Any]) -> dict[str, int]:
    """Relax nominal capacity halfway toward what the people can actually carry."""
    target = people_capacity(agents)
    delta = int(round((target - world.team_capacity) * 0.5))
    return apply_world_changes(world, {"team_capacity": delta})


def assess_feasibility(tags: Iterable[str], world: WorldState, agents: Iterable[Any]) -> tuple[float, list[str]]:
    """How executable a plan is under current constraints (0.3-1.0) with reasons."""
    tags = set(tags)
    feasibility = 1.0
    notes: list[str] = []
    active = _active(agents)
    avg_stress = (
        sum(_state(agent).get("stress", 30) for agent in active) / len(active)
        if active else 0
    )
    if "resourcing" in tags and world.budget_remaining < 30:
        feasibility *= 0.5
        notes.append(f"budget at {world.budget_remaining}% cannot fund extra resources")
    if "crunch" in tags and avg_stress > 70:
        feasibility *= 0.7
        notes.append(f"team stress already at {round(avg_stress)}% — crunch will not hold")
    if "quality" in tags and world.deadline_weeks_left <= 1:
        feasibility *= 0.8
        notes.append("thorough verification barely fits the remaining time")
    if "descoping" in tags and world.customer_satisfaction < 35:
        feasibility *= 0.85
        notes.append("customers are already unhappy; asking for more time is a hard sell")
    if world.team_capacity < 60:
        feasibility *= 0.75
        notes.append(f"team capacity is only {world.team_capacity}%")
    if world.budget_remaining < 15:
        feasibility *= 0.8
        notes.append("almost no budget left for execution")
    return round(max(0.3, feasibility), 3), notes


@dataclass
class Initiative:
    summary: str
    proposer: str
    proposer_id: str | None
    round_decided: int
    tags: list[str]
    supporters: list[str] = field(default_factory=list)
    opponents: list[str] = field(default_factory=list)
    progress: float = 0.0
    commitment: float = 0.0
    feasibility: float = 1.0
    feasibility_notes: list[str] = field(default_factory=list)
    status: str = "executing"  # executing | delivered | failed
    stalled_rounds: int = 0
    late: bool = False
    last_progress_delta: float = 0.0
    history: list[dict] = field(default_factory=list)

    @property
    def is_active(self) -> bool:
        return self.status == "executing"

    def to_dict(self) -> dict:
        return {
            "summary": self.summary,
            "proposer": self.proposer,
            "proposer_id": self.proposer_id,
            "round_decided": self.round_decided,
            "tags": list(self.tags),
            "labels": plan_profile(self.tags)["labels"],
            "supporters": list(self.supporters),
            "opponents": list(self.opponents),
            "progress": round(self.progress, 1),
            "commitment": round(self.commitment, 3),
            "feasibility": round(self.feasibility, 3),
            "feasibility_notes": list(self.feasibility_notes),
            "status": self.status,
            "stalled_rounds": self.stalled_rounds,
            "late": self.late,
            "last_progress_delta": round(self.last_progress_delta, 1),
            "history": list(self.history),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Initiative":
        return cls(
            summary=data.get("summary", ""),
            proposer=data.get("proposer", ""),
            proposer_id=data.get("proposer_id"),
            round_decided=int(data.get("round_decided", 0)),
            tags=list(data.get("tags", ["general"])),
            supporters=list(data.get("supporters", [])),
            opponents=list(data.get("opponents", [])),
            progress=float(data.get("progress", 0.0)),
            commitment=float(data.get("commitment", 0.0)),
            feasibility=float(data.get("feasibility", 1.0)),
            feasibility_notes=list(data.get("feasibility_notes", [])),
            status=data.get("status", "executing"),
            stalled_rounds=int(data.get("stalled_rounds", 0)),
            late=bool(data.get("late", False)),
            last_progress_delta=float(data.get("last_progress_delta", 0.0)),
            history=list(data.get("history", [])),
        )


def member_commitment(agent_id: str, initiative: Initiative, graph: Any = None) -> float:
    """Buy-in of one person: backers commit, overruled people drag their feet."""
    if agent_id == initiative.proposer_id or agent_id in initiative.supporters:
        return 1.0
    if agent_id in initiative.opponents:
        base = 0.35
    else:
        base = 0.55
    if graph is not None and initiative.proposer_id:
        alignment = graph.alignment(agent_id, initiative.proposer_id)
        base += (alignment - 55) / 150  # +/- ~0.3 depending on the relationship
    return round(max(0.1, min(1.0, base)), 3)


def team_commitment(initiative: Initiative, agents: Iterable[Any], graph: Any = None) -> float:
    """Productivity-weighted average commitment of the active team."""
    active = _active(agents)
    if not active:
        return 0.0
    weights = []
    values = []
    for agent in active:
        weight = max(10, _state(agent).get("productivity", 75))
        weights.append(weight)
        values.append(member_commitment(_field(agent, "id"), initiative, graph) * weight)
    return round(sum(values) / sum(weights), 3)


def activate_initiative(
    proposal: Any,
    world: WorldState,
    round_num: int,
    agents: Iterable[Any],
    graph: Any = None,
) -> tuple[Initiative, dict[str, int]]:
    """Turn an adopted proposal into an executing initiative."""
    agents = list(agents)
    tags = classify_plan(proposal.summary)
    initiative = Initiative(
        summary=proposal.summary,
        proposer=proposal.proposer,
        proposer_id=getattr(proposal, "proposer_id", None),
        round_decided=round_num,
        tags=tags,
        supporters=[agent_id for agent_id in getattr(proposal, "supporter_ids", []) if agent_id],
        opponents=[agent_id for agent_id in getattr(proposal, "opponent_ids", []) if agent_id],
    )
    initiative.feasibility, initiative.feasibility_notes = assess_feasibility(tags, world, agents)
    initiative.commitment = team_commitment(initiative, agents, graph)
    profile = plan_profile(tags)
    changes = dict(ANNOUNCEMENT_EFFECTS)
    for key, value in profile["on_activate"].items():
        changes[key] = changes.get(key, 0) + value
    applied = apply_world_changes(world, changes)
    initiative.history.append({
        "round": round_num,
        "event": "decided",
        "progress": 0.0,
        "commitment": initiative.commitment,
        "feasibility": initiative.feasibility,
        "world": applied,
    })
    return initiative, applied


@dataclass
class AdvanceResult:
    progress_delta: float = 0.0
    world_changes: dict[str, int] = field(default_factory=dict)
    team_changes: dict[str, int] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)  # delivered | failed | slipped
    message: str | None = None


def advance_initiative(
    initiative: Initiative,
    world: WorldState,
    agents: Iterable[Any],
    round_num: int,
    graph: Any = None,
    *,
    deadline_just_passed: bool = False,
    effort: float = 1.0,
    first_week: bool = False,
) -> AdvanceResult:
    """Execute one week of an initiative and return its consequences.

    ``effort`` reflects what people actually did this week (reporting progress
    and helping colleagues push work forward; blaming and threatening to quit
    drag it down). ``first_week`` halves the work for a plan decided mid-week
    and never counts as a stall.
    """
    result = AdvanceResult()
    if not initiative.is_active:
        return result
    agents = list(agents)
    profile = plan_profile(initiative.tags)
    initiative.feasibility, initiative.feasibility_notes = assess_feasibility(
        initiative.tags, world, agents
    )
    initiative.commitment = team_commitment(initiative, agents, graph)
    capacity = effective_capacity(world, agents)
    delta = (
        BASE_PROGRESS_PER_ROUND
        * profile["speed"]
        * capacity
        * (0.4 + 0.6 * initiative.commitment)
        * initiative.feasibility
        * max(0.4, min(1.4, effort))
        * (0.5 if first_week else 1.0)
    )
    delta = round(delta, 1)
    initiative.progress = min(100.0, initiative.progress + delta)
    initiative.last_progress_delta = delta
    result.progress_delta = delta

    # Execution effort moves the levers in proportion to real participation.
    effort = max(0.3, min(1.0, capacity * (0.5 + 0.5 * initiative.commitment)))
    scaled_world = {
        key: int(round(value * effort))
        for key, value in profile["world_per_round"].items()
    }
    result.world_changes = apply_world_changes(world, scaled_world)
    result.team_changes = dict(profile["team_per_round"])

    if first_week:
        pass
    elif delta < STALL_THRESHOLD:
        initiative.stalled_rounds += 1
    else:
        initiative.stalled_rounds = 0

    if initiative.progress >= 100.0:
        initiative.status = "delivered"
        delivered = apply_world_changes(world, DELIVERY_EFFECTS)
        for key, value in delivered.items():
            result.world_changes[key] = result.world_changes.get(key, 0) + value
        result.events.append("delivered")
        result.message = (
            f"🏁 PLAN DELIVERED: \"{initiative.summary}\" "
            f"(proposed by {initiative.proposer}) is complete. Customers and leadership notice."
        )
    elif world.budget_remaining <= 5 or initiative.stalled_rounds >= 2:
        initiative.status = "failed"
        failed = apply_world_changes(world, FAILURE_EFFECTS)
        for key, value in failed.items():
            result.world_changes[key] = result.world_changes.get(key, 0) + value
        reason = (
            "the budget ran out"
            if world.budget_remaining <= 5
            else "execution stalled two weeks in a row"
        )
        result.events.append("failed")
        result.message = (
            f"💥 PLAN FAILED: \"{initiative.summary}\" collapsed because {reason}. "
            "The decision is open again."
        )
    elif deadline_just_passed and not initiative.late:
        initiative.late = True
        slipped = apply_world_changes(world, SLIP_EFFECTS)
        for key, value in slipped.items():
            result.world_changes[key] = result.world_changes.get(key, 0) + value
        result.events.append("slipped")
        result.message = (
            f"⏰ DEADLINE MISSED: the plan is only {round(initiative.progress)}% done. "
            "Customers are told it will be late."
        )

    initiative.history.append({
        "round": round_num,
        "event": result.events[0] if result.events else "progress",
        "progress": round(initiative.progress, 1),
        "progress_delta": delta,
        "capacity": capacity,
        "commitment": initiative.commitment,
        "feasibility": initiative.feasibility,
        "world": dict(result.world_changes),
    })
    initiative.history = initiative.history[-24:]
    return result


def indecision_drift(world: WorldState, round_num: int, total_rounds: int) -> dict[str, int]:
    """Every week past the debate window without an agreed plan costs trust."""
    if total_rounds <= 0 or round_num / total_rounds < 0.35:
        return {}
    return apply_world_changes(world, INDECISION_EFFECTS)


def organizational_pressure(
    world: WorldState,
    initiative: Initiative | None,
    *,
    delivered: bool = False,
) -> dict[str, int]:
    """Weekly stress/morale pressure the organization puts on each person.

    Deadline pressure only applies while the work is still outstanding.
    """
    stress = 0
    morale = 0
    if not delivered:
        if world.deadline_weeks_left <= 1:
            stress += 4
        elif world.deadline_weeks_left <= 3:
            stress += 2
    if world.budget_remaining < 30:
        stress += 2
    if world.team_capacity < 80:
        stress += int(round((80 - world.team_capacity) / 8))
    if not delivered:
        morale -= 1  # a crisis that is still open is a chronic stressor
    if world.customer_satisfaction < 30:
        morale -= 2
    if initiative is not None and initiative.is_active:
        if initiative.last_progress_delta >= 15:
            morale += 1  # visible progress — small wins matter
            stress -= 1
        elif initiative.stalled_rounds:
            morale -= 2
    changes = {}
    if stress:
        changes["stress"] = stress
    if morale:
        changes["morale"] = morale
    return changes


def describe_for_prompt(
    initiative: Initiative | None,
    agent_id: str | None,
    world: WorldState,
    round_num: int,
    total_rounds: int,
    past: Iterable[Initiative] = (),
) -> str:
    """Prompt-ready summary of where the organization stands on execution."""
    lines: list[str] = []
    failed = [item for item in past if item.status == "failed"]
    if failed:
        last = failed[-1]
        lines.append(
            f"FAILED PLAN (remembered): \"{last.summary}\" by {last.proposer} collapsed — do not repeat it unchanged."
        )
    if initiative is None:
        if total_rounds and round_num / total_rounds >= 0.35:
            lines.append(
                "NO AGREED PLAN: every week without a decision costs about 2% customer satisfaction "
                "and 1% reputation. Converge or explain what would make you agree."
            )
        else:
            lines.append("NO AGREED PLAN YET: proposals still need real backing from colleagues.")
        return "\n".join(lines)

    profile = plan_profile(initiative.tags)
    status = {
        "executing": "IN EXECUTION",
        "delivered": "DELIVERED",
        "failed": "FAILED",
    }.get(initiative.status, initiative.status.upper())
    lines.append(
        f"TEAM PLAN ({status}, decided Week {initiative.round_decided}, proposed by {initiative.proposer}): "
        f"\"{initiative.summary}\""
    )
    lines.append(
        f"- Type: {', '.join(profile['labels'])}; progress {round(initiative.progress)}% "
        f"(+{round(initiative.last_progress_delta)} last week); team commitment {round(initiative.commitment * 100)}%; "
        f"feasibility {round(initiative.feasibility * 100)}%"
        + (" — LATE" if initiative.late else "")
    )
    if initiative.feasibility_notes:
        lines.append(f"- Constraints biting: {'; '.join(initiative.feasibility_notes)}")
    if agent_id:
        if agent_id == initiative.proposer_id:
            lines.append("- It is YOUR plan: its success or failure reflects on you.")
        elif agent_id in initiative.supporters:
            lines.append("- You backed this plan.")
        elif agent_id in initiative.opponents:
            lines.append("- You were overruled on this plan.")
    return "\n".join(lines)


_WORD = re.compile(r"[a-z0-9']+")


def content_tokens(text: str) -> set[str]:
    """Lower-cased content words (used for proposal matching)."""
    stop = {
        "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with",
        "we", "our", "is", "are", "be", "it", "that", "this", "by", "as", "at",
        "i", "you", "your", "my", "me", "should", "will", "can", "must", "but",
        "not", "so", "if", "then", "than", "from", "into", "all", "their", "they",
    }
    return {
        token for token in _WORD.findall((text or "").lower())
        if len(token) > 2 and token not in stop
    }

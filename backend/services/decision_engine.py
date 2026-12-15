"""
Decision Engine — tracks proposals, votes with hierarchy-weighted influence,
processes action consequences on the world state, and determines outcomes.

v2: Added power hierarchy weighting, action-consequence coupling, and
    world-state-aware outcome determination.
v3: "Realistic" dynamics path (``process_agent_turn``): votes target the
    proposal an agent actually refers to, a decision needs genuine backing
    from colleagues (no more one-person "team decisions"), the bar scales
    with the size and informal authority of the team, revised proposals
    supersede their earlier versions, and adopted proposals become executing
    initiatives instead of a one-off world bonus. The legacy path
    (``process_agent_action``) is preserved unchanged for A/B measurement.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

from data.world_state import (
    WorldState, get_role_influence, apply_action_to_world,
    apply_decision_to_world,
)
from models.relationships import RelationshipGraph
from services.organization_dynamics import (
    Initiative, apply_world_changes, content_tokens,
)

logger = logging.getLogger(__name__)

DYNAMICS_LEGACY = "legacy"
DYNAMICS_REALISTIC = "realistic"

# Direct, immediate world effects of talking/acting in the realistic path.
# Real organizational consequences come from executing decided initiatives,
# so these only capture first-order effects (friction, management time).
REALISTIC_ACTION_WORLD_EFFECTS: dict[str, dict[str, int]] = {
    "escalate": {"budget_remaining": -1},
    "blame": {"team_capacity": -2},
    "resign_threat": {"team_capacity": -1},
    "raise_alarm": {"technical_debt": -1},
}

# How much real work an action represents during execution (1.0 = normal).
ACTION_EFFORT: dict[str, float] = {
    "report_progress": 1.2,
    "support_colleague": 1.15,
    "raise_alarm": 1.05,
    "commit_to_stay": 1.05,
    "rally_team": 1.0,
    "propose_solution": 1.0,
    "support_proposal": 1.0,
    "negotiate": 0.95,
    "acknowledge_team": 1.0,
    "assess_situation": 1.0,
    "reflect": 0.95,
    "express_concern": 0.9,
    "oppose_proposal": 0.9,
    "escalate": 0.85,
    "do_nothing": 0.8,
    "blame": 0.7,
    "resign_threat": 0.6,
}


# ── Outcome definitions ───────────────────────────────────────────────

@dataclass
class SimulationOutcome:
    id: str
    emoji: str
    title: str
    description: str


OUTCOMES = {
    "team_triumph": SimulationOutcome(
        id="team_triumph",
        emoji="🏆",
        title="Team Triumph",
        description="The team united under pressure, made decisive choices, and overcame the crisis together. Morale held strong and no one was left behind.",
    ),
    "negotiated_settlement": SimulationOutcome(
        id="negotiated_settlement",
        emoji="🤝",
        title="Negotiated Settlement",
        description="Through heated debate and compromise, the team reached an agreement that most members could live with. Not everyone is happy, but the team survived.",
    ),
    "pyrrhic_victory": SimulationOutcome(
        id="pyrrhic_victory",
        emoji="⚡",
        title="Pyrrhic Victory",
        description="The crisis was addressed, but at a significant human cost. Key team members burned out or left, and the remaining team carries the scars.",
    ),
    "team_fracture": SimulationOutcome(
        id="team_fracture",
        emoji="💔",
        title="Team Fracture",
        description="The crisis exposed deep fault lines. The team splintered into factions, and too many members walked away. Recovery will be long and uncertain.",
    ),
    "total_collapse": SimulationOutcome(
        id="total_collapse",
        emoji="🔥",
        title="Total Collapse",
        description="The team disintegrated under the weight of the crisis. Everyone resigned or burned out. There is no team left to rebuild.",
    ),
    "stalemate": SimulationOutcome(
        id="stalemate",
        emoji="⏳",
        title="Stalemate",
        description="Weeks of discussion produced no clear decisions. The team talked in circles while the crisis deepened, unable to commit to any course of action.",
    ),
}


# ── Decision Tracker (per-simulation, in-memory with DB persistence) ──

@dataclass
class Proposal:
    proposer: str            # agent name
    proposer_role: str       # agent role (for hierarchy weight)
    summary: str             # short description
    round_proposed: int
    supporters: list[str] = field(default_factory=list)
    supporter_roles: list[str] = field(default_factory=list)
    opponents: list[str] = field(default_factory=list)
    opponent_roles: list[str] = field(default_factory=list)
    proposer_id: str | None = None
    supporter_ids: list[str | None] = field(default_factory=list)
    opponent_ids: list[str | None] = field(default_factory=list)
    status: str = "open"  # open | decided | superseded | failed
    round_decided: int | None = None

    def _sync_id_lists(self) -> None:
        while len(self.supporter_ids) < len(self.supporters):
            self.supporter_ids.append(None)
        while len(self.opponent_ids) < len(self.opponents):
            self.opponent_ids.append(None)

    def add_supporter(self, name: str, role: str, agent_id: str | None = None) -> bool:
        """Record support; returns True if this person switched from opposing."""
        self._sync_id_lists()
        flipped = False
        if name in self.opponents:
            index = self.opponents.index(name)
            self.opponents.pop(index)
            self.opponent_roles.pop(index)
            self.opponent_ids.pop(index)
            flipped = True
        if name not in self.supporters and name != self.proposer:
            self.supporters.append(name)
            self.supporter_roles.append(role)
            self.supporter_ids.append(agent_id)
        return flipped

    def add_opponent(self, name: str, role: str, agent_id: str | None = None) -> bool:
        """Record opposition; returns True if this person switched from supporting."""
        self._sync_id_lists()
        flipped = False
        if name in self.supporters:
            index = self.supporters.index(name)
            self.supporters.pop(index)
            self.supporter_roles.pop(index)
            self.supporter_ids.pop(index)
            flipped = True
        if name not in self.opponents and name != self.proposer:
            self.opponents.append(name)
            self.opponent_roles.append(role)
            self.opponent_ids.append(agent_id)
        return flipped

    def weighted_support_with(self, influence_by_name: dict[str, float] | None) -> float:
        """Weighted support using effective (formal + earned) influence."""
        if not influence_by_name:
            return self.weighted_support

        def weight(name: str, role: str) -> float:
            return influence_by_name.get(name, get_role_influence(role))

        score = weight(self.proposer, self.proposer_role)
        for name, role in zip(self.supporters, self.supporter_roles):
            score += weight(name, role)
        for name, role in zip(self.opponents, self.opponent_roles):
            score -= weight(name, role)
        return score

    @property
    def weighted_support(self) -> float:
        """Calculate hierarchy-weighted support score."""
        score = get_role_influence(self.proposer_role)  # Proposer counts
        for role in self.supporter_roles:
            score += get_role_influence(role)
        for role in self.opponent_roles:
            score -= get_role_influence(role)
        return score

    @property
    def net_support(self) -> int:
        """Simple head-count support (backward compatible)."""
        return len(self.supporters) - len(self.opponents)

    def to_dict(self) -> dict:
        """Serialize proposal to a dict for DB persistence."""
        return {
            "proposer": self.proposer,
            "proposer_role": self.proposer_role,
            "summary": self.summary,
            "round_proposed": self.round_proposed,
            "supporters": self.supporters,
            "supporter_roles": self.supporter_roles,
            "opponents": self.opponents,
            "opponent_roles": self.opponent_roles,
            "proposer_id": self.proposer_id,
            "supporter_ids": self.supporter_ids,
            "opponent_ids": self.opponent_ids,
            "status": self.status,
            "round_decided": self.round_decided,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Proposal:
        """Deserialize a proposal from a dict."""
        proposal = cls(
            proposer=data["proposer"],
            proposer_role=data["proposer_role"],
            summary=data["summary"],
            round_proposed=data["round_proposed"],
            supporters=data.get("supporters", []),
            supporter_roles=data.get("supporter_roles", []),
            opponents=data.get("opponents", []),
            opponent_roles=data.get("opponent_roles", []),
            proposer_id=data.get("proposer_id"),
            supporter_ids=list(data.get("supporter_ids", [])),
            opponent_ids=list(data.get("opponent_ids", [])),
            status=data.get("status", "open"),
            round_decided=data.get("round_decided"),
        )
        proposal._sync_id_lists()
        return proposal


@dataclass
class DecisionTracker:
    proposals: list[Proposal] = field(default_factory=list)
    decided_proposal: Proposal | None = None
    escalation_count: int = 0
    resign_threats: list[str] = field(default_factory=list)
    action_log: list[dict] = field(default_factory=list)
    dynamics: str = DYNAMICS_LEGACY
    relationships: RelationshipGraph | None = None
    initiatives: list[Initiative] = field(default_factory=list)
    ledger: list[dict] = field(default_factory=list)
    decision_history: list[dict] = field(default_factory=list)

    LEDGER_LIMIT = 400

    def add_action(self, round_num: int, agent_name: str, agent_role: str,
                   action: str, detail: str = "", **extra: Any):
        entry = {
            "round": round_num,
            "agent": agent_name,
            "role": agent_role,
            "action": action,
            "detail": detail,
        }
        entry.update({key: value for key, value in extra.items() if value is not None})
        self.action_log.append(entry)
        return entry

    def log_cause(
        self,
        round_num: int,
        cause_type: str,
        cause: str,
        target: str,
        deltas: dict,
    ) -> None:
        """Append to the causal ledger: every state change gets a recorded cause."""
        cleaned = {key: value for key, value in (deltas or {}).items() if value}
        if not cleaned:
            return
        self.ledger.append({
            "round": round_num,
            "type": cause_type,
            "cause": cause[:200],
            "target": target,
            "deltas": cleaned,
        })
        if len(self.ledger) > self.LEDGER_LIMIT:
            self.ledger = self.ledger[-self.LEDGER_LIMIT:]

    @property
    def active_initiative(self) -> Initiative | None:
        if self.initiatives and self.initiatives[-1].is_active:
            return self.initiatives[-1]
        return None

    @property
    def latest_initiative(self) -> Initiative | None:
        return self.initiatives[-1] if self.initiatives else None

    def open_proposals(self) -> list[Proposal]:
        return [p for p in self.proposals if p.status == "open"]

    def get_leading_proposal(self) -> Proposal | None:
        """Return the proposal with the most weighted support, or None."""
        candidates = [
            p for p in self.proposals if p.status in ("open", "decided")
        ]
        if not candidates:
            return None
        ranked = sorted(candidates, key=lambda p: p.weighted_support, reverse=True)
        if ranked[0].weighted_support > 0:
            return ranked[0]
        return None

    def get_decision_summary(self, team: "TeamContext | None" = None) -> str:
        """Human-readable summary of the current decision state."""
        if team is not None and self.dynamics == DYNAMICS_REALISTIC:
            return self._realistic_summary(team)
        if self.decided_proposal:
            p = self.decided_proposal
            return (
                f"DECIDED: \"{p.summary}\" (proposed by {p.proposer}, "
                f"supported by {', '.join(p.supporters) or 'none'}, "
                f"opposed by {', '.join(p.opponents) or 'none'})"
            )

        leading = self.get_leading_proposal()
        if leading:
            influence_note = ""
            proposer_influence = get_role_influence(leading.proposer_role)
            if proposer_influence >= 2.0:
                influence_note = f" — {leading.proposer}'s seniority gives this extra weight"
            return (
                f"LEADING PROPOSAL: \"{leading.summary}\" by {leading.proposer} "
                f"(weighted influence: {leading.weighted_support:.1f}){influence_note}"
            )

        if self.proposals:
            return f"OPEN DEBATE: {len(self.proposals)} proposals on the table, no consensus yet."

        return "NO PROPOSALS YET: The team hasn't proposed any concrete solutions."

    def _realistic_summary(self, team: "TeamContext") -> str:
        lines: list[str] = []
        if self.decided_proposal and self.decided_proposal.status == "decided":
            p = self.decided_proposal
            lines.append(
                f"DECIDED (Week {p.round_decided}): \"{p.summary}\" — proposed by {p.proposer}; "
                f"backed by {', '.join(p.supporters) or 'nobody else'}; "
                f"overruled: {', '.join(p.opponents) or 'nobody'}."
            )
        open_ranked = sorted(
            self.open_proposals(),
            key=lambda p: p.weighted_support_with(team.influence_by_name),
            reverse=True,
        )[:3]
        if open_ranked:
            lines.append(
                "OPEN PROPOSALS (a plan passes when backers' weighted influence reaches "
                f"{team.threshold:.1f} and at least one colleague besides the proposer backs it):"
            )
            for p in open_ranked:
                support = p.weighted_support_with(team.influence_by_name)
                lines.append(
                    f"- \"{p.summary}\" by {p.proposer} — support {support:.1f}/{team.threshold:.1f}; "
                    f"backers: {', '.join(p.supporters) or 'none yet'}; "
                    f"opposed by: {', '.join(p.opponents) or 'nobody'}"
                )
        if not lines:
            failed = [entry for entry in self.decision_history if entry.get("status") == "failed"]
            if failed:
                return (
                    f"NO WORKING PLAN: \"{failed[-1]['summary']}\" failed. "
                    "The team must agree on a new course."
                )
            return "NO PROPOSALS YET: The team hasn't proposed any concrete solutions."
        return "\n".join(lines)

    def get_action_consequences_summary(self) -> str:
        """Summarize what concrete actions have produced consequences."""
        if not self.action_log:
            return ""
        recent = self.action_log[-6:]
        lines = []
        for entry in recent:
            if entry["action"] not in ("do_nothing", "reflect", "assess_situation"):
                lines.append(
                    f"- {entry['agent']}: {entry['action']}"
                    + (f" — \"{entry['detail']}\"" if entry.get("detail") else "")
                )
        return "\n".join(lines) if lines else ""

    def to_dict(self) -> dict:
        """Serialize the entire tracker to a dict for DB persistence."""
        decided_index = None
        if self.decided_proposal is not None:
            for index, proposal in enumerate(self.proposals):
                if proposal is self.decided_proposal:
                    decided_index = index
                    break
        return {
            "proposals": [p.to_dict() for p in self.proposals],
            "decided_proposal": self.decided_proposal.to_dict() if self.decided_proposal else None,
            "decided_index": decided_index,
            "escalation_count": self.escalation_count,
            "resign_threats": self.resign_threats,
            "action_log": self.action_log,
            "dynamics": self.dynamics,
            "relationships": self.relationships.to_dict() if self.relationships else None,
            "initiatives": [initiative.to_dict() for initiative in self.initiatives],
            "ledger": self.ledger,
            "decision_history": self.decision_history,
        }

    def to_json(self) -> str:
        """Serialize the tracker to a JSON string."""
        return json.dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data: dict) -> DecisionTracker:
        """Deserialize a tracker from a dict."""
        proposals = [Proposal.from_dict(p) for p in data.get("proposals", [])]
        decided_index = data.get("decided_index")
        if isinstance(decided_index, int) and 0 <= decided_index < len(proposals):
            decided = proposals[decided_index]  # keep object identity with the list
        elif data.get("decided_proposal"):
            decided = Proposal.from_dict(data["decided_proposal"])
        else:
            decided = None
        tracker = cls(
            proposals=proposals,
            decided_proposal=decided,
            escalation_count=data.get("escalation_count", 0),
            resign_threats=data.get("resign_threats", []),
            action_log=data.get("action_log", []),
            dynamics=data.get("dynamics", DYNAMICS_LEGACY),
            relationships=RelationshipGraph.from_dict(data.get("relationships")),
            initiatives=[Initiative.from_dict(item) for item in data.get("initiatives", [])],
            ledger=list(data.get("ledger", [])),
            decision_history=list(data.get("decision_history", [])),
        )
        return tracker

    @classmethod
    def from_json(cls, json_str: str) -> DecisionTracker:
        """Deserialize a tracker from a JSON string."""
        return cls.from_dict(json.loads(json_str))


# In-memory store of trackers by sim_id (cache — DB is source of truth)
_decision_trackers: dict[str, DecisionTracker] = {}


def get_tracker(sim_id: str) -> DecisionTracker:
    """Get or create a decision tracker for a simulation."""
    if sim_id not in _decision_trackers:
        _decision_trackers[sim_id] = DecisionTracker()
    return _decision_trackers[sim_id]


async def get_tracker_with_restore(sim_id: str) -> DecisionTracker:
    """Get tracker from memory, or restore from Redis/DB if not cached.
    Resolution: local cache → Redis → PostgreSQL → create fresh."""
    if sim_id in _decision_trackers:
        return _decision_trackers[sim_id]

    # Layer 2: Try Redis shared cache
    from services import state_manager
    redis_data = await state_manager.get_tracker_data(sim_id)
    if redis_data:
        try:
            tracker = DecisionTracker.from_dict(redis_data)
            _decision_trackers[sim_id] = tracker
            logger.info(f"🔄 Restored decision tracker for simulation {sim_id} from Redis")
            return tracker
        except Exception as e:
            logger.debug(f"Failed to restore tracker from Redis for {sim_id}: {e}")

    # Layer 3: Try PostgreSQL
    from models.database import get_decision_tracker as db_get_tracker
    saved_json = await db_get_tracker(sim_id)
    if saved_json:
        try:
            tracker = DecisionTracker.from_json(saved_json)
            _decision_trackers[sim_id] = tracker
            logger.info(f"🔄 Restored decision tracker for simulation {sim_id} from DB")
            return tracker
        except Exception as e:
            logger.warning(f"Failed to restore decision tracker for {sim_id}: {e}")

    # Create fresh
    _decision_trackers[sim_id] = DecisionTracker()
    return _decision_trackers[sim_id]


async def load_tracker_snapshot(sim_id: str) -> dict | None:
    """Read-only tracker snapshot (memory → Redis → DB) that does not re-cache it.

    Used after a simulation completed (its live tracker has been released) to
    build reports and realism scorecards.
    """
    live = _decision_trackers.get(sim_id)
    if live is not None:
        return live.to_dict()
    from services import state_manager
    try:
        data = await state_manager.get_tracker_data(sim_id)
    except Exception:
        data = None
    if data:
        return data
    try:
        from models.database import get_decision_tracker as db_get_tracker
        raw = await db_get_tracker(sim_id)
    except Exception as error:
        logger.debug("No persisted tracker for %s: %s", sim_id, error)
        raw = None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


async def persist_tracker(sim_id: str):
    """Persist the current decision tracker state to Redis + DB."""
    tracker = _decision_trackers.get(sim_id)
    if not tracker:
        return
    try:
        tracker_data = tracker.to_dict()

        # Write to Redis (fast, cross-worker)
        from services import state_manager
        await state_manager.set_tracker_data(sim_id, tracker_data)

        # Write to DB (persistent)
        from models.database import save_decision_tracker
        await save_decision_tracker(sim_id, tracker.to_json())
    except Exception as e:
        logger.warning(f"Failed to persist decision tracker for {sim_id}: {e}")


def process_agent_action(
    sim_id: str,
    round_num: int,
    agent_name: str,
    agent_role: str,
    action: str,
    detail: str = "",
    world: WorldState | None = None,
) -> str | None:
    """
    Process an agent's action, apply world consequences, and return
    a system message if a significant event occurred.
    """
    tracker = get_tracker(sim_id)
    tracker.add_action(round_num, agent_name, agent_role, action, detail)
    system_msg = None

    # ── Apply action consequences to world state ──────────────────
    world_changes = {}
    if world:
        world_changes = apply_action_to_world(world, action)
        if world_changes:
            logger.info(f"Action '{action}' by {agent_name} → world changes: {world_changes}")

    # ── Process specific actions ──────────────────────────────────
    if action == "propose_solution" and detail:
        tracker.proposals.append(Proposal(
            proposer=agent_name,
            proposer_role=agent_role,
            summary=detail,
            round_proposed=round_num,
        ))
        influence = get_role_influence(agent_role)
        weight_note = ""
        if influence >= 2.0:
            weight_note = f" (carries senior authority, influence weight: {influence:.1f})"
        elif influence <= 0.7:
            weight_note = " (junior voice — needs senior backing to pass)"
        system_msg = f"📋 {agent_name} has proposed: \"{detail}\"{weight_note}"

    elif action == "support_proposal":
        leading = tracker.get_leading_proposal()
        target = leading or (tracker.proposals[-1] if tracker.proposals else None)
        if target and agent_name not in target.supporters:
            target.supporters.append(agent_name)
            target.supporter_roles.append(agent_role)
            if agent_name in target.opponents:
                idx = target.opponents.index(agent_name)
                target.opponents.pop(idx)
                target.opponent_roles.pop(idx)

    elif action == "oppose_proposal":
        leading = tracker.get_leading_proposal()
        target = leading or (tracker.proposals[-1] if tracker.proposals else None)
        if target and agent_name not in target.opponents:
            target.opponents.append(agent_name)
            target.opponent_roles.append(agent_role)
            if agent_name in target.supporters:
                idx = target.supporters.index(agent_name)
                target.supporters.pop(idx)
                target.supporter_roles.pop(idx)
            # If a senior person opposes, it's notable
            if get_role_influence(agent_role) >= 2.0:
                system_msg = f"❌ {agent_name} (senior authority) opposes the current proposal."

    elif action == "escalate":
        tracker.escalation_count += 1
        if tracker.escalation_count >= 2:
            system_msg = "⬆️ Multiple team members have escalated to management. Leadership is now involved."

    elif action == "resign_threat":
        if agent_name not in tracker.resign_threats:
            tracker.resign_threats.append(agent_name)
            system_msg = f"⚠️ {agent_name} has hinted at resignation."

    elif action == "blame":
        system_msg = f"👉 {agent_name} is pointing fingers. Team tension is rising."

    # ── Check for decision (hierarchy-weighted threshold) ─────────
    if not tracker.decided_proposal:
        for proposal in tracker.proposals:
            # Weighted threshold: need 3.0+ weighted influence
            # (e.g., 1 Tech Lead + 1 Junior = 2.0 + 0.7 = 2.7, not enough)
            # (e.g., 1 Tech Lead + 1 Senior = 2.0 + 1.5 = 3.5, passes)
            if proposal.weighted_support >= 3.0:
                tracker.decided_proposal = proposal
                system_msg = (
                    f"✅ TEAM DECISION REACHED: \"{proposal.summary}\" "
                    f"(proposed by {proposal.proposer}, "
                    f"supported by {', '.join(proposal.supporters)}, "
                    f"weighted influence: {proposal.weighted_support:.1f})"
                )
                # Apply decision consequences to world
                if world:
                    apply_decision_to_world(world)
                break

    # ── Add world change note to system message ───────────────────
    if world_changes and not system_msg:
        change_parts = []
        for k, v in world_changes.items():
            label = k.replace("_", " ").title()
            sign = "+" if v > 0 else ""
            change_parts.append(f"{label}: {sign}{v}%")
        if change_parts:
            system_msg = f"📉 Impact of {agent_name}'s action: {', '.join(change_parts)}"

    return system_msg


# ── Realistic dynamics path ───────────────────────────────────────────

@dataclass
class TeamMember:
    id: str
    name: str      # display name, e.g. "Maya Pratama (CEO)"
    role: str
    influence: float


@dataclass
class TeamContext:
    """Who is still on the team and how much weight their voice carries."""
    members: list[TeamMember]

    @classmethod
    def build(
        cls,
        agents: Iterable[Any],
        graph: RelationshipGraph | None = None,
    ) -> "TeamContext":
        active = [agent for agent in agents if not getattr(agent, "has_resigned", False)]
        active_ids = [agent.id for agent in active]
        members = []
        for agent in active:
            formal = get_role_influence(agent.role)
            earned = graph.peer_respect(agent.id, active_ids) if graph else 50.0
            members.append(TeamMember(
                id=agent.id,
                name=f"{agent.name} ({agent.role})",
                role=agent.role,
                # Formal authority scaled by informal authority (0.8x - 1.2x).
                influence=round(formal * (0.8 + 0.4 * earned / 100), 3),
            ))
        return cls(members=members)

    @property
    def total_influence(self) -> float:
        return sum(member.influence for member in self.members)

    @property
    def threshold(self) -> float:
        """Majority of the team's influence, never trivially low for small teams."""
        total = self.total_influence
        return round(max(0.5 * total, min(3.0, 0.6 * total)), 2)

    @property
    def influence_by_name(self) -> dict[str, float]:
        return {member.name: member.influence for member in self.members}

    def influence_of(self, name: str, role: str) -> float:
        return self.influence_by_name.get(name, get_role_influence(role))


@dataclass
class TurnResult:
    system_message: str | None = None
    target_proposal: Proposal | None = None
    new_proposal: Proposal | None = None
    superseded: Proposal | None = None
    decided: Proposal | None = None
    stance_flip: bool = False
    world_changes: dict[str, int] = field(default_factory=dict)
    log_entry: dict | None = None


def resolve_target_proposal(
    tracker: DecisionTracker,
    agent_name: str,
    text: str,
    mentioned_ids: Iterable[str] = (),
) -> Proposal | None:
    """Pick the proposal an agent is actually reacting to (not just the leader)."""
    candidates = [
        proposal for proposal in tracker.proposals
        if proposal.status in ("open", "decided") and proposal.proposer != agent_name
    ]
    if not candidates:
        return None
    mentioned = set(mentioned_ids)
    tokens = content_tokens(text)
    leading = tracker.get_leading_proposal()

    def score(item: tuple[int, Proposal]) -> float:
        index, proposal = item
        value = 0.0
        if proposal.proposer_id and proposal.proposer_id in mentioned:
            value += 3.0
        proposal_tokens = content_tokens(proposal.summary)
        if tokens and proposal_tokens:
            value += 5.0 * len(tokens & proposal_tokens) / len(tokens | proposal_tokens)
        if proposal is leading:
            value += 1.0
        if proposal.status == "decided":
            value += 0.5
        return value + index * 0.001  # recency breaks ties

    return max(enumerate(candidates), key=score)[1]


def process_agent_turn(
    sim_id: str,
    round_num: int,
    agent_name: str,
    agent_role: str,
    action: str,
    detail: str = "",
    world: WorldState | None = None,
    *,
    agent_id: str | None,
    team: TeamContext,
    mentioned_ids: Iterable[str] = (),
    message_text: str = "",
) -> TurnResult:
    """Realistic processing of one agent action (see module docstring)."""
    tracker = get_tracker(sim_id)
    tracker.dynamics = DYNAMICS_REALISTIC
    mentioned_ids = list(mentioned_ids)
    result = TurnResult()
    result.log_entry = tracker.add_action(
        round_num, agent_name, agent_role, action, detail,
        agent_id=agent_id,
        mentioned=mentioned_ids or None,
    )

    if world is not None:
        applied = apply_world_changes(world, REALISTIC_ACTION_WORLD_EFFECTS.get(action, {}))
        if applied:
            result.world_changes = applied
            tracker.log_cause(round_num, "action", f"{agent_name}: {action}", "world", applied)

    influence = team.influence_of(agent_name, agent_role)

    if action == "propose_solution" and detail:
        superseded = None
        for proposal in tracker.open_proposals():
            same_author = (
                proposal.proposer_id == agent_id if agent_id and proposal.proposer_id
                else proposal.proposer == agent_name
            )
            if same_author:
                proposal.status = "superseded"
                superseded = proposal
        proposal = Proposal(
            proposer=agent_name,
            proposer_role=agent_role,
            summary=detail,
            round_proposed=round_num,
            proposer_id=agent_id,
        )
        tracker.proposals.append(proposal)
        result.new_proposal = proposal
        result.superseded = superseded
        verb = "revised their proposal" if superseded else "has proposed"
        weight_note = ""
        if influence >= 2.0:
            weight_note = f" (senior voice, influence {influence:.1f} of {team.threshold:.1f} needed)"
        elif influence <= 0.8:
            weight_note = " (junior voice — needs senior backing to pass)"
        result.system_message = f"📋 {agent_name} {verb}: \"{detail}\"{weight_note}"

    elif action in ("support_proposal", "oppose_proposal"):
        target = resolve_target_proposal(
            tracker, agent_name, f"{detail} {message_text}", mentioned_ids
        )
        if target is not None:
            stance = 1 if action == "support_proposal" else -1
            result.log_entry["target_proposal"] = next(
                index for index, item in enumerate(tracker.proposals) if item is target
            )
            result.log_entry["target_id"] = target.proposer_id
            result.log_entry["stance"] = stance
            if stance > 0:
                result.stance_flip = target.add_supporter(agent_name, agent_role, agent_id)
            else:
                result.stance_flip = target.add_opponent(agent_name, agent_role, agent_id)
            result.target_proposal = target
            if result.stance_flip:
                result.log_entry["stance_flip"] = True
            if stance < 0 and target.status == "decided":
                result.system_message = (
                    f"❌ {agent_name} is pushing back on the agreed plan \"{target.summary}\"."
                )
            elif stance < 0 and influence >= 2.0:
                result.system_message = (
                    f"❌ {agent_name} (senior authority) opposes \"{target.summary}\"."
                )
            elif result.stance_flip:
                result.system_message = (
                    f"🔄 {agent_name} changed position on \"{target.summary}\" "
                    f"({'now backs it' if stance > 0 else 'now opposes it'})."
                )

    elif action == "escalate":
        tracker.escalation_count += 1
        if tracker.escalation_count >= 2:
            result.system_message = "⬆️ Multiple team members have escalated to management. Leadership is now involved."

    elif action == "resign_threat":
        if agent_name not in tracker.resign_threats:
            tracker.resign_threats.append(agent_name)
            result.system_message = f"⚠️ {agent_name} has hinted at resignation."

    elif action == "blame":
        result.system_message = f"👉 {agent_name} is pointing fingers. Team tension is rising."

    # ── Decision: genuine backing, scaled threshold ────────────────
    has_live_decision = (
        tracker.decided_proposal is not None
        and tracker.decided_proposal.status == "decided"
    )
    if not has_live_decision:
        ranked = sorted(
            tracker.open_proposals(),
            key=lambda p: p.weighted_support_with(team.influence_by_name),
            reverse=True,
        )
        for proposal in ranked:
            support = proposal.weighted_support_with(team.influence_by_name)
            has_backers = bool(proposal.supporters) or len(team.members) <= 1
            if support >= team.threshold and has_backers:
                proposal.status = "decided"
                proposal.round_decided = round_num
                tracker.decided_proposal = proposal
                result.decided = proposal
                tracker.decision_history.append({
                    "round": round_num,
                    "summary": proposal.summary,
                    "proposer": proposal.proposer,
                    "status": "decided",
                    "support": round(support, 2),
                    "threshold": team.threshold,
                    "supporters": list(proposal.supporters),
                    "opponents": list(proposal.opponents),
                })
                result.system_message = (
                    f"✅ TEAM DECISION REACHED: \"{proposal.summary}\" "
                    f"(proposed by {proposal.proposer}, "
                    f"supported by {', '.join(proposal.supporters) or 'the proposer alone'}"
                    + (f", overruling {', '.join(proposal.opponents)}" if proposal.opponents else "")
                    + f"; weighted influence {support:.1f} of {team.total_influence:.1f})"
                )
                break

    if result.world_changes and not result.system_message:
        parts = [
            f"{key.replace('_', ' ').title()}: {'+' if value > 0 else ''}{value}%"
            for key, value in result.world_changes.items()
        ]
        result.system_message = f"📉 Impact of {agent_name}'s action: {', '.join(parts)}"

    return result


def mark_decision_failed(sim_id: str, round_num: int, reason: str) -> None:
    """A failed plan reopens the decision; the failure stays on record."""
    tracker = get_tracker(sim_id)
    proposal = tracker.decided_proposal
    if proposal is None:
        return
    proposal.status = "failed"
    tracker.decision_history.append({
        "round": round_num,
        "summary": proposal.summary,
        "proposer": proposal.proposer,
        "status": "failed",
        "reason": reason,
    })
    tracker.decided_proposal = None


def determine_outcome(
    sim_id: str,
    agents: list,
    total_rounds: int,
    current_round: int,
    world: WorldState | None = None,
) -> SimulationOutcome:
    """
    Determine the simulation outcome based on final agent states AND world state.
    """
    tracker = get_tracker(sim_id)

    active_agents = [a for a in agents if not a.has_resigned]
    resigned_count = sum(1 for a in agents if a.has_resigned)
    total_agents = len(agents)

    # Total collapse
    if not active_agents:
        return OUTCOMES["total_collapse"]

    avg_morale = sum(a.state.morale for a in active_agents) / len(active_agents)

    has_decision = tracker.decided_proposal is not None
    has_proposals = len(tracker.proposals) > 0

    if tracker.dynamics == DYNAMICS_REALISTIC:
        realistic = _realistic_outcome(
            tracker, agents, active_agents, resigned_count, total_agents,
            avg_morale, current_round, total_rounds, world,
        )
        if realistic is not None:
            return realistic

    # World state factors
    world_healthy = True
    if world:
        world_healthy = (
            world.budget_remaining > 20
            and world.customer_satisfaction > 30
            and world.company_reputation > 25
        )

    # Team fracture: >50% resigned or avg morale < 20
    if resigned_count > total_agents / 2 or avg_morale < 20:
        if resigned_count > total_agents / 2:
            description = (
                f"{resigned_count} of {total_agents} team members resigned, "
                f"leaving the active team at {int(round(avg_morale))}% morale. "
                "Recovery requires both staffing and trust repair."
            )
        else:
            description = (
                f"Active-team morale collapsed to {int(round(avg_morale))}% "
                f"while {resigned_count} of {total_agents} team members resigned. "
                "The fracture was driven primarily by morale collapse, not "
                "the number of departures."
            )
        base_outcome = OUTCOMES["team_fracture"]
        return SimulationOutcome(
            id=base_outcome.id,
            emoji=base_outcome.emoji,
            title=base_outcome.title,
            description=description,
        )

    # Stalemate: no proposals and world is deteriorating
    if not has_proposals and current_round >= total_rounds:
        return OUTCOMES["stalemate"]

    # Team triumph: high morale, no resignations, decision, healthy world
    if avg_morale > 55 and resigned_count == 0 and has_decision and world_healthy:
        return OUTCOMES["team_triumph"]

    # Negotiated settlement: decision reached, acceptable state
    if has_decision and avg_morale > 35:
        return OUTCOMES["negotiated_settlement"]

    # Pyrrhic victory: some resolution but with casualties or world damage
    if (has_decision or has_proposals) and (resigned_count > 0 or not world_healthy):
        return OUTCOMES["pyrrhic_victory"]

    # Default fallbacks
    if avg_morale > 40:
        return OUTCOMES["negotiated_settlement"]

    return OUTCOMES["stalemate"]


def _realistic_outcome(
    tracker: DecisionTracker,
    agents: list,
    active_agents: list,
    resigned_count: int,
    total_agents: int,
    avg_morale: float,
    current_round: int,
    total_rounds: int,
    world: WorldState | None,
) -> SimulationOutcome | None:
    """Outcome that accounts for what the team actually delivered and how it held together."""
    if resigned_count > total_agents / 2 or avg_morale < 20:
        return None  # fracture logic (with its precise description) is shared

    initiatives = tracker.initiatives
    delivered = [item for item in initiatives if item.status == "delivered"]
    failed = [item for item in initiatives if item.status == "failed"]
    executing = tracker.active_initiative
    on_track = (
        executing is not None
        and not executing.late
        and executing.progress >= 50
    )
    world_healthy = True
    if world:
        world_healthy = (
            world.budget_remaining > 20
            and world.customer_satisfaction > 30
            and world.company_reputation > 25
        )
    cohesion_index = None
    if tracker.relationships is not None:
        cohesion_index = tracker.relationships.cohesion(
            [agent.id for agent in active_agents if hasattr(agent, "id")]
        ).get("index")
    united = cohesion_index is None or cohesion_index >= 50
    burned_out = [
        agent for agent in active_agents
        if getattr(getattr(agent, "state", None), "stress", 0) >= 90
        or getattr(getattr(agent, "state", None), "productivity", 100) <= 30
    ]
    human_cost = resigned_count > 0 or bool(burned_out)

    def described(key: str, detail: str) -> SimulationOutcome:
        base = OUTCOMES[key]
        return SimulationOutcome(
            id=base.id, emoji=base.emoji, title=base.title,
            description=f"{base.description} {detail}".strip(),
        )

    if not initiatives:
        if not tracker.proposals and current_round >= total_rounds:
            return OUTCOMES["stalemate"]
        if tracker.proposals:
            return described(
                "stalemate",
                f"{len(tracker.proposals)} proposal(s) were tabled but none earned enough backing to become a plan.",
            )
        return None

    if (delivered or on_track) and avg_morale > 55 and not human_cost and world_healthy and united:
        plan = (delivered or [executing])[-1]
        state = "was delivered" if delivered else f"is {round(plan.progress)}% done and on schedule"
        return described("team_triumph", f"The plan \"{plan.summary}\" {state}.")

    if delivered or on_track:
        if human_cost or not world_healthy:
            costs = []
            if resigned_count:
                costs.append(f"{resigned_count} resignation(s)")
            if burned_out:
                costs.append(
                    "burnout ("
                    + ", ".join(getattr(agent, "name", "a teammate") for agent in burned_out)
                    + ")"
                )
            if not world_healthy:
                costs.append("lasting organizational damage")
            return described(
                "pyrrhic_victory",
                f"The plan moved forward, but at a price: {', '.join(costs)}.",
            )
        if not united:
            return described(
                "negotiated_settlement",
                f"Work got done, yet relationships stayed strained (cohesion {round(cohesion_index or 0)}/100).",
            )
        return described("negotiated_settlement", "The plan held, but morale never fully recovered.")

    if executing is not None:
        return described(
            "pyrrhic_victory" if human_cost or not world_healthy else "negotiated_settlement",
            f"The plan is only {round(executing.progress)}% complete"
            + (" and already late." if executing.late else "."),
        )

    if failed:
        detail = (
            f"The team's plan \"{failed[-1].summary}\" failed and no working replacement was agreed."
        )
        if avg_morale > 35:
            return described("pyrrhic_victory", detail)
        base = OUTCOMES["team_fracture"]
        return SimulationOutcome(
            id=base.id, emoji=base.emoji, title=base.title,
            description=f"{detail} Active-team morale fell to {round(avg_morale)}%.",
        )
    return None


def build_outcome_message(outcome: SimulationOutcome, world: WorldState | None = None) -> str:
    """Build the dramatic ending system message with world state summary."""
    msg = (
        f"\n{'='*50}\n"
        f"{outcome.emoji}  SIMULATION OUTCOME: {outcome.title.upper()}\n"
        f"{'='*50}\n\n"
        f"{outcome.description}\n"
    )

    if world:
        msg += (
            f"\n📊 FINAL WORLD STATE:\n"
            f"  Budget: {world.budget_remaining}% | "
            f"Customer Satisfaction: {world.customer_satisfaction}% | "
            f"Reputation: {world.company_reputation}% | "
            f"Team Capacity: {world.team_capacity}% | "
            f"Technical Debt: {world.technical_debt}%\n"
        )

    return msg


def cleanup_tracker(sim_id: str):
    """Remove the tracker when simulation is done (free memory)."""
    _decision_trackers.pop(sim_id, None)

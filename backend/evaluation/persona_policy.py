"""
Persona policy — a deterministic stand-in for the language model.

It is deliberately *context-blind*: it chooses actions from personality,
current emotional state and the agenda, and it does NOT read the
relationship or execution context the realistic engine adds to prompts.
Both engines are therefore driven by exactly the same behaviour, so any
difference in realism scores comes from the engine, not from the "model".

Its self-reported feelings mimic what real model outputs look like in
TeamDynamics transcripts (e.g. "morale -5, stress +10" for almost everyone
in week 1), which is the noise the realistic engine has to see through.
"""

from __future__ import annotations

import random
from typing import Any

PLAN_LIBRARY: dict[str, list[str]] = {
    "crunch": [
        "Run a two-week weekend crunch with mandatory overtime to hit the deadline.",
        "Everyone works late and through the weekend until the release ships ASAP.",
    ],
    "quality": [
        "Phase the fix: validate every change with tests and a sign-off review before release.",
        "Audit the root cause first, then ship only changes that pass verification checks.",
    ],
    "communication": [
        "Publish a transparent status update to every customer twice a week while we fix it.",
        "Notify the key client and stakeholders now and keep them updated with verified facts.",
    ],
    "resourcing": [
        "Hire two contractors for six weeks to absorb the extra workload.",
        "Bring in an external consultant and backfill the team with temporary staff.",
    ],
    "descoping": [
        "Cut scope to an MVP and renegotiate the deadline with the client.",
        "Postpone the non-critical features and extend the deadline by two weeks.",
    ],
    "people": [
        "Rotate on-call duty and give comp time so nobody burns out.",
        "Protect a sustainable pace: pair people up and give time off after each milestone.",
    ],
    "containment": [
        "Freeze risky changes, roll back to the last stable release and stabilize first.",
        "Contain the damage with a hotfix and isolate the failing service before anything else.",
    ],
}

OPENERS = {
    "assertive": ["Here's what we do:", "Listen.", "Bottom line:", "Decision time."],
    "tentative": ["Maybe we could", "I think, perhaps,", "Not sure, but", "What if"],
    "warm": ["Team, I hear you.", "We're in this together.", "Let's look after each other."],
    "neutral": ["Okay.", "Looking at the numbers,", "From my side,", "Practically speaking,"],
}

ECHO_OPENERS = ["I agree with that.", "I fully support this.", "I share the concern."]


def _traits(personality: dict) -> dict[str, int]:
    return {
        "empathy": personality.get("empathy", 50),
        "ambition": personality.get("ambition", 50),
        "stress_tolerance": personality.get("stressTolerance", personality.get("stress_tolerance", 50)),
        "agreeableness": personality.get("agreeableness", 50),
        "assertiveness": personality.get("assertiveness", 50),
    }


class PersonaPolicy:
    """Callable with the same keyword arguments as ``generate_agent_response``."""

    def __init__(self, seed: int, team_names: list[str]):
        self.seed = seed
        self.team_names = team_names
        self.calls = 0

    def _rng(self, agent_name: str, round_num: int) -> random.Random:
        self.calls += 1
        return random.Random(f"{self.seed}:{agent_name}:{round_num}:{self.calls}")

    def _plan(self, traits: dict, rng: random.Random) -> str:
        if traits["ambition"] > 65 and traits["assertiveness"] > 60:
            family = rng.choice(["crunch", "crunch", "containment", "resourcing"])
        elif traits["stress_tolerance"] < 40:
            family = rng.choice(["descoping", "people", "containment"])
        elif traits["empathy"] > 65:
            family = rng.choice(["people", "communication", "descoping"])
        elif traits["agreeableness"] < 35:
            family = rng.choice(["quality", "containment", "crunch"])
        else:
            family = rng.choice(list(PLAN_LIBRARY))
        return rng.choice(PLAN_LIBRARY[family])

    def _weights(self, action: str, traits: dict, state: dict, has_proposals: bool) -> float:
        t = traits
        weight = {
            "propose_solution": 0.6 + t["assertiveness"] / 40 + t["ambition"] / 60,
            "support_proposal": 0.6 + t["agreeableness"] / 30,
            "oppose_proposal": 0.4 + (100 - t["agreeableness"]) / 35 + t["assertiveness"] / 80,
            "negotiate": 0.4 + (t["agreeableness"] + t["empathy"]) / 100,
            "escalate": 0.3 + (100 - t["stress_tolerance"]) / 70,
            "rally_team": 0.4 + t["empathy"] / 40,
            "acknowledge_team": 0.4 + t["empathy"] / 45,
            "support_colleague": 0.4 + t["empathy"] / 35,
            "blame": 0.2 + (100 - t["agreeableness"]) / 60 + state.get("stress", 30) / 120,
            "express_concern": 0.5 + (100 - t["stress_tolerance"]) / 50,
            "raise_alarm": 0.5 + (100 - t["stress_tolerance"]) / 60,
            "assess_situation": 1.0,
            "report_progress": 1.2,
            "resign_threat": 0.1 + max(0, 50 - state.get("morale", 60)) / 15,
            "commit_to_stay": 0.3 + state.get("loyalty", 60) / 50,
            "reflect": 0.8,
        }.get(action, 0.5)
        if action in ("support_proposal", "oppose_proposal", "negotiate") and not has_proposals:
            return 0.0
        return max(0.0, weight)

    def _mention(self, own_name: str, rng: random.Random) -> str:
        others = [name for name in self.team_names if name != own_name]
        return rng.choice(others).split()[0] if others else ""

    async def __call__(self, **kwargs: Any) -> dict:
        agent = kwargs["agent"]
        agenda = kwargs.get("agenda") or {}
        round_num = kwargs.get("round_num", 1)
        decision_context = kwargs.get("decision_context", "") or ""
        traits = _traits(agent.get("personality", {}))
        state = agent.get("state", {})
        rng = self._rng(agent["name"], round_num)

        has_proposals = not (
            "NO PROPOSALS YET" in decision_context or "NO WORKING PLAN" in decision_context
        )
        actions = list(agenda.get("expected_actions") or ["assess_situation"])
        weights = [self._weights(action, traits, state, has_proposals) for action in actions]
        if not any(weights):
            action = "propose_solution" if "propose_solution" in actions or not has_proposals else actions[0]
        else:
            action = rng.choices(actions, weights=weights, k=1)[0]
        if action in ("support_proposal", "oppose_proposal") and not has_proposals:
            action = "propose_solution"

        detail = ""
        if action == "propose_solution":
            detail = self._plan(traits, rng)
        elif action in ("blame", "support_colleague", "negotiate"):
            name = self._mention(agent["name"], rng)
            detail = {
                "blame": f"{name} let this slip and should own it.",
                "support_colleague": f"Take some of {name}'s load this week.",
                "negotiate": f"Find a middle ground between {name} and the rest of us.",
            }[action]

        if traits["assertiveness"] > 65:
            style = "assertive"
        elif traits["assertiveness"] < 35:
            style = "tentative"
        elif traits["empathy"] > 65:
            style = "warm"
        else:
            style = "neutral"
        opener = rng.choice(OPENERS[style])
        if action == "support_proposal" and traits["agreeableness"] > 60 and rng.random() < 0.5:
            opener = rng.choice(ECHO_OPENERS)

        body = {
            "propose_solution": detail,
            "support_proposal": "That plan is workable; let's assign owners and dates.",
            "oppose_proposal": "That plan ignores our capacity and will backfire.",
            "negotiate": detail,
            "escalate": "This needs leadership attention before it gets worse.",
            "rally_team": "We can get through this if we keep pulling together.",
            "acknowledge_team": "Credit to everyone for holding the line this week.",
            "support_colleague": detail,
            "blame": detail,
            "express_concern": "I'm worried we're underestimating the risk here.",
            "raise_alarm": "Something is off in the numbers — we need to look now.",
            "assess_situation": "The real constraint is time, not ideas.",
            "report_progress": "Progress this week is real but slower than planned.",
            "resign_threat": "I'm not sure how much longer I can do this.",
            "commit_to_stay": "I'm staying and seeing this through.",
            "reflect": "We learned where our process breaks under pressure.",
        }.get(action, "Noted.")

        phase = agenda.get("phase_id", "shock")
        base = {
            "shock": {"morale": -5, "stress": 10, "loyalty": 0, "productivity": -2},
            "debate": {"morale": -2, "stress": 5, "loyalty": 0, "productivity": 0},
            "decision": {"morale": -1, "stress": 5, "loyalty": 0, "productivity": 0},
            "execution": {"morale": 0, "stress": 4, "loyalty": -1, "productivity": 1},
            "resolution": {"morale": 2, "stress": -4, "loyalty": 1, "productivity": 0},
        }.get(phase, {"morale": 0, "stress": 3, "loyalty": 0, "productivity": 0})
        noise = {key: rng.randint(-2, 2) for key in base}

        return {
            "public_message": f"{opener} {body}".strip(),
            "internal_thought": "Keeping my real priorities to myself for now.",
            "state_changes": {key: base[key] + noise[key] for key in base},
            "memory_update": f"Week {round_num}: chose to {action.replace('_', ' ')}.",
            "action": action,
            "action_detail": detail,
        }

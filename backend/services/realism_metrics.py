"""
Realism scorecard — measures whether a simulation behaves more like a real
team, not whether it talks more.

The scorecard is an *instrument*: it reads only the trace a simulation leaves
behind (messages, the decision tracker's action log, per-round metric
snapshots) and re-derives who did what to whom by itself. It does not trust
the engine's internal bookkeeping, so the legacy engine and the realistic
engine are measured with the same ruler.

Every dimension is a rate, a share or a correlation — never a count — so a
longer conversation cannot score higher just by being longer. Each dimension
reports ``sufficient: False`` (and no score) when the trace is too thin to
judge, instead of guessing.

Dimensions
----------
decision_legitimacy        decisions carried by genuine, majority-influence backing
emotional_grounding        morale changes follow what actually happened to each person
relationship_memory        relationships exist, evolve, and evolve in line with experience
reciprocity                votes reflect the history between voter and proposer
consequence_coupling       the organization moves the way the adopted plan implies,
                           and capacity tracks the people doing the work
emotional_plausibility     no implausible jumps, no pinned 0%/100% states
dialogue_novelty           new information per message, no echo openers
personality_consistency    assertive people assert, agreeable people cooperate
stance_stability           people do not flip-flop on the same proposal
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable

from data.world_state import get_role_influence
from services.organization_dynamics import classify_plan, content_tokens, plan_profile
from services.social_dynamics import resolve_mentions

SCORECARD_VERSION = 1

ECHO_OPENERS = (
    "i agree", "i share", "i echo", "i fully support", "i support",
    "i completely agree", "i totally agree", "absolutely", "great point",
    "i concur", "agreed",
)

# Weekly drift applied by ``tick_world_state`` in every simulation.
BASELINE_WEEKLY_DRIFT = {"budget_remaining": -2, "technical_debt": 1}

ASSERTIVE_ACTIONS = {"propose_solution", "oppose_proposal", "escalate", "blame"}
COOPERATIVE_ACTIONS = {
    "support_proposal", "support_colleague", "rally_team", "acknowledge_team", "negotiate",
}

DIMENSION_LABELS = {
    "decision_legitimacy": "Decision legitimacy",
    "emotional_grounding": "Emotional grounding",
    "relationship_memory": "Relationship memory",
    "reciprocity": "Reciprocity in votes",
    "consequence_coupling": "Decision → organization coupling",
    "emotional_plausibility": "Emotional plausibility",
    "dialogue_novelty": "Dialogue novelty",
    "personality_consistency": "Personality consistency",
    "stance_stability": "Stance stability",
}


# ── Small statistics helpers ─────────────────────────────────────────

def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return sum(values) / len(values) if values else None


def pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 1e-9 or syy <= 1e-9:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / math.sqrt(sxx * syy)


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and values[order[end + 1]] == values[order[position]]:
            end += 1
        rank = (position + end) / 2 + 1
        for index in order[position:end + 1]:
            ranks[index] = rank
        position = end + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    return pearson(_ranks(xs), _ranks(ys))


def _dimension(key: str, score: float | None, value: Any, detail: str, *, n: int = 0) -> dict:
    sufficient = score is not None
    return {
        "key": key,
        "label": DIMENSION_LABELS[key],
        "score": round(max(0.0, min(100.0, score)), 1) if sufficient else None,
        "value": value,
        "detail": detail,
        "samples": n,
        "sufficient": sufficient,
    }


# ── Trace reconstruction ─────────────────────────────────────────────

def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _traits(agent: Any) -> dict:
    personality = _field(agent, "personality", {}) or {}
    if hasattr(personality, "model_dump"):
        personality = personality.model_dump(by_alias=True)
    return {
        "assertiveness": personality.get("assertiveness", 50),
        "agreeableness": personality.get("agreeableness", 50),
    }


class _Trace:
    """Normalized view of a simulation trace."""

    def __init__(self, agents: list[Any], messages: list[dict], metrics_history: list[dict], tracker: dict | None):
        self.agents = [
            {
                "id": _field(agent, "id"),
                "name": _field(agent, "name", ""),
                "role": _field(agent, "role", ""),
                "traits": _traits(agent),
            }
            for agent in agents
        ]
        self.by_id = {agent["id"]: agent for agent in self.agents}
        self.display_to_id = {
            f"{agent['name']} ({agent['role']})": agent["id"] for agent in self.agents
        }
        self.messages = messages or []
        self.history = sorted(metrics_history or [], key=lambda item: item.get("round", 0))
        self.tracker = tracker or {}
        self.actions = [self._normalize(entry) for entry in self.tracker.get("action_log", [])]
        self._reconstruct_proposals()

    def _agent_id(self, entry: dict) -> str | None:
        if entry.get("agent_id") in self.by_id:
            return entry["agent_id"]
        return self.display_to_id.get(entry.get("agent", ""))

    def _normalize(self, entry: dict) -> dict:
        actor = self._agent_id(entry)
        detail = entry.get("detail", "") or ""
        mentions = resolve_mentions(detail, self.agents, exclude_id=actor) if detail else []
        return {
            "round": int(entry.get("round", 0)),
            "actor": actor,
            "action": entry.get("action", "do_nothing"),
            "detail": detail,
            "mentions": mentions,
        }

    def _reconstruct_proposals(self) -> None:
        """Rebuild proposals and infer each vote's target like a human reader would."""
        self.proposals: list[dict] = []
        self.votes: list[dict] = []
        for index, entry in enumerate(self.actions):
            if entry["action"] == "propose_solution" and entry["detail"]:
                self.proposals.append({
                    "index": index,
                    "round": entry["round"],
                    "proposer": entry["actor"],
                    "summary": entry["detail"],
                })
            elif entry["action"] in ("support_proposal", "oppose_proposal"):
                candidates = [
                    proposal for proposal in self.proposals
                    if proposal["proposer"] != entry["actor"]
                ]
                if not candidates:
                    continue
                named = [p for p in candidates if p["proposer"] in entry["mentions"]]
                if named:
                    target = named[-1]
                else:
                    tokens = content_tokens(entry["detail"])
                    target = max(
                        enumerate(candidates),
                        key=lambda item: (
                            (len(tokens & content_tokens(item[1]["summary"]))
                             / max(1, len(tokens | content_tokens(item[1]["summary"]))))
                            if tokens else 0.0,
                            item[0],
                        ),
                    )[1]
                self.votes.append({
                    "index": index,
                    "round": entry["round"],
                    "voter": entry["actor"],
                    "proposer": target["proposer"],
                    "proposal": target["index"],
                    "sign": 1 if entry["action"] == "support_proposal" else -1,
                })

    def decisions(self) -> list[dict]:
        """Adopted proposals with their backing at decision time (as recorded)."""
        decided = []
        for proposal in self.tracker.get("proposals", []):
            if proposal.get("status") in ("decided", "failed") or proposal.get("round_decided"):
                decided.append(proposal)
        if not decided and self.tracker.get("decided_proposal"):
            decided.append(self.tracker["decided_proposal"])
        decision_rounds = {}
        for message in self.messages:
            content = str(message.get("content", ""))
            if "TEAM DECISION REACHED" in content:
                match = re.search(r'TEAM DECISION REACHED: "(.+?)"', content)
                if match:
                    decision_rounds[match.group(1)] = int(message.get("round", 0))
        results = []
        for proposal in decided:
            summary = proposal.get("summary", "")
            results.append({
                "summary": summary,
                "proposer": proposal.get("proposer", ""),
                "proposer_role": proposal.get("proposer_role", ""),
                "supporters": [
                    name for name in proposal.get("supporters", []) if name != proposal.get("proposer")
                ],
                "supporter_roles": proposal.get("supporter_roles", []),
                "opponents": proposal.get("opponents", []),
                "round": proposal.get("round_decided") or decision_rounds.get(summary),
            })
        return results

    def agent_series(self) -> dict[str, list[tuple[int, dict]]]:
        series: dict[str, list[tuple[int, dict]]] = {}
        for snapshot in self.history:
            for agent_id, state in (snapshot.get("agent_states") or {}).items():
                series.setdefault(agent_id, []).append((snapshot.get("round", 0), state))
        return series

    def resignation_rounds(self) -> dict[str, int]:
        rounds = {}
        for snapshot in self.history:
            for agent_id, state in (snapshot.get("agent_states") or {}).items():
                if state.get("has_resigned") and agent_id not in rounds:
                    rounds[agent_id] = state.get("resigned_week") or snapshot.get("round", 0)
        return rounds

    def experienced_valence(self) -> dict[tuple[str, int], float]:
        """What happened TO each person each round, inferred from the transcript."""
        valence: dict[tuple[str, int], float] = {}

        def add(agent_id: str | None, round_num: int, value: float) -> None:
            if agent_id:
                valence[(agent_id, round_num)] = valence.get((agent_id, round_num), 0.0) + value

        for vote in self.votes:
            add(vote["proposer"], vote["round"], 1.0 * vote["sign"])
        for entry in self.actions:
            actor, action, round_num = entry["actor"], entry["action"], entry["round"]
            if action == "blame":
                for target in entry["mentions"][:2]:
                    add(target, round_num, -2.0)
            elif action == "support_colleague":
                for target in entry["mentions"][:1]:
                    add(target, round_num, 1.5)
            elif action in ("rally_team", "acknowledge_team"):
                for agent in self.agents:
                    if agent["id"] != actor:
                        add(agent["id"], round_num, 0.5)
        name_to_id = {agent["name"]: agent["id"] for agent in self.agents}
        name_to_id.update(self.display_to_id)
        for decision in self.decisions():
            round_num = decision["round"]
            if not round_num:
                continue
            add(name_to_id.get(decision["proposer"]), round_num, 2.0)
            for name in decision["supporters"]:
                add(name_to_id.get(name), round_num, 1.0)
            for name in decision["opponents"]:
                add(name_to_id.get(name), round_num, -1.5)
        for resigned_id, round_num in self.resignation_rounds().items():
            for agent in self.agents:
                if agent["id"] != resigned_id:
                    add(agent["id"], round_num, -1.0)
        return valence

    def pair_balance_before(self, observer: str, actor: str, before_index: int) -> float:
        """Net history of ``actor``'s behaviour toward ``observer`` before a log index."""
        balance = 0.0
        for vote in self.votes:
            if vote["index"] >= before_index:
                break
            if vote["voter"] == actor and vote["proposer"] == observer:
                balance += vote["sign"]
        for index, entry in enumerate(self.actions[:before_index]):
            if entry["actor"] != actor:
                continue
            if entry["action"] == "blame" and observer in entry["mentions"][:2]:
                balance -= 2.0
            elif entry["action"] == "support_colleague" and observer in entry["mentions"][:1]:
                balance += 1.5
        return balance


# ── Dimensions ───────────────────────────────────────────────────────

def _decision_legitimacy(trace: _Trace) -> dict:
    decisions = trace.decisions()
    if not decisions:
        return _dimension(
            "decision_legitimacy", None, None,
            "No decision was reached, so legitimacy cannot be judged.",
        )
    total_influence = sum(get_role_influence(agent["role"]) for agent in trace.agents) or 1.0
    scores = []
    phantom = 0
    for decision in decisions:
        has_backer = bool(decision["supporters"])
        if not has_backer:
            phantom += 1
        backing = get_role_influence(decision["proposer_role"]) + sum(
            get_role_influence(role) for role in decision["supporter_roles"][: len(decision["supporters"])]
        )
        share = backing / total_influence
        scores.append(0.5 * (1.0 if has_backer else 0.0) + 0.5 * min(1.0, share / 0.5))
    return _dimension(
        "decision_legitimacy",
        100 * sum(scores) / len(scores),
        {"decisions": len(decisions), "without_any_backer": phantom},
        f"{len(decisions)} decision(s); {phantom} adopted without a single colleague's backing.",
        n=len(decisions),
    )


def _emotional_grounding(trace: _Trace) -> dict:
    valence = trace.experienced_valence()
    series = trace.agent_series()
    xs: list[float] = []
    ys: list[float] = []
    for agent_id, points in series.items():
        for (prev_round, prev), (round_num, current) in zip(points, points[1:]):
            if prev.get("has_resigned") or current.get("has_resigned"):
                continue
            xs.append(valence.get((agent_id, round_num), 0.0))
            ys.append(current.get("morale", 0) - prev.get("morale", 0))
    informative = sum(1 for value in xs if value)
    r = pearson(xs, ys) if informative >= 6 else None
    if r is None:
        return _dimension(
            "emotional_grounding", None, None,
            "Too few events touching specific people to correlate with morale.",
            n=informative,
        )
    return _dimension(
        "emotional_grounding", 100 * max(0.0, r), round(r, 3),
        f"Correlation between what happened to a person that week and their morale change: r={r:.2f}.",
        n=len(xs),
    )


def _relationship_memory(trace: _Trace) -> dict:
    snapshots = [snapshot for snapshot in trace.history if snapshot.get("relationships")]
    if len(snapshots) < 2:
        return _dimension(
            "relationship_memory", 0.0,
            {"modeled": False},
            "No relationship state is recorded — every colleague is treated the same forever.",
        )
    first, last = snapshots[0]["relationships"], snapshots[-1]["relationships"]
    changes = []
    experienced: list[float] = []
    observed: list[float] = []
    end_index = len(trace.actions)
    for observer, row in last.items():
        for other, edge in row.items():
            start = first.get(observer, {}).get(other)
            if not start:
                continue
            delta = edge["alignment"] - start["alignment"]
            changes.append(abs(delta))
            experienced.append(trace.pair_balance_before(observer, other, end_index))
            observed.append(delta)
    if not changes:
        return _dimension("relationship_memory", 0.0, {"modeled": True}, "Relationships never changed.")
    mean_change = sum(changes) / len(changes)
    informative = sum(1 for value in experienced if value)
    r = pearson(experienced, observed) if informative >= 4 else None
    evolution = min(1.0, mean_change / 8.0)
    consistency = max(0.0, r) if r is not None else 0.5
    return _dimension(
        "relationship_memory",
        100 * (0.5 * evolution + 0.5 * consistency),
        {"modeled": True, "mean_alignment_change": round(mean_change, 2), "experience_r": round(r, 3) if r is not None else None},
        f"Relationships moved {mean_change:.1f} points on average"
        + (f"; change follows shared history (r={r:.2f})." if r is not None else "."),
        n=len(changes),
    )


def _reciprocity(trace: _Trace) -> dict:
    xs: list[float] = []
    ys: list[float] = []
    for vote in trace.votes:
        balance = trace.pair_balance_before(vote["voter"], vote["proposer"], vote["index"])
        if balance:
            xs.append(balance)
            ys.append(vote["sign"])
    r = pearson(xs, ys) if len(xs) >= 6 else None
    if r is None:
        return _dimension(
            "reciprocity", None, None,
            "Too few votes between people with prior history to measure reciprocity.",
            n=len(xs),
        )
    return _dimension(
        "reciprocity", 100 * max(0.0, r), round(r, 3),
        f"Votes follow the voter's history with the proposer: r={r:.2f} over {len(xs)} votes.",
        n=len(xs),
    )


def _consequence_coupling(trace: _Trace) -> dict:
    worlds = [(snapshot.get("round", 0), snapshot.get("world")) for snapshot in trace.history if snapshot.get("world")]
    if len(worlds) < 3:
        return _dimension(
            "consequence_coupling", None, None,
            "World state was not recorded per round.",
        )
    by_round = dict(worlds)
    parts: list[float] = []
    notes: list[str] = []

    agreements = []
    for decision in trace.decisions():
        decided_round = decision["round"]
        if not decided_round:
            continue
        profile = plan_profile(classify_plan(decision["summary"]))
        predicted = {
            key: value for key, value in profile["world_per_round"].items() if value
        }
        start = by_round.get(decided_round - 1) or by_round.get(decided_round)
        later_rounds = [r for r in sorted(by_round) if r > decided_round][:3]
        if not predicted or not start or not later_rounds:
            continue
        end = by_round[later_rounds[-1]]
        weeks = len(later_rounds)
        for key, value in predicted.items():
            # Remove the weekly drift every simulation has (burn rate, debt creep)
            # so a plan only gets credit for moving a lever beyond the baseline.
            drift = BASELINE_WEEKLY_DRIFT.get(key, 0) * weeks
            observed = end.get(key, 0) - start.get(key, 0) - drift
            agreements.append(1.0 if observed * value > 0 else 0.0)
    if agreements:
        plan_score = sum(agreements) / len(agreements)
        parts.append(plan_score)
        notes.append(f"{round(plan_score * 100)}% of the levers each plan pulls moved in the implied direction")

    # Does organizational capacity respond when the people doing the work change?
    # Week-over-week changes (not levels) so slow drifts and ceilings do not
    # manufacture or hide a relationship.
    series: list[tuple[float, float]] = []
    for snapshot in trace.history:
        world = snapshot.get("world")
        states = snapshot.get("agent_states") or {}
        if not world or not states:
            continue
        active = [state for state in states.values() if not state.get("has_resigned")]
        if not active:
            continue
        output = len(active) / len(states) * sum(s.get("productivity", 0) for s in active) / len(active)
        series.append((output, world.get("team_capacity", 0)))
    output_changes: list[float] = []
    capacity_changes: list[float] = []
    for (out0, cap0), (out1, cap1) in zip(series, series[1:]):
        if abs(out1 - out0) < 1.5:
            continue  # nothing changed in the people — no signal either way
        if cap0 >= 100 and cap1 >= 100 and out1 > out0:
            continue  # capacity cannot rise above its ceiling
        output_changes.append(out1 - out0)
        capacity_changes.append(cap1 - cap0)
    r = pearson(output_changes, capacity_changes) if len(output_changes) >= 4 else None
    if r is not None:
        parts.append(max(0.0, r))
        notes.append(f"capacity moves with the people doing the work (r={r:.2f} on weekly changes)")
    elif len(output_changes) >= 4:
        parts.append(0.0)
        notes.append("capacity never responds when people's output changes")

    if not parts:
        return _dimension(
            "consequence_coupling", None, None,
            "No decision with a recognizable plan and no capacity signal to evaluate.",
        )
    return _dimension(
        "consequence_coupling", 100 * sum(parts) / len(parts),
        {"plan_direction_agreement": round(sum(agreements) / len(agreements), 3) if agreements else None,
         "capacity_productivity_r": round(r, 3) if r is not None else None},
        "; ".join(notes) + ".",
        n=len(agreements) + len(output_changes),
    )


def _emotional_plausibility(trace: _Trace) -> dict:
    jumps = 0
    steps = 0
    pinned = 0
    observations = 0
    for points in trace.agent_series().values():
        for (_r0, prev), (_r1, current) in zip(points, points[1:]):
            if prev.get("has_resigned"):
                continue
            steps += 1
            if (
                abs(current.get("morale", 0) - prev.get("morale", 0)) > 20
                or abs(current.get("stress", 0) - prev.get("stress", 0)) > 20
            ):
                jumps += 1
        for _round, state in points:
            if state.get("has_resigned"):
                continue
            observations += 1
            if state.get("stress", 0) >= 98 or state.get("morale", 100) <= 2:
                pinned += 1
    if steps < 3:
        return _dimension("emotional_plausibility", None, None, "Not enough rounds recorded.")
    jump_rate = jumps / steps
    pinned_rate = pinned / max(1, observations)
    return _dimension(
        "emotional_plausibility",
        100 * (1 - jump_rate) * (1 - pinned_rate),
        {"jump_rate": round(jump_rate, 3), "pinned_rate": round(pinned_rate, 3)},
        f"{round(jump_rate * 100)}% of weekly changes exceed 20 points; "
        f"{round(pinned_rate * 100)}% of observations sit at an extreme (stress ≥98 or morale ≤2).",
        n=steps,
    )


def _dialogue_novelty(trace: _Trace) -> dict:
    public = [m for m in trace.messages if m.get("type") == "public" and m.get("content")]
    if len(public) < 3:
        return _dimension("dialogue_novelty", None, None, "Too few public messages.")
    novelty_values = []
    echoes = 0
    window: list[set[str]] = []
    for message in public:
        text = str(message.get("content", ""))
        tokens = content_tokens(text)
        if text.strip().lower().startswith(ECHO_OPENERS):
            echoes += 1
        if tokens:
            seen = set().union(*window) if window else set()
            novelty_values.append(len(tokens - seen) / len(tokens))
        window.append(tokens)
        window = window[-6:]
    novelty = sum(novelty_values) / len(novelty_values) if novelty_values else 0.0
    echo_rate = echoes / len(public)
    return _dimension(
        "dialogue_novelty",
        100 * novelty * (1 - echo_rate),
        {"novelty": round(novelty, 3), "echo_rate": round(echo_rate, 3)},
        f"{round(novelty * 100)}% of each message's content words are new to the recent conversation; "
        f"{round(echo_rate * 100)}% of messages open by echoing someone.",
        n=len(public),
    )


def _personality_consistency(trace: _Trace) -> dict:
    per_agent: dict[str, list[str]] = {}
    for entry in trace.actions:
        if entry["actor"]:
            per_agent.setdefault(entry["actor"], []).append(entry["action"])
    eligible = [agent for agent in trace.agents if len(per_agent.get(agent["id"], [])) >= 3]
    if len(eligible) < 3:
        return _dimension(
            "personality_consistency", None, None,
            "Needs at least three agents with three or more actions each.",
        )
    assertiveness = [agent["traits"]["assertiveness"] for agent in eligible]
    agreeableness = [agent["traits"]["agreeableness"] for agent in eligible]
    assertive_share = [
        sum(1 for a in per_agent[agent["id"]] if a in ASSERTIVE_ACTIONS) / len(per_agent[agent["id"]])
        for agent in eligible
    ]
    cooperative_share = [
        sum(1 for a in per_agent[agent["id"]] if a in COOPERATIVE_ACTIONS) / len(per_agent[agent["id"]])
        for agent in eligible
    ]
    correlations = [
        value for value in (
            spearman(assertiveness, assertive_share),
            spearman(agreeableness, cooperative_share),
        ) if value is not None
    ]
    if not correlations:
        return _dimension("personality_consistency", None, None, "No trait variance across agents.")
    average = sum(max(0.0, value) for value in correlations) / len(correlations)
    return _dimension(
        "personality_consistency", 100 * average, round(average, 3),
        f"Rank agreement between personality traits and how often agents assert or cooperate: {average:.2f}.",
        n=len(eligible),
    )


def _stance_stability(trace: _Trace) -> dict:
    sequences: dict[tuple[str, int], list[int]] = {}
    for vote in trace.votes:
        sequences.setdefault((vote["voter"], vote["proposal"]), []).append(vote["sign"])
    repeats = sum(len(signs) - 1 for signs in sequences.values() if len(signs) > 1)
    if repeats < 3:
        return _dimension(
            "stance_stability", None, None,
            "Too few repeated votes on the same proposal to judge flip-flopping.",
            n=repeats,
        )
    flips = sum(
        sum(1 for a, b in zip(signs, signs[1:]) if a != b)
        for signs in sequences.values()
    )
    flip_rate = flips / repeats
    return _dimension(
        "stance_stability", 100 * (1 - min(1.0, flip_rate * 2)), round(flip_rate, 3),
        f"{round(flip_rate * 100)}% of repeated votes reverse the person's earlier stance.",
        n=repeats,
    )


def _grade(score: float | None) -> str:
    if score is None:
        return "n/a"
    for threshold, grade in ((80, "A"), (65, "B"), (50, "C"), (35, "D")):
        if score >= threshold:
            return grade
    return "E"


def compute_realism_scorecard(
    *,
    agents: list[Any],
    messages: list[dict],
    metrics_history: list[dict],
    tracker: dict | None,
) -> dict:
    """Score a simulation trace on behavioral and organizational realism."""
    trace = _Trace(agents, messages, metrics_history, tracker)
    dimensions = [
        _decision_legitimacy(trace),
        _emotional_grounding(trace),
        _relationship_memory(trace),
        _reciprocity(trace),
        _consequence_coupling(trace),
        _emotional_plausibility(trace),
        _dialogue_novelty(trace),
        _personality_consistency(trace),
        _stance_stability(trace),
    ]
    scored = [dimension["score"] for dimension in dimensions if dimension["sufficient"]]
    overall = round(sum(scored) / len(scored), 1) if scored else None
    public = [m for m in messages if m.get("type") == "public"]
    words = [len(str(m.get("content", "")).split()) for m in public]
    return {
        "version": SCORECARD_VERSION,
        "overall": overall,
        "grade": _grade(overall),
        "coverage": round(len(scored) / len(dimensions), 2),
        "dimensions": dimensions,
        "length_controls": {
            "public_messages": len(public),
            "avg_words_per_message": round(sum(words) / len(words), 1) if words else 0,
            "note": (
                "All dimensions are rates, shares or correlations; repeating or padding "
                "the conversation does not raise the score."
            ),
        },
    }

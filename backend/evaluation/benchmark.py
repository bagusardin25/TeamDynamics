"""
Realism A/B benchmark: legacy engine vs realistic engine.

Both arms run the *same* scenarios, teams, random seeds and the same
context-blind persona policy. Only the engine differs, so score differences
are attributable to the engine.

Usage (from backend/):
    python -m evaluation.benchmark                # default matrix, markdown table
    python -m evaluation.benchmark --seeds 10 --weeks 12 --json out.json

What it can and cannot tell you: engine-level realism (legitimate decisions,
emotions grounded in events, evolving relationships, organizational
consequences, plausibility) is measured directly. Behaviour-level realism of
a real language model (reciprocity, dialogue novelty, stance stability) needs
live runs — score those with GET /api/simulation/{id}/realism.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
from collections import Counter
from copy import deepcopy

from data.presets import PRESET_AGENTS
from evaluation.harness import run_offline_simulation
from evaluation.persona_policy import PersonaPolicy
from models.schemas import CreateSimulationRequest
from services.realism_metrics import DIMENSION_LABELS, compute_realism_scorecard

EXEC_TEAM = [
    {"id": "exec-ceo", "name": "Maya Pratama", "role": "CEO", "type": "Driver",
     "personality": {"empathy": 45, "ambition": 85, "stressTolerance": 60, "agreeableness": 40, "assertiveness": 85}},
    {"id": "exec-cto", "name": "Arif Nugroho", "role": "CTO", "type": "Analyst",
     "personality": {"empathy": 40, "ambition": 75, "stressTolerance": 65, "agreeableness": 45, "assertiveness": 70}},
    {"id": "exec-coo", "name": "Nadia Putri", "role": "COO", "type": "Operator",
     "personality": {"empathy": 55, "ambition": 70, "stressTolerance": 55, "agreeableness": 55, "assertiveness": 75}},
    {"id": "exec-eng", "name": "Raka Wijaya", "role": "Head of Engineering", "type": "Pragmatist",
     "personality": {"empathy": 50, "ambition": 50, "stressTolerance": 40, "agreeableness": 60, "assertiveness": 45}},
    {"id": "exec-cs", "name": "Dimas Kurniawan", "role": "Head of Customer Success", "type": "Empath",
     "personality": {"empathy": 85, "ambition": 45, "stressTolerance": 45, "agreeableness": 80, "assertiveness": 35}},
    {"id": "exec-fin", "name": "Laras Ayuningtyas", "role": "Finance Director", "type": "Guardian",
     "personality": {"empathy": 40, "ambition": 55, "stressTolerance": 70, "agreeableness": 50, "assertiveness": 55}},
    {"id": "exec-swe", "name": "Bima Santoso", "role": "Software Engineer", "type": "Skeptic",
     "personality": {"empathy": 35, "ambition": 40, "stressTolerance": 30, "agreeableness": 25, "assertiveness": 60}},
]

TEAMS = {
    "presets-4": [deepcopy(agent) for agent in PRESET_AGENTS[:4]],
    "exec-7": EXEC_TEAM,
}
SCENARIOS = ["rnd1", "rnd2", "rnd3", "rnd4"]
ARMS = ["legacy", "realistic"]


def _request(team: list[dict], scenario: str, weeks: int) -> CreateSimulationRequest:
    return CreateSimulationRequest.model_validate({
        "company": {"name": "Benchmark Co", "culture": "A product company under delivery pressure."},
        "agents": deepcopy(team),
        "crisis": {"scenario": scenario},
        "params": {"duration_weeks": weeks, "pacing": "fast"},
    })


def _diagnostics(trace) -> dict:
    tracker = trace.tracker or {}
    proposals = tracker.get("proposals", [])
    decided = [p for p in proposals if p.get("status") in ("decided", "failed")]
    if not decided and tracker.get("decided_proposal"):
        decided = [tracker["decided_proposal"]]
    phantom = sum(
        1 for p in decided
        if not [name for name in p.get("supporters", []) if name != p.get("proposer")]
    )
    active = [agent for agent in trace.agents if not agent.has_resigned]
    initiatives = tracker.get("initiatives", [])
    public = [m for m in trace.messages if m.get("type") == "public"]
    return {
        "decisions": len(decided),
        "phantom_decisions": phantom,
        "resignations": sum(1 for agent in trace.agents if agent.has_resigned),
        "final_avg_stress": round(statistics.mean(a.state.stress for a in active), 1) if active else None,
        "final_avg_morale": round(statistics.mean(a.state.morale for a in active), 1) if active else None,
        "plans_delivered": sum(1 for item in initiatives if item.get("status") == "delivered"),
        "plans_failed": sum(1 for item in initiatives if item.get("status") == "failed"),
        "outcome": (trace.outcome or {}).get("title", "—"),
        "public_messages": len(public),
        "avg_words": round(statistics.mean(len(str(m.get("content", "")).split()) for m in public), 1) if public else 0,
        "final_world": trace.world,
    }


async def run_matrix(seeds: int, weeks: int, teams: list[str], scenarios: list[str]) -> list[dict]:
    rows = []
    for team_name in teams:
        team = TEAMS[team_name]
        for scenario in scenarios:
            for seed in range(1, seeds + 1):
                for arm in ARMS:
                    policy = PersonaPolicy(seed=seed, team_names=[agent["name"] for agent in team])
                    trace = await run_offline_simulation(
                        _request(team, scenario, weeks), dynamics=arm, policy=policy, seed=seed,
                    )
                    scorecard = compute_realism_scorecard(
                        agents=trace.agents,
                        messages=trace.messages,
                        metrics_history=trace.metrics_history,
                        tracker=trace.tracker,
                    )
                    rows.append({
                        "team": team_name,
                        "scenario": scenario,
                        "seed": seed,
                        "arm": arm,
                        "scorecard": scorecard,
                        "diagnostics": _diagnostics(trace),
                    })
    return rows


def summarize(rows: list[dict]) -> dict:
    summary: dict = {}
    for arm in ARMS:
        arm_rows = [row for row in rows if row["arm"] == arm]
        dims = {}
        for key in DIMENSION_LABELS:
            values = [
                dimension["score"]
                for row in arm_rows
                for dimension in row["scorecard"]["dimensions"]
                if dimension["key"] == key and dimension["sufficient"]
            ]
            dims[key] = {
                "mean": round(statistics.mean(values), 1) if values else None,
                "runs": len(values),
            }
        overall = [row["scorecard"]["overall"] for row in arm_rows if row["scorecard"]["overall"] is not None]
        diag = [row["diagnostics"] for row in arm_rows]

        def mean_of(key: str):
            values = [d[key] for d in diag if d[key] is not None]
            return round(statistics.mean(values), 2) if values else None

        summary[arm] = {
            "runs": len(arm_rows),
            "overall_mean": round(statistics.mean(overall), 1) if overall else None,
            "overall_stdev": round(statistics.stdev(overall), 1) if len(overall) > 1 else 0.0,
            "dimensions": dims,
            "runs_with_phantom_decision": sum(1 for d in diag if d["phantom_decisions"]),
            "runs_with_decision": sum(1 for d in diag if d["decisions"]),
            "mean_resignations": mean_of("resignations"),
            "mean_final_stress": mean_of("final_avg_stress"),
            "mean_final_morale": mean_of("final_avg_morale"),
            "plans_delivered": sum(d["plans_delivered"] for d in diag),
            "plans_failed": sum(d["plans_failed"] for d in diag),
            "mean_public_messages": mean_of("public_messages"),
            "mean_words_per_message": mean_of("avg_words"),
            "outcomes": dict(Counter(d["outcome"] for d in diag)),
        }
    paired = {}
    for key in ["overall"] + list(DIMENSION_LABELS):
        diffs = []
        by_case = {}
        for row in rows:
            case = (row["team"], row["scenario"], row["seed"])
            if key == "overall":
                value = row["scorecard"]["overall"]
            else:
                value = next(
                    (d["score"] for d in row["scorecard"]["dimensions"] if d["key"] == key and d["sufficient"]),
                    None,
                )
            by_case.setdefault(case, {})[row["arm"]] = value
        for values in by_case.values():
            if values.get("legacy") is not None and values.get("realistic") is not None:
                diffs.append(values["realistic"] - values["legacy"])
        paired[key] = {
            "pairs": len(diffs),
            "mean_delta": round(statistics.mean(diffs), 1) if diffs else None,
            "realistic_better_share": round(sum(1 for d in diffs if d > 0) / len(diffs), 2) if diffs else None,
        }
    summary["paired"] = paired
    return summary


def to_markdown(summary: dict) -> str:
    legacy, realistic, paired = summary["legacy"], summary["realistic"], summary["paired"]

    def fmt(value):
        return "—" if value is None else f"{value}"

    lines = [
        "| Dimension | Legacy | Realistic | Paired Δ | Realistic better in |",
        "|---|---:|---:|---:|---:|",
        f"| **Overall realism** | {fmt(legacy['overall_mean'])} | {fmt(realistic['overall_mean'])} | "
        f"{fmt(paired['overall']['mean_delta'])} | {fmt(paired['overall']['realistic_better_share'])} |",
    ]
    for key, label in DIMENSION_LABELS.items():
        lines.append(
            f"| {label} | {fmt(legacy['dimensions'][key]['mean'])} | {fmt(realistic['dimensions'][key]['mean'])} | "
            f"{fmt(paired[key]['mean_delta'])} | {fmt(paired[key]['realistic_better_share'])} |"
        )
    lines += [
        "",
        "| Diagnostic | Legacy | Realistic |",
        "|---|---:|---:|",
        f"| Runs | {legacy['runs']} | {realistic['runs']} |",
        f"| Runs with a decision | {legacy['runs_with_decision']} | {realistic['runs_with_decision']} |",
        f"| Runs with a phantom decision (no colleague backing) | {legacy['runs_with_phantom_decision']} | {realistic['runs_with_phantom_decision']} |",
        f"| Plans delivered / failed | — | {realistic['plans_delivered']} / {realistic['plans_failed']} |",
        f"| Mean resignations per run | {fmt(legacy['mean_resignations'])} | {fmt(realistic['mean_resignations'])} |",
        f"| Mean final stress / morale | {fmt(legacy['mean_final_stress'])} / {fmt(legacy['mean_final_morale'])} | "
        f"{fmt(realistic['mean_final_stress'])} / {fmt(realistic['mean_final_morale'])} |",
        f"| Mean public messages per run | {fmt(legacy['mean_public_messages'])} | {fmt(realistic['mean_public_messages'])} |",
        f"| Mean words per message | {fmt(legacy['mean_words_per_message'])} | {fmt(realistic['mean_words_per_message'])} |",
        f"| Outcomes | {legacy['outcomes']} | {realistic['outcomes']} |",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--weeks", type=int, default=10)
    parser.add_argument("--teams", nargs="*", default=list(TEAMS))
    parser.add_argument("--scenarios", nargs="*", default=SCENARIOS)
    parser.add_argument("--json", dest="json_path", default=None)
    args = parser.parse_args()

    logging.disable(logging.WARNING)
    rows = asyncio.run(run_matrix(args.seeds, args.weeks, args.teams, args.scenarios))
    summary = summarize(rows)
    print(to_markdown(summary))
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump({"summary": summary, "rows": rows}, handle, indent=2, default=str)


if __name__ == "__main__":
    main()

"""
Live A/B: the same scenario run by the real language model under the legacy
and the realistic engine.

Unlike ``evaluation.benchmark`` (a context-blind stand-in policy), this calls
the configured provider through ``generate_agent_response``, so it also tests
whether the model *uses* the relationship and execution context it is given.

Each invocation runs ONE configuration and writes one JSON file, so several
configurations can run in parallel processes with independent spend caps:

    python -m evaluation.live_ab run --team presets-4 --scenario rnd1 --seed 1 \
        --arm realistic --weeks 8 --budget 0.03 --out results/presets-rnd1-1-realistic.json
    python -m evaluation.live_ab summarize results/

Spend is capped per process with the existing LLM budget tracker; a run that
hits its cap stops instead of silently filling the transcript with fallbacks.
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import logging
import os
import sys
import time

from evaluation.benchmark import TEAMS, _diagnostics, _request, summarize, to_markdown
from evaluation.harness import run_offline_simulation
from services import llm_service
from services.llm_budget import budget_tracker
from services.realism_metrics import compute_realism_scorecard

FALLBACK_MARKERS = ("stays silent, looking stressed", "pauses, gathering thoughts")


class BudgetStop(RuntimeError):
    pass


def true_cost_usd() -> float:
    """Spend so far in this process, priced by model family (see resolve_pricing)."""
    return budget_tracker._get_today().estimated_cost_usd


class LiveModel:
    """Calls the real model; retries a fallback once and records failures."""

    def __init__(self, cap: float) -> None:
        self.cap = cap
        self.calls = 0
        self.fallbacks = 0
        self.retries = 0
        self.context_calls = 0

    async def __call__(self, **kwargs):
        if kwargs.get("relationship_context") or kwargs.get("organization_context"):
            self.context_calls += 1
        for attempt in range(2):
            if true_cost_usd() >= self.cap:
                raise BudgetStop(f"per-run spend cap ${self.cap} reached")
            self.calls += 1
            result = await llm_service.generate_agent_response(**kwargs)
            text = str(result.get("public_message", ""))
            if not any(marker in text for marker in FALLBACK_MARKERS):
                return result
            if attempt == 0:
                self.retries += 1
        self.fallbacks += 1
        return result


async def run_one(team: str, scenario: str, seed: int, arm: str, weeks: int, cap: float) -> dict:
    model = LiveModel(cap)
    started = time.monotonic()
    trace = await run_offline_simulation(
        _request(TEAMS[team], scenario, weeks), dynamics=arm, policy=model, seed=seed,
    )
    usage = budget_tracker._get_today()
    scorecard = compute_realism_scorecard(
        agents=trace.agents,
        messages=trace.messages,
        metrics_history=trace.metrics_history,
        tracker=trace.tracker,
    )
    return {
        "team": team,
        "scenario": scenario,
        "seed": seed,
        "arm": arm,
        "weeks": weeks,
        "scorecard": scorecard,
        "diagnostics": _diagnostics(trace),
        "live": {
            "model_calls": model.calls,
            "context_calls": model.context_calls,
            "fallbacks": model.fallbacks,
            "retries": model.retries,
            "tokens_in": usage.total_tokens_in,
            "tokens_out": usage.total_tokens_out,
            "estimated_cost_usd": round(true_cost_usd(), 5),
            "seconds": round(time.monotonic() - started, 1),
        },
        "trace": {
            "agents": [agent.model_dump(by_alias=True) for agent in trace.agents],
            "messages": trace.messages,
            "metrics_history": trace.metrics_history,
            "tracker": trace.tracker,
        },
    }


def _summarize(directory: str) -> None:
    rows = []
    for path in sorted(glob.glob(os.path.join(directory, "*.json"))):
        with open(path, encoding="utf-8") as handle:
            rows.append(json.load(handle))
    complete = {}
    for row in rows:
        complete.setdefault((row["team"], row["scenario"], row["seed"]), {})[row["arm"]] = row
    paired = [row for pair in complete.values() if len(pair) == 2 for row in pair.values()]
    print(f"{len(paired) // 2} complete pairs ({len(rows)} runs found)\n")
    print(to_markdown(summarize(paired)))
    print("\n| Live cost | Legacy | Realistic |\n|---|---:|---:|")
    for key in ("model_calls", "fallbacks", "tokens_in", "tokens_out", "estimated_cost_usd"):
        values = {
            arm: sum(row["live"][key] for row in paired if row["arm"] == arm)
            for arm in ("legacy", "realistic")
        }
        print(f"| {key} | {round(values['legacy'], 4)} | {round(values['realistic'], 4)} |")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--team", choices=list(TEAMS), required=True)
    run.add_argument("--scenario", required=True)
    run.add_argument("--seed", type=int, default=1)
    run.add_argument("--arm", choices=["legacy", "realistic"], required=True)
    run.add_argument("--weeks", type=int, default=8)
    run.add_argument("--budget", type=float, required=True, help="USD spend cap for this run")
    run.add_argument("--out", required=True)
    summary = sub.add_parser("summarize")
    summary.add_argument("directory")
    args = parser.parse_args()

    if args.command == "summarize":
        _summarize(args.directory)
        return

    logging.basicConfig(level=logging.WARNING)
    # Enforce the per-run cap before each call (LiveModel) instead of letting the
    # tracker raise mid-call, which the service would turn into a silent fallback.
    budget_tracker.daily_cap = 1000.0
    try:
        result = asyncio.run(run_one(args.team, args.scenario, args.seed, args.arm, args.weeks, args.budget))
    except BudgetStop as error:
        print(f"STOPPED: {error} (spent ${true_cost_usd():.4f})", file=sys.stderr)
        sys.exit(2)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1, default=str)
    live = result["live"]
    print(
        f"{args.team} {args.scenario} seed={args.seed} {args.arm}: "
        f"realism={result['scorecard']['overall']} calls={live['model_calls']} "
        f"fallbacks={live['fallbacks']} cost=${live['estimated_cost_usd']} in {live['seconds']}s"
    )


if __name__ == "__main__":
    main()

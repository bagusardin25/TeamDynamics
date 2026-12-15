from __future__ import annotations

import pytest

from services.llm_budget import (
    COST_PER_1K_TOKENS,
    BudgetExceededError,
    LLMBudgetTracker,
    _estimate_cost,
    resolve_pricing,
)


@pytest.mark.parametrize(
    ("reported", "family"),
    [
        ("gpt-4o-mini", "gpt-4o-mini"),
        ("gpt-4o-mini-2024-07-18", "gpt-4o-mini"),
        ("gpt-4o-2024-08-06", "gpt-4o"),
        ("GPT-4o-mini-2024-07-18", "gpt-4o-mini"),
        ("gemini-2.0-flash-001", "gemini-2.0-flash"),
        ("gpt-5.6-sol", "gpt-5.6-sol"),
        ("gpt-5.6-2026-01-01", "gpt-5.6"),
    ],
)
def test_versioned_model_names_are_priced_by_family(reported, family):
    assert resolve_pricing(reported) == COST_PER_1K_TOKENS[family]


@pytest.mark.parametrize(
    "reported",
    ["openai/gpt-4o-mini", "openrouter/free", "claude-unknown", "gpt-4oz", "", None],
)
def test_unknown_or_routed_models_keep_the_conservative_default(reported):
    assert resolve_pricing(reported) == COST_PER_1K_TOKENS["default"]


def test_dated_gpt_4o_mini_call_costs_what_openai_charges():
    # One real TeamDynamics agent turn: 1,702 prompt + 154 completion tokens.
    assert _estimate_cost("gpt-4o-mini-2024-07-18", 1702, 154) == pytest.approx(0.000348, abs=1e-6)


def test_daily_cap_trips_at_the_configured_real_spend(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "0.01")
    tracker = LLMBudgetTracker()
    # ~$0.00035 per call at real prices: 28 calls stay under a 1-cent cap.
    for _ in range(28):
        tracker.check_budget()
        tracker.log_usage("openai", "gpt-4o-mini-2024-07-18", 1702, 154)
    tracker.check_budget()
    for _ in range(2):
        tracker.log_usage("openai", "gpt-4o-mini-2024-07-18", 1702, 154)
    with pytest.raises(BudgetExceededError):
        tracker.check_budget()

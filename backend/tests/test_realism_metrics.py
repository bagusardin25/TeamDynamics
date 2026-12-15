from __future__ import annotations

import asyncio
from copy import deepcopy

from evaluation.benchmark import run_matrix, summarize
from services.realism_metrics import compute_realism_scorecard, pearson, spearman


AGENTS = [
    {"id": "ceo", "name": "Maya", "role": "CEO", "personality": {"assertiveness": 90, "agreeableness": 20}},
    {"id": "eng", "name": "Raka", "role": "Engineer", "personality": {"assertiveness": 50, "agreeableness": 50}},
    {"id": "jr", "name": "Sam", "role": "Junior Dev", "personality": {"assertiveness": 20, "agreeableness": 90}},
]


def _dimension(scorecard, key):
    return next(d for d in scorecard["dimensions"] if d["key"] == key)


def _score(**kwargs):
    base = {"agents": AGENTS, "messages": [], "metrics_history": [], "tracker": {}}
    base.update(kwargs)
    return compute_realism_scorecard(**base)


def test_statistics_helpers():
    assert round(pearson([1, 2, 3, 4], [2, 4, 6, 8]), 6) == 1.0
    assert pearson([1, 1, 1], [1, 2, 3]) is None
    assert round(spearman([1, 2, 3, 4], [10, 20, 30, 1000]), 6) == 1.0


def test_a_decision_nobody_backed_scores_lower_than_a_backed_one():
    phantom = {"decided_proposal": {
        "proposer": "Maya (CEO)", "proposer_role": "CEO", "summary": "24h deadline",
        "supporters": [], "supporter_roles": [], "opponents": [],
    }}
    backed = {"proposals": [{
        "proposer": "Maya (CEO)", "proposer_role": "CEO", "summary": "24h deadline",
        "supporters": ["Raka (Engineer)"], "supporter_roles": ["Engineer"], "opponents": [],
        "status": "decided", "round_decided": 2,
    }]}
    low = _dimension(_score(tracker=phantom), "decision_legitimacy")
    high = _dimension(_score(tracker=backed), "decision_legitimacy")
    assert low["value"]["without_any_backer"] == 1
    assert high["score"] > low["score"]


def _messages(texts):
    return [
        {"type": "public", "content": text, "round": index // 3 + 1}
        for index, text in enumerate(texts)
    ]


VARIED = [
    "Freeze writes and restore the snapshot in isolation.",
    "Checksum validation must block the cutover until mismatches are explained.",
    "Customers need a factual notice within the hour about data-loss scope.",
    "Budget allows two contractors for replication tooling next week.",
    "Raka owns the runbook; Sam pairs on row-count verification.",
    "The board meeting wants evidence, not promises, by Friday.",
]


def test_dialogue_novelty_cannot_be_inflated_by_repeating_or_padding_the_conversation():
    original = _dimension(_score(messages=_messages(VARIED)), "dialogue_novelty")["score"]
    repeated = _dimension(_score(messages=_messages(VARIED * 3)), "dialogue_novelty")["score"]
    padded = _dimension(
        _score(messages=_messages([text + " " + VARIED[0] for text in VARIED])),
        "dialogue_novelty",
    )["score"]
    assert repeated < original
    assert padded <= original


def test_echo_openers_are_penalized():
    echo = ["I agree, " + text for text in VARIED]
    assert (
        _dimension(_score(messages=_messages(echo)), "dialogue_novelty")["score"]
        < _dimension(_score(messages=_messages(VARIED)), "dialogue_novelty")["score"]
    )


def test_missing_relationship_state_scores_zero_and_thin_traces_are_insufficient():
    scorecard = _score()
    assert _dimension(scorecard, "relationship_memory")["score"] == 0.0
    for key in ("emotional_grounding", "reciprocity", "stance_stability", "dialogue_novelty"):
        assert _dimension(scorecard, key)["sufficient"] is False


def test_pinned_extremes_and_jumps_reduce_plausibility():
    def history(values):
        return [
            {"round": index, "agent_states": {"ceo": {"morale": morale, "stress": stress}}}
            for index, (morale, stress) in enumerate(values)
        ]

    calm = history([(60, 40), (58, 45), (57, 48), (59, 46)])
    wild = history([(60, 40), (20, 99), (75, 99), (2, 100)])
    assert (
        _dimension(_score(metrics_history=wild), "emotional_plausibility")["score"]
        < _dimension(_score(metrics_history=calm), "emotional_plausibility")["score"]
    )


def test_realistic_engine_outscores_legacy_on_identical_inputs():
    rows = asyncio.run(run_matrix(seeds=1, weeks=8, teams=["presets-4", "exec-7"], scenarios=["rnd1", "rnd4"]))
    summary = summarize(rows)
    assert summary["realistic"]["overall_mean"] > summary["legacy"]["overall_mean"] + 10
    assert summary["realistic"]["runs_with_phantom_decision"] == 0
    for key in ("emotional_grounding", "relationship_memory"):
        assert summary["realistic"]["dimensions"][key]["mean"] > summary["legacy"]["dimensions"][key]["mean"]
    # Same behaviour policy → same amount of talk: the gain is not from length.
    assert summary["realistic"]["mean_public_messages"] == summary["legacy"]["mean_public_messages"]

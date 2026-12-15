from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.decision_engine import (
    DecisionTracker,
    TeamContext,
    cleanup_tracker,
    get_tracker,
    mark_decision_failed,
    process_agent_action,
    process_agent_turn,
)


def _member(agent_id, name, role):
    return SimpleNamespace(id=agent_id, name=name, role=role, has_resigned=False)


EXECS = [
    _member("ceo", "Maya", "CEO"),
    _member("cto", "Arif", "CTO"),
    _member("coo", "Nadia", "COO"),
    _member("eng", "Raka", "Head of Engineering"),
    _member("cs", "Dimas", "Head of Customer Success"),
    _member("fin", "Laras", "Finance Director"),
    _member("swe", "Bima", "Software Engineer"),
]


@pytest.fixture
def sim_id():
    sim = "decision-realism"
    cleanup_tracker(sim)
    yield sim
    cleanup_tracker(sim)


def _turn(sim, agent, action, detail="", team=None, mentioned=(), message=""):
    return process_agent_turn(
        sim, 1, f"{agent.name} ({agent.role})", agent.role, action, detail,
        agent_id=agent.id, team=team or TeamContext.build(EXECS),
        mentioned_ids=list(mentioned), message_text=message,
    )


def test_a_ceo_alone_cannot_create_a_team_decision(sim_id):
    result = _turn(sim_id, EXECS[0], "propose_solution", "Set a 24-hour deadline for the assessment.")
    assert result.decided is None
    assert get_tracker(sim_id).decided_proposal is None


def test_legacy_path_still_reproduces_the_phantom_decision_bug():
    sim = "legacy-phantom"
    cleanup_tracker(sim)
    try:
        process_agent_action(sim, 1, "Maya (CEO)", "CEO", "propose_solution", "Set a 24-hour deadline.")
        tracker = get_tracker(sim)
        assert tracker.decided_proposal is not None
        assert tracker.decided_proposal.supporters == []
    finally:
        cleanup_tracker(sim)


def test_threshold_scales_with_team_size_and_needs_a_coalition(sim_id):
    team = TeamContext.build(EXECS)
    assert team.threshold == pytest.approx(0.5 * team.total_influence, rel=1e-3)

    _turn(sim_id, EXECS[0], "propose_solution", "Freeze changes and restore from backup.", team)
    _turn(sim_id, EXECS[1], "support_proposal", "Backing the restore.", team)
    assert get_tracker(sim_id).decided_proposal is None  # CEO + CTO is not yet a majority

    # Three of seven, but together they hold a majority of the team's influence.
    result = _turn(sim_id, EXECS[2], "support_proposal", "Restore first.", team)
    assert result.decided is not None
    assert "TEAM DECISION REACHED" in result.system_message
    assert result.decided.supporter_ids == ["cto", "coo"]


def test_junior_majority_without_senior_weight_does_not_pass(sim_id):
    team = TeamContext.build(EXECS)
    _turn(sim_id, EXECS[6], "propose_solution", "Cut scope to an MVP.", team)
    for member in (EXECS[4], EXECS[3]):
        _turn(sim_id, member, "support_proposal", "MVP.", team)
    # Engineer + two heads = 5.0 of 16.5 influence — vocal, but not a mandate.
    assert get_tracker(sim_id).decided_proposal is None


def test_small_teams_decide_with_one_real_backer(sim_id):
    team_members = [_member("lead", "Alex", "Tech Lead"), _member("jr", "Sam", "Junior Dev")]
    team = TeamContext.build(team_members)
    _turn(sim_id, team_members[0], "propose_solution", "Roll back the release.", team)
    assert get_tracker(sim_id).decided_proposal is None
    result = _turn(sim_id, team_members[1], "support_proposal", "Rollback is safest.", team)
    assert result.decided is not None


def test_votes_target_the_proposal_the_agent_names_not_the_leader(sim_id):
    team = TeamContext.build(EXECS)
    _turn(sim_id, EXECS[0], "propose_solution", "Mandatory weekend crunch to hit the deadline.", team)
    _turn(sim_id, EXECS[6], "propose_solution", "Cut scope to an MVP and renegotiate the deadline.", team)

    result = _turn(
        sim_id, EXECS[4], "support_proposal", "Bima's MVP idea protects the team.",
        team, mentioned=["swe"],
    )
    assert result.target_proposal.proposer_id == "swe"

    result = _turn(
        sim_id, EXECS[5], "oppose_proposal", "The weekend crunch burns money and people.", team,
    )
    assert result.target_proposal.proposer_id == "ceo"


def test_a_revised_proposal_supersedes_the_authors_earlier_version(sim_id):
    team = TeamContext.build(EXECS)
    _turn(sim_id, EXECS[1], "propose_solution", "Restore within sixty minutes.", team)
    result = _turn(sim_id, EXECS[1], "propose_solution", "Restore after checksum validation.", team)
    tracker = get_tracker(sim_id)
    assert [p.status for p in tracker.proposals] == ["superseded", "open"]
    assert "revised their proposal" in result.system_message


def test_changing_sides_is_recorded_as_a_stance_flip(sim_id):
    team = TeamContext.build(EXECS)
    _turn(sim_id, EXECS[0], "propose_solution", "Hire contractors.", team)
    _turn(sim_id, EXECS[5], "oppose_proposal", "Too expensive.", team)
    result = _turn(sim_id, EXECS[5], "support_proposal", "The new quote changed my mind.", team)
    assert result.stance_flip is True
    assert "changed position" in result.system_message


def test_a_failed_plan_reopens_the_decision_and_stays_on_record(sim_id):
    team_members = [_member("lead", "Alex", "Tech Lead"), _member("jr", "Sam", "Junior Dev")]
    team = TeamContext.build(team_members)
    _turn(sim_id, team_members[0], "propose_solution", "Roll back the release.", team)
    _turn(sim_id, team_members[1], "support_proposal", "Yes.", team)
    mark_decision_failed(sim_id, 4, "stalled")

    tracker = get_tracker(sim_id)
    assert tracker.decided_proposal is None
    assert tracker.proposals[0].status == "failed"
    assert tracker.decision_history[-1]["status"] == "failed"

    _turn(sim_id, team_members[0], "propose_solution", "Hotfix the failing service.", team)
    result = _turn(sim_id, team_members[1], "support_proposal", "Hotfix.", team)
    assert result.decided is not None


def test_tracker_round_trip_keeps_the_decided_proposal_identical_to_the_list_entry(sim_id):
    team_members = [_member("lead", "Alex", "Tech Lead"), _member("jr", "Sam", "Junior Dev")]
    team = TeamContext.build(team_members)
    _turn(sim_id, team_members[0], "propose_solution", "Roll back the release.", team)
    _turn(sim_id, team_members[1], "support_proposal", "Yes.", team)

    restored = DecisionTracker.from_json(get_tracker(sim_id).to_json())
    assert restored.decided_proposal is restored.proposals[0]
    assert restored.dynamics == "realistic"

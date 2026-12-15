from __future__ import annotations

from types import SimpleNamespace

from data.world_state import WorldState
from services.organization_dynamics import (
    Initiative,
    activate_initiative,
    advance_initiative,
    assess_feasibility,
    classify_plan,
    couple_capacity,
    organizational_pressure,
    team_commitment,
)


def _person(agent_id, productivity=80, stress=40):
    return SimpleNamespace(
        id=agent_id,
        has_resigned=False,
        state={"morale": 60, "stress": stress, "loyalty": 60, "productivity": productivity},
    )


def _proposal(summary, supporters=(), opponents=()):
    return SimpleNamespace(
        summary=summary, proposer="Alex (Tech Lead)", proposer_id="a",
        supporter_ids=list(supporters), opponent_ids=list(opponents),
    )


def test_plans_are_classified_by_the_levers_they_pull():
    assert "crunch" in classify_plan("Mandatory weekend overtime until we ship")
    assert {"quality", "containment"} <= set(classify_plan("Freeze writes and validate with checksum tests"))
    assert "communication" in classify_plan("Send a transparent update to every customer")
    assert classify_plan("Let's do our best") == ["general"]


def test_crunch_and_quality_plans_move_the_organization_in_opposite_directions():
    team = [_person("a"), _person("b"), _person("c")]

    crunch_world = WorldState(technical_debt=40)
    crunch, _ = activate_initiative(_proposal("Weekend crunch with overtime", ["b", "c"]), crunch_world, 1, team)
    crunch_result = advance_initiative(crunch, crunch_world, team, 2)

    quality_world = WorldState(technical_debt=40)
    quality, _ = activate_initiative(_proposal("Validate every change with tests and review", ["b", "c"]), quality_world, 1, team)
    quality_result = advance_initiative(quality, quality_world, team, 2)

    assert crunch_world.technical_debt > 40 > quality_world.technical_debt
    assert crunch_result.team_changes.get("stress", 0) > 0
    assert crunch_result.progress_delta > quality_result.progress_delta  # speed vs. care


def test_buy_in_drives_execution_speed():
    team = [_person("a"), _person("b"), _person("c")]
    backed = Initiative(summary="x", proposer="A", proposer_id="a", round_decided=1,
                        tags=["general"], supporters=["b", "c"])
    imposed = Initiative(summary="x", proposer="A", proposer_id="a", round_decided=1,
                         tags=["general"], opponents=["b", "c"])
    assert team_commitment(backed, team) > team_commitment(imposed, team)

    fast = advance_initiative(backed, WorldState(), team, 2)
    slow = advance_initiative(imposed, WorldState(), team, 2)
    assert fast.progress_delta > slow.progress_delta


def test_infeasible_plans_are_flagged_with_reasons():
    feasibility, notes = assess_feasibility(["resourcing"], WorldState(budget_remaining=20), [_person("a")])
    assert feasibility < 0.6
    assert any("budget" in note for note in notes)


def test_a_stalled_plan_fails_after_two_weeks():
    exhausted = [_person("a", productivity=10, stress=95), _person("b", productivity=10, stress=95)]
    world = WorldState(team_capacity=40)
    initiative = Initiative(summary="x", proposer="A", proposer_id="a", round_decided=1,
                            tags=["general"], opponents=["b"])
    first = advance_initiative(initiative, world, exhausted, 2)
    second = advance_initiative(initiative, world, exhausted, 3)
    assert first.events == []
    assert second.events == ["failed"]
    assert initiative.status == "failed"
    assert "PLAN FAILED" in second.message


def test_a_plan_is_delivered_once_progress_completes_and_pays_off():
    team = [_person("a"), _person("b")]
    world = WorldState(customer_satisfaction=50, company_reputation=50)
    initiative = Initiative(summary="x", proposer="A", proposer_id="a", round_decided=1,
                            tags=["general"], supporters=["b"], progress=95)
    result = advance_initiative(initiative, world, team, 4)
    assert result.events == ["delivered"]
    assert world.customer_satisfaction > 50 and world.company_reputation > 50


def test_missing_the_deadline_is_registered_once():
    team = [_person("a"), _person("b")]
    world = WorldState(customer_satisfaction=60)
    initiative = Initiative(summary="x", proposer="A", proposer_id="a", round_decided=1,
                            tags=["general"], supporters=["b"])
    slipped = advance_initiative(initiative, world, team, 3, deadline_just_passed=True)
    again = advance_initiative(initiative, world, team, 4, deadline_just_passed=True)
    assert slipped.events == ["slipped"] and initiative.late
    assert "slipped" not in again.events


def test_first_week_is_partial_and_never_a_stall():
    team = [_person("a", productivity=20), _person("b", productivity=20)]
    initiative = Initiative(summary="x", proposer="A", proposer_id="a", round_decided=1, tags=["general"])
    advance_initiative(initiative, WorldState(team_capacity=50), team, 1, first_week=True)
    assert initiative.stalled_rounds == 0


def test_capacity_follows_the_people_doing_the_work():
    world = WorldState(team_capacity=100)
    burned_out = [_person("a", productivity=30), _person("b", productivity=30)]
    couple_capacity(world, burned_out)
    assert world.team_capacity < 100


def test_deadline_pressure_disappears_once_the_plan_is_delivered():
    world = WorldState(deadline_weeks_left=0, budget_remaining=60, team_capacity=100, customer_satisfaction=60)
    assert organizational_pressure(world, None).get("stress", 0) >= 4
    assert organizational_pressure(world, None, delivered=True).get("stress", 0) == 0

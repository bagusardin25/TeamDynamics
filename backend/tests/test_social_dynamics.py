from __future__ import annotations

from types import SimpleNamespace

from models.relationships import RelationshipGraph
from models.schemas import AgentFullState, AgentState
from services.decision_engine import Proposal
from services.social_dynamics import (
    apply_interactions,
    decision_interactions,
    derive_turn_interactions,
    resignation_interactions,
    resolve_mentions,
)


def _agent(agent_id, name, role="Engineer", **traits):
    personality = {
        "empathy": 50, "ambition": 50, "stressTolerance": 50,
        "agreeableness": 50, "assertiveness": 50,
    }
    personality.update(traits)
    return AgentFullState(
        id=agent_id, name=name, role=role, type="Test",
        personality=personality,
        state=AgentState(morale=60, stress=40, loyalty=60, productivity=75),
    )


def _team():
    agents = [
        _agent("maya", "Maya Pratama", role="CEO"),
        _agent("arif", "Arif Nugroho", role="CTO"),
        _agent("sam", "Sam", role="Junior Dev"),
    ]
    return agents, RelationshipGraph.seed(agents), {agent.id: agent for agent in agents}


def test_mentions_match_first_or_full_names_on_word_boundaries():
    agents, _graph, _by_id = _team()
    text = "Arif, your estimate ignores what Maya Pratama promised. Samples look fine."
    assert resolve_mentions(text, agents, exclude_id="sam") == ["arif", "maya"]
    assert resolve_mentions("Samples look fine", agents) == []
    assert resolve_mentions("I think Maya is right", agents, exclude_id="maya") == []


def test_named_blame_hurts_the_target_and_its_allies_distrust_the_blamer():
    agents, graph, by_id = _team()
    # Sam already trusts Arif a lot.
    for round_num in range(1, 4):
        graph.record("sam", "arif", "helped_me", round_num, {"empathy": 50, "agreeableness": 50})

    interactions = derive_turn_interactions(
        actor=by_id["maya"], action="blame", turn=SimpleNamespace(target_proposal=None),
        mentioned_ids=["arif"], agents=agents, graph=graph,
    )
    kinds = {(item.observer_id, item.kind) for item in interactions}
    assert ("arif", "blamed_me") in kinds
    assert ("sam", "blamed_colleague") in kinds

    trust_before = graph.edge("arif", "maya").trust
    sam_view_before = graph.edge("sam", "maya").trust
    records = apply_interactions(graph, interactions, by_id, 4)

    assert by_id["arif"].state.morale < 60
    assert by_id["arif"].state.stress > 40
    assert graph.edge("arif", "maya").trust < trust_before
    assert graph.edge("sam", "maya").trust < sam_view_before
    assert by_id["sam"].state.morale == 60  # bystanders are not emotionally hit
    assert any(record["observer"] == "arif" and record["emotion"] for record in records)


def test_support_for_a_proposal_lifts_the_proposer():
    agents, graph, by_id = _team()
    proposal = Proposal(proposer="Arif Nugroho (CTO)", proposer_role="CTO",
                        summary="Phase the fix with tests", round_proposed=1, proposer_id="arif")
    interactions = derive_turn_interactions(
        actor=by_id["sam"], action="support_proposal",
        turn=SimpleNamespace(target_proposal=proposal),
        mentioned_ids=[], agents=agents, graph=graph,
    )
    assert [(item.observer_id, item.kind) for item in interactions] == [("arif", "supported_me")]
    before = graph.alignment("arif", "sam")
    apply_interactions(graph, interactions, by_id, 2)
    assert by_id["arif"].state.morale > 60
    assert graph.alignment("arif", "sam") > before


def test_overruled_people_lose_loyalty_and_backers_gain_it():
    agents, graph, by_id = _team()
    proposal = Proposal(proposer="Maya Pratama (CEO)", proposer_role="CEO",
                        summary="Mandatory weekend crunch", round_proposed=1, proposer_id="maya",
                        supporters=["Arif Nugroho (CTO)"], supporter_roles=["CTO"], supporter_ids=["arif"],
                        opponents=["Sam (Junior Dev)"], opponent_roles=["Junior Dev"], opponent_ids=["sam"])
    apply_interactions(graph, decision_interactions(proposal), by_id, 2)
    assert by_id["sam"].state.loyalty < 60
    assert by_id["arif"].state.loyalty > 60
    assert by_id["maya"].state.morale > 60
    assert graph.edge("sam", "maya").episodes[-1]["kind"] == "overruled_me"


def test_a_resignation_hits_close_colleagues_harder():
    agents, graph, by_id = _team()
    for round_num in range(1, 6):
        graph.record("sam", "arif", "helped_me", round_num, {"empathy": 50, "agreeableness": 50})
        graph.record("maya", "arif", "blamed_me", round_num, {"empathy": 50, "agreeableness": 50})
    by_id["arif"].has_resigned = True

    apply_interactions(graph, resignation_interactions(by_id["arif"], agents, graph), by_id, 6)
    assert 60 - by_id["sam"].state.morale > 60 - by_id["maya"].state.morale
    assert 60 - by_id["sam"].state.loyalty >= 60 - by_id["maya"].state.loyalty

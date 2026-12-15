from __future__ import annotations

from models.relationships import RelationshipGraph, traits_of


def _agent(agent_id, name, role="Engineer", **traits):
    personality = {
        "empathy": 50, "ambition": 50, "stressTolerance": 50,
        "agreeableness": 50, "assertiveness": 50,
    }
    personality.update(traits)
    return {"id": agent_id, "name": name, "role": role, "personality": personality}


def test_seed_is_deterministic_and_personality_driven():
    climbers = [
        _agent("a", "Ana", ambition=85, assertiveness=85, agreeableness=30),
        _agent("b", "Bo", ambition=85, assertiveness=85, agreeableness=30),
    ]
    friends = [
        _agent("c", "Cy", ambition=30, assertiveness=30, agreeableness=85, empathy=80),
        _agent("d", "Di", ambition=30, assertiveness=30, agreeableness=85, empathy=80),
    ]
    first = RelationshipGraph.seed(climbers).to_dict()
    assert first == RelationshipGraph.seed(climbers).to_dict()

    rivals = RelationshipGraph.seed(climbers).edge("a", "b")
    allies = RelationshipGraph.seed(friends).edge("c", "d")
    assert rivals.tension > allies.tension + 15
    assert allies.trust > rivals.trust


def test_senior_colleagues_start_with_more_respect():
    graph = RelationshipGraph.seed([
        _agent("ceo", "Maya", role="CEO"),
        _agent("jr", "Sam", role="Junior Dev"),
    ])
    assert graph.edge("jr", "ceo").respect > graph.edge("ceo", "jr").respect


def test_repeated_opposition_erodes_trust_and_builds_tension_with_saturation():
    graph = RelationshipGraph.seed([_agent("a", "Ana"), _agent("b", "Bo")])
    traits = traits_of(_agent("a", "Ana"))
    edge = graph.edge("a", "b")
    start_trust, start_tension = edge.trust, edge.tension

    steps = []
    for round_num in range(1, 9):
        before = edge.tension
        graph.record("a", "b", "opposed_me", round_num, traits, note="opposed your plan")
        steps.append(edge.tension - before)

    assert edge.trust < start_trust
    assert edge.tension > start_tension + 20
    assert edge.tension <= 100
    assert steps[-1] < steps[0]  # diminishing returns near the bound


def test_support_builds_trust_and_is_remembered():
    graph = RelationshipGraph.seed([_agent("a", "Ana"), _agent("b", "Bo")])
    traits = traits_of(_agent("a", "Ana"))
    before = graph.alignment("a", "b")
    graph.record("a", "b", "supported_me", 2, traits, note="Bo backed your proposal")
    assert graph.alignment("a", "b") > before
    assert graph.edge("a", "b").episodes[-1] == {
        "round": 2, "kind": "supported_me", "note": "Bo backed your proposal",
    }
    description = graph.describe_for("a", {"b": "Bo (Engineer)"})
    assert "Bo (Engineer)" in description
    assert "Week 2: Bo backed your proposal" in description


def test_disagreeable_people_hold_grudges_longer_than_agreeable_people():
    agents = [
        _agent("forgiving", "Fay", agreeableness=90),
        _agent("grudging", "Gus", agreeableness=10),
        _agent("blamer", "Bea"),
    ]
    graph = RelationshipGraph.seed(agents)
    traits = {agent["id"]: traits_of(agent) for agent in agents}
    for observer in ("forgiving", "grudging"):
        graph.record(observer, "blamer", "blamed_me", 1, traits[observer])

    excess_before = {
        observer: graph.edge(observer, "blamer").tension - graph.edge(observer, "blamer").baseline_tension
        for observer in ("forgiving", "grudging")
    }
    for _ in range(3):
        graph.decay(traits)
    remaining = {
        observer: (
            graph.edge(observer, "blamer").tension - graph.edge(observer, "blamer").baseline_tension
        ) / excess_before[observer]
        for observer in ("forgiving", "grudging")
    }
    assert remaining["forgiving"] < remaining["grudging"]


def test_bystander_effects_are_weaker_than_direct_ones():
    graph = RelationshipGraph.seed([_agent("a", "Ana"), _agent("b", "Bo"), _agent("c", "Cy")])
    traits = traits_of(_agent("a", "Ana"))
    direct = graph.record("a", "b", "blamed_me", 1, traits)
    bystander = graph.record("a", "c", "blamed_me", 1, traits, directness=0.35)
    assert abs(bystander["trust"]) < abs(direct["trust"])


def test_episode_memory_is_bounded_and_graph_round_trips():
    graph = RelationshipGraph.seed([_agent("a", "Ana"), _agent("b", "Bo")])
    traits = traits_of(_agent("a", "Ana"))
    for round_num in range(1, 12):
        graph.record("a", "b", "helped_me", round_num, traits, note=f"help {round_num}")
    assert len(graph.edge("a", "b").episodes) == 5
    assert graph.edge("a", "b").episodes[-1]["note"] == "help 11"

    restored = RelationshipGraph.from_dict(graph.to_dict())
    assert restored.to_dict() == graph.to_dict()
    assert RelationshipGraph.from_dict(None) is None


def test_cohesion_detects_alliances_rivalries_and_embeddedness():
    agents = [_agent("a", "Ana"), _agent("b", "Bo"), _agent("c", "Cy")]
    graph = RelationshipGraph.seed(agents)
    traits = {agent["id"]: traits_of(agent) for agent in agents}
    for round_num in range(1, 6):
        graph.record("a", "b", "helped_me", round_num, traits["a"])
        graph.record("b", "a", "helped_me", round_num, traits["b"])
        graph.record("c", "a", "blamed_me", round_num, traits["c"])
        graph.record("a", "c", "blamed_me", round_num, traits["a"])

    cohesion = graph.cohesion(["a", "b", "c"])
    assert ["a", "b"] == cohesion["alliances"][0][:2]
    assert ["a", "c"] == cohesion["rivalries"][0][:2]
    assert cohesion["polarization"] > 5
    assert graph.embeddedness("b", ["a", "b", "c"]) > graph.embeddedness("c", ["a", "b", "c"])

import assert from "node:assert/strict";
import test from "node:test";

import * as dynamics from "../src/lib/team-dynamics.ts";

const edge = (from, to, alignment, tension = 15, interactions = 0) => ({
  from, to, alignment, tension, interactions,
  trust: alignment, respect: alignment, stance: "cooperative", last: null,
});

test("orders the most charged relationships first", () => {
  const ties = dynamics.strongestTies([
    edge("a", "b", 56),
    edge("a", "c", 30, 70, 4),
    edge("b", "c", 82, 5, 6),
  ], 2);
  assert.deepEqual(ties.map((tie) => `${tie.from}->${tie.to}`), ["a->c", "b->c"]);
});

test("filters ties to one observer", () => {
  const ties = dynamics.strongestTies([edge("a", "b", 80), edge("b", "a", 20)], 4, "b");
  assert.deepEqual(ties.map((tie) => tie.to), ["a"]);
});

test("formats the largest deltas with readable labels", () => {
  assert.equal(
    dynamics.formatDeltas({ morale: -3, stress: 7, loyalty: 0, customer_satisfaction: 2 }),
    "Stress +7 · Morale -3 · Customers +2",
  );
});

test("treats rising stress and debt as bad news", () => {
  assert.equal(dynamics.deltaTone("stress", 4), "negative");
  assert.equal(dynamics.deltaTone("technical_debt", -2), "positive");
  assert.equal(dynamics.deltaTone("morale", 3), "positive");
  assert.equal(dynamics.deltaTone("morale", 0), "neutral");
});

test("maps scores and stances to tones", () => {
  assert.equal(dynamics.scoreTone(null), "na");
  assert.equal(dynamics.scoreTone(82), "high");
  assert.equal(dynamics.scoreTone(50), "mid");
  assert.equal(dynamics.scoreTone(12), "low");
  assert.equal(dynamics.stanceTone("rival"), "negative");
  assert.equal(dynamics.stanceTone("ally"), "positive");
});

test("labels plan status and normalizes ratios to percent", () => {
  assert.equal(dynamics.planStatusLabel({ status: "executing", late: true }), "Executing · late");
  assert.equal(dynamics.planStatusLabel({ status: "failed", late: false }), "Failed — decision reopened");
  assert.equal(dynamics.percent(0.583), 58);
  assert.equal(dynamics.percent(64), 64);
  assert.equal(dynamics.percent(null), 0);
});

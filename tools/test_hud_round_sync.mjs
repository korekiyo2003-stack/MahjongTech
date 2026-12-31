import assert from "node:assert/strict";
import test from "node:test";
import { parseHudSnapshot } from "../desktop/hud/src/hud/hudParser.ts";

const observation = { own_hand: { tiles: ["9m"], drawn_tile: "9m", melds: [{ kind: "pon" }] } };
const base = { observation, scores: [25000, 25000, 25000, 25000], telemetry_source: "live_relay" };

test("a missing live table cannot inherit local practice data", () => {
  for (const live_table of [null, {}]) {
    const state = parseHudSnapshot({ ...base, live_table });
    assert.deepEqual(state.heroHand, []);
    assert.deepEqual(state.heroMelds, []);
    assert.equal(state.heroTsumohai, null);
    assert.deepEqual(state.scores, []);
  }
});

test("sync prevents stale cards and advice from leaking, then restores live data", () => {
  const live_table = { hero_hand: ["1s"], scores: [24000, 26000, 25000, 25000] };
  const previous = { ...base, live_table, decision_analysis: { best_action: "1s" } };
  const pending = parseHudSnapshot({ ...previous, hud_link: { round_sync_pending: true } });
  assert.deepEqual(pending.heroHand, []);
  assert.equal(pending.bestAction, null);
  const current = parseHudSnapshot(previous);
  assert.deepEqual(current.heroHand, ["1s"]);
  assert.deepEqual(current.scores, live_table.scores);
  assert.equal(current.heroTsumohai, null);
  assert.equal(current.bestAction, "1s");
});

test("practice is unchanged", () => {
  assert.deepEqual(parseHudSnapshot({ observation }).heroHand, ["9m"]);
});

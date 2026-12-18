// Run with the previous public/ directory as the optional first argument.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { performance } = require("node:perf_hooks");

function build(root) {
  const script = fs.readFileSync(path.resolve(root, "js/connection.js"), "utf8");
  return vm.runInNewContext(script + "\ncreateStateReceiver;");
}

const after = build(path.resolve(__dirname, "../public"));
const before = process.argv[2] && build(process.argv[2]);
const state = {
  type: "state", stateRevision: 1,
  players: { p1: { score: 0 }, p2: { score: 0 } },
  battlefield: Array.from({ length: 20 }, (_, id) => ({
    id, cardId: "card-" + id, ownerId: "p1", rotation: 0, counters: { power: 2 },
  })),
  rulesEngine: { actionStack: [] },
  recentLog: Array.from({ length: 100 }, (_, id) => ({
    id, action: "play_card", playerId: "p1", details: { cardId: "card-" + id },
  })),
};
const samples = { before: [], after: [] };
for (const name of before ? ["before", "after", "after", "before"] : ["after"]) {
  const read = (name === "before" ? before : after)(() => assert.fail("unexpected resync"));
  read(state);
  for (let i = 1; i <= 1100; i++) {
    const patch = {
      type: "state_patch", baseRevision: i, stateRevision: i + 1,
      ops: [{ op: "set", path: ["players", "p2", "score"], value: i }],
    };
    const start = performance.now();
    const snapshot = read(patch);
    const duration = performance.now() - start;
    assert.equal(snapshot.players.p2.score, i);
    assert.equal(snapshot.recentLog.length, 100);
    if (i > 100) samples[name].push(duration);
  }
}
for (const [name, times] of Object.entries(samples)) {
  if (!times.length) continue;
  times.sort((a, b) => a - b);
  const ms = p => times[Math.ceil(times.length * p) - 1].toFixed(4);
  console.log(process.version, name, times.length, "patches, median", ms(.5), "ms, p95", ms(.95), "ms");
}

// 30/11 report: "a player casts Strengthen but the log says it is resolved by
// the opposing player". The last player to pass resolves the top of the Stack;
// the log line now also names the player who controls the action.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { chromium } = require("playwright");

const publicRoot = path.join(path.resolve(__dirname, ".."), "public");
const mime = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json" };

(async () => {
  const server = http.createServer((request, response) => {
    const url = new URL(request.url, "http://localhost");
    const file = path.resolve(publicRoot, "." + (url.pathname === "/" ? "/index.html" : decodeURIComponent(url.pathname)));
    if (!file.startsWith(publicRoot + path.sep) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) return response.writeHead(404).end();
    response.writeHead(200, { "Content-Type": mime[path.extname(file)] || "application/octet-stream" });
    fs.createReadStream(file).pipe(response);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || "chrome", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => (new URL(route.request().url()).hostname === "127.0.0.1" ? route.continue() : route.abort()));
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    await page.waitForFunction(() => typeof cardsById !== "undefined" && cardsById.size > 300 && typeof renderAll === "function");
    const lines = await page.evaluate(() => {
      latestState = { players: { p1: { id: "p1", name: "Alice" }, p2: { id: "p2", name: "Bruno" } } };
      const entry = (actorId, actorName, controllerId) => ({
        type: "rules_action_resolved", actorId, actorName,
        details: { controllerId, label: "Strengthen", stackDepth: 0, source: { cardId: "lo85kdsow36bymu_en" } },
      });
      return {
        byOpponentPass: formatLogEntry(entry("p2", "Bruno", "p1")),
        byOwnPass: formatLogEntry(entry("p1", "Alice", "p1")),
        other: formatLogEntry({ type: "rules_player_ready", actorId: "p2", actorName: "Bruno", details: {} }),
        fizzled: formatLogEntry({ ...entry("p2", "Bruno", "p1"), details: { ...entry("p2", "Bruno", "p1").details,
          effectResult: { kind: "invalid_targets", status: "no_effect", error: "The selected card is Protected from this controller." } } }),
      };
    });
    assert.ok(lines.byOpponentPass.includes("After Bruno passed, Alice’s “Strengthen” resolved"), lines.byOpponentPass);
    assert.ok(lines.byOwnPass.includes("After Alice passed, “Strengthen” resolved"), lines.byOwnPass);
    assert.ok(lines.other.includes("Bruno"), lines.other);
    // 30/11 log: Wall off on its own Manifestation also stopped its own Strengthen
    assert.ok(lines.fizzled.includes("No effect: its target is Protected."), lines.fizzled);
    assert.deepEqual(errors, []);
    console.log("Resolution log names the controller: OK");
  } finally {
    await browser.close();
    server.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});

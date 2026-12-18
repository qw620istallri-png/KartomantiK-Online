// Retour joueur 08/12 : sur téléphone, le nombre de Scry/Montrer ne pouvait
// pas être saisi (le clavier redimensionne la fenêtre, ce qui reconstruisait le
// plateau et fermait le champ). Vérifie les boutons − / + et la saisie au clavier.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { chromium } = require("playwright");

const pub = path.resolve(__dirname, "..", "public");

function startServer() {
  const server = http.createServer((req, res) => {
    const url = req.url.split("?")[0];
    const file = path.resolve(pub, "." + (url === "/" ? "/index.html" : decodeURIComponent(url)));
    if (!file.startsWith(pub + path.sep) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) return res.writeHead(404).end();
    res.setHeader("Content-Type", ({ ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".webp": "image/webp" })[path.extname(file)] || "application/octet-stream");
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

(async () => {
  const server = await startServer();
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || "chrome", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => (new URL(route.request().url()).hostname === "127.0.0.1" ? route.continue() : route.abort()));
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    await page.waitForFunction(() => typeof cardsById !== "undefined" && cardsById.size > 100);
    await page.evaluate(() => {
      myPlayerId = "p1"; isObserver = false; connectionRole = "player";
      for (const card of cardsById.values()) card.image = "card-back.webp";
      const zones = () => Object.fromEntries(ZONES.map((zone) => [zone, { cards: [], count: 0, owners: {} }]));
      latestState = {
        mode: "casual",
        players: { p1: { id: "p1", name: "Alice", seat: 0, zones: zones(), score: 0 }, p2: { id: "p2", name: "Bob", seat: 1, zones: zones(), score: 0 } },
        battlefield: [], tokens: [], strokes: [], phaseTracker: { turn: 2, enabled: false },
        rulesEngine: { enabled: false, deckConfirmedPlayerIds: ["p1", "p2"] },
      };
      const ids = [...cardsById.keys()].slice(0, 20);
      latestState.players.p1.zones.deck = { cards: ids, count: ids.length, owners: Object.fromEntries(ids.map((id) => [id, "p1"])) };
      document.querySelector("#joinScreen").classList.add("hidden");
      document.querySelector("#gameScreen").classList.remove("hidden");
      window.sent = [];
      send = (payload) => window.sent.push(payload);
      renderAll();
      toggleZone("p1:deck");
    });
    const input = page.locator('[data-scry-n-input="p1:deck"]');
    await input.waitFor({ state: "attached" });
    const plus = page.locator('[data-count-kind="scry"][data-count-step="1"]');
    const minus = page.locator('[data-count-kind="scry"][data-count-step="-1"]');
    assert.equal(await minus.isDisabled(), true, "− disabled at 1");
    for (let i = 0; i < 3; i += 1) await plus.dispatchEvent("click");
    assert.equal(await input.inputValue(), "4", "+ raised the count");
    await minus.dispatchEvent("click");
    assert.equal(await input.inputValue(), "3", "− lowered the count");
    assert.equal(await input.getAttribute("inputmode"), "numeric");

    // the phone keyboard opens: the window gets shorter while the field is focused
    await input.focus();
    await page.setViewportSize({ width: 390, height: 480 });
    await page.waitForTimeout(250);
    assert.equal(await page.evaluate(() => document.activeElement?.dataset?.scryNInput), "p1:deck", "field keeps the focus while typing");
    await input.fill("7");
    // An unrelated update cannot dismiss the keyboard midway through input.
    await page.evaluate(() => {
      latestState.players.p2.score++;
      renderAll();
    });
    assert.equal(await page.locator('[data-scry-n-input="p1:deck"]').inputValue(), "7", "typed count survives a re-render");
    assert.equal(await page.evaluate(() => document.activeElement?.dataset?.scryNInput), "p1:deck", "peer update preserves focus");
    await page.evaluate(() => document.activeElement?.blur());
    await page.evaluate(() => { toggleZone("p1:deck"); toggleZone("p1:deck"); });
    assert.equal(await input.inputValue(), "7", "reopening the menu restores the count");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(400);
    await page.locator('[data-scry="p1:deck"]').dispatchEvent("click");
    const scry = await page.evaluate(() => window.sent.find((payload) => payload.type === "scry"));
    assert.deepEqual(scry, { type: "scry", count: 7 });

    // never above 10
    await page.locator('[data-scry-n-input="p1:deck"]').fill("25");
    await page.locator('[data-scry-n-input="p1:deck"]').dispatchEvent("change");
    assert.equal(await page.locator('[data-scry-n-input="p1:deck"]').inputValue(), "10");
    // Show N has the same stepper
    await page.locator('[data-count-kind="reveal-n"][data-count-step="1"]').dispatchEvent("click");
    assert.equal(await page.locator('[data-reveal-n-input="p1:deck"]').inputValue(), "2");
    assert.deepEqual(errors, []);
    console.log("scry stepper: ok");
  } finally {
    await browser.close();
    server.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});

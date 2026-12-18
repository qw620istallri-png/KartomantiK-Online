/* node tests/test_incremental_render.cjs
 * node tests/test_incremental_render.cjs --bench [path/to/old/public]
 * An optional snapshot overrides local JS, HTML and CSS only. Both clients
 * get the same card catalogue, fonts and local artwork, without a network.
 */
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "../public");

async function openTable(browser, width, snapshot) {
  const page = await browser.newPage({
    viewport: { width, height: width === 844 ? 390 : 1000 },
    hasTouch: width === 844, isMobile: width === 844,
    reducedMotion: "reduce", serviceWorkers: "block", locale: "fr-FR",
  });
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const dir = snapshot && /\.(js|html|css)$/.test(url.pathname) ? snapshot : root;
    const file = path.resolve(dir, "." + decodeURIComponent(url.pathname));
    if (!file.startsWith(dir + path.sep) || !fs.existsSync(file)) return route.fulfill({ status: 404 });
    return route.fulfill({ path: file });
  });
  await page.goto("http://127.0.0.1/index.html");
  await page.waitForFunction(() => cardsById.size === 450 && document.querySelector("#rarityEffectsToggleBtn").onclick);
  await page.evaluate(() => {
    for (const card of cardsById.values()) card.image = "card-back.webp";
    const ids = [...cardsById.values()].filter(c => c.type === "manifestation").map(c => c.id);
    myPlayerId = "p1"; isObserver = false; connectionRole = "player";
    window.sent = [];
    send = data => sent.push(data);
    showGameScreen();
    window.resetTable = (rules = false, size = 20) => {
      const player = (id, seat) => {
        const zones = Object.fromEntries(ZONES.map(z => [z, { cards: [], owners: {} }]));
        zones.hand = seat ? { count: 6 } : { cards: ids.slice(20, 27), owners: {} };
        zones.deck = seat ? { count: 12 } : { cards: ids.slice(27, 39), owners: {} };
        return { id, seat, score: 0, name: id, zones };
      };
      lastBoardLayout = null;
      pendingBoardArrivals.clear();
      latestState = {
        type: "state", players: { p1: player("p1", 0), p2: player("p2", 1) },
        battlefield: ids.slice(0, size).map((cardId, i) => ({
          cardId, id: "c" + i, ownerId: i % 2 ? "p2" : "p1", faceUp: true,
          x: 420 + (i % 5) * 90, y: i % 2 ? 520 : 820,
          fieldZone: i % 4 < 2 ? "confrontation" : "interzone",
          counters: {}, effectivePower: Number(cardsById.get(cardId).power || 0), rotation: 0,
        })),
        tokens: [{ id: "t1", ownerId: "p1", x: 40, y: 450, counters: {}, label: "A" }],
        strokes: [], recentLog: [],
        phaseTracker: { enabled: rules, advanced: rules, turn: 3, passedPlayerIds: [],
          index: ADVANCED_PHASES.findIndex(p => p.id === "confrontation_reaction") },
        rulesEngine: { enabled: rules, priorityPlayerId: "p1", firstManifestationComplete: true,
          readyPlayerIds: ["p1", "p2"], deckConfirmedPlayerIds: ["p1", "p2"], actionStack: [], ongoingEffects: [] },
      };
      renderAll();
      sent.length = 0;
    };
    window.stackOf = n => Array.from({ length: n }, (_, i) => ({
      id: "action-" + i, kind: "play_card", source: { cardId: ids[i % 3] },
      controllerId: i % 2 ? "p2" : "p1", neutralizePayment: i === 0,
    }));
    window.updateTable = change => {
      const state = structuredClone(latestState);
      change(state);
      handleServerMessage(state);
    };
    resetTable();
  });
  await page.evaluate(() => document.fonts.ready.then(() => true));
  return { page, errors };
}

async function measure(page, rounds) {
  return page.evaluate(async rounds => {
    const results = {};
    for (const scenario of ["draw", "score", "counter", "priority", "stack0", "stack1", "stack3", "stack5", "stack10", "stack20"]) {
      const stack = scenario.startsWith("stack");
      const depth = stack ? Number(scenario.slice(5)) : 0;
      resetTable(scenario === "priority" || stack);
      if (depth) updateTable(s => s.rulesEngine.actionStack = stackOf(depth));
      const samples = [];
      const replaced = [];
      for (let i = 0; i < rounds + 6; i++) {
        await new Promise(requestAnimationFrame);
        const state = structuredClone(latestState);
        const alt = i % 2;
        if (stack) state.players.p2.score = i + 1;
        else if (scenario === "draw") {
          state.players.p2.zones.hand.count = 7 - alt;
          state.players.p2.zones.deck.count = 11 + alt;
        } else if (scenario === "score") state.players.p2.score = i + 1;
        else if (scenario === "counter") {
          const item = state.battlefield[1];
          item.counters.power = 1 + alt;
          item.effectivePower = Number(cardsById.get(item.cardId).power || 0) + item.counters.power;
        }
        else state.rulesEngine.priorityPlayerId = alt ? "p1" : "p2";
        const nodes = [...document.querySelectorAll("#battlefield .bf-card, #battlefield .bf-token, #myHandTray .hand-card, .field-pile")];
        if (nodes.length !== 36) throw Error("Unexpected table size " + nodes.length);
        if (stack) {
          nodes.splice(0, nodes.length, ...document.querySelectorAll("#rulesStackList [data-stack-action-id]"));
          if (nodes.length !== depth) throw Error("Unexpected stack depth");
        }
        void document.body.offsetHeight;
        const start = performance.now();
        handleServerMessage(state);
        void document.body.offsetHeight;
        const duration = performance.now() - start;
        if (i >= 6) {
          samples.push(duration);
          replaced.push(nodes.filter(el => !el.isConnected).length);
        }
      }
      results[scenario] = { samples, replaced };
    }
    return results;
  }, rounds);
}

async function benchmark(browser, baseline) {
  const rounds = Number(process.env.KKO_ROUNDS || 20);
  console.log("Chrome", browser.version(), "samples per pass", rounds);
  for (const width of [1440, 844]) {
    const data = {};
    for (const variant of baseline ? ["before", "after", "after", "before"] : ["after"]) {
      const { page, errors } = await openTable(browser, width, variant === "before" ? baseline : null);
      const results = await measure(page, rounds);
      assert.deepEqual(errors, []);
      await page.close();
      for (const [scenario, result] of Object.entries(results)) {
        const key = variant + "/" + scenario;
        const row = data[key] ||= { samples: [], replaced: [] };
        row.samples.push(...result.samples);
        row.replaced.push(...result.replaced);
      }
    }
    for (const [key, { samples, replaced }] of Object.entries(data)) {
      samples.sort((a,b) => a-b);
      const percentile = p => samples[Math.ceil(samples.length * p) - 1].toFixed(2);
      console.log(width, key, "median", percentile(.5), "p95", percentile(.95),
        "replaced", (replaced.reduce((a,b) => a+b, 0) / replaced.length).toFixed(1));
    }
  }
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    if (process.argv[2] === "--bench") {
      await benchmark(browser, process.argv[3] && path.resolve(process.argv[3]));
    } else await regression(browser);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });

async function regression(browser) {
  for (const width of [1440, 844]) {
    const { page, errors } = await openTable(browser, width);
    const results = await page.evaluate(() => {
      const field = () => [...document.querySelectorAll("#battlefield > .bf-card")];
      const card = id => field().find(el => el.dataset.itemId === id);
      const hand = () => [...document.querySelectorAll("#myHandTray [data-hand-card]")];
      const pile = key => document.querySelector('[data-field-pile="' + key + '"]');
      const checks = [];
      const check = (condition, name) => {
        if (!condition) throw Error(name);
        checks.push(name);
      };
      resetTable();
      // Settle responsive sizing, then hold references to the actual DOM nodes.
      renderAll();
      const originals = field(), handCards = hand();
      const token = document.querySelector(".bf-token");
      const deck = pile("p1:deck"), remote = pile("p2:deck");
      handCards[0].focus();
      updateTable(s => { s.players.p2.zones.hand.count++; s.players.p2.zones.deck.count--; });
      check(originals.every(el => el.isConnected) && originals.length === 20, "unchanged field");
      check(handCards.every(el => el.isConnected) && document.activeElement === handCards[0], "local hand and focus");
      check(document.querySelectorAll("#opponentHandFan .opponent-hand-card").length === 7, "opponent count");
      check(deck.isConnected && !remote.isConnected && pile("p2:deck").querySelector(".pile-count").textContent === "11", "only affected deck");
      check(token.isConnected, "unchanged token");
      updateTable(s => { s.battlefield[1].counters.power = 4; s.battlefield[1].effectivePower += 4; });
      check(!originals[1].isConnected && originals.filter(el => el.isConnected).length === 19, "single changed card");
      check(card("c1").querySelector(".counters").textContent.includes("+4"), "counter content");
      updateTable(s => { s.players.p2.score = 12; s.tokens[0].label = "B"; });
      check(!token.isConnected && document.querySelector(".bf-token").textContent.includes("B"), "token content");
      check(pile("p2:receptacle").querySelector(".pile-bonus-points").textContent === "+12", "score content");
      check(deck.isConnected && handCards.every(el => el.isConnected), "unrelated nodes survived");
      updateTable(s => { s.players.p2.zones.hand.revealed = [{ index: 2, cardId: s.battlefield[0].cardId }]; });
      check(document.querySelectorAll("#opponentHandFan .is-known").length === 1, "revealed opponent card");
      updateTable(s => { delete s.players.p2.zones.hand.revealed; s.battlefield[1].faceUp = false; });
      check(!document.querySelector("#opponentHandFan .is-known") && !card("c1").querySelector("img"), "hidden again");
      updateTable(s => { s.battlefield[1].faceUp = true; s.battlefield[1].rotation = 90; });
      check(card("c1").classList.contains("is-exhausted") && card("c1").querySelector("img"), "flip and exhaust");
      updateTable(s => { s.battlefield.reverse(); });
      check(field().map(e => e.dataset.itemId).join() === latestState.battlefield.map(i => i.id).join(), "layer order");
      updateTable(s => { s.battlefield[0].manualStack = 1; });
      const stackCard = document.querySelector("#ubManualStack .bf-card");
      check(stackCard && !card("c19"), "enter manual stack");
      updateTable(s => { s.players.p2.activity = "drawing"; });
      check(stackCard.isConnected && document.querySelectorAll("#ubManualStack .bf-card").length === 1, "retain stack");
      updateTable(s => { delete s.battlefield[0].manualStack; s.battlefield.pop(); });
      check(card("c19") && !card("c0") && !stackCard.isConnected && field().length === 19, "return and remove");
      updateTable(s => { s.players.p1.zones.hand.cards.reverse(); });
      check(hand().every(el => latestState.players.p1.zones.hand.cards[el.dataset.handIndex] === el.dataset.handCard), "hand indexes");
      updateTable(s => { s.strokes = [{ id: "s1", ownerId: "p1", points: [[1,2], [3,4]] }]; });
      const line = document.querySelector("#drawLayer polyline");
      updateTable(s => { s.players.p1.score++; });
      check(line?.isConnected, "drawing retained");
      updateTable(s => { s.strokes = []; });
      check(!line.isConnected, "drawing removed");
      for (let i = 0; i < 4; i++) updateTable(s => s.players.p2.score++);
      sent.length = 0;
      pile("p1:receptacle").querySelector("[data-score-delta]").click();
      check(sent.filter(m => m.type === "set_score").length === 1, "one listener per control");
      openPileBrowser("p1", "deck");
      const browserCard = document.querySelector("#deckBrowserCards .db-card");
      updateTable(s => { s.players.p2.score++; });
      check(browserCard.isConnected, "open deck preserved");
      updateTable(s => { s.players.p1.zones.deck.cards.shift(); });
      check(!browserCard.isConnected && document.querySelectorAll("#deckBrowserCards .db-card").length === 11, "deck refreshed");
      document.querySelector("#deckBrowserCloseBtn").click();
      resetTable(true, 6);
      updateTable(s => { s.rulesEngine.priorityPlayerId = "p2"; });
      check(document.querySelector("#ubWhoOpp").classList.contains("has-prio"), "priority change");
      const stable = uiBeta.placement();
      const inHand = hand();
      inHand[1].focus();
      updateTable(s => s.rulesEngine.priorityPlayerId = "p1");
      check(inHand.every(el => el.isConnected) && document.activeElement === inHand[1], "priority keeps hand focus");
      check(stable === uiBeta.placement(), "reuse positions after priority");
      updateTable(s => s.players.p2.score++);
      check(stable === uiBeta.placement() && stable.get("c1").info.item === latestState.battlefield[1],
        "geometry uses current items");
      updateTable(s => s.battlefield[1].stackedOn = "c0");
      check(stable !== uiBeta.placement() && uiBeta.placement().get("c1").meta.floating, "stacking invalidates geometry");
      updateTable(s => { delete s.battlefield[1].stackedOn; s.rulesEngine.priorityPlayerId = "p2"; });
      const flags = hand().map(el => el.classList.contains("is-playable"));
      check(flags.every((flag, i) => flag === Boolean(handCardIsPlayable(hand()[i].dataset.handCard) || handCardHasHandAction(hand()[i].dataset.handCard))), "hand eligibility");
      updateTable(s => {
        s.rulesEngine.ongoingEffects = [{
          id: "linked", kind: "power_modifier", value: 1, duration: "while_source_on_field",
          source: { itemId: "c1", cardId: s.battlefield[1].cardId }, target: { itemId: "c0" },
        }];
      });
      const link = document.querySelector("#rulesEffectLayer [data-effect-id]");
      check(link && card("c0").querySelector(".rules-effect-badge"), "effect link and badge");
      updateTable(s => { s.players.p2.activity = "drawing"; });
      check(link.isConnected, "effect link retained");
      updateTable(s => { s.rulesEngine.ongoingEffects = []; });
      check(!link.isConnected && !card("c0").querySelector(".rules-effect-badge"), "effect cleared");
      const kept = hand();
      updateTable(s => s.players.p1.zones.hand.cards.push(kept[2].dataset.handCard));
      const duplicate = hand().filter(el => el.dataset.handCard === kept[2].dataset.handCard);
      check(kept.every(el => el.isConnected) && duplicate.length === 2 && duplicate[0] !== duplicate[1], "distinct hand copies");
      updateTable(s => s.players.p1.zones.hand.cards.shift());
      check(hand().every(el => {
        const drag = cardDragContexts.get(el);
        return drag.handIndex === Number(el.dataset.handIndex) && latestState.players.p1.zones.hand.cards[drag.handIndex] === drag.cardId;
      }), "drag indices after hand removal");
      updateTable(s => { s.rulesEngine.priorityPlayerId = "p1"; s.rulesEngine.actionStack = stackOf(5); });
      const rows = () => [...document.querySelectorAll("#rulesStackList [data-stack-action-id]")];
      const actions = rows();
      const image = actions[0].querySelector("img");
      const pay = actions.at(-1).querySelector("[data-stack-payment]");
      if (!document.querySelector("#ubStack").classList.contains("ub-expanded")) document.querySelector("#ubStack > header").click();
      const stackBox = document.querySelector("#ubStack").getBoundingClientRect();
      check(document.elementFromPoint(innerWidth / 2, stackBox.bottom - 12)?.closest("#ubStack"), "expanded stack above hand");
      pay.focus();
      updateTable(s => s.players.p2.score++);
      check(actions.length === 5 && actions.every(el => el.isConnected) && document.activeElement === pay, "stack focus");
      updateTable(s => s.rulesEngine.actionStack.push(stackOf(6).at(-1)));
      check(rows().length === 6 && actions.every((el, i) => rows()[i + 1] === el) && image.isConnected, "push only new action");
      updateTable(s => { s.rulesEngine.actionStack.pop(); s.rulesEngine.priorityPasses = ["p2"]; });
      check(actions.every((el, i) => rows()[i] === el) && actions[0].classList.contains("will-resolve"), "pop and arm top");
      sent.length = 0;
      pay.click();
      check(sent.length === 1 && sent[0].actionId === "action-0", "single payment handler");
      updateTable(s => s.rulesEngine.priorityPlayerId = "p2");
      pay.click();
      check(!pay.isConnected && sent.length === 1 && !document.querySelector("[data-stack-payment]"), "revoke payment");
      updateTable(s => {
        s.rulesEngine.actionStack[2].targets = [{ kind: "player", playerId: "p2" }];
        s.rulesEngine.priorityPlayerId = "p1";
      });
      check(actions[2].isConnected && actions[2].querySelector(".rules-stack-detail").textContent.includes("p2"), "retarget in place");
      check(rulesTargetElement({kind:"stack_effect", actionId:"action-2"}) === actions[2], "target identity");
      document.querySelector("#ubStack > header").click();
      const activeCard = card("c0");
      isObserver = true;
      myPlayerId = null;
      connectionRole = "observer";
      renderAll();
      check(!activeCard.isConnected && !card("c0").hasAttribute("data-card-drag-source")
        && !document.querySelector("[data-drop-zone]") && !hand().length, "observer has no player controls");
      check(!document.querySelector("[data-stack-payment], .rules-stack-response-slot"), "observer stack readonly");
      latestState.rulesEngine.enabled = false;
      renderAll();
      check(!rows().length, "no stale actions in manual mode");
      isObserver = false;
      myPlayerId = "p1";
      connectionRole = "player";
      resetTable(true, 12);
      window.beforeResize = uiBeta.placement();
      return checks;
    });
    const originalWidth = await page.locator("#battlefieldWrap").evaluate(el => el.clientWidth);
    await page.setViewportSize({ width: width - 80, height: width === 844 ? 360 : 900 });
    await page.waitForFunction(w => document.querySelector("#battlefieldWrap").clientWidth !== w, originalWidth);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    await page.waitForFunction(() => {
      const current = uiBeta.placement();
      return current !== window.beforeResize && current.get("c1").screen.x !== window.beforeResize.get("c1").screen.x;
    });
    const deckFits = await page.evaluate(() => {
      const trigger = document.querySelector('[data-field-pile="p1:deck"] .pile-trigger');
      const count = trigger.querySelector(".pile-count").getBoundingClientRect();
      const outer = trigger.getBoundingClientRect();
      return count.left >= outer.left && count.right <= outer.right + 1;
    });
    assert.ok(deckFits, "deck count must fit after resize");
    assert.deepEqual(errors, []);
    console.log(width, results.length + 2, "incremental render checks passed");
    await page.close();
  }
}

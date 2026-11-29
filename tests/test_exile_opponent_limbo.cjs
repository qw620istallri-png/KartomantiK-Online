// Exile from the opponent's side of the table (player report on Beta 153.51):
// 1. after the opponent's Limbo was browsed once, its hidden copy in the pile browser
//    must not swallow the targets: the opponent's Limbo cards stay offered and clickable;
// 2. a click on a Limbo pile while choosing a target opens that pile's legal cards in
//    the target picker (the pile browser could not choose them).
const assert = require('node:assert/strict');
const fs = require('node:fs'); const path = require('node:path'); const http = require('node:http');
const { chromium } = require('playwright');
const root = path.resolve(__dirname, '..'); const publicRoot = path.join(root, 'public');
(async () => {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    const file = path.resolve(publicRoot, '.' + (url.pathname === '/' ? '/index.html' : decodeURIComponent(url.pathname)));
    if (!file.startsWith(publicRoot + path.sep) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) return res.writeHead(404).end();
    res.setHeader('Content-Type', ({ '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.json': 'application/json' })[path.extname(file)] || 'application/octet-stream');
    fs.createReadStream(file).pipe(res);
  });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'chrome', headless: true });
  try {
    for (const [me, opponent] of [['p1', 'p2'], ['p2', 'p1']]) {
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      await page.route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
      await page.goto(`http://127.0.0.1:${server.address().port}/`);
      await page.waitForFunction(() => cardsById.size === 450 && playedAbilitiesByCard.has('1q6crbc7nwugrgs_en'));
      const r = await page.evaluate(([me, opponent]) => {
        myPlayerId = me; isObserver = false; connectionRole = 'player';
        for (const card of cardsById.values()) card.image = 'card-back.webp';
        const manifs = [...cardsById.values()].filter(c => c.type === 'manifestation' && !/Support from hand/.test(c.effect || ''));
        const zones = () => Object.fromEntries(ZONES.map(z => [z, { cards: [], count: 0, owners: {} }]));
        latestState = { players: { p1: { id: 'p1', name: 'Alice', seat: 0, score: 0, zones: zones() },
          p2: { id: 'p2', name: 'Bob', seat: 1, score: 0, zones: zones() } },
          battlefield: [
            { id: 'f1', cardId: manifs[0].id, ownerId: 'p1', controllerId: 'p1', faceUp: true, fieldZone: 'interzone', x: 0.4, y: 0.6 },
            { id: 'f2', cardId: manifs[1].id, ownerId: 'p2', controllerId: 'p2', faceUp: true, fieldZone: 'interzone', x: 0.6, y: 0.4 },
          ], tokens: [], strokes: [],
          phaseTracker: { enabled: true, advanced: true, turn: 2, index: ADVANCED_PHASES.findIndex(p => p.id === 'end_actions') },
          rulesEngine: { enabled: true, priorityPlayerId: me, actionStack: [], ongoingEffects: [],
            readyPlayerIds: ['p1', 'p2'], deckConfirmedPlayerIds: ['p1', 'p2'], firstManifestationComplete: true } };
        const exile = '1q6crbc7nwugrgs_en';
        const hollow = manifs.filter(c => c.temperaments?.includes('hollow')).slice(0, 4).map(c => c.id);
        latestState.players[me].zones.hand = { cards: [exile, ...hollow], count: 5, owners: {} };
        latestState.players[me].zones.graveyard = { cards: [manifs[2].id], count: 1, owners: { [manifs[2].id]: me } };
        latestState.players[opponent].zones.graveyard = { cards: [manifs[3].id, manifs[4].id], count: 2,
          owners: { [manifs[3].id]: opponent, [manifs[4].id]: opponent } };
        showGameScreen();
        renderAll();
        window.__sent = []; send = p => window.__sent.push(p);
        // the player looked at the opponent's Limbo earlier, then closed the browser
        openPileBrowser(opponent, 'graveyard');
        document.querySelector('#deckBrowserPanel').classList.add('hidden');
        const leftover = document.querySelectorAll(`#deckBrowserCards [data-zone-card^="${opponent}:graveyard:"]`).length;
        const begin = () => {
          beginRulesBoardAction({ cardId: exile, zone: 'hand', handIndex: 0 });
          const flow = pendingRulesBoardFlow;
          if (flow && flow.stage !== 'target') { flow.stage = 'target'; renderRulesBoardFlow(); }
          return flow;
        };
        begin();
        const center = (e) => { const b = e.getBoundingClientRect(); const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2); return top === e || e.contains(top); };
        const opponentButtons = [...document.querySelectorAll('.rules-zone-target-card')]
          .filter(e => [manifs[3], manifs[4]].some(c => e.title === cardName(c.id)));
        const result = {
          leftover,
          floating: document.querySelectorAll('.rules-zone-target-card').length,
          opponentButtons: opponentButtons.length,
          opponentClickable: opponentButtons.every(center),
        };
        opponentButtons.find(e => e.title === cardName(manifs[4].id))
          ?.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true }));
        result.floatingPayload = window.__sent.find(p => p.type === 'declare_rules_action')?.targets;
        // 2. a click on the opponent's Limbo pile during the choice
        closeRulesBoardFlow(); window.__sent = [];
        begin();
        document.querySelector(`[data-field-pile="${opponent}:graveyard"] .pile-trigger`).click();
        result.browserOpened = !document.querySelector('#deckBrowserPanel').classList.contains('hidden');
        result.picks = [...document.querySelectorAll('.rules-zone-target-panel [data-zone-pick]')].map(b => b.title);
        result.hasBack = Boolean(document.querySelector('[data-zone-pick-back]'));
        document.querySelector('[data-zone-pick-back]')?.click();
        result.backToTable = !document.querySelector('.rules-zone-target-panel') && document.querySelectorAll('.rules-zone-target-card').length === 3;
        document.querySelector(`[data-field-pile="${opponent}:graveyard"] .pile-trigger`).click();
        [...document.querySelectorAll('[data-zone-pick]')].find(b => b.title === cardName(manifs[3].id))?.click();
        document.querySelector('[data-zone-pick-confirm]')?.click();
        return { ...result, expected: [manifs[3].id, manifs[4].id].map(id => cardName(id)), m3: manifs[3].id, m4: manifs[4].id };
      }, [me, opponent]);
      await page.waitForTimeout(400);
      const sent = await page.evaluate(() => window.__sent.find(p => p.type === 'declare_rules_action')?.targets);
      const label = `${me} exiles from ${opponent}`;
      assert.equal(r.leftover, 2, `${label}: fixture keeps the browsed Limbo in the page`);
      assert.equal(r.floating, 3, `${label}: own and opponent Limbo cards offered`);
      assert.equal(r.opponentButtons, 2, `${label}: opponent Limbo cards offered`);
      assert.equal(r.opponentClickable, true, `${label}: opponent Limbo cards clickable`);
      assert.deepEqual(r.floatingPayload, [{ kind: 'zone_card', containerId: opponent, zone: 'graveyard', cardId: r.m4 }], label);
      assert.equal(r.browserOpened, false, `${label}: the pile browser stays closed while choosing`);
      assert.deepEqual(r.picks.slice().sort(), r.expected.slice().sort(), `${label}: the pile's legal cards in the picker`);
      assert.equal(r.hasBack, true, label);
      assert.equal(r.backToTable, true, `${label}: back to the table restores the board targets`);
      assert.deepEqual(sent, [{ kind: 'zone_card', containerId: opponent, zone: 'graveyard', cardId: r.m3 }], label);
      assert.deepEqual(errors, [], label);
      await page.close();
    }
  } finally { await browser.close(); server.close(); }
  console.log('Exile opponent Limbo: both seats OK');
})().catch(error => { console.error(error); process.exitCode = 1; });

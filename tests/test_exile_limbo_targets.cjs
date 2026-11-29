// Exile ("on the field or in a Limbo"): Limbo cards offered beside field targets must be
// on screen, clickable and must not overlap (they used to fall below the page, Beta 153.50).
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
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 844, height: 390 }]) {
  const page = await browser.newPage({ viewport });
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.waitForFunction(() => cardsById.size === 450 && playedAbilitiesByCard.has('1q6crbc7nwugrgs_en'));
  const r = await page.evaluate(() => {
    myPlayerId = 'p1'; isObserver = false; connectionRole = 'player';
    for (const card of cardsById.values()) card.image = 'card-back.webp';
    const manifs = [...cardsById.values()].filter(c => c.type === 'manifestation' && !/Support from hand/.test(c.effect||''));
    const hollow = manifs.filter(c => c.temperaments?.includes('hollow')).slice(0, 4);
    const others = manifs.filter(c => !hollow.includes(c)).slice(0, 8);
    const zones = () => Object.fromEntries(ZONES.map(z => [z, { cards: [], count: 0, owners: {} }]));
    latestState = { players: { p1: { id: 'p1', name: 'Alice', seat: 0, score: 50, zones: zones() },
      p2: { id: 'p2', name: 'Bob', seat: 1, score: 50, zones: zones() } },
      battlefield: [
        { id: 'f1', cardId: others[0].id, ownerId: 'p1', controllerId: 'p1', faceUp: true, fieldZone: 'confrontation', x: 0.4, y: 0.6 },
        { id: 'f2', cardId: others[1].id, ownerId: 'p2', controllerId: 'p2', faceUp: true, fieldZone: 'confrontation', x: 0.6, y: 0.4 },
        { id: 'f3', cardId: others[2].id, ownerId: 'p2', controllerId: 'p2', faceUp: true, fieldZone: 'interzone', x: 0.5, y: 0.2 },
        { id: 'f4', cardId: others[6].id, ownerId: 'p1', controllerId: 'p1', faceUp: true, fieldZone: 'confrontation', isSupport: true },
        { id: 'f5', cardId: others[7].id, ownerId: 'p2', controllerId: 'p2', faceUp: true, fieldZone: 'confrontation', isSupport: true },
        { id: 'f6', cardId: others[2].id, ownerId: 'p1', controllerId: 'p1', faceUp: true, fieldZone: 'interzone' },
      ], tokens: [], strokes: [],
      phaseTracker: { enabled: true, advanced: true, turn: 2, index: ADVANCED_PHASES.findIndex(p => p.id === 'end_actions') },
      rulesEngine: { enabled: true, priorityPlayerId: 'p1', actionStack: [], ongoingEffects: [],
        readyPlayerIds: ['p1', 'p2'], deckConfirmedPlayerIds: ['p1', 'p2'], firstManifestationComplete: true } };
    const exile = '1q6crbc7nwugrgs_en';
    latestState.players.p1.zones.hand = { cards: [exile, ...hollow.map(c => c.id)], count: 5, owners: {} };
    latestState.players.p1.zones.graveyard = { cards: [others[3].id], count: 1, owners: { [others[3].id]: 'p1' } };
    latestState.players.p2.zones.graveyard = { cards: [others[4].id, others[5].id], count: 2, owners: {} };
    document.querySelector('#joinScreen').classList.add('hidden');
    document.querySelector('#gameScreen').classList.remove('hidden');
    renderAll();
    window.__sent = []; send = p => window.__sent.push(p);
    const draft = buildRulesActionDraft({ cardId: exile, zone: 'hand', handIndex: 0 });
    const ok = beginRulesBoardAction({ cardId: exile, zone: 'hand', handIndex: 0 });
    const flow = pendingRulesBoardFlow;
    const stage0 = flow?.stage;
    if (flow) { flow.stage = 'target'; renderRulesBoardFlow(); }
    const rect = (e) => { const b = e.getBoundingClientRect(); return { l: b.left, t: b.top, r: b.right, b: b.bottom }; };
    const zoneButtons = [...document.querySelectorAll('.rules-zone-target-card')];
    const boxes = zoneButtons.map(rect);
    const center = (e) => { const b = e.getBoundingClientRect(); const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2); return top === e || e.contains(top); };
    const result = {
      ok, stage0,
      targetKeys: draft.structuredTargets.map(t => t.key),
      zoneButtons: zoneButtons.length,
      inViewport: boxes.every(b => b.l >= 0 && b.t >= 0 && b.r <= innerWidth && b.b <= innerHeight),
      clickable: zoneButtons.every(center),
      overlap: boxes.some((a, i) => boxes.some((b, j) => i < j && a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b)),
      fixed: zoneButtons.every(e => getComputedStyle(e).position === 'fixed'),
      pageScrolls: document.scrollingElement.scrollHeight > innerHeight,
      fieldArmed: ['f1', 'f2', 'f3', 'f6'].every(id => document.querySelector(`.bf-card[data-item-id="${id}"]`)?.classList.contains('rules-valid-target')),
    };
    const limboCard = others[4].id;
    const button = zoneButtons.find(e => e.title === cardName(limboCard));
    button.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true }));
    result.payload = window.__sent.find(p => p.type === 'declare_rules_action');
    result.limboCard = limboCard;
    return result;
  });
  const label = `${viewport.width}x${viewport.height}`;
  assert.equal(r.ok, true, label);
  assert.equal(r.targetKeys.length, 9, label);
  assert.equal(r.zoneButtons, 3, label);
  assert.equal(r.fixed, true, `${label}: Limbo targets must stay position:fixed`);
  assert.equal(r.inViewport, true, `${label}: Limbo targets must be on screen`);
  assert.equal(r.clickable, true, `${label}: Limbo targets must be clickable`);
  assert.equal(r.overlap, false, `${label}: Limbo targets must not overlap`);
  assert.equal(r.pageScrolls, false, `${label}: arming targets must not make the page scroll`);
  assert.equal(r.fieldArmed, true, `${label}: field targets stay armed`);
  assert.equal(r.payload?.abilityId, 'exile-manifestation', label);
  assert.deepEqual(r.payload.targets.map(t => [t.kind, t.containerId, t.zone, t.cardId]), [['zone_card', 'p2', 'graveyard', r.limboCard]], label);
  assert.deepEqual(errors, [], label);
  await page.close();
  }
  } finally { await browser.close(); server.close(); }
  console.log('Exile Limbo targets: 2 viewports OK');
})().catch(error => { console.error(error); process.exitCode = 1; });

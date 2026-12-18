// Public faces are a local presentation choice. No language or URL enters the game protocol.
const catalogFaces = (() => {
  const host = "https://kartomantik-assets.pages.dev";
  const fallbackRoot = new URL("./", location.href).href;
  const versions = new Map(), references = new Map(), failed = new Map();
  let published = new Set();

  function index(cards) {
    // Only IDs on the reviewed release list may cause a CDN request.
    published = new Set(cards.filter(c => !c.printData && Object.hasOwn(KKO_PUBLIC_IDS, c.id)).map(c => c.id));
    for (const id of published) versions.set(id, KKO_PUBLIC_IDS[id]);
    fetch(host + "/catalog.json", {
      credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(6000),
    }).then(response => {
      if (!response.ok) throw Error("Catalog unavailable");
      return response.json();
    }).then(data => {
      if (data?.schema !== 1) return;
      for (const id of published) {
        const row = data.cards?.[id];
        if (!row) continue;
        const values = ["en","fr","it"].map(lang => row[lang]?.version);
        if (values.every(x => typeof x === "string" && /^[a-f0-9]{16}$/.test(x))) versions.set(id,values);
      }
    }).catch(() => {}); // The bundled index and complete local mirror work independently.
  }

  function image(card, size = "full", lang = currentLanguage) {
    if (!card || !published.has(card.id)) return card?.image || MISSING_CARD_IMAGE;
    const id = card.id;
    const version = versions.get(id)[["en","fr","it"].indexOf(lang)];
    const file = "cards/" + size + "/" + lang + "/" + id + ".webp?v=" + version;
    const primary = host + "/" + file, backup = fallbackRoot + file;
    const meta = {id,lang,size,primary,backup};
    references.set(primary,meta);
    references.set(backup,meta);
    return failed.get(primary) > Date.now() ? backup : primary;
  }

  // Fetch only when needed. A failing thumb can use the full-size face.
  document.addEventListener("error", event => {
    const img = event.target;
    if (!(img instanceof HTMLImageElement)) return;
    const ref = references.get(img.src);
    if (!ref) return;
    if (img.src === ref.primary) {
      failed.set(ref.primary, Date.now()+60000);
      img.src = ref.backup;
    } else {
      const card = cardsById.get(ref.id);
      img.src = ref.size === "thumb" ? image(card,"full",ref.lang) : card?.image || MISSING_CARD_IMAGE;
    }
  },true);

  function refresh() {
    // Some floating previews survive renderAll, including images of both crop halves.
    for (const img of document.images) {
      const ref = references.get(img.src);
      if (!ref || ref.lang === currentLanguage) continue;
      const card = cardsById.get(ref.id);
      img.src = image(card,ref.size);
      if (img.alt) img.alt = cardName(ref.id);
      if (img.title) img.title = cardName(ref.id);
    }
  }
  return {index, image, refresh, contains: src => references.has(src)};
})();

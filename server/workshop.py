"""Manual tables only. Store validated print data per seat and revision."""
import base64
import hashlib
import json
import re

PREFIXES = ("dkc_", "wk_")
TYPES = ("manifestation", "ephemeral_will", "persistent_will")
LANGS = ("fr", "it", "en")
COLORS = dict(zip("GBPYRHT", ("phlegmatic", "vitreous", "melancholic", "capricious", "choleric", "hollow", "transcendent")))


def eligible(session):
    return session.mode in ("casual", "solo") and not session.rules_engine["enabled"] and not getattr(session, "sandbox_me", None)


def check(ok):
    if not ok:
        raise ValueError("Invalid workshop deck. Export it again from DeckomantiK.")


def string(value, limit):
    check(isinstance(value, str) and len(value) <= limit)
    return value


def definition(raw):
    check(isinstance(raw, dict))
    card = {}
    for key, limit in (("type", 20), ("lang", 2), ("artist", 100), ("number", 30), ("setCode", 10),
                       ("setId", 40), ("art", 100), ("symbols", 16)):
        card[key] = string(raw.get(key, ""), limit)
    check(card["type"] in TYPES and card["lang"] in LANGS)
    check(re.fullmatch(r"[a-zA-Z0-9_-]*", card["art"]))
    colors = raw.get("colors")
    check(isinstance(colors, list) and 1 <= len(colors) <= 2 and
          all(isinstance(k, str) and k in COLORS for k in colors) and len(set(colors)) == len(colors))
    check(all(k in colors for k in card["symbols"]))
    card["colors"] = colors
    for key, lower, upper, fallback in (("points", -999, 999, 0), ("setTotal", 0, 999999, 0),
                                         ("x", 0, 100, 50), ("y", 0, 100, 50), ("zoom", 1, 3, 1)):
        value = raw.get(key, fallback)
        check(type(value) in (float, int) and lower <= value <= upper)
        if key in ("points", "setTotal"):
            check(type(value) is int)
        card[key] = value
    if card["type"] == "ephemeral_will":
        card["points"] = 0
    check(isinstance(raw.get("texts"), dict))
    card["texts"] = {}
    for lang, values in raw["texts"].items():
        check(lang in LANGS and isinstance(values, dict))
        card["texts"][lang] = {k: string(values.get(k, ""), n) for k, n in (("name", 120), ("sub", 120), ("effect", 4800))}
    check(card["texts"].get(card["lang"], {}).get("name", "").strip())
    if raw.get("image"):
        image = string(raw["image"], 260000)
        check(image.startswith("data:image/webp;base64,"))
        data = base64.b64decode(image.split(",", 1)[1], validate=True)
        check(data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        card["image"] = image
    return card


def prepare(session, actor, deck, official):
    check(isinstance(deck, dict) and isinstance(deck.get("groups"), list))
    ids = []
    for group in deck["groups"]:
        check(isinstance(group, dict) and isinstance(group.get("cardIds"), list))
        check(all(isinstance(k, str) for k in group["cardIds"]))
        ids.extend(group["cardIds"])
    custom = {k for k in ids if k.startswith(PREFIXES)}
    if not custom and "customCards" not in deck:
        return deck, {}
    if not eligible(session) or not session.workshop_enabled:
        raise ValueError("Workshop cards require a manual table with custom cards enabled by its creator.")
    check(len(custom) <= 36 and all(k in official or k in custom for k in ids))
    raw = deck.get("customCards", {})
    check(isinstance(raw, dict) and set(raw) == {k for k in custom if k.startswith("dkc_")})
    additions, mapping = {}, {}
    for key in custom:
        if key.startswith("wk_"):
            check(session.workshop_owners.get(key) == actor)
            continue
        check(re.fullmatch(r"dkc_[a-zA-Z0-9_-]{1,90}", key))
        card = definition(raw[key])
        # Do not let two players redefine each other's copies, even with equal source UUIDs.
        identity = json.dumps([actor, key, card], sort_keys=True, ensure_ascii=False).encode()
        target = "wk_" + hashlib.sha256(identity).hexdigest()[:32]
        mapping[key] = target
        if target not in session.workshop_cards:
            additions[target] = card
    if len(session.workshop_cards) + len(additions) > 400 or len(json.dumps(session.workshop_cards | additions)) > 8000000:
        raise ValueError("Workshop table storage full. Create a new table.")
    groups = []
    for group in deck["groups"]:
        groups.append({**{k: group.get(k) for k in ("name", "kind", "id")},
                       "cardIds": [mapping.get(k, k) for k in group["cardIds"]]})
    rarities = deck.get("cardRarities", {})
    check(isinstance(rarities, dict) and all(isinstance(v, str) for v in rarities.values()))
    return {"app": "DeckomantiK", "type": "kko-deck", "name": string(deck.get("name", ""), 200),
            "groups": groups, "cardRarities": {mapping.get(k, k): v for k, v in rarities.items() if k in ids}}, additions


def register(session, actor, additions):
    for key, card in additions.items():
        session.workshop_cards[key] = card
        session.workshop_owners[key] = actor
        session.card_points[key] = card["points"]
        if card["type"] == "manifestation":
            session.manifestation_ids.add(key)
        session.card_rules[key] = {"type": card["type"], "points": card["points"],
                                   "powerCost": "".join("{"+k+"}" for k in card["symbols"]),
                                   "temperaments": [COLORS[k] for k in card["colors"]]}


def visible(payload):
    # Only use IDs surviving KKO's viewer-specific projection. Never scan free text.
    for player in payload["players"].values():
        for group in (player.get("deckDefinition") or {}).get("groups", []):
            yield from group["cardIds"]
        for zone in player["zones"].values():
            yield from zone.get("cards", [])
            for reveal in zone.get("revealed", []):
                yield reveal.get("cardId")
    for item in payload["battlefield"]:
        yield item.get("cardId")

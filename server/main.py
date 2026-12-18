"""Kartomantik Online — relay server.

Serves the static client from ../public and relays game actions over
WebSocket. It owns transport, role permissions, message dispatch and card-rule
catalog compilation. The authoritative game and assisted-rules state lives in
session.py; every broadcast is filtered for the recipient's permissions.
"""
import asyncio
import copy
import json
import logging
import math
import mimetypes
import workshop
import os
import random
import re
import sys
import time

from websockets.asyncio.server import serve
from websockets.http11 import Response
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from state_transport import StateStream, TrafficMetrics, message_cause

try:
    import sandbox  # local card sandbox: kept on the developer's machine, out of git
except ImportError:
    sandbox = None
from session import (
    Session, new_id, validate_tournament_deck,
    PRIVATE_ZONES, SHARED_ZONES, ALL_ZONES,
    TRIBUTE_SYMBOL_TEMPERAMENT,
)

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("application/manifest+json", ".webmanifest")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("kartomantik-online")
WS_TRAFFIC = TrafficMetrics(log)

PUBLIC_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "public"))
HAND_LIMIT = 7
TEMPERAMENTS = {"capricious", "choleric", "hollow", "melancholic", "phlegmatic", "transcendent", "vitreous"}
RARITIES = {"foil", "silver", "gold", "desert", "galaxy", "void", "zen", "common-glitter", "foil-glitter", "silver-glitter", "gold-glitter", "desert-glitter"}
VERSIONED_CACHE = "public, max-age=31536000, immutable"
STATIC_CACHE = "public, max-age=86400, stale-while-revalidate=604800"
STATIC_CACHE_EXTENSIONS = {".avif", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".svg", ".ttf", ".webp", ".woff", ".woff2"}


def load_card_data():
    cards = []
    for relative_path in ("cards-data.json", os.path.join("extensions", "inner-desert", "cards.json")):
        with open(os.path.join(PUBLIC_DIR, relative_path), "r", encoding="utf-8") as card_file:
            cards.extend(json.load(card_file))
    return cards


def load_card_abilities():
    with open(os.path.join(PUBLIC_DIR, "card-abilities.json"), "r", encoding="utf-8") as ability_file:
        return json.load(ability_file)


CARD_DATA = load_card_data()
CARD_ABILITIES = load_card_abilities()
CARD_POINTS = {card["id"]: int(card.get("points") or 0) for card in CARD_DATA}
CARD_LABELS = {card["id"]: f'{card.get("name") or card["id"]} ({int(card.get("collectionNumber") or 0):03d})' for card in CARD_DATA}
CARD_MANIFESTATION_IDS = {card["id"] for card in CARD_DATA if card.get("type") == "manifestation"}


def continuous_power_rules_for_card(card):
    effect = card.get("effect") or ""
    rules = []
    if "gets +1 power if there are at least 4 manifestations in the Confrontation Zone" in effect:
        rules.append({"kind": "self_min_confrontation_count", "minimum": 4, "value": 1})
    if "manifestations in Support you control get +1 power" in effect:
        rules.append({"kind": "friendly_support_flat", "value": 1})
    if "each non-token manifestation in Support you control gets +1 power for each other non-token manifestation you control in the Confrontation Zone" in effect:
        rules.append({"kind": "friendly_support_per_other_non_token_confrontation", "value": 1})
    if "Skapus is the only manifestation in Support you control, it gets +2 power" in effect:
        rules.append({"kind": "self_only_friendly_support", "value": 2})
    if "there is at least one manifestation in a stalemate, Cimba gets +1 power" in effect:
        rules.append({"kind": "self_any_stalemate", "value": 1})
    if "manifestations you control get +1 power as long as they are in the Confrontation Zone" in effect:
        rules.append({"kind": "friendly_confrontation_flat", "value": 1})
    if "it gets +1 power for each card in your hand" in effect:
        rules.append({"kind": "self_per_controller_hand_card", "value": 1})
    if "it gets +1 power for each manifestation in stalemate" in effect:
        rules.append({"kind": "self_per_stalemate_manifestation", "value": 1})
    if "it gets +1 power for each manifestation in your Limbo" in effect:
        rules.append({"kind": "self_per_controller_limbo_manifestation", "value": 1})
    if "it gets -1 power for each card in your Limbo, up to a maximum of -6" in effect:
        rules.append({"kind": "self_per_controller_limbo_card", "value": -1, "floor": -6})
    if "it gets +1 power for each manifestation in the Confrontation Zone controlled by the opponent who controls the most" in effect:
        rules.append({"kind": "self_per_opponent_confrontation_manifestation", "value": 1})
    if "gets +1 power for each manifestation controlled by opponents in the Confrontation Zone, up to a maximum of +3" in effect:
        rules.append({"kind": "self_per_opponent_confrontation_total", "value": 1, "cap": 3})
    if "it gets +1 power for each of your manifestations present in each Empathic Vessel" in effect:
        rules.append({"kind": "self_per_owned_vessel_manifestation", "value": 1})
    if "the First Manifestation you control gets +1 power for each manifestation in your Interzone" in effect:
        rules.append({"kind": "first_manifestation_per_interzone_manifestation", "value": 1})
    if re.search(r"as long as it is in the Confrontation Zone, gets \+2 power", effect) and "5 or more Wills in your Limbo" in effect:
        rules.append({"kind": "self_in_confrontation_with_five_limbo_wills", "value": 2})
    if "you control only one manifestation in the Confrontation Zone, that manifestation gets +2 power" in effect:
        rules.append({"kind": "only_friendly_confrontation_manifestation", "value": 2})
    return rules


# Wills that put Manifestations or tokens into Support (Help!, Reforging Fate,
# Twist the Soul, Consult, Mirror the Impulse, Rally, Recall the Consumed): Support Manifestations can only be played during the
# Reaction, and nothing played in the Resolution may change the confrontation
# outcome (rulings by Istallri, 13/11). The ids are
# kept inside the function: tests compile it alone from this file.
def play_phases_for_card(card):
    effect = card.get("effect") or ""
    if card.get("type") != "ephemeral_will":
        return None
    if str(card.get("id") or "").startswith((
        "mv2vad6gwrfbi1l", "z2fen73ktw8pbqz", "gu9rppos4r9ucsr", "9c7s9dn3sa5dcko",
        "72zvsiuky5ytolh", "5q6t7i5pzctbi8s", "inner-deserts-072",
    )):
        return ["confrontation_reaction"]
    if re.search(r"only during the Reaction\b", effect):
        return ["confrontation_reaction"]
    if re.search(r"only during the Resolution\b", effect):
        return ["resolution_compare", "resolution_effects", "resolution_move"]
    if re.search(r"only before the Revelation\b", effect):
        return ["confrontation_before_revelation"]
    return None


def interzone_tribute_power_for_card(card):
    effect = card.get("effect") or ""
    match = re.search(
        r"used as tribute.*?considered to have a base power of ([^\n.]+)",
        effect,
        re.IGNORECASE | re.DOTALL,
    ) or re.search(
        r"used as tribute.*?considered of base power ([^\n.]+)",
        effect,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    symbols = re.findall(r"\{[A-Z]\}", match.group(1))
    icons = re.findall(r"[🔥🌿💧🔮⚡🌈]", match.group(1))
    return len(symbols or icons) or None


def tribute_power_override_for_card(card):
    """Tribute value printed as "if X is used as tribute, it is considered to have a base power of ...".

    It applies wherever the card pays from (hand, Interzone, Limbo): Faroc-Ko keeps
    its 5 power on the field but only ever pays 2 as tribute (user ruling, 2026-10-18).
    """
    effect = card.get("effect") or ""
    match = re.search(
        r"(?:^|\n)(As long as [^,\n]+, )?if [^,\n]+ is used as tribute, it is considered "
        r"(?:to have a base power of|of base power) ([^\n.]+)\.",
        effect, re.IGNORECASE,
    )
    if not match:
        return None
    prefix = match.group(1) or ""
    if not prefix:
        condition = None
    elif "played at least 2 Wills this turn" in prefix:
        condition = "two_wills_played_this_turn"
    elif "lost a Confrontation or a Confrontation ended in a Stalemate during the previous turn" in prefix:
        condition = "lost_or_stalemate_previous_turn"
    else:
        return None
    symbols = re.findall(r"\{[A-Z]\}", match.group(2))
    icons = re.findall(r"[🔥🌿💧🔮⚡🌈]", match.group(2))
    power = len(symbols or icons)
    return {"power": power, "condition": condition} if power else None


def build_card_rules(cards, abilities_by_card):
    return {
        card["id"]: {
            "type": card.get("type"),
            "placeholder": bool(card.get("placeholder") or card.get("type") == "placeholder"),
            "cost": card.get("cost"),
            "powerCost": card.get("powerCost") or "",
            "power": card.get("power"),
            "temperaments": list(card.get("temperaments") or []),
            "tributeTemperaments": list(dict.fromkeys([
                *(card.get("temperaments") or []),
                *[
                    TRIBUTE_SYMBOL_TEMPERAMENT[symbol]
                    for symbol in re.findall(
                        r"used as tribute.*?considered of \{([A-Z])\} temperament",
                        card.get("effect") or "",
                        re.IGNORECASE | re.DOTALL,
                    )
                    if symbol in TRIBUTE_SYMBOL_TEMPERAMENT
                ],
            ])),
            "adamant": bool(re.search(
                r"(?:^|\n)Adamant\.",
                card.get("effect") or "",
            )),
            "float": bool(re.search(
                r"(?:^|;\s*|\n)Float\.",
                card.get("effect") or "",
            )),
            "persist": bool(re.search(
                r"(?:^|\n)Persist\.",
                card.get("effect") or "",
            )),
            "tributeDestination": (
                "deck_bottom"
                if "used as tribute, it is put on the bottom of its owner's deck instead of entering the Limbo"
                in (card.get("effect") or "")
                else "stalemate"
                if "used as tribute, it is put into the Stalemate Zone instead of entering the Limbo"
                in (card.get("effect") or "")
                else "graveyard"
            ),
            "shuffleWhenPutDeckBottom": (
                bool(re.search(r"put (?:at|on) the bottom of the deck, shuffle it",
                               card.get("effect") or "", re.IGNORECASE))
            ),
            "suspensionThresholds": ({
                "deck": 2,
                "graveyard": 5,
                "handImmunity": 8,
                "exile": 11,
            } if (
                "Cards that are about to enter or leave a deck due to cards or effects are Suspended instead"
                in (card.get("effect") or "")
                and "If BOB reaches 11 power or more" in (card.get("effect") or "")
            ) else {}),
            "canBeFirstManifestation": (
                "Cannot be played as First Manifestation" not in (card.get("effect") or "")
                and not re.search(r"\bcannot enter the Confrontation Zone\s*\.", card.get("effect") or "", re.IGNORECASE)
                and not re.search(
                    r"\bCan only be played as if it were a persistent Will\b",
                    card.get("effect") or "", re.IGNORECASE,
                )
            ),
            "cannotEnterConfrontation": bool(re.search(
                r"\bcannot enter the Confrontation Zone\s*\.", card.get("effect") or "", re.IGNORECASE
            )),
            "confrontationEntryLimboWills": int(next(iter(re.findall(
                r"cannot enter the Confrontation Zone unless you have at least (\d+) Wills in your Limbo",
                card.get("effect") or "", re.IGNORECASE,
            )), 0)),
            "retainsExcessEssence": bool(re.search(
                r"When used as tribute, you do not lose [^.\n]*excess essence at the end of the turn",
                card.get("effect") or "", re.IGNORECASE,
            )),
            "constructionLimitBonus": int(next(iter(re.findall(
                r"construction limit is increased by (\d+) points",
                card.get("effect") or "", re.IGNORECASE,
            )), 0)),
            "canPayTribute": not re.search(
                r"^Cannot be used (?:to pay tributes|as tribute)\.?",
                card.get("effect") or "",
                re.IGNORECASE | re.MULTILINE,
            ),
            "exileIfLeavesConfrontationByEffect": bool(re.search(
                r"would leave the Confrontation Zone due to cards or effects, exile it instead",
                card.get("effect") or "", re.IGNORECASE,
            )),
            "exiledByEffectFieldPenalty": int(next(iter(re.findall(
                r"If it is exiled this way, all Manifestations currently on the field get -(\d+) power",
                card.get("effect") or "", re.IGNORECASE,
            )), 0)),
            "playAsPersistentWill": bool(re.search(
                r"\bCan only be played as if it were a persistent Will\b",
                card.get("effect") or "",
                re.IGNORECASE,
            )),
            "canPayTributeFromInterzone": bool(re.search(
                r"\bcan be used as tribute from the Interzone\.",
                card.get("effect") or "",
                re.IGNORECASE,
            )),
            "interzoneTributePower": interzone_tribute_power_for_card(card),
            "tributePowerOverride": tribute_power_override_for_card(card),
            "canPayTributeFromLimbo": bool(re.search(
                r"\bcan be used as tribute from (?:the )?Limbo\.",
                card.get("effect") or "",
                re.IGNORECASE,
            )),
            "tributeExtraPowerLoss": int(next(iter(re.findall(
                r"used as tribute for an ephemeral Will that would reduce the power"
                r".{0,80}?by an additional -(\d+)",
                card.get("effect") or "", re.IGNORECASE | re.DOTALL,
            )), 0)),
            "playBeforeRevelation": bool(re.search(
                r"\bcan be played before the Revelation\.",
                card.get("effect") or "",
            )),
            "playPhases": play_phases_for_card(card),
            "reactionEmptyStackOnly": bool(re.search(
                r"You may only play this card during Reaction, while the Stack is empty\.",
                card.get("effect") or "",
            )),
            "endPhaseInterzonePlay": bool(re.search(
                r"^In the End Phase, [^\n]*? can be played into the Interzone\.",
                card.get("effect") or "",
                re.MULTILINE,
            )),
            "supportFromHand": bool(
                re.search(
                    r"^Support(?: from hand)?[.;]",
                    card.get("effect") or "",
                )
            ),
            "supportFromHandCondition": (
                {"kind": "opponent_support_from_interzone_this_turn"}
                if "an opponent has put a manifestation into Support from their Interzone" in (card.get("effect") or "")
                else {"kind": "opponent_will_on_stack_targets_confrontation"}
                if "an opponent controls at least one Will in the stack that targets a manifestation in the Confrontation Zone" in (card.get("effect") or "")
                else {"kind": "top_of_stack_is_will"}
                if re.search(r"As long as the top card on the Stack is a Will, you may play .{0,40} in Support from hand", card.get("effect") or "")
                else None
            ),
            "tributeSacrificePower": (
                int(_kanopo.group(1)) if (_kanopo := re.search(
                    r"you may sacrifice a Manifestation in your Interzone\. If you do, .{0,40}?base power of (\d+)",
                    card.get("effect") or "",
                )) else None
            ),
            "supportFromInterzone": bool(
                re.search(r"^Support[.;]", card.get("effect") or "")
            ),
            "supportFromStalemate": bool(re.search(
                r"can enter in Support from the Stalemate Zone",
                card.get("effect") or "",
                re.IGNORECASE,
            )),
            "playOnlyEmptyStack": (
                "can only be played while the Stack is empty"
                in (card.get("effect") or "")
            ),
            "vesselEntryRoll": bool(re.search(
                r"about to enter an Empathic Vessel, roll a D6",
                card.get("effect") or "",
                re.IGNORECASE,
            )),
            "supportWhenNoCounter": (
                (re.search(
                    r"as long as there are no (\w+) counters on it, it has Support",
                    card.get("effect") or "", re.IGNORECASE,
                ) or [None, None])[1]
            ),
            "supportCondition": next((
                ability["passiveEffect"].get("condition")
                for ability in abilities_by_card.get(card["id"], [])
                if isinstance(ability.get("passiveEffect"), dict)
                and ability["passiveEffect"].get("kind") == "conditional_support"
            ), None),
            "lossDestination": (
                "winner_interzone"
                if re.search(
                    r"loses the confrontation, the winner puts it into the Interzone under their control",
                    card.get("effect") or "",
                    re.IGNORECASE,
                )
                else "own_interzone"
                if re.search(
                    r"loses a confrontation, put it into your Interzone",
                    card.get("effect") or "",
                    re.IGNORECASE,
                )
                else None
            ),
            "supportWinDestination": (
                "exile"
                if re.search(
                    r"wins a confrontation (?:as|in) Support, exile it",
                    card.get("effect") or "",
                    re.IGNORECASE,
                )
                else None
            ),
            "continuousPowerRules": continuous_power_rules_for_card(card),
            "activatedAbilities": [
                ability for ability in abilities_by_card.get(card["id"], [])
                if not ability.get("trigger")
                and not ability.get("playPermission")
                and not ability.get("passiveEffect")
                and ability.get("action") != "play_card"
            ],
            "playedAbilities": [
                ability for ability in abilities_by_card.get(card["id"], [])
                if not ability.get("trigger") and not ability.get("playPermission") and ability.get("action") == "play_card"
            ],
            "triggeredAbilities": [
                ability for ability in abilities_by_card.get(card["id"], [])
                if ability.get("trigger")
            ],
            "playPermissions": [
                ability for ability in abilities_by_card.get(card["id"], [])
                if ability.get("playPermission")
            ],
            "passiveEffects": [
                ability.get("passiveEffect")
                for ability in abilities_by_card.get(card["id"], [])
                if isinstance(ability.get("passiveEffect"), dict)
                and ability["passiveEffect"].get("kind")
            ],
            "stackNeutralizePayment": next((ability["stackNeutralizePayment"]
                for ability in abilities_by_card.get(card["id"], []) if ability.get("stackNeutralizePayment")), None),
        }
        for card in cards
    }


CARD_RULES = build_card_rules(CARD_DATA, CARD_ABILITIES)
SANDBOX_CATALOG = sandbox.Catalog(CARD_DATA, CARD_ABILITIES, CARD_RULES) if sandbox else None


def sandbox_enabled():
    return sandbox is not None and sandbox.enabled()
CARD_ID_BY_NUMBER = {int(card.get("collectionNumber") or 0): card["id"] for card in CARD_DATA}
DEFAULT_TOURNAMENT_POLICY = {
    "bannedCardIds": [CARD_ID_BY_NUMBER[number] for number in (82, 128, 86)],
    "restrictedGroups": [{
        "id": "restricted-1",
        "name": "Restricted group 1",
        "cardIds": [CARD_ID_BY_NUMBER[number] for number in (267, 284, 281)],
    }],
}


def normalized_deck_policy(raw_policy):
    if not isinstance(raw_policy, dict):
        return copy.deepcopy(DEFAULT_TOURNAMENT_POLICY)
    banned = [card_id for card_id in dict.fromkeys(raw_policy.get("bannedCardIds") or []) if card_id in CARD_POINTS][:100]
    banned_set = set(banned)
    groups = []
    for index, raw_group in enumerate((raw_policy.get("restrictedGroups") or [])[:20]):
        if not isinstance(raw_group, dict):
            continue
        card_ids = [
            card_id for card_id in dict.fromkeys(raw_group.get("cardIds") or [])
            if card_id in CARD_POINTS and card_id not in banned_set
        ][:100]
        groups.append({
            "id": str(raw_group.get("id") or f"restricted-{index + 1}")[:40],
            "name": str(raw_group.get("name") or f"Restricted group {index + 1}")[:60],
            "cardIds": card_ids,
        })
    return {"bannedCardIds": banned, "restrictedGroups": groups}


def find_player_ws(session, player_id):
    for ws, info in connections.items():
        if info["session"] is session and info["playerId"] == player_id and info.get("role") == "player":
            return ws
    return None


def apply_manual_stack_field(session, item, data):
    """Manual play (no assisted rules): a card put "in the Stack" waits there,
    in order, until a player drags it out to resolve it. Only an explicit
    manualStack flag changes it, so other moves leave it alone."""
    if session.rules_engine.get("enabled") or "manualStack" not in data:
        return
    if data.get("manualStack"):
        item["manualStack"] = time.time()
        item["stackedOn"] = None
    else:
        item.pop("manualStack", None)


def apply_stack_fields(session, item, data):
    """Set, clear, or leave untouched an item's stackedOn relationship from a
    place_card/move_battlefield_item payload. The offset is screen-space pixels
    (never flipped for either viewer — see flipY in app.js), so the server just
    stores it opaquely; it never does the math. Returns an error message, or
    None on success.

    Three explicit outcomes, not two: callers that don't mention stacking at
    all (e.g. the "exhaust"/rotate action, which only ever sends x/y unchanged
    plus rotation) must NOT silently detach a stacked card as a side effect —
    only an explicit stackOnId (attach) or unstack flag (detach) may change it.
    """
    if data.get("stackOnId"):
        stack_on_id = data["stackOnId"]
    elif data.get("unstack"):
        item["stackedOn"] = None
        return None
    else:
        return None
    if stack_on_id == item["id"]:
        return "A card cannot stack on itself."
    anchor = session.find_battlefield_item(stack_on_id)
    if anchor is None:
        return "Stack target not found."
    if anchor.get("stackedOn"):
        return "Cannot stack on a card that is itself stacked (no chains)."
    item["stackedOn"] = stack_on_id
    item["stackOffsetX"] = float(data.get("offsetX") or 0)
    item["stackOffsetY"] = float(data.get("offsetY") or 0)
    return None


def unstack_dependents(session, removed_item_id):
    """When an anchor leaves the battlefield, whatever was stacked on it falls back
    to its own last x/y (frozen from before it was stacked — see apply_stack_fields)
    rather than staying attached to a card that no longer exists."""
    for other in session.battlefield:
        if other.get("stackedOn") == removed_item_id:
            other["stackedOn"] = None


def log_rules_triggered_actions(session, actions, caused_by_actor_id):
    for action in actions:
        session.add_log(action["controllerId"], "rules_action_triggered", {
            "actionId": action["id"],
            "label": action["label"],
            "kind": action["kind"],
            "source": action["source"],
            "target": action["target"],
            "targets": action["targets"],
            "ability": action["ability"],
            "phaseId": action["phaseId"],
            "stackDepth": len(session.rules_engine["actionStack"]),
            "causedByActorId": caused_by_actor_id,
        })


def log_rules_declared_action(session, action):
    actor_id = action['controllerId']
    session.add_log(actor_id, "rules_action_declared", {
        "actionId": action["id"],
        "label": action["label"],
        "kind": action["kind"],
        "source": action["source"],
        "target": action["target"],
        "targets": action["targets"],
        "ability": action["ability"],
        "cost": action["cost"],
        "asSupport": bool(action.get("asSupport")),
        "phaseId": action["phaseId"],
        "stackDepth": len(session.rules_engine["actionStack"]),
    })
    triggered_actions = session.queue_rules_tribute_triggers(
        action["cost"].get("tributeCardIds") or [], actor_id,
        simultaneous_action_id=action["id"],
        tribute_movements=action["cost"].get("tributeMovements") or [],
    )
    log_rules_triggered_actions(session, triggered_actions, actor_id)


async def send_rules_private_hand_reveal(session, result):
    proof = result.pop("_privateHandReveal", None)
    if not proof:
        return
    payload = {"type": "reveal", "ownerId": proof["playerId"], "zone": "hand", "cards": proof["cardIds"]}
    for other_ws, other_info in list(connections.items()):
        role = other_info.get("role", "observer" if other_info.get("isObserver") else "player")
        if other_info["session"] is session and (
            other_info.get("playerId") in proof["viewerIds"] or role in {"observer", "judge"}
        ):
            await send_to(other_ws, payload)


async def record_rules_resolution(session, result, actor_id):
    resolved = result["action"]
    session.add_log(actor_id, "rules_action_resolved", {
        "actionId": resolved["id"],
        "controllerId": resolved["controllerId"],
        "label": resolved["label"],
        "source": resolved.get("source"),
        "sourceResolution": resolved.get("sourceResolution"),
        "effectResult": resolved.get("effectResult"),
        "ongoingEffects": resolved.get("ongoingEffects") or [],
        "stackDepth": result["stackDepth"],
        "immediate": bool(resolved.get("immediate")),
    })
    log_rules_triggered_actions(
        session, result.get("triggeredActions") or [], actor_id
    )
    effect_result = resolved.get("effectResult") or {}
    proofs = list(effect_result.get("handProofs") or [])
    if not proofs and "handProof" in effect_result:
        proofs = [{
            "playerId": effect_result.get("handProofPlayerId"),
            "cardIds": list(effect_result.get("handProof") or []),
        }]
    for proof in proofs:
        proof_player_id = proof.get("playerId")
        proof_cards = list(proof.get("cardIds") or [])
        session.mark_hand_revealed(proof_player_id, proof_cards)
        session.add_log(actor_id, "reveal", {
            "ownerId": proof_player_id,
            "zone": "hand",
            "count": len(proof_cards),
            "reason": "unresolvable_hand_action",
        })
        reveal_payload = {
            "type": "reveal",
            "ownerId": proof_player_id,
            "zone": "hand",
            "cards": proof_cards,
        }
        for other_ws, other_info in list(connections.items()):
            if other_info["session"] is session:
                await send_to(other_ws, reveal_payload)

    # Publish each intermediate board and Stack before another automatic
    # resolution. Offline simulations have no viewers and need no pacing.
    if any(info["session"] is session for info in connections.values()):
        await broadcast_state(session)
        await asyncio.sleep(STACK_RESOLUTION_PAUSE_SECONDS)


STACK_RESOLUTION_PAUSE_SECONDS = 1.7


async def resolve_and_record_rules_immediates(session, actor_id):
    count = 0
    while True:
        # Also call once with no immediate on top: this releases normal
        # triggers deferred until an immediate's required choice is completed.
        results = session.resolve_rules_immediate_actions(max_actions=1)
        if not results:
            break  # A replacement choice can pause before an action resolves.
        for result in results:
            await record_rules_resolution(session, result, actor_id)
            count += 1
    return count


def log_rules_opening_sequence(session, result, caused_by_actor_id):
    opening = (result or {}).get("opening") or {}
    for player_id, count in (opening.get("draws") or {}).items():
        session.add_log(player_id, "opening_hand_draw", {"count": count})
    for player_id in opening.get("mulliganRequiredPlayerIds") or []:
        session.add_log(player_id, "rules_opening_mulligan_required", {})
    if opening.get("started"):
        session.add_log(caused_by_actor_id, "rules_match_started", {})


def log_rules_recovery_sequence(session, recovery, caused_by_actor_id):
    if not recovery:
        return
    session.add_log(caused_by_actor_id, "recovery_draw", {
        "draws": recovery.get("draws") or {},
        "handLimits": recovery.get("handLimits") or {},
    })
    for player_id in recovery.get("mulliganRequiredPlayerIds") or []:
        session.add_log(player_id, "rules_recovery_mulligan_required", {
            "turn": session.phase_tracker["turn"],
        })
    if recovery.get("outcome"):
        session.add_log(caused_by_actor_id, "rules_game_end", recovery["outcome"])

sessions: dict[str, Session] = {}  # keyed by the session's creator/player code
OBSERVER_CHAT_ROLES = {"observer", "spectator"}
connections: dict[object, dict] = {}  # websocket -> session, playerId, role, isObserver
SESSION_CLEANUP_INTERVAL_SECONDS = 60


class InvalidClientValue(ValueError):
    pass


CLIENT_FLOAT_FIELDS = {
    "copy_card": ("x", "y"),
    "place_card": ("x", "y", "rotation", "offsetX", "offsetY"),
    "move_battlefield_item": ("x", "y", "rotation", "offsetX", "offsetY"),
    "remove_strokes_in_rect": ("x0", "y0", "x1", "y1"),
    "add_token": ("x", "y"),
    "create_token_card": ("x", "y"),
    "create_essence_token": ("x", "y"),
    "move_token": ("x", "y"),
    "sandbox_run_script": ("delay",),
}
CLIENT_INT_FIELDS = {
    "draw": ("count",),
    "reveal": ("count",),
    "scry": ("count",),
    "request_hand_action": ("index",),
    "create_token_card": ("power",),
    "create_essence_token": ("count",),
    "add_counter": ("delta",),
    "roll_dice": ("count",),
    "set_score": ("value", "delta"),
}


def validate_client_numerics(data):
    """Normalize numeric client fields and reject malformed/non-finite values."""
    msg_type = data.get("type")
    try:
        for field in CLIENT_FLOAT_FIELDS.get(msg_type, ()):
            if field in data and data[field] not in (None, ""):
                value = float(data[field])
                if not math.isfinite(value):
                    raise InvalidClientValue
                data[field] = value
        for field in CLIENT_INT_FIELDS.get(msg_type, ()):
            if field in data and data[field] not in (None, ""):
                data[field] = int(data[field])
        if msg_type == "add_stroke" and "points" in data:
            points = data["points"]
            if not isinstance(points, list):
                raise InvalidClientValue
            normalized = []
            for point in points[:400]:
                if not isinstance(point, (list, tuple)) or len(point) < 2:
                    raise InvalidClientValue
                x, y = float(point[0]), float(point[1])
                if not math.isfinite(x) or not math.isfinite(y):
                    raise InvalidClientValue
                normalized.append([x, y])
            data["points"] = normalized
    except (TypeError, ValueError, OverflowError):
        raise InvalidClientValue("Invalid numeric value.") from None


def cleanup_expired_sessions():
    """Remove inactive sessions that have no live websocket connection."""
    active_sessions = {info["session"] for info in connections.values()}
    removed_codes = []
    for code, session in list(sessions.items()):
        if session not in active_sessions and session.is_expired():
            sessions.pop(code, None)
            removed_codes.append(code)
    return removed_codes


async def session_cleanup_loop():
    while True:
        await asyncio.sleep(SESSION_CLEANUP_INTERVAL_SECONDS)
        removed_codes = cleanup_expired_sessions()
        if removed_codes:
            log.info("Expired %s inactive session(s)", len(removed_codes))


def find_session_by_code(code):
    code = (code or "").strip().upper()
    if not code:
        return None, None, None
    for session in sessions.values():
        if session.mode in {"casual", "solo"}:
            if session.code_player == code:
                return session, "player", None
            if session.mode == "casual" and session.code_observer == code:
                return session, "observer", None
        else:
            role_codes = {
                session.code_player1: ("player", 0),
                session.code_player2: ("player", 1),
                session.code_spectator: ("spectator", None),
                session.code_judge: ("judge", None),
                session.code_organizer: ("organizer", None),
            }
            if code in role_codes:
                role, seat = role_codes[code]
                return session, role, seat
    return None, None, None


# ---------------------------------------------------------------- static files

SANDBOX_HEAD = (
    '<script>try{localStorage.setItem("ko_ui_beta","1")}catch(e){}</script>'
    '<link rel="stylesheet" href="/sandbox/panel.css">'
)
SANDBOX_BODY = '<script src="/sandbox/panel.js"></script>'
SANDBOX_FILES = {"/sandbox/panel.js": "panel.js", "/sandbox/panel.css": "panel.css"}


def static_response(body, content_type):
    headers = Headers()
    headers["Content-Type"] = content_type
    headers["Content-Length"] = str(len(body))
    headers["Cache-Control"] = "no-cache"
    headers["Connection"] = "close"
    return Response(200, "OK", headers, body)


def sandbox_static(path):
    """Sandbox-only routes: the panel files and the card index. None when not a sandbox path."""
    if path == "/sandbox/index.json":
        try:
            with open(os.path.join(PUBLIC_DIR, "automation-coverage.json"), "r", encoding="utf-8") as coverage_file:
                coverage = json.load(coverage_file).get("cards") or {}
        except (OSError, ValueError):
            coverage = {}
        body = encode_message({"cards": SANDBOX_CATALOG.index(coverage, sandbox.load_validation())}).encode("utf-8")
        return static_response(body, "application/json; charset=utf-8")
    if path in SANDBOX_FILES:
        with open(os.path.join(sandbox.SANDBOX_DIR, SANDBOX_FILES[path]), "rb") as panel_file:
            body = panel_file.read()
        return static_response(body, "text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
    return None


async def serve_static(path):
    versioned = "?v=" in path
    path = path.split("?", 1)[0]
    if path in ("", "/"):
        path = "/index.html"
    if sandbox_enabled():
        response = sandbox_static(path)
        if response is not None:
            return response
    safe_rel = os.path.normpath(path).lstrip("\\/")
    full_path = os.path.normpath(os.path.join(PUBLIC_DIR, safe_rel))
    # websockets' HTTP support is a thin layer meant for the WS handshake, not
    # a real static file server — it doesn't reliably handle a browser reusing
    # one keep-alive connection for a page's many sequential asset requests
    # (seen as intermittent 404s/broken images through a real proxy, never
    # locally). Forcing a fresh connection per request sidesteps that instead
    # of trying to make keep-alive work in a library not built for it.
    if not (full_path == PUBLIC_DIR or full_path.startswith(PUBLIC_DIR + os.sep)):
        return Response(403, "Forbidden", Headers([("Connection", "close")]), b"Forbidden")
    if not os.path.isfile(full_path):
        return Response(404, "Not Found", Headers([("Connection", "close")]), b"Not Found")
    with open(full_path, "rb") as f:
        body = f.read()
    if safe_rel == "index.html" and sandbox_enabled():
        body = body.replace(b"</head>", SANDBOX_HEAD.encode() + b"</head>", 1)
        body = body.replace(b"</body>", SANDBOX_BODY.encode() + b"</body>", 1)
    content_type, _ = mimetypes.guess_type(full_path)
    headers = Headers()
    headers["Content-Type"] = content_type or "application/octet-stream"
    headers["Content-Length"] = str(len(body))
    extension = os.path.splitext(full_path)[1].lower()
    if safe_rel in ("index.html", "sw.js", "manifest.webmanifest"):
        # the app shell and its service worker are always checked for a new release
        headers["Cache-Control"] = "no-cache"
    elif versioned:
        headers["Cache-Control"] = VERSIONED_CACHE
    elif extension in STATIC_CACHE_EXTENSIONS:
        headers["Cache-Control"] = STATIC_CACHE
    else:
        headers["Cache-Control"] = "no-cache"
    headers["Connection"] = "close"
    return Response(200, "OK", headers, body)


async def process_request(connection, request):
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None
    return await serve_static(request.path)


# ---------------------------------------------------------------- broadcasting

def encode_message(payload):
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


async def broadcast_state(session, *, force_ws=None):
    session.rules_auto_layout()
    stale = []
    role_counts = {
        role: sum(1 for info in connections.values() if info["session"] is session and info.get("role") == role)
        for role in ("observer", "spectator", "judge", "organizer")
    }
    role_participants = {
        role: [
            info.get("displayName") or role.title()
            for info in connections.values()
            if info["session"] is session and info.get("role") == role
        ]
        for role in ("spectator", "judge", "organizer")
    }
    for ws, info in list(connections.items()):
        if info["session"] is not session:
            continue
        view_scope = (info["playerId"], info.get("role", "player"))
        # Unreleased cards in test rooms are shown to spectators only on public reveal.
        public_view = info.get("role") == "observer" and getattr(session, "workshop_enabled", False)
        payload = session.serialize_for(None if public_view else info["playerId"],
                                        "spectator" if public_view else info.get("role", "player"))
        if info.get("supports_workshop"):
            payload["workshop"] = {
                "enabled": session.workshop_enabled,
                "available": workshop.eligible(session),
                "canToggle": workshop.eligible(session) and info.get("role") == "player"
                    and session.workshop_creator == (session.solo_controller_id or info["playerId"]),
                "locked": bool(session.workshop_cards),
            }
        payload["observerCount"] = sum(role_counts.values())
        payload["roleCounts"] = role_counts
        payload["roleParticipants"] = role_participants if info.get("role") in {"organizer", "judge"} else {}
        stream = info.setdefault("_state_stream", StateStream())
        try:
            async with stream.lock:
                # A queued broadcast from an old seat/session must not follow its new join.
                if (connections.get(ws) is not info or info["session"] is not session
                        or (info["playerId"], info.get("role", "player")) != view_scope):
                    continue
                if info.get("supports_workshop") and session.workshop_enabled:
                    sent = info.setdefault("_knownWorkshop", set())
                    fresh = {key: session.workshop_cards[key] for key in workshop.visible(payload)
                             if key in session.workshop_cards and key not in sent}
                    if fresh:
                        await ws.send(encode_message({"type": "workshop_cards", "cards": fresh}))
                        sent.update(fresh)
                wire, snapshot, revision, kind, baseline_bytes = stream.prepare(payload, force_full=ws is force_ws)
                if wire is not None:
                    await ws.send(wire)
                    stream.commit(snapshot, revision)
                WS_TRAFFIC.record(kind, len(wire.encode("utf-8")) if wire is not None else 0, baseline_bytes)
        except ConnectionClosed:
            stale.append(ws)
    for ws in stale:
        connections.pop(ws, None)


async def send_to(ws, payload):
    try:
        wire = encode_message(payload)
        info = connections.get(ws)
        if info:
            stream = info.setdefault("_state_stream", StateStream())
            async with stream.lock:
                if payload.get("type") == "joined":
                    stream.reset()
                await ws.send(wire)
        else:
            await ws.send(wire)
        WS_TRAFFIC.record("otherMessage", len(wire.encode("utf-8")))
    except ConnectionClosed:
        connections.pop(ws, None)


async def send_error(ws, message, code=None):
    payload = {"type": "error", "message": message}
    if code:
        payload["code"] = code
    await send_to(ws, payload)
    return False  # Validation failures must never drive automatic game progress.


# ---------------------------------------------------------------- action handlers

def extract_deck_card_pools(deck_json):
    deck_ids = []
    sideboard_ids = []
    for group in deck_json.get("groups", []) or []:
        kind = str(group.get("kind") or "").lower()
        if kind == "maybeboard":
            continue
        target = sideboard_ids if kind == "sideboard" else deck_ids
        for cid in group.get("cardIds", []) or []:
            if isinstance(cid, str):
                target.append(cid)
    return deck_ids, sideboard_ids


def extract_deck_card_ids(deck_json):
    """Backward-compatible main-deck helper used by older integrations."""
    return extract_deck_card_pools(deck_json)[0]


def extract_deck_card_rarities(deck_json, card_ids):
    allowed_cards = set(card_ids)
    raw = deck_json.get("cardRarities") or {}
    if not isinstance(raw, dict):
        return {}
    return {
        card_id: rarity
        for card_id, rarity in raw.items()
        if card_id in allowed_cards and rarity in RARITIES
    }


def apply_first_manifestation_validation(session, actor_id, validated):
    error, result = session.validate_first_manifestation(actor_id, validated=validated)
    if error:
        return error
    session.add_log(
        actor_id,
        "rules_first_manifestation_validated" if validated else "rules_first_manifestation_validation_cancelled",
        {
            "selectionComplete": bool(result.get("selectionComplete")),
            "revealed": bool(result.get("revealed")),
        },
    )
    for trap in result.get("trapsRevealed") or []:
        session.add_log(trap["playerId"], "rules_first_manifestation_trap", {"cardId": trap["cardId"], "delta": trap.get("delta")})
    if result["revealed"]:
        session.add_log(actor_id, "rules_first_manifestations_revealed", {})
    if result.get("selectionComplete"):
        triggered_actions = session.queue_rules_before_revelation_triggers()
        log_rules_triggered_actions(session, triggered_actions, actor_id)
    return None


async def apply_rules_pass(session, actor_id, passed=None):
    """Pass priority for a player; shared by the pass message and the auto-pass loop."""
    if session.rules_first_manifestation_active():
        return "Play and validate your first Manifestation instead of passing priority."
    if passed is not None and not isinstance(passed, bool):
        return "Priority pass state must be a boolean."
    error, result = session.pass_rules_priority(actor_id, passed=passed)
    if error:
        return error
    return await record_rules_pass_result(session, result, actor_id)


async def record_rules_pass_result(session, result, actor_id):
    """Log a completed priority operation, including one resumed after a replacement choice."""
    if result["status"] == "passed":
        session.add_log(actor_id, "rules_priority_passed", {
            "phaseId": session.current_phase_id(),
            "stackDepth": result["stackDepth"],
        })
    elif result["status"] == "cancelled":
        session.add_log(actor_id, "rules_priority_cancelled", {
            "phaseId": session.current_phase_id(),
            "stackDepth": result["stackDepth"],
        })
    elif result["status"] == "resolved":
        await record_rules_resolution(session, result, actor_id)
    elif result["status"] == "choice_required":
        pass
    else:
        if result.get("revealedItemIds"):
            session.add_log(actor_id, "rules_first_manifestations_revealed", {
                "itemIds": result["revealedItemIds"],
            })
        if result["phaseId"] == "confrontation_immediate" and not session.rules_engine["firstManifestationTriggersQueued"]:
            triggered_actions = session.queue_rules_revelation_triggers(
                defer=True
            )
            revelation_order, revelation_priority, priority_rolls = session.rules_revelation_order()
            for item_id in revelation_order:
                item = session.find_battlefield_item(item_id)
                if item and not item.get("persistedFirst") and (
                    item.get("firstAlreadyEnteredTurn") != session.phase_tracker["turn"]
                ):
                    triggered_actions.extend(session.queue_rules_battlefield_entry_triggers(
                        item["cardId"], item["ownerId"], item["id"], True,
                        defer=True,
                    ))
                    triggered_actions.extend(
                        session.queue_rules_manifestation_entry_watchers(
                            item, defer=True
                        )
                    )
                    triggered_actions.extend(
                        session.queue_rules_field_zone_entry_triggers(
                            item, "confrontation", defer=True
                        )
                    )
            if triggered_actions:
                session.queue_rules_simultaneous_actions(
                    triggered_actions,
                    priority_player_id=revelation_priority,
                )
            elif revelation_priority:
                session.rules_engine["priorityPlayerId"] = revelation_priority
            session.rules_engine["firstManifestationTriggersQueued"] = True
            log_rules_triggered_actions(session, triggered_actions, actor_id)
            await resolve_and_record_rules_immediates(session, actor_id)
            if priority_rolls:
                session.add_log(actor_id, "rules_priority_rolled", {
                    "playerId": revelation_priority, "rolls": priority_rolls,
                    "reason": "revelation_tie",
                })
        session.add_log(actor_id, "rules_phase_advanced", {
            "previousPhaseId": result["previousPhaseId"],
            "phaseId": result["phaseId"],
            "turn": result["turn"],
            "advancedMode": True,
            "expiredEffectIds": result.get("expiredEffectIds") or [],
            "expiredEssenceTokenIds": result.get("expiredEssenceTokenIds") or [],
            "readiedItemIds": result.get("readiedItemIds") or [],
            "rematchStarted": bool(result.get("rematchStarted")),
            "stateActions": result.get("phaseStateActions") or {},
        })
        log_rules_triggered_actions(
            session, result.get("beginningTriggeredActions") or [], actor_id
        )
        log_rules_triggered_actions(session, result.get("phaseTriggeredActions") or [], actor_id)
        log_rules_triggered_actions(
            session, result.get("endTriggeredActions") or [], actor_id
        )
        log_rules_triggered_actions(
            session, result.get("resolutionTriggeredActions") or [],
            actor_id,
        )
        log_rules_recovery_sequence(
            session, result.get("automaticRecovery"), actor_id
        )
        confrontation = result.get("confrontationResult")
        if confrontation and result["phaseId"] == "resolution_compare":
            winner_id = confrontation.get("winnerId")
            session.add_log(actor_id, "rules_confrontation_compared", {
                "winnerId": winner_id,
                # the winning side's cards, for the end-of-game summary
                "winnerCardIds": [
                    item["cardId"] for item in session.rules_confrontation_items(winner_id)
                    if item.get("cardId") and not item.get("isTokenCard")
                ] if winner_id and not confrontation.get("stalemate") else [],
                "loserId": confrontation.get("loserId"),
                "stalemate": confrontation.get("stalemate"),
                "reason": confrontation.get("reason"),
                "totals": confrontation.get("totals"),
                "lastTemperaments": confrontation.get("lastTemperaments"),
                "priorityPlayerId": confrontation.get("priorityPlayerId"),
                "priorityRolls": confrontation.get("priorityRolls"),
                "destroyed": confrontation.get("destroyed") or [],
            })
        elif confrontation and result["phaseId"] == "resolution_move":
            session.add_log(actor_id, "rules_confrontation_cleanup", {
                "winnerId": confrontation.get("winnerId"),
                "stalemate": confrontation.get("stalemate"),
                "captured": confrontation.get("captured") or [],
                "returned": confrontation.get("returned") or [],
                "supportExiled": confrontation.get("supportExiled") or [],
                "supportResolved": confrontation.get("supportResolved") or [],
                "persisted": confrontation.get("persisted") or [],
            })
    return None


AUTO_PASS_MESSAGE_TYPES = {
    "pass_priority", "pass_phase", "declare_rules_action", "resolve_rules_choice",
    "validate_first_manifestation", "set_rules_auto_skip", "set_rules_pass_all",
    # anything that can put a trigger on the Stack must also let a player who
    # cannot respond be passed automatically
    "place_card", "set_rules_field_zone", "move_card", "move_battlefield_item",
    "copy_card", "flip_card", "request_hand_action", "respond_hand_action",
    "play_first_manifestation_trap", "create_token_card", "toggle_limbo_recovery",
    # opening / recovery mulligans resume the game at the end of Recovery
    "mulligan", "draw_to_limit", "set_rules_ready", "set_rules_deck_confirmed", "import_deck",
}
AUTO_PASS_MAX_STEPS = 60


async def auto_advance_rules_phases(session, actor_id):
    # A peer may send a response while the current resolution is being shown.
    # Only one auto-pass driver may resume this session after that pause.
    if getattr(session, "_auto_advance_running", False):
        return 0
    session._auto_advance_running = True
    try:
        total_steps = 0
        while session.rules_engine.get("enabled") and session.phase_tracker.get("enabled"):
            batch_steps = await _auto_advance_rules_phases(session, actor_id)
            total_steps += batch_steps
            if (batch_steps < AUTO_PASS_MAX_STEPS or session.ended
                    or session.rules_engine.get("pendingChoice")):
                break
            if (not session.rules_engine.get("actionStack")
                    and session.rules_auto_pass_player() is None):
                break
            # The budget is a cooperative yield, not a request for another
            # player message. Keep one driver and recheck responses next batch.
            await asyncio.sleep(0)
        return total_steps
    finally:
        session._auto_advance_running = False


async def _auto_advance_rules_phases(session, actor_id):
    """Pass priority for players with nothing to do, until someone can act."""
    steps = 0
    automatic_resolutions = 0
    first_phase = session.current_phase_id()
    first_turn = session.phase_tracker["turn"]
    while steps < AUTO_PASS_MAX_STEPS:
        stack = session.rules_engine.get("actionStack") or []
        if (not session.ended and stack and stack[-1].get("immediate")
                and not session.rules_engine.get("pendingChoice")):
            immediate_count = await resolve_and_record_rules_immediates(session, actor_id)
            # A replacement-order choice may pause before the first resolution.
            count = max(1, immediate_count)
            steps += count
            automatic_resolutions += count
            continue
        if session.rules_top_action_has_no_valid_targets():
            result = session.resolve_rules_top_action()
            if not result or result.get("status") != "resolved":
                break
            session.rules_engine["priorityPasses"] = []
            await record_rules_resolution(session, result, actor_id)
            steps += 1
            automatic_resolutions += 1
            continue
        player_id = session.rules_auto_pass_player()
        if player_id is None:
            break
        error = await apply_rules_pass(session, player_id, None)
        if error:
            break
        steps += 1
    if steps > automatic_resolutions:
        session.add_log(actor_id, "rules_auto_passed", {
            "steps": steps - automatic_resolutions, "fromPhaseId": first_phase, "fromTurn": first_turn,
            "phaseId": session.current_phase_id(), "turn": session.phase_tracker["turn"],
        })
    return steps


RULES_CONTEXT_MESSAGE_TYPES = {"declare_rules_action", "pass_priority", "pass_phase"}


def rules_command_context_matches(session, context):
    if (not isinstance(context, dict)
            or not {"turn", "phaseId", "topActionId"}.issubset(context)
            or type(context.get("turn")) is not int):
        return False
    stack = session.rules_engine.get("actionStack") or []
    return (context["turn"] == session.phase_tracker["turn"]
            and context["phaseId"] == session.current_phase_id()
            and context["topActionId"] == (stack[-1]["id"] if stack else None))


async def handle_message(ws, info, data):
    session = info["session"]
    requested_actor_id = data.get("actingPlayerId")
    controlled_player_ids = info.get("controlledPlayerIds") or [info["playerId"]]
    if requested_actor_id is not None:
        if session.mode != "solo" or requested_actor_id not in controlled_player_ids:
            return await send_error(ws, "You cannot act for that player.")
        actor_id = requested_actor_id
    else:
        actor_id = info["playerId"]
    info["_lastActorId"] = actor_id
    if data.get("type") == "request_state":
        await broadcast_state(session, force_ws=ws)
        return False
    role = info.get("role", "observer" if info.get("isObserver") else "player")
    is_observer = role != "player"
    msg_type = data.get("type")

    if str(msg_type or "").startswith("sandbox_"):
        return await handle_sandbox_message(ws, info, data)

    if session.ended and msg_type not in {
        "chat_message", "leave_session", "request_log", "reset_board",
    }:
        return await send_error(ws, "The game has already ended.")

    if (role == "player" and session.rules_engine.get("enabled")
            and msg_type in RULES_CONTEXT_MESSAGE_TYPES and "rulesContext" in data
            and not rules_command_context_matches(session, data["rulesContext"])):
        await send_error(ws, "The phase or Stack has changed. Review the table and try again.", code="rules_context_changed")
        await broadcast_state(session)
        return False  # A rejected old intent must not start another auto-pass loop.

    if session.mode == "tournament" and role == "player":
        lobby_messages = {"import_deck", "set_activity", "chat_message", "leave_session", "request_log"}
        ended_messages = {"chat_message", "leave_session", "request_log"}
        if session.status == "lobby" and msg_type not in lobby_messages:
            return await send_error(ws, "The tournament match has not started yet.")
        if session.status == "ended" and msg_type not in ended_messages:
            return await send_error(ws, "The tournament match has ended.")
        search_followup_actions = {
            "draw", "draw_to_limit", "mulligan", "pass_phase", "pass_priority",
            "declare_rules_action", "move_card", "place_card",
            "copy_card", "reorder", "reveal", "scry", "request_hand_action", "respond_hand_action",
            "resolve_rules_choice",
        }
        if session.status == "active" and msg_type in search_followup_actions:
            for alert in session.escalate_pending_searches(actor_id, msg_type):
                session.add_log(actor_id, "search_without_shuffle", {
                    "ownerId": alert["ownerId"], "zone": alert["zone"], "followupAction": msg_type,
                })

    if (
        role == "player"
        and session.status == "active"
        and session.rules_pregame_active()
    ):
        pregame_messages = {
            "import_deck", "set_rules_deck_confirmed", "draw_to_limit", "mulligan", "set_rules_ready",
            "set_activity", "chat_message", "leave_session", "request_log",
            "reset_board", "concede",
        }
        if msg_type not in pregame_messages:
            return await send_error(ws, "Finish the opening-hand setup before playing.")

    if (
        role == "player"
        and session.status == "active"
        and session.rules_recovery_mulligan_active()
    ):
        recovery_mulligan_messages = {
            "mulligan", "set_activity", "chat_message", "leave_session", "request_log",
            "reset_board", "set_rules_pass_all", "set_rules_auto_skip", "concede",
        }
        if msg_type not in recovery_mulligan_messages:
            return await send_error(ws, "Complete the required Recovery Mulligan before playing.")

    if (
        role == "player"
        and session.status == "active"
        and session.rules_engine["enabled"]
        and session.rules_engine.get("pendingChoice")
    ):
        # options that only change how the engine passes for a player (turning
        # "pass everything" off, auto-skip) stay open while anyone decides
        pending_choice_messages = {
            "resolve_rules_choice", "set_activity", "chat_message",
            "spend_counter_essence",
            "leave_session", "request_log", "reset_board",
            "set_rules_pass_all", "set_rules_auto_skip", "concede",
        }
        if msg_type not in pending_choice_messages:
            return await send_error(ws, "Complete the required card choice before playing.")

    if msg_type == "set_workshop":
        if (is_observer or not workshop.eligible(session) or
                session.workshop_creator != (session.solo_controller_id or actor_id)):
            return await send_error(ws, "Only the creator of a manual table can enable custom cards.")
        if session.workshop_cards or type(data.get("enabled")) is not bool:
            return await send_error(ws, "Custom card mode is locked for this table.")
        if data["enabled"] and any(peer["session"] is session and not peer.get("supports_workshop")
                                   for peer in connections.values()):
            return await send_error(ws, "All participants must reload KartomantiK Online before enabling custom cards.", code="workshop_update")
        session.workshop_enabled = data["enabled"]
        session.touch()
        await broadcast_state(session)
        return False

    if msg_type == "import_deck":
        if is_observer:
            return await send_error(ws, "Observers cannot import a deck.")
        deck_setup_open = session.rules_engine["enabled"] and session.rules_pregame_active()
        if session.mode == "tournament" and session.status != "lobby" and not deck_setup_open:
            return await send_error(ws, "Tournament decks are locked once the match starts.")
        player = session.players.get(actor_id)
        if player is None:
            return await send_error(ws, "Unknown player.")
        confirmed_ids = session.rules_engine.get("deckConfirmedPlayerIds", [])
        if session.rules_engine["enabled"] and len(session.players) >= 2 and all(pid in confirmed_ids for pid in session.players):
            return await send_error(ws, "Decks are locked after both players validate.")
        try:
            deck_json, new_cards = workshop.prepare(session, actor_id, data.get("deck") or {}, CARD_POINTS)
        except (ValueError, TypeError) as exc:
            return await send_error(ws, str(exc))
        card_ids, sideboard_ids = extract_deck_card_pools(deck_json)
        should_validate = session.mode == "tournament" or session.ban_list_enabled or bool(data.get("confirmDeck"))
        if should_validate:
            validation_error = validate_tournament_deck(
                card_ids, sideboard_ids, session.card_points | {key: value["points"] for key, value in new_cards.items()},
                session.tournament_policy if session.ban_list_enabled else None,
                CARD_LABELS,
                limit_bonus=sum(
                    int(CARD_RULES.get(card_id, {}).get("constructionLimitBonus") or 0)
                    for card_id in card_ids
                ),
            )
            if validation_error:
                return await send_error(ws, validation_error)
        workshop.register(session, actor_id, new_cards)
        card_rarities = extract_deck_card_rarities(deck_json, card_ids + sideboard_ids)
        reset_own_board = bool(data.get("resetOwnBoard"))
        random.shuffle(card_ids)
        session.forget_revealed_hand(actor_id)
        if reset_own_board:
            session.replace_player_deck(
                actor_id, card_ids, sideboard_ids, card_rarities, copy.deepcopy(deck_json)
            )
        else:
            player["zones"]["deck"] = card_ids
            player["zones"]["hand"] = []
            player["zones"]["graveyard"] = []
            player["zones"]["exile"] = []
            player["zones"]["receptacle"] = []
            player["zoneOwners"] = {zone: {} for zone in ALL_ZONES}
            player["zoneOwners"]["deck"] = {card_id: actor_id for card_id in card_ids}
            player["cardRarities"] = card_rarities
            player["sideboard"] = sideboard_ids
            player["deckDefinition"] = copy.deepcopy(deck_json)
            player["score"] = 0
        session.add_log(actor_id, "import_deck", {"count": len(card_ids)})
        session.reset_rules_pregame_player(actor_id)
        if data.get("confirmDeck"):
            if session.rules_engine["enabled"]:
                error, result = session.set_rules_deck_confirmed(actor_id, True)
                if error:
                    return await send_error(ws, error)
                session.add_log(actor_id, "rules_deck_confirmed", {})
                log_rules_opening_sequence(session, result, actor_id)
            elif session.mode in {"casual", "solo"}:
                error, result = session.confirm_casual_deck(actor_id, HAND_LIMIT)
                if error:
                    return await send_error(ws, error)
                session.add_log(actor_id, "rules_deck_confirmed", {})
                for opening_player_id, count in result["draws"].items():
                    session.add_log(opening_player_id, "opening_hand_draw", {"count": count})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "copy_card":
        error, item = session.copy_card(
            actor_id, is_observer, item_id=data.get("itemId"),
            source_owner=data.get("fromOwnerId"), source_zone=data.get("fromZone"),
            card_id=data.get("cardId"), x=data.get("x"), y=data.get("y"),
        )
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "copy_card", {"itemId": item["id"], "cardId": item["cardId"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "draw":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        player = session.players.get(actor_id)
        if player is None:
            return await send_error(ws, "Unknown player.")
        count = max(1, min(int(data.get("count") or 1), 50))
        drawn = []
        hand_before = len(player["zones"]["hand"])
        for _ in range(min(count, len(player["zones"]["deck"]))):
            card_id = player["zones"]["deck"][0]
            error, _ = session.move_zone_card(actor_id, "deck", actor_id, "hand", card_id, "bottom")
            if error:
                return await send_error(ws, error)
            drawn.append(card_id)
        session.move_new_hand_cards_left(actor_id, hand_before)
        session.add_log(actor_id, "draw", {"count": len(drawn)})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "draw_to_limit":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        player = session.players.get(actor_id)
        if player is None:
            return await send_error(ws, "Unknown player.")
        if session.rules_engine["enabled"]:
            is_opening_draw = (
                session.phase_tracker["turn"] == 1
                and session.current_phase_id() == "recovery_start"
            )
            if is_opening_draw:
                error, result = session.draw_opening_hand(actor_id, HAND_LIMIT)
                if error:
                    return await send_error(ws, error)
                session.add_log(actor_id, "opening_hand_draw", {"count": result["count"]})
            else:
                error, result = session.resolve_recovery_draw(HAND_LIMIT)
                if error:
                    return await send_error(ws, error)
                log_rules_recovery_sequence(session, result, actor_id)
        else:
            needed = max(0, HAND_LIMIT - len(player["zones"]["hand"]))
            drawn = []
            hand_before = len(player["zones"]["hand"])
            for _ in range(min(needed, len(player["zones"]["deck"]))):
                card_id = player["zones"]["deck"][0]
                error, _ = session.move_zone_card(actor_id, "deck", actor_id, "hand", card_id, "bottom")
                if error:
                    return await send_error(ws, error)
                drawn.append(card_id)
            session.move_new_hand_cards_left(actor_id, hand_before)
            session.add_log(actor_id, "draw_to_limit", {"count": len(drawn)})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "mulligan":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        player = session.players.get(actor_id)
        if player is None:
            return await send_error(ws, "Unknown player.")
        session.forget_revealed_hand(actor_id)
        if session.rules_engine["enabled"]:
            recovery_mulligan = session.rules_recovery_mulligan_active()
            if recovery_mulligan:
                error, result = session.mulligan_recovery_hand(actor_id, HAND_LIMIT)
            else:
                error, result = session.mulligan_opening_hand(actor_id, HAND_LIMIT)
            if error:
                return await send_error(ws, error)
            session.add_log(actor_id, "mulligan", result)
            if result["outcome"]:
                loser_ids = result["outcome"].get("loserIds") or []
                log_actor_id = loser_ids[0] if len(loser_ids) == 1 else actor_id
                session.add_log(
                    log_actor_id,
                    "rules_recovery_defeat" if recovery_mulligan else "rules_opening_defeat",
                    result["outcome"],
                )
            elif recovery_mulligan and result["resumed"]:
                session.add_log(actor_id, "rules_recovery_resumed", {
                    "turn": session.phase_tracker["turn"],
                })
            elif not recovery_mulligan and result["started"]:
                session.add_log(actor_id, "rules_match_started", {})
        else:
            while player["zones"]["hand"]:
                card_id = player["zones"]["hand"][0]
                error, _ = session.move_zone_card(actor_id, "hand", actor_id, "deck", card_id, "bottom")
                if error:
                    return await send_error(ws, error)
            random.shuffle(player["zones"]["deck"])
            drawn = []
            for _ in range(min(HAND_LIMIT, len(player["zones"]["deck"]))):
                card_id = player["zones"]["deck"][0]
                error, _ = session.move_zone_card(actor_id, "deck", actor_id, "hand", card_id, "bottom")
                if error:
                    return await send_error(ws, error)
                drawn.append(card_id)
            session.add_log(actor_id, "mulligan", {"count": len(drawn)})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_rules_deck_confirmed":
        if is_observer:
            return await send_error(ws, "Observers cannot validate player decks.")
        confirmed = data.get("confirmed", True)
        if not isinstance(confirmed, bool):
            return await send_error(ws, "Deck validation state must be a boolean.")
        error, result = session.set_rules_deck_confirmed(actor_id, confirmed)
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_deck_confirmed" if confirmed else "rules_deck_unconfirmed", {})
        if confirmed:
            log_rules_opening_sequence(session, result, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_rules_pass_all":
        if is_observer:
            return await send_error(ws, "Observers cannot pass priority.")
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            return await send_error(ws, "The option must be a boolean.")
        error, result = session.set_rules_pass_all(actor_id, enabled)
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_pass_all_changed", result)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_rules_auto_skip":
        if is_observer:
            return await send_error(ws, "Observers cannot change game options.")
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            return await send_error(ws, "The option must be a boolean.")
        error, result = session.set_rules_auto_skip(actor_id, enabled)
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_auto_skip_changed", result)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_rules_ready":
        if is_observer:
            return await send_error(ws, "Observers cannot confirm player readiness.")
        error, result = session.set_rules_ready(actor_id)
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_player_ready", {})
        if result["started"]:
            session.add_log(actor_id, "rules_match_started", {})
        session.touch()
        await broadcast_state(session)

    elif msg_type in ("shuffle", "reorder", "reveal"):
        owner_id = data.get("ownerId") or actor_id
        zone = data.get("zone")
        if zone not in ALL_ZONES:
            return await send_error(ws, "Unknown zone.")
        player = session.players.get(owner_id)
        if player is None:
            return await send_error(ws, "Unknown player.")

        if msg_type == "reveal":
            # only the owner can choose to reveal their own zone; shared zones are already visible
            if zone in PRIVATE_ZONES and (is_observer or actor_id != owner_id):
                return await send_error(ws, "Only the owner can reveal this zone.")
            zone_cards = player["zones"][zone]
            requested_card_id = data.get("cardId")
            count = data.get("count")
            if requested_card_id:
                if requested_card_id not in zone_cards:
                    return await send_error(ws, "Card not found in that zone.")
                cards_to_reveal = [requested_card_id]
            elif count:
                cards_to_reveal = zone_cards[: max(1, min(int(count), 10))]
            else:
                cards_to_reveal = list(zone_cards)
            session.add_log(actor_id, "reveal", {"ownerId": owner_id, "zone": zone, "count": len(cards_to_reveal)})
            if zone == "hand":
                session.mark_hand_revealed(owner_id, cards_to_reveal)
            session.touch()
            reveal_payload = {
                "type": "reveal",
                "ownerId": owner_id,
                "zone": zone,
                "cards": cards_to_reveal,
            }
            for other_ws, other_info in list(connections.items()):
                if other_info["session"] is session:
                    await send_to(other_ws, reveal_payload)
            if zone == "hand":
                await broadcast_state(session)
            return

        if not session.can_act_on_zone(actor_id, is_observer, owner_id, zone):
            return await send_error(ws, "You cannot act on this zone.")

        if msg_type == "shuffle":
            hand_entries = list(session.rules_hand_card_entries(owner_id)) if zone == "hand" and session.rules_engine.get("enabled") else None
            vessel_entries = list(session.rules_vessel_card_entries(owner_id)) if zone == "receptacle" and session.rules_engine.get("enabled") else None
            random.shuffle(player["zones"][zone])
            if hand_entries is not None:
                session.rules_reorder_hand_entries(owner_id, hand_entries)
            if vessel_entries is not None:
                session.rules_reorder_vessel_entries(owner_id, vessel_entries)
            session.add_log(actor_id, "shuffle", {"ownerId": owner_id, "zone": zone})
            resolved_search = session.resolve_search(actor_id, owner_id, zone)
            if resolved_search:
                session.add_log(actor_id, "search_followed_by_shuffle", {"ownerId": owner_id, "zone": zone})
        else:  # reorder
            order = data.get("order") or []
            current = player["zones"][zone]
            if sorted(order) != sorted(current):
                return await send_error(ws, "Reorder must be a permutation of the current zone.")
            hand_entries = list(session.rules_hand_card_entries(owner_id)) if zone == "hand" and session.rules_engine.get("enabled") else None
            vessel_entries = list(session.rules_vessel_card_entries(owner_id)) if zone == "receptacle" and session.rules_engine.get("enabled") else None
            player["zones"][zone] = order
            if hand_entries is not None:
                session.rules_reorder_hand_entries(owner_id, hand_entries)
            if vessel_entries is not None:
                session.rules_reorder_vessel_entries(owner_id, vessel_entries)
            session.add_log(actor_id, "reorder", {"ownerId": owner_id, "zone": zone})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "scry":
        # private peek at the top N cards of your own deck: sent only back to the
        # requester, never broadcast, so it can't be used as a live info leak.
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        player = session.players.get(actor_id)
        if player is None:
            return await send_error(ws, "Unknown player.")
        count = max(1, min(int(data.get("count") or 1), 10))
        cards = player["zones"]["deck"][:count]
        session.add_log(actor_id, "scry", {"count": len(cards)})
        session.touch()
        await send_to(ws, {"type": "scry_result", "cards": cards})

    elif msg_type == "request_hand_action":
        # asking to see someone else's hand only ever gets you a live COUNT
        # (see can_view_zone) — this lets you point at "the card in slot i" and
        # ask its owner to discard/show it, but they must explicitly agree
        # before anything happens; we never resolve it to a cardId ourselves.
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        target_id = data.get("targetPlayerId")
        action = data.get("action")
        if action not in ("discard", "show"):
            return await send_error(ws, "Unknown hand action.")
        if target_id == actor_id or target_id not in session.players:
            return await send_error(ws, "Invalid target player.")
        try:
            index = int(data.get("index"))
        except (TypeError, ValueError):
            return await send_error(ws, "Invalid card index.")
        target_hand = session.players[target_id]["zones"]["hand"]
        if index < 0 or index >= len(target_hand):
            return await send_error(ws, "That card no longer exists.")
        request_id = new_id()
        session.pending_hand_requests[request_id] = {
            "requesterId": actor_id, "targetId": target_id, "index": index, "action": action,
            # the card at that place now: the hand may change before the answer
            "cardId": target_hand[index],
        }
        requester = session.players.get(actor_id)
        target_ws = find_player_ws(session, target_id)
        if target_ws is not None:
            # naming the card here is safe: it only ever goes to the target,
            # about a card that's already theirs
            await send_to(target_ws, {
                "type": "hand_action_request", "requestId": request_id,
                "fromPlayerId": actor_id, "fromName": requester["name"] if requester else actor_id,
                "action": action, "cardId": target_hand[index],
            })

    elif msg_type == "respond_hand_action":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        pending = session.pending_hand_requests.pop(data.get("requestId"), None)
        if pending is None or pending["targetId"] != actor_id:
            return await send_error(ws, "That request is no longer valid.")
        requester_ws = find_player_ws(session, pending["requesterId"])
        if not data.get("accepted"):
            if requester_ws is not None:
                actor = session.players.get(actor_id)
                await send_to(requester_ws, {"type": "hand_action_declined", "byName": actor["name"] if actor else actor_id})
            return
        player = session.players.get(actor_id)
        hand = player["zones"]["hand"] if player else []
        card_id = pending.get("cardId")
        if player is None or card_id not in hand:
            if requester_ws is not None:
                await send_to(requester_ws, {"type": "hand_action_failed"})
            return
        requester_name = (session.players.get(pending["requesterId"]) or {}).get("name") or pending["requesterId"]
        if pending["action"] == "discard":
            error, _ = session.move_zone_card(actor_id, "hand", actor_id, "graveyard", card_id)
            if error:
                return await send_error(ws, error)
            session.add_log(actor_id, "move_card", {
                "fromOwnerId": actor_id, "fromZone": "hand", "toOwnerId": actor_id, "toZone": "graveyard",
                "position": "top", "cardId": card_id, "requestedBy": requester_name,
            })
            session.touch()
            await broadcast_state(session)
        else:  # show
            session.add_log(actor_id, "reveal", {"ownerId": actor_id, "zone": "hand", "count": 1, "requestedBy": requester_name})
            session.mark_hand_revealed(actor_id, [card_id])
            session.touch()
            reveal_payload = {"type": "reveal", "ownerId": actor_id, "zone": "hand", "cards": [card_id]}
            for other_ws, other_info in list(connections.items()):
                if other_info["session"] is session:
                    await send_to(other_ws, reveal_payload)
            await broadcast_state(session)

    elif msg_type == "resolve_rules_choice":
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot resolve card choices.")
        previous_choice_id = (session.rules_engine.get("pendingChoice") or {}).get("id")
        error, result = session.resolve_rules_choice(
            actor_id, data.get("choiceId"), data.get("cardIds"),
            option=data.get("option"), item_id=data.get("itemId"),
            placement=data.get("placement"), targets=data.get("targets"),
            transcendent_payment=data.get("transcendentPayment"),
        )
        if error:
            await send_error(ws, error)
            # Some obsolete choices are deliberately cancelled by their
            # resolver. Publish that cancellation instead of leaving every
            # client displaying a choice that the server no longer accepts.
            current_choice_id = (session.rules_engine.get("pendingChoice") or {}).get("id")
            if current_choice_id != previous_choice_id:
                session.touch()
                await broadcast_state(session)
                return  # A real cancellation can resume the suspended sequence.
            return False
        await send_rules_private_hand_reveal(session, result)
        for declared in result.pop("_declaredActions", []):
            log_rules_declared_action(session, declared)
        for completed in result.pop("_resolvedActions", []):
            await record_rules_resolution(session, completed, actor_id)
        for completed in result.pop("_priorityResults", []):
            await record_rules_pass_result(session, completed, actor_id)
        triggered_actions = result.pop("triggeredActions", [])
        session.add_log(actor_id, "rules_choice_resolved", result)
        log_rules_triggered_actions(session, triggered_actions, actor_id)
        session.flush_rules_deferred_simultaneous_actions()
        await resolve_and_record_rules_immediates(session, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "move_card":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        from_owner = data.get("fromOwnerId") or actor_id
        to_owner = data.get("toOwnerId") or actor_id
        from_zone = data.get("fromZone")
        to_zone = data.get("toZone")
        card_id = data.get("cardId")
        if from_zone not in ALL_ZONES or to_zone not in ALL_ZONES:
            return await send_error(ws, "Unknown zone.")
        if not session.can_act_on_zone(actor_id, is_observer, from_owner, from_zone):
            return await send_error(ws, "You cannot act on the source zone.")
        if not session.can_act_on_zone(actor_id, is_observer, to_owner, to_zone):
            return await send_error(ws, "You cannot act on the destination zone.")
        from_player = session.players.get(from_owner)
        to_player = session.players.get(to_owner)
        if from_player is None or to_player is None:
            return await send_error(ws, "Unknown player.")
        if data.get("random"):
            if not from_player["zones"][from_zone]:
                return await send_error(ws, "That zone is empty.")
            card_id = random.choice(from_player["zones"][from_zone])
            if data.get("toCardOwner"):
                # a random discard goes to the Limbo of whoever owns the card
                to_owner = session.card_owner_in_zone(from_owner, from_zone, card_id) or from_owner
                to_player = session.players.get(to_owner)
                if to_player is None or not session.can_act_on_zone(actor_id, is_observer, to_owner, to_zone):
                    return await send_error(ws, "You cannot act on the destination zone.")
        elif not card_id:
            # no card specified: take the top/front card (e.g. "discard top of deck")
            if not from_player["zones"][from_zone]:
                return await send_error(ws, "That zone is empty.")
            card_id = from_player["zones"][from_zone][0]
        position = data.get("position") or "top"
        error, card_owner_id = session.move_zone_card(from_owner, from_zone, to_owner, to_zone, card_id, position)
        if error:
            return await send_error(ws, error)
        move_details = {
            "fromOwnerId": from_owner, "fromZone": from_zone,
            "toOwnerId": to_owner, "toZone": to_zone, "position": position,
            "cardOwnerId": card_owner_id,
        }
        # only name the card in the log when doing so doesn't leak a private
        # zone's contents — safe whenever either side is already public
        if from_zone in SHARED_ZONES or to_zone in SHARED_ZONES:
            move_details["cardId"] = card_id
        session.add_log(actor_id, "move_card", move_details)
        triggered_actions = session.queue_rules_zone_entry_triggers(
            card_id, card_owner_id, to_owner, to_zone
        )
        log_rules_triggered_actions(session, triggered_actions, actor_id)
        await resolve_and_record_rules_immediates(session, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "place_card":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        source_container_id = data.get("ownerId") or actor_id
        from_zone = data.get("fromZone")
        card_id = data.get("cardId")
        manual_bypass = bool(data.get("manualBypass"))
        if from_zone not in ALL_ZONES:
            return await send_error(ws, "Unknown zone.")
        if not session.can_act_on_zone(actor_id, is_observer, source_container_id, from_zone):
            return await send_error(ws, "You cannot act on this zone.")
        source_player = session.players.get(source_container_id)
        if source_player is None or card_id not in source_player["zones"][from_zone]:
            return await send_error(ws, "Card not found in that zone.")
        reservation_error = session.rules_source_reservation_error(source_container_id, from_zone, card_id)
        if reservation_error:
            return await send_error(ws, reservation_error)
        card_owner_id = session.card_owner_in_zone(source_container_id, from_zone, card_id)
        owner_player = session.players.get(card_owner_id)
        if owner_player is None:
            return await send_error(ws, "Card owner is no longer in the session.")
        if manual_bypass and (
            source_container_id != actor_id or from_zone != "hand"
        ):
            return await send_error(
                ws, "Manual play is only available for your Hand."
            )
        if manual_bypass:
            zone_play_permission = None
        else:
            permission_error, zone_play_permission = session.rules_zone_play_permission(
                actor_id, source_container_id, from_zone, card_id
            )
            if permission_error:
                return await send_error(ws, permission_error)
        deck_top_play = bool(
            not manual_bypass and from_zone == "deck" and source_container_id == actor_id
            and session.rules_uncovered_deck_top(actor_id) == card_id
            and card_id in session.manifestation_ids
        )
        if (
            session.rules_engine["enabled"] and not manual_bypass
            and from_zone != "hand" and not deck_top_play
            and zone_play_permission is None
        ):
            # beta: a card leaves the Limbo, Deck, Vessel or Exile only through the engine, never by a drag
            return await send_error(ws, "In assisted rules, this card can only leave that zone through its effect.")
        first_manifestation = (
            False if manual_bypass
            else session.rules_first_manifestation_active()
        )
        if first_manifestation and (source_container_id != actor_id or (from_zone != "hand" and not deck_top_play)):
            return await send_error(ws, "Choose your first Manifestation from your hand.")
        if first_manifestation and not session.rules_card_can_be_first_manifestation(card_id, actor_id):
            return await send_error(ws, "Your first play must be a Manifestation.")
        if (
            (from_zone == "hand" or deck_top_play)
            and not first_manifestation
            and not manual_bypass
        ):
            restriction_error = session.rules_card_play_restriction_error(actor_id, card_id)
            if restriction_error:
                return await send_error(ws, restriction_error)
            support_error = session.rules_support_from_hand_error(actor_id, card_id)
            if support_error:
                return await send_error(ws, support_error)
        face_up = False if first_manifestation else (
            True if zone_play_permission else bool(data.get("faceUp", True))
        )
        if not manual_bypass:
            trigger_target_error = session.rules_trigger_target_error(
                card_id, "enters_field", data.get("triggerTargetPlayerId"), face_up=face_up,
                trigger_targets=data.get("triggerTargets"), controller_id=actor_id,
            )
            if trigger_target_error:
                return await send_error(ws, trigger_target_error)
        will_enter_support = bool(
            zone_play_permission
            or (
                session.rules_engine["enabled"] and not first_manifestation
                and card_id in session.manifestation_ids and (from_zone == "hand" or deck_top_play)
                and session.current_phase_id() == "confrontation_reaction"
            )
        )
        if (
            will_enter_support
            and session.rules_engine["enabled"]
            and not manual_bypass
        ):
            return await send_error(ws, "A Support play must be declared on the Stack.")
        if will_enter_support and not manual_bypass:
            trigger_target_error = session.rules_trigger_target_error(
                card_id, "enters_support", face_up=face_up,
                trigger_targets=data.get("triggerTargets"), controller_id=actor_id,
            )
            if trigger_target_error:
                return await send_error(ws, trigger_target_error)
        item = {
            "id": new_id(),
            "ownerId": card_owner_id,
            "cardId": card_id,
            "x": float(data.get("x") or 0),
            "y": float(data.get("y") or 0),
            "faceUp": face_up,
            "rotation": float(data.get("rotation") or 0),
            "counters": {},
            "rarity": owner_player.get("cardRarities", {}).get(card_id),
            "stackedOn": None,
        }
        stack_error = apply_stack_fields(session, item, data)
        if stack_error:
            return await send_error(ws, stack_error)
        apply_manual_stack_field(session, item, data)
        first_manifestation_error = (
            None if manual_bypass
            else session.register_first_manifestation(actor_id, item)
        )
        if first_manifestation_error:
            return await send_error(ws, first_manifestation_error)
        if zone_play_permission:
            if zone_play_permission.get("temperamentOverride"):
                item["temperamentOverride"] = zone_play_permission["temperamentOverride"]
            if zone_play_permission.get("winAsSupportDestination") == "exile":
                item["supportWinDestination"] = "exile"
            session.mark_rules_support_entry(item)
        elif (
            session.rules_engine["enabled"]
            and not first_manifestation
            and card_id in session.manifestation_ids
        ):
            if (from_zone == "hand" or deck_top_play) and session.current_phase_id() == "confrontation_reaction":
                session.mark_rules_support_entry(item)
            elif session.current_phase_group() == "confrontation":
                session.mark_rules_confrontation_entry(item)
            else:
                item["fieldZone"] = "interzone"
                session.apply_rules_interzone_entry_penalty(item)
        session.take_zone_card(source_container_id, from_zone, card_id)
        if zone_play_permission:
            session.consume_rules_zone_play_permission(zone_play_permission["id"])
        session.battlefield.append(item)
        place_details = {"ownerId": card_owner_id, "sourceContainerId": source_container_id, "fromZone": from_zone, "itemId": item["id"], "faceUp": item["faceUp"]}
        if item.get("isSupport"):
            place_details["asSupport"] = item.get("isSupport", False)
        if zone_play_permission:
            place_details["temperamentOverride"] = item.get("temperamentOverride")
        if item["faceUp"]:
            place_details["cardId"] = card_id
        if manual_bypass:
            place_details["manualBypass"] = True
        session.add_log(actor_id, "place_card", place_details)
        triggered_actions = []
        # A First Manifestation is validated as soon as it is dropped. One played
        # after the opponent's arrives face up; its entry triggers are queued at the Revelation.
        revealed_first = bool(first_manifestation and item["faceUp"] and not manual_bypass)
        if first_manifestation and not manual_bypass:
            # Dropping the First Manifestation is its validation.
            apply_first_manifestation_validation(session, actor_id, True)
        if not manual_bypass and not revealed_first:
            triggered_actions.extend(
                session.queue_rules_battlefield_entry_triggers(
                    card_id, card_owner_id, item["id"], item["faceUp"],
                    target_player_id=data.get("triggerTargetPlayerId"),
                    event_targets=data.get("triggerTargets"),
                    defer=True,
                )
            )
            if item.get("isSupport"):
                triggered_actions.extend(session.queue_rules_support_entry_triggers(
                    item, played=True, from_zone=from_zone,
                    event_targets=data.get("triggerTargets"),
                    defer=True,
                ))
            triggered_actions.extend(session.queue_rules_field_zone_entry_triggers(
                item, session.rules_field_zone(item),
                event_targets=data.get("triggerTargets"), defer=True,
            ))
            triggered_actions.extend(
                session.queue_rules_manifestation_entry_watchers(
                    item, defer=True
                )
            )
        if triggered_actions:
            session.queue_rules_simultaneous_actions(triggered_actions)
        log_rules_triggered_actions(session, triggered_actions, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "move_battlefield_item":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        item = session.find_battlefield_item(data.get("itemId"))
        if item is None:
            return await send_error(ws, "Item not found.")
        item["x"] = float(data.get("x", item["x"]))
        item["y"] = float(data.get("y", item["y"]))
        if "rotation" in data:
            item["rotation"] = float(data.get("rotation") or 0)
        stack_error = apply_stack_fields(session, item, data)
        if stack_error:
            return await send_error(ws, stack_error)
        apply_manual_stack_field(session, item, data)
        session.add_log(actor_id, "move_battlefield_item", {"itemId": item["id"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_rules_field_zone":
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot move Manifestations between field zones.")
        if session.rules_engine["enabled"]:
            return await send_error(ws, "A Support play must be declared on the Stack.")
        item = session.find_battlefield_item(data.get("itemId"))
        if item is not None:
            trigger_target_error = session.rules_trigger_target_error(
                item.get("cardId"), "enters_support", face_up=bool(item.get("faceUp")),
                trigger_targets=data.get("triggerTargets"), controller_id=actor_id,
                event_item_id=item.get("id"),
            )
            if trigger_target_error:
                return await send_error(ws, trigger_target_error)
        error, result = session.set_rules_field_zone(
            actor_id, data.get("itemId"), data.get("fieldZone")
        )
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_field_zone_changed", result)
        item = session.find_battlefield_item(result.get("itemId"))
        triggered_actions = session.queue_rules_support_entry_triggers(
            item, played=True, from_zone="interzone",
            event_targets=data.get("triggerTargets"), defer=True,
        )
        triggered_actions.extend(session.queue_rules_field_zone_entry_triggers(
            item, "confrontation",
            event_targets=data.get("triggerTargets"), defer=True,
        ))
        if triggered_actions:
            session.queue_rules_simultaneous_actions(triggered_actions)
        log_rules_triggered_actions(session, triggered_actions, actor_id)
        await resolve_and_record_rules_immediates(session, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "reorder_battlefield_item":
        # paint order == array order (see renderBattlefield in app.js), so
        # this is unrelated to stackedOn — any card can be sent to the front
        # or back of the whole battlefield, stacked or not
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        item = session.find_battlefield_item(data.get("itemId"))
        if item is None:
            return await send_error(ws, "Item not found.")
        session.battlefield.remove(item)
        if data.get("position") == "back":
            session.battlefield.insert(0, item)
        else:
            session.battlefield.append(item)
        session.add_log(actor_id, "reorder_battlefield_item", {"itemId": item["id"], "position": data.get("position") or "front"})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "flip_card":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        item = session.find_battlefield_item(data.get("itemId"))
        if item is None:
            return await send_error(ws, "Item not found.")
        if item["ownerId"] != actor_id:
            return await send_error(ws, "Only the owner can flip this card.")
        item["faceUp"] = not item["faceUp"]
        flip_details = {"itemId": item["id"], "faceUp": item["faceUp"]}
        # newly face-up is already public to everyone at the table, so it's safe
        # (and useful) to name it; newly face-down must not leak what it was
        if item["faceUp"]:
            flip_details["cardId"] = item["cardId"]
        session.add_log(actor_id, "flip_card", flip_details)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "remove_battlefield_item":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        item = session.find_battlefield_item(data.get("itemId"))
        if item is None:
            return await send_error(ws, "Item not found.")
        if item.get("isCopy"):
            # Copies are battlefield-only. Any attempt to send one to Deck,
            # Hand, Limbo, Exile or EV destroys it instead.
            session.battlefield.remove(item)
            unstack_dependents(session, item["id"])
            session.prune_rules_ongoing_effects()
            session.add_log(actor_id, "remove_battlefield_item", {"itemId": item["id"], "copyCard": True, "cardId": item.get("cardId")})
            session.touch()
            return await broadcast_state(session)
        if item.get("isTokenCard"):
            # a synthetic Token has no real cardId and no zone of its own —
            # "moving" it anywhere just removes it from the field
            if item["ownerId"] != actor_id:
                return await send_error(ws, "Only the owner can remove this token.")
            session.battlefield.remove(item)
            unstack_dependents(session, item["id"])
            session.prune_rules_ongoing_effects()
            session.add_log(actor_id, "remove_battlefield_item", {"itemId": item["id"], "tokenCard": True})
            session.touch()
            return await broadcast_state(session)
        to_owner = data.get("toOwnerId") or item["ownerId"]
        to_zone = data.get("toZone")
        if to_zone not in ALL_ZONES:
            return await send_error(ws, "Unknown destination zone.")
        if not session.can_act_on_zone(actor_id, is_observer, to_owner, to_zone):
            return await send_error(ws, "You cannot act on that destination zone.")
        player = session.players.get(to_owner)
        if player is None:
            return await send_error(ws, "Unknown destination player.")
        destination_error = session.destination_error(item["ownerId"], to_owner, to_zone)
        if destination_error:
            return await send_error(ws, destination_error)
        session.battlefield.remove(item)
        unstack_dependents(session, item["id"])
        session.prune_rules_ongoing_effects()
        # index 0 is always "the last card that entered" / the top of a deck,
        # so shared-zone piles can show it and drawing keeps working intuitively
        position = data.get("position") or "top"
        session.put_zone_card(to_owner, to_zone, item["cardId"], item["ownerId"], position)
        remove_details = {"itemId": item["id"], "toOwnerId": to_owner, "toZone": to_zone, "position": position, "faceUp": item["faceUp"]}
        # safe to name whenever it was already public (face-up) or becomes public
        # (landing in a shared zone) — same rule as move_card above
        if item["faceUp"] or to_zone in SHARED_ZONES:
            remove_details["cardId"] = item["cardId"]
        session.add_log(actor_id, "remove_battlefield_item", remove_details)
        triggered_actions = session.queue_rules_zone_entry_triggers(
            item["cardId"], item["ownerId"], to_owner, to_zone
        )
        log_rules_triggered_actions(session, triggered_actions, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "add_stroke":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        points = data.get("points") or []
        if not isinstance(points, list) or not points:
            return await send_error(ws, "A stroke needs at least one point.")
        stroke = {
            "id": data.get("id") or new_id(),
            "ownerId": actor_id,
            "color": str(data.get("color") or "#b58a24")[:20],
            "points": [[float(p[0]), float(p[1])] for p in points[:400]],
        }
        session.strokes.append(stroke)
        session.add_log(actor_id, "add_stroke", {"strokeId": stroke["id"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "remove_stroke":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        stroke_id = data.get("strokeId")
        session.strokes = [s for s in session.strokes if s["id"] != stroke_id]
        session.add_log(actor_id, "remove_stroke", {"strokeId": stroke_id})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "remove_strokes_in_rect":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        x0, y0, x1, y1 = (float(data.get(k) or 0) for k in ("x0", "y0", "x1", "y1"))
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        removed_ids = [
            s["id"] for s in session.strokes
            if any(x0 <= px <= x1 and y0 <= py <= y1 for px, py in s["points"])
        ]
        session.strokes = [s for s in session.strokes if s["id"] not in removed_ids]
        session.add_log(actor_id, "remove_strokes_in_rect", {"count": len(removed_ids)})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "clear_own_strokes":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        session.strokes = [s for s in session.strokes if s["ownerId"] != actor_id]
        session.add_log(actor_id, "clear_own_strokes", {})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "add_token":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        token = {
            "id": new_id(),
            "ownerId": actor_id,
            "x": float(data.get("x") or 0),
            "y": float(data.get("y") or 0),
            "label": str(data.get("label") or "")[:40],
            "color": str(data.get("color") or "#b58a24")[:20],
            "counters": {},
        }
        session.tokens.append(token)
        session.add_log(actor_id, "add_token", {"tokenId": token["id"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "create_token_card":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        temperament = data.get("temperament")
        if temperament not in TEMPERAMENTS:
            return await send_error(ws, "Unknown temperament.")
        try:
            power = int(data.get("power") or 0)
        except (TypeError, ValueError):
            power = 0
        power = max(-20, min(20, power))
        item = {
            "id": new_id(),
            "ownerId": actor_id,
            "cardId": None,
            "isTokenCard": True,
            "temperament": temperament,
            "power": power,
            "x": float(data.get("x") or 0),
            "y": float(data.get("y") or 0),
            "faceUp": True,
            "rotation": 0.0,
            "counters": {},
        }
        session.battlefield.append(item)
        session.add_log(actor_id, "create_token_card", {"itemId": item["id"], "temperament": temperament, "power": power})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "create_essence_token":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        neutral = bool(data.get("neutral"))
        temperament = data.get("temperament")
        if not neutral and temperament not in TEMPERAMENTS:
            return await send_error(ws, "Unknown temperament.")
        try:
            count = int(data.get("count") or 1)
        except (TypeError, ValueError):
            count = 1
        count = max(-99, min(99, count))
        token = {
            "id": new_id(),
            "ownerId": actor_id,
            "x": float(data.get("x") or 0),
            "y": float(data.get("y") or 0),
            "isEssence": True,
            "temperament": None if neutral else temperament,
            "isNeutralCounter": neutral,
            "label": str(data.get("label") or "")[:40] if neutral else "",
            "color": str(data.get("color") or "#b58a24")[:20],
            "counters": {"essence": count},
        }
        session.tokens.append(token)
        session.add_log(actor_id, "create_essence_token", {
            "tokenId": token["id"], "temperament": temperament, "count": count,
            "neutral": neutral, "label": token["label"],
        })
        session.touch()
        await broadcast_state(session)

    elif msg_type == "rename_token":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        token = session.find_token(data.get("tokenId"))
        if token is None or not token.get("isNeutralCounter"):
            return await send_error(ws, "Neutral counter not found.")
        token["label"] = str(data.get("label") or "")[:40]
        session.add_log(actor_id, "rename_token", {"tokenId": token["id"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "move_token":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        token = session.find_token(data.get("tokenId"))
        if token is None:
            return await send_error(ws, "Token not found.")
        token["x"] = float(data.get("x", token["x"]))
        token["y"] = float(data.get("y", token["y"]))
        session.add_log(actor_id, "move_token", {"tokenId": token["id"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "remove_token":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        token = session.find_token(data.get("tokenId"))
        if token is None:
            return await send_error(ws, "Token not found.")
        session.tokens.remove(token)
        session.add_log(actor_id, "remove_token", {"tokenId": token["id"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "add_counter":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        target = session.find_battlefield_item(data.get("itemId")) or session.find_token(data.get("tokenId"))
        if target is None:
            return await send_error(ws, "Target not found.")
        key = str(data.get("counterKey") or "counter")[:20]
        delta = int(data.get("delta") or 0)
        target["counters"][key] = target["counters"].get(key, 0) + delta
        session.add_log(actor_id, "add_counter", {"key": key, "delta": delta, "itemId": data.get("itemId"), "tokenId": data.get("tokenId")})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "reset_counter":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        target = session.find_battlefield_item(data.get("itemId")) or session.find_token(data.get("tokenId"))
        if target is None:
            return await send_error(ws, "Target not found.")
        key = str(data.get("counterKey") or "counter")[:20]
        target["counters"][key] = 0
        session.add_log(actor_id, "reset_counter", {"key": key, "itemId": data.get("itemId"), "tokenId": data.get("tokenId")})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_activity":
        # transient "what menu are they in" hint for the opponent's row, e.g.
        # scrying/searching/rolling dice — never private, so no observer check
        player = session.players.get(actor_id)
        if player is None:
            return
        activity = data.get("activity")
        player["activity"] = str(activity)[:20] if activity else None
        await broadcast_state(session)

    elif msg_type == "chat_message":
        text = str(data.get("text") or "").strip()[:500]
        if not text:
            return await send_error(ws, "Empty message.")
        actor = session.players.get(actor_id)
        by_name = actor["name"] if actor else (info.get("displayName") or role.title())
        # observers and spectators talk among themselves: the players never see it
        channel = "observers" if role in OBSERVER_CHAT_ROLES else "table"
        details = {"text": text}
        if channel == "observers":
            details["channel"] = channel
        session.add_log(actor_id, "chat_message", details, actor_name=by_name)
        session.touch()
        payload = {
            "type": "chat_message", "byId": actor_id, "byName": by_name, "text": text,
            "timestamp": time.time(), "channel": channel, "role": role,
        }
        for other_ws, other_info in list(connections.items()):
            if other_info["session"] is not session:
                continue
            if channel == "observers" and other_info.get("role", "player") == "player":
                continue
            await send_to(other_ws, payload)

    elif msg_type == "roll_dice":
        # dice/coin results are always public by nature (no hidden info to
        # leak), so — like reveal — this is both logged (for the downloadable
        # record) and pushed live to everyone at the table, not just broadcast
        # via the normal state snapshot.
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        mode = data.get("mode")
        if mode not in ("d6", "coin"):
            return await send_error(ws, "Unknown dice mode.")
        count = max(1, min(int(data.get("count") or 1), 20))
        if mode == "d6":
            results = [random.randint(1, 6) for _ in range(count)]
        else:
            results = [random.choice(["H", "T"]) for _ in range(count)]
        actor = session.players.get(actor_id)
        session.add_log(actor_id, "roll_dice", {"mode": mode, "results": results})
        session.touch()
        payload = {"type": "dice_result", "byId": actor_id, "byName": actor["name"] if actor else actor_id, "mode": mode, "results": results}
        for other_ws, other_info in list(connections.items()):
            if other_info["session"] is session:
                await send_to(other_ws, payload)

    elif msg_type == "configure_phases":
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot configure game phases.")
        enabled = data.get("enabled") if "enabled" in data else None
        advanced = data.get("advanced") if "advanced" in data else None
        if enabled is None and advanced is None:
            return await send_error(ws, "No phase setting supplied.")
        if advanced is not None and session.players[actor_id].get("seat") != 0:
            return await send_error(ws, "Only the first player can change the advanced phase mode.")
        session.configure_phases(enabled=enabled, advanced=advanced)
        session.add_log(actor_id, "configure_phases", {"enabled": session.phase_tracker["enabled"], "advanced": session.phase_tracker["advanced"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "spend_counter_essence":
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot spend Essence counters.")
        error, result = session.spend_rules_counter_essence(actor_id, data.get("itemId"), data.get("abilityId"))
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_choice_resolved", {**result, "kind": "counter_essence", "playerId": actor_id})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "claim_rules_priority":
        if is_observer or actor_id not in session.players:
            return
        error, result = session.claim_rules_priority(actor_id)
        if error or result.get("status") != "locked":
            return
        session.touch()
        await broadcast_state(session)

    elif msg_type == "request_rules_stack_payment":
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot pay for a Stack action.")
        error, result = session.request_rules_stack_payment(actor_id, data.get("actionId"))
        if error:
            return await send_error(ws, error)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "declare_rules_action":
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot declare Stack actions.")
        error, action = session.declare_rules_action(
            actor_id,
            data.get("label"),
            kind=data.get("kind"),
            source=data.get("source"),
            target=data.get("target"),
            targets=data.get("targets"),
            cost_note=data.get("costNote"),
            payment_card_ids=data.get("paymentCardIds"),
            ability_id=data.get("abilityId"),
            placement=data.get("placement"),
            as_support=data.get("asSupport", False),
            extra_essence_count=data.get("extraEssenceCount"),
            cost_card_id=data.get("costCardId"),
            extra_payment_card_ids=data.get("extraPaymentCardIds"),
            transcendent_payment=data.get("transcendentPayment"),
        )
        if error:
            return await send_error(ws, error)
        if action.get('status') == 'choice_required':
            session.touch()
            await broadcast_state(session)
            return
        log_rules_declared_action(session, action)
        await resolve_and_record_rules_immediates(session, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "toggle_item_option":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        error, result = session.toggle_rules_item_option(actor_id, data.get("itemId"), data.get("option"))
        if error:
            return await send_error(ws, error)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "toggle_limbo_recovery":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        error, result = session.toggle_rules_limbo_recovery(actor_id)
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "rules_limbo_recovery_toggle", result)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "play_first_manifestation_trap":
        if is_observer:
            return await send_error(ws, "Observers cannot play a Trap.")
        card_id = data.get("cardId")
        if not isinstance(card_id, str):
            return await send_error(ws, "Choose a Trap from your Hand.")
        error, result = session.play_first_manifestation_trap(actor_id, card_id)
        if error:
            return await send_error(ws, error)
        # the Trap stays secret until it is turned over (see validate_first_manifestation)
        session.add_log(actor_id, "rules_first_manifestation_trap_placed", {})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "validate_first_manifestation":
        if is_observer:
            return await send_error(ws, "Observers cannot validate a Manifestation.")
        validated = data.get("validated", True)
        if not isinstance(validated, bool):
            return await send_error(ws, "First Manifestation validation state must be a boolean.")
        error = apply_first_manifestation_validation(session, actor_id, validated)
        if error:
            return await send_error(ws, error)
        session.touch()
        await broadcast_state(session)

    elif msg_type in {"pass_priority", "pass_phase"}:
        if is_observer or actor_id not in session.players:
            return await send_error(ws, "Observers cannot pass priority or phases.")
        if not session.phase_tracker["enabled"]:
            return await send_error(ws, "Game phases are not active.")
        if session.rules_engine["enabled"]:
            error = await apply_rules_pass(session, actor_id, data.get("passed") if "passed" in data else None)
            if error:
                return await send_error(ws, error)
            session.touch()
            await broadcast_state(session)
            return
        if msg_type == "pass_priority":
            return await send_error(ws, "Priority is available only with assisted rules.")
        if "passed" in data and not isinstance(data["passed"], bool):
            return await send_error(ws, "Phase pass state must be a boolean.")
        action = session.pass_phase(actor_id, passed=data.get("passed"))
        if action is None:
            return await send_error(ws, "Unable to update the phase pass.")
        # Passing and cancelling are temporary player states. Only persist the
        # shared transition once every player has passed.
        if action == "advanced":
            session.add_log(actor_id, "pass_phase", {
                "action": action,
                "phase": session.current_phase_group(),
                "phaseId": session.current_phase_id(),
                "turn": session.phase_tracker["turn"],
                "advancedMode": session.phase_tracker["advanced"],
            })
        session.touch()
        await broadcast_state(session)

    elif msg_type == "set_score":
        if is_observer:
            return await send_error(ws, "Observers cannot act.")
        target_id = data.get("playerId") or actor_id
        player = session.players.get(target_id)
        if player is None:
            return await send_error(ws, "Unknown player.")
        if session.rules_engine.get("enabled") and session.rules_points_changes_prevented():
            return await send_error(ws, "Points cannot currently be gained or lost.")
        player["score"] = int(data.get("value") if data.get("value") is not None else player["score"] + int(data.get("delta") or 0))
        session.add_log(actor_id, "set_score", {"playerId": target_id, "score": player["score"]})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "reset_board":
        # Discard every live card location, then rebuild only from each player's
        # last imported deck definition. This prevents cards from an older deck
        # that are still on the field or in a pile from leaking into the active one.
        player = session.players.get(actor_id)
        if session.mode == "tournament":
            return await send_error(ws, "Tournament matches cannot be reset by a player.")
        if is_observer or player is None or player.get("seat") != 0:
            return await send_error(ws, "Only the session's first player can reset the board.")
        active_decks = {}
        for player_id, current_player in session.players.items():
            deck_definition = copy.deepcopy(current_player.get("deckDefinition"))
            deck_json = deck_definition if isinstance(deck_definition, dict) else {}
            card_ids, sideboard_ids = extract_deck_card_pools(deck_json)
            card_rarities = extract_deck_card_rarities(deck_json, card_ids + sideboard_ids)
            random.shuffle(card_ids)
            active_decks[player_id] = {
                "cardIds": card_ids,
                "sideboardIds": sideboard_ids,
                "cardRarities": card_rarities,
                "deckDefinition": deck_definition,
            }
        session.reset_cards_to_active_decks(active_decks)
        for p in session.players.values():
            p["score"] = 0
        session.reset_phase_tracker(return_stack_sources=False)
        session.ended = False
        session.tokens = []
        session.strokes = []
        session.add_log(actor_id, "reset_board", {})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "end_session":
        player = session.players.get(actor_id)
        if session.mode == "tournament":
            return await send_error(ws, "Only the tournament organizer can end this match.")
        if is_observer or player is None or player.get("seat") != 0:
            return await send_error(ws, "Only the session's first player can end it for everyone.")
        session.finish_rules_game(session.rules_engine.get("outcome"))
        session.add_log(actor_id, "end_session", {})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "concede":
        player = session.players.get(actor_id)
        if is_observer or player is None:
            return await send_error(ws, "Only a player can concede.")
        if session.mode == "tournament" and session.status != "active":
            return await send_error(ws, "The tournament match is not in progress.")
        session.concede(actor_id)
        session.add_log(actor_id, "concede", {})
        session.touch()
        await broadcast_state(session)

    elif msg_type == "leave_session":
        # unlike a disconnect (network blip, refresh — where the same clientId
        # should reconnect into the same seat), this is a deliberate "I'm done"
        # that actually frees the seat for a different browser to take
        if is_observer:
            return
        if session.mode == "solo":
            for solo_player_id in session.solo_player_ids:
                if solo_player_id in session.players:
                    session.players[solo_player_id]["connected"] = False
            info["left"] = True
            session.add_log(
                actor_id, "leave_session", {},
                actor_name=(session.players.get(actor_id) or {}).get("name"),
            )
            session.touch()
            await broadcast_state(session)
            return
        if actor_id in session.players:
            leaving_player = session.players[actor_id]
            seat = leaving_player.get("seat")
            leaving_name = leaving_player.get("name")
            session.freeze_end_summary()
            if session.mode == "tournament" and session.status != "lobby":
                session.players[actor_id]["connected"] = False
            else:
                del session.players[actor_id]
                if session.mode == "tournament":
                    session.seat_claims[seat] = None
            info["left"] = True
            session.add_log(actor_id, "leave_session", {}, actor_name=leaving_name)
            session.touch()
            await broadcast_state(session)

    elif msg_type == "update_tournament_policy":
        if session.mode != "tournament" or role != "organizer":
            return await send_error(ws, "Only the tournament organizer can edit deck restrictions.")
        if session.status != "lobby":
            return await send_error(ws, "Deck restrictions lock when the match starts.")
        raw_policy = data.get("policy") or {}
        if not isinstance(raw_policy, dict):
            return await send_error(ws, "Deck restrictions must be an object.")
        raw_banned_ids = raw_policy.get("bannedCardIds") or []
        raw_restricted_groups = raw_policy.get("restrictedGroups") or []
        if not isinstance(raw_banned_ids, list) or not isinstance(raw_restricted_groups, list):
            return await send_error(ws, "Deck restriction lists are invalid.")
        if any(not isinstance(card_id, str) for card_id in raw_banned_ids):
            return await send_error(ws, "The banned list contains an invalid card.")
        banned_ids = list(dict.fromkeys(raw_banned_ids))[:100]
        if any(card_id not in CARD_POINTS for card_id in banned_ids):
            return await send_error(ws, "The banned list contains an unknown card.")
        restricted_groups = []
        for index, raw_group in enumerate(raw_restricted_groups[:20]):
            if not isinstance(raw_group, dict) or not isinstance(raw_group.get("cardIds") or [], list):
                return await send_error(ws, "A restricted group is invalid.")
            raw_card_ids = raw_group.get("cardIds") or []
            if any(not isinstance(card_id, str) for card_id in raw_card_ids):
                return await send_error(ws, "A restricted group contains an invalid card.")
            card_ids = list(dict.fromkeys(raw_card_ids))[:100]
            if any(card_id not in CARD_POINTS for card_id in card_ids):
                return await send_error(ws, "A restricted group contains an unknown card.")
            if set(card_ids) & set(banned_ids):
                return await send_error(ws, "A banned card cannot also belong to a restricted group.")
            restricted_groups.append({
                "id": str(raw_group.get("id") or f"restricted-{index + 1}")[:40],
                "name": str(raw_group.get("name") or f"Restricted group {index + 1}")[:60],
                "cardIds": card_ids,
            })
        session.tournament_policy = {"bannedCardIds": banned_ids, "restrictedGroups": restricted_groups}
        session.add_log(actor_id, "update_tournament_policy", {
            "bannedCount": len(banned_ids), "restrictedGroupCount": len(restricted_groups),
        }, actor_name="Organizer")
        session.touch()
        await broadcast_state(session)

    elif msg_type == "start_tournament":
        if session.mode != "tournament" or role != "organizer":
            return await send_error(ws, "Only the tournament organizer can start this match.")
        seats = session.tournament_summary()["seats"]
        if not all(seat["connected"] for seat in seats):
            return await send_error(ws, "Both players must be connected before the match starts.")
        if not all(seat["deckReady"] for seat in seats):
            return await send_error(ws, "Both players must import a valid 30-card deck before the match starts.")
        error, opening = session.start_tournament_match()
        if error:
            return await send_error(ws, error)
        session.add_log(actor_id, "start_tournament", {}, actor_name="Organizer")
        log_rules_opening_sequence(session, {"opening": opening}, actor_id)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "search_zone":
        if is_observer:
            return await send_error(ws, "Observers cannot search a pile.")
        owner_id = data.get("ownerId") or actor_id
        zone = data.get("zone")
        if zone not in ALL_ZONES or owner_id not in session.players:
            return await send_error(ws, "Unknown pile.")
        if not session.can_view_zone(actor_id, role, owner_id, zone):
            return await send_error(ws, "You cannot search this pile.")
        count = len(session.players[owner_id]["zones"][zone])
        requires_shuffle = zone == "deck"
        session.add_log(actor_id, "search_zone", {
            "ownerId": owner_id, "zone": zone, "count": count, "requiresShuffle": requires_shuffle,
        })
        if session.mode == "tournament" and requires_shuffle:
            previous = session.pending_searches.get((actor_id, owner_id, zone))
            if previous:
                previous["status"] = "unshuffled"
                previous["severity"] = "critical"
                session.add_log(actor_id, "search_without_shuffle", {
                    "ownerId": owner_id, "zone": zone, "followupAction": "search_zone",
                })
            session.record_search(actor_id, owner_id, zone)
        session.touch()
        await broadcast_state(session)

    elif msg_type == "end_tournament":
        if session.mode != "tournament" or role != "organizer":
            return await send_error(ws, "Only the tournament organizer can end this match.")
        if session.status == "ended":
            return
        for alert in list(session.pending_searches.values()):
            if alert.get("status") == "pending":
                alert["status"] = "unshuffled"
                alert["severity"] = "critical"
                session.add_log(alert["actorId"], "search_without_shuffle", {
                    "ownerId": alert["ownerId"], "zone": alert["zone"], "followupAction": "end_tournament",
                })
        session.status = "ended"
        session.finish_rules_game(session.rules_engine.get("outcome"))
        session.add_log(actor_id, "end_tournament", {}, actor_name="Organizer")
        session.touch()
        await broadcast_state(session)

    elif msg_type == "request_log":
        if session.mode == "tournament" and role not in {"organizer", "judge"} and session.status != "ended":
            return await send_error(ws, "The full tournament log is restricted to organizers and judges during the match.")
        log_role = "judge" if session.mode == "tournament" and session.status == "ended" and role == "player" else role
        if session.workshop_enabled and log_role == "observer":
            log_role, actor_id = "spectator", None
        await send_to(ws, session.serialize_log(log_role, actor_id))

    else:
        await send_error(ws, f"Unknown message type: {msg_type}")


# ---------------------------------------------------------------- connection lifecycle

async def handle_join(ws, data):
    code = data.get("code")
    name = str(data.get("name") or "Player")[:30]
    client_id = str(data.get("clientId") or "")[:64]
    if not client_id:
        return await send_error(ws, "Missing clientId.")

    if data.get("createTournament"):
        session = Session(
            mode="tournament",
            tournament_policy=copy.deepcopy(DEFAULT_TOURNAMENT_POLICY),
            card_points=CARD_POINTS,
            card_labels=CARD_LABELS,
            manifestation_ids=CARD_MANIFESTATION_IDS,
            card_rules=CARD_RULES,
            rules_beta=bool(data.get("rulesBeta")),
            ban_list_enabled=True,
        )
        sessions[session.code_organizer] = session
        role = "organizer"
        seat = None
        session.add_log(client_id, "create_tournament", {}, actor_name=name)
        log.info("Tournament created: organizer=%s", session.code_organizer)
    elif data.get("sandbox") and sandbox_enabled():
        session = new_sandbox_session()
        scenario = sandbox.find_scenario(
            SANDBOX_CATALOG, data["sandbox"].get("scenarioId"), data["sandbox"].get("cardId"),
        ) or sandbox.generic_scenario(SANDBOX_CATALOG, SANDBOX_CATALOG.order[0])
        session.sandbox_me = client_id
        session.get_or_create_player(client_id, name, seat=0)
        sandbox.apply_scenario(session, SANDBOX_CATALOG, scenario, client_id)
        sessions[session.code_player] = session
        role = "player"
        seat = None
        log.info("Sandbox session %s: %s", session.code_player, scenario["id"])
    elif data.get("createSolo"):
        session = Session(
            mode="solo",
            tournament_policy=normalized_deck_policy(data.get("deckPolicy")) if data.get("banListEnabled") else None,
            card_points=CARD_POINTS,
            card_labels=CARD_LABELS,
            manifestation_ids=CARD_MANIFESTATION_IDS,
            card_rules=CARD_RULES,
            rules_beta=bool(data.get("rulesBeta")),
            ban_list_enabled=bool(data.get("banListEnabled")),
        )
        session.solo_controller_id = client_id
        p1_id = f"{client_id}:p1"
        p2_id = f"{client_id}:p2"
        session.solo_player_ids = [p1_id, p2_id]
        session.get_or_create_player(p1_id, name or "P1", seat=0)["connected"] = True
        opponent_name = str(data.get("opponentName") or "P2")[:30]
        session.get_or_create_player(p2_id, opponent_name, seat=1)["connected"] = True
        sessions[session.code_player] = session
        role = "player"
        seat = 0
        log.info("Solo session created: player=%s", session.code_player)
    elif data.get("createNew"):
        session = Session(
            tournament_policy=normalized_deck_policy(data.get("deckPolicy")) if data.get("banListEnabled") else None,
            card_points=CARD_POINTS,
            card_labels=CARD_LABELS,
            manifestation_ids=CARD_MANIFESTATION_IDS,
            card_rules=CARD_RULES,
            rules_beta=bool(data.get("rulesBeta")),
            ban_list_enabled=bool(data.get("banListEnabled")),
        )
        sessions[session.code_player] = session
        role = "player"
        seat = None
        log.info("Session created: player=%s observer=%s", session.code_player, session.code_observer)
    else:
        session, role, seat = find_session_by_code(code)
        if session is None:
            return await send_error(ws, "No session found for that code.", code="session_not_found")

    supports_workshop = type(data.get("workshopVersion")) is int and data["workshopVersion"] == 1
    if session.workshop_enabled and not supports_workshop:
        return await send_error(ws, "This table uses custom cards. Reload KartomantiK Online to join.", code="workshop_update")
    is_observer = role != "player"
    if (data.get("createNew") or data.get("createSolo")) and workshop.eligible(session) and session.workshop_creator is None:
        session.workshop_creator = client_id
    controlled_player_ids = None
    if is_observer:
        player_id = client_id
    else:
        if session.mode == "solo":
            if session.solo_controller_id != client_id:
                return await send_error(ws, "This Solo training session belongs to another browser.")
            player_id = session.solo_player_ids[0]
            controlled_player_ids = list(session.solo_player_ids)
            for solo_player_id in controlled_player_ids:
                player = session.players[solo_player_id]
                player["connected"] = True
        else:
            if session.mode == "tournament":
                claimed_by = session.seat_claims.get(seat)
                if claimed_by and claimed_by != client_id:
                    return await send_error(ws, "This tournament seat has already been claimed.")
                if client_id in session.players and session.players[client_id].get("seat") != seat:
                    return await send_error(ws, "This browser is already assigned to the other tournament seat.")
                session.seat_claims[seat] = client_id
            elif client_id not in session.players and len(session.players) >= 2:
                return await send_error(ws, "This session already has 2 players.")
            player = session.get_or_create_player(client_id, name, seat=seat)
            player["connected"] = True
            player_id = client_id
            if getattr(session, "sandbox", None) and client_id == getattr(session, "sandbox_me", None):
                session.players[sandbox.OPPONENT_ID]["connected"] = True  # the tester plays both seats

    previous_stream = (connections.get(ws) or {}).get("_state_stream")
    delta_enabled = type(data.get("stateDeltaVersion")) is int and data["stateDeltaVersion"] == 1 and os.environ.get("KKO_STATE_DELTAS", "1") != "0"
    connections[ws] = {
        "session": session,
        "playerId": player_id,
        "displayName": name,
        "role": role,
        "isObserver": is_observer,
        "controlledPlayerIds": controlled_player_ids or [player_id],
        "supports_workshop": supports_workshop,
        "_state_stream": StateStream(delta_enabled, previous_stream.lock if previous_stream else None),
    }
    session.add_log(player_id, "role_joined", {"role": role, "seat": seat}, actor_name=name)
    session.touch()

    await send_to(ws, {
        "type": "joined",
        "stateDeltaVersion": 1 if delta_enabled else 0,
        "playerId": player_id,
        "isObserver": is_observer,
        "role": role,
        "mode": session.mode,
        "solo": session.mode == "solo",
        "controlledPlayerIds": controlled_player_ids or [player_id],
        "rulesBeta": session.rules_engine["enabled"],
        "codePlayer": session.code_player if not is_observer else None,
        "codeObserver": session.code_observer,
        "codeOrganizer": session.code_organizer if role == "organizer" else None,
        "tournamentCodes": session.tournament_codes() if role == "organizer" else None,
    })
    await broadcast_state(session)
    if getattr(session, "sandbox", None):
        await send_sandbox_scenario(ws, session)


# ---------------------------------------------------------------- card sandbox (KKO_SANDBOX=1)

def new_sandbox_session():
    return Session(
        card_points=CARD_POINTS, card_labels=CARD_LABELS, manifestation_ids=CARD_MANIFESTATION_IDS,
        card_rules=CARD_RULES, rules_beta=True,
    )


async def send_sandbox_scenario(ws, session):
    scenario = session.sandbox["scenario"]
    await send_to(ws, {
        "type": "sandbox_scenario",
        "scenario": {
            key: scenario.get(key)
            for key in ("id", "cardId", "title", "generic", "checks", "phase")
        } | {"script": [step.get("label") for step in scenario.get("script") or []]},
        "seat": "opp" if connections.get(ws, {}).get("playerId") == sandbox.OPPONENT_ID else "me",
        "opponentPasses": sandbox.OPPONENT_ID in session.rules_engine["passAllPlayerIds"],
    })


def sandbox_reload(session, scenario):
    """Fresh engine state for the same session (codes and connections stay)."""
    fresh = new_sandbox_session()
    keep = {"code_player": session.code_player, "code_observer": session.code_observer, "sandbox_me": session.sandbox_me}
    session.__dict__.clear()
    session.__dict__.update(fresh.__dict__)
    session.__dict__.update(keep)
    session.get_or_create_player(session.sandbox_me, "Testeur", seat=0)
    sandbox.apply_scenario(session, SANDBOX_CATALOG, scenario, session.sandbox_me)
    for player in session.players.values():
        player["connected"] = True
    for info in connections.values():
        if info["session"] is session:
            info["playerId"] = session.sandbox_me


async def handle_sandbox_message(ws, info, data):
    session = info["session"]
    msg_type = data.get("type")
    if not sandbox_enabled() or not getattr(session, "sandbox", None):
        return await send_error(ws, "The card sandbox is not active.")
    if msg_type == "sandbox_load":
        scenario = sandbox.find_scenario(SANDBOX_CATALOG, data.get("scenarioId"), data.get("cardId"))
        if scenario is None:
            return await send_error(ws, "Unknown sandbox scenario.")
        sandbox_reload(session, scenario)
        await send_to(ws, {"type": "joined", "playerId": session.sandbox_me, "isObserver": False, "role": "player",
                           "mode": session.mode, "rulesBeta": True, "codePlayer": session.code_player,
                           "codeObserver": session.code_observer})
    elif msg_type == "sandbox_seat":
        seats = session.sandbox["seats"]
        info["playerId"] = seats["opp"] if info["playerId"] == seats["me"] else seats["me"]
        if info["playerId"] == seats["opp"]:
            # the tester now holds this seat: the engine must stop passing for it
            session.rules_engine["passAllPlayerIds"] = [
                pid for pid in session.rules_engine["passAllPlayerIds"] if pid != seats["opp"]
            ]
        await send_to(ws, {"type": "joined", "playerId": info["playerId"], "isObserver": False, "role": "player",
                           "mode": session.mode, "rulesBeta": True, "codePlayer": session.code_player,
                           "codeObserver": session.code_observer})
    elif msg_type == "sandbox_opponent_passes":
        pass_all = [pid for pid in session.rules_engine["passAllPlayerIds"] if pid != sandbox.OPPONENT_ID]
        if data.get("on"):
            pass_all.append(sandbox.OPPONENT_ID)
        session.rules_engine["passAllPlayerIds"] = pass_all
        await auto_advance_rules_phases(session, info["playerId"])
    elif msg_type == "sandbox_run_script":
        sandbox_reload(session, session.sandbox["scenario"])
        await send_to(ws, {"type": "joined", "playerId": session.sandbox_me, "isObserver": False, "role": "player",
                           "mode": session.mode, "rulesBeta": True, "codePlayer": session.code_player,
                           "codeObserver": session.code_observer})
        await broadcast_state(session)
        delay = min(max(float(data.get("delay") or 1.2), 0), 5)

        async def on_step(report):
            session.touch()
            await broadcast_state(session)
            await send_to(ws, {"type": "sandbox_step", "report": report})
            await asyncio.sleep(delay)

        await asyncio.sleep(delay)
        reports = await sandbox.run_script(
            session, handle_message, auto_advance_rules_phases, AUTO_PASS_MESSAGE_TYPES, on_step=on_step,
        )
        await send_to(ws, {"type": "sandbox_script_done", "reports": reports})
    elif msg_type == "sandbox_validate":
        try:
            validation = sandbox.save_validation(
                str(data.get("cardId") or ""), data.get("status"), data.get("note"), data.get("scenarioId"),
            )
        except ValueError as error:
            return await send_error(ws, str(error))
        return await send_to(ws, {"type": "sandbox_validation", "validation": validation})
    else:
        return await send_error(ws, "Unknown sandbox message.")
    session.touch()
    await broadcast_state(session)
    await send_sandbox_scenario(ws, session)


async def handler(ws):
    try:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                await send_error(ws, "Invalid message.")
                continue
            if not isinstance(data, dict):
                await send_error(ws, "Invalid message.")
                continue
            message_cause.set(str(data.get("type") or "unknown"))
            try:
                validate_client_numerics(data)
            except InvalidClientValue:
                await send_error(ws, "Invalid numeric value.")
                continue
            if ws not in connections:
                if data.get("type") == "join":
                    await handle_join(ws, data)
                else:
                    await send_error(ws, "Join a session first.")
                continue
            info = connections[ws]
            if data.get("type") == "join":
                # allow re-join (e.g. reconnect flow) to refresh player info
                await handle_join(ws, data)
                continue
            handled = await handle_message(ws, info, data)
            session = info["session"]
            if (
                handled is not False and data.get("type") in AUTO_PASS_MESSAGE_TYPES
                and session.rules_engine.get("enabled")
                and await auto_advance_rules_phases(
                    session, info.pop("_lastActorId", info["playerId"])
                )
            ):
                session.touch()
                await broadcast_state(session)
    except ConnectionClosed:
        pass
    finally:
        info = connections.pop(ws, None)
        if info:
            if info.get("role") == "player" and not info.get("left"):
                player_ids = (
                    info.get("controlledPlayerIds") or [info["playerId"]]
                )
                still_connected = any(
                    peer.get("session") is info["session"]
                    and set(peer.get("controlledPlayerIds") or [peer.get("playerId")])
                    & set(player_ids)
                    and peer.get("role") == "player" and not peer.get("left")
                    for peer in connections.values()
                )
                if not still_connected:
                    for player_id in player_ids:
                        player = info["session"].players.get(player_id)
                        if player:
                            player["connected"] = False
                            info["session"].add_log(
                                player_id, "player_disconnected",
                                {"seat": player.get("seat")},
                            )
            await broadcast_state(info["session"])


async def main():
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8787"))
    async with serve(handler, host, port, process_request=process_request, compression="deflate"):
        cleanup_task = asyncio.create_task(session_cleanup_loop())
        log.info("Kartomantik Online listening on %s:%s", host, port)
        try:
            await asyncio.Future()
        finally:
            cleanup_task.cancel()
            await asyncio.gather(cleanup_task, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

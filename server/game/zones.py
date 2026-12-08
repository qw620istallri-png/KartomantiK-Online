"""Players, logs, searches and moving cards between zones."""
import random
import time
from collections import Counter

from .common import (
    ALL_ZONES, SESSION_TTL_SECONDS, NUM_SEATS, new_id, validate_tournament_deck, normalize_role,
    make_player
)
from .replacements import replacement_checkpoint, ReplacementOrderRequired


class ZonesMixin:
    # -- bookkeeping -------------------------------------------------
    def touch(self):
        self.last_activity = time.time()

    def is_expired(self):
        return (time.time() - self.last_activity) > SESSION_TTL_SECONDS

    def add_log(self, actor_id, action_type, details=None, actor_name=None):
        actor = self.players.get(actor_id)
        self.log_sequence += 1
        self.log.append(
            {
                "sequence": self.log_sequence,
                "timestamp": time.time(),
                "actorId": actor_id,
                "actorName": actor["name"] if actor else actor_name,
                "type": action_type,
                "details": details or {},
                "turn": self.phase_tracker["turn"],
                "phase": self.current_phase_id(),
            }
        )

    # -- players ------------------------------------------------------
    def get_or_create_player(self, player_id, name, seat=None):
        player = self.players.get(player_id)
        if player is None:
            player = make_player(player_id, name, cluster_index=len(self.players), seat=seat)
            self.players[player_id] = player
        elif name:
            player["name"] = name
        if self.rules_engine["enabled"] and self.rules_engine["priorityPlayerId"] is None:
            self.rules_engine["priorityPlayerId"] = player_id
        return player

    def mark_hand_revealed(self, player_id, card_ids):
        """Hand cards shown to the other players stay face up for them, at their
        real place in the hand, until they leave it."""
        player = self.players.get(player_id)
        if player is None:
            return
        self.prune_revealed_hand(player_id)
        in_hand = Counter(player["zones"]["hand"])
        revealed = self.revealed_hand.setdefault(player_id, Counter())
        for card_id in card_ids:
            if revealed[card_id] < in_hand[card_id]:
                revealed[card_id] += 1

    def prune_revealed_hand(self, player_id):
        """A copy that left the hand is no longer known (the revealed ones go first)."""
        in_hand = Counter(self.players[player_id]["zones"]["hand"])
        seen = self.revealed_hand_seen.get(player_id, in_hand)
        revealed = self.revealed_hand.get(player_id)
        if revealed:
            for card_id in list(revealed):
                left = max(0, seen[card_id] - in_hand[card_id])
                revealed[card_id] = max(0, min(revealed[card_id] - left, in_hand[card_id]))
                if not revealed[card_id]:
                    del revealed[card_id]
        self.revealed_hand_seen[player_id] = in_hand

    def forget_revealed_hand(self, player_id=None):
        """A hand put back into the deck (mulligan, new deck, reset) is unknown again."""
        for pid in [player_id] if player_id else list(self.revealed_hand):
            self.revealed_hand.pop(pid, None)
            self.revealed_hand_seen.pop(pid, None)

    def revealed_hand_indices(self, player_id):
        """Places in the hand of the revealed copies."""
        self.prune_revealed_hand(player_id)
        quota = Counter(self.revealed_hand.get(player_id) or {})
        indices = []
        for index, card_id in enumerate(self.players[player_id]["zones"]["hand"]):
            if quota[card_id] > 0:
                quota[card_id] -= 1
                indices.append(index)
        return indices

    def player_for_seat(self, seat):
        return next((player for player in self.players.values() if player.get("seat") == seat), None)

    def concede(self, player_id):
        """The conceding player loses at once; everyone else wins."""
        winner_ids = [pid for pid in self.players if pid != player_id]
        self.finish_rules_game({
            "reason": "concession",
            "loserIds": [player_id],
            "winnerIds": winner_ids,
            "draw": len(winner_ids) != 1,
        })

    def finish_rules_game(self, outcome):
        """Freeze play at a result while preserving cards and Stack for inspection."""
        if self.ended:
            return
        self.rules_engine["outcome"] = outcome
        self.rules_engine["pendingChoice"] = None
        self.rules_engine["priorityPlayerId"] = None
        self.rules_engine["priorityPasses"] = []
        for key in ("deferredSimultaneousActions", "deferredAfterImmediateActions",
                    "pendingChainSequences", "observedEvents"):
            self.rules_engine[key] = []
        self.rules_engine.pop("resumeConfrontationCleanupAfterChoices", None)
        self.ended = True

    def tournament_codes(self):
        if self.mode != "tournament":
            return {}
        return {
            "player1": self.code_player1,
            "player2": self.code_player2,
            "spectator": self.code_spectator,
            "judge": self.code_judge,
        }

    def tournament_summary(self, role=None):
        seats = []
        for seat in range(NUM_SEATS):
            player = self.player_for_seat(seat)
            deck_definition = player.get("deckDefinition") if player else None
            if isinstance(deck_definition, dict):
                deck_count = sum(
                    len(group.get("cardIds") or [])
                    for group in (deck_definition.get("groups") or [])
                    if str(group.get("kind") or "").lower() not in {"sideboard", "maybeboard"}
                )
            else:
                deck_count = 0
            deck_error = None
            if player and isinstance(deck_definition, dict) and self.card_points is not None:
                main_cards = []
                sideboard_cards = []
                for group in deck_definition.get("groups") or []:
                    kind = str(group.get("kind") or "").lower()
                    if kind == "maybeboard":
                        continue
                    target = sideboard_cards if kind == "sideboard" else main_cards
                    target.extend(group.get("cardIds") or [])
                deck_error = validate_tournament_deck(
                    main_cards, sideboard_cards, self.card_points,
                    self.tournament_policy, self.card_labels,
                    limit_bonus=self.rules_deck_limit_bonus(main_cards),
                )
            seats.append(
                {
                    "seat": seat,
                    "name": player["name"] if player else None,
                    "connected": bool(player and player["connected"]),
                    "deckCount": deck_count,
                    "deckReady": deck_count == 30 and deck_error is None,
                    "deckError": deck_error,
                }
            )
        summary = {
            "enabled": True,
            "status": self.status,
            "seats": seats,
            "policy": self.tournament_policy,
            "auditAlerts": self.audit_alerts[-20:] if role is None or normalize_role(role) in {"organizer", "judge"} else [],
        }
        return summary

    def record_search(self, actor_id, owner_id, zone):
        key = (actor_id, owner_id, zone)
        alert = {
            "id": new_id(),
            "actorId": actor_id,
            "actorName": (self.players.get(actor_id) or {}).get("name") or actor_id,
            "ownerId": owner_id,
            "zone": zone,
            "timestamp": time.time(),
            "status": "pending",
            "severity": "warning",
        }
        self.pending_searches[key] = alert
        self.audit_alerts.append(alert)
        return alert

    def resolve_search(self, actor_id, owner_id, zone):
        alert = self.pending_searches.pop((actor_id, owner_id, zone), None)
        if alert:
            alert["status"] = "resolved"
            alert["resolvedAt"] = time.time()
        return alert

    def escalate_pending_searches(self, actor_id, action_type):
        escalated = []
        for (search_actor, _owner_id, _zone), alert in self.pending_searches.items():
            if search_actor != actor_id or alert.get("status") != "pending":
                continue
            alert["status"] = "unshuffled"
            alert["severity"] = "critical"
            alert["followupAction"] = action_type
            escalated.append(alert)
        return escalated

    def other_player_ids(self, player_id):
        return [pid for pid in self.players if pid != player_id]

    def other_rules_player_id(self, player_id):
        return next((pid for pid in self.players if pid != player_id), None)

    # -- immutable card ownership ---------------------------------------
    def rules_zone_entry_version(self, container_id, zone, card_id):
        key = f"{container_id}:{zone}:{card_id}"
        return self.rules_engine.get("zoneEntryVersions", {}).get(key, 0)

    def bump_rules_zone_entry_version(self, container_id, zone, card_id):
        key = f"{container_id}:{zone}:{card_id}"
        versions = self.rules_engine.setdefault("zoneEntryVersions", {})
        versions[key] = versions.get(key, 0) + 1

    def card_owner_in_zone(self, container_id, zone, card_id):
        player = self.players.get(container_id)
        if player is None:
            return None
        return player.get("zoneOwners", {}).get(zone, {}).get(card_id, container_id)

    def rules_vessel_card_entries(self, player_id):
        """Keep identical Vessel occurrences distinct across an open choice."""
        cards = self.players[player_id]["zones"]["receptacle"]
        by_player = self.rules_engine.setdefault("_vesselEntries", {})
        entries = by_player.get(player_id)
        if entries is None or [entry["cardId"] for entry in entries] != cards:
            entries = [{"id": new_id(), "cardId": cid} for cid in cards]
            by_player[player_id] = entries
        return entries

    def rules_vessel_entry_present(self, player_id, entry):
        return any(current == entry for current in self.rules_vessel_card_entries(player_id))

    def rules_reorder_vessel_entries(self, player_id, entries):
        remaining = {}
        for entry in entries:
            remaining.setdefault(entry["cardId"], []).append(entry)
        self.rules_engine["_vesselEntries"][player_id] = [
            remaining[cid].pop(0) for cid in self.players[player_id]["zones"]["receptacle"]
        ]

    def move_rules_vessel_card_by_effect(self, player_id, entry, destination):
        if not self.rules_vessel_entry_present(player_id, entry):
            return "That selected card is no longer in the Empathic Vessel.", None, None
        previous = getattr(self, "_rules_vessel_pick", None)
        self._rules_vessel_pick = (player_id, entry["id"])
        try:
            owner_id = self.card_owner_in_zone(player_id, "receptacle", entry["cardId"])
            return self.move_zone_card_by_effect(player_id, "receptacle", owner_id, destination, entry["cardId"], "top")
        finally:
            self._rules_vessel_pick = previous

    def rules_hand_card_entries(self, player_id):
        """Private occurrence identities; identical hand cards remain distinct."""
        hand = self.players[player_id]["zones"]["hand"]
        by_player = self.rules_engine.setdefault("_handEntries", {})
        entries = by_player.get(player_id)
        if entries is None or [entry["cardId"] for entry in entries] != hand:
            # Explicit fixtures/manual resets can replace an entire hand.
            entries = [{"id": new_id(), "cardId": cid} for cid in hand]
            by_player[player_id] = entries
        return entries

    def move_new_hand_cards_left(self, player_id, before_count):
        """Cards that just entered the Hand (appended in draw order) go to its
        left end, still in draw order; private occurrence identities follow."""
        hand = self.players[player_id]["zones"]["hand"]
        added = len(hand) - max(0, int(before_count))
        if added <= 0 or added >= len(hand):
            return
        entries = None
        if getattr(self, "rules_engine", {}).get("enabled"):
            entries = self.rules_hand_card_entries(player_id)
        hand[:] = hand[-added:] + hand[:-added]
        if entries is not None and len(entries) == len(hand):
            entries[:] = entries[-added:] + entries[:-added]

    def rules_surviving_drawn_hand_cards(self, player_id, cards):
        current = {entry["id"]: entry["cardId"] for entry in self.rules_hand_card_entries(player_id)}
        return [card for card in cards if current.get(card.get("handEntryId")) == card.get("cardId")]

    def rules_reorder_hand_entries(self, player_id, entries):
        """A permutation changes positions, not the identities of hand cards."""
        remaining = {}
        for entry in entries:
            remaining.setdefault(entry["cardId"], []).append(entry)
        self.rules_engine["_handEntries"][player_id] = [
            remaining[cid].pop(0) for cid in self.players[player_id]["zones"]["hand"]
        ]

    def move_rules_drawn_hand_card_to_exile(self, player_id, card):
        return self.move_rules_hand_card_by_effect(player_id, card, "exile")

    def move_rules_hand_card_by_effect(self, player_id, card, destination):
        if not self.rules_surviving_drawn_hand_cards(player_id, [card]):
            return "That drawn card is no longer in the Hand.", None, None
        previous = getattr(self, "_rules_hand_pick", None)
        self._rules_hand_pick = (player_id, card["handEntryId"])
        try:
            return self.move_zone_card_by_effect(player_id, "hand", player_id, destination, card["cardId"], "top")
        finally:
            self._rules_hand_pick = previous

    def rules_offboard_card_entries(self, container_id, zone):
        """Keep Limbo/Exile occurrences distinct, including identical copies."""
        cards = self.players[container_id]["zones"][zone]
        zones = self.rules_engine.setdefault("_offboardEntries", {}).setdefault(container_id, {})
        entries = zones.get(zone)
        if entries is None or [e["cardId"] for e in entries] != cards:
            entries = [{"id": new_id(), "cardId": cid} for cid in cards]
            zones[zone] = entries
        return entries

    def take_zone_card(self, container_id, zone, card_id):
        player = self.players.get(container_id)
        if player is None or card_id not in player["zones"][zone]:
            return None
        owner_id = self.card_owner_in_zone(container_id, zone, card_id)
        if zone in {"hand", "receptacle"} and self.rules_engine.get("enabled"):
            entries = (self.rules_hand_card_entries(container_id) if zone == "hand"
                       else self.rules_vessel_card_entries(container_id))
            selected = getattr(self, "_rules_hand_pick" if zone == "hand" else "_rules_vessel_pick", None)
            index = next((i for i, entry in enumerate(entries)
                          if selected == (container_id, entry["id"]) and entry["cardId"] == card_id),
                         player["zones"][zone].index(card_id))
            entries.pop(index)
            player["zones"][zone].pop(index)
        elif zone in {"graveyard", "exile"} and self.rules_engine.get("enabled"):
            entries = self.rules_offboard_card_entries(container_id, zone)
            selected = getattr(self, "_rules_offboard_pick", None)
            if selected and selected[:2] == (container_id, zone):
                index = next((i for i, e in enumerate(entries) if e["id"] == selected[2] and e["cardId"] == card_id), None)
                if index is None:
                    return None
            else:
                index = player["zones"][zone].index(card_id)
            entries.pop(index)
            player["zones"][zone].pop(index)
        elif zone == "deck" and getattr(self, "_rules_deck_pick", None) is not None:
            selected_container, index = self._rules_deck_pick
            if (selected_container != container_id or type(index) is not int
                    or not 0 <= index < len(player["zones"][zone])
                    or player["zones"][zone][index] != card_id):
                return None
            player["zones"][zone].pop(index)
        else:
            player["zones"][zone].remove(card_id)
        self.bump_rules_zone_entry_version(container_id, zone, card_id)
        if zone == "graveyard" and self.rules_engine.get("enabled"):
            self.rules_engine["limboExitTurn"] = self.phase_tracker["turn"]
        if zone == "receptacle" and self.rules_engine.get("enabled"):
            left = self.rules_engine.setdefault("leftVesselCards", [])
            if f"{owner_id}:{card_id}" not in left:
                left.append(f"{owner_id}:{card_id}")
        self.rules_engine.get("zoneEntryTurns", {}).pop(
            f"{container_id}:{zone}:{card_id}", None
        )
        if card_id not in player["zones"][zone]:
            player.setdefault("zoneOwners", {}).setdefault(zone, {}).pop(card_id, None)
        if self.rules_engine["enabled"]:
            self.rules_engine["playPermissions"] = [
                entry for entry in self.rules_engine.get("playPermissions") or []
                if not (
                    entry.get("playerId") == owner_id
                    and entry.get("fromZone") == zone
                    and entry.get("cardId") == card_id
                )
            ]
        return owner_id

    def rules_zone_move_destination(self, container_id, zone, card_id, owner_id,
                                    position="top", *, from_field=False):
        """Resolve destination replacements without extracting or recording an entry."""
        marked = card_id in (getattr(self, "rules_engine", {}).get("limboDrawn", {}).get(owner_id) or [])
        if (zone in {"deck", "graveyard"} and self.rules_exiles_incoming_manifestations(container_id, card_id)
                or marked and (zone in {"deck", "graveyard"} or from_field and zone != "receptacle")):
            return owner_id, "exile", "top"
        return container_id, zone, position

    def put_zone_card(self, container_id, zone, card_id, owner_id, position="top", *,
                      limbo_reason="move", from_zone=None):
        container_id, zone, position = self.rules_zone_move_destination(
            container_id, zone, card_id, owner_id, position,
        )
        player = self.players.get(container_id)
        if player is None:
            return False
        marked_cards = (
            self.rules_engine.get("limboDrawn", {}).get(owner_id)
            if hasattr(self, "rules_engine") else None
        )
        if marked_cards and card_id in marked_cards:
            # Quasimillenary: cards drawn from Limbo are exiled instead of
            # returning to Limbo or the deck; they stay marked until they end
            # in the Vessel or the exile.
            if zone in {"exile", "receptacle"}:
                marked_cards.remove(card_id)
        zone_entries = None
        if zone in {"hand", "receptacle"} and self.rules_engine.get("enabled"):
            zone_entries = (self.rules_hand_card_entries(container_id) if zone == "hand"
                            else self.rules_vessel_card_entries(container_id))
        elif zone in {"graveyard", "exile"} and self.rules_engine.get("enabled"):
            zone_entries = self.rules_offboard_card_entries(container_id, zone)
        if position == "bottom":
            player["zones"][zone].append(card_id)
            if zone_entries is not None:
                zone_entries.append({"id": new_id(), "cardId": card_id})
        else:
            player["zones"][zone].insert(0, card_id)
            if zone_entries is not None:
                zone_entries.insert(0, {"id": new_id(), "cardId": card_id})
        player.setdefault("zoneOwners", {}).setdefault(zone, {})[card_id] = owner_id
        self.bump_rules_zone_entry_version(container_id, zone, card_id)
        if (
            zone == "deck"
            and position == "bottom"
            and getattr(self, "rules_engine", {}).get("enabled")
            and self.card_rules.get(card_id, {}).get(
                "shuffleWhenPutDeckBottom"
            )
        ):
            # "If X is put on the bottom of the deck, shuffle it" (The Stomper,
            # Gomeran, Agrupol, Carcass Devourer...). Only with the assisted
            # rules: a manual table shuffles by hand. Logged, so the players
            # know why a card sent under the deck can come back soon.
            random.shuffle(player["zones"]["deck"])
            public = from_zone in {"battlefield", "graveyard", "exile", "receptacle"}
            self.add_log(container_id, "rules_deck_bottom_shuffle", {
                "ownerId": container_id,
                **({"cardId": card_id} if public else {}),
            })
        if hasattr(self, "rules_engine"):
            self.rules_engine.setdefault("zoneEntryTurns", {})[
                f"{container_id}:{zone}:{card_id}"
            ] = int(self.phase_tracker.get("turn") or 1)
        if zone in {"deck", "exile"} and hasattr(self, "rules_engine"):
            self.clear_rules_effect_memories(owner_id, card_id)
        if (zone == "graveyard" and from_zone != "graveyard"
                and getattr(self, "rules_engine", {}).get("enabled")):
            self.record_rules_limbo_entry(owner_id, card_id, limbo_reason, from_zone=from_zone)
        return True

    @staticmethod
    def destination_error(card_owner_id, container_id, zone):
        if zone == "receptacle":
            if card_owner_id == container_id:
                return "A card cannot enter its owner's Empathic Vessel."
        elif card_owner_id != container_id:
            return "A card can only enter its owner's Deck, Hand, Limbo, or Exile."
        return None

    def rules_stack_reserved_hand_count(self, container_id, card_id):
        """Copies of a Hand card declared on the Stack that must stay in Hand until they resolve."""
        if not self.rules_engine["enabled"]:
            return 0
        return sum(
            1 for action in self.rules_engine["actionStack"]
            if action.get("controllerId") == container_id
            and not action.get("sourceOnStack")
            and not action.get("isStackCopy")
            and (action.get("source") or {}).get("zone") == "hand"
            and (action.get("source") or {}).get("cardId") == card_id
        )

    def rules_source_reservation_error(self, container_id, zone, card_id):
        if not self.rules_engine["enabled"] or zone != "hand":
            return None
        reserved = self.rules_stack_reserved_hand_count(container_id, card_id)
        available = self.players.get(container_id, {}).get("zones", {}).get("hand", []).count(card_id)
        if reserved and available <= reserved:
            return "A card declared in the Stack cannot leave your Hand before it resolves."
        return None

    @replacement_checkpoint("zone_move")
    def move_zone_card(self, from_container_id, from_zone, to_container_id, to_zone, card_id, position="top",
                       limbo_reason="discard"):
        intended_zone = to_zone
        owner_id = self.card_owner_in_zone(from_container_id, from_zone, card_id)
        if owner_id is None or card_id not in self.players[from_container_id]["zones"][from_zone]:
            return "Card not found in source zone.", None
        reservation_error = self.rules_source_reservation_error(from_container_id, from_zone, card_id)
        if reservation_error:
            return reservation_error, owner_id
        error = self.destination_error(owner_id, to_container_id, to_zone)
        if error:
            return error, owner_id
        if (limbo_reason == "discard" and to_zone == "graveyard"
                and self.rules_discard_support_replacement(from_container_id, from_zone, card_id)):
            self.rules_put_discarded_card_in_support(from_container_id, from_zone, card_id)
            return None, owner_id
        entry_version = self.rules_zone_entry_version(from_container_id, from_zone, card_id)
        hand_entries = list(self.rules_hand_card_entries(from_container_id)) if (
            self.rules_engine.get("enabled") and from_zone == to_zone == "hand" and from_container_id == to_container_id
        ) else None
        vessel_entries = list(self.rules_vessel_card_entries(from_container_id)) if (
            self.rules_engine.get("enabled") and from_zone == to_zone == "receptacle" and from_container_id == to_container_id
        ) else None
        offboard_entries = list(self.rules_offboard_card_entries(from_container_id, from_zone)) if (
            self.rules_engine.get("enabled") and from_zone == to_zone and from_zone in {"graveyard", "exile"} and from_container_id == to_container_id
        ) else None
        previous_limbo_exit_turn = self.rules_engine.get("limboExitTurn") if (
            self.rules_engine.get("enabled")
            and from_container_id == to_container_id
            and from_zone == to_zone == "graveyard"
        ) else None
        offboard_pick = getattr(self, "_rules_offboard_pick", None)
        self.take_zone_card(from_container_id, from_zone, card_id)
        to_container_id, to_zone, position = self.rules_zone_move_destination(
            to_container_id, to_zone, card_id, owner_id, position,
        )
        self.put_zone_card(to_container_id, to_zone, card_id, owner_id, position,
                           limbo_reason=limbo_reason, from_zone=from_zone)
        if (from_container_id, from_zone) == (to_container_id, to_zone):
            # Changing order within a zone does not create a new card instance.
            self.rules_engine["zoneEntryVersions"][f"{to_container_id}:{to_zone}:{card_id}"] = entry_version
            if hand_entries is not None:
                self.rules_reorder_hand_entries(to_container_id, hand_entries)
            if vessel_entries is not None:
                self.rules_reorder_vessel_entries(to_container_id, vessel_entries)
            if offboard_entries is not None:
                picked = next(e for e in offboard_entries if e["cardId"] == card_id and (
                    not offboard_pick or offboard_pick[:2] != (from_container_id, from_zone) or e["id"] == offboard_pick[2]))
                offboard_entries.remove(picked)
                offboard_entries.insert(0, picked) if position != "bottom" else offboard_entries.append(picked)
                self.rules_engine["_offboardEntries"][to_container_id][to_zone] = offboard_entries
            if from_zone == "graveyard":
                self.rules_engine["limboExitTurn"] = previous_limbo_exit_turn
        if (
            self.rules_engine.get("enabled")
            and intended_zone == "graveyard"
            and from_zone in {"hand", "deck"}
        ):
            # Only a discard is a discard: a Tribute moved from the Hand is not
            if limbo_reason == "discard":
                self._rules_record_replaced_discard(owner_id, from_zone, intended_zone,
                    card_id=card_id, destination=to_zone, position=position)
        if (
            self.rules_engine.get("enabled")
            and from_zone == "deck" and to_zone == "hand"
            and position == "bottom"
            and self.current_phase_id() not in {
                "recovery", "recovery_start", "recovery_draw", "recovery_end",
            }
            and to_container_id in self.players
        ):
            self.record_rules_observed_event("cards_drawn", to_container_id,
                drawBatchId=getattr(self, "_rules_draw_batch_id", None), cardId=card_id,
                handEntryId=self.rules_hand_card_entries(to_container_id)[-1]["id"])
            drawn_log = self.rules_engine.setdefault("drawnOutsideRecovery", {})
            entry = drawn_log.get(to_container_id)
            if not entry or entry.get("turn") != self.phase_tracker["turn"]:
                entry = drawn_log[to_container_id] = {"turn": self.phase_tracker["turn"], "cardIds": []}
            entry["cardIds"].append(card_id)
        if to_zone in {"deck", "exile"}:
            self.clear_rules_effect_memories(owner_id, card_id)
        return None, owner_id

    def record_rules_limbo_entry(self, owner_id, card_id, reason, *,
                                 from_zone=None):
        if owner_id not in self.players or not card_id:
            return None
        entry = {
            "id": new_id(),
            "ownerId": owner_id,
            "cardId": card_id,
            "reason": str(reason or "")[:32],
            "fromZone": str(from_zone or "")[:32] or None,
            "turn": self.phase_tracker["turn"],
        }
        self.rules_engine.setdefault("recentLimboEntries", []).append(entry)
        self.record_rules_observed_event(
            "card_entered_limbo", owner_id, cardId=card_id, reason=entry["reason"],
        )
        if self.card_rules.get(card_id, {}).get("type") == "manifestation":
            self.record_rules_observed_event(
                "manifestation_entered_limbo", owner_id, cardId=card_id,
            )
        self.rules_engine["recentLimboEntries"] = [
            current
            for current in self.rules_engine["recentLimboEntries"]
            if int(current.get("turn") or 0) >= self.phase_tracker["turn"] - 1
        ]
        return entry

    def rules_points_changes_prevented(self):
        return any(
            effect.get("kind") == "prevent_point_changes"
            for effect in self.rules_engine.get("ongoingEffects") or []
        )

    def rules_score_count(self, count_kind, player_id, action):
        target_player_id = next((
            entry.get("playerId") for entry in action.get("targets") or []
            if entry.get("kind") == "player"
        ), None)
        if count_kind == "target_player_confrontation_non_token_manifestations":
            return (
                sum(
                    1 for entry in self.rules_confrontation_items(target_player_id)
                    if not entry.get("isTokenCard") and not entry.get("isCopy")
                )
                if target_player_id in self.players else 0
            )
        if count_kind == "own_interzone_manifestations":
            return len(self.rules_confrontation_items(player_id, ("interzone",)))
        if count_kind == "own_manifestations_in_vessels":
            return sum(
                1
                for container in self.players.values()
                for card_id in container["zones"]["receptacle"]
                if container["zoneOwners"].get("receptacle", {}).get(
                    card_id, container["id"]
                ) == player_id
                and self.card_rules.get(card_id, {}).get("type") == "manifestation"
            )
        if count_kind == "own_exhausted_cards":
            return sum(
                1 for entry in self.battlefield
                if self.rules_item_controller_id(entry) == player_id
                and int(round(float(entry.get("rotation") or 0))) % 180
            )
        if count_kind == "source_base_power":
            source_item = self.find_battlefield_item(
                (action.get("source") or {}).get("itemId")
            )
            if source_item is not None:
                return self.rules_manifestation_base_power(source_item)
            return int(self.card_rules.get(
                (action.get("source") or {}).get("cardId"), {}
            ).get("power") or 0)
        if count_kind == "source_current_power":
            source_item = self.find_battlefield_item(
                (action.get("source") or {}).get("itemId")
            )
            if source_item is not None:
                return max(
                    0,
                    int(self.rules_manifestation_characteristics(source_item)["power"]),
                )
            return max(0, int(self.card_rules.get(
                (action.get("source") or {}).get("cardId"), {}
            ).get("power") or 0))
        if count_kind == "source_card_points":
            return int((self.card_points or {}).get(
                (action.get("source") or {}).get("cardId"), 0
            ) or 0)
        if count_kind == "excess_power_over_target_first_manifestation":
            source_item = self.find_battlefield_item(
                (action.get("source") or {}).get("itemId")
            )
            first_item = self.find_battlefield_item(
                (self.rules_engine.get("firstManifestationItemIds") or {}).get(
                    target_player_id
                )
            )
            source_power = (
                self.rules_manifestation_characteristics(source_item)["power"]
                if source_item is not None else int(self.card_rules.get(
                    (action.get("source") or {}).get("cardId"), {}
                ).get("power") or 0)
            )
            return max(
                0,
                source_power
                - (self.rules_manifestation_characteristics(first_item)["power"]
                   if first_item is not None else 0),
            )
        return 0

    def adjust_rules_score(self, player_id, delta, observe=True):
        if player_id not in self.players:
            return 0
        delta = int(delta or 0)
        if delta and self.rules_points_changes_prevented():
            return 0
        if delta and self.rules_balance_redirect(player_id, delta, observe):
            return 0
        self.players[player_id]["score"] = int(
            self.players[player_id].get("score") or 0
        ) + delta
        if delta < 0:
            self.record_rules_observed_event("points_lost", player_id)
        elif delta > 0 and observe:
            self.record_rules_observed_event("points_gained", player_id)
        return delta

    def rules_vessel_total(self, player_id):
        """Points in a player's Empathic Vessel: card points plus effect points."""
        player = self.players[player_id]
        return int(player.get("score") or 0) + sum(
            int((self.card_points or {}).get(card_id, 0))
            for card_id in player["zones"]["receptacle"]
        )

    def rules_balance_blocks(self, player_id, delta):
        """Balance of the Spirit: True when this player cannot take this point change."""
        if not delta or player_id not in self.players:
            return False
        totals = {pid: self.rules_vessel_total(pid) for pid in self.players}
        others = [pid for pid in self.players if pid != player_id]
        mine = totals[player_id]
        if delta > 0:
            return all(mine > totals[pid] for pid in others)
        return all(mine < totals[pid] for pid in others)

    def rules_point_cost_unpayable(self, player_id):
        """A Point cost cannot be paid while point changes are prevented or redirected away."""
        if self.rules_points_changes_prevented():
            return True
        return bool(
            self.rules_engine.get("enabled") and len(self.players) >= 2
            and self.rules_active_passive_sources("balance_points")
            and self.rules_balance_blocks(player_id, -1)
        )

    def rules_balance_redirect(self, player_id, delta, observe=True):
        """Balance of the Spirit: the richest player cannot gain nor the poorest lose."""
        if (
            not self.rules_engine.get("enabled")
            or getattr(self, "_balance_guard", False)
            or len(self.players) < 2
            or not self.rules_active_passive_sources("balance_points")
        ):
            return False
        if not self.rules_balance_blocks(player_id, delta):
            return False
        others = [pid for pid in self.players if pid != player_id]
        self._balance_guard = True
        try:
            for pid in others:
                self.adjust_rules_score(pid, delta, observe)
        finally:
            self._balance_guard = False
        return True

    def record_rules_observed_event(self, kind, player_id, **data):
        """Remember an event that battlefield watchers react to at the next flush."""
        if not self.rules_engine.get("enabled") or player_id not in self.players:
            return
        self.rules_engine.setdefault("observedEvents", []).append(
            {"kind": kind, "playerId": player_id, **data}
        )

    def queue_rules_observed_event_triggers(self, defer=True):
        events = self.rules_engine.get("observedEvents") or []
        self.rules_engine["observedEvents"] = []
        grouped = []
        seen = set()
        draw_groups = {}
        for event in events:
            if event["kind"] == "cards_drawn":
                key = (event["playerId"], event.get("drawBatchId"))
                if key not in draw_groups:
                    draw_groups[key] = {**event, "_drawnCards": []}
                    grouped.append(draw_groups[key])
                if event.get("cardId") and event.get("handEntryId"):
                    draw_groups[key]["_drawnCards"].append({
                        "cardId": event["cardId"], "handEntryId": event["handEntryId"],
                    })
                continue
            if event["kind"] in {
                "points_lost", "cards_discarded", "deck_cards_discarded", "cards_drawn",
                "points_gained",
            }:
                key = (event["kind"], event["playerId"],
                       event.get("drawBatchId") if event["kind"] == "cards_drawn" else None)
                if key in seen:
                    continue
                seen.add(key)
            grouped.append(event)
        queued = []
        for event in grouped:
            if event["kind"] == "card_discarded":
                source = event["_source"]
                queued.extend(self.queue_rules_triggers(
                    event["cardId"], event["playerId"], "discarded", zone=source["zone"],
                    face_up=True, event_controller_id=event["playerId"], defer=defer,
                    controller_id=event["playerId"], discard_source=source,
                ))
                continue
            if event["kind"] == "card_entered_limbo":
                card_id = event.get("cardId")
                event_names = ["enters_limbo"]
                if event.get("reason") == "discard" and not event.get("_selfDiscardRecorded"):
                    event_names.append("discarded")
                for event_name in event_names:
                    queued.extend(self.queue_rules_triggers(
                        card_id, event["playerId"], event_name, zone="graveyard",
                        face_up=True, event_controller_id=event["playerId"],
                        defer=defer, controller_id=event["playerId"],
                    ))
                continue
            for source in list(self.battlefield):
                if not self.rules_item_effects_active(source):
                    continue
                actions = self.queue_rules_triggers(
                    source.get("cardId"), source.get("ownerId"), event["kind"],
                    item_id=source.get("id"), face_up=True,
                    event_controller_id=event["playerId"], defer=defer,
                    controller_id=self.rules_item_controller_id(source),
                )
                for action in actions:
                    if event["kind"] == "cards_drawn" and ((action.get("ability") or {}).get("result") or {}).get("kind") == "gorlok_peek":
                        action["_drawEvent"] = {"playerId": event["playerId"],
                            "cards": [dict(card) for card in event["_drawnCards"]]}
                queued.extend(actions)
        return queued

    def create_rules_effect_memory(self, owner_id, card_id, kind, *,
                                   controller_id=None, source_action_id=None,
                                   data=None):
        if owner_id not in self.players or not card_id or not kind:
            return None
        memory = {
            "id": new_id(),
            "ownerId": owner_id,
            "controllerId": (
                controller_id if controller_id in self.players else owner_id
            ),
            "cardId": card_id,
            "kind": kind,
            "sourceActionId": source_action_id,
            "createdTurn": self.phase_tracker["turn"],
            "data": dict(data or {}),
        }
        self.rules_engine["effectMemories"].append(memory)
        return memory

    def clear_rules_effect_memories(self, owner_id, card_id):
        removed = [
            memory for memory in self.rules_engine.get("effectMemories") or []
            if memory.get("ownerId") == owner_id
            and memory.get("cardId") == card_id
            # Another physical copy may enter a Deck/Exile while the card
            # carrying this memory is still on the field or in Stalemate.
            and self.find_battlefield_item((memory.get("data") or {}).get("itemId")) is None
        ]
        if removed:
            removed_ids = {memory["id"] for memory in removed}
            self.rules_engine["effectMemories"] = [
                memory for memory in self.rules_engine["effectMemories"]
                if memory.get("id") not in removed_ids
            ]
        return removed

    def restore_rules_item_memories(self, item):
        """Memories survive Limbo/Hand visits; copies never inherit the real card's memory."""
        if not item or item.get("isCopy") or item.get("isTokenCard"):
            return
        for memory in self.rules_effect_memories_for(item.get("ownerId"), item.get("cardId")):
            data = memory.get("data") or {}
            if data.get("itemId") and self.find_battlefield_item(data["itemId"]) is None:
                data["itemId"] = item["id"]
            if (
                data.get("itemId") == item.get("id")
                and memory.get("kind") == "return_to_vessel_on_effect_exit"
                and data.get("containerId") in self.players
            ):
                item["returnToVesselId"] = data["containerId"]

    def rules_effect_memories_for(self, owner_id, card_id, kind=None):
        return [
            memory for memory in self.rules_engine.get("effectMemories") or []
            if memory.get("ownerId") == owner_id
            and memory.get("cardId") == card_id
            and (kind is None or memory.get("kind") == kind)
        ]

    def remove_rules_effect_memory(self, memory_id):
        memory = next((
            entry for entry in self.rules_engine.get("effectMemories") or []
            if entry.get("id") == memory_id
        ), None)
        if memory:
            self.rules_engine["effectMemories"].remove(memory)
        return memory

    def suspend_zone_card(self, container_id, zone, card_id,
                          source_effect_id=None, **metadata):
        """Remove a card from normal game zones without treating it as Exiled."""
        owner_id = self.card_owner_in_zone(container_id, zone, card_id)
        if owner_id is None or card_id not in self.players[container_id]["zones"][zone]:
            return "Card not found in source zone.", None
        reservation_error = self.rules_source_reservation_error(container_id, zone, card_id)
        if reservation_error:
            return reservation_error, None
        self.take_zone_card(container_id, zone, card_id)
        suspended = {
            "id": new_id(),
            "cardId": card_id,
            "ownerId": owner_id,
            "fromContainerId": container_id,
            "fromZone": zone,
            "sourceEffectId": source_effect_id,
            **metadata,
        }
        self.rules_engine["suspendedCards"].append(suspended)
        return None, suspended

    def restore_suspended_card(self, suspension_id, zone="hand", position="top"):
        suspended = next((
            entry for entry in self.rules_engine.get("suspendedCards") or []
            if entry.get("id") == suspension_id
        ), None)
        if suspended is None:
            return "Suspended card not found.", None
        owner_id = suspended.get("ownerId")
        if owner_id not in self.players or zone not in ALL_ZONES:
            return "Suspended card cannot return to that zone.", None
        error = self.destination_error(owner_id, owner_id, zone)
        if error:
            return error, None
        self.rules_engine["suspendedCards"].remove(suspended)
        self.put_zone_card(owner_id, zone, suspended["cardId"], owner_id, position)
        return None, suspended

    def rules_active_suspension_sources(self, zone):
        threshold_key = "graveyard" if zone == "graveyard" else zone
        candidates = []
        for item in self.rules_confrontation_items():
            if not self.rules_item_effects_active(item):
                continue
            threshold = self.rules_item_card_rules(item).get(
                "suspensionThresholds", {}
            ).get(threshold_key)
            if (
                isinstance(threshold, (int, float))
                and self.rules_manifestation_characteristics(item)["power"] >= threshold
            ):
                candidates.append(item)
        return candidates

    def rules_active_suspension_source(self, zone):
        return next(iter(self.rules_active_suspension_sources(zone)), None)

    def rules_competing_replacements_possible(self):
        if any(self.rules_field_zone(item) == "interzone" and not item.get("outcastOff")
               for item in self.rules_active_passive_sources("swap_with_targeted_confrontation_manifestation")):
            return True
        if self.rules_engine.get("enabled") and any(
            self.rules_discard_support_available(pid, zone, card_id)
            for pid, player in self.players.items() for zone in ("hand", "deck")
            for card_id in player["zones"][zone]
        ):
            return True
        sources = {item['id'] for zone in ('deck', 'graveyard')
                   for item in self.rules_active_suspension_sources(zone)}
        exile_effect = any(e.get('kind') == 'exile_incoming_manifestations' for e in self.rules_engine['ongoingEffects'])
        marked = any(self.rules_engine.get('limboDrawn', {}).values())
        field_replacement = any(i.get('exileIfLeaves') or i.get('exileInsteadOfLeaving') or i.get('returnToVesselId')
                                or self.rules_item_card_rules(i).get('exileIfLeavesConfrontationByEffect') for i in self.battlefield)
        return (len(sources) > 1 or bool(sources) and (exile_effect or marked or field_replacement)
                or any(i.get('returnToVesselId') and (exile_effect or marked or i.get('exileIfLeaves')
                                                     or i.get('exileInsteadOfLeaving')) for i in self.battlefield))

    def rules_discard_support_available(self, container_id, zone, card_id):
        return bool(self.rules_engine.get("enabled") and zone in {"hand", "deck"}
                    and any(entry.get("kind") == "discard_to_support_optional"
                            for entry in self.card_rules.get(card_id, {}).get("passiveEffects") or [])
                    and not self.rules_support_entry_locked(container_id, put=True))

    def rules_discard_support_replacement(self, container_id, zone, card_id):
        if not self.rules_discard_support_available(container_id, zone, card_id):
            return False
        owner_id = self.card_owner_in_zone(container_id, zone, card_id)
        key = f"discard-support|{container_id}|{zone}|{card_id}|{self.rules_zone_entry_version(container_id, zone, card_id)}"
        return self.rules_optional_replacement_decision(key, owner_id, {
            "purpose": "discard_support_replacement", "sourceCardId": card_id, "relatedCardId": card_id,
            "headingKey": "rulesDiscardSupportHeading", "textKey": "rulesDiscardSupportText",
            "yesKey": "rulesDiscardSupportYes", "noKey": "rulesDiscardSupportNo",
        })

    def rules_optional_replacement_decision(self, key, player_id, details, *, internal_default=False):
        supplied = getattr(self, "_rules_replacement_orders", {}).get(key)
        if supplied:
            return supplied == ["yes"]
        if getattr(self, "_rules_replacement_running", False):
            raise ReplacementOrderRequired(key, player_id, [], choice={
                "kind": "binary_choice", "_optionalReplacement": True, **details,
            })
        return internal_default

    def rules_put_discarded_card_in_support(self, container_id, zone, card_id):
        owner_id = self.take_zone_card(container_id, zone, card_id)
        item = {"id": new_id(), "ownerId": owner_id, "controllerId": owner_id,
                "cardId": card_id, "x": 740.0,
                "y": 800.0 if self.players[owner_id].get("seat") != 1 else 525.0,
                "faceUp": True, "rotation": 0.0, "counters": {}, "stackedOn": None}
        self.mark_rules_support_entry(item)
        self.apply_rules_entering_manifestation_replacements(item)
        self.battlefield.append(item)
        self._rules_record_replaced_discard(owner_id, zone, "graveyard", card_id=card_id,
            destination="battlefield", item_id=item["id"])
        self.queue_rules_effect_support_entry(item, from_zone=zone)
        return item

    def rules_effect_move_replacement(self, owner_id, from_zone, container_id, zone, card_id, item=None, *, exclude_source_id=None, discard=False, allow_discard_support=True):
        """Order simultaneous replacements; the first one moves the card out of its source."""
        from .replacements import ReplacementOrderRequired
        effects = []
        def add(key, controller, source_card, kind, destination, source_item=None):
            if any(e['actionId'] == key for e in effects):
                return
            effects.append({'actionId': key, 'controllerId': controller or owner_id,
                            'cardId': source_card, 'replacementKind': kind,
                            '_destination': destination, '_sourceItem': source_item})
        if discard and allow_discard_support and zone == "graveyard" and self.rules_discard_support_available(owner_id, from_zone, card_id):
            add("discard-support", owner_id, card_id, "support", None)
        for affected_zone in {from_zone, zone} & {'deck', 'graveyard'}:
            for source in self.rules_active_suspension_sources(affected_zone):
                if source['id'] == exclude_source_id:
                    continue
                add('suspend:' + source['id'], self.rules_item_controller_id(source), source['cardId'],
                    'suspend', None, source)
        if zone in {'deck', 'graveyard', 'interzone'} and self.card_rules.get(card_id, {}).get('type') == 'manifestation':
            for effect in self.rules_engine['ongoingEffects']:
                if effect.get('kind') == 'exile_incoming_manifestations' and (effect.get('target') or {}).get('playerId') == container_id:
                    add('exile:' + str(effect.get('actionId') or effect.get('id')), effect.get('controllerId'),
                        (effect.get('source') or {}).get('cardId') or '36l7iw5m5hk1pmr_en', 'exile', (owner_id, 'exile'))
        if (card_id in (self.rules_engine.get('limboDrawn', {}).get(owner_id) or [])
                and (zone in {'deck', 'graveyard'} or from_zone == 'battlefield' and zone != 'receptacle')):
            add('quasimillenary:' + owner_id, owner_id, 'v6slubph4q5ijfb_en', 'exile', (owner_id, 'exile'))
        if item:
            controller = self.rules_item_controller_id(item)
            if item.get('exileIfLeaves') and zone in {'graveyard', 'hand', 'deck'}:
                add('exile-on-leave:' + item['id'], controller, card_id, 'exile', (owner_id, 'exile'))
            if self.rules_field_zone(item) == 'confrontation':
                if item.get('returnToVesselId') in self.players and zone != 'receptacle':
                    add('vessel:' + item['id'], item['returnToVesselId'], card_id, 'receptacle', (item['returnToVesselId'], 'receptacle'))
                if item.get('exileInsteadOfLeaving') and zone != 'exile':
                    add('catacomb:' + item['id'], controller, 'inner-deserts-067', 'exile', (owner_id, 'exile'))
                if zone != 'exile' and self.rules_item_card_rules(item).get('exileIfLeavesConfrontationByEffect') and self.rules_item_effects_active(item):
                    add('exile-cz:' + item['id'], controller, card_id, 'exile', (owner_id, 'exile'))
        if not effects:
            return None
        priority = getattr(self, '_rules_replacement_priority', None) or (self.rules_lowest_confrontation_power_player() if self.current_phase_group() == 'confrontation'
                    else self.rules_engine.get('lastConfrontationWinnerId')) or self.rules_engine.get('priorityPlayerId')
        controllers = [pid for pid in self.players if pid != priority] + ([priority] if priority in self.players else [])
        # Non-priority player's group resolves first (last group placed on the Stack).
        group = next([e for e in effects if e['controllerId'] == pid] for pid in controllers
                     if any(e['controllerId'] == pid for e in effects))
        signatures = {(e['replacementKind'], tuple(e['_destination'] or ()),
                       (e['_sourceItem'] or {}).get('id')) for e in group}
        selected = group[0]
        if len(signatures) > 1:
            key = '|'.join([owner_id, from_zone, container_id, zone, card_id,
                            str((item or {}).get('id') or ''), *sorted(e['actionId'] for e in group)])
            supplied = getattr(self, '_rules_replacement_orders', {}).get(key)
            if not supplied and getattr(self, '_rules_replacement_running', False):
                raise ReplacementOrderRequired(key, group[0]['controllerId'], [
                    {k: v for k, v in e.items() if not k.startswith('_')} for e in group])
            if supplied:
                selected = next(e for e in group if e['actionId'] == supplied[-1])
        if selected["replacementKind"] == "support" and not self.rules_discard_support_replacement(owner_id, from_zone, card_id):
            return self.rules_effect_move_replacement(owner_id, from_zone, container_id, zone, card_id, item,
                exclude_source_id=exclude_source_id, discard=discard, allow_discard_support=False)
        return selected

    def resolve_rules_replacement_order(self, player_id, choice, card_ids):
        expected = [e['actionId'] for e in choice['actions']]
        valid_optional = choice.get("_optionalReplacement") and card_ids in (["yes"], ["no"])
        if not valid_optional and (not isinstance(card_ids, list) or not all(isinstance(key, str) for key in card_ids) or len(card_ids) != len(expected) or set(card_ids) != set(expected)):
            return 'Order every replacement exactly once.', None
        orders = {**choice['_orders'], choice['_orderKey']: list(card_ids)}
        self.rules_engine['pendingChoice'] = choice['_originalChoice']
        self.rules_engine['priorityPlayerId'] = choice['_priorityPlayerId']
        self.rules_engine['priorityPasses'] = choice['_priorityPasses']
        previous = getattr(self, '_rules_replacement_orders', {})
        previous_random = getattr(self, '_rules_replacement_random_state', None)
        previous_priority = getattr(self, '_rules_replacement_priority', None)
        self._rules_replacement_orders = orders
        self._rules_replacement_random_state = choice['_randomState']
        self._rules_replacement_priority = choice['_replacementPriority']
        operation = choice['_operation']
        try:
            result = getattr(self, operation['method'])(*operation['args'], **operation['kwargs'])
        finally:
            self._rules_replacement_orders = previous
            self._rules_replacement_random_state = previous_random
            self._rules_replacement_priority = previous_priority
        if operation['shape'] == 'choice':
            return result
        if operation['shape'] in {'zone_move', 'zone_effect_move'}:
            error = result[0]
            return error, {"kind": "movement_replacement", "status": "continued" if self.rules_engine.get("pendingChoice") else "completed"}
        if operation['shape'] == 'priority':
            error, passed = result
            if error:
                return error, None
            payload = {'kind': 'replacement_order', 'playerId': player_id, 'choiceId': choice['id'],
                       'status': 'continued' if passed.get('status') == 'choice_required' else 'completed'}
            if payload['status'] == 'completed':
                payload['_priorityResults'] = [passed]
            return None, payload
        if operation['shape'] == 'declaration':
            error, action = result
            if error:
                return error, None
            payload = {'kind': 'replacement_order', 'playerId': player_id, 'choiceId': choice['id'],
                       'status': 'continued' if action.get('status') == 'choice_required' else 'completed'}
            if payload['status'] == 'completed':
                payload['_declaredActions'] = [action]
            return None, payload
        payload = {'kind': 'replacement_order', 'playerId': player_id, 'choiceId': choice['id'],
                   'status': 'continued' if (result or {}).get('status') == 'choice_required' else 'completed'}
        if operation['shape'] == 'resolution' and (result or {}).get('status') == 'resolved':
            payload['_resolvedActions'] = [result]
        return None, payload

    def rules_hands_are_immune(self):
        return any(
            self.rules_manifestation_characteristics(item)["power"]
            >= int(self.rules_item_card_rules(item).get(
                "suspensionThresholds", {}
            ).get("handImmunity") or 999)
            for item in self.rules_confrontation_items()
            if self.rules_item_effects_active(item)
            if self.rules_item_card_rules(item).get(
                "suspensionThresholds", {}
            ).get("handImmunity")
        )

    def rules_hand_is_immune(self, player_id, controller_id):
        if self.rules_hands_are_immune():
            return True
        if player_id == controller_id:
            return False
        return any(
            self.rules_item_controller_id(source) == player_id
            for source in self.rules_active_passive_sources(
                "protect_controller_hand"
            )
        ) or bool(self.rules_active_passive_sources(
            "mutual_opponent_immunity"
        ))

    def release_rules_suspended_by(self, source_item_id, exile=False):
        released = [
            entry for entry in self.rules_engine.get("suspendedCards") or []
            if entry.get("sourceEffectId") == source_item_id
        ]
        if not released:
            return []
        released_ids = {entry["id"] for entry in released}
        self.rules_engine["suspendedCards"] = [
            entry for entry in self.rules_engine["suspendedCards"]
            if entry.get("id") not in released_ids
        ]
        shuffled_owner_ids = set()
        destinations = {}
        for entry in released:
            owner_id = entry.get("ownerId")
            zone = "exile" if exile else entry.get("returnZone") or "deck"
            replacement = self.rules_effect_move_replacement(
                owner_id, "suspended", owner_id, zone, entry['cardId'], exclude_source_id=source_item_id)
            if replacement and replacement['replacementKind'] == 'suspend':
                self.rules_engine['suspendedCards'].append({
                    'id': new_id(), 'cardId': entry['cardId'], 'ownerId': owner_id,
                    'fromContainerId': entry.get('fromContainerId') or owner_id,
                    'fromZone': entry.get('fromZone'),
                    'sourceEffectId': replacement['_sourceItem']['id'],
                })
                destinations[entry['id']] = 'suspended'
                continue
            recipient = owner_id
            if replacement:
                recipient, zone = replacement['_destination']
            recipient, zone, position = self.rules_zone_move_destination(
                recipient, zone, entry['cardId'], owner_id, 'bottom' if zone == 'deck' else 'top')
            self.put_zone_card(recipient, zone, entry['cardId'], owner_id, position)
            destinations[entry['id']] = zone
            if zone == "deck":
                shuffled_owner_ids.add(owner_id)
        for owner_id in shuffled_owner_ids:
            random.shuffle(self.players[owner_id]["zones"]["deck"])
        return [{
            "suspensionId": entry.get("id"),
            "cardId": entry.get("cardId"),
            "ownerId": entry.get("ownerId"),
            "fromZone": entry.get("fromZone"),
            "playableByPlayerId": entry.get("playableByPlayerId"),
            "destination": destinations[entry['id']],
        } for entry in released]

    def expire_rules_temporary_suspensions(self, completed_turn):
        expired = [
            entry for entry in self.rules_engine.get("suspendedCards") or []
            if entry.get("returnZone")
            and int(entry.get("returnTurn") or 0) <= int(completed_turn)
        ]
        for entry in expired:
            self.rules_engine["suspendedCards"].remove(entry)
            owner_id = entry.get("ownerId")
            self.put_zone_card(
                owner_id, entry.get("returnZone"), entry.get("cardId"),
                owner_id, "top",
            )
        return expired

    def _rules_record_replaced_discard(self, owner_id, from_zone, intended_zone, *,
                                      card_id=None, destination=None, position="top",
                                      suspension_id=None, item_id=None):
        if intended_zone == "graveyard" and from_zone in {"hand", "deck"}:
            self.record_rules_observed_event("cards_discarded", owner_id)
            if from_zone == "deck":
                self.record_rules_observed_event("deck_cards_discarded", owner_id)
            if not self.rules_engine.get("enabled") or not any(
                (ability.get("trigger") or {}).get("event") == "discarded"
                for ability in self.card_rules.get(card_id, {}).get("triggeredAbilities") or []
            ):
                return
            source = {"cardId": card_id, "ownerId": owner_id, "containerId": owner_id, "zone": destination}
            if destination in {"graveyard", "exile"}:
                entries = self.rules_offboard_card_entries(owner_id, destination)
                entry = entries[-1] if position == "bottom" else entries[0]
                source["entryId"] = entry["id"]
            if suspension_id:
                source["suspensionId"] = suspension_id
            if item_id:
                source["itemId"] = item_id
            if destination == "graveyard":
                for event in reversed(self.rules_engine.get("observedEvents") or []):
                    if event["kind"] == "card_entered_limbo" and event.get("cardId") == card_id and event["playerId"] == owner_id:
                        event["_selfDiscardRecorded"] = True
                        break
            self.record_rules_observed_event("card_discarded", owner_id, cardId=card_id, _source=source)

    def rules_zone_move_replacement(self, from_container_id, from_zone, to_zone, card_id, to_container_id=None):
        """Apply replacements before an effect extracts a card from its zone."""
        owner_id = self.card_owner_in_zone(
            from_container_id, from_zone, card_id
        )
        if card_id not in self.players.get(from_container_id, {}).get("zones", {}).get(from_zone, []):
            return "Card not found in source zone.", owner_id, None
        if from_zone == "hand" and self.rules_hands_are_immune():
            return "Cards in Hand are Immune to cards and effects.", owner_id, None
        selected = self.rules_effect_move_replacement(
            owner_id, from_zone, to_container_id or owner_id, to_zone, card_id,
            discard=True,
        )
        if selected and selected["replacementKind"] == "support":
            item = self.rules_put_discarded_card_in_support(from_container_id, from_zone, card_id)
            return None, owner_id, {"status": "support", "itemId": item["id"], "cardId": card_id}
        suspension_source = (selected or {}).get('_sourceItem')
        if selected and selected['replacementKind'] != 'suspend':
            recipient, destination = selected['_destination']
            error, _owner = self.move_zone_card(from_container_id, from_zone, recipient, destination, card_id)
            if not error:
                self._rules_record_replaced_discard(owner_id, from_zone, to_zone,
                    card_id=card_id, destination=destination)
            return error, owner_id, ({'status': 'exiled', 'cardId': card_id, 'ownerId': owner_id,
                                      'fromZone': from_zone, 'destination': destination} if not error else None)
        if suspension_source:
            error, suspended = self.suspend_zone_card(
                from_container_id, from_zone, card_id,
                source_effect_id=suspension_source.get("id"),
            )
            if not error and suspended:
                self._rules_record_replaced_discard(owner_id, from_zone, to_zone,
                    card_id=card_id, destination="suspended", suspension_id=suspended["id"])
            return error, owner_id, ({
                "status": "suspended",
                "suspensionId": suspended.get("id"),
                "sourceItemId": suspension_source.get("id"),
                "cardId": card_id,
                "ownerId": owner_id,
            } if suspended else None)
        return None, owner_id, None

    @replacement_checkpoint("zone_effect_move")
    def move_zone_card_by_effect(self, from_container_id, from_zone,
                                 to_container_id, to_zone, card_id,
                                 position="top"):
        error, owner_id, replacement = self.rules_zone_move_replacement(
            from_container_id, from_zone, to_zone, card_id, to_container_id,
        )
        if error:
            return error, owner_id, replacement
        if not replacement:
            error, owner_id = self.move_zone_card(
                from_container_id, from_zone,
                to_container_id, to_zone, card_id, position,
            )
        if (
            not error
            and from_zone in {"graveyard", "receptacle"}
            and (replacement or (from_container_id, from_zone) != (to_container_id, to_zone))
            and self.card_rules.get(card_id, {}).get("type") == "manifestation"
        ):
            self.record_rules_observed_event(
                "manifestation_left_by_effect", from_container_id,
                cardId=card_id,
            )
        return error, owner_id, replacement

    def reset_cards_to_owners(self):
        self.forget_revealed_hand()
        cards_by_owner = {pid: [] for pid in self.players}
        for container_id, player in self.players.items():
            for zone, cards in player["zones"].items():
                for card_id in cards:
                    owner_id = self.card_owner_in_zone(container_id, zone, card_id)
                    if owner_id in cards_by_owner:
                        cards_by_owner[owner_id].append(card_id)
        for item in self.battlefield:
            if not item.get("isTokenCard") and not item.get("isCopy") and item.get("ownerId") in cards_by_owner:
                cards_by_owner[item["ownerId"]].append(item["cardId"])
        for suspended in self.rules_engine.get("suspendedCards") or []:
            if suspended.get("ownerId") in cards_by_owner:
                cards_by_owner[suspended["ownerId"]].append(suspended["cardId"])
        for owner_id, player in self.players.items():
            player["zones"] = {zone: [] for zone in ALL_ZONES}
            player["zoneOwners"] = {zone: {} for zone in ALL_ZONES}
            player["zones"]["deck"] = cards_by_owner[owner_id]
            player["zoneOwners"]["deck"] = {card_id: owner_id for card_id in cards_by_owner[owner_id]}
        self.battlefield = []
        self.rules_engine["suspendedCards"] = []
        self.rules_engine["effectMemories"] = []
        self.prune_rules_ongoing_effects()

    def reset_cards_to_active_decks(self, decks_by_player):
        """Discard every live card location and rebuild from saved deck definitions."""
        self.forget_revealed_hand()
        self.battlefield = []
        self.rules_engine["suspendedCards"] = []
        self.rules_engine["effectMemories"] = []
        self.prune_rules_ongoing_effects()
        for player_id, player in self.players.items():
            active = decks_by_player.get(player_id) or {}
            card_ids = list(active.get("cardIds") or [])
            player["zones"] = {zone: [] for zone in ALL_ZONES}
            player["zoneOwners"] = {zone: {} for zone in ALL_ZONES}
            player["zones"]["deck"] = card_ids
            player["zoneOwners"]["deck"] = {card_id: player_id for card_id in card_ids}
            player["cardRarities"] = dict(active.get("cardRarities") or {})
            player["sideboard"] = list(active.get("sideboardIds") or [])
            player["deckDefinition"] = active.get("deckDefinition")

    def replace_player_deck(self, player_id, card_ids, sideboard_ids, card_rarities, deck_definition):
        """Reset one player's physical cards without disturbing the opponent's board."""
        self.forget_revealed_hand(player_id)
        player = self.players[player_id]
        for container_id, container in self.players.items():
            for zone, cards in container["zones"].items():
                kept = [
                    card_id for card_id in cards
                    if self.card_owner_in_zone(container_id, zone, card_id) != player_id
                ]
                container["zones"][zone] = kept
                owners = container.setdefault("zoneOwners", {}).setdefault(zone, {})
                container["zoneOwners"][zone] = {
                    card_id: owners.get(card_id, container_id) for card_id in kept
                }
        player["zones"]["deck"] = list(card_ids)
        player["zoneOwners"]["deck"] = {card_id: player_id for card_id in card_ids}
        self.battlefield = [item for item in self.battlefield if item.get("ownerId") != player_id]
        self.rules_engine["suspendedCards"] = [
            entry for entry in self.rules_engine.get("suspendedCards") or []
            if entry.get("ownerId") != player_id
        ]
        self.rules_engine["effectMemories"] = [
            memory for memory in self.rules_engine.get("effectMemories") or []
            if memory.get("ownerId") != player_id
        ]
        self.prune_rules_ongoing_effects()
        player["cardRarities"] = dict(card_rarities)
        player["sideboard"] = list(sideboard_ids)
        player["deckDefinition"] = deck_definition

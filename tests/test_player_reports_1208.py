"""Retours joueurs du 08/12 : Pontificate, Consult/Kox, fond du deck."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_game_state import RealCardRulesCase  # noqa: E402


class PontificateTests(RealCardRulesCase):
    PONTIFICATE, PSYCHOWALL = "inner-deserts-094", "inner-deserts-022"
    ALL = (PONTIFICATE, PSYCHOWALL)

    def session(self):
        session, p1, p2 = self.make_session()
        session.rules_engine["enabled"] = True
        self.put(p1, "hand", ["m-0", "m-1", "m-2"])
        self.put(p2, "hand", ["m-3"])
        self.put(p1, "deck", [f"m-{i}" for i in range(4, 10)])
        self.put(p2, "deck", [f"m-{i}" for i in range(10, 16)])
        return session, p1, p2

    def resolve(self, session):
        return session.apply_rules_action_result({
            "id": "a", "controllerId": "p1",
            "source": {"cardId": self.PONTIFICATE, "ownerId": "p1"},
            "targets": [],
            "ability": self.ability(self.PONTIFICATE, "immediate-shuffle-hands-draw-four"),
        })

    def test_every_hand_goes_back_and_each_player_draws_four(self):
        session, p1, p2 = self.session()
        self.resolve(session)
        self.assertEqual(len(p1["zones"]["hand"]), 4)
        self.assertEqual(len(p2["zones"]["hand"]), 4)
        # nothing is lost: hand + deck still hold the same cards
        self.assertEqual(sorted(p1["zones"]["hand"] + p1["zones"]["deck"]),
                         sorted(["m-0", "m-1", "m-2"] + [f"m-{i}" for i in range(4, 10)]))
        self.assertEqual(sorted(p2["zones"]["hand"] + p2["zones"]["deck"]),
                         sorted(["m-3"] + [f"m-{i}" for i in range(10, 16)]))

    def test_short_deck_draws_what_is_left(self):
        session, p1, p2 = self.session()
        self.put(p2, "deck", [])
        self.resolve(session)
        self.assertEqual(p2["zones"]["hand"], ["m-3"])
        self.assertEqual(len(p1["zones"]["hand"]), 4)

    def test_psychowall_opponent_is_not_affected(self):
        session, p1, p2 = self.session()
        session.battlefield = [self.field_item("wall", "p2", self.PSYCHOWALL, field_zone="field")]
        self.assertTrue(session.rules_active_passive_sources("mutual_opponent_immunity"))
        deck_before = list(p2["zones"]["deck"])
        self.resolve(session)
        self.assertEqual(p2["zones"]["hand"], ["m-3"])
        self.assertEqual(p2["zones"]["deck"], deck_before)
        # its controller still shuffles and draws
        self.assertEqual(len(p1["zones"]["hand"]), 4)


class ConsultKoxTests(RealCardRulesCase):
    KOX, CONSULT = "40lqhpf5xr5v5sk_en", "9c7s9dn3sa5dcko_en"
    ALL = (KOX, CONSULT)

    def test_consult_never_puts_kox_into_support(self):
        session, p1, _p2 = self.make_session()
        session.rules_engine["enabled"] = True
        self.put(p1, "deck", [self.KOX, "m-5"])
        session.apply_rules_action_result({
            "id": "c", "controllerId": "p1", "source": {"cardId": self.CONSULT, "ownerId": "p1"},
            "targets": [{"kind": "player", "playerId": "p1"}],
            "ability": {"result": {"kind": "consult_support"}},
        })
        self.assertFalse(any(item["cardId"] == self.KOX for item in session.battlefield))
        self.assertEqual(p1["zones"]["deck"][0], self.KOX)


class DeckBottomShuffleTests(RealCardRulesCase):
    """Rapport 08/12 : « la pioche semble mélangée quand on met une carte dessous ».

    Seuls des textes de cartes mélangent (The Stomper, Gomeran, Agrupol,
    Carcass Devourer) : désormais annoncé dans le journal, et jamais à une
    table manuelle.
    """

    STOMPER = "om4qbiofb0ihq6p_en"
    ALL = (STOMPER,)

    def session(self, rules=True):
        session, p1, p2 = self.make_session()
        session.rules_engine["enabled"] = rules
        self.put(p1, "deck", [f"m-{i}" for i in range(12)])
        return session, p1, p2

    def test_plain_card_under_the_deck_keeps_the_order(self):
        session, p1, _p2 = self.session()
        self.put(p1, "hand", ["m-15"])
        before = list(p1["zones"]["deck"])
        error, _ = session.move_zone_card("p1", "hand", "p1", "deck", "m-15", "bottom")
        self.assertIsNone(error)
        self.assertEqual(p1["zones"]["deck"], before + ["m-15"])
        self.assertFalse(any(e["type"] == "rules_deck_bottom_shuffle" for e in session.log))

    def test_stomper_shuffle_is_logged_with_its_name_from_the_field(self):
        session, p1, _p2 = self.session()
        item = self.field_item("st", "p1", self.STOMPER)
        session.battlefield = [item]
        session._rules_remove_field_item(item, "p1", "deck", "bottom")
        self.assertEqual(sorted(p1["zones"]["deck"]), sorted([f"m-{i}" for i in range(12)] + [self.STOMPER]))
        entry = next(e for e in session.log if e["type"] == "rules_deck_bottom_shuffle")
        self.assertEqual(entry["details"], {"ownerId": "p1", "cardId": self.STOMPER})

    def test_stomper_from_hand_does_not_reveal_its_name(self):
        session, p1, _p2 = self.session()
        self.put(p1, "hand", [self.STOMPER])
        session.move_zone_card("p1", "hand", "p1", "deck", self.STOMPER, "bottom")
        entry = next(e for e in session.log if e["type"] == "rules_deck_bottom_shuffle")
        self.assertNotIn("cardId", entry["details"])

    def test_manual_table_never_shuffles_on_its_own(self):
        session, p1, _p2 = self.session(rules=False)
        self.put(p1, "hand", [self.STOMPER])
        before = list(p1["zones"]["deck"])
        session.move_zone_card("p1", "hand", "p1", "deck", self.STOMPER, "bottom")
        self.assertEqual(p1["zones"]["deck"], before + [self.STOMPER])


if __name__ == "__main__":
    unittest.main()

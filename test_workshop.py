"""Run with python -B test_workshop.py from this directory. No live server needed."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "server"))
import workshop
from main import CARD_POINTS, extract_deck_card_pools
from session import Session, validate_tournament_deck


class WorkshopTests(unittest.TestCase):
    def setUp(self):
        self.deck = json.loads((ROOT / "tests/fixtures/workshop-deck.json").read_text(encoding="utf-8"))
        self.room = Session(card_points=CARD_POINTS)
        self.room.workshop_enabled = True

    def prepare(self, seat="p1"):
        return workshop.prepare(self.room, seat, self.deck, CARD_POINTS)

    def test_manual_only(self):
        for mode, assisted, enabled in (("tournament", False, True), ("casual", True, True), ("casual", False, False)):
            self.room = Session(mode=mode, rules_beta=assisted)
            self.room.workshop_enabled = enabled
            with self.assertRaises(ValueError):
                self.prepare()

    def test_seats_and_current_sideboard(self):
        deck, cards = self.prepare()
        self.assertEqual(len(cards), 2)
        workshop.register(self.room, "p1", cards)
        main, reserve = extract_deck_card_pools(deck)
        self.assertEqual((len(main), len(reserve)), (30, 2))
        self.assertIsNone(validate_tournament_deck(main, reserve, self.room.card_points))
        self.assertTrue(set(cards).isdisjoint(self.prepare("p2")[1]))
        self.assertNotIn("customCards", deck)
        self.deck = deck
        self.assertEqual(self.prepare()[1], {})
        with self.assertRaises(ValueError):
            self.prepare("p2")

    def test_hidden(self):
        payload = {"players": {"opponent": {"zones": {"hand": {"count": 7}, "deck": {"count": 23}},
                                          "deckDefinition": None}},
                   "battlefield": [{"cardId": None}, {"cardId": "public"}]}
        self.assertEqual(set(workshop.visible(payload)) - {None}, {"public"})

    def test_missing_and_external_art(self):
        key = next(iter(self.deck["customCards"]))
        self.deck["customCards"][key]["image"] = "https://example.invalid/art"
        with self.assertRaises(ValueError):
            self.prepare()
        del self.deck["customCards"][key]
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.room.workshop_cards)


if __name__ == "__main__":
    unittest.main()

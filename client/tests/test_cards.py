"""Card grouping checks use synthetic words only, never classroom files."""
import math
import unittest

from lesson_scribe.cards import (TranscriptCard, card_copy_payload, card_is_copied,
                                 card_new_text, card_time_range, cards_from_lines,
                                 cards_from_words)
from lesson_scribe.transcript import TranscriptLine, Word


class CardTests(unittest.TestCase):
    def test_exact_boundary_starts_next_card_and_crossing_word_is_not_lost(self):
        cards = cards_from_words([
            Word(58.5, 59, "Main"), Word(59.5, 60.2, " root"),
            Word(60, 60.5, "develops"), Word(60.6, 61, " laterals."),
        ], duration=120)
        self.assertEqual(cards, [
            TranscriptCard(0, 0, 60, "Main root"),
            TranscriptCard(1, 60, 120, "develops laterals."),
        ])
        self.assertEqual(" ".join(card.text for card in cards), "Main root develops laterals.")
        self.assertEqual(card_time_range(cards[1]), "00:01:00 — 00:02:00")

    def test_pauses_are_preserved_inside_card_without_creating_extra_cards(self):
        cards = cards_from_words([
            Word(1, 1.5, "First."), Word(2.5, 3, "Second"), Word(3.2, 3.6, " point."),
        ], interval_seconds=30, duration=30)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].text, "First.\nSecond point.")

    def test_copied_mark_is_invalidated_when_same_card_continues(self):
        before = cards_from_words([Word(114, 115, "Main root")])[0]
        copied = {before.key: before.text}
        self.assertTrue(card_is_copied(before, copied))
        after = cards_from_words([
            Word(114, 115, "Main root"), Word(115.2, 116, " develops laterals."),
        ])[0]
        self.assertEqual(before.key, after.key)
        self.assertFalse(card_is_copied(after, copied))
        self.assertTrue(card_is_copied(after, {after.key: after.text}))

    def test_short_final_card_is_capped_and_empty_windows_are_omitted(self):
        cards = cards_from_words([Word(1, 2, "Opening."), Word(121, 124.2, "Final.")])
        self.assertEqual([(c.key, c.start, c.end) for c in cards], [(0, 0, 60), (2, 120, 124.2)])
        explicit = cards_from_words([Word(1, 2, "Opening.")], duration=9.5)
        self.assertEqual(explicit[0].end, 9.5)

    def test_empty_and_invalid_inputs(self):
        self.assertEqual(cards_from_words([Word(0, 0, " ")]), [])
        self.assertEqual(cards_from_lines([]), [])
        for interval in (0, -1, math.inf, math.nan):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                cards_from_words([], interval_seconds=interval)
        with self.assertRaises(ValueError):
            cards_from_words([], pause_seconds=0)
        with self.assertRaises(ValueError):
            cards_from_words([], duration=math.nan)
        with self.assertRaises(ValueError):
            cards_from_words([Word(math.inf, 1, "Bad")])

    def test_legacy_lines_remain_whole_and_keep_order_inside_window(self):
        cards = cards_from_lines([
            TranscriptLine(5, 6, "First."), TranscriptLine(8, 9, "Second."),
            TranscriptLine(59, 63, "Crossing old line."), TranscriptLine(65, 68, "Last."),
        ])
        self.assertEqual([card.text for card in cards], [
            "First.\nSecond.\nCrossing old line.", "Last."])
        self.assertEqual([(c.start, c.end) for c in cards], [(0, 60), (60, 68)])

    def test_new_text_tracks_each_card_independently_and_preserves_continuations(self):
        first = TranscriptCard(0, 0, 60, "First point.")
        second = TranscriptCard(1, 60, 120, "Second point.")
        copied = {second.key: second.text}
        self.assertEqual(card_new_text(first, copied), "First point.")
        self.assertEqual(card_new_text(second, copied), "")
        extended = TranscriptCard(1, 60, 120, "Second point. Continued.")
        self.assertEqual(card_new_text(extended, copied), "Continued.")
        revised = TranscriptCard(1, 60, 120, "Corrected point.")
        self.assertEqual(card_new_text(revised, copied), "Corrected point.")

    def test_copy_payload_has_time_window_and_accepts_a_delta(self):
        card = TranscriptCard(3, 180, 240, "Complete text.")
        self.assertEqual(card_copy_payload(card), "[00:03:00 — 00:04:00]\nComplete text.")
        self.assertEqual(card_copy_payload(card, "New tail."), "[00:03:00 — 00:04:00]\nNew tail.")


if __name__ == "__main__":
    unittest.main()

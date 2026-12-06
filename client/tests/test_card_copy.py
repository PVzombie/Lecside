"""Card clipboard behavior with synthetic cards and mocked UI only."""
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app
from lesson_scribe.cards import TranscriptCard, card_copy_payload, card_is_copied
from lesson_scribe.transcript import TranscriptLine


class CardCopyTests(unittest.TestCase):
    def make_app(self):
        instance = app.App.__new__(app.App)
        instance.root = Mock()
        instance.status = Mock()
        instance.card_view = Mock()
        instance.directory = None
        instance.cards = [
            TranscriptCard(0, 0, 60, "First point."),
            TranscriptCard(1, 60, 120, "Second point."),
            TranscriptCard(2, 120, 180, "Third point."),
        ]
        instance.lines = [TranscriptLine(c.start, c.end, c.text) for c in instance.cards]
        instance._copied_cards = {}
        instance._copied_text = ""
        return instance

    def test_single_card_copy_contains_only_selected_card_and_marks_after_success(self):
        instance = self.make_app()
        selected = instance.cards[1]

        def successful_copy(root, payload):
            self.assertIs(root, instance.root)
            self.assertEqual(payload, "[00:01:00 — 00:02:00]\nSecond point.")
            self.assertEqual(instance._copied_cards, {}, "Do not mark before clipboard success")
            return True

        with patch.object(app, "copy_text", side_effect=successful_copy) as copy, \
                patch.object(app, "show_text") as fallback:
            instance.copy_card(selected.key)
        copy.assert_called_once()
        self.assertEqual(instance._copied_cards, {1: "Second point."})
        instance.card_view.set_cards.assert_called_once_with(instance.cards, instance._copied_cards)
        fallback.assert_not_called()

    def test_failed_copy_never_marks_cards_or_advances_cursor(self):
        for operation in ("single", "new"):
            with self.subTest(operation=operation):
                instance = self.make_app()
                instance._copied_cards[0] = instance.cards[0].text
                before = dict(instance._copied_cards)
                with patch.object(app, "copy_text", return_value=False), \
                        patch.object(app, "show_text") as fallback, \
                        patch.object(app.LOG, "exception"):
                    if operation == "single":
                        instance.copy_card(1)
                    else:
                        instance.copy_new_cards()
                self.assertEqual(instance._copied_cards, before)
                self.assertEqual(instance._copied_text, "")
                instance.card_view.set_cards.assert_not_called()
                self.assertIn("Second point.", fallback.call_args.args[2])
                self.assertIn("失败", instance.status.set.call_args.args[0])

    def test_copy_new_skips_card_copied_out_of_order(self):
        instance = self.make_app()
        instance._copied_cards[1] = instance.cards[1].text
        with patch.object(app, "copy_text", return_value=True) as copy:
            instance.copy_new_cards()
        expected = "\n\n".join(card_copy_payload(instance.cards[i]) for i in (0, 2))
        copy.assert_called_once_with(instance.root, expected)
        self.assertEqual(instance._copied_cards, {c.key: c.text for c in instance.cards})

    def test_extended_card_copies_only_new_tail_and_updates_full_mark(self):
        instance = self.make_app()
        instance.cards = [TranscriptCard(0, 0, 60, "Main root develops laterals.")]
        instance.lines = [TranscriptLine(0, 60, instance.cards[0].text)]
        instance._copied_cards = {0: "Main root"}
        self.assertFalse(card_is_copied(instance.cards[0], instance._copied_cards))

        def successful_copy(root, payload):
            self.assertEqual(instance._copied_cards[0], "Main root")
            self.assertEqual(payload, "[00:00:00 — 00:01:00]\ndevelops laterals.")
            return True

        with patch.object(app, "copy_text", side_effect=successful_copy):
            instance.copy_new_cards()
        self.assertTrue(card_is_copied(instance.cards[0], instance._copied_cards))
        self.assertEqual(instance._copied_cards[0], "Main root develops laterals.")

    def test_copy_button_dispatches_to_new_cards_and_repeat_does_not_touch_clipboard(self):
        instance = self.make_app()
        with patch.object(app, "copy_text", return_value=True) as copy, \
                patch.object(app, "show_text") as fallback:
            instance.copy()
            instance.copy()
        copy.assert_called_once()
        instance.root.clipboard_clear.assert_not_called()
        fallback.assert_not_called()
        self.assertIn("没有新增", instance.status.set.call_args.args[0])


if __name__ == "__main__":
    unittest.main()

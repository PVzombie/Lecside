"""Per-card audio playback controls are scoped to the selected card."""
import gc
import tkinter as tk
import unittest

from lesson_scribe.card_view import TranscriptCards
from lesson_scribe.cards import TranscriptCard


class CardPlaybackTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.root.withdraw()
        self.played = []
        self.copied = []
        self.pane = TranscriptCards(self.root, self.copied.append, on_play=self.played.append)
        self.cards = [TranscriptCard(0, 0, 15, "First segment."),
                      TranscriptCard(1, 15, 30, "Second segment.")]
        self.pane.set_cards(self.cards, {})

    def tearDown(self):
        if getattr(self, "root", None) is not None:
            self.pane.destroy()
            self.root.update_idletasks()
            self.root.destroy()
            self.pane = None
            self.root = None
            gc.collect()

    def button(self, key):
        return self.pane.nodes[key]["play_button"]

    def assert_button(self, key, label, state):
        self.assertEqual(self.button(key).cget("text"), label)
        self.assertEqual(self.button(key).cget("state"), state)

    def test_card_action_and_existing_copy(self):
        self.assert_button(0, "试听原音", "normal")
        self.button(1).invoke()
        self.assertEqual(self.played, [1])
        self.pane.nodes[0]["button"].invoke()
        self.assertEqual(self.copied, [0])

    def test_loading_cancels_only_current_card(self):
        self.pane.set_playback_state(1, "loading")
        self.assert_button(1, "取消试听", "normal")
        self.assert_button(0, "试听原音", "disabled")
        self.button(0).invoke()
        self.button(1).invoke()
        self.assertEqual(self.played, [1])

    def test_playing_allows_switch_and_idle_restores_labels(self):
        self.pane.set_playback_state(0, "playing")
        self.assert_button(0, "停止试听", "normal")
        self.assert_button(1, "试听原音", "normal")
        self.button(1).invoke()
        self.assertEqual(self.played, [1])
        self.pane.set_playback_state()
        self.assert_button(0, "试听原音", "normal")

    def test_recording_and_missing_audio_states_disable_all(self):
        for state, available, label in (("idle", False, "试听原音"),
                                        ("expired", True, "原音已清理"),
                                        ("unavailable", False, "原音不可用")):
            self.pane.set_playback_state(state=state, available=available)
            for key in (0, 1):
                self.assert_button(key, label, "disabled")
                self.button(key).invoke()
        self.assertEqual(self.played, [])

    def test_new_card_receives_current_playback_state(self):
        self.pane.set_playback_state(0, "loading")
        self.pane.set_cards(self.cards + [TranscriptCard(2, 30, 45, "Third.")], {})
        self.assert_button(2, "试听原音", "disabled")
        self.assert_button(0, "取消试听", "normal")

    def test_empty_view_clears_active_indicator(self):
        self.pane.set_playback_state(1, "playing")
        self.pane.set_message("New session")
        self.pane.set_cards(self.cards, {})
        self.assert_button(1, "试听原音", "normal")

    def test_legacy_caller_without_playback_keeps_copy(self):
        legacy = TranscriptCards(self.root, self.copied.append)
        legacy.set_cards(self.cards, {})
        legacy.set_playback_state(state="unavailable", available=False)
        self.assertIsNone(legacy.nodes[0]["play_button"])
        legacy.nodes[0]["button"].invoke()
        self.assertEqual(self.copied, [0])


if __name__ == "__main__":
    unittest.main()

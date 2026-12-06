"""App-level card playback checks without real audio output, GUI, ASR or networking."""
from pathlib import Path
import json
import queue
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
import wave

from lesson_scribe import app, gap_retry
from lesson_scribe.cards import TranscriptCard


class CardPlaybackAppTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "lesson"
        self.directory.mkdir()
        self.recording = self.directory / "recording.wav"
        with wave.open(str(self.recording), "wb") as out:
            out.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
            out.writeframes(b"\0\0" * 4000)
        (self.directory / "session.json").write_text(json.dumps({"kind": "class"}), encoding="utf-8")
        self.a = app.App.__new__(app.App)
        self.a.directory = self.directory
        self.a.active = False
        self.a.closing = False
        self.a.cards = [TranscriptCard(1, 0.25, 1.5, "First sentence."),
                        TranscriptCard(2, 1.5, 3.75, "Second sentence.")]
        self.a.events = queue.Queue()
        self.a.asr_status = Mock()
        self.a.card_view = Mock()
        self.a._card_preview_running = False
        self.a._card_playback_key = None
        self.a._card_playback_state = "idle"
        self.a._card_playback_timer = None
        self.a._card_playback_token = 0
        self.a.root = Mock()
        self.timer_calls = {}
        self.a.root.after.side_effect = self._after
        self.sound = SimpleNamespace(PlaySound=Mock(), SND_FILENAME=1, SND_ASYNC=2, SND_NODEFAULT=4)
        sounds = patch.dict(sys.modules, {"winsound": self.sound})
        sounds.start()
        self.addCleanup(sounds.stop)

    def _after(self, milliseconds, callback):
        token = "timer-" + str(len(self.timer_calls) + 1)
        self.timer_calls[token] = (milliseconds, callback)
        return token

    def receive_preview(self):
        event, value = self.a.events.get(timeout=5)
        self.assertEqual(event, "card_audio_ready")
        return value

    def begin_and_finish(self, key):
        self.a.play_card_audio(key)
        self.assertEqual(self.a._card_playback_state, "loading")
        value = self.receive_preview()
        self.a.finish_card_playback(value)
        return value

    def test_real_clip_duration_and_natural_timer_reset(self):
        token, directory, key, (path, duration, error) = self.begin_and_finish(1)
        self.assertEqual((token, directory, key, duration, error),
                         (self.a._card_playback_token, self.directory, 1, 1.25, None))
        with wave.open(str(path), "rb") as clip:
            self.assertEqual(clip.getnframes(), 1250)
        self.sound.PlaySound.assert_called_once_with(str(path), 7)
        self.a.card_view.set_playback_state.assert_called_with(key=1, state="playing", available=True)
        timer = self.a._card_playback_timer
        delay, callback = self.timer_calls[timer]
        self.assertEqual(delay, 1350)
        callback()
        self.assertEqual((self.a._card_playback_key, self.a._card_playback_state, self.a._card_playback_timer),
                         (None, "idle", None))
        self.sound.PlaySound.assert_called_with(None, 0)
        self.a.card_view.set_playback_state.assert_called_with(key=None, state="idle", available=True)
        self.a.root.after_cancel.assert_not_called()

    def test_click_same_card_while_loading_cancels_and_stale_event_cannot_play(self):
        entered = threading.Event()
        release = threading.Event()
        real_preview = gap_retry.preview_card_audio

        def slow_preview(*args):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test preparation blocked")
            return real_preview(*args)

        with patch.object(gap_retry, "preview_card_audio", side_effect=slow_preview):
            self.a.play_card_audio(1)
            self.assertTrue(entered.wait(5))
            token = self.a._card_playback_token
            try:
                self.a.play_card_audio(1)
                self.assertGreater(self.a._card_playback_token, token)
                self.assertEqual(self.a._card_playback_state, "idle")
                self.a.card_view.set_playback_state.assert_called_with(key=None, state="idle", available=False)
                # No new worker should be queued while the cancelled prepare is draining.
                self.a.play_card_audio(2)
                self.assertEqual(self.a._card_playback_key, None)
            finally:
                release.set()
            stale = self.receive_preview()
        self.assertEqual(stale[0], token)
        self.a.finish_card_playback(stale)
        self.assertFalse(self.a._card_preview_running)
        self.sound.PlaySound.assert_not_called()
        self.a.card_view.set_playback_state.assert_called_with(key=None, state="idle", available=True)
        self.a.root.after.assert_not_called()

    def test_switching_cards_stops_previous_and_old_timer_cannot_stop_new_one(self):
        first = self.begin_and_finish(1)
        first_timer = self.a._card_playback_timer
        first_callback = self.timer_calls[first_timer][1]
        second = self.begin_and_finish(2)
        second_timer = self.a._card_playback_timer
        self.assertNotEqual(first_timer, second_timer)
        self.a.root.after_cancel.assert_called_once_with(first_timer)
        self.assertEqual(self.sound.PlaySound.call_args_list,
                         [call(str(first[3][0]), 7), call(None, 0), call(str(second[3][0]), 7)])
        first_callback()
        self.assertEqual((self.a._card_playback_key, self.a._card_playback_timer), (2, second_timer))
        self.assertEqual(self.sound.PlaySound.call_count, 3)
        self.a.stop_card_playback()
        self.a.root.after_cancel.assert_called_with(second_timer)
        self.assertEqual(self.a._card_playback_state, "idle")
        self.sound.PlaySound.assert_called_with(None, 0)

    def test_active_or_closing_never_starts_preview(self):
        for flag in ("active", "closing"):
            with self.subTest(flag=flag):
                setattr(self.a, flag, True)
                self.a.play_card_audio(1)
                self.a.update_card_playback()
                self.a.card_view.set_playback_state.assert_called_with(state="busy", available=False)
                self.assertEqual(self.a._card_playback_token, 0)
                self.assertFalse(self.a._card_preview_running)
                self.assertTrue(self.a.events.empty())
                setattr(self.a, flag, False)
        self.sound.PlaySound.assert_not_called()

    def test_closing_or_changed_session_rejects_ready_event(self):
        self.a.play_card_audio(1)
        ready = self.receive_preview()
        self.a.closing = True
        self.a.finish_card_playback(ready)
        self.a.card_view.set_playback_state.assert_called_with(state="busy", available=False)
        self.sound.PlaySound.assert_not_called()
        self.a.root.after.assert_not_called()
        self.a.closing = False
        self.a.stop_card_playback()
        self.a.play_card_audio(1)
        ready = self.receive_preview()
        self.a.directory = self.directory / "other"
        self.a.finish_card_playback(ready)
        self.sound.PlaySound.assert_not_called()
        self.a.root.after.assert_not_called()

    def test_unavailable_no_session_and_expired_states(self):
        self.a.update_card_playback()
        self.a.card_view.set_playback_state.assert_called_with(key=None, state="idle", available=True)
        with patch.object(app, "class_audio_expiry", return_value={"status": "deleted"}):
            self.a.update_card_playback()
        self.a.card_view.set_playback_state.assert_called_with(state="expired", available=False)
        self.recording.unlink()
        self.a.update_card_playback()
        self.a.card_view.set_playback_state.assert_called_with(state="unavailable", available=False)
        self.a.directory = None
        self.a.update_card_playback()
        self.a.card_view.set_playback_state.assert_called_with(state="idle", available=False)

    def test_missing_audio_reports_failure_and_returns_to_idle_without_sound(self):
        self.recording.unlink()
        self.a.play_card_audio(1)
        value = self.receive_preview()
        self.assertIsNotNone(value[3][2])
        self.a.finish_card_playback(value)
        self.assertEqual((self.a._card_playback_key, self.a._card_playback_state, self.a._card_playback_timer),
                         (None, "idle", None))
        self.a.asr_status.set.assert_called_once()
        self.assertIn("试听失败", self.a.asr_status.set.call_args.args[0])
        self.a.card_view.set_playback_state.assert_called_with(state="unavailable", available=False)
        self.sound.PlaySound.assert_not_called()
        self.a.root.after.assert_not_called()

    def test_playback_device_error_resets_controls(self):
        self.sound.PlaySound.side_effect = RuntimeError("fake output device error")
        self.begin_and_finish(1)
        self.assertEqual(self.a._card_playback_state, "idle")
        self.assertIsNone(self.a._card_playback_key)
        self.a.card_view.set_playback_state.assert_called_with(key=None, state="idle", available=True)
        self.a.asr_status.set.assert_called_once()
        self.assertIn("音频输出设备", self.a.asr_status.set.call_args.args[0])
        self.a.root.after.assert_not_called()


if __name__ == "__main__":
    unittest.main()

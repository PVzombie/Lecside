"""Regression checks for the three classroom timing presets and selectors."""
import json
from pathlib import Path
import queue
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app, classroom, storage
from lesson_scribe.openai_transcribe import CLOUD_MODEL


class Variable:
    """Minimal StringVar substitute: changes are visible to later reads."""

    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class CadencePresetTests(unittest.TestCase):
    def make_app(self, model="small.en", mode="standard"):
        ui = app.App.__new__(app.App)
        ui.model = Variable(model)
        ui.mode = Variable(classroom.MODE_LABELS[mode])
        ui.interval = Variable("30")
        ui.pause = Variable("1.0")
        for name in ("interval_box", "pause_box", "key_button", "model_note",
                     "start_button", "test_button", "import_button", "root"):
            setattr(ui, name, Mock())
        ui.active = ui.closing = False
        return ui

    def setUp(self):
        ready = patch.object(app, "local_model_ready", return_value=True)
        ready.start()
        self.addCleanup(ready.stop)
        save = patch.object(app, "set_classroom_mode")
        self.save_mode = save.start()
        self.addCleanup(save.stop)

    def test_presets_have_requested_parameters_and_three_labels(self):
        self.assertEqual(classroom.MODE_PRESETS, {
            "standard": ("30", "1.0"),
            "fast": ("15", "0.8"),
            "listen": ("120", "1.5"),
        })
        self.assertEqual(classroom.MODES, {
            "标准 · 30秒": "standard",
            "快速 · 15秒": "fast",
            "代听 · 120秒": "listen",
        })

    def test_top_mode_resets_both_values(self):
        ui = self.make_app()
        for mode_id, expected in classroom.MODE_PRESETS.items():
            with self.subTest(mode=mode_id):
                ui.mode.set(classroom.MODE_LABELS[mode_id])
                ui.interval.set("60")
                ui.pause.set("2.0")
                ui.change_mode()
                self.assertEqual((ui.interval.get(), ui.pause.get()), expected)
                self.save_mode.assert_called_with(mode_id)

    def test_left_interval_updates_mode_and_timing_preset(self):
        ui = self.make_app()
        for seconds, mode_id in (("15", "fast"), ("120", "listen"), ("30", "standard")):
            with self.subTest(seconds=seconds):
                ui.interval.set(seconds)
                ui.change_interval()
                self.assertEqual(ui.mode.get(), classroom.MODE_LABELS[mode_id])
                self.assertEqual((ui.interval.get(), ui.pause.get()), classroom.MODE_PRESETS[mode_id])
                self.save_mode.assert_called_with(mode_id)
        ui.interval.set("15")
        ui.change_interval()
        ui.interval.set("60")
        ui.change_interval()
        self.assertEqual(ui.mode.get(), classroom.MODE_LABELS["standard"])
        self.assertEqual(ui.interval.get(), "60")
        self.assertEqual(ui.pause.get(), "1.0")
        self.save_mode.assert_called_with("standard")

    def test_local_interval_list_keeps_15_30_60_and_120(self):
        ui = self.make_app()
        for mode_id in classroom.MODE_PRESETS:
            with self.subTest(mode=mode_id):
                ui.mode.set(classroom.MODE_LABELS[mode_id])
                ui.change_mode()
                self.assertEqual(tuple(ui.interval_box.configure.call_args.kwargs["values"]),
                                 ("15", "30", "60", "120"))
                self.assertEqual(ui.interval_box.configure.call_args.kwargs["state"], "readonly")
                self.assertEqual(ui.pause_box.configure.call_args.kwargs["state"], "readonly")

    def test_cloud_supports_all_three_requested_presets(self):
        ui = self.make_app(model=CLOUD_MODEL)
        ui.sync_model_controls()
        self.assertEqual(tuple(ui.interval_box.configure.call_args.kwargs["values"]),
                         ("15", "30", "120"))
        for mode_id, expected in classroom.MODE_PRESETS.items():
            with self.subTest(mode=mode_id):
                ui.mode.set(classroom.MODE_LABELS[mode_id])
                ui.change_mode()
                self.assertEqual((ui.interval.get(), ui.pause.get()), expected)
                self.assertIn(f"{expected[0]} 秒/段", ui.model_note.set.call_args.args[0])
                self.assertEqual(ui.pause_box.configure.call_args.kwargs["state"], "disabled")

    def test_listen_120_second_chunks_and_final_partial_cloud_card(self):
        from lesson_scribe import engine
        from lesson_scribe.audio import AudioDevice, Recorder

        seconds, pause = classroom.MODE_PRESETS["listen"]
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory)
            (session / "audio").mkdir()
            jobs, events = queue.Queue(), queue.Queue()
            recorder = Recorder(AudioDevice(0, "Synthetic", 16000, 1), session,
                                threading.Event(), jobs.put, chunk_seconds=int(seconds),
                                overlap_seconds=0)
            pcm = struct.pack("<h", 1000)
            for length in (int(seconds), 3):
                recorder._emit_chunk(pcm * (16000 * length))
            jobs.put(None)
            with patch.object(engine, "has_speech", return_value=True), \
                    patch.object(engine, "transcribe_wav", return_value="Lesson") as long_request, \
                    patch.object(engine, "transcribe_file", return_value="Ending") as short_request:
                engine.transcription_worker(jobs, events, session, model_name=CLOUD_MODEL,
                                            api_key="synthetic", interval_seconds=int(seconds),
                                            pause_seconds=float(pause),
                                            delete_audio_after_transcription=False)
            long_request.assert_called_once()
            short_request.assert_called_once()
            cards = json.loads((session / "cards.json").read_text(encoding="utf-8"))
            self.assertEqual([(c["key"], c["start"], c["end"]) for c in cards],
                             [(0, 0, 120), (1, 120, 123)])

    def test_recording_locks_cadence_and_prevents_preset_writes(self):
        ui = self.make_app()
        ui.active = True
        ui.sync_model_controls()
        self.assertEqual(ui.interval_box.configure.call_args.kwargs["state"], "disabled")
        self.assertEqual(ui.pause_box.configure.call_args.kwargs["state"], "disabled")
        ui.change_interval()
        ui.change_mode()
        self.save_mode.assert_not_called()

    def test_new_mode_persists_and_invalid_saved_mode_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / "settings.json"
            with patch.object(storage, "SETTINGS", settings):
                self.assertEqual(storage.get_classroom_mode(), "standard")
                for mode_id in classroom.MODE_PRESETS:
                    with self.subTest(mode=mode_id):
                        storage.set_classroom_mode(mode_id)
                        self.assertEqual(storage.get_classroom_mode(), mode_id)
                with self.assertRaises(ValueError):
                    storage.set_classroom_mode("unknown")
                settings.write_text('{"classroom_mode": "unknown"}', encoding="utf-8")
                self.assertEqual(storage.get_classroom_mode(), "standard")


if __name__ == "__main__":
    unittest.main()

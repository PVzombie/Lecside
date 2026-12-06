"""Check that the actual application finalizes each classroom's audio policy."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from lesson_scribe.app import App
from lesson_scribe import storage
from lesson_scribe.retention import (class_audio_expiry, complete_class_audio,
                                    new_class_audio_policy, sweep_expired_audio,
                                    try_acquire_audio_lease)


class AppRetentionTests(unittest.TestCase):
    def test_fresh_install_can_skip_guide_after_saving_other_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "settings.json"
            with patch.object(storage, "SETTINGS", settings):
                storage.set_selected_model("small.en")
                storage.mark_onboarding_seen()
                self.assertIsNone(storage.get_class_audio_retention_choice())
                self.assertEqual(storage.get_class_audio_retention(), "keep")

    def test_finish_decision_preserves_failed_or_unprocessed_audio(self):
        for delay, failure, expected in ((86400, "", "pending"), (3600, "gap", "held"),
                                         (604800, "capture", "held"), (None, "", "retained")):
            with self.subTest(delay=delay, failure=failure), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                directory = root / "2026-12-01" / "001"
                directory.mkdir(parents=True)
                recording = directory / "recording.wav"
                recording.write_bytes(b"synthetic audio")
                policy = new_class_audio_policy(delay, require_confirmation=True)
                (directory / "session.json").write_text(json.dumps({"kind": "class", "audio_expiry_policy": policy}),
                                                       encoding="utf-8")
                lease = try_acquire_audio_lease(directory)
                self.assertIsNotNone(lease)
                with lease:
                    complete_class_audio(directory, ["recording.wav"], 20, now=1000)
                    app = App.__new__(App)
                    app.directory = directory
                    app.capture_failed = threading.Event()
                    if failure == "capture":
                        app.capture_failed.set()
                    app.session_warnings = []
                    app.asr_halted_reason = ""
                    app.asr_gap_summary = "待补转" if failure == "gap" else ""
                    app.lines = ["Hello"]
                    App.finalize_class_retention(app)
                    self.assertEqual(class_audio_expiry(directory)["status"], expected)
                    self.assertIn("自动清理" if expected == "pending" else "保留" if expected == "held" else "不自动删除",
                                  app.retention_status)
                sweep_expired_audio(root, now=1000 + 604801)
                self.assertEqual(recording.is_file(), expected != "pending")

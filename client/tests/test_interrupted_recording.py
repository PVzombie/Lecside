"""Restart a managed classroom with the same PCM header left by a killed recorder."""
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

from lesson_scribe import app, gap_retry, retention


class InterruptedRecordingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "2026-12-02" / "001"
        self.root.mkdir(parents=True)
        self.metadata = {"kind": "class", "model": "small.en", "chunk_seconds": 30,
                         "audio_expiry_policy": retention.new_class_audio_policy(3600, require_confirmation=True)}
        self.write("session.json", self.metadata)

    def write(self, name, data):
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")

    def damaged_wav(self, seconds):
        original = self.root / "recording.wav"
        pcm = b"\x12\xab" * int(1000 * seconds)
        with wave.open(str(original), "wb") as out:
            out.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
            out.writeframes(pcm[:200])  # Driver supplied 0.1 s before later raw writes.
        with original.open("ab") as stream:
            stream.write(pcm[200:])
        return original, pcm

    def restore(self):
        ui = Mock(directory=None)
        with patch.object(app, "get_save_root", return_value=self.base):
            app.App.restore_last_session(ui)
        return ui

    def test_previous_version_before_first_chunk_is_discovered_without_export(self):
        path, pcm = self.damaged_wav(12.5)
        ui = self.restore()
        self.assertEqual(ui.directory, self.root)
        self.assertEqual(ui.lines, [])
        ui.status.set.assert_called_once()
        self.assertIn("找回", ui.status.set.call_args[0][0])
        with wave.open(str(path), "rb") as recording:
            self.assertEqual(recording.getnframes(), 12500)
            self.assertEqual(recording.readframes(12500), pcm)
        gap, = gap_retry.list_retryable_gaps(self.root)
        self.assertEqual((gap["start"], gap["end"], gap["retryable"]), (0.0, 12.5, True))
        self.assertEqual(retention.class_audio_expiry(self.root)["status"], "held")
        before = {name: (self.root / name).read_bytes() for name in (
            "session.json", "audio_expiry.json", "transcript.json", "transcription_gaps.json")}
        self.assertEqual(self.restore().directory, self.root)
        for name, data in before.items():
            self.assertEqual(data, (self.root / name).read_bytes())

    def test_processing_lag_recovers_tail_and_keeps_saved_words_and_earlier_failures(self):
        self.damaged_wav(73.5)
        self.metadata["recording_in_progress"] = True
        self.write("session.json", self.metadata)
        word = dict(start=31, end=33, text="kept")
        self.write("transcript.json", dict(words=[word], lines=[word], processed_seconds=60))
        self.write("transcription_gaps.json", dict(ranges=[
            dict(start=0, end=30, kind="failed", detail="Earlier error")]))
        snapshot = (self.root / "transcript.json").read_bytes()
        self.assertEqual(self.restore().lines[0].text, "kept")
        self.assertEqual((self.root / "transcript.json").read_bytes(), snapshot)
        self.assertEqual([(g["start"], g["end"], g["retryable"]) for g in gap_retry.list_retryable_gaps(self.root)],
                         [(0, 30, True), (60, 73.5, True)])
        self.assertNotIn("recording_in_progress", json.loads((self.root / "session.json").read_text("utf-8")))

    def test_live_class_and_linked_wav_are_not_modified(self):
        path, _ = self.damaged_wav(12.5)
        starting = path.read_bytes()
        with retention.try_acquire_audio_lease(self.root):
            self.assertEqual(retention.recover_interrupted_classes(self.base), (set(), {self.root}))
            self.assertEqual(starting, path.read_bytes())
        alias = self.base / "outside.wav"
        os.link(path, alias)
        with self.assertLogs(retention.LOG, level="WARNING"):
            self.assertEqual(retention.recover_interrupted_classes(self.base), (set(), set()))
        self.assertEqual(starting, alias.read_bytes())
        self.assertFalse((self.root / "transcription_gaps.json").exists())

    def test_crash_between_recording_close_and_asr_finish_keeps_unprocessed_wav(self):
        self.metadata["recording_in_progress"] = True
        self.write("session.json", self.metadata)
        path, _ = self.damaged_wav(73.5)
        # Capture returned and wrote the manifest; ASR hasn't processed any audio.
        with path.open("r+b") as stream:
            stream.seek(4)
            stream.write(struct.pack("<I", path.stat().st_size - 8))
            stream.seek(40)
            stream.write(struct.pack("<I", path.stat().st_size - 44))
        with retention.try_acquire_audio_lease(self.root):
            retention.complete_class_audio(self.root, ["recording.wav"], 73.5)
        self.assertEqual(retention.class_audio_expiry(self.root)["status"], "awaiting_review")
        self.restore()
        self.assertEqual(retention.class_audio_expiry(self.root)["status"], "held")
        self.assertEqual([(g["start"], g["end"]) for g in gap_retry.list_retryable_gaps(self.root)],
                         [(0, 30), (30, 60), (60, 73.5)])

"""Regression cases for actual WAV retention and persistent ASR status.

No microphone, Tk window, credential or real cloud call is used.
"""
import json
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import wave

from lesson_scribe import engine
from lesson_scribe.app import App
from lesson_scribe.audio import AudioChunk


def write_wav(path, data):
    with wave.open(str(path), "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(data)


class RetentionEndToEndTests(unittest.TestCase):
    def record(self, directory, data):
        directory = Path(directory)
        (directory / "audio").mkdir()
        (directory / "session.json").write_text(json.dumps({
            "kind": "class",
            "delete_audio_after_transcription": True,
        }), encoding="utf-8")
        jobs, events = queue.Queue(), queue.Queue()
        for i, pcm in enumerate(data):
            path = directory / "audio" / f"chunk_{i+1:04d}.wav"
            write_wav(path, pcm)
            jobs.put(AudioChunk(path, i, i+1, i))
        write_wav(directory / "recording.wav", b"".join(data))
        jobs.put(None)
        with patch.object(engine, "transcribe_file", return_value="The soil is clay.") as request, \
                patch.object(engine, "has_speech", side_effect=[True, False]):
            engine.transcription_worker(jobs, events, directory, model_name=engine.CLOUD_MODEL,
                                        interval_seconds=1, api_key="synthetic",
                                        delete_audio_after_transcription=True)
        self.assertEqual(request.call_count, 1)
        self.assertEqual((directory / "transcript.txt").read_text(encoding="utf-8").strip(),
                         "The soil is clay.")
        return events

    def test_analog_nonzero_skipped_chunk_preserves_real_wav_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Distinct synthetic PCM. A negative detector result is uncertain.
            events = self.record(root, [b"\x04\x00" * 16000, b"\x01\x00" * 16000])
            self.assertEqual(len(list(root.rglob("*.wav"))), 3)
            self.assertEqual(json.loads((root / "transcription_gaps.json").read_text(
                encoding="utf-8"))["ranges"][0]["kind"], "uncertain_silence")
            self.assertTrue(any(kind == "warning" for kind, _ in events.queue))

    def test_known_complete_zero_second_chunk_can_be_cleaned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            events = self.record(root, [b"\x04\x00" * 16000, bytes(32000)])
            self.assertFalse(list(root.rglob("*.wav")))
            self.assertFalse((root / "transcription_gaps.json").exists())
            self.assertFalse(any(kind == "warning" for kind, _ in events.queue))


class AsrStatusTests(unittest.TestCase):
    def test_restart_prefers_latest_failed_session_over_old_success(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for n, lines in (("001", [{"start": 0, "end": 30, "text": "Older"}]), ("002", [])):
                session = base / "2026-11-27" / n
                session.mkdir(parents=True)
                (session / "transcript.json").write_text(json.dumps({"lines": lines}), encoding="utf-8")
            failed = base / "2026-11-27" / "002"
            (failed / "transcription_gaps.json").write_text(json.dumps({"ranges": [
                {"start": 0, "end": 30, "kind": "halted", "detail": "test quota"}
            ]}), encoding="utf-8")
            # Ensure ordering even on coarse-resolution filesystems.
            import os
            os.utime(base / "2026-11-27" / "001" / "transcript.json", (100, 100))
            os.utime(failed / "transcript.json", (200, 200))
            app = App.__new__(App)
            app.update_card_marks = MagicMock()
            app.status = app.asr_status = app.progress_text = MagicMock()
            app.set_text = MagicMock()
            with patch("lesson_scribe.app.get_save_root", return_value=base):
                app.restore_last_session()
            self.assertEqual(app.directory, failed)
            self.assertEqual(app.lines, [])
            self.assertIn("30", app.asr_gap_summary)
            self.assertIn("未生成文字", app.set_text.call_args.args[0])

    def test_halted_status_survives_live_recording_updates_and_completion(self):
        app = App.__new__(App)
        app.events = queue.Queue()
        app.recorder = SimpleNamespace(total_frames=32000,
                                      device=SimpleNamespace(rate=16000))
        app.active = app.recording = True
        app.closing = False
        app.asr_halted_reason = app.asr_gap_summary = ""
        app.session_warnings = []
        app.retention_status = ""
        app.directory = None
        app.lines = ["already recognized"]
        app.test_deadline = None
        app.stop_event = threading.Event()
        app.jobs = queue.Queue()
        app.interval = MagicMock()
        app.interval.get.return_value = "30"
        app.clock = MagicMock()
        app.progress_text = MagicMock()
        app.status = MagicMock()
        app.asr_status = MagicMock()
        app.root = MagicMock()
        app.set_active = MagicMock()
        app.events.put(("asr_halted", "quota exhausted"))
        app.events.put(("asr_gap", "60 seconds pending"))
        app.events.put(("asr_status", "next chunk"))
        app.poll()
        self.assertIn("暂停", app.progress_text.set.call_args.args[0])
        self.assertIn("quota exhausted", app.asr_status.set.call_args.args[0])
        app.events.put(("finished", "unused"))
        app.poll()
        app.set_active.assert_called_once_with(False, result="issue")
        self.assertIn("未完成", app.status.set.call_args.args[0])
        self.assertEqual(app.progress_text.set.call_args.args[0], "60 seconds pending")
        self.assertIn("quota exhausted", app.asr_status.set.call_args.args[0])


if __name__ == "__main__":
    unittest.main()

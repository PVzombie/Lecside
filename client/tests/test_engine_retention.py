"""Future-session retention rules, with all audio cleanup mocked."""
import json
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lesson_scribe import engine
from lesson_scribe.transcript import Word


class AudioRetentionWorkerTests(unittest.TestCase):
    def run_worker(self, results, *, load_error=False, capture_failed=None,
                   cleanup_error=None, enabled=True):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="lesson-retention-test-", dir=str(scratch)) as directory:
            jobs, events = queue.Queue(), queue.Queue()
            for index in range(len(results)):
                jobs.put(SimpleNamespace(start=index * 120, end=(index + 1) * 120,
                                         path=Path(directory) / "fake-future-audio.wav"))
            jobs.put(None)
            snapshots = []

            def fake_cleanup(target):
                target = Path(target)
                # Reading durable files here checks ordering without touching audio.
                snapshots.append({
                    "directory": target,
                    "plain": (target / "transcript.txt").read_text(encoding="utf-8"),
                    "timed": (target / "transcript_timed.txt").read_text(encoding="utf-8"),
                    "srt": (target / "transcript.srt").read_text(encoding="utf-8"),
                    "json": json.loads((target / "transcript.json").read_text(encoding="utf-8")),
                    "events": list(events.queue),
                })
                if cleanup_error is not None:
                    raise cleanup_error
                return 2

            model_result = RuntimeError("Synthetic model load failure") if load_error else None
            with patch.object(engine, "load_model", return_value=object(), side_effect=model_result), \
                    patch.object(engine, "recognize", side_effect=results), \
                    patch.object(engine, "cleanup_session_audio", side_effect=fake_cleanup) as cleanup, \
                    patch.object(engine.LOG, "exception"):
                engine.transcription_worker(
                    jobs, events, directory, capture_failed=capture_failed,
                    delete_audio_after_transcription=enabled,
                )
            saved = json.loads((Path(directory) / "transcript.json").read_text(encoding="utf-8"))
            collected = []
            while not events.empty():
                collected.append(events.get_nowait())
            self.assertEqual(jobs.unfinished_tasks, 0)
            return saved, collected, cleanup.call_count, snapshots

    def test_cleanup_waits_for_nonempty_final_text_to_be_durable(self):
        saved, events, count, snapshots = self.run_worker([[
            Word(118, 118.4, "The"), Word(119.1, 119.5, " ending."),
        ]])
        self.assertEqual(count, 1)
        self.assertEqual(snapshots[0]["plain"], "The ending.\n")
        self.assertIn("The ending.", snapshots[0]["timed"])
        self.assertIn("The ending.", snapshots[0]["srt"])
        self.assertEqual(snapshots[0]["json"], saved)
        self.assertEqual([item[0] for item in snapshots[0]["events"][-2:]], ["transcript", "cards"])
        self.assertFalse(any(kind == "finished" for kind, _ in snapshots[0]["events"]))
        self.assertTrue(any(kind == "retention" for kind, _ in events))
        self.assertEqual(events[-1][0], "finished")

    def test_model_or_chunk_failure_keeps_audio(self):
        for load_error in (True, False):
            with self.subTest(load_error=load_error):
                results = [[Word(0, 0.5, "Unused.")]] if load_error else [RuntimeError("Synthetic chunk failure")]
                _, events, count, snapshots = self.run_worker(results, load_error=load_error)
                self.assertEqual(count, 0)
                self.assertEqual(snapshots, [])
                self.assertTrue(any(kind == "warning" for kind, _ in events))
                self.assertEqual(events[-1][0], "finished")

    def test_capture_failure_keeps_audio_even_with_saved_text(self):
        failed = threading.Event()
        failed.set()
        saved, events, count, _ = self.run_worker([[Word(0, 0.5, "Saved.")]], capture_failed=failed)
        self.assertEqual(saved["lines"][0]["text"], "Saved.")
        self.assertEqual(count, 0)
        self.assertTrue(any(kind == "retention" for kind, _ in events))

    def test_empty_recognition_keeps_audio(self):
        saved, events, count, _ = self.run_worker([[]])
        self.assertEqual(saved["lines"], [])
        self.assertEqual(count, 0)
        self.assertTrue(any(kind == "retention" for kind, _ in events))
        self.assertEqual(events[-1][0], "finished")

    def test_cleanup_failure_warns_and_finishes_with_durable_text(self):
        saved, events, count, snapshots = self.run_worker(
            [[Word(0, 0.5, "Preserved.")]], cleanup_error=PermissionError("Synthetic cleanup failure"))
        self.assertEqual(count, 1)
        self.assertEqual(saved["lines"][0]["text"], "Preserved.")
        self.assertEqual(snapshots[0]["plain"], "Preserved.\n")
        self.assertTrue(any(kind == "warning" for kind, _ in events))
        self.assertEqual(events[-1][0], "finished")

    def test_disabled_retention_does_not_call_cleanup(self):
        saved, events, count, _ = self.run_worker([[Word(0, 0.5, "Saved.")]], enabled=False)
        self.assertEqual(saved["lines"][0]["text"], "Saved.")
        self.assertEqual(count, 0)
        self.assertEqual(events[-1][0], "finished")


if __name__ == "__main__":
    unittest.main()

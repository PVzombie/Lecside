"""Offline worker checks: no audio device, network, or model is needed."""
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


class WorkerTests(unittest.TestCase):
    def run_worker(self, chunks, recognition_results):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="lesson-scribe-test-", dir=str(scratch)) as directory:
            jobs, events = queue.Queue(), queue.Queue()
            for start, end in chunks:
                jobs.put(SimpleNamespace(start=start, end=end, path=Path("test.wav")))
            jobs.put(None)
            with patch.object(engine, "load_model", return_value=object()), \
                    patch.object(engine, "recognize", side_effect=recognition_results), \
                    patch.object(engine.LOG, "exception"):
                engine.transcription_worker(jobs, events, directory)
            saved = json.loads((Path(directory) / "transcript.json").read_text(encoding="utf-8"))
            collected_events = []
            while not events.empty():
                collected_events.append(events.get_nowait())
            return saved, collected_events, jobs.unfinished_tasks

    def test_stop_commits_last_second_of_final_chunk(self):
        saved, events, unfinished = self.run_worker([(0, 120)], [[
            Word(118, 118.5, "The"), Word(119.2, 119.6, " end."),
        ]])
        self.assertEqual([w["text"] for w in saved["words"]], ["The", " end."])
        self.assertEqual(saved["lines"][0]["text"], "The end.")
        self.assertEqual(events[-1][0], "finished")
        self.assertEqual(unfinished, 0)

    def test_export_failure_waits_for_recorder_before_finishing(self):
        jobs, events = queue.Queue(), queue.Queue()
        for start in (0, 30):
            jobs.put(SimpleNamespace(start=start, commit_start=start, end=start + 30, path=Path("synthetic.wav")))
        # The recorder is still running. The worker prefetches the second
        # chunk while the first has an uncommitted word in its overlap tail.
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            replace = Path.replace
            def lock_export(path, target):
                if target == directory / "transcript.txt" and target.exists():
                    raise PermissionError("synthetic sharing violation")
                return replace(path, target)

            with patch.object(engine, "load_model", return_value=object()), \
                    patch.object(engine, "recognize", return_value=[Word(29.1, 29.7, " tail")]), \
                    patch.object(Path, "replace", new=lock_export), patch.object(engine.LOG, "exception"):
                thread = threading.Thread(target=engine.transcription_worker, args=(jobs, events, directory), daemon=True)
                thread.start()
                try:
                    while True:
                        event, _ = events.get(timeout=3)
                        if event in ("asr_halted", "finished"):
                            break
                    self.assertEqual(event, "asr_halted", "recognition marked a still-recording lesson finished")
                    self.assertTrue(thread.is_alive())
                finally:
                    jobs.put(None)
                    thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(jobs.unfinished_tasks, 0)
                self.assertEqual([kind for kind, _ in events.queue].count("finished"), 1)
                gaps = json.loads((directory / "transcription_gaps.json").read_text(encoding="utf-8"))["ranges"]
                self.assertEqual((gaps[0]["start"], gaps[-1]["end"]), (0, None))

    def test_short_final_chunk_is_flushed_when_stopping(self):
        saved, _, _ = self.run_worker([(0, 0.7)], [[Word(0.1, 0.6, "Hello.")]])
        self.assertEqual([line["text"] for line in saved["lines"]], ["Hello."])

    def test_overlap_deduplicates_stable_timestamps_and_merges_sentence(self):
        saved, _, _ = self.run_worker([(0, 120), (118, 240)], [
            [Word(118, 118.5, "The"), Word(119.2, 119.6, " lesson")],
            [Word(118, 118.5, "The"), Word(119.2, 119.6, " lesson"),
             Word(119.8, 120.5, " continues."), Word(239.1, 239.6, "Final.")],
        ])
        self.assertEqual([w["text"] for w in saved["words"]],
                         ["The", " lesson", " continues.", "Final."])
        self.assertEqual([line["text"] for line in saved["lines"]],
                         ["The lesson continues.", "Final."])

    def test_timestamp_drift_across_cutoff_does_not_repeat_word(self):
        saved, _, _ = self.run_worker([(0, 30), (28, 60)], [
            [Word(28.8, 29.10, " soil")],
            [Word(28.85, 29.25, " soil")],
        ])
        self.assertEqual([word["text"].strip() for word in saved["words"]], ["soil"])

    def test_adjacent_distinct_word_does_not_erase_short_negation(self):
        saved, _, _ = self.run_worker([(0, 30), (28, 60)], [
            [Word(29.50, 29.60, " not")],
            [Word(29.64, 29.84, " sweet")],
        ])
        self.assertEqual(saved["lines"][0]["text"], "not sweet")

    def test_true_adjacent_repetitions_are_not_collapsed(self):
        saved, _, _ = self.run_worker([(0, 30), (28, 60)], [
            [Word(28.8, 29.10, " no")],
            [Word(28.85, 29.15, " No"), Word(29.16, 29.35, " no")],
        ])
        self.assertEqual(saved["lines"][0]["text"], "no no")

    def test_late_recognized_distinct_word_can_append_before_cutoff(self):
        saved, _, _ = self.run_worker([(0, 30), (28, 60)], [
            [Word(28.15, 28.35, " it")],
            [Word(28.17, 28.36, " it"), Word(28.65, 28.82, " is"),
             Word(29.05, 29.2, " not"), Word(29.29, 29.7, " dry.")],
        ])
        self.assertEqual(saved["lines"][0]["text"], "it is not dry.")

    def test_conflicting_estimates_do_not_create_a_false_utterance(self):
        saved, events, _ = self.run_worker([(0, 30), (28, 60)], [
            [Word(29.30, 29.55, " not")],
            [Word(29.35, 29.60, " now")],
        ])
        self.assertEqual(saved["lines"][0]["text"], "not")
        self.assertTrue(any(kind == "asr_gap" for kind, _ in events))
        self.assertTrue(any(kind == "warning" for kind, _ in events))

    def test_failed_successor_flushes_previous_tail_and_can_resume(self):
        saved, events, _ = self.run_worker([(0, 120), (118, 240), (238, 360)], [
            [Word(118, 118.5, "The"), Word(119.2, 119.6, " end.")],
            RuntimeError("Synthetic recognizer failure"),
            [Word(240.2, 240.8, "Resumed.")],
        ])
        self.assertEqual([line["text"] for line in saved["lines"]], ["The end.", "Resumed."])
        self.assertTrue(any(kind == "warning" for kind, _ in events))
        self.assertEqual(events[-1][0], "finished")

    def test_empty_segments_create_empty_durable_outputs(self):
        saved, events, _ = self.run_worker([(0, 120), (118, 130)], [[], []])
        self.assertEqual(saved["words"], [])
        self.assertEqual(saved["lines"], [])
        self.assertEqual(events[-1][0], "finished")

    def test_empty_successor_preserves_already_recognized_tail(self):
        saved, _, _ = self.run_worker([(0, 120), (118, 130)], [
            [Word(119.2, 119.7, "Important.")], [],
        ])
        self.assertEqual([w["text"] for w in saved["words"]], ["Important."])

    def test_omitted_tail_is_preserved_when_successor_only_has_later_words(self):
        saved, _, _ = self.run_worker([(0, 120), (118, 130)], [
            [Word(119.2, 119.7, "Important.")], [Word(122, 122.5, "Later.")],
        ])
        self.assertEqual([line["text"] for line in saved["lines"]], ["Important.", "Later."])


class RecognizerAdapterTests(unittest.TestCase):
    def test_offsets_word_timestamps_ignores_blank_and_missing_words(self):
        model = SimpleNamespace()
        segments = [
            SimpleNamespace(words=None),
            SimpleNamespace(words=[
                SimpleNamespace(start=0.1, end=0.5, word=" Hello"),
                SimpleNamespace(start=0.6, end=1.0, word="  "),
            ]),
        ]
        with patch.object(model, "transcribe", create=True, return_value=(iter(segments), None)) as transcribe:
            words = engine.recognize(model, Path("fake.wav"), offset=120)
        self.assertEqual(words, [Word(120.1, 120.5, " Hello")])
        self.assertTrue(transcribe.call_args.kwargs["word_timestamps"])
        self.assertTrue(transcribe.call_args.kwargs["vad_filter"])
        self.assertEqual(transcribe.call_args.kwargs["language"], "en")
        self.assertEqual(transcribe.call_args.kwargs["task"], "transcribe")


if __name__ == "__main__":
    unittest.main()

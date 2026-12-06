"""Cloud worker regressions using synthetic segments and mocked requests."""

import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from lesson_scribe import engine


class CloudEngineTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="cloud-engine-test-", dir=str(scratch))
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.api_key = "unit-test-key"

    def recording(self, ranges, responses, *, speech=None, **context):
        events, jobs = queue.Queue(), queue.Queue()
        paths = []
        for index, (start, end) in enumerate(ranges):
            path = self.directory / "synthetic-{}.wav".format(index)
            paths.append(path)
            jobs.put(SimpleNamespace(path=path, start=start, commit_start=start, end=end))
        jobs.put(None)
        with patch.object(engine, "has_speech", return_value=True, side_effect=speech), \
                patch.object(engine, "load_model") as load, \
                patch.object(engine, "transcribe_file", side_effect=responses) as request, \
                patch.object(engine, "cleanup_session_audio", return_value=0) as cleanup:
            engine.transcription_worker(jobs, events, self.directory, model_name=engine.CLOUD_MODEL,
                                        interval_seconds=30, api_key=self.api_key,
                                        delete_audio_after_transcription=True, **context)
        load.assert_not_called()
        self.assertEqual(jobs.unfinished_tasks, 0)
        return paths, request.call_args_list, cleanup.call_count, list(events.queue)

    def read_json(self, name):
        return json.loads((self.directory / name).read_text(encoding="utf-8"))

    def test_recording_exports_capture_windows_without_word_timestamps(self):
        paths, calls, cleaned, events = self.recording(
            [(0, 30), (30, 34.275)], ["  First.\n  Another sentence. ", "Final bit."])
        self.assertEqual(calls, [call(path, self.api_key) for path in paths])
        self.assertEqual(cleaned, 1)
        cards = self.read_json("cards.json")
        self.assertEqual(cards, [
            {"key": 0, "start": 0, "end": 30, "text": "First. Another sentence."},
            {"key": 1, "start": 30, "end": 34.275, "text": "Final bit."},
        ])
        transcript = self.read_json("transcript.json")
        self.assertEqual(transcript["words"], [])
        self.assertEqual(transcript["lines"], [
            {field: card[field] for field in ("start", "end", "text")} for card in cards
        ])
        self.assertEqual((self.directory / "transcript.txt").read_text(encoding="utf-8"),
                         "First. Another sentence.\nFinal bit.\n")
        self.assertIn("00:00:30,000 --> 00:00:34,275",
                      (self.directory / "transcript.srt").read_text(encoding="utf-8"))
        self.assertEqual([len(value) for name, value in events if name == "cards"], [1, 2, 2])
        self.assertEqual(events[-1][0], "finished")

    def test_terminal_recording_error_skips_queued_requests_and_preserves_audio(self):
        denied = engine.CloudTranscriptionError("API 额度不足。", terminal=True)
        with self.assertLogs(engine.LOG, level="WARNING"):
            paths, calls, cleaned, events = self.recording(
                [(0, 30), (30, 60), (60, 65)], ["Saved.", denied])
        self.assertEqual(calls, [call(path, self.api_key) for path in paths[:2]])
        self.assertEqual(cleaned, 0)
        self.assertEqual([card["text"] for card in self.read_json("cards.json")], ["Saved."])
        self.assertTrue(any(name == "warning" and "额度不足" in value for name, value in events))
        self.assertEqual(events[-1][0], "finished")

    def test_empty_and_unexpected_errors_preserve_audio_without_exposing_key(self):
        with self.assertLogs(engine.LOG, level="ERROR") as logs:
            paths, calls, cleaned, events = self.recording(
                [(0, 30), (30, 60), (60, 65)], [" ", RuntimeError(self.api_key), "Recovered."])
        self.assertEqual(calls, [call(path, self.api_key) for path in paths])
        self.assertEqual(cleaned, 0)
        self.assertEqual([card["key"] for card in self.read_json("cards.json")], [2])
        self.assertNotIn(self.api_key, "\n".join(logs.output))
        self.assertFalse(any(self.api_key in str(value) for _, value in events))

    def test_cloud_import_keeps_prior_transcript_and_source_after_error(self):
        source = self.directory / "original.wav"
        source.write_bytes(b"synthetic original")
        events = queue.Queue()
        denied = engine.CloudTranscriptionError("API 项目权限有误。", terminal=True)

        def source_chunks():
            yield b"one", 0, 30
            yield b"two", 30, 60
            self.fail("A terminal error should stop decoding more chunks")

        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "load_model") as load, \
                patch.object(engine, "iter_wav_chunks", return_value=source_chunks()) as chunks, \
                patch.object(engine, "transcribe_wav", side_effect=["Saved.", denied]) as request, \
                patch.object(engine, "cleanup_session_audio") as cleanup, \
                self.assertLogs(engine.LOG, level="WARNING"):
            engine.import_audio(source, self.directory, events, model_name=engine.CLOUD_MODEL,
                                interval_seconds=30, api_key=self.api_key)
        chunks.assert_called_once_with(source, 30)
        self.assertEqual(request.call_args_list, [call(b"one", self.api_key), call(b"two", self.api_key)])
        load.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(source.read_bytes(), b"synthetic original")
        self.assertEqual([card["text"] for card in self.read_json("cards.json")], ["Saved."])
        self.assertEqual([event for event, _ in events.queue].count("cards"), 1)
        self.assertIn(("asr_halted", str(denied)), events.queue)
        self.assertEqual(self.read_json("transcription_gaps.json")["ranges"][-1]["start"], 60)
        self.assertIsNone(self.read_json("transcription_gaps.json")["ranges"][-1]["end"])
        self.assertEqual(list(events.queue)[-1][0], "finished")

    def test_silence_skips_cloud_and_card_without_marking_failure(self):
        with patch.object(engine, "is_digital_silence", return_value=True):
            paths, calls, cleaned, events = self.recording(
                [(0, 30), (30, 60), (60, 63)], ["First.", "Last."],
                speech=[True, False, True])
        self.assertEqual(calls, [call(paths[0], self.api_key), call(paths[2], self.api_key)])
        self.assertEqual([card["key"] for card in self.read_json("cards.json")], [0, 2])
        self.assertEqual(cleaned, 1)
        self.assertFalse(any(name == "warning" for name, _ in events))

    def test_uncertain_vad_negative_retains_audio_and_records_gap(self):
        with patch.object(engine, "is_digital_silence", return_value=False):
            paths, calls, cleaned, events = self.recording(
                [(0, 30), (30, 60), (60, 90)], ["First.", "Last."],
                speech=[True, False, True])
        self.assertEqual(cleaned, 0)
        self.assertEqual(calls, [call(paths[0], self.api_key), call(paths[2], self.api_key)])
        self.assertTrue(any(kind == "warning" for kind, _ in events))
        self.assertEqual([(gap["start"], gap["end"], gap["kind"])
                           for gap in self.read_json("transcription_gaps.json")["ranges"]],
                         [(30, 60, "uncertain_silence")])

    def test_terminal_failure_reports_entire_unprocessed_recording(self):
        denied = engine.CloudTranscriptionError("Test quota failure", terminal=True)
        with self.assertLogs(engine.LOG, level="WARNING"):
            paths, calls, cleaned, events = self.recording(
                [(0, 30), (30, 60), (60, 90), (90, 120), (120, 150)],
                ["First.", denied])
        self.assertEqual(cleaned, 0)
        self.assertEqual(len(calls), 2)
        self.assertIn(("asr_halted", "Test quota failure"), events)
        self.assertEqual([(gap["start"], gap["end"], gap["kind"])
                           for gap in self.read_json("transcription_gaps.json")["ranges"]],
                         [(30, 60, "failed"), (60, 150, "halted")])
        self.assertTrue(any(kind == "asr_gap" and "120" in value for kind, value in events))

    def test_hint_echo_retried_without_context_and_persistent_echo_is_not_saved(self):
        keywords = ("appearance", "clarity", "colour intensity", "hue", "aroma",
                    "bouquet", "nose", "palate", "body", "tannins", "acidity")
        echo = ", ".join(keywords) + "."
        with self.assertLogs(engine.LOG, level="WARNING"):
            paths, calls, cleaned, events = self.recording(
                [(0, 30), (30, 60), (60, 90)],
                [echo, "The wine is dry.", echo, echo, "Next wine."],
                course_keywords=keywords)
        self.assertEqual(calls, [call(paths[0], self.api_key, course_keywords=keywords),
                                 call(paths[0], self.api_key),
                                 call(paths[1], self.api_key, course_keywords=keywords),
                                 call(paths[1], self.api_key),
                                 call(paths[2], self.api_key, course_keywords=keywords)])
        self.assertEqual([card["text"] for card in self.read_json("cards.json")],
                         ["The wine is dry.", "Next wine."])
        self.assertFalse(any(echo in str(value) for name, value in events if name == "cards"))
        self.assertEqual(cleaned, 0)

    def test_cloud_import_skips_silent_chunk(self):
        events = queue.Queue()
        segments = (chunk for chunk in [(b"silent", 0, 30), (b"speech", 30, 32)])
        with patch.object(engine, "has_speech", side_effect=[False, True]), \
                patch.object(engine, "is_digital_silence", return_value=True), \
                patch.object(engine, "iter_wav_chunks", return_value=segments), \
                patch.object(engine, "transcribe_wav", return_value="Hello.") as request:
            engine.import_audio(self.directory / "original.wav", self.directory, events,
                                model_name=engine.CLOUD_MODEL, interval_seconds=30, api_key=self.api_key)
        request.assert_called_once_with(b"speech", self.api_key)
        self.assertEqual([card["key"] for card in self.read_json("cards.json")], [1])


if __name__ == "__main__":
    unittest.main()

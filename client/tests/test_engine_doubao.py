"""Exercise the Doubao engine route using only synthetic audio/API responses."""
import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from lesson_scribe import engine


class DoubaoEngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="doubao-engine-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.events = queue.Queue()
        self.key = "unit-test-key"
        self.options = {"model_name": engine.DOUBAO_MODEL, "interval_seconds": 30,
                        "api_key": self.key}

    def read_json(self, name):
        return json.loads((self.directory / name).read_text(encoding="utf-8"))

    def jobs(self, count):
        jobs = queue.Queue()
        paths = []
        for index in range(count):
            path = self.directory / f"chunk-{index}.wav"
            paths.append(path)
            jobs.put(SimpleNamespace(path=path, start=index*30, commit_start=index*30,
                                     end=(index+1)*30))
        jobs.put(None)
        return jobs, paths

    def test_recording_uses_doubao_and_retains_audio_on_terminal_error(self):
        jobs, paths = self.jobs(3)
        denied = engine.CloudTranscriptionError("豆包语音额度不足。", terminal=True)
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "transcribe_doubao_wav", side_effect=["First text.", denied]) as request, \
                patch.object(engine, "transcribe_file") as openai, \
                patch.object(engine, "transcribe_bailian_wav") as bailian, \
                patch.object(engine, "load_model") as local, \
                patch.object(engine, "cleanup_session_audio") as cleanup, \
                self.assertLogs(engine.LOG, level="WARNING"):
            engine.transcription_worker(jobs, self.events, self.directory,
                                        delete_audio_after_transcription=True, **self.options)
        self.assertEqual(request.call_args_list, [call(path, self.key) for path in paths[:2]])
        openai.assert_not_called()
        bailian.assert_not_called()
        local.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(jobs.unfinished_tasks, 0)
        self.assertIn(("asr_halted", str(denied)), self.events.queue)
        self.assertEqual(self.read_json("cards.json"),
                         [{"key": 0, "start": 0, "end": 30, "text": "First text."}])
        self.assertEqual(self.read_json("transcript.json")["words"], [])
        self.assertEqual([(x["start"], x["end"], x["kind"])
                          for x in self.read_json("transcription_gaps.json")["ranges"]],
                         [(30, 60, "failed"), (60, 90, "halted")])

    def test_import_routes_decoded_wav_and_preserves_exact_end(self):
        source = self.directory / "source.mp3"
        chunks = (chunk for chunk in [(b"first", 0, 30), (b"last", 30, 31.5)])
        vocabulary = ("a specialized term",)
        with patch.object(engine, "iter_wav_chunks", return_value=chunks) as decode, \
                patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "transcribe_doubao_wav", side_effect=["First.", "Last."]) as request, \
                patch.object(engine, "transcribe_wav") as other:
            engine.import_audio(source, self.directory, self.events,
                                course_keywords=vocabulary, **self.options)
        decode.assert_called_once_with(source, 30)
        self.assertEqual(request.call_args_list,
                         [call(audio, self.key, course_keywords=vocabulary) for audio in (b"first", b"last")])
        other.assert_not_called()
        self.assertEqual(self.read_json("cards.json"), [
            {"key": 0, "start": 0, "end": 30, "text": "First."},
            {"key": 1, "start": 30, "end": 31.5, "text": "Last."},
        ])

    def test_recording_hint_echo_does_not_trigger_a_second_paid_request(self):
        jobs, paths = self.jobs(2)
        keywords = ("first", "second", "third", "fourth", "fifth", "sixth",
                    "seventh", "eighth")
        echo = ", ".join(keywords)
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "transcribe_doubao_wav", side_effect=[echo, "Real lecture."]) as request, \
                patch.object(engine, "cleanup_session_audio") as cleanup, \
                self.assertLogs(engine.LOG, level="WARNING"):
            engine.transcription_worker(jobs, self.events, self.directory,
                                        delete_audio_after_transcription=True,
                                        course_keywords=keywords, **self.options)
        self.assertEqual(request.call_args_list,
                         [call(path, self.key, course_keywords=keywords) for path in paths])
        cleanup.assert_not_called()
        self.assertEqual([card["text"] for card in self.read_json("cards.json")], ["Real lecture."])
        self.assertEqual(self.read_json("transcription_gaps.json")["ranges"][0]["kind"], "failed")

    def test_silent_recording_is_never_uploaded(self):
        jobs, _ = self.jobs(1)
        with patch.object(engine, "has_speech", return_value=False), \
                patch.object(engine, "is_digital_silence", return_value=True), \
                patch.object(engine, "transcribe_doubao_wav") as request:
            engine.transcription_worker(jobs, self.events, self.directory, **self.options)
        request.assert_not_called()
        self.assertEqual(self.read_json("cards.json"), [])

    def test_missing_key_reports_doubao_not_openai(self):
        jobs, _ = self.jobs(1)
        with patch.object(engine, "transcribe_doubao_wav") as request:
            engine.transcription_worker(jobs, self.events, self.directory,
                                        **dict(self.options, api_key=None))
        request.assert_not_called()
        warnings = [value for kind, value in self.events.queue if kind == "warning"]
        self.assertTrue(any("豆包 API 密钥" in warning for warning in warnings))
        self.assertFalse(any("OpenAI" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()

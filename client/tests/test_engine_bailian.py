"""Exercise both Bailian ASR entry points without network access."""

import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from lesson_scribe import engine


class BailianEngineTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(prefix="bailian-engine-test-", dir=str(scratch))
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.events = queue.Queue()
        self.options = {
            "model_name": engine.BAILIAN_MODEL,
            "interval_seconds": 30,
            "api_key": "synthetic-key",
            "bailian_endpoint": "https://ws-test.cn-beijing.maas.aliyuncs.com",
            "course_topic": "Plant anatomy",
            "course_keywords": ("xylem",),
        }

    def request(self, audio):
        return call(audio, self.options["api_key"], endpoint=self.options["bailian_endpoint"],
                    course_topic="Plant anatomy", course_keywords=("xylem",))

    def cards(self):
        return json.loads((self.directory / "cards.json").read_text(encoding="utf-8"))

    def test_recording_saves_english_with_capture_windows_and_stops_on_quota_error(self):
        jobs = queue.Queue()
        paths = [self.directory / f"chunk-{index}.wav" for index in range(3)]
        for index, path in enumerate(paths):
            start = index * 30
            jobs.put(SimpleNamespace(path=path, start=start, commit_start=start, end=start + 30))
        jobs.put(None)
        denied = engine.CloudTranscriptionError("百炼免费额度已用完。", terminal=True)
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "transcribe_bailian_wav", side_effect=["The xylem.", denied]) as request, \
                patch.object(engine, "transcribe_file") as openai, \
                patch.object(engine, "load_model") as local, \
                patch.object(engine, "cleanup_session_audio") as cleanup, \
                self.assertLogs(engine.LOG, level="WARNING"):
            engine.transcription_worker(jobs, self.events, self.directory,
                                        delete_audio_after_transcription=True, **self.options)

        self.assertEqual(request.call_args_list, [self.request(path) for path in paths[:2]])
        openai.assert_not_called()
        local.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(jobs.unfinished_tasks, 0)
        self.assertEqual(self.cards(), [{"key": 0, "start": 0, "end": 30, "text": "The xylem."}])
        self.assertTrue(any(name == "warning" and "额度" in value for name, value in self.events.queue))
        self.assertEqual(list(self.events.queue)[-1][0], "finished")

    def test_import_sends_decoded_wav_including_final_partial_chunk(self):
        source = self.directory / "source.mp3"
        segments = (chunk for chunk in [(b"first wav", 0, 30), (b"last wav", 30, 31)])
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "iter_wav_chunks", return_value=segments) as chunks, \
                patch.object(engine, "transcribe_bailian_wav", side_effect=["First.", "Last."]) as request, \
                patch.object(engine, "transcribe_wav") as openai, \
                patch.object(engine, "load_model") as local:
            engine.import_audio(source, self.directory, self.events, **self.options)

        chunks.assert_called_once_with(source, 30)
        self.assertEqual(request.call_args_list, [self.request(b"first wav"), self.request(b"last wav")])
        openai.assert_not_called()
        local.assert_not_called()
        self.assertEqual(self.cards(), [
            {"key": 0, "start": 0, "end": 30, "text": "First."},
            {"key": 1, "start": 30, "end": 31, "text": "Last."},
        ])
        self.assertFalse(any(name == "warning" for name, _ in self.events.queue))


if __name__ == "__main__":
    unittest.main()

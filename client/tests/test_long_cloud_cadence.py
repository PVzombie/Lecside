"""Two-minute cloud capture safety, with no network requests."""

import hashlib
import io
import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
import wave

from lesson_scribe import engine


def write_wav(path, seconds, rate=16000, channels=1, sample=b"\x10\x00"):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        one_second = sample * rate * channels
        for _ in range(seconds):
            audio.writeframesraw(one_second)


class LongCloudCadenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_worker(self, directory, model, chunks, **kwargs):
        events, jobs = queue.Queue(), queue.Queue()
        for path, start, end in chunks:
            jobs.put(SimpleNamespace(path=path, start=start, commit_start=start, end=end))
        jobs.put(None)
        engine.transcription_worker(jobs, events, directory, model_name=model,
                                    api_key="synthetic-key", interval_seconds=120,
                                    delete_audio_after_transcription=False, **kwargs)
        self.assertEqual(jobs.unfinished_tasks, 0)
        self.assertEqual(list(events.queue)[-1][0], "finished")
        return list(events.queue)

    def test_all_cloud_providers_receive_bounded_wav_and_original_time(self):
        path = self.root / "capture.wav"
        write_wav(path, 120, rate=96000, channels=2)
        self.assertGreater(path.stat().st_size, 25_000_000)
        original_hash = hashlib.sha256(path.read_bytes()).digest()
        for model, method in ((engine.CLOUD_MODEL, "transcribe_wav"),
                              (engine.BAILIAN_MODEL, "transcribe_bailian_wav"),
                              (engine.DOUBAO_MODEL, "transcribe_doubao_wav")):
            with self.subTest(model=model):
                directory = self.root / model
                directory.mkdir()
                with patch.object(engine, "has_speech", return_value=True) as speech, \
                        patch.object(engine, method, return_value="The first paragraph.") as request, \
                        patch.object(engine, "transcribe_file") as direct:
                    self.run_worker(directory, model, [(path, 120, 240)],
                                    bailian_endpoint="https://synthetic.example",
                                    course_topic="Plant anatomy")
                speech.assert_called_once_with(path)
                direct.assert_not_called()
                request.assert_called_once()
                payload, key = request.call_args.args
                self.assertEqual(key, "synthetic-key")
                self.assertIsInstance(payload, bytes)
                self.assertLess(len(payload), 4_000_000)
                self.assertEqual(request.call_args.kwargs["course_topic"], "Plant anatomy")
                with wave.open(io.BytesIO(payload), "rb") as audio:
                    self.assertEqual((audio.getnchannels(), audio.getsampwidth(),
                                      audio.getframerate(), audio.getnframes()),
                                     (1, 2, 16000, 120 * 16000))
                cards = json.loads((directory / "cards.json").read_text(encoding="utf-8"))
                self.assertEqual(cards, [{"key": 1, "start": 120, "end": 240,
                                          "text": "The first paragraph."}])
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), original_hash)

    def test_short_live_tail_still_uses_original_path(self):
        first = self.root / "long.wav"
        tail = self.root / "tail.wav"
        write_wav(first, 120)
        write_wav(tail, 12)
        with patch.object(engine, "has_speech", return_value=True) as speech, \
                patch.object(engine, "transcribe_wav", return_value="First.") as normalized, \
                patch.object(engine, "transcribe_file", return_value="Tail.") as original:
            self.run_worker(self.root, engine.CLOUD_MODEL, [(first, 0, 120), (tail, 120, 132)])
        speech.assert_has_calls([call(first), call(tail)])
        normalized.assert_called_once()
        original.assert_called_once_with(tail, "synthetic-key")
        cards = json.loads((self.root / "cards.json").read_text(encoding="utf-8"))
        self.assertEqual([(card["start"], card["end"], card["text"]) for card in cards],
                         [(0, 120, "First."), (120, 132, "Tail.")])

    def test_long_nonzero_no_speech_does_not_normalize_or_discard(self):
        path = self.root / "uncertain.wav"
        write_wav(path, 120)
        with patch.object(engine, "has_speech", return_value=False), \
                patch.object(engine, "iter_wav_chunks") as prepare, \
                patch.object(engine, "transcribe_wav") as normalized, \
                patch.object(engine, "transcribe_file") as direct:
            events = self.run_worker(self.root, engine.CLOUD_MODEL, [(path, 0, 120)])
        prepare.assert_not_called()
        normalized.assert_not_called()
        direct.assert_not_called()
        self.assertTrue(path.is_file())
        self.assertTrue(any(name == "warning" and "非完全静音" in text
                            for name, text in events))

    def test_decode_failure_retains_segment_and_considers_later_chunk(self):
        first = self.root / "corrupt.wav"
        tail = self.root / "tail.wav"
        first.write_bytes(b"malformed capture")
        write_wav(tail, 5)
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "transcribe_wav") as normalized, \
                patch.object(engine, "transcribe_file", return_value="Later.") as direct, \
                self.assertLogs(engine.LOG, level="WARNING"):
            events = self.run_worker(self.root, engine.CLOUD_MODEL, [(first, 0, 120), (tail, 120, 125)])
        normalized.assert_not_called()
        direct.assert_called_once_with(tail, "synthetic-key")
        self.assertEqual(first.read_bytes(), b"malformed capture")
        self.assertTrue(any(name == "warning" and "录音已保留" in text for name, text in events))
        cards = json.loads((self.root / "cards.json").read_text(encoding="utf-8"))
        self.assertEqual(cards, [{"key": 1, "start": 120, "end": 125, "text": "Later."}])


if __name__ == "__main__":
    unittest.main()

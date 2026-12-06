"""Regression checks for course hints reaching both transcription backends."""

from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import engine
from lesson_scribe.transcript import Word


COURSE_CONTEXT = {"course_topic": "Plant physiology",
                  "course_keywords": ("xylem", "water potential")}


class CourseContextTests(unittest.TestCase):
    def test_local_whisper_uses_initial_prompt_and_hotwords(self):
        model = Mock()
        model.transcribe.return_value = ([], None)

        engine.recognize(model, Path("synthetic.wav"), **COURSE_CONTEXT)

        options = model.transcribe.call_args.kwargs
        self.assertEqual(options["initial_prompt"], "Plant physiology")
        self.assertEqual(options["hotwords"], "xylem, water potential")
        self.assertEqual(options["beam_size"], 5)
        self.assertEqual(options["vad_parameters"]["speech_pad_ms"], 400)
        self.assertFalse(options["condition_on_previous_text"])

    def test_local_digital_silence_never_decoded_with_hints(self):
        model = Mock()
        with patch.object(engine, "is_digital_silence", return_value=True):
            self.assertEqual(engine.recognize(model, Path("synthetic.wav"), **COURSE_CONTEXT), [])
        model.transcribe.assert_not_called()

    def test_suspicious_local_hint_echo_is_redecoded_without_prompt(self):
        keywords = ("one", "two", "three", "four", "five", "six", "seven", "eight")
        model = Mock()

        def segmentation(text):
            return ([SimpleNamespace(words=[SimpleNamespace(start=0, end=1, word=text)])], None)

        model.transcribe.side_effect = [segmentation(" ".join(keywords)), segmentation("Heard sentence.")]
        words = engine.recognize(model, Path("synthetic.wav"), course_keywords=keywords)
        self.assertEqual(words, [Word(0, 1, "Heard sentence.")])
        self.assertEqual(model.transcribe.call_count, 2)
        self.assertNotIn("hotwords", model.transcribe.call_args.kwargs)

    def test_persistent_local_hint_echo_is_not_published(self):
        keywords = ("one", "two", "three", "four", "five", "six", "seven", "eight")
        model = Mock()
        model.transcribe.return_value = (
            [SimpleNamespace(words=[SimpleNamespace(start=0, end=1, word=" ".join(keywords))])], None)
        self.assertEqual(engine.recognize(model, Path("synthetic.wav"), course_keywords=keywords), [])
        self.assertEqual(model.transcribe.call_count, 2)

    def test_both_entry_points_pass_course_context_to_selected_backend(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="course-engine-test-", dir=str(scratch)) as directory:
            for cloud in (False, True):
                for live in (False, True):
                    with self.subTest(cloud=cloud, live=live):
                        self.check_dispatch(directory, cloud, live)

    def check_dispatch(self, directory, cloud, live):
        model = object()
        path = Path(directory) / "synthetic.wav"
        options = dict(COURSE_CONTEXT, model_name=engine.CLOUD_MODEL if cloud else engine.DEFAULT_MODEL,
                       api_key="unit-test-key" if cloud else None, interval_seconds=30)
        events = queue.Queue()
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "load_model", return_value=model), \
                patch.object(engine, "recognize", return_value=[Word(0, 0.5, "Root.")]) as local, \
                patch.object(engine, "transcribe_file", return_value="Root.") as cloud_file, \
                patch.object(engine, "iter_wav_chunks", return_value=(chunk for chunk in [(b"wav", 0, 30)])), \
                patch.object(engine, "transcribe_wav", return_value="Root.") as cloud_wav:
            if live:
                jobs = queue.Queue()
                jobs.put(SimpleNamespace(path=path, start=0, commit_start=0, end=30))
                jobs.put(None)
                engine.transcription_worker(jobs, events, directory, **options)
            else:
                engine.import_audio(path, directory, events, **options)

        if not cloud:
            expected_args = (model, path, 0) if live else (model, path)
            local.assert_called_once_with(*expected_args, **COURSE_CONTEXT)
        elif live:
            cloud_file.assert_called_once_with(path, "unit-test-key", **COURSE_CONTEXT)
        else:
            cloud_wav.assert_called_once_with(b"wav", "unit-test-key", **COURSE_CONTEXT)


if __name__ == "__main__":
    unittest.main()

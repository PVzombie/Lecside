"""Exact user-configured course-title echo regressions; no real audio or APIs."""

import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import engine
from lesson_scribe.transcript import Word
from lesson_scribe.transcript_guard import leading_course_title_echo_span


def segmentation(*pieces):
    """Build Whisper-like words with known, non-overlapping original timings."""
    return ([SimpleNamespace(words=[
        SimpleNamespace(start=start, end=end, word=text)
        for start, end, text in pieces
    ])], None)


class CourseTitleSpanTests(unittest.TestCase):
    def test_entire_configured_title_is_echo_independent_of_subject(self):
        for topic, text in (
            ("Wine tasting", "Wine tasting."),
            ("Botany", "   BOTANY!!! "),
            ("Introduction to plant science", "Introduction to plant science"),
            ("Soil Science", "soil-science."),
            ("土壤分类", "土壤分类。"),
            ("Wine tasting", "Wine tasting. WINE TASTING. wine tasting!"),
            ("Wine tasting", "Wine tasting Wine tasting"),
        ):
            with self.subTest(topic=topic, text=text):
                span = leading_course_title_echo_span(text, topic)
                self.assertGreater(span, 0)
                self.assertFalse(text[span:].strip(),
                                 "An exact title-only output must leave no transcript")

    def test_standalone_leading_title_is_removed_but_real_sentence_remains(self):
        for topic, text, remainder in (
            ("Wine tasting", "Wine tasting. Pineapple.", "Pineapple."),
            ("Wine tasting", "WINE TASTING! Wine tasting. Pineapple.", "Pineapple."),
            ("Wine tasting", "Wine tasting. Step three. ... strawberry.", "Step three. ... strawberry."),
            ("土壤分类", "土壤分类。请看下一页。", "请看下一页。"),
        ):
            with self.subTest(topic=topic, text=text):
                span = leading_course_title_echo_span(text, topic)
                self.assertGreater(span, 0)
                self.assertEqual(text[span:].strip(), remainder)

    def test_integrated_title_or_unconfigured_phrase_is_not_filtered(self):
        for topic, text in (
            ("Wine tasting", "Wine tasting is a sensory evaluation of wine."),
            ("Wine tasting", "Today we will discuss wine tasting."),
            ("Wine tasting", "Wine tasting, when done properly, is helpful."),
            ("Wine tasting", "Wine tastings are helpful."),
            ("Wine tasting", "Wine taste"),
            ("Wine tasting", "Pineapple."),
            ("", "Wine tasting."),
            ("   ", "Wine tasting."),
            ("Wine tasting", ""),
        ):
            with self.subTest(topic=topic, text=text):
                self.assertEqual(leading_course_title_echo_span(text, topic), 0)


class LocalCourseTitleEchoTests(unittest.TestCase):
    def recognize(self, topic, *pieces, offset=0):
        model = Mock()
        model.transcribe.return_value = segmentation(*pieces)
        with patch.object(engine, "is_digital_silence", return_value=False):
            words = engine.recognize(model, Path("synthetic.wav"), offset,
                                     course_topic=topic)
        self.assertEqual(model.transcribe.call_count, 1)
        return words

    def test_exact_short_single_word_and_long_titles_never_publish(self):
        for topic, pieces in (
            ("Wine tasting", ((0, 0.5, "Wine"), (0.5, 1, " tasting."))),
            ("Economics", ((0, 1, " ECONOMICS!"),)),
            ("Introduction to plant science", ((0, 1, "Introduction to plant science."),)),
            ("Wine tasting", ((0, 1, "Wine tasting."), (1, 2, " WINE TASTING!"))),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(self.recognize(topic, *pieces), [])

    def test_mixed_title_preserves_actual_word_timing(self):
        self.assertEqual(self.recognize(
            "Wine tasting",
            (0, 0.5, "Wine"), (0.5, 1, " tasting."),
            (1.5, 2, " Pineapple."),
            offset=30,
        ), [Word(31.5, 32, " Pineapple.")])

    def test_title_after_existing_keyword_echo_retry_is_also_suppressed(self):
        model = Mock()
        keywords = ("one", "two", "three", "four", "five", "six", "seven", "eight")
        model.transcribe.side_effect = [
            segmentation((0, 1, " ".join(keywords))),
            segmentation((0, 1, "Wine tasting.")),
        ]
        with patch.object(engine, "is_digital_silence", return_value=False):
            self.assertEqual(engine.recognize(model, Path("synthetic.wav"),
                                              course_topic="Wine tasting",
                                              course_keywords=keywords), [])
        self.assertEqual(model.transcribe.call_count, 2)
        self.assertNotIn("hotwords", model.transcribe.call_args.kwargs)

    def test_title_in_ordinary_sentence_passes_through(self):
        pieces = [(0, 0.5, "Wine"), (0.5, 1, " tasting"),
                  (1, 1.5, " is"), (1.5, 2, " useful.")]
        self.assertEqual(self.recognize("Wine tasting", *pieces),
                         [Word(start, end, text) for start, end, text in pieces])

    def test_unknown_title_never_hardcodes_a_lesson(self):
        pieces = [(0, 0.5, "Wine"), (0.5, 1, " tasting.")]
        self.assertEqual(self.recognize("Botany", *pieces),
                         [Word(start, end, text) for start, end, text in pieces])

    def test_worker_never_publishes_title_only_and_keeps_audio_for_review(self):
        with tempfile.TemporaryDirectory(prefix="course-title-local-") as directory:
            directory = Path(directory)
            jobs, events = queue.Queue(), queue.Queue()
            # No actual audio content: recognizer and digital-silence decision mocked.
            for index in range(2):
                jobs.put(SimpleNamespace(path=directory / f"synthetic-{index}.wav",
                                         start=index * 30, commit_start=index * 30,
                                         end=(index + 1) * 30, final=index == 1))
            jobs.put(None)

            def decode(path, **kwargs):
                if Path(path).name == "synthetic-0.wav":
                    return segmentation((0, 1, "Wine tasting."))
                return segmentation((0, 1, "Wine tasting."), (2, 3, " Pineapple."))

            model = Mock()
            model.transcribe.side_effect = decode
            with patch.object(engine, "is_digital_silence", return_value=False), \
                    patch.object(engine, "load_model", return_value=model), \
                    patch.object(engine, "cleanup_session_audio") as cleanup:
                engine.transcription_worker(jobs, events, directory,
                                            model_name=engine.DEFAULT_MODEL,
                                            interval_seconds=30, course_topic="Wine tasting",
                                            delete_audio_after_transcription=True)
            cards = json.loads((directory / "cards.json").read_text(encoding="utf-8"))
            self.assertEqual([card["text"] for card in cards], ["Pineapple."])
            self.assertTrue(all("Wine tasting." not in str(value)
                                for name, value in list(events.queue) if name == "cards"))
            cleanup.assert_not_called()


class CloudCourseTitleEchoTests(unittest.TestCase):
    def transcribe(self, provider, response, topic="Wine tasting"):
        request = Mock(return_value=response)
        # Exercise every provider branch; never contact their services.
        with patch.object(engine, "has_speech", return_value=True), \
                patch.object(engine, "transcribe_bailian_wav", request), \
                patch.object(engine, "transcribe_doubao_wav", request):
            checked = engine._cloud_transcriber(provider, request, "", {"course_topic": topic})
            try:
                return checked(b"synthetic wav", "unit-test-key")
            except engine.CloudTranscriptionError as exc:
                self.assertFalse(exc.terminal, "A title echo must not halt the recording")
                return None
            finally:
                self.assertEqual(request.call_count, 1, "Title filtering should not spend another ASR request")

    def test_all_cloud_providers_suppress_exact_configured_title(self):
        for provider in (engine.CLOUD_MODEL, engine.BAILIAN_MODEL, engine.DOUBAO_MODEL):
            for topic, text in (("Wine tasting", "WINE TASTING."),
                                ("Economics", "Economics. Economics!")):
                with self.subTest(provider=provider, topic=topic):
                    result = self.transcribe(provider, text, topic)
                    self.assertFalse(result and result.strip())

    def test_all_cloud_providers_preserve_mixed_or_integrated_speech(self):
        for provider in (engine.CLOUD_MODEL, engine.BAILIAN_MODEL, engine.DOUBAO_MODEL):
            for text, expected in (
                ("Wine tasting. Pineapple.", "Pineapple."),
                ("Wine tasting is useful.", "Wine tasting is useful."),
                ("Today we discuss wine tasting.", "Today we discuss wine tasting."),
            ):
                with self.subTest(provider=provider, text=text):
                    self.assertEqual(self.transcribe(provider, text), expected)

    def test_title_after_existing_keyword_echo_retry_is_also_suppressed(self):
        keywords = ("one", "two", "three", "four", "five", "six", "seven", "eight")
        request = Mock(side_effect=[" ".join(keywords), "Wine tasting."])
        with patch.object(engine, "has_speech", return_value=True):
            checked = engine._cloud_transcriber(engine.CLOUD_MODEL, request, "",
                                                {"course_topic": "Wine tasting",
                                                 "course_keywords": keywords})
            with self.assertRaises(engine.CloudTranscriptionError) as failure:
                checked(b"synthetic wav", "unit-test-key")
        self.assertFalse(failure.exception.terminal)
        self.assertEqual(request.call_count, 2)

    def test_cloud_worker_retains_recording_and_never_publishes_echo(self):
        with tempfile.TemporaryDirectory(prefix="course-title-cloud-") as directory:
            directory = Path(directory)
            jobs, events = queue.Queue(), queue.Queue()
            for index in range(2):
                jobs.put(SimpleNamespace(path=directory / f"synthetic-{index}.wav",
                                         start=index * 30, commit_start=index * 30,
                                         end=(index + 1) * 30))
            jobs.put(None)

            def response(path, key, **kwargs):
                if path.name == "synthetic-0.wav":
                    return "Wine tasting."
                return "Wine tasting. Pineapple."

            with patch.object(engine, "has_speech", return_value=True), \
                    patch.object(engine, "is_digital_silence", return_value=False), \
                    patch.object(engine, "transcribe_file", side_effect=response), \
                    patch.object(engine, "cleanup_session_audio") as cleanup:
                engine.transcription_worker(jobs, events, directory, model_name=engine.CLOUD_MODEL,
                                            interval_seconds=30, api_key="unit-test-key",
                                            course_topic="Wine tasting",
                                            delete_audio_after_transcription=True)
            cards = json.loads((directory / "cards.json").read_text(encoding="utf-8"))
            self.assertEqual([card["text"] for card in cards], ["Pineapple."])
            self.assertTrue(all("Wine tasting." not in str(value)
                                for name, value in list(events.queue) if name == "cards"))
            cleanup.assert_not_called()


if __name__ == "__main__":
    unittest.main()


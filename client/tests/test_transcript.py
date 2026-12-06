import json
import unittest

from lesson_scribe.transcript import (
    TranscriptLine,
    Word,
    format_clock,
    format_srt_timestamp,
    lines_from_words,
    lines_to_json,
    lines_to_srt,
    lines_to_text,
    offset_words,
)


class PauseGroupingTests(unittest.TestCase):
    def test_exact_one_second_pause_starts_new_line(self):
        result = lines_from_words([Word(0.0, 0.4, "Hello."), Word(1.4, 2, " Again.")])
        self.assertEqual([line.text for line in result], ["Hello.", "Again."])

    def test_short_pause_does_not_split_even_at_sentence_end(self):
        result = lines_from_words([Word(0, 0.5, "Hello."), Word(1.499, 2, " Again.")])
        self.assertEqual(result, [TranscriptLine(0, 2, "Hello. Again.")])

    def test_punctuation_and_contractions_are_not_separated_by_spaces(self):
        words = [
            Word(0, 0.1, " I"), Word(0.1, 0.2, "'m"), Word(0.2, 0.3, " fine"),
            Word(0.3, 0.4, ","), Word(0.4, 0.5, " thanks"), Word(0.5, 0.6, "!"),
        ]
        self.assertEqual(lines_from_words(words)[0].text, "I'm fine, thanks!")

    def test_overlapping_word_ends_do_not_create_a_false_pause(self):
        result = lines_from_words([
            Word(0, 2, "Long"), Word(0.5, 0.6, " overlap"), Word(2.2, 2.5, " word"),
        ])
        self.assertEqual(result, [TranscriptLine(0, 2.5, "Long overlap word")])

    def test_whitespace_only_tokens_cannot_bridge_a_real_pause(self):
        result = lines_from_words([
            Word(0, 0.3, "One"), Word(0.3, 1.5, "  "), Word(1.5, 2, "Two"),
        ])
        self.assertEqual([line.text for line in result], ["One", "Two"])

    def test_empty_input_and_blank_words(self):
        self.assertEqual(lines_from_words([]), [])
        self.assertEqual(lines_from_words([Word(0, 1, " \n")]), [])

    def test_custom_pause_and_chunk_offset(self):
        words = offset_words([Word(0, 0.2, "first"), Word(0.7, 0.9, "second")], 120)
        self.assertEqual(lines_from_words(words, 0.5), [
            TranscriptLine(120, 120.2, "first"), TranscriptLine(120.7, 120.9, "second"),
        ])

    def test_invalid_pause_is_rejected(self):
        for pause in (0, -1, float("nan"), float("inf")):
            with self.subTest(pause=pause), self.assertRaises(ValueError):
                lines_from_words([], pause)


class RenderingTests(unittest.TestCase):
    def test_time_formats_and_rounding_carry(self):
        self.assertEqual(format_clock(3661.99), "01:01:01")
        self.assertEqual(format_clock(90000), "25:00:00")
        self.assertEqual(format_clock(-1), "00:00:00")
        self.assertEqual(format_srt_timestamp(59.9996), "00:01:00,000")
        self.assertEqual(format_srt_timestamp(3661.125), "01:01:01,125")

    def test_text_srt_and_json_keep_the_same_lines(self):
        lines = [TranscriptLine(0.25, 1.2, "Hello!"), TranscriptLine(120, 121, "\u4f60\u597d")]
        self.assertEqual(lines_to_text(lines), "Hello!\n\u4f60\u597d\n")
        self.assertEqual(lines_to_text(lines, True), "[00:00:00] Hello!\n[00:02:00] \u4f60\u597d\n")
        self.assertEqual(lines_to_srt(lines),
                         "1\n00:00:00,250 --> 00:00:01,200\nHello!\n\n"
                         "2\n00:02:00,000 --> 00:02:01,000\n\u4f60\u597d\n")
        decoded = json.loads(lines_to_json(lines))
        self.assertEqual(decoded[1], {"start": 120, "end": 121, "text": "\u4f60\u597d"})
        self.assertIn("\u4f60\u597d", lines_to_json(lines))

    def test_empty_rendering(self):
        self.assertEqual(lines_to_text([]), "")
        self.assertEqual(lines_to_srt([]), "")
        self.assertEqual(json.loads(lines_to_json([])), [])


if __name__ == "__main__":
    unittest.main()

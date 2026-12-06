"""Incremental-copy regressions; never open a window or use the clipboard."""
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app
from lesson_scribe.transcript import TranscriptLine


class IncrementalCopyTests(unittest.TestCase):
    def make_app(self, lines):
        instance = app.App.__new__(app.App)
        instance.root = Mock()
        instance.status = Mock()
        instance.lines = lines
        instance.directory = None
        instance._copied_text = ""
        return instance

    def test_first_copy_then_repeat_keeps_existing_clipboard(self):
        instance = self.make_app([TranscriptLine(0, 2, "First point.")])
        with patch.object(app, "copy_text", return_value=True) as copy, \
                patch.object(app, "show_text") as fallback:
            instance.copy()
            copy.assert_called_once_with(instance.root, "First point.")
            self.assertEqual(instance._copied_text, "First point.")
            instance.copy()
        self.assertEqual(copy.call_count, 1)
        instance.root.clipboard_clear.assert_not_called()
        fallback.assert_not_called()
        self.assertIn("新增", instance.status.set.call_args.args[0])

    def test_new_paragraph_copies_only_the_new_paragraph(self):
        instance = self.make_app([TranscriptLine(0, 2, "First point.")])
        with patch.object(app, "copy_text", return_value=True) as copy:
            instance.copy()
            instance.lines.append(TranscriptLine(60, 63, "Second point."))
            instance.copy()
        self.assertEqual(copy.call_args.args, (instance.root, "Second point."))
        self.assertEqual(instance._copied_text, "First point.\nSecond point.")

    def test_last_line_continuation_with_same_timestamp_is_not_lost(self):
        instance = self.make_app([TranscriptLine(114, 116, "Main root")])
        with patch.object(app, "copy_text", return_value=True) as copy:
            instance.copy()
            instance.lines = [TranscriptLine(114, 121, "Main root develops lateral roots.")]
            instance.copy()
        self.assertEqual(copy.call_args.args, (instance.root, "develops lateral roots."))
        self.assertEqual(instance._copied_text, "Main root develops lateral roots.")

    def test_failure_keeps_cursor_and_retry_copies_the_same_new_text(self):
        instance = self.make_app([TranscriptLine(0, 2, "Previously sent.")])
        with patch.object(app, "copy_text", return_value=True):
            instance.copy()
        instance.lines.append(TranscriptLine(60, 64, "New important point."))
        with patch.object(app, "copy_text", side_effect=PermissionError("Synthetic denial")), \
                patch.object(app, "show_text") as fallback, \
                patch.object(app.LOG, "exception"):
            instance.copy()
        self.assertEqual(instance._copied_text, "Previously sent.")
        self.assertEqual(fallback.call_args.args[2], "New important point.")
        with patch.object(app, "copy_text", return_value=True) as retry:
            instance.copy()
        retry.assert_called_once_with(instance.root, "New important point.")
        self.assertEqual(instance._copied_text, "Previously sent.\nNew important point.")

    def test_changed_prefix_falls_back_to_complete_text_with_notice(self):
        instance = self.make_app([TranscriptLine(0, 2, "Old words.")])
        with patch.object(app, "copy_text", return_value=True) as copy:
            instance.copy()
            instance.lines = [TranscriptLine(0, 3, "Corrected words.")]
            instance.copy()
        self.assertEqual(copy.call_args.args, (instance.root, "Corrected words."))
        self.assertEqual(instance._copied_text, "Corrected words.")
        self.assertIn("全文", instance.status.set.call_args.args[0])


if __name__ == "__main__":
    unittest.main()

"""Control regressions without opening windows or reading the real clipboard."""
import ctypes
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from lesson_scribe import app, desktop, viewers


class CopyControlTests(unittest.TestCase):
    def make_app(self, lines=(), directory=None):
        instance = app.App.__new__(app.App)
        instance.root = Mock()
        instance.status = Mock()
        instance.lines = [SimpleNamespace(text=line) for line in lines]
        instance.directory = directory
        return instance

    def test_empty_transcript_does_not_clear_existing_clipboard(self):
        instance = self.make_app()
        with patch.object(app, "copy_text", create=True) as copy, \
                patch.object(app, "show_text", create=True) as fallback:
            instance.copy()
        copy.assert_not_called()
        instance.root.clipboard_clear.assert_not_called()
        instance.root.clipboard_append.assert_not_called()
        fallback.assert_not_called()
        self.assertIn("没有", instance.status.set.call_args.args[0])

    def test_copy_uses_complete_transcript_without_display_timestamps(self):
        instance = self.make_app(["First line.", "Second line."])
        with patch.object(app, "copy_text", return_value=True, create=True) as copy, \
                patch.object(app, "show_text", create=True) as fallback:
            instance.copy()
        copy.assert_called_once_with(instance.root, "First line.\nSecond line.")
        fallback.assert_not_called()
        self.assertIn("已", instance.status.set.call_args.args[0])

    def test_native_copy_failure_offers_full_manual_copy_text(self):
        instance = self.make_app(["Whole transcript.", "Must remain accessible."])
        with patch.object(app, "copy_text", side_effect=PermissionError("Synthetic clipboard denial"), create=True), \
                patch.object(app, "show_text", create=True) as fallback, \
                patch.object(app.LOG, "exception"):
            instance.copy()
        fallback.assert_called_once()
        self.assertEqual(fallback.call_args.args[0], instance.root)
        self.assertEqual(fallback.call_args.args[2], "Whole transcript.\nMust remain accessible.")
        self.assertIn("失败", instance.status.set.call_args.args[0])
        self.assertNotIn("已复制", instance.status.set.call_args.args[0])

    def test_empty_memory_uses_current_saved_transcript(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="controls-copy-", dir=str(scratch)) as directory:
            expected = "Saved first line.\nSaved second line."
            (Path(directory) / "transcript.txt").write_text(expected, encoding="utf-8")
            instance = self.make_app(directory=Path(directory))
            with patch.object(app, "copy_text", return_value=True, create=True) as copy:
                instance.copy()
            copy.assert_called_once_with(instance.root, expected)


class LogReadingTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="controls-tail-", dir=str(scratch))
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "synthetic.log"

    def test_large_log_reads_only_tail_and_replaces_invalid_utf8(self):
        self.path.write_bytes(b"old entry\n" * 1000 + b"recent \xff entry\n")
        value = viewers.read_tail(self.path, max_bytes=32)
        self.assertIn("recent \ufffd entry", value)
        self.assertIn("末尾", value)
        self.assertLess(len(value), 100)

    def test_long_single_line_keeps_actual_tail(self):
        self.path.write_bytes(b"x" * 1000 + b"TAIL")
        value = viewers.read_tail(self.path, max_bytes=16)
        self.assertIn("TAIL", value)
        self.assertNotIn("x" * 17, value)

    def test_missing_log_identifies_path_and_specific_error(self):
        value = viewers.read_tail(self.path)
        self.assertIn(str(self.path), value)
        self.assertIn("FileNotFoundError", value)
        self.assertNotIn("请点击", value)

    def test_empty_log_is_reported_without_an_error(self):
        self.path.write_bytes(b"")
        value = viewers.read_tail(self.path)
        self.assertIn("为空", value)
        self.assertNotIn("无法读取", value)


class ClipboardResourceTests(unittest.TestCase):
    def test_empty_copy_does_not_load_or_touch_native_clipboard(self):
        with patch.object(desktop.ctypes, "WinDLL", create=True) as dll:
            self.assertFalse(desktop.copy_text(Mock(), ""))
        dll.assert_not_called()

    def test_clipboard_open_failure_frees_memory_without_closing_unowned_clipboard(self):
        user, kernel = MagicMock(), MagicMock()
        kernel.GlobalAlloc.return_value = 100
        kernel.GlobalLock.return_value = 200
        user.OpenClipboard.return_value = False
        with patch.object(desktop.os, "name", "nt"), \
                patch.object(desktop.ctypes, "WinDLL", side_effect=[user, kernel], create=True), \
                patch.object(desktop.ctypes, "memmove"), \
                patch.object(desktop.time, "sleep"), \
                patch.object(desktop.ctypes, "get_last_error", return_value=5, create=True):
            with self.assertRaises(OSError):
                desktop.copy_text(Mock(), "Synthetic text only")
        self.assertEqual(user.OpenClipboard.call_count, 5)
        user.EmptyClipboard.assert_not_called()
        user.CloseClipboard.assert_not_called()
        kernel.GlobalUnlock.assert_called_once_with(100)
        kernel.GlobalFree.assert_called_once_with(100)


if __name__ == "__main__":
    unittest.main()

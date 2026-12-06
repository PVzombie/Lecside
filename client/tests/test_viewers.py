"""Visual viewer regressions with isolated, fictional files and mocked clipboard."""
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from lesson_scribe import viewers
from lesson_scribe.controls import RoundedButton


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class ViewerTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
            ttk.Style(self.root).theme_use("clam")
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.addCleanup(self.root.destroy)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)

    @staticmethod
    def button(window, caption):
        return next(child for child in descendants(window)
                    if isinstance(child, RoundedButton) and child.cget("text") == caption)

    def test_saved_file_list_keeps_only_text_subtitles_and_non_audio_folders(self):
        for filename in ("transcript.txt", "transcript.srt", "transcript.json", "recording.wav", "notes.TXT",
                         "classroom_checkpoints.txt", "classroom_summary.txt"):
            (self.path / filename).write_text("synthetic", encoding="utf-8")
        (self.path / "audio").mkdir()
        (self.path / "class").mkdir()
        window = viewers.show_files(self.root, self.path)
        window.withdraw()
        tree = next(child for child in descendants(window) if isinstance(child, ttk.Treeview))
        labels = {tree.item(item, "text"): item for item in tree.get_children()}
        self.assertEqual(set(labels), {"class", "字幕.srt", "转写正文.txt", "notes.TXT",
                                      "课堂阶段笔记.txt", "课堂总结.txt"})
        tree.selection_set(labels["转写正文.txt"])
        with patch.object(viewers, "show_text") as preview:
            self.button(window, "查看选中项").invoke()
        preview.assert_called_once_with(window, "转写正文.txt", "synthetic", str(self.path/"transcript.txt"),
                                        "transcript.txt", export_source=self.path/"transcript.txt")
        exported = self.path / "exported.txt"
        with patch.object(viewers.filedialog, "asksaveasfilename", return_value=str(exported)):
            self.button(window, "另存选中文件").invoke()
        self.assertEqual(exported.read_text(encoding="utf-8"), "synthetic")

    def test_text_document_preserves_content_and_copy_export_actions(self):
        source = self.path / "transcript.srt"
        value = "1\n00:00:00,000 --> 00:00:10,000\nHello, everyone.\n"
        # Prove the export keeps original bytes rather than rewriting the preview.
        source.write_bytes(b"\xef\xbb\xbf" + value.encode("utf-8"))
        window = viewers.show_text(self.root, "字幕.srt", value, "课堂示例", source.name, export_source=source)
        window.withdraw()
        text = next(child for child in descendants(window) if isinstance(child, tk.Text))
        self.assertEqual(text.get("1.0", "end-1c"), value)
        with patch.object(viewers, "copy_text") as clipboard:
            self.button(window, "复制全部").invoke()
        clipboard.assert_called_once_with(window, value)
        target = self.path / "exported.srt"
        with patch.object(viewers.filedialog, "asksaveasfilename", return_value=str(target)):
            self.button(window, "另存为字幕").invoke()
        self.assertEqual(target.read_bytes(), source.read_bytes())


if __name__ == "__main__":
    unittest.main()

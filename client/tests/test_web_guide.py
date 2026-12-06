import tkinter as tk
from tkinter import simpledialog, ttk
import unittest
from unittest.mock import patch

from lesson_scribe import web_guide


def hidden_dialog(dialog, parent, title=None):
    tk.Toplevel.__init__(dialog, parent)
    dialog.withdraw()
    body = ttk.Frame(dialog)
    body.pack(fill="both", expand=True)
    dialog.article = dialog.body(body)
    dialog.buttonbox()


class WebGuideTests(unittest.TestCase):
    def test_supplied_screenshot_is_embedded_next_to_extension_instructions(self):
        self.assertTrue(web_guide.ENTRY_IMAGE.is_file())
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display not available")
        root.withdraw()
        try:
            with patch.object(simpledialog.Dialog, "__init__", hidden_dialog):
                dialog = web_guide.WebGuideDialog(root, install_prepared=True)
                article = dialog.article
                self.assertIn("拼图按钮", article.get("1.0", "end"))
                self.assertIn("绑定当前聊天", article.get("1.0", "end"))
                self.assertEqual(len(article.image_names()), 5)
                contents = article.get("1.0", "end")
                for earlier, later in (("拼图按钮", "管理扩展"), ("开发人员模式", "加载解压缩的扩展"), ("加载解压缩的扩展", "2. 打开已安装")):
                    self.assertLess(contents.index(earlier), contents.index(later))
                self.assertGreater(dialog.guide_images[0][1].width(), 400)
                self.assertIn("已绑定聊天", contents)
                self.assertEqual(str(article["state"]), "disabled")
                dialog.destroy()
        finally:
            root.destroy()

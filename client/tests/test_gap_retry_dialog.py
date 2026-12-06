"""Hidden-window checks for explicit conflict review (no recording or uploads)."""
from pathlib import Path
import queue
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app, gap_retry


class GapRetryDialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        self.addCleanup(self._destroy_root)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        self.client = app.App.__new__(app.App)
        self.client.root = self.root
        self.client.directory = Path(self.tmp.name)
        self.client.active = False
        self.client.closing = False
        self.client.session_kind = "class"
        self.client.status = Mock()
        self.client.events = queue.Queue()
        self.client.set_active = Mock(side_effect=lambda value: setattr(self.client, "active", value))
        self.gap = {"start": 28.0, "end": 30.0, "kind": "overlap_conflict",
                    "model": "small.en", "detail": "synthetic conflict",
                    "previewable": True, "retryable": False, "reviewable": True}
        self.review = SimpleNamespace(start=28.0, end=30.0,
                                      previous_text="can also be used", candidate_text="can also affect")

        def install_patch(target, name, **kwargs):
            patcher = patch.object(target, name, **kwargs)
            value = patcher.start()
            self.addCleanup(patcher.stop)
            return value

        # This UI-only test replaces ASR with synthetic callbacks; no model weight is needed.
        install_patch(app, "local_model_ready", return_value=True)
        self.list_gaps = install_patch(gap_retry, "list_retryable_gaps", return_value=[self.gap])
        self.prepare = install_patch(gap_retry, "prepare_conflict_review", return_value=self.review)
        self.apply = install_patch(gap_retry, "apply_conflict_review", return_value=True)
        self.retry = install_patch(gap_retry, "retry_gap", return_value=True)
        self.confirm = install_patch(app.messagebox, "askyesno", return_value=False)
        self.warning = install_patch(app.messagebox, "showwarning")
        self.info = install_patch(app.messagebox, "showinfo")
        self.play = install_patch(__import__("winsound"), "PlaySound")
        self.windows = []
        toplevel = tk.Toplevel

        def hidden_toplevel(parent):
            window = toplevel(parent)
            window.withdraw()
            window.grab_set = lambda: None
            self.windows.append(window)
            return window

        install_patch(app.tk, "Toplevel", side_effect=hidden_toplevel)

    def _destroy_root(self):
        # Cancel callbacks associated with any synthetic window still alive.
        for handle in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", handle)
        self.root.destroy()

    def open(self):
        self.client.open_gap_dialog()
        self.root.update_idletasks()
        return self.windows[-1]

    def wait_until(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            time.sleep(.015)
        self.fail("gap dialog asynchronous operation timed out")

    def children(self, parent):
        for child in parent.winfo_children():
            yield child
            yield from self.children(child)

    def button(self, window, text):
        return next(w for w in self.children(window)
                    if isinstance(w, ttk.Button) and w.cget("text") == text)

    def test_conflict_can_be_prepared_without_overwriting_and_declined(self):
        window = self.open()
        listbox = next(w for w in self.children(window) if isinstance(w, tk.Listbox))
        self.assertIn("可核对补转", listbox.get(0))
        button = self.button(window, "核对补转选中片段")
        self.assertEqual(str(button.cget("state")), "normal")
        button.invoke()
        self.assertEqual(str(button.cget("state")), "disabled")
        self.wait_until(lambda: self.confirm.called)
        self.prepare.assert_called_once_with(self.client.directory, self.gap, model_name="small.en")
        message = self.confirm.call_args.args[1]
        self.assertIn(self.review.previous_text, message)
        self.assertIn(self.review.candidate_text, message)
        self.assertEqual(self.confirm.call_args.kwargs["default"], app.messagebox.NO)
        self.apply.assert_not_called()
        self.retry.assert_not_called()
        self.assertFalse(self.client.active)
        self.assertEqual(str(button.cget("state")), "normal")

    def test_conflict_only_handed_off_after_confirmation(self):
        self.confirm.return_value = True
        window = self.open()
        self.button(window, "核对补转选中片段").invoke()
        self.wait_until(lambda: self.apply.called)
        self.confirm.assert_called_once()
        self.apply.assert_called_once_with(self.review, self.client.events)
        self.retry.assert_not_called()
        self.assertTrue(self.client.active)
        self.assertEqual(self.client.session_kind, "retry")
        self.assertFalse(window.winfo_exists())

    def test_closing_during_preparation_discards_the_result(self):
        entered, released, completed = threading.Event(), threading.Event(), threading.Event()

        def delayed(*args, **kwargs):
            entered.set()
            try:
                released.wait(3)
                return self.review
            finally:
                completed.set()

        self.addCleanup(released.set)
        self.prepare.side_effect = delayed
        window = self.open()
        self.button(window, "核对补转选中片段").invoke()
        self.assertTrue(entered.wait(2))
        close = self.button(window, "关闭")
        self.assertNotEqual(str(close.cget("state")), "disabled")
        close.invoke()
        self.client.open_gap_dialog()
        self.info.assert_called_once()
        self.assertEqual(len(self.windows), 1)
        released.set()
        self.assertTrue(completed.wait(2))
        self.wait_until(lambda: not self.client._gap_review_inflight.is_alive())
        self.root.update()
        self.assertFalse(window.winfo_exists())
        self.confirm.assert_not_called()
        self.apply.assert_not_called()
        self.assertFalse(self.client.active)

    def test_preparation_failure_keeps_dialog_and_original(self):
        self.prepare.side_effect = ValueError("synthetic failure")
        window = self.open()
        button = self.button(window, "核对补转选中片段")
        button.invoke()
        self.wait_until(lambda: self.warning.called)
        self.assertEqual(str(button.cget("state")), "normal")
        self.confirm.assert_not_called()
        self.apply.assert_not_called()
        self.assertFalse(self.client.active)

    def test_normal_gap_uses_unchanged_retry_path(self):
        self.gap.update(kind="failed", reviewable=False, retryable=True)
        window = self.open()
        self.button(window, "补转选中片段").invoke()
        self.wait_until(lambda: self.retry.called)
        self.retry.assert_called_once_with(self.client.directory, self.gap, self.client.events,
                                           api_key=None, bailian_endpoint="", allow_upload=False,
                                           model_name="small.en")
        self.prepare.assert_not_called()
        self.apply.assert_not_called()
        self.assertEqual(self.client.session_kind, "retry")

    def test_preview_only_gap_still_disables_retry(self):
        self.gap["reviewable"] = False
        window = self.open()
        self.assertEqual(str(self.button(window, "补转选中片段").cget("state")), "disabled")
        self.prepare.assert_not_called()


if __name__ == "__main__":
    unittest.main()

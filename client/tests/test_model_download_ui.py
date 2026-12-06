"""Commercial model selection/download UI; never fetch a real model or use a key."""
import gc
import threading
import time
import tempfile
from pathlib import Path
import tkinter as tk
from tkinter import simpledialog, ttk
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app, model_download, api_guide, storage
from lesson_scribe.doubao_asr import DOUBAO_MODEL


def _hidden_dialog(self,parent,title=None):
    tk.Toplevel.__init__(self,parent)
    self.withdraw()
    self.parent=parent
    self.result=None
    pane=ttk.Frame(self)
    pane.pack(fill="both")
    self.body(pane)
    self.buttonbox()


class ModelSelectionTests(unittest.TestCase):
    def make_app(self,name):
        ui=app.App.__new__(app.App)
        ui.model=Mock(); ui.model.get.return_value=name
        ui.mode=Mock(); ui.mode.get.return_value="标准 · 30秒"
        ui.interval=Mock(); ui.interval.get.return_value="30"
        ui.pause=Mock(); ui.pause.get.return_value="1.0"
        # Classroom labels remain the same as the real selector.
        ui.mode.get.return_value=next(label for label,code in app.MODES.items() if code=="standard")
        ui.key_button=Mock(); ui.interval_box=Mock(); ui.pause_box=Mock()
        ui.start_button=Mock(); ui.test_button=Mock(); ui.import_button=Mock()
        ui.model_note=Mock(); ui.status=Mock(); ui.root=Mock()
        ui.active=ui.closing=False; ui.directory=None
        return ui

    def test_optional_model_waits_for_download_then_enables_recording(self):
        ui=self.make_app("distil-large-v3.5")
        with patch.object(app,"local_model_ready",return_value=False):
            ui.sync_model_controls()
            ui.start_button.configure.assert_called_with(state="disabled")
            ui.key_button.configure.assert_called_with(text="下载模型",state="normal")
            self.assertIn("首次需下载",ui.model_note.set.call_args.args[0])
            with patch.object(app.messagebox,"showinfo"):
                self.assertFalse(ui.require_model())
            with patch.object(app,"set_selected_model") as save, \
                 patch.object(ui,"download_selected_model") as download:
                ui.change_model()
                save.assert_called_once_with("distil-large-v3.5")
                download.assert_called_once()
        with patch.object(app,"local_model_ready",return_value=True):
            ui.sync_model_controls()
            ui.start_button.configure.assert_called_with(state="normal")
            ui.key_button.configure.assert_called_with(text="已下载",state="disabled")
            self.assertTrue(ui.require_model())

    def test_doubao_marks_possible_fee_and_uses_only_its_key(self):
        ui=self.make_app(DOUBAO_MODEL)
        ui.sync_model_controls()
        self.assertIn("可能计费",ui.model_note.set.call_args.args[0])
        ui.key_button.configure.assert_called_with(text="豆包密钥",state="normal")
        with patch.object(ui,"doubao_key",return_value="synthetic-key") as key:
            self.assertEqual(ui.cloud_credentials(),("synthetic-key",""))
            ui.configure_cloud()
            self.assertEqual(key.call_args_list[0].kwargs,{})
            self.assertEqual(key.call_args_list[1].kwargs,{"edit":True})

    def test_api_nudge_is_per_provider_dismissible_and_guide_can_reopen(self):
        ui=self.make_app(DOUBAO_MODEL)
        ui.api_guide_banner=Mock(); ui.api_guide_button=Mock(); ui.api_guide_provider=Mock()
        with tempfile.TemporaryDirectory() as directory, patch.object(storage,"SETTINGS",Path(directory)/"settings.json"):
            ui.update_api_guide_banner()
            ui.api_guide_banner.grid.assert_called_once()
            self.assertIn("API 可能需要收费",ui.api_guide_provider.set.call_args.args[0])
            ui.ignore_selected_api_guide()
            self.assertTrue(api_guide.is_dismissed(DOUBAO_MODEL))
            ui.api_guide_banner.grid_remove.assert_called()
            ui.model.get.return_value="gpt-transcribe"
            ui.api_guide_banner.reset_mock()
            ui.update_api_guide_banner()
            ui.api_guide_banner.grid.assert_called_once()
            self.assertFalse(api_guide.is_dismissed("gpt-transcribe"))
            ui.model.get.return_value=DOUBAO_MODEL
            with patch.object(api_guide,"show_guide") as guide:
                ui.open_selected_api_guide()
                guide.assert_called_once_with(ui.root,DOUBAO_MODEL)
            ui.model.get.return_value="small.en"
            ui.update_api_guide_banner()
            ui.api_guide_button.pack_forget.assert_called()


class ModelDownloadDialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk(); self.root.withdraw()
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.addCleanup(self.destroy_root)

    def destroy_root(self):
        for action in self.root.tk.call("after","info"):
            self.root.tk.call("after","cancel",action)
        self.root.destroy()
        gc.collect()  # finalize dialog Tk variables on the owning thread

    def wait(self,condition):
        end=time.monotonic()+4
        while time.monotonic()<end:
            self.root.update()
            if condition():
                return
            time.sleep(.01)
        self.fail("download dialog callback did not complete")

    def test_explicit_click_and_progress_success(self):
        def download(name,progress,cancel,mirror):
            progress(25,100); progress(100,100)
            return "synthetic-path"
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(model_download,"download_model",side_effect=download) as operation:
            dialog=app.ModelDownloadDialog(self.root,"large-v3-turbo")
            operation.assert_not_called()
            dialog.start_download()
            self.wait(lambda:dialog.ready)
            operation.assert_called_once()
            self.assertEqual(operation.call_args.args[0],"large-v3-turbo")
            self.assertFalse(operation.call_args.kwargs["mirror"])
            self.assertTrue(dialog.result)

    def test_cancel_requests_worker_stop_and_does_not_mark_ready(self):
        started=threading.Event()
        def download(name,progress,cancel,mirror):
            started.set()
            if not cancel.wait(3):
                raise AssertionError("no cancellation")
            raise model_download.ModelDownloadCancelled("已取消")
        with patch.object(simpledialog.Dialog,"__init__",_hidden_dialog), \
             patch.object(model_download,"download_model",side_effect=download):
            dialog=app.ModelDownloadDialog(self.root,"distil-large-v3.5")
            dialog.start_download()
            self.assertTrue(started.wait(2))
            dialog.cancel()
            self.wait(lambda:not dialog.busy)
            self.assertFalse(dialog.ready)
            self.assertIn("已取消",dialog.detail.get())
            dialog.cancel()


if __name__=="__main__":
    unittest.main()

"""Startup and modal-close regression tests using disposable classroom records."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import companion, runtime_paths, storage
from lesson_scribe.app import App


class SettingsRecoveryTests(unittest.TestCase):
    def test_concurrent_unrelated_setting_cannot_restore_previous_chat_or_undo_turning_off(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            config = {"mode": "codex", "codex_target": "synthetic-old-chat"}
            path.write_text(json.dumps({"ai_companion": config}), "utf-8")
            selected = threading.Event()
            finish_first = threading.Event()
            start_second = threading.Event()
            publish = storage._write_settings

            def paused_save(snapshot):
                if snapshot.get("recognition_model") == "small.en" and not selected.is_set():
                    selected.set()
                    self.assertTrue(finish_first.wait(5))
                publish(snapshot)

            def turn_off():
                start_second.set()
                companion.save_config({"mode": "off"})

            with patch.object(storage, "SETTINGS", path), patch.object(storage, "_write_settings", paused_save):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(storage.set_selected_model, "small.en")
                    try:
                        self.assertTrue(selected.wait(5))
                        second = pool.submit(turn_off)
                        self.assertTrue(start_second.wait(5))
                        try:
                            second.result(timeout=.15)
                        except FutureTimeout:
                            pass
                    finally:
                        finish_first.set()
                    first.result(timeout=5)
                    second.result(timeout=5)
                self.assertEqual(companion.get_config()["mode"], "off")
                self.assertEqual(storage.get_selected_model(), "small.en")

    def test_sweep_stops_if_captured_root_outlives_readable_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "settings.json"
            with patch.object(storage, "SETTINGS", path), patch.object(runtime_paths, "is_frozen", return_value=True):
                for contents in (None, "{", "[]"):
                    if contents is not None:
                        path.write_text(contents, "utf-8")
                    self.assertEqual(storage.get_save_roots(root), ())

    def test_competing_starts_keep_one_exact_backup_and_recover_safe_defaults(self):
        for original in (b'{"ai_companion":{"mode":"codex"},', b'[]', b'\xff\xfeinvalid'):
            with self.subTest(original=original), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                settings = root / "settings.json"
                settings.write_bytes(original)
                with patch.object(storage, "SETTINGS", settings), \
                        patch.object(runtime_paths, "is_frozen", return_value=True), \
                        patch.object(runtime_paths, "default_session_root", return_value=root / "lessons"):
                    with ThreadPoolExecutor(max_workers=3) as pool:
                        results = list(pool.map(lambda _: storage.initialize_release_settings(), range(3)))
                    backups = [path for path in results if path is not None]
                    self.assertEqual(len(backups), 1)
                    self.assertEqual(backups[0].read_bytes(), original)
                    self.assertEqual(companion.get_config()["mode"], "off")
                    self.assertEqual(storage.get_selected_model(), "")
                    self.assertFalse(storage.delete_audio_after_transcription())
                    self.assertEqual(storage.get_class_audio_retention(), "keep")
                    self.assertEqual(storage.get_save_roots(), ())
                    storage.set_selected_model("small.en")
                    self.assertIsNone(storage.initialize_release_settings())
                    self.assertEqual(storage.get_selected_model(), "small.en")
                    storage.set_class_audio_retention("keep")
                    self.assertEqual(storage.get_save_roots(), ())
                    storage.set_class_audio_retention("7d")
                    self.assertEqual(storage.get_save_roots(), (root / "lessons",))

    def test_unreadable_settings_not_treated_as_corruption(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            settings = folder / "settings.json"
            settings.mkdir()  # I/O failure, not a damaged file
            with patch.object(storage, "SETTINGS", settings), self.assertRaises(OSError):
                storage.initialize_release_settings()
            self.assertTrue(settings.is_dir())
            self.assertEqual(list(folder.glob("*.bak")), [])


class StartupAppTests(unittest.TestCase):
    def session_ui(self, folder):
        ui = Mock(active=False, closing=False, devices=[Mock()], directory=folder / "previous",
                  course_vocab=("", ()), cards=["previous card"])
        ui.device_box.current.return_value = 0
        ui.model.get.return_value = "small.en"
        ui.mode.get.return_value = "标准 · 30秒"
        ui.interval.get.return_value = "30"
        ui.pause.get.return_value = "1"
        ui.device.get.return_value = "test microphone"
        ui.source_key.return_value = "microphone"
        ui.new_session.side_effect = lambda *args, **kw: App.new_session(ui, *args, **kw)
        return ui

    def test_unwritable_session_keeps_previous_class_and_starts_no_workers(self):
        from lesson_scribe import app

        for kind in ("class", "test", "import"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                ui = self.session_ui(folder)
                with patch.object(app, "new_session_directory", side_effect=PermissionError("read-only")), \
                     patch.object(app, "get_course_profiles", return_value=("", {})), \
                     patch.object(app, "delete_audio_after_transcription", return_value=False), \
                     patch.object(app, "get_class_audio_retention", return_value="keep"), \
                     patch.object(app.filedialog, "askopenfilename", return_value=str(folder / "input.wav")), \
                     patch.object(app.messagebox, "showerror") as error, patch.object(app.threading, "Thread") as thread:
                    if kind == "import":
                        app.App.import_file(ui)
                    else:
                        app.App.start(ui, test=kind == "test")
                self.assertEqual(ui.directory, folder / "previous")
                self.assertEqual(ui.cards, ["previous card"])
                ui.companion_worker.new_session.assert_not_called()
                error.assert_called_once()
                thread.assert_not_called()

    def test_import_source_or_audio_lock_failure_does_not_replace_previous_class(self):
        from lesson_scribe import app

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "source.txt").mkdir()
            ui = self.session_ui(folder)
            with patch.object(app, "new_session_directory", return_value=folder), \
                 patch.object(app, "get_course_profiles", return_value=("", {})), \
                 patch.object(app, "get_class_audio_retention", return_value="keep"), \
                 patch.object(app, "delete_audio_after_transcription", return_value=False), \
                 patch.object(app, "try_acquire_audio_lease", return_value=None), \
                 patch.object(app.messagebox, "showerror") as error:
                self.assertIsNone(App.new_session(ui, "import", import_path=folder / "sample.wav"))
                self.assertIsNone(App.new_session(ui, "class"))
            self.assertEqual(error.call_count, 2)
            self.assertEqual(ui.directory, folder / "previous")
            self.assertEqual(ui.cards, ["previous card"])
            ui.companion_worker.new_session.assert_not_called()

    def test_harness_shutdown_dialog_cannot_reenter_and_helper_failure_still_closes_window(self):
        app = App.__new__(App)
        app.root = Mock()
        app.active = False
        app.companion_worker = Mock(pending=0)
        app.harness_connection = Mock(owns_host=True)
        app.harness_connection.close.side_effect = OSError("synthetic disconnected service")

        def during_dialog(*args, **kwargs):
            app.close()
            return False

        with patch("lesson_scribe.app.messagebox.askyesno", side_effect=during_dialog) as ask, \
                patch("lesson_scribe.local_translate.shutdown") as local, self.assertLogs("lesson_scribe.app", "WARNING"):
            app.close()
        ask.assert_called_once()
        app.harness_connection.close.assert_called_once_with(stop_owned=False)
        app.root.destroy.assert_called_once()
        local.assert_called_once()

    def app(self):
        app = App.__new__(App)
        app.status = Mock()
        app.root = Mock()
        app.asr_status = Mock()
        app.progress_text = Mock()
        app.update_card_marks = Mock()
        app.destroy_window = Mock()
        app.stop = Mock()
        app.active = True
        app.closing = False
        app.directory = None
        app.cards, app.lines = [], []
        return app

    def test_close_rechecks_finished_state_after_modal_and_guards_reentry(self):
        for answer, pending in ((True, 0), (True, 2), (False, 0)):
            with self.subTest(answer=answer, pending=pending):
                app = self.app()
                app.companion_worker = Mock(pending=pending)

                def finish(*args, **kwargs):
                    app.close()
                    app.active = False
                    return answer

                with patch("lesson_scribe.app.messagebox.askyesno", side_effect=finish) as ask:
                    app.close()
                ask.assert_called_once()
                app.stop.assert_not_called()
                self.assertEqual(app.closing, answer)
                self.assertEqual(app.destroy_window.called, answer and not pending)
                self.assertFalse(app._close_prompt_open)

    def test_unreadable_latest_class_falls_back_without_applying_partial_state(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for i in (1, 2):
                folder = base / "2026-12-02" / str(i)
                folder.mkdir(parents=True)
                transcript = folder / "transcript.json"
                transcript.write_text(json.dumps({"lines": [{"start": 0, "end": 8, "text": f"Test {i}"}]}), "utf-8")
                os.utime(transcript, (i, i))
            good = folder.parent / "1"
            (good / "session.json").write_text('{"kind":"class"}', "utf-8")
            bad = folder / "cards.json"
            bad.write_text('[{"key":[],"start":0,"end":8,"text":"invalid"}]', "utf-8")
            app = self.app()
            with patch("lesson_scribe.app.get_save_root", return_value=base):
                app.restore_last_session()
                self.assertEqual(app.directory, good)
                self.assertEqual(app.cards[0].text, "Test 1")
                self.assertTrue(app._summary_session_is_class)
                self.assertIn("已跳过 1 份", app.status.set.call_args.args[0])
                app.update_card_marks.assert_called_once()
                (good / "session.json").write_text("[]", "utf-8")
                fresh = self.app()
                fresh.restore_last_session()
                self.assertIsNone(fresh.directory)
                self.assertEqual(fresh.lines, [])
                fresh.update_card_marks.assert_not_called()
                self.assertIn("2 份", fresh.status.set.call_args.args[0])
                self.assertTrue(bad.is_file())

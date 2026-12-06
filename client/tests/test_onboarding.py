"""First-launch and repeat-access behavior with isolated settings."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import app, storage


class OnboardingTests(unittest.TestCase):
    def test_new_install_and_skip_preserve_blank_model_and_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            original = {
                "recognition_model": "",
                "ai_companion": {"mode": "off"},
                "classroom_mode": "fast",
                "onboarding_seen": False,
            }
            path.write_text(json.dumps(original), encoding="utf-8")
            with patch.object(storage, "SETTINGS", path):
                self.assertFalse(storage.get_onboarding_seen())
                self.assertEqual(storage.get_selected_model(), "")
                storage.mark_onboarding_seen()
                self.assertTrue(storage.get_onboarding_seen())
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                                 dict(original, onboarding_seen=True))
                self.assertEqual(storage.get_selected_model(), "")

    def test_existing_model_is_not_interrupted_on_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with patch.object(storage, "SETTINGS", path):
                self.assertFalse(storage.get_onboarding_seen())
                path.write_text('{"recognition_model":"small.en"}', encoding="utf-8")
                self.assertTrue(storage.get_onboarding_seen())
                path.write_text('{"recognition_model":"small.en","onboarding_seen":false}', encoding="utf-8")
                self.assertFalse(storage.get_onboarding_seen())

    def test_recording_preferences_are_per_source_and_keep_system_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with patch.object(storage, "SETTINGS", path):
                self.assertEqual(storage.get_recording_preferences(), ("microphone", {}))
                storage.set_recording_preferences("microphone", device="synthetic headset")
                storage.set_recording_preferences("loopback", device="synthetic speakers")
                self.assertEqual(storage.get_recording_preferences(),
                                 ("loopback", {"microphone": "synthetic headset",
                                               "loopback": "synthetic speakers"}))
                storage.set_recording_preferences("microphone", device="")
                self.assertEqual(storage.get_recording_preferences(),
                                 ("microphone", {"loopback": "synthetic speakers"}))
                self.assertEqual(storage.get_selected_model(), "")

    def test_remembered_missing_device_falls_back_to_current_default(self):
        from lesson_scribe.audio import AudioDevice
        ui = app.App.__new__(app.App)
        ui.source = SimpleNamespace(get=lambda: "麦克风 · 线下课堂")
        ui.device_box = {}
        ui.device = Mock()
        ui.status = Mock()
        devices = [AudioDevice(1, "default microphone", 16000, 1, True),
                   AudioDevice(2, "other microphone", 16000, 1, False)]
        with patch.object(app, "discover_devices", return_value=devices), \
             patch.object(app, "get_recording_preferences", return_value=("microphone", {"microphone": "other microphone"})):
            ui.refresh_devices()
            ui.device.set.assert_called_with("other microphone")
        with patch.object(app, "discover_devices", return_value=devices), \
             patch.object(app, "get_recording_preferences", return_value=("microphone", {"microphone": "unplugged"})):
            ui.refresh_devices()
            ui.device.set.assert_called_with("默认 · default microphone")

    def test_only_first_visible_idle_launch_auto_opens_guide(self):
        ui = app.App.__new__(app.App)
        ui.root = SimpleNamespace(winfo_viewable=Mock(return_value=True))
        ui.active = ui.closing = False
        ui.directory = None
        ui.open_onboarding = Mock()
        with patch.object(app, "get_onboarding_seen", return_value=False):
            ui.maybe_show_onboarding()
            ui.open_onboarding.assert_called_once()
            ui.open_onboarding.reset_mock()
            ui.active = True
            ui.maybe_show_onboarding()
            ui.active = False
            ui.root.winfo_viewable.return_value = False
            ui.maybe_show_onboarding()
            ui.root.winfo_viewable.return_value = True
            ui.directory = Path("synthetic-existing-lesson")
            ui.maybe_show_onboarding()
            ui.open_onboarding.assert_not_called()
        ui.directory = None
        with patch.object(app, "get_onboarding_seen", return_value=True):
            ui.maybe_show_onboarding()
            ui.open_onboarding.assert_not_called()

    def test_finish_marks_seen_without_touching_other_ui(self):
        ui = app.App.__new__(app.App)
        ui._onboarding_window = object()
        with patch.object(app, "mark_onboarding_seen") as mark:
            ui.finish_onboarding()
        mark.assert_called_once_with()
        self.assertIsNone(ui._onboarding_window)

    def test_reopen_is_manual_and_only_one_wizard_exists(self):
        from lesson_scribe import onboarding
        ui = app.App.__new__(app.App)
        ui.active = ui.closing = False
        ui.companion_worker = SimpleNamespace(pending=0)
        ui._onboarding_window = None
        window = Mock()
        window.winfo_exists.return_value = True
        with patch.object(onboarding, "show_onboarding", return_value=window) as show:
            ui.open_onboarding()
            self.assertIs(ui._onboarding_window, window)
            ui.open_onboarding()
            show.assert_called_once_with(ui)
            window.lift.assert_called_once_with()
            ui.active = True
            ui.open_onboarding()
            show.assert_called_once_with(ui)

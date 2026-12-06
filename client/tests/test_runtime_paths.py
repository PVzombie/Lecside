"""Frozen releases must not consume preview credentials or writable assets."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from lesson_scribe import api_key, local_translate, model_download, runtime_paths, storage


class RuntimePathTests(unittest.TestCase):
    def test_frozen_resources_and_buyer_storage_are_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assets = root / "installed" / "_internal"
            assets.mkdir(parents=True)
            personal = root / "documents"
            personal.mkdir()
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(assets), create=True), \
                    patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local"), "LESSONSCRIBE_DATA_DIR": ""}), \
                    patch.object(runtime_paths, "_documents_folder", return_value=personal):
                user = root / "local" / "LessonScribe"
                self.assertEqual(runtime_paths.resource_root(), assets)
                self.assertEqual(runtime_paths.runtime_root(), user)
                self.assertEqual(runtime_paths.default_session_root(), personal / "随堂听写" / "课堂记录")
                self.assertEqual(runtime_paths.cache_root(), user / "models" / "cache")
                self.assertEqual(model_download._optional_root(), user / "models")
                self.assertEqual(api_key._key_path("dummy.dpapi"), user / "dummy.dpapi")
                self.assertEqual(local_translate._profile(), user / "edge-local-translation")

    def test_smoke_override_uses_only_explicit_scratch_and_fresh_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            test = root / "isolated"
            assets = root / "installed"
            settings_template = assets / "release-template"
            settings_template.mkdir(parents=True)
            (settings_template / "settings.json").write_text('{"ai_companion":{"mode":"contest"}}', encoding="utf-8")
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(assets), create=True), \
                    patch.dict(os.environ, {"LESSONSCRIBE_DATA_DIR": str(test)}), \
                    patch.object(storage, "SETTINGS", test / "settings.json"):
                storage.initialize_release_settings()
                self.assertEqual(storage.get_save_root(), test / "sessions")
                settings = json.loads(storage.SETTINGS.read_text(encoding="utf-8"))
                self.assertEqual(settings["recognition_model"], "")
                self.assertEqual(settings["class_audio_retention"], "unset")
                self.assertEqual(settings["ai_companion"], {"mode": "contest", "style": "balanced"})
                self.assertFalse(settings["onboarding_seen"])
                self.assertTrue((test / "sessions").is_dir())
                storage.set_selected_model("small.en")
                storage.initialize_release_settings()
                self.assertEqual(storage.get_selected_model(), "small.en")

    def test_save_location_change_preserves_prior_directory_and_validates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            install = root / "installed"
            install.mkdir()
            protected = install / "_internal"
            protected.mkdir()
            new = root / "new"
            new.mkdir()
            scratch = root / "data"
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(install / "LessonScribe.exe")), \
                    patch.dict(os.environ, {"LESSONSCRIBE_DATA_DIR": str(scratch)}), \
                    patch.object(storage, "SETTINGS", scratch / "settings.json"):
                storage.initialize_release_settings()
                old = storage.new_session_directory()
                original = old / "transcript.txt"
                original.write_text("Keep this file.", encoding="utf-8")
                storage.set_class_audio_retention("24h", save_root=new)
                self.assertEqual(storage.get_save_root(), new)
                self.assertEqual(storage.get_save_roots(), (new, scratch / "sessions"))
                self.assertTrue(original.is_file())
                self.assertTrue(new in storage.new_session_directory().parents)
                with self.assertRaises(ValueError):
                    storage.set_class_audio_retention("7d", save_root=protected)
                with self.assertRaises(ValueError):
                    storage.set_class_audio_retention("7d", save_root=root / "missing")
                self.assertEqual(storage.get_class_audio_retention(), "24h")
                self.assertEqual(storage.get_save_root(), new)

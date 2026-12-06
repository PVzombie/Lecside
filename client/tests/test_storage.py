"""Session numbering checks confined to temporary workspace directories."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lesson_scribe import storage


class SessionStorageTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="storage-test-", dir=str(scratch))
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name) / "recordings"
        self.now = dt.datetime(2026, 11, 6, 12, 30, tzinfo=storage.SHANGHAI)

    def test_existing_highest_number_is_incremented_without_reusing_gaps(self):
        day = self.base / "2026-11-06"
        (day / "001").mkdir(parents=True)
        (day / "003").mkdir()
        (day / "notes").mkdir()
        (day / "999").write_text("An ordinary file is not a session", encoding="utf-8")
        allocated = storage.new_session_directory(base=self.base, now=self.now)
        self.assertEqual(allocated, day / "004")
        self.assertTrue(allocated.is_dir())
        self.assertEqual(storage.new_session_directory(base=self.base, now=self.now), day / "005")

    def test_new_date_starts_at_001(self):
        (self.base / "2026-11-05" / "009").mkdir(parents=True)
        allocated = storage.new_session_directory(base=self.base, now=self.now)
        self.assertEqual(allocated, self.base / "2026-11-06" / "001")
        next_day = self.now + dt.timedelta(days=1)
        self.assertEqual(storage.new_session_directory(base=self.base, now=next_day),
                         self.base / "2026-11-07" / "001")

    def test_concurrent_allocations_are_unique(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            directories = list(pool.map(
                lambda _: storage.new_session_directory(base=self.base, now=self.now), range(18)))
        self.assertEqual(len(set(directories)), 18)
        self.assertEqual({directory.name for directory in directories},
                         {"{:03d}".format(number) for number in range(1, 19)})
        self.assertTrue(all(directory.is_dir() for directory in directories))

    def test_save_root_reads_utf8_bom_settings(self):
        settings = Path(self.temporary.name) / "synthetic-settings.json"
        configured = Path(self.temporary.name) / "课堂录音"
        settings.write_text(json.dumps({"save_directory": str(configured)}, ensure_ascii=False),
                            encoding="utf-8-sig")
        with patch.object(storage, "SETTINGS", settings):
            self.assertEqual(storage.get_save_root(), configured)
        self.assertFalse(configured.exists(), "Reading settings must not create a save directory")

    def test_missing_settings_falls_back_to_local_sessions_without_creating_it(self):
        fake_root = Path(self.temporary.name) / "fake-app"
        with patch.object(storage, "ROOT", fake_root), \
                patch.object(storage, "SETTINGS", fake_root / "missing-settings.json"):
            self.assertEqual(storage.get_save_root(), fake_root / "sessions")
        self.assertFalse(fake_root.exists())

    def test_class_audio_retention_explicit_choices_and_legacy_compatibility(self):
        settings = Path(self.temporary.name) / "synthetic-retention.json"
        with patch.object(storage, "SETTINGS", settings):
            self.assertEqual(storage.get_class_audio_retention(), "keep")
            self.assertIsNone(storage.get_class_audio_retention_choice())
            settings.write_text(json.dumps({"preserve_other_fields": [1]}), encoding="utf-8")
            self.assertEqual(storage.get_class_audio_retention(), "1h")
            self.assertIsNone(storage.get_class_audio_retention_choice())
            for choice, delay in (("keep", None), ("1h", 3600), ("24h", 86400), ("7d", 604800)):
                with self.subTest(choice=choice):
                    self.assertEqual(storage.CLASS_AUDIO_RETENTION_OPTIONS[choice], delay)
                    storage.set_class_audio_retention(choice)
                    self.assertEqual(storage.get_class_audio_retention_choice(), choice)
                    self.assertEqual(storage.get_class_audio_retention(), choice)
                    self.assertEqual(json.loads(settings.read_text(encoding="utf-8")),
                                     {"preserve_other_fields": [1], "class_audio_retention": choice})
            before = settings.read_bytes()
            for choice in (None, False, "unset", "forever", "delete-now", 1):
                with self.subTest(invalid=choice), self.assertRaises(ValueError):
                    storage.set_class_audio_retention(choice)
            self.assertEqual(settings.read_bytes(), before)

    def test_unset_and_invalid_retention_safely_keep_audio_without_rewriting(self):
        settings = Path(self.temporary.name) / "synthetic-retention.json"
        with patch.object(storage, "SETTINGS", settings):
            for value in ("unset", "unknown", True, None, {}, []):
                with self.subTest(value=value):
                    settings.write_text(json.dumps({"class_audio_retention": value}), encoding="utf-8")
                    before = settings.read_bytes()
                    self.assertEqual(storage.get_class_audio_retention(), "keep")
                    self.assertIsNone(storage.get_class_audio_retention_choice())
                    self.assertEqual(settings.read_bytes(), before)
            settings.write_text("not valid JSON", encoding="utf-8")
            self.assertEqual(storage.get_class_audio_retention(), "keep")
            self.assertIsNone(storage.get_class_audio_retention_choice())
            with self.assertRaises(ValueError):
                storage.set_class_audio_retention("1h")
            self.assertEqual(settings.read_text(encoding="utf-8"), "not valid JSON")


if __name__ == "__main__":
    unittest.main()

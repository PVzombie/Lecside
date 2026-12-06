"""Provider-specific, offline onboarding and persistence tests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from lesson_scribe import api_guide, storage


class APIGuideTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = Path(self.directory.name) / "settings.json"
        patcher = patch.object(storage, "SETTINGS", self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    def save(self, data):
        self.settings.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def read(self):
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def test_dismissal_is_independent_persistent_and_idempotent(self):
        original = {"save_directory": "D:/Documents/课堂", "preferred_model": "small.en",
                    "secret_placeholder": "encrypted-test-value", "companion": {"style": "standard"}}
        self.save(original)
        self.assertFalse(api_guide.is_dismissed("gpt-transcribe"))
        self.assertTrue(api_guide.dismiss("gpt-transcribe"))
        self.assertTrue(api_guide.is_dismissed("gpt-transcribe"))
        self.assertFalse(api_guide.is_dismissed("doubao-asr-2.0"))
        self.assertTrue(api_guide.dismiss("doubao-asr-2.0"))
        self.assertTrue(api_guide.dismiss("gpt-transcribe"))
        self.assertEqual(self.read(), {**original, api_guide.DISMISSED_FIELD:
                                      ["gpt-transcribe", "doubao-asr-2.0"]})

    def test_missing_settings_can_be_initialized(self):
        self.assertFalse(self.settings.exists())
        self.assertFalse(api_guide.is_dismissed("api_translation"))
        self.assertFalse(self.settings.exists())
        self.assertTrue(api_guide.dismiss("api_translation"))
        self.assertEqual(self.read(), {api_guide.DISMISSED_FIELD: ["api_translation"],
                                       "class_audio_retention": "unset"})

    def test_stale_and_malformed_dismissals_are_ignored(self):
        old = ["gpt-transcribe", "small.en", "gpt-transcribe", {}, 23, "removed-model"]
        self.save({api_guide.DISMISSED_FIELD: old, "other": 42})
        self.assertTrue(api_guide.is_dismissed("gpt-transcribe"))
        self.assertFalse(api_guide.is_dismissed("small.en"))
        self.assertTrue(api_guide.dismiss("api_translation"))
        self.assertEqual(self.read(), {api_guide.DISMISSED_FIELD: ["gpt-transcribe", "api_translation"],
                                      "other": 42})
        self.save({api_guide.DISMISSED_FIELD: "gpt-transcribe"})
        self.assertFalse(api_guide.is_dismissed("gpt-transcribe"))
        self.assertTrue(api_guide.dismiss("gpt-transcribe"))
        self.assertEqual(self.read()[api_guide.DISMISSED_FIELD], ["gpt-transcribe"])

    def test_invalid_settings_and_write_failures_do_not_overwrite(self):
        for raw in ('{broken', '[]', 'null'):
            self.settings.write_text(raw, encoding="utf-8")
            self.assertFalse(api_guide.is_dismissed("gpt-transcribe"))
            self.assertFalse(api_guide.dismiss("gpt-transcribe"))
            self.assertEqual(self.settings.read_text(encoding="utf-8"), raw)
        self.save({"keep": 1})
        with patch.object(storage, "_write_settings", side_effect=OSError("write failed")):
            self.assertFalse(api_guide.dismiss("gpt-transcribe"))
        self.assertEqual(self.read(), {"keep": 1})

    def test_unknown_or_local_models_never_modify_settings_or_open_ui(self):
        for key in ("small.en", "large-v3", "qwen-mt-flash", "", None, [], {}):
            self.assertFalse(api_guide.has_guide(key))
            self.assertFalse(api_guide.dismiss(key))
            self.assertFalse(api_guide.is_dismissed(key))
            with patch.object(api_guide, "_GuideDialog") as dialog:
                self.assertFalse(api_guide.show_guide(Mock(), key))
                dialog.assert_not_called()
        self.assertFalse(self.settings.exists())

    def test_content_covers_only_current_cloud_models_and_official_domains(self):
        self.assertEqual(set(api_guide.GUIDES), {"gpt-transcribe", "qwen-audio-3.1-asr-flash",
                                               "doubao-asr-2.0", "api_translation"})
        self.assertIn("API（各平台提供的云端接口）可能需要收费", api_guide.COST_NOTICE)
        self.assertIn("有效期", api_guide.COST_NOTICE)
        self.assertIn("密钥", api_guide.SECRET_NOTICE)
        official_domains = {"platform.openai.com", "developers.openai.com", "bailian.console.aliyun.com",
                            "help.aliyun.com", "console.volcengine.com", "docs.volcengine.com",
                            "platform.deepseek.com", "api-docs.deepseek.com"}
        for key, guide in api_guide.GUIDES.items():
            self.assertTrue(api_guide.has_guide(key))
            text = " ".join(guide["steps"])
            self.assertIn("密钥", text)
            self.assertIn("转写", guide["data_notice"])
            self.assertIn("试录 10 秒" if key != "api_translation" else "测试翻译", text)
            for label, url in guide["links"]:
                parsed = urlsplit(url)
                self.assertTrue(label)
                self.assertEqual(parsed.scheme, "https")
                self.assertIn(parsed.hostname, official_domains)
                self.assertIsNone(parsed.username)
        self.assertIn("豆包网页版", " ".join(api_guide.GUIDES["doubao-asr-2.0"]["steps"]))

    def test_viewing_guide_marks_it_handled_and_restores_parent_grab(self):
        parent = Mock()
        previous = parent.grab_current.return_value
        previous.winfo_exists.return_value = 1
        with patch.object(api_guide, "_GuideDialog") as dialog, \
                patch.object(api_guide.webbrowser, "open_new_tab") as browser:
            self.assertTrue(api_guide.show_guide(parent, "api_translation"))
            dialog.assert_called_once_with(parent, api_guide.GUIDES["api_translation"])
            previous.grab_set.assert_called_once()
            browser.assert_not_called()
        self.assertTrue(api_guide.is_dismissed("api_translation"))
        with patch.object(api_guide, "_GuideDialog") as dialog:
            self.assertTrue(api_guide.show_guide(parent, "api_translation"))
            dialog.assert_called_once()

    def test_only_explicit_allowed_links_can_open_browser(self):
        guide_dialog = Mock()
        guide_dialog.guide = api_guide.GUIDES["gpt-transcribe"]
        approved = guide_dialog.guide["links"][0][1]
        with patch.object(api_guide.webbrowser, "open_new_tab", return_value=True) as browser:
            api_guide._GuideDialog.open_link(guide_dialog, "https://example.invalid/")
            browser.assert_not_called()
            api_guide._GuideDialog.open_link(guide_dialog, approved)
            browser.assert_called_once_with(approved)


if __name__ == "__main__":
    unittest.main()

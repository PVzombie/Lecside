"""Onboarding behavior without real recording, downloading, or cloud calls."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe.onboarding import Onboarding, STEPS, initial_retention_choice, trial_result, show_onboarding
from lesson_scribe.retention_dialog import AudioRetentionDialog


def result_app(session="test", directory="new-trial", words=(), warning="", gap="", halted=""):
    return SimpleNamespace(directory=directory, session_kind=session,
                           lines=[SimpleNamespace(text=word) for word in words],
                           asr_halted_reason=halted, asr_gap_summary=gap,
                           session_warnings=[warning] if warning else [])


class OnboardingTests(unittest.TestCase):
    def test_trial_result_must_be_new_trial_and_not_old_class(self):
        for app, directory in ((result_app(words=["Old text"]), "old-trial"),
                               (result_app(session="class", words=["Old class"]), "new-trial"),
                               (result_app(words=["Old test"]), None)):
            self.assertEqual(trial_result(app, directory), ("尚未试录。", ""))

    def test_trial_success_and_failures_are_separate(self):
        app = result_app(words=["Hello, everyone.", "  "])
        detail, transcript = trial_result(app, "new-trial")
        self.assertIn("试录成功", detail)
        self.assertEqual(transcript, "Hello, everyone.")
        self.assertIn("没有识别到英文", trial_result(result_app(words=[" "]), "new-trial")[0])
        detail, transcript = trial_result(result_app(halted="余额不足"), "new-trial")
        self.assertIn("未成功", detail)
        self.assertIn("余额不足", detail)
        self.assertEqual(transcript, "")

    def test_trial_with_words_and_warnings_is_not_successful_only(self):
        for issue in (dict(warning="录音设备断开"), dict(gap="待补转"), dict(halted="服务暂停")):
            detail, transcript = trial_result(result_app(words=["Hello"], **issue), "new-trial")
            self.assertIn("有异常", detail)
            self.assertNotIn("试录成功", detail)
            self.assertEqual(transcript, "Hello")

    def test_opening_never_changes_existing_settings_or_records(self):
        app = Mock(active=False, closing=False, _onboarding_window=None)
        with patch("lesson_scribe.onboarding.Onboarding") as constructor:
            window = show_onboarding(app)
            constructor.assert_called_once_with(app)
            self.assertIs(app._onboarding_window, window)
            app.model.set.assert_not_called()
            app.start.assert_not_called()
            app.edit_companion.assert_not_called()
            app.finish_onboarding.assert_not_called()
        recording = Mock(active=True, closing=False, _onboarding_window=None)
        with patch("lesson_scribe.onboarding.Onboarding") as constructor:
            self.assertIsNone(show_onboarding(recording))
            constructor.assert_not_called()

    def test_existing_window_is_raised_without_recreating(self):
        window = Mock()
        window.winfo_exists.return_value = True
        app = Mock(active=False, closing=False, _onboarding_window=window)
        with patch("lesson_scribe.onboarding.Onboarding") as constructor:
            self.assertIs(show_onboarding(app), window)
            constructor.assert_not_called()
            window.lift.assert_called_once()

    def test_next_requires_model_selection_and_disables_during_capture(self):
        wizard = Mock()
        wizard.step = 1
        wizard._available.return_value = True
        wizard.app.model.get.return_value = ""
        Onboarding.go_next(wizard)
        self.assertEqual(wizard.step, 1)
        wizard.render.assert_not_called()
        wizard.app.model.get.return_value = "small.en"
        Onboarding.go_next(wizard)
        self.assertEqual(wizard.step, 2)
        wizard.render.assert_called_once()
        wizard._available.return_value = False
        Onboarding.go_next(wizard)
        self.assertEqual(wizard.step, 2)

    def test_new_user_recommendation_is_only_a_proposed_choice(self):
        with patch("lesson_scribe.onboarding.get_class_audio_retention_choice", return_value=None), \
                patch("lesson_scribe.onboarding.get_onboarding_seen", return_value=False), \
                patch("lesson_scribe.onboarding.get_class_audio_retention", return_value="keep") as effective:
            self.assertEqual(initial_retention_choice(), "24h")
            effective.assert_not_called()

    def test_returning_user_sees_their_current_retention_choice(self):
        with patch("lesson_scribe.onboarding.get_class_audio_retention_choice", return_value="7d"):
            self.assertEqual(initial_retention_choice(), "7d")
        with patch("lesson_scribe.onboarding.get_class_audio_retention_choice", return_value=None), \
                patch("lesson_scribe.onboarding.get_onboarding_seen", return_value=True), \
                patch("lesson_scribe.onboarding.get_class_audio_retention", return_value="1h"):
            self.assertEqual(initial_retention_choice(), "1h")

    def test_retention_is_saved_only_after_explicit_finish(self):
        wizard = Mock(step=len(STEPS) - 1)
        wizard._available.return_value = True
        wizard.retention_choice.get.return_value = "24h"
        wizard.app.save_audio_retention.return_value = False
        Onboarding.go_next(wizard)
        wizard.app.save_audio_retention.assert_called_once_with("24h")
        wizard.finish.assert_not_called()
        wizard.app.save_audio_retention.return_value = True
        Onboarding.go_next(wizard)
        wizard.finish.assert_called_once()

    def test_skipping_retention_does_not_save_pending_selection(self):
        wizard = Mock(step=len(STEPS) - 1, _closed=False, _tick_id=None, _previous_grab=None)
        wizard._available.return_value = True
        wizard.retention_choice.get.return_value = "24h"
        Onboarding.finish(wizard)
        wizard.app.save_audio_retention.assert_not_called()
        wizard.app.finish_onboarding.assert_called_once()

    def test_settings_dialog_returns_only_valid_choice(self):
        dialog = Mock(result=None)
        dialog.selected.get.return_value = "7d"
        self.assertTrue(AudioRetentionDialog.validate(dialog))
        AudioRetentionDialog.apply(dialog)
        self.assertEqual(dialog.result, "7d")
        dialog.selected.get.return_value = "invalid"
        self.assertFalse(AudioRetentionDialog.validate(dialog))

    def test_finish_only_once_and_does_not_close_capture(self):
        wizard = Mock(_closed=False, _tick_id=None, _previous_grab=None)
        wizard._available.return_value = False
        Onboarding.finish(wizard)
        wizard.app.finish_onboarding.assert_not_called()
        wizard.destroy.assert_not_called()
        wizard._available.return_value = True
        Onboarding.finish(wizard)
        Onboarding.finish(wizard)
        wizard.app.finish_onboarding.assert_called_once()
        wizard.destroy.assert_called_once()

    def test_cloud_trial_must_confirm_fees_first(self):
        wizard = Mock()
        wizard._available.return_value = True
        wizard.app.model.get.return_value = "gpt-transcribe"
        with patch("lesson_scribe.onboarding.messagebox.askyesno", return_value=False) as confirm:
            Onboarding.start_trial(wizard)
            confirm.assert_called_once()
            wizard.call_nested.assert_not_called()
            wizard.app.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()

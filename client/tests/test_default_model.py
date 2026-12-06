"""Default model resolution without downloads or audio access."""
import inspect
import json
from pathlib import Path
import queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import engine


class DefaultModelTests(unittest.TestCase):
    def test_recording_and_import_use_same_better_default(self):
        self.assertEqual(engine.DEFAULT_MODEL, "small.en")
        for function, parameter in ((engine.load_model, "name"),
                                    (engine.transcription_worker, "model_name"),
                                    (engine.import_audio, "model_name")):
            self.assertEqual(inspect.signature(function).parameters[parameter].default, "small.en")

    def test_desktop_first_run_blank_and_remembers_only_explicit_selection(self):
        from lesson_scribe import storage
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / "settings.json"
            with patch.object(storage, "SETTINGS", settings):
                self.assertEqual(storage.get_selected_model(), "")
                settings.write_text('{"default_model": "gpt-transcribe", "classroom_mode": "fast"}', encoding="utf-8")
                self.assertEqual(storage.get_selected_model(), "")
                for model in engine.RECOGNITION_MODELS:
                    storage.set_selected_model(model)
                    self.assertEqual(storage.get_selected_model(), model)
                    self.assertEqual(storage.get_classroom_mode(), "fast")
                with self.assertRaises(ValueError):
                    storage.set_selected_model("unknown")
                settings.write_text('{"recognition_model": "unknown"}', encoding="utf-8")
                self.assertEqual(storage.get_selected_model(), "")

    def test_default_loader_prefers_prepared_local_model(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        with tempfile.TemporaryDirectory(prefix="default-model-", dir=str(scratch)) as directory:
            root = Path(directory)
            model = root / "models" / "small.en"
            model.mkdir(parents=True)
            for filename in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
                (model / filename).write_bytes(b"synthetic marker")
            constructor = Mock(return_value=object())
            module = SimpleNamespace(WhisperModel=constructor)
            with patch.object(engine, "ROOT", root), patch.dict(sys.modules, {"faster_whisper": module}):
                engine.load_model()
            self.assertEqual(constructor.call_args.args[0], str(model))
            self.assertEqual(constructor.call_args.kwargs["compute_type"], "int8")
            self.assertTrue(constructor.call_args.kwargs["local_files_only"])

    def test_missing_bundled_model_does_not_attempt_a_download(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(engine, "ROOT", Path(directory)):
            with self.assertRaises(FileNotFoundError):
                engine.load_model()
            with self.assertRaises(ValueError):
                engine.load_model("unsupported-model")

    def test_optional_models_use_user_model_path_without_auto_download(self):
        candidates = ("distil-large-v3.5", "large-v3-turbo")
        constructor = Mock(return_value=object())
        module = SimpleNamespace(WhisperModel=constructor)
        with tempfile.TemporaryDirectory() as directory:
            for name in candidates:
                with self.subTest(model=name):
                    self.assertIn(name, engine.LOCAL_MODELS)
                    installed = Path(directory) / "optional" / name
                    with patch.object(engine.model_download, "model_ready", return_value=True) as ready, \
                            patch.object(engine.model_download, "model_path", return_value=installed), \
                            patch.object(engine.model_download, "download_model") as download, \
                            patch.dict(sys.modules, {"faster_whisper": module}):
                        self.assertTrue(engine.local_model_ready(name))
                        engine.load_model(name)
                    ready.assert_called_with(name)
                    constructor.assert_called_with(str(installed), device="cpu", compute_type="int8",
                        cpu_threads=constructor.call_args.kwargs["cpu_threads"],
                        download_root=str(engine.ROOT / "models" / "cache"),
                        local_files_only=True)
                    download.assert_not_called()

    def test_incomplete_optional_models_fail_with_download_instruction(self):
        constructor = Mock(return_value=object())
        module = SimpleNamespace(WhisperModel=constructor)
        with patch.object(engine.model_download, "model_ready", return_value=False), \
                patch.object(engine.model_download, "download_model") as download, \
                patch.dict(sys.modules, {"faster_whisper": module}):
            self.assertFalse(engine.local_model_ready("large-v3-turbo"))
            with self.assertRaisesRegex(engine.ModelNotReadyError, "尚未下载完成"):
                engine.load_model("large-v3-turbo")
        download.assert_not_called()
        constructor.assert_not_called()

    def test_recording_uninstalled_optional_model_preserves_audio_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "chunk.wav"
            audio.write_bytes(b"synthetic recording")
            jobs, events = queue.Queue(), queue.Queue()
            jobs.put(SimpleNamespace(path=audio, start=0, commit_start=0, end=30))
            jobs.put(None)
            with patch.object(engine.model_download, "model_ready", return_value=False), \
                    patch.object(engine.model_download, "download_model") as download, \
                    patch.object(engine, "recognize") as recognize, \
                    patch.object(engine, "cleanup_session_audio") as cleanup:
                engine.transcription_worker(jobs, events, root, model_name="distil-large-v3.5",
                                            delete_audio_after_transcription=True, interval_seconds=30)
            download.assert_not_called()
            recognize.assert_not_called()
            cleanup.assert_not_called()
            self.assertEqual(audio.read_bytes(), b"synthetic recording")
            self.assertEqual(jobs.unfinished_tasks, 0)
            self.assertTrue(any(kind == "asr_halted" and "下载" in message
                                for kind, message in events.queue))
            ranges = json.loads((root / "transcription_gaps.json").read_text(encoding="utf-8"))["ranges"]
            self.assertEqual([(item["start"], item["end"], item["kind"]) for item in ranges],
                             [(0, 30, "halted")])


if __name__ == "__main__":
    unittest.main()

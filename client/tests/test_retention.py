"""Retention checks use synthetic files in workspace temporary directories."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lesson_scribe.retention import cleanup_session_audio
from lesson_scribe import retention


class AudioRetentionTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="retention-test-", dir=str(scratch))
        self.addCleanup(self.temporary.cleanup)
        self.session = Path(self.temporary.name) / "001"
        self.session.mkdir()
        (self.session / "audio").mkdir()
        self.recording = self.session / "recording.wav"
        self.chunk = self.session / "audio" / "chunk_0001.wav"
        self.recording.write_bytes(b"synthetic complete recording")
        self.chunk.write_bytes(b"synthetic chunk")
        self.write_metadata()
        (self.session / "transcript.txt").write_text("Hello classroom.\n", encoding="utf-8")
        (self.session / "transcript.json").write_text(json.dumps({
            "lines": [{"start": 0, "end": 1, "text": "Hello classroom."}]
        }), encoding="utf-8")

    def write_metadata(self, **overrides):
        metadata = {"kind": "class", "delete_audio_after_transcription": True}
        metadata.update(overrides)
        (self.session / "session.json").write_text(json.dumps(metadata), encoding="utf-8")

    def test_success_deletes_owned_audio_but_keeps_saved_text_and_metadata(self):
        self.assertEqual(cleanup_session_audio(self.session), 2)
        self.assertFalse(self.recording.exists())
        self.assertFalse((self.session / "audio").exists())
        self.assertEqual((self.session / "transcript.txt").read_text(encoding="utf-8"), "Hello classroom.\n")
        self.assertTrue((self.session / "transcript.json").exists())
        self.assertTrue((self.session / "session.json").exists())

    def test_missing_or_false_authorization_preserves_all_audio(self):
        self.write_metadata(delete_audio_after_transcription=False)
        with self.assertRaises(ValueError):
            cleanup_session_audio(self.session)
        (self.session / "session.json").unlink()
        with self.assertRaises(OSError):
            cleanup_session_audio(self.session)
        self.assertTrue(self.recording.exists())
        self.assertTrue(self.chunk.exists())

    def test_empty_or_mismatched_transcripts_preserve_audio(self):
        (self.session / "transcript.txt").write_text("", encoding="utf-8")
        with self.assertRaises(ValueError):
            cleanup_session_audio(self.session)
        (self.session / "transcript.txt").write_text("A different result.", encoding="utf-8")
        with self.assertRaises(ValueError):
            cleanup_session_audio(self.session)
        self.assertTrue(self.recording.exists())
        self.assertTrue(self.chunk.exists())

    def test_import_session_is_never_cleaned(self):
        self.write_metadata(kind="import")
        with self.assertRaises(ValueError):
            cleanup_session_audio(self.session)
        self.assertTrue(self.recording.exists())
        self.assertTrue(self.chunk.exists())

    def test_unknown_audio_files_and_subdirectories_remain(self):
        notes = self.session / "audio" / "notes.txt"
        notes.write_text("keep", encoding="utf-8")
        other_wav = self.session / "audio" / "chunk_final.wav"
        other_wav.write_bytes(b"not an owned numeric chunk")
        (self.session / "audio" / "subdirectory").mkdir()
        self.assertEqual(cleanup_session_audio(self.session), 2)
        self.assertTrue(notes.exists())
        self.assertTrue(other_wav.exists())
        self.assertTrue((self.session / "audio" / "subdirectory").exists())

    def test_all_candidates_are_checked_before_any_delete(self):
        unsafe = self.session / "audio" / "chunk_0002.wav"
        unsafe.write_bytes(b"synthetic reparse target")
        original = retention._is_reparse
        with patch.object(retention, "_is_reparse", side_effect=lambda path, attributes:
                          path == unsafe or original(path, attributes)):
            with self.assertRaises(ValueError):
                cleanup_session_audio(self.session)
        self.assertTrue(self.recording.exists())
        self.assertTrue(self.chunk.exists())

    def test_audio_directory_reparse_is_rejected_without_following_it(self):
        original = retention._is_reparse
        with patch.object(retention, "_is_reparse", side_effect=lambda path, attributes:
                          path == self.session / "audio" or original(path, attributes)):
            with self.assertRaises(ValueError):
                cleanup_session_audio(self.session)
        self.assertTrue(self.recording.exists())
        self.assertTrue(self.chunk.exists())

    def test_locked_chunk_failure_keeps_continuous_recording(self):
        original = Path.unlink
        def locked(path, *args, **kwargs):
            if path == self.chunk:
                raise PermissionError("synthetic file lock")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", locked):
            with self.assertRaises(PermissionError):
                cleanup_session_audio(self.session)
        self.assertTrue(self.recording.exists())
        self.assertTrue(self.chunk.exists())


if __name__ == "__main__":
    unittest.main()

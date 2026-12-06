"""Synthetic WAV checks for explicit subtitle-card playback (no ASR/cloud)."""
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

from lesson_scribe import gap_retry, retention


RATE = 1000


def make_wav(path, duration=4):
    samples = tuple(range(RATE * duration))
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        out.writeframes(struct.pack("<" + "h" * len(samples), *samples))
    return samples


def read_wav(path):
    with wave.open(str(path), "rb") as audio:
        frames = audio.getnframes()
        return (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(),
                struct.unpack("<" + "h" * frames, audio.readframes(frames)))


class CardAudioPreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.session = self.root / "2026-12-03" / "001"
        self.session.mkdir(parents=True)
        self.recording = self.session / "recording.wav"
        self.samples = make_wav(self.recording)
        self.recording_before = self.recording.read_bytes()
        self.recording_mtime = self.recording.stat().st_mtime_ns
        self.write_metadata()
        (self.session / "transcript.txt").write_text("Original English remains.\n", encoding="utf-8")
        (self.session / "transcript.json").write_text('{"lines": []}', encoding="utf-8")
        (self.session / "cards.json").write_text('[{"key":1,"text":"Original English remains."}]', encoding="utf-8")

    def write_metadata(self, **values):
        metadata = {"kind": "class", "chunk_seconds": 30, **values}
        path = self.session / "session.json"
        path.write_text(json.dumps(metadata), encoding="utf-8")

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.session.iterdir() if p.is_file()}

    def test_exact_fractional_card_window_without_changing_original_or_transcript(self):
        before = self.snapshot()
        # No model call or cloud transmission is expected while reviewing a card.
        with patch.object(gap_retry.engine, "recognize") as recognize, \
                patch.object(gap_retry.engine, "transcribe_file") as transcribe, \
                patch.object(gap_retry.engine, "transcribe_doubao_wav") as doubao:
            path = gap_retry.preview_card_audio(self.session, 0.375, 2.625)
        self.assertEqual(path.parent, (self.session / "gap_previews").resolve())
        self.assertEqual(read_wav(path), (1, 2, RATE, self.samples[375:2625]))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.recording.stat().st_mtime_ns, self.recording_mtime)
        recognize.assert_not_called()
        transcribe.assert_not_called()
        doubao.assert_not_called()

    def test_card_ending_after_recording_clamps_to_available_samples(self):
        path = gap_retry.preview_card_audio(self.session, 3.7, 30.0)
        self.assertEqual(read_wav(path), (1, 2, RATE, self.samples[3700:]))
        self.assertEqual(self.recording.read_bytes(), self.recording_before)

    def test_imported_wav_stays_outside_session_and_unchanged(self):
        imported = self.root / "original-lecture.wav"
        self.recording.replace(imported)
        self.write_metadata(kind="import")
        (self.session / "source.txt").write_text(str(imported), encoding="utf-8")
        before = self.snapshot()
        path = gap_retry.preview_card_audio(self.session, 1, 1.3)
        self.assertEqual(read_wav(path), (1, 2, RATE, self.samples[1000:1300]))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(imported.read_bytes(), self.recording_before)
        self.assertFalse(self.recording.exists())

    def test_unsaved_or_missing_original_cannot_generate_preview(self):
        self.recording.unlink()
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "原始录音已清理或不可用"):
            gap_retry.preview_card_audio(self.session, 1, 2)
        self.assertFalse((self.session / "gap_previews").exists())
        self.assertEqual(self.snapshot(), before)

    def test_invalid_or_unavailable_time_ranges_are_refused(self):
        before = self.snapshot()
        for start, end in ((-0.1, 1), (1, -1), (1, 1), (2, 1), (0, 301),
                           (True, 3), (1, False), (float("nan"), 1), (1, float("inf")),
                           (None, 1), (1, "invalid"), (4, 5), (5, 9)):
            with self.subTest(start=start, end=end), self.assertRaises((TypeError, ValueError)):
                gap_retry.preview_card_audio(self.session, start, end)
        self.assertFalse((self.session / "gap_previews").exists())
        self.assertEqual(self.snapshot(), before)

    def test_managed_preview_is_expired_together_with_original_and_never_reused(self):
        self.write_metadata(audio_expiry_policy=retention.new_class_audio_policy())
        with retention.audio_operation_lease(self.session):
            manifest = retention.complete_class_audio(self.session, ["recording.wav"], 4, now=1000)
        self.assertEqual(manifest["expires_at_unix"], 4600)
        text_before = (self.session / "transcript.txt").read_bytes()
        path = gap_retry.preview_card_audio(self.session, 1.2, 1.7)
        manifest = retention.class_audio_expiry(self.session)
        self.assertEqual(manifest["expires_at_unix"], 4600)
        self.assertIn("gap_previews/" + path.name, [item["path"] for item in manifest["files"]])
        self.assertEqual(self.recording.read_bytes(), self.recording_before)
        self.assertEqual(read_wav(path), (1, 2, RATE, self.samples[1200:1700]))
        self.assertEqual(retention.sweep_expired_audio(self.root, now=4600), [self.session.resolve()])
        self.assertFalse(path.exists())
        self.assertFalse(self.recording.exists())
        self.assertEqual(retention.class_audio_expiry(self.session)["status"], "deleted")
        # Even if another file is subsequently present at a source location, an
        # expired classroom session must not silently start reading it again.
        unrelated = self.root / "later-original.wav"
        make_wav(unrelated)
        (self.session / "source.txt").write_text(str(unrelated), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "原始录音已清理或不可用"):
            gap_retry.preview_card_audio(self.session, 1.2, 1.7)
        self.assertEqual(unrelated.read_bytes(), self.recording_before)
        self.assertFalse(path.exists())
        self.assertEqual((self.session / "transcript.txt").read_bytes(), text_before)


if __name__ == "__main__":
    unittest.main()

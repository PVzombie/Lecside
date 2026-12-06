"""Delayed class cleanup and explicit retention. All recordings are synthetic."""
import json
from pathlib import Path
import queue
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

from lesson_scribe import engine, gap_retry, retention
from lesson_scribe.app import App
from lesson_scribe.transcript import TranscriptLine


def make_wav(path, seconds=6):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
        audio.writeframes(struct.pack("<h", 50) * 1000 * seconds)


class AudioExpiryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.day = self.root / "2026-11-27"
        self.day.mkdir()

    def create(self, number="001", *, managed=True, kind="class", delay=3600,
               require_confirmation=False):
        folder = self.day / number
        folder.mkdir()
        metadata = {"kind": kind, "model": engine.CLOUD_MODEL, "chunk_seconds": 2,
                    "pause_seconds": 1, "delete_audio_after_transcription": False}
        if managed:
            metadata["audio_expiry_policy"] = retention.new_class_audio_policy(
                delay, require_confirmation=require_confirmation)
        (folder / "session.json").write_text(json.dumps(metadata), encoding="utf-8")
        (folder / "audio").mkdir()
        make_wav(folder / "recording.wav")
        make_wav(folder / "audio" / "chunk_0001.wav", 2)
        make_wav(folder / "audio" / "chunk_9999.wav", 2)  # not created/registered
        (folder / "notes.txt").write_text("preserve notes", encoding="utf-8")
        out = engine.SessionTranscript(folder, interval_seconds=2, cloud=True)
        out.cloud_lines = [TranscriptLine(0, 2, "Existing.")]
        out.save()
        (folder / "transcription_gaps.json").write_text(json.dumps({"ranges": [
            {"start": 2, "end": None, "kind": "halted", "detail": "test"}
        ]}), encoding="utf-8")
        return folder

    def complete(self, folder, *, ended=1000, hold=False):
        lease = retention.try_acquire_audio_lease(folder)
        self.assertIsNotNone(lease)
        self.addCleanup(lease.release)
        manifest = retention.complete_class_audio(folder,
                          ["recording.wav", "audio/chunk_0001.wav"], 6, now=ended)
        if not hold:
            lease.release()
        return manifest, lease

    def test_time_boundary_uses_persisted_capture_end_and_exact_allowlist(self):
        folder = self.create()
        manifest, _ = self.complete(folder)
        self.assertEqual(manifest["expires_at_unix"], 4600)
        metadata = json.loads((folder / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["completed_at"], manifest["completed_at"])
        self.assertEqual(metadata["audio_expires_at"], manifest["expires_at"])
        self.assertEqual(retention.sweep_expired_audio(self.root, now=4599.999), [])
        self.assertTrue((folder / "recording.wav").exists())
        transcript_before = (folder / "transcript.json").read_bytes()
        gaps_before = (folder / "transcription_gaps.json").read_bytes()
        self.assertEqual(retention.sweep_expired_audio(self.root, now=4600), [folder.resolve()])
        self.assertFalse((folder / "recording.wav").exists())
        self.assertFalse((folder / "audio/chunk_0001.wav").exists())
        self.assertTrue((folder / "audio/chunk_9999.wav").exists())
        self.assertEqual((folder / "transcript.json").read_bytes(), transcript_before)
        self.assertEqual((folder / "transcription_gaps.json").read_bytes(), gaps_before)
        self.assertTrue((folder / "notes.txt").exists())
        self.assertEqual(retention.class_audio_expiry(folder)["status"], "deleted")
        self.assertEqual(retention.sweep_expired_audio(self.root, now=9000), [])

    def test_old_and_imported_sessions_are_never_managed(self):
        old = self.create("001", managed=False)
        imported = self.create("002", kind="import")
        new = self.create("003")
        never_completed = self.create("004")
        self.complete(new)
        self.assertEqual(retention.sweep_expired_audio(self.root, now=5000), [new.resolve()])
        for path in (old, imported, never_completed):
            self.assertTrue((path / "recording.wav").exists())
            self.assertFalse((path / "audio_expiry.json").exists())

    def test_live_capture_or_recognition_lease_delays_due_cleanup(self):
        folder = self.create()
        _, lease = self.complete(folder, hold=True)
        self.assertEqual(retention.sweep_expired_audio(self.root, now=5000), [])
        self.assertTrue((folder / "recording.wav").exists())
        lease.release()
        self.assertEqual(retention.sweep_expired_audio(self.root, now=5001), [folder.resolve()])

    def test_lock_is_visible_to_another_process(self):
        folder = self.create()
        _, lease = self.complete(folder, hold=True)
        result = subprocess.run([sys.executable, "-B", "-c",
            "import sys; from lesson_scribe.retention import try_acquire_audio_lease as a; x=a(sys.argv[1]); print(bool(x)); x and x.release()",
            str(folder)], capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(result.stdout.strip(), "False")
        lease.release()

    def test_reopening_app_catches_up_without_any_previous_timer_state(self):
        folder = self.create()
        self.complete(folder, ended=1000)
        # This is a fresh App object, with no recorder, timers or session memory.
        client = App.__new__(App)
        client.events = queue.Queue()
        client.closing = False
        client._expiry_sweep_busy = False
        client.root = MagicMock()
        class InlineBackground:
            def __init__(self, target, **ignored):
                self.target = target
            def start(self):
                self.target()
        with patch("lesson_scribe.app.get_save_root", return_value=self.root), \
             patch("lesson_scribe.app.threading.Thread", InlineBackground), \
             patch("lesson_scribe.retention.time.time", return_value=6000):
            client.schedule_audio_expiry()
        self.assertEqual(client.events.get_nowait(), ("expiry_sweep", [folder.resolve()]))
        self.assertFalse((folder / "recording.wav").exists())
        client.root.after.assert_called_once_with(30000, client.schedule_audio_expiry)

    def test_retry_lease_protects_due_audio_and_preview_is_registered(self):
        folder = self.create()
        self.complete(folder)
        gap = gap_retry.list_retryable_gaps(folder)[0]
        def transcribe(path, key, **kwargs):
            self.assertEqual(retention.sweep_expired_audio(self.root, now=4600), [])
            self.assertTrue(path.exists())
            self.assertTrue((folder / "recording.wav").exists())
            return "Recovered."
        with patch.object(engine, "transcribe_file", side_effect=transcribe):
            self.assertTrue(gap_retry.retry_gap(folder, gap, queue.Queue(),
                                               api_key="dummy", allow_upload=True))
        manifest = retention.class_audio_expiry(folder)
        self.assertEqual(manifest["expires_at_unix"], 4600)
        previews = list((folder / "gap_previews").glob("*.wav"))
        self.assertEqual(len(previews), 1)
        self.assertIn("gap_previews/" + previews[0].name, [x["path"] for x in manifest["files"]])
        self.assertEqual(retention.sweep_expired_audio(self.root, now=4600), [folder.resolve()])
        self.assertFalse(previews[0].exists())
        self.assertIn("Recovered.", (folder / "transcript.txt").read_text(encoding="utf-8"))
        # Unknown-end gap is still visible using saved duration, but disabled.
        missing = gap_retry.list_retryable_gaps(folder)
        self.assertEqual([(x["start"], x["end"]) for x in missing], [(4, 6)])
        self.assertFalse(missing[0]["previewable"])
        self.assertFalse(missing[0]["retryable"])
        self.assertIn("已按课堂结束后1小时", missing[0]["detail"])

    def test_modified_recording_blocks_entire_cleanup(self):
        folder = self.create()
        self.complete(folder)
        (folder / "audio/chunk_0001.wav").write_bytes(b"replacement, not originally registered")
        with self.assertLogs(retention.LOG, level="WARNING"):
            self.assertEqual(retention.sweep_expired_audio(self.root, now=5000), [])
        self.assertTrue((folder / "recording.wav").exists())
        self.assertEqual((folder / "audio/chunk_0001.wav").read_bytes(),
                         b"replacement, not originally registered")

    def test_forged_manifest_target_is_never_deleted(self):
        folder = self.create()
        manifest, _ = self.complete(folder)
        manifest["files"].append({"path": "notes.txt"})
        (folder / "audio_expiry.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertLogs(retention.LOG, level="WARNING"):
            self.assertEqual(retention.sweep_expired_audio(self.root, now=5000), [])
        self.assertTrue((folder / "notes.txt").exists())
        self.assertTrue((folder / "recording.wav").exists())

    def test_retry_cannot_reset_expiration_deadline(self):
        folder = self.create()
        self.complete(folder, ended=1000)
        # Repeat completion call cannot restart the 1-hour clock.
        manifest, _ = self.complete(folder, ended=2000)
        self.assertEqual(manifest["expires_at_unix"], 4600)
        gap_retry.preview_gap(folder, gap_retry.list_retryable_gaps(folder)[0])
        self.assertEqual(retention.class_audio_expiry(folder)["expires_at_unix"], 4600)

    def test_configured_finite_storage_options_expire_only_at_their_own_deadlines(self):
        for index, delay in enumerate((3600, 86400, 604800), 1):
            with self.subTest(delay=delay):
                folder = self.create(str(index).zfill(3), delay=delay, require_confirmation=True)
                manifest, lease = self.complete(folder, hold=True)
                self.assertEqual(manifest["status"], "awaiting_review")
                self.assertEqual(manifest["delay_seconds"], delay)
                self.assertEqual(manifest["expires_at_unix"], 1000 + delay)
                confirmed = retention.confirm_class_audio(folder)
                self.assertEqual(confirmed["status"], "pending")
                lease.release()
                self.assertEqual(retention.sweep_expired_audio(self.root, now=1000 + delay - 0.1), [])
                self.assertTrue((folder / "recording.wav").exists())
                self.assertEqual(retention.sweep_expired_audio(self.root, now=1000 + delay),
                                 [folder.resolve()])
                self.assertFalse((folder / "recording.wav").exists())
                self.assertTrue((folder / "transcript.txt").exists())

    def test_no_automatic_deletion_remains_managed_for_retry_and_never_expires(self):
        folder = self.create(delay=None, require_confirmation=True)
        manifest, lease = self.complete(folder, hold=True)
        self.assertEqual(manifest["status"], "retained")
        self.assertIsNone(manifest["delay_seconds"])
        self.assertIsNone(manifest["expires_at_unix"])
        self.assertIsNone(manifest["expires_at"])
        self.assertEqual(retention.confirm_class_audio(folder), manifest)
        self.assertEqual(retention.hold_class_audio(folder, "待补转"), manifest)
        lease.release()
        preview = gap_retry.preview_gap(folder, gap_retry.list_retryable_gaps(folder)[0])
        self.assertTrue(preview.exists())
        self.assertEqual(retention.sweep_expired_audio(self.root, now=1000 + 365 * 86400), [])
        self.assertTrue((folder / "recording.wav").exists())
        self.assertTrue(preview.exists())

    def test_unreviewed_and_held_recordings_are_not_deleted_when_due(self):
        folder = self.create(delay=3600, require_confirmation=True)
        manifest, _ = self.complete(folder)
        self.assertEqual(manifest["status"], "awaiting_review")
        # A process interruption releases the OS lease before confirmation.
        self.assertEqual(retention.sweep_expired_audio(self.root, now=999999), [])
        self.assertTrue((folder / "recording.wav").exists())
        with retention.audio_operation_lease(folder):
            held = retention.hold_class_audio(folder, "转写失败")
            self.assertEqual(held["status"], "held")
            self.assertEqual(held["hold_reason"], "转写失败")
            self.assertEqual(retention.confirm_class_audio(folder), held)
        self.assertEqual(retention.class_audio_expiry(folder)["status"], "held")
        self.assertEqual(retention.sweep_expired_audio(self.root, now=1999999), [])
        self.assertTrue((folder / "recording.wav").exists())

    def test_invalid_delay_and_noncausal_manifest_are_refused(self):
        for invalid in (True, False, -1, 0, 123, 3600.0, "1h"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                retention.new_class_audio_policy(invalid)
        folder = self.create(delay=86400)
        manifest, _ = self.complete(folder)
        manifest["expires_at_unix"] = manifest["completed_at_unix"] - 1
        (folder / "audio_expiry.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertLogs(retention.LOG, level="WARNING"):
            self.assertEqual(retention.sweep_expired_audio(self.root, now=999999), [])
        self.assertIsNone(retention.class_audio_expiry(folder))
        self.assertTrue((folder / "recording.wav").exists())

    def test_manifest_without_delay_or_with_mismatched_policy_is_never_swept(self):
        folder = self.create()
        manifest, _ = self.complete(folder)
        for inconsistent in (dict(manifest, delay_seconds=86400),
                             {key: value for key, value in manifest.items() if key != "delay_seconds"},
                             dict(manifest, status="retained")):
            with self.subTest(inconsistent=inconsistent.get("delay_seconds")):
                (folder / "audio_expiry.json").write_text(json.dumps(inconsistent), encoding="utf-8")
                with self.assertLogs(retention.LOG, level="WARNING"):
                    self.assertEqual(retention.sweep_expired_audio(self.root, now=999999), [])
                self.assertTrue((folder / "recording.wav").exists())

    def test_historical_v1_policy_stays_compatible_and_v2_is_invisible_to_older_apps(self):
        legacy = self.create("001")
        reviewed = self.create("002", require_confirmation=True)
        kept = self.create("003", delay=None, require_confirmation=True)
        long_delay = self.create("004", delay=86400)
        manifests = []
        for session in (legacy, reviewed, kept, long_delay):
            manifest, _ = self.complete(session)
            metadata = json.loads((session / "session.json").read_text(encoding="utf-8"))
            policy = metadata["audio_expiry_policy"]
            self.assertEqual(manifest["version"], policy["version"])
            # 0.8.1 only recognizes version 1 and a one-hour delay.
            older_app_recognizes_policy = policy["version"] == 1 and policy["delay_seconds"] == 3600
            self.assertEqual(older_app_recognizes_policy, session == legacy)
            manifests.append(manifest)
        self.assertEqual([manifest["version"] for manifest in manifests], [1, 2, 2, 2])
        self.assertEqual(retention.sweep_expired_audio(self.root, now=4600), [legacy.resolve()])
        self.assertTrue((reviewed / "recording.wav").exists())
        self.assertTrue((kept / "recording.wav").exists())
        self.assertTrue((long_delay / "recording.wav").exists())


if __name__ == "__main__":
    unittest.main()

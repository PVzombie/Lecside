"""Audio capture contracts using a fake PortAudio stream; no device is opened."""
import struct
import sys
import tempfile
import threading
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from lesson_scribe.audio import AudioDevice, CaptureError, Recorder


def pcm(frames, channels=1):
    return b"".join(struct.pack("<h", (sample % 2000) - 1000)
                    for sample in range(frames * channels))


def read_wav(path):
    with wave.open(str(path), "rb") as audio:
        return audio.getparams(), audio.readframes(audio.getnframes())


class FakeStream:
    def __init__(self, options, payloads, stop_event, status_flags=0):
        self.options = options
        self.payloads = payloads
        self.stop_event = stop_event
        self.status_flags = status_flags
        self.active = False
        self.closed = False
        self.stopped = False

    def start_stream(self):
        self.active = True
        frame_bytes = self.options["channels"] * 2
        callback = self.options["stream_callback"]
        for data in self.payloads:
            _, flag = callback(data, len(data) // frame_bytes, {}, self.status_flags)
            if flag == 2:
                self.active = False
                break
        # The recording worker now drains everything already accepted by the
        # PortAudio callback, exactly as it must when Stop is clicked promptly.
        self.stop_event.set()

    def is_active(self):
        return self.active

    def stop_stream(self):
        self.stopped = True
        self.active = False

    def close(self):
        self.closed = True


class FakeManager:
    def __init__(self, payloads, stop_event, status_flags=0):
        self.payloads = payloads
        self.stop_event = stop_event
        self.status_flags = status_flags
        self.stream = None
        self.terminated = False

    def open(self, **options):
        self.stream = FakeStream(options, self.payloads, self.stop_event, self.status_flags)
        return self.stream

    def terminate(self):
        self.terminated = True


class AudioCaptureTests(unittest.TestCase):
    def make_capture(self, folder, payloads, chunk_seconds=3, overlap_seconds=2,
                     channels=1, callback=None, status_flags=0, health=None):
        stopped = threading.Event()
        manager = FakeManager(payloads, stopped, status_flags)
        fake_module = types.SimpleNamespace(
            PyAudio=lambda: manager, paInt16=8, paContinue=0, paAbort=2)
        chunks, levels = [], []
        recorder = Recorder(
            AudioDevice(11, "Mock microphone", 10, channels), Path(folder),
            stopped, callback or chunks.append, levels.append,
            chunk_seconds=chunk_seconds, overlap_seconds=overlap_seconds, on_health=health)
        return recorder, chunks, levels, manager, fake_module

    def test_stop_preserves_last_short_segment_and_full_wav(self):
        with tempfile.TemporaryDirectory() as folder:
            original = pcm(25, channels=2)
            rec, chunks, levels, manager, fake = self.make_capture(
                folder, [original[:32], original[32:]],
                chunk_seconds=60, overlap_seconds=2, channels=2)
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}):
                rec.run()
            self.assertEqual(rec.total_frames, 25)
            self.assertEqual([(c.start, c.end, c.commit_start) for c in chunks],
                             [(0, 2.5, 0)])
            self.assertTrue(chunks[0].final)
            params, actual = read_wav(Path(folder) / "recording.wav")
            self.assertEqual((params.nchannels, params.sampwidth, params.framerate), (2, 2, 10))
            self.assertEqual(actual, original)
            self.assertEqual(read_wav(chunks[0].path)[1], original)
            self.assertTrue(manager.stream.closed)
            self.assertTrue(manager.stream.stopped)
            self.assertTrue(manager.terminated)
            self.assertEqual(levels[-1], 0.0)

    def test_exact_boundary_does_not_create_empty_final_chunk(self):
        with tempfile.TemporaryDirectory() as folder:
            original = pcm(30)
            rec, chunks, _, manager, fake = self.make_capture(folder, [original])
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}):
                rec.run()
            self.assertEqual(len(chunks), 1)
            self.assertEqual(chunks[0].end, 3.0)
            self.assertTrue(chunks[0].final)
            self.assertEqual(len(list((Path(folder) / "audio").glob("*.wav"))), 1)
            self.assertEqual(read_wav(Path(folder) / "recording.wav")[1], original)
            self.assertTrue(manager.terminated)

    def test_two_second_overlap_has_correct_audio_and_absolute_offsets(self):
        with tempfile.TemporaryDirectory() as folder:
            original = pcm(70)
            rec, chunks, _, _, fake = self.make_capture(
                folder, [original[:50], original[50:100], original[100:]])
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}):
                rec.run()
            self.assertEqual([(c.start, c.end, c.commit_start) for c in chunks],
                             [(0, 3, 0), (1, 6, 3), (4, 7, 6)])
            self.assertEqual([c.final for c in chunks], [False, False, True])
            self.assertEqual([read_wav(c.path)[1] for c in chunks],
                             [original[:60], original[20:120], original[80:140]])
            self.assertEqual(read_wav(Path(folder) / "recording.wav")[1], original)

    def test_chunk_callback_failure_still_finalizes_audio_and_closes_device(self):
        def failed_callback(_):
            raise RuntimeError("Mock consumer failed")

        with tempfile.TemporaryDirectory() as folder:
            original = pcm(30)
            rec, _, _, manager, fake = self.make_capture(
                folder, [original], callback=failed_callback)
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}):
                with self.assertLogs("lesson_scribe.audio", level="ERROR"):
                    with self.assertRaisesRegex(RuntimeError, "Mock consumer failed"):
                        rec.run()
            self.assertTrue(manager.stream.closed)
            self.assertTrue(manager.terminated)
            self.assertEqual(read_wav(Path(folder) / "recording.wav")[1], original)
            self.assertEqual(read_wav(Path(folder) / "audio" / "chunk_0001.wav")[1], original)

    def test_recorder_reports_health_without_changing_pcm(self):
        with tempfile.TemporaryDirectory() as folder:
            alerts = []
            silence = bytes(60)  # 30 frames at 10 Hz = 3 seconds.
            recovery = struct.pack("<h", 1000) * 20
            rec, _, _, _, fake = self.make_capture(folder, [silence, recovery], health=alerts.append)
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}):
                rec.run()
            self.assertIn("全零", alerts[0])
            self.assertIn("恢复", alerts[1])
            self.assertEqual(alerts[-1], "录音已停止。")
            self.assertEqual(read_wav(Path(folder) / "recording.wav")[1], silence + recovery)

    def test_failing_health_callback_does_not_interrupt_capture(self):
        def broken(message):
            raise RuntimeError("synthetic missing UI")
        with tempfile.TemporaryDirectory() as folder:
            original = bytes(60)
            rec, _, _, _, fake = self.make_capture(folder, [original], health=broken)
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}), \
                    self.assertLogs("lesson_scribe.audio", level="WARNING"):
                rec.run()
            self.assertEqual(read_wav(Path(folder) / "recording.wav")[1], original)

    def test_device_status_flags_are_reported_as_capture_error(self):
        with tempfile.TemporaryDirectory() as folder:
            rec, chunks, _, manager, fake = self.make_capture(
                folder, [pcm(10)], status_flags=2)
            with patch.dict(sys.modules, {"pyaudiowpatch": fake}):
                with self.assertRaisesRegex(CaptureError, "PortAudio flags: 2"):
                    rec.run()
            self.assertEqual(chunks, [])
            self.assertTrue(manager.stream.closed)
            self.assertTrue(manager.terminated)
            self.assertEqual(read_wav(Path(folder) / "recording.wav")[0].nframes, 0)


if __name__ == "__main__":
    unittest.main()

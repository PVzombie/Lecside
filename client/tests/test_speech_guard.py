"""Check speech detection using local WAV data, without microphone or cloud calls."""

import io
from pathlib import Path
import random
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

from lesson_scribe.speech_guard import has_speech, is_digital_silence


def wav_bytes(seconds, rate, channels, *, noise=False):
    output = io.BytesIO()
    count = int(seconds * rate * channels)
    samples = bytes(count * 2)
    if noise:
        generator = random.Random(42)
        samples = struct.pack(f"<{count}h", *(generator.randint(-150, 150) for _ in range(count)))
    with wave.open(output, "wb") as audio:
        audio.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(samples)
    return output.getvalue()


class SpeechGuardTests(unittest.TestCase):
    def test_silent_recorded_and_imported_wav(self):
        self.assertFalse(has_speech(wav_bytes(1, 16000, 1)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stereo.wav"
            path.write_bytes(wav_bytes(1, 48000, 2))
            self.assertFalse(has_speech(path))

    def test_low_background_noise(self):
        self.assertFalse(has_speech(wav_bytes(2, 16000, 1, noise=True)))

    def test_vad_positive_keeps_brief_speech(self):
        with patch("faster_whisper.vad.get_speech_timestamps",
                   return_value=[{"start": 800, "end": 4000}]) as detect:
            self.assertTrue(has_speech(wav_bytes(1, 16000, 1)))
        options = detect.call_args.args[1]
        self.assertEqual(options.min_speech_duration_ms, 96)
        self.assertEqual(options.threshold, 0.4)

    def test_short_no_fixture_is_not_discarded_as_silence(self):
        # Windows offline TTS (one short, fast English "No"), not user audio.
        fixture = Path(__file__).parent / "fixtures" / "short-no.wav"
        with wave.open(str(fixture), "rb") as source:
            params = source.getparams()
            samples = source.readframes(source.getnframes())
        out = io.BytesIO()
        with wave.open(out, "wb") as target:
            target.setparams(params)
            pad = bytes(2 * params.framerate * params.nchannels * params.sampwidth)
            target.writeframes(pad + samples + pad)
        self.assertTrue(has_speech(out.getvalue()))

    def test_only_complete_zero_pcm_is_disposable_silence(self):
        self.assertTrue(is_digital_silence(wav_bytes(1, 16000, 1)))
        self.assertFalse(is_digital_silence(wav_bytes(1, 16000, 1, noise=True)))
        self.assertFalse(is_digital_silence(b"invalid"))
        self.assertFalse(is_digital_silence(wav_bytes(1, 16000, 1)[:-1]))
        # Opposite stereo channels can cancel when downmixed. Do not certify
        # that original recording as silent merely on a mono VAD result.
        out = io.BytesIO()
        with wave.open(out, "wb") as target:
            target.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
            target.writeframes(struct.pack("<hh", 4, -4) * 160)
        self.assertFalse(is_digital_silence(out.getvalue()))

    def test_invalid_audio_does_not_silently_discard_chunk(self):
        with self.assertLogs("lesson_scribe.speech_guard", level="WARNING"):
            self.assertTrue(has_speech(b"invalid WAV"))

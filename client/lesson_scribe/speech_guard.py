"""Local voice-activity check for cloud transcription audio chunks."""

import io
import logging
import wave


LOG = logging.getLogger(__name__)


def has_speech(path_or_wav_bytes):
    """Return whether a WAV contains likely speech, without contacting a service.

    If local detection is unavailable, let normal transcription handle the chunk.
    """
    try:
        from faster_whisper.audio import decode_audio
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        source = (io.BytesIO(path_or_wav_bytes) if isinstance(path_or_wav_bytes, bytes)
                  else str(path_or_wav_bytes))
        audio = decode_audio(source, sampling_rate=16000)
        if not audio.size:
            return False
        options = VadOptions(threshold=0.4, min_speech_duration_ms=96,
                             min_silence_duration_ms=300, speech_pad_ms=0)
        return bool(get_speech_timestamps(audio, options, sampling_rate=16000))
    except Exception as exc:
        LOG.warning("Local speech detection unavailable (%s); continuing transcription",
                    type(exc).__name__)
        return True


def is_digital_silence(path_or_wav_bytes):
    """Only lossless, completely zero PCM can be safely discarded.

    A negative VAD decision alone is not proof of silence. Read all original
    channels rather than downmixing (which could cancel a real signal).
    Malformed or unavailable audio is deliberately not considered silence.
    """
    try:
        source = (io.BytesIO(path_or_wav_bytes) if isinstance(path_or_wav_bytes, bytes)
                  else str(path_or_wav_bytes))
        with wave.open(source, "rb") as audio:
            if audio.getsampwidth() != 2 or audio.getnframes() <= 0:
                return False
            frame_bytes = audio.getnchannels() * 2
            remaining = audio.getnframes()
            while remaining:
                count = min(remaining, 8192)
                pcm = audio.readframes(count)
                if len(pcm) != count * frame_bytes or pcm.count(0) != len(pcm):
                    return False
                remaining -= count
            return True
    except (OSError, EOFError, ValueError, wave.Error):
        return False

"""OpenAI file transcription and streaming preparation of local audio."""

import io
from itertools import chain
import os
from pathlib import Path
import wave

import httpx


CLOUD_MODEL = "gpt-transcribe"
_URL = "https://api.openai.com/v1/audio/transcriptions"
_MAX_BYTES = 25_000_000
_RATE = 16_000
_FRAME_BYTES = 2
_WAV_HEADER_BYTES = 44
_TYPES = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
}


class CloudTranscriptionError(RuntimeError):
    """A user-facing error that never includes credentials or response content."""

    def __init__(self, message, *, terminal=False):
        super().__init__(message)
        self.terminal = terminal


def _service_error(response):
    status = response.status_code
    if status in (401, 403):
        return CloudTranscriptionError("OpenAI API 密钥无效或项目权限不足，请检查后重试。", terminal=True)
    if status == 404:
        return CloudTranscriptionError("当前 OpenAI 项目无法使用该云端转写模型，请检查模型权限。", terminal=True)
    if status == 402:
        return CloudTranscriptionError("OpenAI API 余额或额度不足，请充值或检查限额。", terminal=True)
    if status == 429:
        try:
            body = response.json()
        except ValueError:
            body = {}
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict) and any(
            error.get(field) in ("insufficient_quota", "billing_hard_limit_reached", "usage_limit_reached")
            for field in ("code", "type")
        ):
            return CloudTranscriptionError("OpenAI API 余额或额度不足，请充值或检查限额。", terminal=True)
        return CloudTranscriptionError("OpenAI API 请求过于频繁，请稍后重试。")
    if status == 413:
        return CloudTranscriptionError("这段音频超过云端转写的 25 MB 限制。")
    if 300 <= status < 400:
        return CloudTranscriptionError("云端转写服务发生异常跳转，已停止请求。", terminal=True)
    return CloudTranscriptionError(f"云端转写请求失败（HTTP {status}）。")


def _transcribe(audio, suffix, api_key, course_topic, course_keywords):
    key = api_key.strip() if isinstance(api_key, str) else ""
    if not key or any(not 33 <= ord(character) <= 126 for character in key):
        raise CloudTranscriptionError("请填写有效的 OpenAI API 密钥。", terminal=True)
    data = {"model": CLOUD_MODEL, "languages[]": "en"}
    topic = course_topic.strip()
    if topic:
        data["prompt"] = f"The recording is from a classroom lecture about {topic}."
    keywords = [keyword.strip() for keyword in course_keywords]
    keywords = [keyword for keyword in keywords if keyword]
    if any(any(character in keyword for character in "<>\r\n") for keyword in keywords):
        raise CloudTranscriptionError("课程术语需各占一行，且不能包含 < 或 >。", terminal=True)
    if keywords:
        data["keywords[]"] = keywords
    try:
        with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0, write=20.0),
                          follow_redirects=False) as client:
            response = client.post(
                _URL,
                headers={"Authorization": f"Bearer {key}"},
                data=data,
                files={"file": (f"audio{suffix}", audio, _TYPES[suffix])},
            )
    except httpx.TimeoutException:
        raise CloudTranscriptionError("云端转写超时，请检查网络后重试。") from None
    except httpx.HTTPError:
        raise CloudTranscriptionError("无法连接云端转写服务，请检查网络后重试。") from None
    if not response.is_success:
        raise _service_error(response)
    try:
        body = response.json()
    except ValueError:
        raise CloudTranscriptionError("云端转写返回了无法读取的结果。") from None
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str):
        raise CloudTranscriptionError("云端转写未返回文字内容。")
    return text.strip()


def _check_size(size):
    if size > _MAX_BYTES:
        raise CloudTranscriptionError("这段音频超过云端转写的 25 MB 限制。")
    if size <= 0:
        raise CloudTranscriptionError("这段音频为空。")


def transcribe_file(path, api_key, *, course_topic="", course_keywords=()):
    """Transcribe a local audio file with optional topic and keyword hints."""
    audio_path = Path(path)
    suffix = audio_path.suffix.lower()
    if suffix not in _TYPES:
        raise CloudTranscriptionError("当前音频格式需先转为 WAV 才能转写。")
    try:
        with audio_path.open("rb") as audio:
            _check_size(os.fstat(audio.fileno()).st_size)
            return _transcribe(audio, suffix, api_key, course_topic, course_keywords)
    except OSError:
        raise CloudTranscriptionError("无法读取这段音频。") from None


def transcribe_wav(wav_bytes, api_key, *, course_topic="", course_keywords=()):
    """Transcribe a prepared WAV chunk with optional topic and keyword hints."""
    _check_size(len(wav_bytes))
    return _transcribe(wav_bytes, ".wav", api_key, course_topic, course_keywords)


def _wav(pcm):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(_FRAME_BYTES)
        audio.setframerate(_RATE)
        audio.writeframes(pcm)
    return output.getvalue()


def iter_wav_chunks(path, interval_seconds):
    """Decode a local media file into consecutive mono 16 kHz WAV chunks.

    Yields ``(wav_bytes, start_seconds, end_seconds)`` using decoded sample
    positions. Holds one chunk and one resampled frame at a time and includes
    the partial final chunk. Closing the iterator closes the source file.
    """
    import av

    max_seconds = (_MAX_BYTES - _WAV_HEADER_BYTES) / (_RATE * _FRAME_BYTES)
    if not 1 / _RATE <= interval_seconds <= max_seconds:
        raise CloudTranscriptionError("云端转写的分段时长无效。", terminal=True)
    chunk_bytes = int(interval_seconds * _RATE) * _FRAME_BYTES
    pending = bytearray()
    start_frame = 0
    try:
        with Path(path).open("rb") as source, av.open(source, mode="r") as container:
            if not container.streams.audio:
                raise CloudTranscriptionError("该文件不包含可转写的音频。")
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=_RATE)
            for frame in chain(container.decode(stream), (None,)):
                for output in resampler.resample(frame):
                    data = memoryview(output.planes[0])[:output.samples * _FRAME_BYTES]
                    offset = 0
                    while offset < len(data):
                        count = min(chunk_bytes - len(pending), len(data) - offset)
                        pending.extend(data[offset:offset + count])
                        offset += count
                        if len(pending) == chunk_bytes:
                            end_frame = start_frame + chunk_bytes // _FRAME_BYTES
                            yield _wav(pending), start_frame / _RATE, end_frame / _RATE
                            start_frame = end_frame
                            pending.clear()
    except (av.error.FFmpegError, OSError, ValueError):
        raise CloudTranscriptionError("无法读取或解码这份音频。") from None
    if pending:
        end_frame = start_frame + len(pending) // _FRAME_BYTES
        yield _wav(pending), start_frame / _RATE, end_frame / _RATE

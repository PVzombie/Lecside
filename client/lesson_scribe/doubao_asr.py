"""Volcengine Doubao Speech 2.0 English ASR, with local WAV chunk input.

Official single-direction WebSocket service (hourly billing):
https://docs.volcengine.com/docs/doubao-voice/unidirectional-streaming-automatic-speech-recognition-websocket?lang=zh
Audio bytes are sent only to the provider's fixed endpoint; no storage upload,
automatic resend, or fallback to another paid service is performed here.
"""

import gzip
import io
from itertools import chain
import json
import logging
from pathlib import Path
import struct
import time
import uuid
import wave

from .openai_transcribe import CloudTranscriptionError


DOUBAO_MODEL = "doubao-asr-2.0"
_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
_RESOURCE = "volc.seedasr.sauc.duration"
_RATE = 16_000
_FRAME_BYTES = 2
_MAX_SECONDS = 300
_MAX_PCM_BYTES = _MAX_SECONDS * _RATE * _FRAME_BYTES
_MAX_SOURCE_BYTES = 256 * 1024 * 1024
_MAX_REPLY_BYTES = 2 * 1024 * 1024
_PACKET_BYTES = _RATE * _FRAME_BYTES // 5  # 200 ms
_PACKET_SPACING = 0.1


def _audio_error():
    return CloudTranscriptionError("豆包语音无法读取或解码这段录音。")


def _protocol_error():
    return CloudTranscriptionError("豆包语音返回了无法读取的识别结果。")


def _validate_key(api_key):
    key = api_key.strip() if isinstance(api_key, str) else ""
    if not key or "*" in key or any(not 33 <= ord(char) <= 126 for char in key):
        raise CloudTranscriptionError("请填写完整的豆包语音 API Key。", terminal=True)
    return key


def _read_pcm(audio):
    """Read trusted-size PCM WAV, converting native capture rate via PyAV."""
    try:
        if isinstance(audio, (bytes, bytearray, memoryview)):
            if len(audio) > _MAX_SOURCE_BYTES:
                raise _audio_error()
            source = io.BytesIO(audio)
        else:
            source = Path(audio).open("rb")
        with source:
            source.seek(0, io.SEEK_END)
            if source.tell() > _MAX_SOURCE_BYTES:
                raise _audio_error()
            source.seek(0)
            with wave.open(source, "rb") as wav:
                rate, channels, frames = wav.getframerate(), wav.getnchannels(), wav.getnframes()
                if (not 8_000 <= rate <= 192_000 or not 1 <= channels <= 8
                        or wav.getsampwidth() != _FRAME_BYTES or wav.getcomptype() != "NONE"):
                    raise _audio_error()
                if not frames:
                    raise CloudTranscriptionError("这段音频为空。")
                if frames > rate * _MAX_SECONDS:
                    raise CloudTranscriptionError("豆包语音单次转写不能超过 5 分钟，请缩短分段时间。")
                # Verify that declared and actual audio agree, including non-16-kHz source chunks.
                remaining = frames
                direct = bytearray()
                while remaining:
                    count = min(remaining, 65536)
                    data = wav.readframes(count)
                    if len(data) != count * channels * _FRAME_BYTES:
                        raise _audio_error()
                    if rate == _RATE and channels == 1:
                        direct.extend(data)
                    remaining -= count
                if rate == _RATE and channels == 1:
                    return bytes(direct)

            import av

            source.seek(0)
            pending = bytearray()
            try:
                with av.open(source, mode="r") as container:
                    if not container.streams.audio:
                        raise _audio_error()
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=_RATE)
                    for frame in chain(container.decode(container.streams.audio[0]), (None,)):
                        for output in resampler.resample(frame):
                            pending.extend(memoryview(output.planes[0])[:output.samples * _FRAME_BYTES])
                            if len(pending) > _MAX_PCM_BYTES:
                                raise _audio_error()
            except av.error.FFmpegError:
                raise _audio_error() from None
            if not pending:
                raise _audio_error()
            return bytes(pending)
    except (OSError, ValueError, TypeError, EOFError, wave.Error):
        raise _audio_error() from None
    except ImportError:
        raise CloudTranscriptionError("缺少内置音频解码组件，请重新安装课畔。", terminal=True) from None


def _request_settings(course_topic, course_keywords):
    request = {
        "model_name": "bigmodel",
        "enable_itn": True,
        "enable_punc": True,
        "enable_ddc": False,
        "result_type": "full",
        "show_utterances": False,
    }
    # Official corpus.context accepts a JSON-encoded hotword object or dialogue context.
    words = []
    for keyword in course_keywords or ():
        if isinstance(keyword, str) and keyword.strip():
            words.append({"word": keyword.strip()[:128]})
            if len(words) >= 100:
                break
    if words:
        context = {"hotwords": words}
    elif isinstance(course_topic, str) and course_topic.strip():
        context = {"context_type": "dialog_ctx", "context_data": [
            {"text": "The recording is from a classroom lecture about " + course_topic.strip()[:400]}
        ]}
    else:
        context = None
    if context:
        # The API limits hotwords/context independently; cap the encoded body as well.
        while words and len(json.dumps(context, ensure_ascii=False).encode("utf-8")) > 15000:
            words.pop()
        request["corpus"] = {"context": json.dumps(context, ensure_ascii=False)}
    return {
        "audio": {"format": "pcm", "codec": "raw", "rate": _RATE,
                  "bits": 16, "channel": 1, "language": "en-US"},
        "request": request,
    }


def _packet(payload, *, kind, final=False):
    compressed = gzip.compress(payload)
    flags = 2 if final else 0
    serialization = 1 if kind == 1 else 0
    return bytes((0x11, kind << 4 | flags, serialization << 4 | 1, 0)) + struct.pack(
        ">I", len(compressed)) + compressed


def _service_error(code):
    # The provider error body may include request metadata. Never display or log it.
    if code in (401, 403, 404, 45000001):
        return CloudTranscriptionError("豆包语音密钥或配置有误，请检查密钥及语音识别服务开通状态。", terminal=True)
    if code in (402, 429):
        return CloudTranscriptionError("豆包语音余额不足、额度受限或请求过于频繁，已暂停云端转写。", terminal=True)
    if code in (45000002, 45000151):
        return CloudTranscriptionError("豆包语音无法识别这段音频的格式或内容。")
    if code in (45000081, 45000091):
        return CloudTranscriptionError("豆包语音等待音频超时或会话已结束。")
    if 300 <= code < 500 or 40_000_000 <= code < 50_000_000:
        return CloudTranscriptionError("豆包语音服务拒绝了请求，请检查服务开通状态和额度。", terminal=True)
    return CloudTranscriptionError("豆包语音服务暂时无法完成转写。")


def _decode_payload(payload, compression):
    if len(payload) > _MAX_REPLY_BYTES:
        raise _protocol_error()
    if compression == 0:
        return payload
    if compression != 1:
        raise _protocol_error()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
            data = stream.read(_MAX_REPLY_BYTES + 1)
    except (OSError, EOFError, ValueError):
        raise _protocol_error() from None
    if len(data) > _MAX_REPLY_BYTES:
        raise _protocol_error()
    return data


def _parse_reply(message):
    """Parse one official v1 signal. An intermediate ack can have no text."""
    if not isinstance(message, bytes) or not 8 <= len(message) <= _MAX_REPLY_BYTES:
        raise _protocol_error()
    version, header_words = message[0] >> 4, message[0] & 15
    kind, flags = message[1] >> 4, message[1] & 15
    serialization, compression = message[2] >> 4, message[2] & 15
    offset = header_words * 4
    if version != 1 or header_words < 1 or len(message) < offset + 4:
        raise _protocol_error()
    if kind == 15:
        if len(message) < offset + 8:
            raise _protocol_error()
        code, size = struct.unpack_from(">II", message, offset)
        if len(message) != offset + 8 + size:
            raise _protocol_error()
        raise _service_error(code)
    if kind != 9 or flags not in (0, 1, 2, 3) or serialization != 1:
        raise _protocol_error()
    if flags & 1:
        offset += 4  # optional sequence index
    if len(message) < offset + 4:
        raise _protocol_error()
    size = struct.unpack_from(">I", message, offset)[0]
    payload = message[offset + 4:]
    if size != len(payload):
        raise _protocol_error()
    try:
        body = json.loads(_decode_payload(payload, compression))
    except (ValueError, UnicodeError):
        raise _protocol_error() from None
    if not isinstance(body, dict):
        raise _protocol_error()
    code = body.get("code")
    if isinstance(code, int) and code != 20000000:
        raise _service_error(code)
    result = body.get("result")
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    text = result.get("text") if isinstance(result, dict) else None
    if text is not None and not isinstance(text, str):
        raise _protocol_error()
    return flags in (2, 3), text


def _connect(url, **kwargs):
    from websockets.sync.client import connect

    # WebSocket debug traces can include authentication headers and classroom frames.
    # Use a transport-only logger that never emits them, even under verbose app logging.
    private_logger = logging.Logger("LessonScribe.DoubaoTransport", level=logging.CRITICAL + 1)
    private_logger.propagate = False
    return connect(url, logger=private_logger, **kwargs)


def _receive(socket, deadline, max_wait):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return _parse_reply(socket.recv(timeout=min(max_wait, remaining)))


def _recognize(pcm, api_key, course_topic, course_keywords):
    request = json.dumps(_request_settings(course_topic, course_keywords), ensure_ascii=False).encode("utf-8")
    deadline = time.monotonic() + len(pcm) / (_RATE * _FRAME_BYTES) + 45
    request_id = str(uuid.uuid4())
    try:
        with _connect(
            _URL, additional_headers={"X-Api-Key": api_key, "X-Api-Resource-Id": _RESOURCE,
                                     "X-Api-Request-Id": request_id, "X-Api-Connect-Id": request_id,
                                     "X-Api-Sequence": "-1"},
            open_timeout=10, close_timeout=3, max_size=_MAX_REPLY_BYTES, proxy=None,
        ) as socket:
            socket.send(_packet(request, kind=1))
            final, _ = _receive(socket, deadline, 10)
            if final:
                raise _protocol_error()
            last_sent = None
            for offset in range(0, len(pcm), _PACKET_BYTES):
                if last_sent is not None:
                    delay = _PACKET_SPACING - (time.monotonic() - last_sent)
                    if delay > 0:
                        time.sleep(delay)
                if deadline <= time.monotonic():
                    raise TimeoutError
                last = offset + _PACKET_BYTES >= len(pcm)
                socket.send(_packet(pcm[offset:offset + _PACKET_BYTES], kind=2, final=last))
                last_sent = time.monotonic()
                final, result = _receive(socket, deadline, 30 if last else 8)
                if final:
                    if not last or result is None:
                        raise _protocol_error()
                    return result.strip()
            # The official full-result response can arrive separately from the last audio ack.
            for _ in range(8):
                final, result = _receive(socket, deadline, 30)
                if final:
                    if result is None:
                        raise _protocol_error()
                    return result.strip()
            raise _protocol_error()
    except ImportError:
        raise CloudTranscriptionError("缺少内置豆包语音连接组件，请重新安装课畔。", terminal=True) from None
    except CloudTranscriptionError:
        raise
    except TimeoutError:
        raise CloudTranscriptionError("连接豆包语音或等待识别结果超时。") from None
    except Exception as error:
        # A WebSocket handshake status is useful; raw errors may include secrets/recording data.
        status = getattr(getattr(error, "response", None), "status_code", None)
        if isinstance(status, int):
            raise _service_error(status) from None
        raise CloudTranscriptionError("无法连接豆包语音服务，或数据传输中断。") from None


def transcribe_doubao_wav(audio, api_key, *, course_topic="", course_keywords=()):
    """Transcribe WAV bytes or a WAV path without using intermediate storage."""
    key = _validate_key(api_key)
    pcm = _read_pcm(audio)
    return _recognize(pcm, key, course_topic, course_keywords)


def transcribe_doubao_file(path, api_key, *, course_topic="", course_keywords=()):
    """Transcribe a prepared local WAV file with the same provider contract."""
    return transcribe_doubao_wav(path, api_key, course_topic=course_topic, course_keywords=course_keywords)

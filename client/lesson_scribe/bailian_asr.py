"""English WAV transcription through the native Alibaba Cloud Model Studio API."""

import base64
import io
from pathlib import Path
import re
from urllib.parse import urlsplit
import wave

import httpx

from .openai_transcribe import CloudTranscriptionError


BAILIAN_MODEL = "qwen-audio-3.1-asr-flash"
_ASR_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
_LEGACY_HOST = "dashscope.aliyuncs.com"
_WORKSPACE_HOST = re.compile(r"(?:ws|llm)-[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com")
_ADDRESS_ERROR = "请填写百炼华北2（北京）的 API Host 或接口地址。"


def normalize_bailian_endpoint(value):
    """Accept an official Beijing host, a console base URL or the native endpoint."""
    address = value.strip() if isinstance(value, str) else ""
    if not address or any(character.isspace() or ord(character) < 32 for character in address):
        raise CloudTranscriptionError(_ADDRESS_ERROR, terminal=True)
    if "://" not in address:
        address = "https://" + address
    try:
        parts = urlsplit(address)
    except ValueError:
        raise CloudTranscriptionError(_ADDRESS_ERROR, terminal=True) from None
    host = parts.netloc.lower()
    if (parts.scheme != "https"
            or (host != _LEGACY_HOST and not _WORKSPACE_HOST.fullmatch(host))
            or parts.path.rstrip("/") not in ("", "/api/v1", "/compatible-mode/v1", _ASR_PATH)
            or "?" in address or "#" in address):
        raise CloudTranscriptionError(_ADDRESS_ERROR, terminal=True)
    return f"https://{host}{_ASR_PATH}"


def _wav_sample_rate(stream):
    with wave.open(stream, "rb") as audio:
        frames = audio.getnframes()
        rate = audio.getframerate()
        if frames <= 0:
            raise CloudTranscriptionError("这段音频为空。")
        if frames > 300 * rate:
            raise CloudTranscriptionError("这段音频超过百炼转写的 5 分钟限制。")
        return rate


def _read_wav(path_or_bytes):
    try:
        if isinstance(path_or_bytes, bytes):
            return path_or_bytes, _wav_sample_rate(io.BytesIO(path_or_bytes))
        with Path(path_or_bytes).open("rb") as stream:
            rate = _wav_sample_rate(stream)
            stream.seek(0)
            return stream.read(), rate
    except (OSError, EOFError, wave.Error):
        raise CloudTranscriptionError("无法读取这段 WAV 音频。") from None


def _service_error(status, body):
    code = body.get("code") if isinstance(body, dict) else None
    if code == "AllocationQuota.FreeTierOnly":
        return CloudTranscriptionError("百炼免费额度已用完，请检查「用完即停」设置。", terminal=True)
    if status == 402 or code in ("Arrearage", "AccountOverdue", "isv.OUT_OF_SERVICE", "insufficient_quota"):
        return CloudTranscriptionError("百炼余额或可用额度不足，请查看阿里云费用与成本。", terminal=True)
    if status in (401, 403, 404):
        return CloudTranscriptionError("百炼密钥、接口地址或模型权限有误，请确认业务空间已开通该模型。", terminal=True)
    if status == 429:
        return CloudTranscriptionError("百炼转写请求太频繁，请稍后再试。")
    if status == 413:
        return CloudTranscriptionError("这段音频超出百炼接口的大小限制。")
    if 300 <= status < 400:
        return CloudTranscriptionError("百炼接口返回了异常跳转，请检查接口地址是否正确。", terminal=True)
    return CloudTranscriptionError(f"百炼转写请求失败（HTTP {status}）。")


def transcribe_bailian_wav(path_or_bytes, api_key, endpoint, *, course_topic="", course_keywords=()):
    """Transcribe a local WAV file or prepared WAV bytes, with an English hint."""
    url = normalize_bailian_endpoint(endpoint)
    key = api_key.strip() if isinstance(api_key, str) else ""
    if not key or "*" in key or any(not 33 <= ord(character) <= 126 for character in key):
        raise CloudTranscriptionError("请填写有效的百炼 API 密钥。", terminal=True)

    audio, rate = _read_wav(path_or_bytes)
    hints = []
    if course_topic.strip():
        hints.append(f"Lecture topic: {course_topic.strip()}.")
    keywords = ", ".join(keyword.strip() for keyword in course_keywords if keyword.strip())
    if keywords:
        hints.append(f"Course terminology: {keywords}.")
    messages = []
    if hints:
        messages.append({"role": "user", "content": [
            {"type": "input_text", "text": " ".join(hints)[:400]},
        ]})
    encoded_audio = base64.b64encode(audio).decode("ascii")
    messages.append({"role": "user", "content": [
        {"type": "input_audio", "input_audio": {"data": f"data:audio/wav;base64,{encoded_audio}"}},
    ]})
    payload = {"model": BAILIAN_MODEL, "input": {"messages": messages},
               "parameters": {"format": "wav", "sample_rate": str(rate), "language_hints": ["en"]}}
    try:
        with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0, write=20.0),
                          follow_redirects=False) as client:
            response = client.post(url, json=payload, headers={
                "Authorization": f"Bearer {key}", "X-DashScope-SSE": "disable",
            })
    except httpx.TimeoutException:
        raise CloudTranscriptionError("百炼转写超时，请检查网络或稍后再试。") from None
    except httpx.HTTPError:
        raise CloudTranscriptionError("无法连接百炼转写服务，请检查网络或接口地址。") from None
    try:
        body = response.json()
    except ValueError:
        body = None
    if not response.is_success or (isinstance(body, dict) and body.get("code")):
        raise _service_error(response.status_code, body)
    output = body.get("output") if isinstance(body, dict) else None
    if isinstance(output, dict):
        text = output.get("text")
        if isinstance(text, str):
            return text.strip()
        sentence = output.get("sentence")
        if isinstance(sentence, dict) and isinstance(sentence.get("text"), str):
            return sentence["text"].strip()
    raise CloudTranscriptionError("百炼转写结果中没有文字内容。")

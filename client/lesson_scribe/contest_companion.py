"""Contest-only AI service, with anonymous installation quota and no local API keys.

This module sends only the explicit classroom text chosen by the application.
Responses are bounded, never followed as instructions, and never logged.
"""
from dataclasses import dataclass
import json
import os
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path
import threading
from uuid import UUID, uuid4

import httpx
from filelock import FileLock, Timeout

from .runtime_paths import user_data_root


# Source builds use a separately configured service, not a live production quota.
SERVICE_BASE_URL = os.environ.get("LECSIDE_CONTEST_BASE_URL", "")


def _service_origin(value):
    try:
        parts = urlsplit(value.strip())
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)
                or parts.path not in ("", "/") or parts.query or parts.fragment):
            return None
        return urlunsplit(("https", parts.netloc, "", "", ""))
    except (AttributeError, ValueError, UnicodeError):
        return None

COMPANION_LIMIT = 20
SUMMARY_LIMIT = 2
COMPANION_MAX_CHARS = 20000
CURRENT_CARD_MAX_CHARS = 6000
CONTEXT_MAX_CHARS = 12000
CONTEXT_MAX_CARDS = COMPANION_LIMIT - 1
SUMMARY_MAX_CHARS = 36000
_MAX_RESPONSE_BYTES = 512 * 1024
_MODES = {"rapid", "balanced", "explain", "summary"}
_MESSAGES = {
    "bad_request": "赛事陪读请求格式无效；英文原文已保留。",
    "service_disabled": "赛事免费陪读服务暂未启用。",
    "service_expired": "赛事免费陪读服务已经结束。",
    "client_quota": "本机对应的赛事免费体验次数已用完。",
    "global_quota": "赛事共享体验额度暂时用完。",
    "rate_limit": "赛事陪读请求过于频繁，请稍后再试。",
    "upstream_auth": "赛事陪读服务暂未就绪。",
    "upstream_unavailable": "赛事陪读服务暂时无法返回结果。",
    "upstream_timeout": "赛事陪读超时，可能已消耗一次额度，请在设置中核对。",
    "network_unavailable": "赛事陪读网络连接失败，若请求已被接收可能消耗额度，请核对。",
    "identity_unavailable": "无法读写本机赛事体验标识，请检查程序数据目录。",
    "invalid_response": "赛事陪读未返回有效结果，请在设置中核对剩余额度。",
}


class ContestCompanionError(RuntimeError):
    def __init__(self, code, quota=None):
        self.code = code if isinstance(code, str) and code in _MESSAGES else "upstream_unavailable"
        self.quota = quota
        super().__init__(_MESSAGES[self.code])


@dataclass(frozen=True)
class ContestReply:
    text: str
    quota: tuple


def load_client_id(path=None):
    """Keep a random per-install UUID; do not fingerprint the device or reset on corruption."""
    path = Path(path) if path is not None else user_data_root() / "contest-ai-client-id.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(path) + ".lock", timeout=3):
            if not path.exists():
                value = str(uuid4())
                with path.open("x", encoding="ascii") as stream:
                    stream.write(value)
                return value
            with path.open("r", encoding="ascii") as stream:
                value = stream.read(100).strip()
            parsed = UUID(value)
            if parsed.version != 4 or str(parsed) != value.lower():
                raise ValueError
            return str(parsed)
    except (OSError, UnicodeError, ValueError, Timeout):
        raise ContestCompanionError("identity_unavailable") from None


def _quota(value):
    if not isinstance(value, dict):
        raise ContestCompanionError("invalid_response")
    companion, summary = value.get("companion_remaining"), value.get("summary_remaining")
    if (type(companion) is not int or not 0 <= companion <= COMPANION_LIMIT
            or type(summary) is not int or not 0 <= summary <= SUMMARY_LIMIT):
        raise ContestCompanionError("invalid_response")
    return companion, summary


class ContestClient:
    def __init__(self, *, identity_path=None, transport=None):
        self.identity_path = identity_path
        self.transport = transport

    def _post(self, path, body, *, timeout):
        origin = _service_origin(SERVICE_BASE_URL)
        if origin is None:
            raise ContestCompanionError("service_disabled")
        client_id = load_client_id(self.identity_path)
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=8.0),
                              follow_redirects=False, transport=self.transport) as client:
                with client.stream("POST", origin + path,
                                   json={"client_id": client_id, **body},
                                   headers={"Accept": "application/json"}) as response:
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > _MAX_RESPONSE_BYTES:
                            raise ContestCompanionError("invalid_response")
                    try:
                        payload = json.loads(content)
                    except (ValueError, UnicodeError, RecursionError):
                        raise ContestCompanionError("invalid_response") from None
                    if not isinstance(payload, dict):
                        raise ContestCompanionError("invalid_response")
                    if payload.get("ok") is not True:
                        quota = _quota(payload["quota"]) if "quota" in payload else None
                        raise ContestCompanionError(payload.get("error"), quota)
                    if response.status_code != 200:
                        raise ContestCompanionError("invalid_response")
                    return payload
        except httpx.TimeoutException:
            raise ContestCompanionError("upstream_timeout") from None
        except httpx.HTTPError:
            raise ContestCompanionError("network_unavailable") from None

    def quota(self):
        payload = self._post("/v1/contest-ai/quota", {}, timeout=12.0)
        return _quota(payload.get("quota"))

    def request(self, text, *, mode):
        if not isinstance(mode, str) or mode not in _MODES or not isinstance(text, str):
            raise ContestCompanionError("bad_request")
        limit = SUMMARY_MAX_CHARS if mode == "summary" else COMPANION_MAX_CHARS
        text = text.strip()
        if not text or len(text) > limit:
            raise ContestCompanionError("bad_request")
        try:
            text.encode("utf-8")
        except UnicodeError:
            raise ContestCompanionError("bad_request") from None
        payload = self._post("/v1/contest-ai", {"mode": mode, "text": text},
                             timeout=120.0 if mode == "summary" else 60.0)
        quota = _quota(payload.get("quota"))
        result = payload.get("text")
        if (not isinstance(result, str) or not result.strip() or len(result) > 50000
                or "\0" in result):
            raise ContestCompanionError("invalid_response", quota)
        return ContestReply(result.strip(), quota)


# Only the last server-confirmed status is cached. Never persist the quota as
# authority: separate program launches share the server's installation limit.
_lock = threading.Lock()
_cached = None


def cached_quota():
    with _lock:
        return _cached


def _remember(quota):
    global _cached
    with _lock:
        _cached = quota


def get_quota():
    try:
        quota = ContestClient().quota()
    except ContestCompanionError as exc:
        if exc.quota is not None:
            _remember(exc.quota)
        raise
    _remember(quota)
    return quota


def request(text, *, mode):
    """Do not retry a model request: its upstream acceptance may be ambiguous."""
    try:
        reply = ContestClient().request(text, mode=mode)
    except ContestCompanionError as exc:
        # A timeout or malformed response may have consumed quota. An unknown
        # status is preferable to presenting an old number as verified.
        _remember(exc.quota)
        raise
    _remember(reply.quota)
    return reply

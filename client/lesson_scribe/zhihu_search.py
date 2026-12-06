"""Explicit, query-only access to the contest's read-only Zhihu search service."""
import json
import os
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx

from .runtime_paths import user_data_root


# Deployment setting: set to the HTTPS origin of the verified contest service.
# Leave blank until that service is deployed. No upstream API secret belongs here.
SERVICE_BASE_URL = os.environ.get("LECSIDE_ZHIHU_SEARCH_BASE_URL", "")
MAX_QUERY_CHARS = 120
MAX_RESULTS = 5
MAX_SUMMARY_CHARS = 96
_MAX_RESPONSE_BYTES = 64 * 1024

_MESSAGES = {
    "empty_query": "请输入要查证的术语或问题。",
    "long_query": "查询最多 120 个字符，请缩短为术语或简短问题。",
    "bad_request": "请检查查询内容后再试。",
    "service_disabled": "当前未启用应用内知乎查证，可使用网页搜索。",
    "service_expired": "赛事查证服务已结束，可使用网页搜索。",
    "rate_limit": "查证请求过于频繁，请稍后重试或使用网页搜索。",
    "quota_exhausted": "查证次数已达上限，可使用网页搜索。",
    "client_daily_quota": "今日查证次数已达上限，可使用网页搜索。",
    "daily_quota": "今日服务查证次数已达上限，可使用网页搜索。",
    "upstream_timeout": "暂未获取到结果，请稍后重试。",
    "network_unavailable": "无法连接查证服务，请检查网络或使用网页搜索。",
    "identity_unavailable": "无法读取本机体验标识，可使用网页搜索。",
    "upstream_unavailable": "查证服务暂时不可用，请稍后重试或使用网页搜索。",
    "upstream_auth": "查证服务暂时不可用，可使用网页搜索。",
    "invalid_response": "暂未取得有效的搜索结果，请重试或使用网页搜索。",
}


class SearchError(Exception):
    def __init__(self, code):
        self.code = code if code in _MESSAGES else "upstream_unavailable"
        super().__init__(_MESSAGES[self.code])


def normalize_query(value):
    if not isinstance(value, str):
        raise SearchError("bad_request")
    query = " ".join(value.split())
    if not query:
        raise SearchError("empty_query")
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in query):
        raise SearchError("bad_request")
    # The service counts UTF-16 units (JavaScript string length).
    if len(query.encode("utf-16-le")) // 2 > MAX_QUERY_CHARS:
        raise SearchError("long_query")
    return query


def search_web_url(query):
    return "https://www.zhihu.com/search?" + urlencode({"type": "content", "q": normalize_query(query)})


def official_result_url(value):
    """Accept only direct, known HTTPS Zhihu question/answer/article URLs."""
    if not isinstance(value, str) or not value or len(value) > 2048 or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.username is not None or parts.password is not None or parts.port not in (None, 443):
            return None
        host = parts.hostname
        if host == "www.zhihu.com":
            valid = re.fullmatch(r"/question/[0-9]+(?:/answer/[0-9]+)?/?", parts.path)
        elif host == "zhuanlan.zhihu.com":
            valid = re.fullmatch(r"/p/[0-9]+/?", parts.path)
        else:
            return None
        if not valid:
            return None
        # Preserve only the official platform's bounded attribution parameters.
        # Unknown, duplicated or malformed parameters and fragments are discarded.
        try:
            pairs = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=32)
        except ValueError:
            pairs = []
        attribution = {}
        for key in ("utm_medium", "utm_source"):
            values = [value for name, value in pairs if name == key]
            if len(values) == 1 and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", values[0]):
                attribution[key] = values[0]
        return urlunsplit(("https", host, parts.path, urlencode(attribution), ""))
    except (ValueError, UnicodeError):
        return None


def _service_endpoint(base):
    if not isinstance(base, str) or not base.strip():
        return None
    try:
        parts = urlsplit(base.strip())
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None or
                parts.password is not None or parts.port not in (None, 443) or
                parts.path not in ("", "/") or parts.query or parts.fragment):
            return None
        return urlunsplit(("https", parts.netloc, "/v1/zhihu-search", "", ""))
    except (ValueError, UnicodeError):
        return None


def _valid_client_id(value):
    try:
        parsed = UUID(value.strip())
        return str(parsed) if parsed.version == 4 and str(parsed) == value.strip().lower() else None
    except (AttributeError, ValueError):
        return None


def load_client_id(path=None):
    """Persist only an anonymous random UUID, not a fingerprint or user data."""
    path = Path(path) if path is not None else user_data_root() / "zhihu-search-client-id.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="ascii") as stream:
                value = str(uuid4())
                stream.write(value)
                return value
        except FileExistsError:
            value = _valid_client_id(path.read_text(encoding="ascii"))
            if value is None:
                raise SearchError("identity_unavailable")
            return value
    except (OSError, UnicodeError):
        raise SearchError("identity_unavailable") from None


def _plain(value, limit):
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    value = "".join(char for char in value if unicodedata.category(char) not in ("Cc", "Cs"))
    return value if len(value) <= limit else value[:limit-1] + "…"


def parse_results(payload):
    if not isinstance(payload, dict):
        raise SearchError("invalid_response")
    if payload.get("ok") is not True:
        code = payload.get("error")
        raise SearchError(code if isinstance(code, str) else "invalid_response")
    data = payload.get("results")
    if not isinstance(data, list):
        raise SearchError("invalid_response")
    results = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        url = official_result_url(item.get("url"))
        title = _plain(item.get("title"), 160)
        if not url or not title:
            continue
        canonical = url.split("?", 1)[0].rstrip("/")
        if canonical in seen:
            continue
        seen.add(canonical)
        results.append({"title": title, "author": _plain(item.get("author"), 60),
                        "summary": _plain(item.get("summary"), MAX_SUMMARY_CHARS), "url": url})
        if len(results) >= MAX_RESULTS:
            break
    return results


class ZhihuSearchClient:
    def __init__(self, base_url=None, *, identity_path=None, transport=None):
        self.endpoint = _service_endpoint(SERVICE_BASE_URL if base_url is None else base_url)
        self.identity_path = identity_path
        self.transport = transport

    @property
    def available(self):
        return self.endpoint is not None

    def search(self, value):
        query = normalize_query(value)
        if not self.available:
            raise SearchError("service_disabled")
        client_id = load_client_id(self.identity_path)
        try:
            with httpx.Client(timeout=httpx.Timeout(10.0, connect=4.0), follow_redirects=False,
                              transport=self.transport) as client:
                with client.stream("POST", self.endpoint, json={"query": query, "client_id": client_id},
                                   headers={"Accept": "application/json"}) as response:
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > _MAX_RESPONSE_BYTES:
                            raise SearchError("invalid_response")
                    try:
                        payload = json.loads(content)
                    except (ValueError, UnicodeError):
                        raise SearchError("invalid_response") from None
                    if not response.is_success and isinstance(payload, dict) and payload.get("ok") is True:
                        raise SearchError("invalid_response")
                    return parse_results(payload)
        except httpx.TimeoutException:
            raise SearchError("upstream_timeout") from None
        except httpx.RequestError:
            raise SearchError("network_unavailable") from None

"""Opt-in local bridge for the bundled Edge classroom companion extension.

The web app's normal input UI is controlled only by the user's explicitly
bound browser extension. This process never accesses an AI website, browser
profiles, account credentials, or chat history. It exposes only a small,
authenticated loopback protocol; one classroom message may be in flight at
a time and is never retried after a claim or an uncertain acknowledgement.
"""
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import socket
import threading
import time

from . import api_key


PORT = 53271
EXTENSION_ID = "ammfoakkpicoinmgejigmfaibbppieif"
EXTENSION_ORIGIN = "chrome-extension://" + EXTENSION_ID
PROVIDERS = {
    "doubao": ("豆包网页版", "https://www.doubao.com/chat/"),
    "deepseek": ("DeepSeek 网页版", "https://chat.deepseek.com/"),
    "gemini": ("Gemini 网页版", "https://gemini.google.com/app"),
}
PAIRING_FILE = "web-companion-pair.dpapi"
PAIRING_TTL = 120.0
MAX_PAIR_ATTEMPTS = 5
# Edge's fallback alarm normally fires every 30 seconds, but background
# throttling may delay it. The last authenticated binding list can outlive
# this deadline for display or bounded pending admission, but a job is only
# claimed by a new authenticated poll that confirms the same ready binding.
BINDING_TTL = 90.0
SEND_TIMEOUT = 90.0
# Leave time for a visible click, page confirmation, and the acknowledgement.
_MIN_CLAIM_MS = 6_000
_MAX_BODY = 16 * 1024
_MAX_TEXT_BYTES = 128 * 1024
_MAX_BINDINGS = 12
_MAX_TITLE = 128
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_TOKEN = re.compile(r"[a-f0-9]{64}\Z")
_CODE = re.compile(r"[0-9]{8}\Z")


class WebCompanionError(RuntimeError):
    """A localized, user-facing error without tokens, URLs, or transcripts."""


class WebJobNotSubmitted(WebCompanionError):
    """Only this message was skipped; sending the next new segment is safe."""


class _ProtocolError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class _Binding:
    id: str
    provider: str
    title: str
    ready: bool


@dataclass
class _Job:
    id: str
    target: str
    provider: str
    text: str = field(repr=False)
    deadline: float = field(repr=False)
    claimed: bool = False
    outcome: str = ""


def _load_token():
    try:
        data = api_key._load_protected(PAIRING_FILE)
        token = data.decode("ascii") if data else None
        return token if _valid_token(token) else None
    except (api_key.KeyStorageError, UnicodeError):
        # A changed Windows profile or damaged file can be paired again.
        # Never reveal encrypted material, paths, or an underlying exception.
        return None


def _save_token(token):
    if not _valid_token(token):
        raise ValueError("Invalid internal pairing token")
    try:
        api_key._save_protected(PAIRING_FILE, token.encode("ascii"))
    except (api_key.KeyStorageError, OSError):
        raise WebCompanionError("无法保存浏览器连接授权，请检查 Windows 用户目录后重新连接。") from None


def _valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _valid_token(value):
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


def _json_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON key")
        result[name] = value
    return result


def _parse_bindings(raw):
    if not isinstance(raw, list) or len(raw) > _MAX_BINDINGS:
        raise _ProtocolError(400, "invalid-bindings")
    bindings = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"id", "provider", "title", "ready"}:
            raise _ProtocolError(400, "invalid-binding")
        identifier, provider, title, ready = (item[k] for k in ("id", "provider", "title", "ready"))
        if (not _valid_id(identifier) or identifier in bindings
                or not isinstance(provider, str) or provider not in PROVIDERS
                or type(ready) is not bool or not isinstance(title, str)
                or len(title) > _MAX_TITLE or (title and not title.isprintable())):
            raise _ProtocolError(400, "invalid-binding")
        # Empty/blank titles can come from pages with no assigned chat title.
        title = title.strip() or "已绑定网页聊天"
        bindings[identifier] = _Binding(identifier, provider, title, ready)
    return bindings


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False

    def server_bind(self):
        # Windows can otherwise allow a second listener to share a port when
        # SO_REUSEADDR is set. Do not send classroom text to a foreign server.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        # Never print HTTP request diagnostics, including malformed bodies.
        pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "LessonScribeWebBridge"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, fmt, *args):
        # Do not log pairing codes, authentication or classroom text.
        pass

    def _reply(self, status, payload):
        self.close_connection = True
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            # There is deliberately no permissive CORS response or page.
            self.end_headers()
            self.wfile.write(content)
        except (OSError, ValueError):
            pass

    def send_error(self, code, message=None, explain=None):
        self._reply(code, {"error": "request-rejected"})

    def _header(self, name, *, required=False):
        values = self.headers.get_all(name, [])
        if len(values) > 1 or (required and len(values) != 1):
            raise _ProtocolError(400, "invalid-headers")
        return values[0] if values else None

    def _check_origin(self):
        if self._header("Host", required=True) != f"127.0.0.1:{self.server.server_port}":
            raise _ProtocolError(403, "invalid-host")
        origin = self._header("Origin")
        # Chromium privileged extension fetches may omit Origin. An explicit
        # origin must be our exact packaged ID; token/code authentication is
        # mandatory either way. A website cannot set arbitrary Origin values.
        if origin is not None and origin != EXTENSION_ORIGIN:
            raise _ProtocolError(403, "invalid-origin")

    def _body_bytes(self):
        if self._header("Transfer-Encoding") is not None:
            raise _ProtocolError(400, "invalid-body")
        length = self._header("Content-Length", required=True)
        if not re.fullmatch(r"[0-9]{1,6}", length):
            raise _ProtocolError(400, "invalid-length")
        size = int(length)
        if size > _MAX_BODY:
            raise _ProtocolError(413, "body-too-large")
        content_type = self._header("Content-Type", required=True)
        if content_type.lower() not in ("application/json", "application/json; charset=utf-8"):
            raise _ProtocolError(415, "unsupported-content-type")
        try:
            raw = self.rfile.read(size)
        except OSError:
            raise _ProtocolError(400, "invalid-body") from None
        if len(raw) != size:
            raise _ProtocolError(400, "invalid-body")
        return raw

    @staticmethod
    def _decode_body(raw):
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
        except (UnicodeError, ValueError, RecursionError):
            raise _ProtocolError(400, "invalid-json") from None
        if not isinstance(value, dict):
            raise _ProtocolError(400, "invalid-json")
        return value

    def do_OPTIONS(self):
        self._reply(403, {"error": "no-preflight"})

    def do_GET(self):
        self._reply(405, {"error": "post-required"})

    def do_POST(self):
        try:
            self._check_origin()
            pairing_request = self.path in ("/v1/pair", "/v1/pair-auto")
            if not pairing_request and self.path not in ("/v1/poll", "/v2/poll", "/v1/ack"):
                raise _ProtocolError(404, "unknown-route")
            # No-code pairing is granted only in a user-armed window and to
            # the exact extension origin. The normal code route tolerates an
            # omitted Origin on privileged requests; auto-pair never does.
            if self.path == "/v1/pair-auto" and self._header("Origin") != EXTENSION_ORIGIN:
                raise _ProtocolError(403, "invalid-origin")
            auth = self._header("Authorization")
            # Windows can reset the socket if a client sends its body as we
            # close after a 401. Consume the size- and time-bounded bytes
            # first; validate the bearer before parsing or dispatching them.
            raw = self._body_bytes()
            if not pairing_request:
                self.server.bridge._check_token(auth, self.server)
            value = self._decode_body(raw)
            bridge = self.server.bridge
            if self.path == "/v1/pair":
                payload = bridge._pair(value, self.server)
            elif self.path == "/v1/pair-auto":
                payload = bridge._pair_auto(value, self.server)
            elif self.path in ("/v1/poll", "/v2/poll"):
                payload = bridge._poll(value, auth, self.server, timed=self.path == "/v2/poll")
            else:
                payload = bridge._ack(value, auth, self.server)
            self._reply(200, payload)
        except _ProtocolError as exc:
            self._reply(exc.status, {"error": exc.code})
        except Exception:
            # Keep implementation details and any secret-bearing requests out
            # of diagnostics. The client can report a connection failure.
            self._reply(500, {"error": "bridge-failure"})


class WebBridge:
    """One app-local listener, one explicitly paired Edge profile.

    Pairing authorization is encrypted per Windows user. Tab bindings and
    classroom jobs exist only in memory and must be announced by fresh,
    authenticated extension polls, even after an app restart.
    """

    def __init__(self, port=PORT, *, clock=time.monotonic, load_token=_load_token,
                 save_token=_save_token, binding_ttl=BINDING_TTL, send_timeout=SEND_TIMEOUT,
                 pair_ttl=PAIRING_TTL):
        self._requested_port = port
        self._clock = clock
        self._load_token = load_token
        self._save_token = save_token
        self._binding_ttl = binding_ttl
        self._send_timeout = send_timeout
        self._pair_ttl = pair_ttl
        self._cv = threading.Condition(threading.RLock())
        self._server = None
        self._thread = None
        self._token = None
        self._code = None
        self._auto_armed = False
        self._code_until = 0.0
        self._pair_attempts = 0
        self._last_poll = None
        self._bindings = {}
        self._job = None

    @property
    def port(self):
        with self._cv:
            return self._server.server_port if self._server is not None else self._requested_port

    @property
    def paired(self):
        with self._cv:
            return self._server is not None and self._token is not None

    @property
    def connected(self):
        with self._cv:
            return self._server is not None and self._fresh(self._clock())

    def start(self):
        with self._cv:
            if self._server is not None:
                return self
            try:
                server = _LoopbackServer(("127.0.0.1", self._requested_port), _Handler)
            except OSError:
                raise WebCompanionError("无法启动本机网页陪读连接，请关闭其他正在运行的课畔后重试。") from None
            try:
                token = self._load_token()
                self._token = token if _valid_token(token) else None
                server.bridge = self
                self._server = server
                self._thread = threading.Thread(target=server.serve_forever,
                                                kwargs={"poll_interval": 0.1}, daemon=True,
                                                name="LessonScribeWebBridge")
                self._thread.start()
            except Exception:
                self._server = self._thread = self._token = None
                server.server_close()
                raise WebCompanionError("无法启动网页陪读连接，请重新打开软件。") from None
            return self

    def begin_pairing(self, *, allow_auto=False):
        """Arm pairing only upon the user's action; return a backup code.

        A no-code request is allowed only if this explicit action also set
        ``allow_auto=True``. Successful pairing by either route consumes the
        whole window; merely opening the app or extension cannot arm it.
        """
        self.start()
        with self._cv:
            if self._server is None:
                raise WebCompanionError("网页连接已关闭，请重新连接。")
            self._code = f"{secrets.randbelow(100_000_000):08d}"
            self._auto_armed = allow_auto is True
            self._code_until = self._clock() + self._pair_ttl
            self._pair_attempts = 0
            return self._code

    def _live_server(self, server):
        if self._server is not server:
            raise _ProtocolError(503, "bridge-stopped")

    def _check_token(self, auth, server):
        with self._cv:
            self._live_server(server)
            if (not isinstance(auth, str) or not auth.startswith("Bearer ")
                    or not _valid_token(auth[7:]) or not self._token
                    or not secrets.compare_digest(auth[7:], self._token)):
                raise _ProtocolError(401, "unauthorized")

    def _abort_job(self, reason):
        if self._job is not None and not self._job.outcome:
            self._job.outcome = reason
        self._cv.notify_all()

    def _disarm_pairing(self):
        self._code = None
        self._auto_armed = False

    def _check_pairing_window(self):
        if self._code is None or self._clock() >= self._code_until:
            self._disarm_pairing()
            raise _ProtocolError(403, "pairing-not-open")

    def _complete_pairing(self):
        # Caller holds _cv. Persist the new random token before revoking the
        # existing pair. Neither route can successfully use this window again.
        token = secrets.token_hex(32)
        try:
            self._save_token(token)
        except Exception:
            raise _ProtocolError(503, "pairing-save-failed") from None
        self._disarm_pairing()
        self._token = token
        self._last_poll = None
        self._bindings = {}
        self._abort_job("pair-changed")
        return {"token": token}

    def _pair(self, value, server):
        if (set(value) != {"code", "client_id"} or not isinstance(value["code"], str)
                or not _CODE.fullmatch(value["code"]) or not _valid_id(value["client_id"])):
            raise _ProtocolError(400, "invalid-pair-request")
        with self._cv:
            self._live_server(server)
            self._check_pairing_window()
            if not secrets.compare_digest(value["code"], self._code):
                self._pair_attempts += 1
                if self._pair_attempts >= MAX_PAIR_ATTEMPTS:
                    self._disarm_pairing()
                    raise _ProtocolError(429, "pairing-locked")
                raise _ProtocolError(403, "invalid-pairing-code")
            return self._complete_pairing()

    def _pair_auto(self, value, server):
        if set(value) != {"client_id"} or not _valid_id(value["client_id"]):
            raise _ProtocolError(400, "invalid-pair-request")
        with self._cv:
            self._live_server(server)
            self._check_pairing_window()
            if not self._auto_armed:
                raise _ProtocolError(403, "pairing-not-open")
            return self._complete_pairing()

    def _fresh(self, now):
        return self._last_poll is not None and now - self._last_poll <= self._binding_ttl

    def list_targets(self, provider, *, include_stale=False):
        """List chat bindings from the last authenticated snapshot.

        The default only lists live bindings. Settings may opt into cached
        display so a temporary heartbeat gap does not make the user's
        existing choice vanish. A known cached binding can also wait for a
        fresh authenticated poll in send(), within the normal send timeout.
        A successful subsequent poll (including an empty snapshot) still
        replaces the cache, and re-pairing or closing clears it.
        """
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise WebCompanionError("不支持这个网页陪读平台。")
        with self._cv:
            if (self._server is None or self._token is None
                    or (include_stale is not True and not self._fresh(self._clock()))):
                return []
            return [(b.id, b.title) for b in self._bindings.values() if b.provider == provider]

    def _poll(self, value, auth, server, *, timed):
        if set(value) != {"bindings"}:
            raise _ProtocolError(400, "invalid-poll")
        bindings = _parse_bindings(value["bindings"])
        with self._cv:
            self._check_token(auth, server)
            now = self._clock()
            # An unclaimed job can safely wait for this authenticated reconnect
            # until its deadline. A claimed job with an expired heartbeat is
            # ambiguous: never revive it for another send or late acceptance.
            if (self._job is not None and self._job.claimed
                    and not self._job.outcome and not self._fresh(now)):
                self._abort_job("connection-lost")
            self._last_poll = now
            self._bindings = bindings
            job = self._job
            if job is not None and not job.outcome:
                binding = bindings.get(job.target)
                if now >= job.deadline:
                    self._abort_job("timeout")
                elif binding is None or binding.provider != job.provider:
                    self._abort_job("binding-lost")
                elif not job.claimed:
                    if not timed:
                        # Older extensions set their own deadline after the
                        # claim. Keep pairing/bindings, but never give them text.
                        self._abort_job("extension-update")
                    elif binding.ready:
                        remaining_ms = int((job.deadline - now) * 1000)
                        if remaining_ms >= _MIN_CLAIM_MS:
                            job.claimed = True
                            self._cv.notify_all()
                            return {"job": {"id": job.id, "target": job.target,
                                            "provider": job.provider, "text": job.text,
                                            "remainingMs": remaining_ms}}
            self._cv.notify_all()
            return {"job": None}

    def _ack(self, value, auth, server):
        skipped = set(value) == {"id", "skipped"} and value["skipped"] is True
        confirmed = set(value) == {"id", "ok"} and type(value["ok"]) is bool
        if not _valid_id(value.get("id")) or not (skipped or confirmed):
            raise _ProtocolError(400, "invalid-ack")
        with self._cv:
            self._check_token(auth, server)
            job = self._job
            if (job is None or job.id != value["id"] or not job.claimed or job.outcome
                    or self._clock() >= job.deadline):
                raise _ProtocolError(409, "job-not-active")
            if not self._fresh(self._clock()):
                self._abort_job("connection-lost")
                raise _ProtocolError(409, "job-not-active")
            outcome = "not-submitted" if skipped else ("accepted" if value["ok"] else "not-accepted")
            self._abort_job(outcome)
            return {"ok": True}

    def send(self, provider, target_id, text):
        """Queue exactly one message and wait for a bounded page/UI acceptance.

        A cached explicit chat can wait while Edge is asleep, but only a new,
        authenticated poll confirming the same ready chat may claim it. Failure,
        a vanished binding, or a lost ack is never retried.
        """
        if not isinstance(provider, str) or provider not in PROVIDERS or not _valid_id(target_id):
            raise WebCompanionError("尚未选择可用的网页聊天，请重新绑定。")
        try:
            if (not isinstance(text, str) or not text.strip() or "\0" in text
                    or len(text.encode("utf-8")) > _MAX_TEXT_BYTES):
                raise ValueError
        except (ValueError, UnicodeError):
            raise WebCompanionError("文字为空、过长或含不支持的字符。") from None
        with self._cv:
            now = self._clock()
            binding = self._bindings.get(target_id)
            if self._server is None or not self._token or binding is None or binding.provider != provider:
                raise WebCompanionError("网页聊天未连接或绑定已失效，请打开原聊天并重新绑定。")
            if self._job is not None:
                raise WebCompanionError("上一条网页陪读消息仍在处理中，本次未发送。")
            job = _Job(secrets.token_hex(16), target_id, provider, text, now + self._send_timeout)
            self._job = job
            self._cv.notify_all()
            try:
                while not job.outcome:
                    now = self._clock()
                    if now >= job.deadline:
                        self._abort_job("timeout")
                    elif self._server is None or (job.claimed and not self._fresh(now)):
                        self._abort_job("connection-lost")
                    else:
                        # Before claim, only the send deadline limits waiting:
                        # an expired poll is not permission to send, nor is
                        # it a definitive unbind. Poll/close notify this wait.
                        remaining = job.deadline - now
                        if job.claimed:
                            remaining = min(remaining,
                                            self._last_poll + self._binding_ttl - now + 0.001)
                        self._cv.wait(timeout=remaining)
                if job.outcome == "accepted":
                    return job.id
                if job.outcome == "extension-update":
                    raise WebCompanionError("请在 Edge「管理扩展」中重新加载新版「课畔 · 网页陪读」，再刷新聊天网页。")
                if job.outcome == "not-submitted" or (job.outcome == "timeout" and not job.claimed):
                    raise WebJobNotSubmitted("网页未及时就绪，本条未提交，不会自动重试。")
                if job.outcome == "not-accepted":
                    message = "网页未确认收到消息，请检查输入框、页面和浏览器扩展。"
                elif job.outcome in ("binding-lost", "pair-changed", "connection-lost"):
                    message = "发送时网页连接或聊天绑定已失效。"
                else:
                    message = "网页未确认收到或等待超时。"
                raise WebCompanionError(message + " 为避免重复发送，软件不会自动重试。")
            finally:
                if self._job is job:
                    self._job = None
                job.text = ""
                self._cv.notify_all()

    def close(self):
        """Stop only this listener; leave Edge/AI accounts and chats alone."""
        with self._cv:
            server, thread = self._server, self._thread
            self._server = self._thread = self._token = None
            self._disarm_pairing()
            self._bindings = {}
            self._last_poll = None
            self._abort_job("connection-lost")
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)


_SINGLETON = WebBridge()


def get_bridge():
    return _SINGLETON

"""Opt-in DeepSeek Harness Web integration.

Uses the documented launch-URL cookie exchange and authenticated session
controller in DSH 0.2.1.  No private Harness files or browser profiles are
read, no credentials are persisted.  A separate, optional user-triggered
launcher reads only the authorized URL printed by its own Web child process.

Source contracts:
https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.1-rc.3/packages/bundle/web-app/README.md
https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.1-rc.3/packages/api/session-controller/src/types.ts
https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.1-rc.3/packages/api/session-controller/src/index.ts
"""

import csv
from dataclasses import dataclass
import http.client
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import subprocess
import threading
from typing import Optional
import urllib.error
import urllib.parse
import urllib.request
import uuid


_TIMEOUT = 10
_MAX_RESPONSE = 8_000_000
_MAX_TEXT = 256_000
_DEFAULT_WEB_PORT = 3080
_START_TIMEOUT = 60
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

# The fixed wrapper keeps draining the CLI output after its single authorized
# startup line.  The desktop process may then disconnect and leave its Web
# service running without closing the service's stdout pipe.  Neither the
# wrapper nor this application writes the URL, transcript, or logs to disk.
# --no-open keeps the separately opened browser outside the owned process tree.
_WEB_WRAPPER = r"""
$ErrorActionPreference = 'Stop'
$cli = $env:LESSONSCRIBE_DSH_CLI
if (-not [IO.File]::Exists($cli)) { exit 2 }
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$script:sent = $false
& $cli '--profile' 'web' '--host' '127.0.0.1' '--port' '3080' '--no-open' 2>$null | ForEach-Object {
    $line = [string]$_
    if (-not $script:sent -and $line -match 'dsh web:' -and $line -match '\?token=') {
        [Console]::Out.WriteLine($line)
        [Console]::Out.Flush()
        $script:sent = $true
    }
}
exit $LASTEXITCODE
"""


class HarnessError(RuntimeError):
    """User-facing error; never contains credentials, transcripts or raw RPC data."""


@dataclass(frozen=True)
class HarnessAvailability:
    executable: Optional[str]
    cli: Optional[str]
    desktop_running: Optional[bool]

    @property
    def installed(self):
        return bool(self.executable or self.cli or self.desktop_running is True)

    @property
    def status(self):
        if self.desktop_running is True:
            return "Harness 客户端正在运行，等待授权连接"
        if self.installed:
            return "已检测到 Harness，请通过本地 Web 启动链接授权"
        return "未检测到已安装的 Harness，可在安装或启动后输入授权链接"


def _desktop_process_running():
    """Check only the named process, not process contents, credentials or arguments."""
    if os.name != "nt":
        return None
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if not system_root:
        return None
    tasklist = Path(system_root) / "System32" / "tasklist.exe"
    if not tasklist.is_file():
        return None
    try:
        result = subprocess.run(
            [str(tasklist), "/FI", "IMAGENAME eq DeepSeek Harness.exe", "/FO", "CSV", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        if result.returncode != 0:
            return None
        return any(
            row and row[0].strip().casefold() == "deepseek harness.exe"
            for row in csv.reader(result.stdout.splitlines())
        )
    except (OSError, subprocess.SubprocessError, csv.Error):
        return None


def discover():
    """Find known installation locations and the named desktop process."""
    candidates = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "DeepSeek Harness" / "DeepSeek Harness.exe")
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env)
        if root:
            candidates.append(Path(root) / "DeepSeek Harness" / "DeepSeek Harness.exe")
    executable = next((str(path) for path in candidates if path.is_file()), None)
    bundled = (Path(executable).parent / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd") if executable else None
    cli = str(bundled) if bundled is not None and bundled.is_file() else next(
        (found for name in ("dsh.exe", "dsh.cmd", "dsh") if (found := shutil.which(name))), None
    )
    return HarnessAvailability(executable, cli, _desktop_process_running())


def _home_environment_changed():
    """A custom current-user home may have changed since this app was launched."""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            configured, _ = winreg.QueryValueEx(key, "DSH_HOME")
    except OSError:
        return False
    if not isinstance(configured, str) or not configured.strip():
        return False
    effective = os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")
    def normalized(value):
        return os.path.normcase(os.path.abspath(os.path.expandvars(os.path.expanduser(value))))
    return normalized(configured) != normalized(effective)


def _port_in_use(port):
    """Check the documented default loopback port; never enumerate other ports."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.3)
            return connection.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        # A local networking error must not silently authorize a second host.
        raise HarnessError("无法检查 Harness 本机连接状态，请手动启动并授权连接。") from None


def _system_program(*parts):
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    path = Path(root, "System32", *parts) if root else None
    if path is None or not path.is_file():
        raise HarnessError("未找到启动 Harness 所需的 Windows 系统组件。")
    return str(path)


def _spawn_web_host(cli):
    """Execute only the discovered official CLI through a fixed launcher."""
    if os.name != "nt" or not Path(cli).is_file():
        raise HarnessError("未找到可启动的 Windows Harness 命令，请安装官方客户端或 dsh 命令。")
    powershell = _system_program("WindowsPowerShell", "v1.0", "powershell.exe")
    env = os.environ.copy()
    env["LESSONSCRIBE_DSH_CLI"] = str(Path(cli).resolve())
    env["NO_COLOR"] = "1"
    try:
        return subprocess.Popen(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", _WEB_WRAPPER],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", env=env,
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)),
        )
    except OSError:
        raise HarnessError("无法启动 Harness Web 服务，请检查官方客户端是否可用。") from None


def _await_launch_url(process, port, timeout=_START_TIMEOUT):
    """Read the official readiness signal from this child only, with a bound."""
    results = queue.Queue(maxsize=1)

    def read_ready():
        result = None
        try:
            for raw_line in process.stdout:
                line = _ANSI_ESCAPE.sub("", raw_line).strip()
                match = re.fullmatch(r"dsh web:\s*(\S+)", line, re.IGNORECASE)
                if not match:
                    continue
                try:
                    origin, url = _authorized_url(match.group(1))
                except HarnessError:
                    continue
                if origin == f"http://127.0.0.1:{port}":
                    result = url
                    break
        except (OSError, ValueError):
            pass
        finally:
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            results.put(result)

    threading.Thread(target=read_ready, name="HarnessLaunchReader", daemon=True).start()
    try:
        result = results.get(timeout=timeout)
    except queue.Empty:
        raise HarnessError("Harness 启动超时，请检查 Web 服务或端口后再试。") from None
    if result is None:
        raise HarnessError("Harness 未返回本机授权链接，请检查版本、配置和端口。")
    return result


def _stop_web_host(process):
    """Stop only our own still-live wrapper, never a discovered external PID."""
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT)
            process.wait(timeout=3)
            return
        except (OSError, subprocess.SubprocessError):
            pass
        # The wrapper stays alive until its CLI exits and the browser was
        # started separately by the parent, so this tree is exclusively ours.
        if process.poll() is None:
            taskkill = _system_program("taskkill.exe")
            try:
                subprocess.run(
                    [taskkill, "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=8, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                process.wait(timeout=3)
                return
            except (OSError, subprocess.SubprocessError):
                pass
    elif process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=3)
            return
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        raise HarnessError("未能停止由本软件启动的 Harness 服务，请手动退出该 Web 服务（未影响其他程序）。")


def _open_authorized_browser(url):
    """Hand the standard DSH launch link to the default browser, not a log."""
    try:
        os.startfile(url)
    except (OSError, AttributeError):
        raise HarnessError("无法打开默认浏览器，请检查 Windows 的默认浏览器设置后重新连接。") from None


def _authorized_url(value):
    """Accept only the official process launch URL on this computer."""
    if not isinstance(value, str):
        raise HarnessError("请粘贴 Harness Web 启动时显示的本地授权链接。")
    value = value.strip()
    try:
        # Reject invisible data before urlsplit can silently discard it.
        if not value or any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError
        parsed = urllib.parse.urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"} or parsed.hostname is None
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or parsed.fragment
            or parsed.port is None or not (1 <= parsed.port <= 65535)
        ):
            raise ValueError
        host = parsed.hostname.lower()
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError
        if host == "localhost":
            addresses = socket.getaddrinfo(host, parsed.port, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(address[4][0]).is_loopback for address in addresses):
                raise ValueError
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
        if set(query) != {"token"} or len(query["token"]) != 1:
            raise ValueError
        token = query["token"][0]
        if not token or len(token) > 4096 or any(not character.isprintable() or character.isspace() for character in token):
            raise ValueError
        # Canonicalize the allowed loopback authority; do not preserve odd netloc syntax.
        authority = ("[" + host + "]" if host == "::1" else host) + ":" + str(parsed.port)
        origin = parsed.scheme + "://" + authority
        return origin, origin + "/?" + urllib.parse.urlencode({"token": token})
    except (ValueError, UnicodeError, OSError):
        raise HarnessError("授权链接无效。请使用 Harness Web 启动时显示的本机完整链接（含 token）；不能使用外部地址。") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The API never follows a redirect; the only legitimate redirect is
        # from the root token exchange to the clean root, handled explicitly.
        return None


class HarnessConnection:
    """One user-authorized local DSH connection; keep the browser cookie in memory."""

    def __init__(self):
        self._origin = None
        self._opener = None
        self._cookies = None
        self._targets = {}
        self._owned_process = None
        self._lock = threading.RLock()

    @property
    def connected(self):
        with self._lock:
            if self._owned_process is not None and self._owned_process.poll() is not None:
                self._owned_process = None
                self._clear_auth()
            return self._origin is not None

    @property
    def owns_host(self):
        with self._lock:
            return self._owned_process is not None and self._owned_process.poll() is None

    @property
    def browser_url(self):
        """The clean local address only. Never returns a token or cookie."""
        with self._lock:
            return self._origin + "/" if self.connected else None

    def _clear_auth(self):
        if self._cookies is not None:
            self._cookies.clear()
        self._cookies = None
        self._opener = None
        self._origin = None
        self._targets.clear()

    def close(self, *, stop_owned=True):
        """Forget our authorization; optionally stop only the host we launched.

        stop_owned=False intentionally detaches the running Web service so the
        user can continue viewing its browser/chat after closing LessonScribe.
        An independently authorized external service is never stopped.
        """
        with self._lock:
            self._clear_auth()
            if self._owned_process is not None and stop_owned:
                _stop_web_host(self._owned_process)
            self._owned_process = None

    def start_and_connect(self, *, open_browser=True):
        """Explicit user action: launch official local Web profile then bind it.

        No discovery-based authentication.  For an already running external
        instance, the user must supply its authorized link or stop it first.
        Uses the inherited DSH_HOME rather than probing or moving any data.
        """
        with self._lock:
            if self.owns_host:
                if not self.connected:
                    raise HarnessError("本软件启动的 Harness 服务仍在运行，但连接已失效。请先停止该服务，或手动授权后重新连接。")
                return self.list_targets()
            if self.connected:
                raise HarnessError("当前已连接 Harness，请先断开现有连接再启动新服务。")
            availability = discover()
            if not availability.cli:
                raise HarnessError("未检测到官方 dsh 命令，请安装 Harness 或在应用菜单注册 dsh 命令。")
            if availability.desktop_running is not False:
                raise HarnessError("请先彻底退出 Harness Desktop（包括右下角系统托盘），并停止已有 Web 服务，再启动连接。")
            if _home_environment_changed():
                raise HarnessError("系统的 Harness 数据目录配置已变更，请关闭并重新打开课畔后再连接。")
            if _port_in_use(_DEFAULT_WEB_PORT):
                raise HarnessError("Harness 默认端口已被占用，请关闭已有 Web 服务，或输入正在运行服务的授权链接。")
            process = _spawn_web_host(availability.cli)
            try:
                launch_url = _await_launch_url(process, _DEFAULT_WEB_PORT)
                targets = self.connect(launch_url)
                if process.poll() is not None:
                    raise HarnessError("Harness 启动后已退出，请检查客户端配置。")
                if open_browser:
                    # This is the documented --no-open / open printed URL
                    # login flow.  The browser is not a child of the Web host.
                    _open_authorized_browser(launch_url)
                self._owned_process = process
                return targets
            except Exception as error:
                self._clear_auth()
                try:
                    _stop_web_host(process)
                except HarnessError:
                    # Keep ownership so an explicit close can try again;
                    # never lose track of a failed-start service we launched.
                    self._owned_process = process
                    raise HarnessError("Harness 启动未完成，且未能自动关闭由本软件启动的服务，请手动停止后再试。") from None
                if isinstance(error, HarnessError):
                    raise
                raise HarnessError("Harness 启动或连接失败，请检查客户端。") from None

    def connect(self, launch_url):
        """Exchange a user-supplied launch URL for a cookie and read target names."""
        with self._lock:
            origin, exchange_url = _authorized_url(launch_url)
            if self.owns_host and origin != f"http://127.0.0.1:{_DEFAULT_WEB_PORT}":
                raise HarnessError("请先断开或停止本软件启动的 Harness 服务，再连接其他 Harness 服务。")
            self._clear_auth()
            self._cookies = http.cookiejar.CookieJar()
            self._opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                _NoRedirect(),
                urllib.request.HTTPCookieProcessor(self._cookies),
            )
            try:
                request = urllib.request.Request(
                    exchange_url, headers={"Accept": "text/html"}, method="GET"
                )
                status, headers, _ = self._request(request, read_body=False)
                if status in (401, 403):
                    raise HarnessError("Harness 授权已失效，请复制本次启动显示的授权链接后重新连接。")
                if status in (301, 302, 303, 307, 308):
                    location = headers.get("Location", "")
                    if not location or urllib.parse.urljoin(origin + "/", location) != origin + "/":
                        raise HarnessError("Harness 返回了异常跳转，已停止连接。")
                elif status != 200:
                    raise HarnessError("Harness 授权连接失败，请确认 Web 服务已启动。")
                if not len(self._cookies):
                    raise HarnessError("Harness 未返回有效授权信息，请使用本次启动显示的完整链接。")
                self._origin = origin
                return self.list_targets()
            except Exception:
                self._clear_auth()
                raise

    def _request(self, request, *, read_body=True):
        if self._opener is None:
            raise HarnessError("尚未连接 Harness，请先授权。")
        try:
            try:
                response = self._opener.open(request, timeout=_TIMEOUT)
            except urllib.error.HTTPError as error:
                # HTTPError still owns the response and cookie processor has
                # already seen its Set-Cookie header.
                response = error
            with response:
                status = response.getcode()
                headers = response.headers
                if read_body and status == 200:
                    data = response.read(_MAX_RESPONSE + 1)
                    if len(data) > _MAX_RESPONSE:
                        raise HarnessError("Harness 返回数据过大，已停止读取。")
                else:
                    data = b""
                return status, headers, data
        except HarnessError:
            raise
        except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
            raise HarnessError("无法连接 Harness 本地服务，请确认已启动并重新授权。") from None

    def _rpc(self, method, args, *, sending=False):
        if self._origin is None:
            raise HarnessError("尚未连接 Harness，请先授权。")
        if method not in {"session/list", "session/prompt"}:
            raise HarnessError("仅支持读取会话列表及向已绑定会话发送文字。")
        rpc_id = str(uuid.uuid4())
        payload = {
            "type": "client-request", "rpcId": rpc_id,
            "method": method, "payload": {"args": args},
        }
        request = urllib.request.Request(
            self._origin + "/api/" + method,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json", "Origin": self._origin},
            method="POST",
        )
        try:
            status, _, data = self._request(request)
        except HarnessError:
            if sending:
                raise HarnessError("Harness 发送状态未知，不会自动重发，请查看目标聊天。") from None
            raise
        if status in (401, 403):
            self._clear_auth()
            raise HarnessError("Harness 授权已失效，请重新连接。")
        if status == 404:
            raise HarnessError("当前 Harness 版本不支持此连接方式，请使用兼容版本的 Web 服务。")
        if status != 200:
            if sending:
                raise HarnessError("Harness 发送状态未知，不会自动重发，请查看目标聊天。")
            raise HarnessError("Harness 会话列表读取失败。")
        try:
            envelope = json.loads(data)
        except (ValueError, UnicodeError):
            envelope = None
        if not isinstance(envelope, dict) or envelope.get("type") != "server-response" or envelope.get("rpcId") != rpc_id:
            raise HarnessError(
                "Harness 未确认接收，不会自动重发，请查看目标聊天。" if sending
                else "Harness 返回的数据格式不兼容，请检查版本。"
            )
        result = envelope.get("result")
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise HarnessError(
                "Harness 未确认接收，目标会话可能不可用，不会自动重发，请检查目标聊天。" if sending
                else "未能获取 Harness 会话列表，请检查授权状态和版本。"
            )
        return result.get("value")

    def list_targets(self):
        """Return only ordinary Session IDs and titles; do not request chat history."""
        with self._lock:
            self._targets.clear()
            value = self._rpc("session/list", {"_request": {}})
            if not isinstance(value, dict) or not isinstance(value.get("items"), list):
                raise HarnessError("Harness 会话列表格式不兼容，请检查版本。")
            for item in value["items"]:
                if not isinstance(item, dict):
                    continue
                session_id = item.get("sessionId")
                if (
                    not isinstance(session_id, str) or not session_id
                    or len(session_id) > 512 or session_id != session_id.strip()
                    or any(not char.isprintable() for char in session_id)
                    or item.get("origin") == "subagent"
                    or item.get("archived") is True
                    or item.get("formatStatus") == "migration-required"
                ):
                    continue
                projections = item.get("projections")
                values = projections.get("values") if isinstance(projections, dict) else None
                title = values.get("title") if isinstance(values, dict) else None
                if not isinstance(title, str) or not title.strip():
                    title = item.get("title")  # compatible summary field, if provided by future versions
                # Collapse whitespace; show ID when title is unavailable rather than reading messages.
                if isinstance(title, str) and title.strip():
                    title = " ".join(title.split())[:180]
                else:
                    title = "未命名会话 · " + session_id[-20:]
                self._targets[session_id] = title
            return list(self._targets.items())

    def send(self, target_id, text):
        """Queue once to an explicitly bound ordinary Session; return request receipt."""
        with self._lock:
            if self._origin is None:
                raise HarnessError("尚未连接 Harness，请先授权。")
            if not isinstance(target_id, str) or target_id not in self._targets:
                raise HarnessError("请选择本次已授权的 Harness 目标聊天。")
            if not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > _MAX_TEXT:
                raise HarnessError("没有可发送的文字，或文字过长。")
            request_id = str(uuid.uuid4())
            value = self._rpc(
                "session/prompt",
                {"request": {
                    "requestId": request_id,
                    "sessionId": target_id,
                    "mode": "queue",
                    "content": [{"type": "text", "text": text}],
                }},
                sending=True,
            )
            if not isinstance(value, dict) or value.get("accepted") is not True:
                raise HarnessError("Harness 未确认接收；不会自动重发，请查看目标聊天。")
            return request_id

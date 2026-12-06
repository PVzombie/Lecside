"""Explicitly authorized companion connection to the LessonScribe DSH plugin.

Only the plugin's dedicated discovery record and authenticated loopback protocol
are used. No Harness account token, browser data, profile manifest, or chat
history is inspected. The official Desktop CLI is used only by an explicitly
confirmed installation action, while Desktop is completely closed.

Official Desktop CLI contract (0.2.1-rc.3):
https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.1-rc.3/apps/desktop/README.zh.md#内置命令运行时
"""
from dataclasses import dataclass, field
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Optional

import httpx

from .harness_link import HarnessError, _desktop_process_running, _home_environment_changed

_PROTOCOL = 1
_MAX_DESCRIPTOR = 4096
_MAX_RESPONSE = 2 * 1024 * 1024
_MAX_REQUEST = 256 * 1024
_TIMEOUT = 10.0
_READY_TIMEOUT = 45.0
_INSTALL_TIMEOUT = 150.0
_PLUGIN_NAME = "lessonscribe-harness-bridge"
_PLUGIN_VERSION = "0.1.4"
_TEXT_ONLY_PLUGIN_VERSION = "0.1.3"
_STYLE_IDS = frozenset(("rapid", "balanced", "explain"))
# Only exact previous releases we staged ourselves may be automatically
# replaced during an explicitly confirmed preparation. Unknown/future copies
# are left untouched, even if another package claims the same name/version.
_LEGACY_RELEASE_SHA256 = {
    "0.1.0": "109a0cad932c2c5c979176cfa2249b11e6452bd58d52ea8a90d89961af01a3da",
    "0.1.1": "86b9a7b27075e364ce16f31a0eb5589b510e93647b3bbfac4eaa3944647b0b66",
    "0.1.2": "1ed57a7e32061b6199af8979f53ad01bc82b27a48cbee65ec8ad0a362e37bc59",
    "0.1.3": "39223db552b0dccb353fb53687cc7343424334ad317ee6e7d0289d59d764652c",
}
_SUPPORTED_DSH = "0.2.1-rc.3"
_MAX_PACKAGE = 4 * 1024 * 1024
_DESCRIPTOR_NAME = "harness-desktop-bridge.json"
_PLUGIN_RESOURCE = Path("extensions") / "harness-desktop" / "lessonscribe-harness-bridge.tgz"


class HarnessDesktopError(HarnessError):
    """A localized message with no raw CLI, token, response, or transcript."""


class HarnessDesktopVersionError(HarnessDesktopError):
    """An authenticated bridge was found but needs a version change."""


@dataclass(frozen=True)
class DesktopAvailability:
    executable: Optional[str]
    cli: Optional[str]
    desktop_running: Optional[bool]
    bridge_present: bool

    @property
    def installed(self):
        return bool(self.executable or self.desktop_running is True)

    @property
    def status(self):
        if self.desktop_running is True:
            if self.bridge_present:
                return "已检测到 Harness 桌面版与陪读连接信息，请点击连接"
            return "已检测到 Harness 桌面版，尚未发现陪读连接信息；首次使用请选择「首次准备 / 更新」"
        if self.installed:
            return "已检测到 Harness 桌面版，请先启动；首次使用请选择「首次准备 / 更新」"
        return "未检测到 DeepSeek Harness 桌面版，请先安装官方客户端"


def _discovery_path():
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        raise HarnessDesktopError("无法找到 Windows 用户的陪读连接目录。")
    return Path(root) / "LessonScribeCommercial" / _DESCRIPTOR_NAME


def discover():
    """Read only known executable metadata and presence of our own record."""
    candidates = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "DeepSeek Harness" / "DeepSeek Harness.exe")
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(key)
        if root:
            candidates.append(Path(root) / "DeepSeek Harness" / "DeepSeek Harness.exe")
    executable = next((path for path in candidates if path.is_file()), None)
    cli = None
    if executable is not None:
        candidate = executable.parent / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
        if candidate.is_file():
            cli = str(candidate)
    try:
        bridge_present = _discovery_path().is_file()
    except (HarnessDesktopError, OSError):
        bridge_present = False
    return DesktopAvailability(
        str(executable) if executable is not None else None,
        cli, _desktop_process_running(), bridge_present,
    )


@dataclass(frozen=True)
class _Descriptor:
    port: int
    pid: int
    token: str = field(repr=False)


def _read_descriptor():
    """Strictly validate the dedicated per-user bridge discovery file."""
    path = _discovery_path()
    try:
        # The bridge writes this fixed file directly. Do not follow symlinks.
        if path.is_symlink():
            raise ValueError
        with path.open("rb") as reader:
            raw = reader.read(_MAX_DESCRIPTOR + 1)
        if len(raw) > _MAX_DESCRIPTOR:
            raise ValueError
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {"protocol", "port", "pid", "token"}:
            raise ValueError
        if type(value["protocol"]) is not int or value["protocol"] != _PROTOCOL:
            raise HarnessDesktopError("Harness 陪读插件版本不兼容，请更新本软件或插件。")
        port, pid, token = value["port"], value["pid"], value["token"]
        if (
            type(port) is not int or not 1024 <= port <= 65535
            or type(pid) is not int or not 1 <= pid <= 0xFFFFFFFF
            or not isinstance(token, str)
            or not re.fullmatch(r"[a-f0-9]{64}", token)
        ):
            raise ValueError
        return _Descriptor(port, pid, token)
    except FileNotFoundError:
        raise HarnessDesktopError("未检测到 Harness 陪读插件。如果是首次使用，请点击「首次准备 / 更新」；已安装的用户请确认桌面版已启动且插件已启用。") from None
    except (ValueError, OSError, UnicodeError):
        raise HarnessDesktopError("Harness 陪读连接信息无效，请重启 Harness 后重新连接。") from None


def _valid_id(value):
    return (isinstance(value, str) and 1 <= len(value) <= 512
            and value == value.strip() and value.isprintable())


def _valid_checkpoint_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is not None


def _valid_checkpoint_time(start, end):
    return (type(start) in (int, float) and type(end) in (int, float)
            and math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= 86400 * 30)


def _json_bytes(payload):
    try:
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError):
        raise HarnessDesktopError("无法发送文字：包含无法识别的字符。") from None
    if len(content) > _MAX_REQUEST:
        raise HarnessDesktopError("文字过长，请拆分后发送。")
    return content


class DesktopConnection:
    """One explicitly connected Desktop plugin with a separately bound target."""

    # The companion sends only the timestamped raw transcript to this mode.
    # The bundle owns the single trusted classroom translation instruction.
    external_text_only = True

    def __init__(self):
        self._descriptor = None
        self._client = None
        self._targets = {}
        self._bound = None
        self._supports_checkpoints = False
        self._lock = threading.RLock()

    @property
    def connected(self):
        # This is local connection state, not a continuous network probe.
        with self._lock:
            return self._client is not None and self._descriptor is not None

    @property
    def owns_host(self):
        return False

    @property
    def supports_checkpoints(self):
        with self._lock:
            return self._client is not None and self._supports_checkpoints

    @property
    def browser_url(self):
        return None

    def _clear(self):
        client = self._client
        self._client = None
        self._descriptor = None
        self._targets.clear()
        self._bound = None
        self._supports_checkpoints = False
        if client is not None:
            client.close()

    def close(self, *, stop_owned=False):
        """Forget local authorization and binding; never close official DSH."""
        with self._lock:
            self._clear()

    def connect(self):
        """Authenticate only to the dedicated plugin, then read session names."""
        with self._lock:
            return self._connect(timeout=_TIMEOUT)

    def _connect(self, timeout):
        self._clear()
        descriptor = _read_descriptor()
        try:
            self._client = httpx.Client(
                base_url=f"http://127.0.0.1:{descriptor.port}",
                headers={
                    "Authorization": "Bearer " + descriptor.token,
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
            )
            self._descriptor = descriptor
            status = self._request("GET", "/v1/status")
            if (type(status.get("protocol")) is not int
                    or status["protocol"] != _PROTOCOL or status.get("ready") is not True):
                raise HarnessDesktopError("Harness 陪读插件尚未就绪或不兼容，请检查版本。")
            version = status.get("version")
            if version not in (_PLUGIN_VERSION, _TEXT_ONLY_PLUGIN_VERSION):
                if version is None or (isinstance(version, str) and version in _LEGACY_RELEASE_SHA256):
                    raise HarnessDesktopVersionError(
                        "已检测到旧版 Harness 陪读插件。请从系统托盘完全退出 Harness，再点击「首次准备 / 更新」更新到新版。"
                    )
                raise HarnessDesktopVersionError(
                    "Harness 陪读插件与本软件版本不兼容；请在 Harness 的插件页核对版本。本软件不会自动覆盖其他版本。"
                )
            # 0.1.3 retains its existing text-only behavior. Users may update
            # it explicitly to enable checkpoint return.
            self._supports_checkpoints = version == _PLUGIN_VERSION and status.get("checkpoints") is True
            return self.list_targets()
        except HarnessDesktopError:
            self._clear()
            raise
        except (httpx.HTTPError, OSError, ValueError):
            self._clear()
            raise HarnessDesktopError("无法连接 Harness 陪读插件，请确认桌面版已启动。") from None

    def _check_current(self):
        if self._client is None or self._descriptor is None:
            raise HarnessDesktopError("尚未连接 Harness 桌面版，请先连接并选择目标聊天。")
        try:
            current = _read_descriptor()
        except HarnessDesktopError:
            self._clear()
            raise
        if current != self._descriptor:
            self._clear()
            raise HarnessDesktopError("Harness 陪读插件已重启，请重新连接并选择目标聊天。")

    def _request(self, method, path, payload=None, *, sending=False):
        self._check_current()
        body = None if payload is None else _json_bytes(payload)
        error_unknown = "Harness 未确认接收，不会自动重发，请检查目标聊天。"
        try:
            arguments = {}
            if body is not None:
                arguments.update(content=body, headers={"Content-Type": "application/json"})
            with self._client.stream(method, path, **arguments) as response:
                status = response.status_code
                # Reject all redirects, never send the dedicated token elsewhere.
                if 300 <= status < 400:
                    raise HarnessDesktopError(error_unknown if sending else "Harness 陪读插件返回异常跳转，已停止连接。")
                if status in (401, 403):
                    raise HarnessDesktopError(error_unknown if sending else "Harness 陪读插件拒绝授权，或目标聊天未授权，请重新连接。")
                if status != 200:
                    raise HarnessDesktopError(error_unknown if sending else "Harness 陪读插件请求失败，请检查插件状态。")
                encoding = response.headers.get("Content-Encoding", "").lower()
                if encoding not in ("", "identity"):
                    raise ValueError
                length = response.headers.get("Content-Length")
                if length is not None and not 0 <= int(length) <= _MAX_RESPONSE:
                    raise ValueError
                data = bytearray()
                for chunk in response.iter_raw(chunk_size=64 * 1024):
                    if len(data) + len(chunk) > _MAX_RESPONSE:
                        raise ValueError
                    data.extend(chunk)
                value = json.loads(data)
                if not isinstance(value, dict):
                    raise ValueError
                return value
        except HarnessDesktopError:
            raise
        except (httpx.HTTPError, OSError, ValueError, UnicodeError):
            raise HarnessDesktopError(error_unknown if sending else "Harness 陪读插件响应无效或连接超时，请重新连接。") from None

    def list_targets(self):
        """Return only IDs and titles; an invalid reply never preserves stale targets."""
        with self._lock:
            try:
                value = self._request("GET", "/v1/sessions")
                items = value.get("items")
                if not isinstance(items, list):
                    raise HarnessDesktopError("Harness 聊天列表格式不兼容，请检查插件版本。")
                targets = {}
                for item in items:
                    if not isinstance(item, dict) or not _valid_id(item.get("id")):
                        raise HarnessDesktopError("Harness 聊天列表格式不兼容，请检查插件版本。")
                    session_id = item["id"]
                    title = item.get("title")
                    if session_id in targets or not isinstance(title, str):
                        raise HarnessDesktopError("Harness 聊天列表格式不兼容，请检查插件版本。")
                    # Do not expose control characters or giant titles to the UI.
                    title = " ".join("".join(char if char.isprintable() else " " for char in title).split())
                    targets[session_id] = title[:180] or "未命名聊天 · " + session_id[-20:]
                self._targets = targets
                if self._bound not in targets:
                    self._bound = None
                return list(targets.items())
            except HarnessDesktopError:
                self._clear()
                raise

    def bind(self, target_id):
        """Only a user-selected target appearing in our last authenticated list."""
        with self._lock:
            self._check_current()
            self._bound = None
            if not _valid_id(target_id) or target_id not in self._targets:
                raise HarnessDesktopError("请选择本次连接中已列出的 Harness 目标聊天。")
            result = self._request("POST", "/v1/bind", {"id": target_id})
            if result.get("ok") is not True:
                raise HarnessDesktopError("Harness 未确认目标聊天授权，请重新选择。")
            self._bound = target_id
            return True

    def send(self, target_id, text, style="balanced"):
        """Send once to the explicitly bound target; never auto-reconnect/retry."""
        with self._lock:
            self._check_current()
            if (not _valid_id(target_id) or target_id not in self._targets
                    or target_id != self._bound):
                raise HarnessDesktopError("目标聊天尚未绑定或已变更，请重新选择并授权。")
            if not isinstance(text, str) or not text.strip() or "\0" in text:
                raise HarnessDesktopError("没有可发送的文字。")
            if not isinstance(style, str) or style not in _STYLE_IDS:
                raise HarnessDesktopError("未知的陪读风格，请重新选择。")
            payload = {"id": target_id, "text": text, "style": style}
            _json_bytes(payload)
            try:
                result = self._request("POST", "/v1/send", payload, sending=True)
                receipt = result.get("receipt")
                if not _valid_id(receipt):
                    raise HarnessDesktopError("Harness 未确认接收，不会自动重发，请检查目标聊天。")
                return receipt
            except HarnessDesktopError:
                # An ambiguous send must not silently continue into a new target.
                self._bound = None
                raise

    def _check_checkpoint_target(self, target_id):
        self._check_current()
        if not self._supports_checkpoints:
            raise HarnessDesktopVersionError(
                "当前 Harness 陪读插件不支持课堂总结回传，请从系统托盘退出 Harness 后点击「首次准备 / 更新」。")
        if not _valid_id(target_id) or target_id not in self._targets or target_id != self._bound:
            raise HarnessDesktopError("目标聊天尚未绑定或已变更，请重新选择并授权。")

    def send_checkpoint(self, target_id, transcript_text, checkpoint_id, checkpoint_start,
                        checkpoint_end, checkpoint_text, style="balanced", *, kind="stage"):
        """Submit exactly once; the scoped plugin builds the trusted checkpoint prompt."""
        with self._lock:
            self._check_checkpoint_target(target_id)
            if (not _valid_checkpoint_id(checkpoint_id)
                    or not _valid_checkpoint_time(checkpoint_start, checkpoint_end)
                    or not isinstance(transcript_text, str) or "\0" in transcript_text
                    or not isinstance(checkpoint_text, str) or not checkpoint_text.strip() or "\0" in checkpoint_text
                    or not isinstance(style, str) or style not in _STYLE_IDS
                    or kind not in ("stage", "final")):
                raise HarnessDesktopError("课堂总结资料或时间段无效。")
            payload = {"id": target_id, "text": transcript_text, "checkpointId": checkpoint_id,
                       "start": checkpoint_start, "end": checkpoint_end, "checkpointText": checkpoint_text,
                       "style": style, "kind": kind}
            _json_bytes(payload)
            try:
                result = self._request("POST", "/v1/checkpoint/send", payload, sending=True)
                receipt = result.get("receipt")
                if not _valid_id(receipt) or len(receipt) > 128:
                    raise HarnessDesktopError("Harness 未确认接收课堂总结请求，不会自动重发。")
                return receipt
            except HarnessDesktopError:
                self._bound = None
                raise

    def read_checkpoint(self, target_id, request_receipt, checkpoint_id, cancel_event, *, timeout=180.0):
        """Read only the exact, finished assistant summary returned by the bridge."""
        if (not _valid_checkpoint_id(checkpoint_id) or not _valid_id(request_receipt)
                or len(request_receipt) > 128 or not math.isfinite(timeout) or timeout <= 0):
            raise HarnessDesktopError("课堂总结请求标识无效。")
        payload = {"id": target_id, "receipt": request_receipt, "checkpointId": checkpoint_id}
        deadline = time.monotonic() + timeout
        while not cancel_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # Release the connection lock while waiting; live translation
            # submissions must be able to continue between result queries.
            with self._lock:
                self._check_checkpoint_target(target_id)
                result = self._request("POST", "/v1/checkpoint/result", payload)
            if cancel_event.is_set():
                break
            if result.get("status") == "complete":
                text = result.get("text")
                if (set(result) != {"status", "text"} or not isinstance(text, str)
                        or not text.strip() or "\0" in text or len(text.encode("utf-8")) > 64 * 1024):
                    raise HarnessDesktopError("Harness 返回的课堂总结格式无效。")
                return text.strip()
            if result != {"status": "pending"}:
                raise HarnessDesktopError("Harness 未能确认该课堂总结完成，请保留原始转写。")
            cancel_event.wait(min(0.5, max(0.0, deadline - time.monotonic())))
        # A result query is read-only and bounded by the plugin's own lifetime.
        # On cancellation the local UI need not wait on any provider-side call.
        raise HarnessDesktopError("已停止等待 Harness 课堂总结。" if cancel_event.is_set()
                                  else "等待 Harness 课堂总结超时，请保留原始转写。")

    def install_and_start(self):
        """User-confirmed installation ONLY; return connected target list.

        This never force-quits a running application, modifies a private DSH
        manifest, removes a plugin, or disables compatibility checks.
        """
        with self._lock:
            self._clear()
            availability = discover()
            if not availability.executable or not availability.cli:
                raise HarnessDesktopError("未找到官方 Harness 桌面版内置命令，请安装或更新官方客户端。")
            if availability.desktop_running is not False:
                raise HarnessDesktopError("请先在右下角系统托盘彻底退出 DeepSeek Harness（不要只关闭窗口），确认后再安装。")
            # The user-visible OS environment value can change while this
            # process is open. Never write to a stale Desktop profile.
            if _home_environment_changed():
                raise HarnessDesktopError("Harness 数据目录的 Windows 环境设置已变更，请重启课畔后再进行首次准备。")
            package = _plugin_path()
            # Recheck at the last possible point before the official write.
            if _desktop_process_running() is not False:
                raise HarnessDesktopError("Harness 桌面版仍在运行，请先从右下角系统托盘退出后重试。")
            installed = _plugin_install_state(availability.cli)
            if _desktop_process_running() is not False:
                raise HarnessDesktopError("Harness 桌面版仍在运行，请先从右下角系统托盘退出后重试。")
            if installed is not None and installed.version == _PLUGIN_VERSION:
                # Retain an already current installation.
                install_status = "already-installed"
            else:
                if installed is not None and not installed.own_legacy:
                    raise HarnessDesktopVersionError(
                        "已存在来源未知或其他版本的 Harness 陪读插件，为保护现有配置不会自动覆盖。请在 Harness 的「插件」页核对并手动更新。"
                    )
                staged_package = _stage_plugin(package)
                if _desktop_process_running() is not False:
                    raise HarnessDesktopError("Harness 桌面版仍在运行，请先从右下角系统托盘退出后重试。")
                install_status = _install_bundle(availability.cli, staged_package)
                # Confirm the official command actually changed the version;
                # a successful no-op must not be announced as an upgrade.
                verified = _plugin_install_state(availability.cli)
                if verified is None or verified.version != _PLUGIN_VERSION:
                    raise HarnessDesktopVersionError(
                        "尚未确认 Harness 陪读插件是否已更新到新版。请在 Harness 的「插件」页检查安装状态，不要重复安装。"
                    )
            _start_desktop(availability.executable)
            deadline = time.monotonic() + _READY_TIMEOUT
            while time.monotonic() < deadline:
                try:
                    return self._connect(timeout=min(2.0, max(0.1, deadline - time.monotonic())))
                except HarnessDesktopVersionError:
                    raise
                except HarnessDesktopError:
                    time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
            if install_status == "already-installed":
                raise HarnessDesktopError(
                    "陪读插件已安装但尚未就绪。请在 Harness 的「插件」页启用课畔桥接，再回到本软件点击连接。"
                )
            raise HarnessDesktopError(
                "陪读插件安装命令已完成，但未检测到桥接就绪。请在 Harness 的「插件」页确认课畔桥接已启用，必要时重新打开 Harness 后再连接。"
            )


def _plugin_path():
    """Only the one app-shipped artifact, no user-supplied package spec."""
    roots = []
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        roots.append(Path(frozen_root))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).parent)
    roots.append(Path(__file__).resolve().parents[1])
    for root in roots:
        path = root / _PLUGIN_RESOURCE
        if path.is_file() and not path.is_symlink():
            return path.resolve()
    raise HarnessDesktopError("本软件缺少随附的 Harness 陪读插件安装包，请重新下载安装课畔。")


def _stage_plugin(package):
    """Validate the bundled archive and retain a content-addressed local copy.

    The installed DSH dependency may retain a file: URI, so never install
    directly from a PyInstaller temporary extraction directory.
    """
    try:
        with Path(package).open("rb") as reader:
            data = reader.read(_MAX_PACKAGE + 1)
        if not data or len(data) > _MAX_PACKAGE:
            raise ValueError
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            expected = {"package/package.json", "package/index.js", "package/discovery.js",
                        "package/cordis.patch.yml", "package/README.md"}
            # Source-built GPL package may also contain its license notice.
            allowed = expected | {"package/LICENSE"}
            seen = set()
            total_size = 0
            for member in archive:
                if member.name == "package" and member.isdir():
                    continue
                if not member.isfile() or member.name not in allowed or member.name in seen:
                    raise ValueError
                seen.add(member.name)
                total_size += member.size
                if total_size > _MAX_PACKAGE:
                    raise ValueError
            if not expected.issubset(seen):
                raise ValueError
            entry = archive.getmember("package/package.json")
            if not entry.isfile() or entry.size > 64 * 1024:
                raise ValueError
            with archive.extractfile(entry) as manifest_reader:
                manifest = json.load(manifest_reader)
            if (not isinstance(manifest, dict) or manifest.get("name") != _PLUGIN_NAME
                    or manifest.get("version") != _PLUGIN_VERSION or manifest.get("main") != "./index.js"
                    or manifest.get("dsh") != {"bundle": {"patch": "./cordis.patch.yml"}}
                    or manifest.get("engines") != {"dsh": _SUPPORTED_DSH}
                    or any(manifest.get(key) for key in (
                        "scripts", "dependencies", "optionalDependencies", "peerDependencies", "bundledDependencies",
                    ))):
                raise ValueError
        digest = hashlib.sha256(data).hexdigest()
        directory = _discovery_path().parent / "plugins"
        if directory.is_symlink():
            raise ValueError
        directory.mkdir(parents=True, exist_ok=True)
        staged = directory / f"{_PLUGIN_NAME}-{_PLUGIN_VERSION}-{digest}.tgz"
        if staged.is_symlink():
            raise ValueError
        if staged.exists():
            with staged.open("rb") as reader:
                if reader.read(_MAX_PACKAGE + 1) != data:
                    raise ValueError
            return staged
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=directory, delete=False, suffix=".tmp") as writer:
                tmp = Path(writer.name)
                writer.write(data)
            os.replace(tmp, staged)
        finally:
            if tmp is not None and tmp.exists():
                tmp.unlink()
        return staged
    except (OSError, tarfile.TarError, KeyError, ValueError, TypeError, UnicodeError):
        raise HarnessDesktopError("课畔陪读插件安装包损坏或无法保存，请重新下载安装本软件。") from None


def _run_cli(cli, *, package=None):
    """Run a fixed official list/add action through the bundled Windows CLI."""
    if os.name != "nt" or not Path(cli).is_file() or (package is not None and not Path(package).is_file()):
        raise HarnessDesktopError("未找到 Windows Harness 插件安装组件。")
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    cmd = Path(root) / "System32" / "cmd.exe" if root else None
    if cmd is None or not cmd.is_file():
        raise HarnessDesktopError("Windows 命令组件不可用，请检查系统环境，或手动在 Harness 的「插件」页安装。")
    env = os.environ.copy()
    env["LESSONSCRIBE_DSH_CLI"] = str(Path(cli).resolve())
    if package is not None:
        env["LESSONSCRIBE_DSH_PACKAGE"] = str(Path(package).resolve())
    env["NO_COLOR"] = "1"
    # Explicitly disable AutoRun and delayed expansion. CLI and package paths
    # are passed via environment variables to preserve spaces and avoid
    # concatenating untrusted path text into the fixed cmd command.
    arguments = ('add "%LESSONSCRIBE_DSH_PACKAGE%"' if package is not None
                 else 'list --depth 0 --json lessonscribe-harness-bridge')
    command = ('"' + str(cmd) + '" /d /v:off /s /c '
               '""%LESSONSCRIBE_DSH_CLI%" plugin --profile desktop ' + arguments + '"')
    try:
        result = subprocess.run(
            command, executable=str(cmd), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=_INSTALL_TIMEOUT if package is not None else 15, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise HarnessDesktopError("Harness 插件安装超时，请先到官方客户端的「插件」页查看状态，不要直接重复安装。") from None
    except (OSError, subprocess.SubprocessError):
        raise HarnessDesktopError("无法执行 Harness 官方插件安装命令，请手动在 Harness 的「插件」页安装。") from None
    return result


def _raise_install_error(result):
    # CLI diagnostics may contain personal paths; do not display or persist.
    output = result.stdout.decode("utf-8", errors="replace").casefold()
    if ("incompatible-version" in output or "engines.dsh" in output
            or "not compatible" in output or "incompatible" in output
            or "不兼容" in output):
        raise HarnessDesktopError("当前 Harness 版本与课畔陪读插件不兼容，请更新至支持的版本。")
    if ("not initialized" in output or "not been initialized" in output or "initialize its profile" in output
            or "initialize" in output and "desktop profile" in output
            or "未初始化" in output):
        raise HarnessDesktopError("Harness 桌面版尚未初始化，请先打开官方客户端完成首次启动，再从右下角系统托盘退出后重试。")
    raise HarnessDesktopError(
        "Harness 官方插件安装未完成。请检查版本和网络，或在 Harness 的「插件」页查看安装状态后重试。"
    )


@dataclass(frozen=True)
class _InstalledPlugin:
    version: str
    own_legacy: bool = False


def _is_own_legacy(profile, entry):
    """Confirm the CLI's local-file dependency points at an exact staged prior release.

    We use only profile location metadata from the official CLI, and read the
    archive in LessonScribe's own directory, not any private Harness files.
    """
    version = entry.get("version")
    if not isinstance(version, str) or entry.get("from") != _PLUGIN_NAME:
        return False
    digest = _LEGACY_RELEASE_SHA256.get(version)
    if digest is None:
        return False
    resolved = entry.get("resolved")
    profile_path = profile.get("path")
    if not isinstance(resolved, str) or not resolved.startswith("file:") or not isinstance(profile_path, str):
        return False
    try:
        source = Path(resolved[len("file:"):])
        root = Path(profile_path)
        if not source.is_absolute():
            if not root.is_absolute():
                return False
            source = root / source
        directory = _discovery_path().parent / "plugins"
        expected = directory / f"{_PLUGIN_NAME}-{version}-{digest}.tgz"
        if (directory.is_symlink() or expected.is_symlink() or not expected.is_file()
                or source.resolve() != expected.resolve()):
            return False
        with expected.open("rb") as reader:
            data = reader.read(_MAX_PACKAGE + 1)
        return len(data) <= _MAX_PACKAGE and hashlib.sha256(data).hexdigest() == digest
    except (OSError, ValueError, TypeError, RuntimeError, HarnessDesktopError):
        return False


def _plugin_install_state(cli):
    """Ask pnpm's supported filtered list command; no direct DSH file reads."""
    result = _run_cli(cli)
    if result.returncode != 0:
        _raise_install_error(result)
    try:
        if len(result.stdout) > _MAX_RESPONSE:
            raise ValueError
        profiles = json.loads(result.stdout)
        if not isinstance(profiles, list):
            raise ValueError
        found = None
        for profile in profiles:
            if not isinstance(profile, dict):
                raise ValueError
            for key in ("dependencies", "devDependencies", "optionalDependencies"):
                dependencies = profile.get(key, {})
                if not isinstance(dependencies, dict):
                    raise ValueError
                if _PLUGIN_NAME not in dependencies:
                    continue
                entry = dependencies[_PLUGIN_NAME]
                if (found is not None or not isinstance(entry, dict)
                        or not isinstance(entry.get("version"), str) or not entry["version"]):
                    raise ValueError
                found = _InstalledPlugin(entry["version"], _is_own_legacy(profile, entry))
        return found
    except (ValueError, UnicodeError):
        raise HarnessDesktopError("无法确认 Harness 插件的安装状态，已停止安装以免覆盖现有插件。请在 Harness 的「插件」页查看确认。") from None


def _install_bundle(cli, package):
    result = _run_cli(cli, package=package)
    if result.returncode == 0:
        return "installed"
    output = result.stdout.decode("utf-8", errors="replace").casefold()
    if "already-installed" in output or "already installed" in output:
        return "already-installed"
    _raise_install_error(result)


def _start_desktop(executable):
    """Launch the real, visible official desktop application; retain no ownership."""
    try:
        subprocess.Popen(
            [executable], cwd=str(Path(executable).parent),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise HarnessDesktopError("陪读插件安装命令已完成，但无法自动启动 Harness，请手动打开 Harness 桌面版后再点击连接。") from None


def install_and_start():
    """Convenience function for asynchronous explicitly-confirmed UI actions."""
    connection = DesktopConnection()
    return connection, connection.install_and_start()


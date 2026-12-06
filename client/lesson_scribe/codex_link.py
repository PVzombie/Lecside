"""Opt-in Codex adapter for a user's own, explicitly selected chat.

Discover the installed Codex desktop CLI, list thread metadata through the
documented app-server protocol, and queue a message through the CLI. Read
completed checkpoint answers only from the explicitly selected chat. The
adapter never opens a transcript, reads credentials, chooses a chat for the
user, or sends a message while discovering/listing targets.
"""

import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time

from . import __version__


_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_RECEIPT = re.compile(rf"\bQueued message ({_UUID}) for thread ({_UUID})\.", re.IGNORECASE)
_COMMAND_LIMIT = 32767
_LIST_TIMEOUT = 8.0
_QUEUE_TIMEOUT = 15
_LIST_LIMIT = 100
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CHECKPOINT_UUID4 = re.compile(r"(?:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}|[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15})")
_CHECKPOINT_PAGE_SIZE = 12
_CHECKPOINT_MAX_PAGES = 3
_CHECKPOINT_POLL_INTERVAL = 3.0
_CHECKPOINT_MAX_TEXT = 40_000
_CHECKPOINT_MAX_TIMEOUT = 180.0


class CodexLinkError(RuntimeError):
    """A user-facing, sanitized connection or delivery error."""


class _CheckpointRpcUnavailable(CodexLinkError):
    """First read failed; another local app-server transport may work."""


def _find_executable():
    # Use a real executable, not a .bat/.cmd shim: on Windows a batch file
    # can invoke cmd's quoting rules even when shell=False is requested.
    on_path = shutil.which("codex.exe")
    if on_path and Path(on_path).is_file():
        return os.path.abspath(on_path)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        install = Path(local) / "OpenAI" / "Codex" / "bin"
        candidates = []
        try:
            for path in install.glob("*/codex.exe"):
                try:
                    if path.is_file():
                        candidates.append((path.stat().st_mtime_ns, str(path)))
                except OSError:
                    continue
        except OSError:
            pass
        if candidates:
            return os.path.abspath(max(candidates)[1])
    return None


def discover():
    """Return (Chinese status, executable path or None), without starting Codex."""
    path = _find_executable()
    if path:
        return "已检测到 Codex，请选择目标聊天", path
    return "未检测到 Codex，请先安装并登录 Codex 桌面版", None


def _require_executable():
    path = _find_executable()
    if not path:
        raise CodexLinkError("未检测到 Codex，请先安装并登录 Codex 桌面版。")
    return path


class _RpcConnection:
    """A short-lived child app-server connection; no thread/turn write calls."""

    def __init__(self, command):
        self.command = command
        self.process = None
        self.events = queue.Queue()
        self.reader = None
        self.next_id = 0

    def __enter__(self):
        try:
            self.process = subprocess.Popen(
                self.command, shell=False, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=_CREATE_NO_WINDOW,
            )
        except OSError:
            raise CodexLinkError("无法连接 Codex 聊天列表。") from None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        return self

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    event = json.loads(line)
                except (ValueError, TypeError):
                    continue
                # The only RPC messages needed here are responses; ignore
                # notifications and other server requests, including turns.
                if isinstance(event, dict) and "id" in event and ("result" in event or "error" in event):
                    self.events.put(event)
        except (OSError, ValueError):
            pass
        finally:
            self.events.put(None)

    def _write(self, method, params, request_id=None):
        message = {"method": method}
        if params is not None:
            message["params"] = params
        if request_id is not None:
            message["id"] = request_id
        try:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise CodexLinkError("无法连接 Codex 聊天列表。") from None

    def request(self, method, params, deadline, *, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            raise CodexLinkError("已取消读取 Codex 课堂总结。")
        self.next_id += 1
        request_id = self.next_id
        self._write(method, params, request_id)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise CodexLinkError("已取消读取 Codex 课堂总结。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexLinkError("读取 Codex 聊天列表超时。")
            try:
                event = self.events.get(timeout=remaining if cancel_event is None else min(remaining, 0.2))
            except queue.Empty:
                if cancel_event is not None:
                    continue
                raise CodexLinkError("读取 Codex 聊天列表超时。") from None
            if event is None:
                raise CodexLinkError("Codex 聊天连接已关闭。")
            if event.get("id") != request_id:
                continue
            if "error" in event or not isinstance(event.get("result"), dict):
                # Don't forward raw server errors: they may contain account or
                # filesystem details and this app does not need them.
                raise CodexLinkError("当前 Codex 版本无法读取聊天列表，请尝试手动绑定聊天编号。")
            return event["result"]

    def notify(self, method):
        self._write(method, None)

    def __exit__(self, *_):
        if self.process is None:
            return
        # Only close the child process we created (the stdio server or proxy),
        # never the user's running Codex daemon or desktop process.
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
                self.process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.reader is not None:
            self.reader.join(timeout=0.5)
        # A stuck reader must not block the GUI. The child has already been
        # stopped; close only after the reader has relinquished its handle.
        if self.reader is None or not self.reader.is_alive():
            try:
                if self.process.stdout is not None:
                    self.process.stdout.close()
            except (OSError, ValueError):
                pass


def _metadata_targets(response):
    data = response.get("data")
    if not isinstance(data, list):
        raise CodexLinkError("Codex 聊天列表格式不兼容，请手动绑定聊天编号。")
    targets = []
    seen = set()
    for item in data:
        if not isinstance(item, dict) or item.get("ephemeral") or item.get("agentRole") or item.get("parentThreadId"):
            continue
        identifier = item.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(_UUID, identifier, re.IGNORECASE):
            continue
        identifier = identifier.lower()
        if identifier in seen:
            continue
        seen.add(identifier)
        # Use the saved display title only. Never read/derive a title from
        # preview, turns, cwd, git info, paths or any transcript field.
        title = item.get("name") or item.get("title")
        if not isinstance(title, str):
            title = ""
        title = " ".join(title.split())[:160]
        targets.append((identifier, title or f"未命名聊天 · {identifier[:8]}"))
    return targets


def _list_from_command(command):
    deadline = time.monotonic() + _LIST_TIMEOUT
    with _RpcConnection(command) as rpc:
        rpc.request("initialize", {
            "clientInfo": {"name": "lessonscribe", "title": "课畔", "version": __version__},
        }, deadline)
        rpc.notify("initialized")
        # Indexed metadata from the current account, not full chat history.
        result = rpc.request("thread/list", {
            "limit": _LIST_LIMIT, "archived": False,
            "currentAccountOnly": True, "useStateDbOnly": True,
        }, deadline)
        return _metadata_targets(result)


def list_targets():
    """Return at most 100 recent local chat metadata pairs (UUID, title).

    No network model request or message delivery is made; on an unsupported
    installation callers can present a manual UUID entry field.
    """
    executable = _require_executable()
    # Desktop versions that expose a running app-server daemon can reuse it.
    # Older standalone CLI installations can serve metadata over stdio.
    for command in ([executable, "app-server", "proxy"],
                    [executable, "app-server", "--listen", "stdio://"]):
        try:
            return _list_from_command(command)
        except CodexLinkError:
            continue
    raise CodexLinkError("无法读取 Codex 聊天列表。请打开并登录 Codex，或手动填写目标聊天编号。")


def _matching_receipt(output, thread_id):
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    for queue_id, target_id in _RECEIPT.findall(output or ""):
        if target_id.lower() == thread_id:
            return queue_id.lower()
    return None


def is_valid_target(target_id):
    """A target is a single explicit chat UUID, never a title or latest chat."""
    return isinstance(target_id, str) and bool(re.fullmatch(_UUID, target_id, re.IGNORECASE))


def send(target_id, text):
    """Queue one message for the selected chat; return a clear acceptance receipt.

    A receipt acknowledges queue acceptance, not completed translation. An
    uncertain result is never retried automatically (duplicates would be unsafe).
    """
    if not is_valid_target(target_id):
        raise CodexLinkError("请选择目标 Codex 聊天，或填写有效的聊天编号。")
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        raise CodexLinkError("没有可以发送的有效转写内容。")
    target_id = target_id.lower()
    executable = _require_executable()
    command = [executable, "queue", "--thread", target_id, "--message", text, "--resume"]
    try:
        units = len(subprocess.list2cmdline(command).encode("utf-16-le")) // 2 + 1
        if units > _COMMAND_LIMIT:
            raise CodexLinkError("这段转写内容太长，请分段发送。")
        result = subprocess.run(
            command, shell=False, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=_QUEUE_TIMEOUT, creationflags=_CREATE_NO_WINDOW,
        )
        outputs = (result.stdout, result.stderr)
    except subprocess.TimeoutExpired as error:
        # A --resume attempt can time out after queue acceptance. Honor an
        # existing matching receipt and never queue this segment twice.
        outputs = (error.stdout, error.stderr)
    except (OSError, UnicodeError, ValueError):
        raise CodexLinkError("无法连接 Codex。请检查安装和目标聊天。") from None
    for output in outputs:
        receipt = _matching_receipt(output, target_id)
        if receipt:
            return f"Codex 已收件（非译文完成）· 编号 {receipt[:8]}"
    raise CodexLinkError("Codex 未确认收件，请核对目标聊天；不会自动重复发送。")


def _checkpoint_markers(checkpoint_id):
    if not isinstance(checkpoint_id, str) or not _CHECKPOINT_UUID4.fullmatch(checkpoint_id):
        raise CodexLinkError("课堂总结编号无效。")
    prefix = f"[[LESSONSCRIBE_SUMMARY_{checkpoint_id}_"
    return prefix + "BEGIN]]", prefix + "END]]"


def _matching_checkpoint_turn(turn, request_text):
    if not isinstance(turn, dict) or not isinstance(turn.get("items"), list):
        raise CodexLinkError("Codex 课堂总结历史格式不兼容。")
    if turn.get("itemsView", "full") != "full" or any(not isinstance(item, dict) for item in turn["items"]):
        raise CodexLinkError("Codex 课堂总结历史不完整。")
    requests = [item for item in turn["items"] if item.get("type") == "userMessage"]
    matches = []
    for request in requests:
        content = request.get("content")
        if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                and content[0].get("type") == "text" and content[0].get("text") == request_text):
            matches.append(request)
    if matches and len(requests) != 1:
        raise CodexLinkError("Codex 总结请求与其他消息混在同一轮次，无法核对。")
    return bool(matches)


def _completed_checkpoint_answer(turn, markers):
    status = turn.get("status")
    if status == "inProgress":
        return None
    if status != "completed":
        raise CodexLinkError("Codex 课堂总结未正常完成。")
    items = turn["items"]
    user_index = next(index for index, item in enumerate(items) if item.get("type") == "userMessage")
    assistant = [item for item in items[user_index + 1:] if item.get("type") == "agentMessage"]
    # Legacy providers may leave the phase unset. Only the terminal item in a
    # completed turn can then be treated as a final answer. Never use tool or
    # reasoning output or an intermediate agent message.
    if not assistant:
        raise CodexLinkError("Codex 未返回唯一的最终课堂总结。")
    final = assistant[-1]
    phase = final.get("phase")
    final_count = sum(item.get("phase") == "final_answer" for item in assistant)
    if not (phase == "final_answer" and final_count == 1
            or phase is None and final_count == 0 and items[-1] is final):
        raise CodexLinkError("Codex 未返回最终课堂总结。")
    text = final.get("text")
    begin, end = markers
    if not isinstance(text, str) or "\0" in text or len(text) > _CHECKPOINT_MAX_TEXT:
        raise CodexLinkError("Codex 课堂总结格式或长度无效。")
    content = text.strip()
    lines = content.splitlines()
    begin_index = next((index for index, line in enumerate(lines) if line.strip() == begin), None)
    if (begin_index is None or lines[-1].strip() != end
            or content.count(begin) != 1 or content.count(end) != 1):
        raise CodexLinkError("Codex 最终回答的课堂总结编号不匹配。")
    # The normal translation can precede the checkpoint. Persist only the
    # content between the standalone, uniquely matched marker lines.
    body = "\n".join(lines[begin_index + 1:-1]).strip()
    if not body:
        raise CodexLinkError("Codex 未返回课堂总结正文。")
    return body


def _checkpoint_read_deadline(cancel_event, deadline):
    if cancel_event.is_set():
        raise CodexLinkError("已取消读取 Codex 课堂总结。")
    now = time.monotonic()
    if now >= deadline:
        raise CodexLinkError("等待 Codex 课堂总结超时，请在原聊天核对。")
    return min(deadline, now + _LIST_TIMEOUT)


def _read_checkpoint_from_command(command, target_id, request_text, markers, cancel_event, deadline):
    received_page = False
    try:
        with _RpcConnection(command) as rpc:
            rpc.request("initialize", {
                "clientInfo": {"name": "lessonscribe", "title": "课畔", "version": __version__},
            }, _checkpoint_read_deadline(cancel_event, deadline), cancel_event=cancel_event)
            rpc.notify("initialized")
            while True:
                matching_turn = None
                cursor = None
                seen_cursors = set()
                for _ in range(_CHECKPOINT_MAX_PAGES):
                    params = {"threadId": target_id, "limit": _CHECKPOINT_PAGE_SIZE,
                              "sortDirection": "desc", "itemsView": "full"}
                    if cursor is not None:
                        params["cursor"] = cursor
                    try:
                        page = rpc.request("thread/turns/list", params,
                                           _checkpoint_read_deadline(cancel_event, deadline), cancel_event=cancel_event)
                    except CodexLinkError:
                        _checkpoint_read_deadline(cancel_event, deadline)
                        raise CodexLinkError("读取 Codex 课堂总结失败，请在原聊天查看。") from None
                    received_page = True
                    turns = page.get("data") if isinstance(page, dict) else None
                    if not isinstance(turns, list) or len(turns) > _CHECKPOINT_PAGE_SIZE:
                        raise CodexLinkError("Codex 课堂总结历史格式不兼容。")
                    for turn in turns:
                        if _matching_checkpoint_turn(turn, request_text):
                            if matching_turn is not None:
                                raise CodexLinkError("发现多条相同的 Codex 课堂总结请求，无法核对。")
                            matching_turn = turn
                    cursor = page.get("nextCursor")
                    if cursor is None:
                        break
                    if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                        raise CodexLinkError("Codex 课堂总结历史分页异常。")
                    seen_cursors.add(cursor)
                _checkpoint_read_deadline(cancel_event, deadline)
                if matching_turn is not None:
                    answer = _completed_checkpoint_answer(matching_turn, markers)
                    if answer is not None:
                        _checkpoint_read_deadline(cancel_event, deadline)
                        return answer
                # Read-only polling only. Nothing is resumed, queued or retried.
                cancel_event.wait(min(_CHECKPOINT_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
    except CodexLinkError:
        # Fall back between read-only transports only before obtaining history.
        # A malformed/ambiguous completed answer is never accepted via a retry.
        if received_page or cancel_event.is_set() or time.monotonic() >= deadline:
            raise
        raise _CheckpointRpcUnavailable("无法通过此 Codex 连接读取课堂总结。") from None


def read_checkpoint(target_id, request_text, checkpoint_id, cancel_event, *, timeout=180.0):
    """Return only a verified, completed summary for one exact sent request."""
    if not is_valid_target(target_id):
        raise CodexLinkError("请选择明确绑定的 Codex 聊天。")
    if not isinstance(request_text, str) or not request_text.strip() or "\0" in request_text:
        raise CodexLinkError("课堂总结请求无效。")
    markers = _checkpoint_markers(checkpoint_id)
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0
            or isinstance(timeout, float) and not math.isfinite(timeout)):
        raise CodexLinkError("课堂总结读取期限无效。")
    deadline = time.monotonic() + min(timeout, _CHECKPOINT_MAX_TIMEOUT)
    _checkpoint_read_deadline(cancel_event, deadline)
    executable = _require_executable()
    target_id = target_id.lower()
    for command in ([executable, "app-server", "proxy"],
                    [executable, "app-server", "--listen", "stdio://"]):
        _checkpoint_read_deadline(cancel_event, deadline)
        try:
            return _read_checkpoint_from_command(command, target_id, request_text, markers, cancel_event, deadline)
        except _CheckpointRpcUnavailable:
            continue
    raise CodexLinkError("当前 Codex 连接或版本不支持读取课堂总结，请在原聊天查看。")

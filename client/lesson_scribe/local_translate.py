"""Offline English → Simplified Chinese via Microsoft Edge's Translator API.

No external translation endpoint is used. A private Edge profile loads the
browser's on-device language pack. Preparation is a visible, user-initiated
action; ordinary translation never downloads a language pack or falls back
to a cloud provider.
"""

import atexit
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import secrets
import shutil
import subprocess
import threading
import time
from . import runtime_paths


class LocalTranslationError(RuntimeError):
    """Safe, Chinese diagnostic for the UI (never includes lecture content)."""


_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()
_WORKER = None
_GENERATION = 0
_SHUTTING_DOWN = False
_MAX_TEXT_BYTES = 128 * 1024
_MAX_RESPONSE_BYTES = 1024 * 1024

STATUS_AVAILABLE = "已就绪 · Edge 本地翻译（英→简中）"
STATUS_DOWNLOADABLE = "已检测到 Edge · 首次准备时检查并下载语言包"
STATUS_DOWNLOADING = "语言包下载中 · 请完成首次准备"
STATUS_NEEDS_ENABLE = "已下载语言包 · 点击准备以启用本地翻译助手"
STATUS_STARTING = "等待启用 · 请在本地翻译助手窗口确认"
_STATUS = {
    "available": STATUS_AVAILABLE,
    "downloadable": STATUS_DOWNLOADABLE,
    "downloading": STATUS_DOWNLOADING,
    "unavailable": "不可用 · 当前 Edge 不支持此语言翻译",
    "unsupported": "不可用 · 当前 Edge 未提供本地翻译 API，请更新 Edge",
    "failed": "连接失败 · 请重试或检查 Edge 本地模型设置",
}


def discover():
    """Locate Edge without opening or examining a user's normal profile."""
    candidates = []
    if os.name == "nt":
        try:
            import winreg

            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
                    try:
                        with winreg.OpenKey(
                            hive,
                            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe",
                            access=winreg.KEY_READ | view,
                        ) as key:
                            path, _ = winreg.QueryValueEx(key, "")
                            if isinstance(path, str):
                                candidates.append(Path(os.path.expandvars(path.strip('"'))))
                    except OSError:
                        pass
        except ImportError:
            pass
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if os.environ.get(base):
            candidates.append(Path(os.environ[base]) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    path = shutil.which("msedge.exe")
    if path:
        candidates.append(Path(path))
    for candidate in candidates:
        if candidate.is_file() and candidate.name.lower() == "msedge.exe":
            return str(candidate.resolve())
    return None


def _profile():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise LocalTranslationError("无法找到 Windows 应用数据目录。")
    path = runtime_paths.user_data_root() / "edge-local-translation"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise LocalTranslationError("无法创建 Edge 本地翻译专用目录。") from None
    return path


def _pack_exists(profile):
    """A downloaded language pack is not the same as an enabled session."""
    try:
        if (profile / ".lesson-scribe-reprepare").exists():
            return False
        # This is Edge's own *isolated* profile. Inspect only the model's
        # directory, never Preferences or the user's regular browser profile.
        return any(path.is_file() for path in
                   (profile / "EdgeTranslateKitLanguagePack" / "en-zh").glob("*/manifest.json"))
    except OSError:
        return False


def _browser_arguments(executable, profile, url, offline):
    arguments = [executable, "--user-data-dir=" + str(profile), "--no-first-run",
                 "--no-default-browser-check", "--disable-extensions", "--disable-sync",
                 "--disable-background-mode", "--app=" + url, "--window-size=720,560"]
    if offline:
        # Edge falsely reports DOWNLOADABLE after every fresh process on the
        # tested version. With an installed pack, a user click can load it
        # from disk even if browser networking cannot reach external hosts.
        arguments += ["--proxy-server=http://127.0.0.1:9",
                      "--proxy-bypass-list=127.0.0.1;localhost",
                      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                      "--disable-quic"]
    return arguments


def _make_job():
    """A private Windows job kills every owned helper child when we exit.

    The job handle is never inherited or shared with another Edge instance.
    """
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.ResumeThread.argtypes = (wintypes.HANDLE,)
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise OSError("cannot-create-private-job")
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel.CloseHandle(handle)
        raise OSError("cannot-protect-private-job")
    return kernel, handle


def _request_window_close(pid):
    """Gracefully close only windows owned by the exact new helper process."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.PostMessageW.restype = wintypes.BOOL

    @callback_type
    def visit(window, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid:
            user32.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user32.EnumWindows(visit, 0)


class _OwnedEdgeProcess:
    """Only this app-created process tree; not a name-based process search."""

    def __init__(self, kernel, job, process, pid):
        self._kernel = kernel
        self._job = job
        self._process = process
        self.pid = pid
        self.returncode = None
        self._guard = threading.RLock()

    @classmethod
    def launch(cls, arguments):
        if os.name != "nt":
            raise OSError("windows-only-local-translation")
        import _winapi

        kernel, job = _make_job()
        process = thread = None
        success = False
        try:
            # Containment is assigned before even the first instruction of Edge
            # can launch a renderer or background child. No untracked fallback.
            flags = 0x00000004 | getattr(subprocess, "CREATE_NO_WINDOW", 0)  # CREATE_SUSPENDED
            process, thread, pid, _ = _winapi.CreateProcess(
                arguments[0], subprocess.list2cmdline(arguments), None, None,
                False, flags, None, None, subprocess.STARTUPINFO())
            if not kernel.AssignProcessToJobObject(job, process):
                raise OSError("cannot-contain-private-edge")
            if kernel.ResumeThread(thread) == 0xFFFFFFFF:
                raise OSError("cannot-resume-private-edge")
            success = True
            return cls(kernel, job, process, pid)
        finally:
            if thread is not None:
                _winapi.CloseHandle(thread)
            if not success:
                # An unattached child is still suspended. Terminate only this
                # exact handle; never enumerate or stop regular Edge.
                if process is not None:
                    try:
                        _winapi.TerminateProcess(process, 1)
                    except OSError:
                        pass
                    finally:
                        _winapi.CloseHandle(process)
                kernel.CloseHandle(job)

    def poll(self):
        import _winapi

        with self._guard:
            if self._process is not None and self.returncode is None:
                if _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_OBJECT_0:
                    self.returncode = _winapi.GetExitCodeProcess(self._process)
            return self.returncode

    def close(self):
        import _winapi

        with self._guard:
            if self._job is None:
                return
            # Ask the helper's private window to close first so Edge can flush
            # its downloaded pack/profile. Closing the job then guarantees that
            # even children of an already exited main process cannot survive.
            try:
                if self.poll() is None:
                    _request_window_close(self.pid)
                    _winapi.WaitForSingleObject(self._process, 700)
            except (OSError, AttributeError):
                pass
            finally:
                self._kernel.CloseHandle(self._job)
                self._job = None
                if self._process is not None:
                    try:
                        _winapi.WaitForSingleObject(self._process, 1000)
                        self.returncode = _winapi.GetExitCodeProcess(self._process)
                    except OSError:
                        self.returncode = 1
                    finally:
                        _winapi.CloseHandle(self._process)
                        self._process = None


_WORKER_PAGE = """<!doctype html><html lang="zh"><head><meta charset="UTF-8"><title>课畔｜本地翻译助手</title>
<style>body{font-family:system-ui,"Microsoft YaHei UI",sans-serif;background:#f4f6fb;color:#141b2d;max-width:590px;margin:48px auto;padding:0 22px;line-height:1.8}
main{background:white;border:1px solid #e2e8f2;border-radius:18px;padding:30px;box-shadow:0 8px 22px #27304a0e}
h1{font-size:23px;line-height:1.3;margin-top:0}button{background:#313bb8;color:#fff;padding:12px 24px;border:0;border-radius:10px;font-size:16px;cursor:pointer}
button:disabled{opacity:.6;cursor:default}progress{width:100%;height:13px;accent-color:#313bb8}#detail{color:#475569;font-size:14px}</style></head>
<body><main><h1>本地翻译助手</h1><p>课畔使用 Microsoft Edge 的本地模型，将英语翻译成简体中文。</p>
<p id="detail">首次需下载语言包。已下载时可离线启用。无需登录或 API 密钥。</p>
<p id="status" role="status">正在检测本地翻译是否可用……</p><progress id="progress" hidden></progress>
<button id="download" hidden>准备并启用本地翻译</button></main><script nonce="__NONCE__">
const offline=__OFFLINE__, pair={sourceLanguage:"en",targetLanguage:"zh-Hans"};
const status=document.querySelector("#status"), button=document.querySelector("#download"), progress=document.querySelector("#progress");
const post=(path,value)=>fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(value),cache:"no-store"});
async function fail(state) {
  status.textContent = "本地翻译未能启用，请返回课畔重试。";
  await post("ready",{status:state});
}
async function work(session) {
  try {
    while (true) {
      const response=await fetch("task",{cache:"no-store"});
      if (!response.ok) break;
      const job=await response.json();
      if (!job.id) continue;
      try {
        const text=await session.translate(job.text);
        await post("result",{id:job.id,status:"translated",text});
      } catch (_) { await post("result",{id:job.id,status:"failed"}); }
    }
  } catch (_) { /* Desk app closed or connection interrupted. */ }
  finally {
    session.destroy(); status.textContent="已与课畔断开连接。";
    window.close();
  }
}
async function enable() {
  button.disabled=true; progress.hidden=false; progress.removeAttribute("value");
  status.textContent=offline?"正在离线加载语言包……":"正在准备语言包，请保持窗口打开……";
  try {
    // This is the user's explicit click; no automatic remote download.
    const session=await Translator.create({...pair,monitor:m=>m.addEventListener("downloadprogress",event=>{
      let value=event.total>0?event.loaded/event.total:event.loaded;
      if (Number.isFinite(value)) { value=Math.min(1,Math.max(0,value));progress.max=1;progress.value=value;
        status.textContent=value>=1?"语言包已准备好，正在加载……":"语言包准备中 · "+Math.round(value*100)+"%"; }
    })});
    progress.hidden=true; button.hidden=true;
    status.textContent="本地翻译已启用。可最小化本窗口，但请不要关闭；关闭后需重新启用。";
    document.querySelector("#detail").textContent="本窗口只为课畔提供本机翻译，不是任何在线聊天服务。课堂文字仅在本机处理。";
    const receipt=await post("ready",{status:"available"});
    if (!receipt.ok) { session.destroy(); return; }
    await work(session);
  } catch (_) { await fail("failed"); }
}
async function run() {
  try {
    if (typeof globalThis.Translator==="undefined"||typeof Translator.availability!=="function") { await fail("unsupported");return; }
    const state=await Translator.availability(pair);
    if (state==="unavailable") { await fail(state);return; }
    status.textContent=offline||state==="available"?"点击启用已下载语言包。":"首次使用需要下载语言包，请点击下方按钮。";
    button.textContent=offline||state==="available"?"启用本地翻译":"下载并启用语言包";
    button.hidden=false;button.addEventListener("click",enable,{once:true});
  } catch (_) { await fail("failed"); }
}
run();</script></body></html>"""


class _Worker:
    """One private Edge instance and Translator session for a classroom run."""

    def __init__(self, executable, profile):
        self.executable = executable
        self.profile = profile
        self.offline = _pack_exists(profile)
        self.process = None
        self.server = None
        self.server_thread = None
        self.closed = threading.Event()
        self.prepared = threading.Event()
        self.status = None
        self.last_seen = 0.0
        self.pending = Queue(maxsize=32)
        self.waiters = {}
        self.dispatched = set()
        self.guard = threading.Lock()
        self.close_guard = threading.RLock()

    def _handler(self):
        worker = self
        token = secrets.token_urlsafe(24)
        path_prefix = "/" + token + "/"
        nonce = secrets.token_urlsafe(24)
        page = _WORKER_PAGE.replace("__NONCE__", nonce).replace(
            "__OFFLINE__", "true" if self.offline else "false").encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _allowed(self):
                host = "127.0.0.1:" + str(self.server.server_port)
                return (self.headers.get("Host") == host and
                        self.headers.get("Origin", "http://" + host) == "http://" + host)

            def _send(self, code, data, mime="application/json; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'nonce-" + nonce + "'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_GET(self):
                if not self._allowed() or worker.closed.is_set():
                    self._send(404, b"{}")
                elif self.path == path_prefix:
                    self._send(200, page, "text/html; charset=utf-8")
                elif self.path == path_prefix + "task" and worker.status == "available":
                    worker.last_seen = time.monotonic()
                    self._send(200, json.dumps(worker.next_task(), ensure_ascii=False).encode("utf-8"))
                else:
                    self._send(404, b"{}")

            def do_POST(self):
                if not self._allowed() or worker.closed.is_set() or self.path not in (
                        path_prefix + "ready", path_prefix + "result"):
                    self._send(404, b"{}")
                    return
                try:
                    size = int(self.headers.get("Content-Length", "-1"))
                    if self.headers.get_content_type() != "application/json" or not 0 < size <= _MAX_RESPONSE_BYTES:
                        raise ValueError
                    value = json.loads(self.rfile.read(size))
                    if not isinstance(value, dict):
                        raise ValueError
                    if self.path.endswith("/ready"):
                        worker.mark_status(value.get("status"))
                    else:
                        worker.receive(value)
                except (ValueError, TypeError, OSError, Full):
                    self._send(400, b"{}")
                    return
                self._send(200, b"{}")

        return Handler, path_prefix

    def start(self):
        with self.close_guard:
            if self.closed.is_set():
                raise LocalTranslationError("本地翻译已取消启用。")
            handler, path = self._handler()
            try:
                self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
                self.server_thread = threading.Thread(
                    target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
                self.server_thread.start()
                self.url = f"http://127.0.0.1:{self.server.server_port}{path}"
                self.process = _OwnedEdgeProcess.launch(
                    _browser_arguments(self.executable, self.profile, self.url, self.offline))
            except OSError:
                self.close()
                raise LocalTranslationError("无法安全启动 Edge 本地翻译专用助手，请重试或更新 Edge。") from None

    def mark_status(self, status):
        if status not in ("available", "unavailable", "unsupported", "failed"):
            raise ValueError
        with self.guard:
            if self.prepared.is_set():
                raise ValueError
            self.status = status
            self.last_seen = time.monotonic()
            self.prepared.set()

    def running(self):
        return not self.closed.is_set() and (self.process is None or self.process.poll() is None)

    def ready(self):
        return (self.running() and self.prepared.is_set() and self.status == "available" and
                time.monotonic() - self.last_seen < 90)

    def wait_ready(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.running():
            if self.prepared.wait(0.2):
                return self.status
        return self.status if self.prepared.is_set() else None

    def next_task(self):
        deadline = time.monotonic() + 5
        while not self.closed.is_set() and time.monotonic() < deadline:
            try:
                job = self.pending.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
            except Empty:
                continue
            with self.guard:
                if job["id"] in self.waiters:
                    self.dispatched.add(job["id"])
                    return job
        return {"id": None}

    def receive(self, value):
        key, status = value.get("id"), value.get("status")
        if not isinstance(key, str) or status not in ("translated", "failed"):
            raise ValueError
        if status == "translated" and not isinstance(value.get("text"), str):
            raise ValueError
        with self.guard:
            if key not in self.dispatched or key not in self.waiters:
                raise ValueError
            self.dispatched.remove(key)
            self.last_seen = time.monotonic()
            self.waiters[key].put_nowait(value)

    def translate(self, text, timeout=60):
        if not self.ready():
            raise LocalTranslationError("本地翻译助手未启用，请点击准备并保持助手窗口打开。")
        key = secrets.token_urlsafe(18)
        response = Queue(maxsize=1)
        with self.guard:
            self.waiters[key] = response
        try:
            try:
                self.pending.put({"id": key, "text": text}, timeout=2)
            except Full:
                raise LocalTranslationError("本地翻译排队过多，请稍后重试。") from None
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and self.running():
                try:
                    answer = response.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
                    if answer.get("status") == "translated" and answer.get("text", "").strip():
                        return answer["text"].strip()
                    raise LocalTranslationError("本地翻译未返回结果，请重试。")
                except Empty:
                    continue
            raise LocalTranslationError("本地翻译助手已关闭或无响应，请重新启用。")
        finally:
            with self.guard:
                self.waiters.pop(key, None)
                self.dispatched.discard(key)

    def close(self):
        with self.close_guard:
            if self.closed.is_set():
                return
            self.closed.set()
            if self.server is not None:
                if self.server_thread is not None:
                    self.server.shutdown()
                    self.server_thread.join(timeout=2)
                self.server.server_close()
            if self.process is not None:
                self.process.close()
            with self.guard:
                self.waiters.clear()
                self.dispatched.clear()


def availability():
    """Passive status only; opening settings never creates an Edge window."""
    with _STATE_LOCK:
        worker = _WORKER
        if _SHUTTING_DOWN:
            return "本地翻译助手已关闭"
    if worker is not None and worker.ready():
        return STATUS_AVAILABLE
    if worker is not None and worker.running() and not worker.prepared.is_set():
        return STATUS_STARTING
    if not discover():
        return "未找到 Microsoft Edge，请安装或更新 Edge。"
    try:
        if _pack_exists(_profile()):
            return STATUS_NEEDS_ENABLE
        if worker is not None and worker.running():
            return STATUS_NEEDS_ENABLE
        # API support is checked by the explicit preparation window itself.
        # Do not launch a headless browser merely to inspect availability:
        # Chromium may create a visible Alt+Tab window even in headless mode.
        return STATUS_DOWNLOADABLE
    except LocalTranslationError as error:
        return str(error)


def is_ready():
    """Fast check of the live model session; does not launch any process."""
    with _STATE_LOCK:
        return not _SHUTTING_DOWN and _WORKER is not None and _WORKER.ready()


@dataclass(frozen=True)
class _PrepareTicket:
    generation: int
    previous_ready_worker: object = None


def reserve_prepare():
    """Reserve before queuing a background UI action so Cancel can revoke it."""
    global _GENERATION
    with _STATE_LOCK:
        if _SHUTTING_DOWN:
            raise LocalTranslationError("本地翻译助手已关闭。")
        _GENERATION += 1
        prior = _WORKER if _WORKER is not None and _WORKER.ready() else None
        return _PrepareTicket(_GENERATION, prior)


def _ticket_valid(ticket):
    return (isinstance(ticket, _PrepareTicket) and ticket.generation == _GENERATION
            and not _SHUTTING_DOWN)


def cancel_prepare(ticket):
    """Cancel only this dialog's new helper; keep a previously ready session."""
    global _GENERATION, _WORKER
    with _STATE_LOCK:
        if not _ticket_valid(ticket):
            return False
        _GENERATION += 1
        worker = None
        if _WORKER is not None and _WORKER is not ticket.previous_ready_worker:
            worker, _WORKER = _WORKER, None
    if worker is not None:
        worker.close()
    return True


def prepare(timeout=600, *, ticket=None):
    """Enable a reusable helper after the user explicitly clicks its button.

    A downloaded language pack is enabled in an externally disconnected
    Edge process. The first preparation may require Microsoft's model download.
    Keep the helper window open/minimized until the classroom ends or close().
    Call from a worker thread because the first download can take minutes.
    """
    global _WORKER
    if ticket is None:
        ticket = reserve_prepare()
    if not _LOCK.acquire(timeout=1):
        raise LocalTranslationError("本地翻译助手正在启动或检测，请稍候。")
    worker = None
    try:
        with _STATE_LOCK:
            if not _ticket_valid(ticket):
                raise LocalTranslationError("本地翻译已取消启用。")
            if _WORKER is not None and _WORKER.ready():
                return STATUS_AVAILABLE
            previous, _WORKER = _WORKER, None
        if previous is not None:
            previous.close()
        executable = discover()
        if not executable:
            raise LocalTranslationError("未找到 Microsoft Edge，请安装或更新 Edge。")
        profile = _profile()
        worker = _Worker(executable, profile)
        with _STATE_LOCK:
            if not _ticket_valid(ticket):
                raise LocalTranslationError("本地翻译已取消启用。")
            _WORKER = worker
        worker.start()
        state = worker.wait_ready(timeout)
        with _STATE_LOCK:
            retained = _ticket_valid(ticket) and _WORKER is worker
            accepted = retained and worker.ready()
        if not retained:
            raise LocalTranslationError("本地翻译已取消启用。")
        if state == "available" and accepted:
            try:
                (profile / ".lesson-scribe-reprepare").unlink(missing_ok=True)
            except OSError:
                pass
            return STATUS_AVAILABLE
        if worker.offline and state == "failed":
            # The installed pack could be out of date or damaged. Permit a
            # *subsequent explicit* preparation to re-download it; never do it
            # automatically during ordinary translation.
            try:
                (profile / ".lesson-scribe-reprepare").touch()
            except OSError:
                pass
            raise LocalTranslationError("已下载语言包无法离线加载，请再次点击准备（可能需重新下载）。")
        if state is None:
            raise LocalTranslationError("本地翻译启用已取消或超时，请重新点击准备。")
        raise LocalTranslationError(_STATUS.get(state, _STATUS["failed"]))
    except BaseException:
        if worker is not None:
            with _STATE_LOCK:
                if _WORKER is worker:
                    _WORKER = None
            worker.close()
        raise
    finally:
        _LOCK.release()


def translate(text):
    """Translate through the same live device session; no cloud fallback."""
    if not isinstance(text, str) or not text.strip():
        return ""
    if len(text.encode("utf-8")) > _MAX_TEXT_BYTES:
        raise LocalTranslationError("待翻译文字过长，请分段后再翻译。")
    with _STATE_LOCK:
        worker = _WORKER
    if worker is None or not worker.ready():
        if not discover():
            raise LocalTranslationError("未找到 Microsoft Edge，请安装或更新 Edge。")
        raise LocalTranslationError("本地翻译助手未启用，请点击准备并保持助手窗口打开。")
    return worker.translate(text)


def close():
    """Stop only the private helper and its loopback server, never normal Edge."""
    global _WORKER, _GENERATION
    with _STATE_LOCK:
        _GENERATION += 1
        worker, _WORKER = _WORKER, None
    if worker is not None:
        worker.close()


def shutdown():
    """Final application exit: prevent a late UI/daemon callback from relaunching."""
    global _SHUTTING_DOWN
    with _STATE_LOCK:
        _SHUTTING_DOWN = True
    close()


atexit.register(shutdown)

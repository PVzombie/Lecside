"""Exercise only the tiny r2 fixture on an isolated desktop and unique paths."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

BASE = Path(__file__).resolve().parents[1]
EXE = BASE / "build" / "installer-test" / "Lecside-课畔-r2-安装测试.exe"
ROOT = BASE / "closure" / "codecs" / ("installer-fixture-" + uuid.uuid4().hex[:10])
REPORT = {}


def run(label, vc="", target=None, expected=0):
    target = target or (ROOT / label)
    env = dict(os.environ, LESSONSCRIBE_FIXTURE_VC=vc)
    result = subprocess.run([str(EXE), "/S", "/D=" + str(target)], timeout=30, env=env)
    assert result.returncode == expected, (label, result.returncode, expected)
    REPORT[label] = result.returncode
    return target


def test_dialogs(label, vc, expected, replies):
    # PyInstaller installers are GUI applications. Use a separate, never
    # switched-to desktop so automation cannot touch the user's windows.
    ui = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ui.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
    ui.CreateDesktopW.restype = wintypes.HANDLE
    ui.CloseDesktop.argtypes = (wintypes.HANDLE,)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    ui.EnumDesktopWindows.argtypes = (wintypes.HANDLE, callback_type, wintypes.LPARAM)
    ui.EnumChildWindows.argtypes = (wintypes.HWND, callback_type, wintypes.LPARAM)
    ui.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    ui.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
    ui.GetDlgItem.restype = wintypes.HWND
    ui.IsWindowEnabled.argtypes = (wintypes.HWND,)
    ui.IsWindowVisible.argtypes = (wintypes.HWND,)
    ui.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    ui.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    desktop_name = "LessonScribeFixture" + uuid.uuid4().hex
    desktop = ui.CreateDesktopW(desktop_name, None, None, 0, 0x01FF, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    class Startup(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                    *[(name, wintypes.DWORD) for name in ("x","y","w","h","xc","yc","attr","flags")],
                    ("show", wintypes.WORD), ("reservedLength", wintypes.WORD), ("reserved", ctypes.c_void_p),
                    ("inHandle", wintypes.HANDLE), ("outHandle", wintypes.HANDLE), ("errHandle", wintypes.HANDLE)]
    class Handles(ctypes.Structure):
        _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]
    kernel.CreateProcessW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(Startup), ctypes.POINTER(Handles))
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    handles = Handles()
    startup = Startup(cb=ctypes.sizeof(Startup), lpDesktop=desktop_name)
    target = ROOT / label
    command = ctypes.create_unicode_buffer(f'"{EXE}" /D={target}')
    env = dict(os.environ, LESSONSCRIBE_FIXTURE_VC=vc)
    block = ctypes.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in sorted(env.items())) + "\0\0")
    observed = []
    try:
        if not kernel.CreateProcessW(str(EXE), command, None, None, False, 0x400, block, str(ROOT), ctypes.byref(startup), ctypes.byref(handles)):
            raise ctypes.WinError(ctypes.get_last_error())
        last_click = 0
        deadline = time.monotonic() + 40
        while kernel.WaitForSingleObject(handles.process, 100) != 0:
            if time.monotonic() >= deadline:
                raise TimeoutError((label, observed))
            windows = []
            def collect(hwnd, unused):
                pid = wintypes.DWORD()
                ui.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == handles.pid and ui.IsWindowVisible(hwnd):
                    windows.append(hwnd)
                return True
            ui.EnumDesktopWindows(desktop, callback_type(collect), 0)
            for window in windows:
                texts = []
                def read(hwnd, unused):
                    buf = ctypes.create_unicode_buffer(4096)
                    ui.GetWindowTextW(hwnd, buf, len(buf))
                    if buf.value:
                        texts.append(buf.value)
                    return True
                ui.EnumChildWindows(window, callback_type(read), 0)
                joined = "\n".join(texts)
                if len(observed) < len(replies):
                    phrase, button_id = replies[len(observed)]
                    if phrase not in joined:
                        continue
                    observed.append(phrase)
                else:
                    # Complete the standard welcome/directory/files/finish
                    # pages through their own enabled Next/Install button.
                    if time.monotonic() - last_click < 0.4:
                        continue
                    button_id = 1
                control = ui.GetDlgItem(window, button_id)
                if control and ui.IsWindowEnabled(control) and ui.IsWindowVisible(control):
                    ui.PostMessageW(control, 0x00F5, 0, 0)  # BM_CLICK
                    last_click = time.monotonic()
        code = wintypes.DWORD()
        kernel.GetExitCodeProcess(handles.process, ctypes.byref(code))
        assert code.value == expected and len(observed) == len(replies), (label, code.value, observed)
        REPORT[label] = {"exit": code.value, "dialogs": observed}
        return target
    finally:
        if handles.process:
            if kernel.WaitForSingleObject(handles.process, 0) != 0:
                kernel.TerminateProcess(handles.process, 99)
            kernel.CloseHandle(handles.process)
            kernel.CloseHandle(handles.thread)
        ui.CloseDesktop(desktop)


if __name__ == "__main__":
    ROOT.mkdir(parents=True)
    if EXE.stat().st_size > 2_000_000:
        raise RuntimeError("Only a tiny fixture may run")
    clean = run("system")
    assert (clean / "LessonScribe.exe").read_bytes() == (BASE / "build" / "installer-fixture" / "LessonScribe.exe").read_bytes()
    assert (clean / "Lecside · 课畔.lnk").exists()
    assert not (clean / "随堂听写.lnk").exists()
    run("repeat", target=clean)
    migrated_root = ROOT / "migrated-root"
    migrated_root.mkdir()
    (migrated_root / ".lessonscribe-install").write_text("LessonScribe-install-52d9e7b2-899d-4621-9d09-1f0aefc88758")
    (migrated_root / "随堂听写.lnk").write_bytes(b"old launcher")
    (migrated_root / "class.txt").write_bytes(b"class held")
    run("migrate-old-launcher", target=migrated_root)
    assert not (migrated_root / "随堂听写.lnk").exists()
    assert (migrated_root / "Lecside · 课畔.lnk").exists()
    assert (migrated_root / "class.txt").read_bytes() == b"class held"
    missing = run("missing-silent", vc="missing", expected=5100)
    assert not missing.exists()
    old = ROOT / "old"
    (old / "_internal").mkdir(parents=True)
    (old / ".lessonscribe-install").write_text("LessonScribe-install-52d9e7b2-899d-4621-9d09-1f0aefc88758")
    legacy_dll = old / "_internal" / "VCRUNTIME140.dll"
    legacy_dll.write_bytes(b"legacy")
    note = old / "class.txt"
    note.write_bytes(b"class held")
    run("old", target=old, expected=1638)
    assert legacy_dll.read_bytes() == b"legacy" and note.read_bytes() == b"class held" and not (old / "LessonScribe.exe").exists()
    cancelled = test_dialogs("cancel", "missing", 1602, [("微软 Visual C++ 运行库", 2)])
    assert not cancelled.exists()
    recovered = test_dialogs("retry", "missing-once", 0, [("微软 Visual C++ 运行库", 1), ("请先完成微软运行库安装", 4)])
    assert (recovered / "LessonScribe.exe").exists()
    (ROOT / "results.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(ROOT)
    print(json.dumps(REPORT, ensure_ascii=True))

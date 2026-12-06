"""Clipboard operations used only after the user clicks Copy."""
import ctypes
from ctypes import wintypes
import os
import time


def copy_text(root, text):
    if not text:
        return False
    if os.name != "nt":
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update_idletasks()
        if root.clipboard_get() != text:
            raise RuntimeError("剪贴板中的文字与要复制的内容不一致")
        return True
    # Supply Unicode data immediately, so pasting does not depend on Tk later
    # rendering an owned clipboard selection in response to another program.
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, args, result in [
        ("OpenClipboard", [wintypes.HWND], wintypes.BOOL),
        ("EmptyClipboard", [], wintypes.BOOL),
        ("CloseClipboard", [], wintypes.BOOL),
        ("SetClipboardData", [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE),
        ("GetClipboardData", [wintypes.UINT], wintypes.HANDLE)]:
        function = getattr(user, name)
        function.argtypes, function.restype = args, result
    for name, args, result in [
        ("GlobalAlloc", [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL),
        ("GlobalLock", [wintypes.HGLOBAL], ctypes.c_void_p),
        ("GlobalUnlock", [wintypes.HGLOBAL], wintypes.BOOL),
        ("GlobalFree", [wintypes.HGLOBAL], wintypes.HGLOBAL)]:
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    root.update_idletasks()
    value = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    payload = (value + "\0").encode("utf-16-le")
    memory = kernel.GlobalAlloc(0x0002, len(payload))
    if not memory:
        raise ctypes.WinError(ctypes.get_last_error())
    opened = False
    try:
        pointer = kernel.GlobalLock(memory)
        if not pointer:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            ctypes.memmove(pointer, payload, len(payload))
        finally:
            kernel.GlobalUnlock(memory)
        for attempt in range(5):
            if user.OpenClipboard(root.winfo_id()):
                opened = True
                break
            if attempt < 4:
                time.sleep(0.04)
        if not opened:
            raise ctypes.WinError(ctypes.get_last_error())
        if not user.EmptyClipboard():
            raise ctypes.WinError(ctypes.get_last_error())
        if not user.SetClipboardData(13, memory):
            raise ctypes.WinError(ctypes.get_last_error())
        memory = None  # Windows owns it from here onward.
        stored = user.GetClipboardData(13)
        pointer = kernel.GlobalLock(stored) if stored else None
        if not pointer:
            raise RuntimeError("无法确认文字是否已成功复制到剪贴板")
        try:
            if ctypes.wstring_at(pointer) != value:
                raise RuntimeError("复制到剪贴板的内容与全文不一致")
        finally:
            kernel.GlobalUnlock(stored)
    finally:
        if opened:
            user.CloseClipboard()
        if memory:
            kernel.GlobalFree(memory)
    return True

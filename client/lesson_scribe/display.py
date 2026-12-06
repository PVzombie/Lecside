"""Display scaling and Windows taskbar identity for the Tk interface."""
import ctypes
from ctypes import wintypes
import os


TASKBAR_APP_ID = "LessonScribe.Commercial.Transcription"


def set_taskbar_identity():
    """Give LessonScribe its own taskbar identity before any window opens."""
    if os.name != "nt":
        return False
    try:
        set_app_id = ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [ctypes.c_wchar_p]
        set_app_id.restype = ctypes.c_long
        return set_app_id(TASKBAR_APP_ID) == 0
    except (AttributeError, OSError):
        return False


def set_window_icons(root, icon_path):
    """Assign separate native small and large icons to Tk's Windows wrapper."""
    if os.name != "nt":
        return

    user32 = ctypes.WinDLL("user32")
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                 ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL

    hwnd = user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
    if not hwnd:
        return

    handles = []
    for icon_type, metric in ((0, 49), (1, 11)):  # ICON_SMALL/ICON_BIG, SM_CXSMICON/SM_CXICON
        width, height = user32.GetSystemMetrics(metric), user32.GetSystemMetrics(metric + 1)
        handle = user32.LoadImageW(None, str(icon_path), 1, width, height, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if handle:
            user32.SendMessageW(hwnd, 0x80, icon_type, handle)  # WM_SETICON
            handles.append(handle)

    if handles:
        def release(event):
            if event.widget is root:
                for handle in handles:
                    user32.DestroyIcon(handle)
        root.bind("<Destroy>", release, add="+")


def enable_system_dpi_awareness():
    """Let Tk draw at the primary display DPI before it creates a window."""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.WinDLL("user32")
        return bool(user32.IsProcessDPIAware() or user32.SetProcessDPIAware())
    except (AttributeError, OSError):
        return False


def display_scale(widget):
    """Convert Tk's pixels per point to a multiplier over 96 DPI."""
    return max(1.0, round(float(widget.tk.call("tk", "scaling")) * 0.75, 2))

"""Separate immutable release assets from each Windows user's application data."""
import ctypes
import os
from pathlib import Path
import sys
from ctypes import wintypes


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def resource_root():
    """PyInstaller onedir keeps assets under its stable _internal directory."""
    bundled = getattr(sys, "_MEIPASS", None) if is_frozen() else None
    return Path(bundled).resolve() if bundled else Path(__file__).resolve().parent.parent


def _testing_root():
    # Explicit override for isolated release smoke tests, never inferred from
    # the developer's working directory or existing preview settings.
    override = os.environ.get("LESSONSCRIBE_DATA_DIR")
    if override:
        location = Path(override)
        if not location.is_absolute():
            raise ValueError("LESSONSCRIBE_DATA_DIR 必须是绝对路径。")
        return location.resolve()
    return None


def user_data_root():
    override = _testing_root()
    if override is not None:
        return override
    local = os.environ.get("LOCALAPPDATA")
    home = Path(local) if local else Path.home() / "AppData" / "Local"
    return home / ("LessonScribe" if is_frozen() else "LessonScribeCommercial")


def runtime_root():
    """Source preview remains compatible; a packaged app never writes assets."""
    return user_data_root() if is_frozen() or _testing_root() is not None else resource_root()


def _documents_folder():
    if os.name != "nt":
        return None
    try:
        # CSIDL_PERSONAL resolves redirected/OneDrive-backed Documents too.
        shell = ctypes.WinDLL("shell32")
        get_path = shell.SHGetFolderPathW
        get_path.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.HANDLE,
                             wintypes.DWORD, wintypes.LPWSTR]
        get_path.restype = ctypes.c_long
        buffer = ctypes.create_unicode_buffer(260)
        if get_path(None, 5, None, 0, buffer) == 0 and buffer.value:
            path = Path(buffer.value)
            if path.is_absolute() and path.is_dir():
                return path
    except (AttributeError, OSError, ValueError):
        pass
    return None


def default_session_root():
    if _testing_root() is not None:
        return runtime_root() / "sessions"
    if is_frozen():
        documents = _documents_folder()
        if documents is not None:
            return documents / "随堂听写" / "课堂记录"
    return runtime_root() / "sessions"


def cache_root():
    return runtime_root() / "models" / "cache"


def installation_root():
    return Path(sys.executable).resolve().parent if is_frozen() else resource_root()

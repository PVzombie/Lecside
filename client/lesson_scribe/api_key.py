"""Windows DPAPI storage for optional cloud transcription credentials."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile
from . import runtime_paths


class KeyStorageError(RuntimeError):
    """A user-facing storage failure with no credential details."""


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


_BLOB_POINTER = ctypes.POINTER(_DataBlob)
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _key_path(filename):
    if os.name != "nt":
        raise KeyStorageError("此设备无法使用 Windows 密钥存储。")
    app_data = os.environ.get("LOCALAPPDATA")
    if not app_data:
        raise KeyStorageError("找不到当前用户的 Windows 应用数据目录。")
    return runtime_paths.user_data_root() / filename


def _validate_key(key):
    if not isinstance(key, str) or not key or any(not "!" <= char <= "~" for char in key):
        raise KeyStorageError("API 密钥不能为空，只能包含英文、数字和英文符号，不能包含空格或换行。")


def _transform(data, *, protect):
    error_message = "Windows 无法加密 API 密钥。" if protect else "Windows 无法解密已保存的 API 密钥。"
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
        local_free.argtypes = [wintypes.HANDLE]
        local_free.restype = wintypes.HANDLE
        operation = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        description_type = wintypes.LPCWSTR if protect else ctypes.POINTER(wintypes.LPWSTR)
        operation.argtypes = [_BLOB_POINTER, description_type, _BLOB_POINTER,
                              ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, _BLOB_POINTER]
        operation.restype = wintypes.BOOL
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        input_blob = _DataBlob(len(data), buffer)
        output_blob = _DataBlob()
        try:
            result = operation(ctypes.byref(input_blob), None, None, None, None,
                               _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output_blob))
            if not result or not output_blob.pbData or not output_blob.cbData:
                raise KeyStorageError(error_message)
            return ctypes.string_at(output_blob.pbData, output_blob.cbData)
        finally:
            if output_blob.pbData:
                if not protect:
                    ctypes.memset(output_blob.pbData, 0, output_blob.cbData)
                local_free(output_blob.pbData)
            ctypes.memset(buffer, 0, len(buffer))
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        raise KeyStorageError(error_message) from None


def _save_protected(filename, data):
    path = _key_path(filename)
    ciphertext = _transform(data, protect=True)
    temporary_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.stem}-", delete=False) as stream:
            temporary_path = Path(stream.name)
            stream.write(ciphertext)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except OSError:
        raise KeyStorageError("无法保存加密后的 API 密钥。") from None
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _load_protected(filename):
    try:
        ciphertext = _key_path(filename).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise KeyStorageError("无法读取已保存的 API 密钥。") from None
    if not ciphertext:
        raise KeyStorageError("已保存的 API 密钥文件为空，请重新输入密钥。")
    return _transform(ciphertext, protect=False)


def save_api_key(key):
    """Store the OpenAI key encrypted for this Windows user, replacing it atomically."""
    _validate_key(key)
    _save_protected("openai-key.dpapi", key.encode("ascii"))


def load_api_key():
    """Return the decrypted OpenAI key, or None when no key has been saved."""
    data = _load_protected("openai-key.dpapi")
    if data is None:
        return None
    try:
        key = data.decode("ascii")
    except UnicodeError:
        raise KeyStorageError("已保存的 API 密钥格式无效，请重新输入密钥。") from None
    _validate_key(key)
    return key


def _validate_bailian_config(api_key, endpoint):
    _validate_key(api_key)
    if not isinstance(endpoint, str) or not endpoint or any(not "!" <= char <= "~" for char in endpoint):
        raise KeyStorageError("请填写有效的百炼接口地址。")


def save_bailian_config(api_key, endpoint):
    """Store the Bailian key and its matching endpoint together for this Windows user."""
    _validate_bailian_config(api_key, endpoint)
    data = json.dumps({"api_key": api_key, "endpoint": endpoint}).encode("utf-8")
    _save_protected("bailian-asr.dpapi", data)


def load_bailian_config():
    """Return (API key, endpoint), or None when no Bailian configuration exists."""
    data = _load_protected("bailian-asr.dpapi")
    if data is None:
        return None
    try:
        config = json.loads(data.decode("utf-8"))
        api_key, endpoint = config["api_key"], config["endpoint"]
        _validate_bailian_config(api_key, endpoint)
    except (ValueError, KeyError, TypeError, KeyStorageError):
        raise KeyStorageError("已保存的百炼配置格式无效，请重新填写密钥和接口地址。") from None
    return api_key, endpoint


def save_doubao_key(key):
    """Store the separate Doubao Speech API Key in this user's DPAPI store."""
    _validate_key(key)
    if "*" in key:
        raise KeyStorageError("请填写完整的豆包语音 API 密钥，不要填写已隐藏部分字符的显示内容。")
    _save_protected("doubao-asr.dpapi", key.encode("ascii"))


def load_doubao_key():
    """Return this user's decrypted Doubao Speech key, or None."""
    data = _load_protected("doubao-asr.dpapi")
    if data is None:
        return None
    try:
        key = data.decode("ascii")
        _validate_key(key)
        if "*" in key:
            raise KeyStorageError("豆包语音密钥格式无效。")
    except (UnicodeError, KeyStorageError):
        raise KeyStorageError("已保存的豆包语音密钥格式无效，请重新输入密钥。") from None
    return key

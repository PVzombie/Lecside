"""Opt-in, pinned downloads for the commercial edition's offline models.

Only the two CTranslate2 artifacts shipped in faster-whisper's model catalog
can be fetched here. The bundled small.en is never downloaded. Each file is
streamed and verified against a pinned SHA-256 before an atomic installation;
the downloader never loads model data, uses a personal HF token, or sends audio.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import tempfile
import threading
from urllib.parse import urljoin, urlsplit

import httpx
from . import runtime_paths


ROOT = runtime_paths.resource_root()
BUNDLED_MODEL = "small.en"
_BUNDLED_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
_MARKER = ".lessonscribe-model.json"
_NOTICE = "MODEL-NOTICE.txt"
_LICENSE = "LICENSE.txt"
_OFFICIAL = "https://huggingface.co"
_MIRROR = "https://hf-mirror.com"
_CHUNK = 1024 * 1024
_SPACE_RESERVE = 16 * 1024 * 1024


class ModelDownloadError(RuntimeError):
    """A user-facing, credential-free model download error."""


class ModelDownloadCancelled(ModelDownloadError):
    """The user requested cancellation; no unfinished install is activated."""


@dataclass(frozen=True)
class ModelFile:
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    name: str
    label: str
    repo: str
    revision: str
    files: tuple[ModelFile, ...]

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.files)


# Source metadata inspected at the pinned HF revisions (2026-12-01). The
# model.bin SHA-256 values are the official repository LFS OIDs. Every other
# file was read from its pinned revision and verified against its Git blob
# OID before computing the SHA-256 values below. Both model cards declare MIT.
# The turbo repo supported by faster-whisper 1.2.1 (formerly mobiuslabsgmbh)
# now redirects to its canonical dropbox-dash organization.
OPTIONAL_MODELS = {
    "distil-large-v3.5": ModelSpec(
        "distil-large-v3.5", "高精度英语（离线）",
        "distil-whisper/distil-large-v3.5-ct2",
        "9793ccc07920e0f830e1dba0343efcdf0ef8c903",
        (
            ModelFile("config.json", 2690, "90c55f775cc4e0bb17293d0bf12f96557a486f20dea886fabd8e6075a3588b21"),
            ModelFile("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
            ModelFile("tokenizer.json", 2480645, "b3c8202bbf06d8ee4232c5984baa563784ac4737e2e7fdc42fa180200d3cfcdb"),
            ModelFile("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
            ModelFile("README.md", 2777, "116cdb8e1678e45c677ec1fc952db341824588ea9bc0edd6f48ff28f28b5ac5b"),
            ModelFile("model.bin", 1512927867, "c58b88b8585ffcd2135fddaaf421ce72cb223b32edea70d156aed1dea319a119"),
        ),
    ),
    "large-v3-turbo": ModelSpec(
        "large-v3-turbo", "高性能多语言（离线）",
        "dropbox-dash/faster-whisper-large-v3-turbo",
        "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
        (
            ModelFile("config.json", 2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
            ModelFile("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
            ModelFile("tokenizer.json", 2710337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
            ModelFile("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
            ModelFile("README.md", 1445, "b3068692728faed23580cce5cd569fc47ff76c690c032b2641ffd5554ea64d8f"),
            ModelFile("model.bin", 1617884929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
        ),
    ),
}
_LOCKS = {name: threading.Lock() for name in OPTIONAL_MODELS}


def _optional_root() -> Path:
    return runtime_paths.user_data_root() / "models"


def model_path(name: str) -> Path:
    if name == BUNDLED_MODEL:
        return ROOT / "models" / name
    if name not in OPTIONAL_MODELS:
        raise ValueError("不支持的本地识别模型。")
    return _optional_root() / name


def _reparse(path: Path) -> bool:
    try:
        value = path.lstat()
        return path.is_symlink() or bool(getattr(value, "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False


def _regular(path: Path):
    """Return stat data only for an ordinary non-reparse file."""
    if _reparse(path):
        return None
    value = path.stat()
    return value if stat.S_ISREG(value.st_mode) else None


def model_ready(name: str) -> bool:
    """Fast startup validation. Multi-GB hashes are only computed on install."""
    try:
        folder = model_path(name)
        if _reparse(folder) or not folder.is_dir():
            return False
        if name == BUNDLED_MODEL:
            return all((entry := _regular(folder / filename)) is not None and entry.st_size > 0
                       for filename in _BUNDLED_FILES)
        spec = OPTIONAL_MODELS[name]
        marker = folder / _MARKER
        marker_stat = _regular(marker)
        if not marker_stat or marker_stat.st_size > 16 * 1024:
            return False
        metadata = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or metadata.get("repo") != spec.repo or metadata.get("revision") != spec.revision:
            return False
        records = metadata.get("files")
        if not isinstance(records, dict) or set(records) != {item.filename for item in spec.files}:
            return False
        for item in spec.files:
            value = _regular(folder / item.filename)
            record = records.get(item.filename)
            if (not value or value.st_size != item.size or not isinstance(record, dict)
                    or record.get("size") != item.size or record.get("sha256") != item.sha256
                    or record.get("mtime_ns") != value.st_mtime_ns):
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _owned_child(root: Path, child: Path) -> None:
    """Any path we rename/remove must remain an immediate child of our root."""
    if _reparse(child) or child.resolve().parent != root.resolve():
        raise ModelDownloadError("模型文件夹位置异常，请检查模型文件夹。")


@contextmanager
def _model_lock(root: Path, name: str):
    # A process-local lock handles worker threads; an OS file lock also keeps
    # two app instances from replacing the same optional model concurrently.
    local = _LOCKS.setdefault(name, threading.Lock())
    lock_error = "此模型正在另一个下载任务中，请稍等后再试。"
    if not local.acquire(blocking=False):
        raise ModelDownloadError(lock_error)
    try:
        path = root / (".download-" + name + ".lock")
        _owned_child(root, path)
        with path.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise ModelDownloadError(lock_error) from None
                try:
                    yield
                finally:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise ModelDownloadError(lock_error) from None
                try:
                    yield
                finally:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        local.release()


def _check_cancel(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise ModelDownloadCancelled("已取消模型下载。")


def _client():
    # Keep normal TLS verification and support the user's configured system
    # proxy; no ambient Hugging Face token or account credentials are used.
    return httpx.Client(timeout=httpx.Timeout(30.0, connect=15.0),
                        follow_redirects=False, headers={"Accept-Encoding": "identity"})


def _valid_download_url(url: str, mirror: bool) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        allowed = host == "huggingface.co" or host.endswith(".huggingface.co") or host.endswith(".hf.co") or host == "hf.co"
        if mirror:
            allowed = allowed or host == "hf-mirror.com" or host.endswith(".hf-mirror.com")
        return parts.scheme == "https" and parts.port in (None, 443) and not parts.username and not parts.password and allowed
    except ValueError:
        return False


@contextmanager
def _open_file_response(client, url, mirror, cancel):
    # Signed large-file CDN links legitimately redirect to HF domains. No
    # arbitrary URL, local network destination, or downgrade is followed.
    for _ in range(8):
        _check_cancel(cancel)
        if not _valid_download_url(url, mirror):
            raise ModelDownloadError("下载来源发生异常跳转，已停止。")
        with client.stream("GET", url) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise ModelDownloadError("下载地址跳转异常，请稍后重试。")
                url = urljoin(url, location)
                continue
            response.raise_for_status()
            if response.status_code != 200:
                raise ModelDownloadError("下载模型时服务器返回异常，请稍后重试。")
            yield response
            return
    raise ModelDownloadError("下载地址跳转过多，请稍后重试。")


def _fetch(client, spec, item, stage, downloaded, progress, cancel, mirror):
    base = _MIRROR if mirror else _OFFICIAL
    url = f"{base}/{spec.repo}/resolve/{spec.revision}/{item.filename}"
    digest = hashlib.sha256()
    size = 0
    with _open_file_response(client, url, mirror, cancel) as response, (stage / item.filename).open("xb") as stream:
        for chunk in response.iter_bytes(chunk_size=_CHUNK):
            _check_cancel(cancel)
            if not chunk:
                continue
            size += len(chunk)
            if size > item.size:
                raise ModelDownloadError("模型文件大小与预期不一致，已删除本次下载，请重试。")
            stream.write(chunk)
            digest.update(chunk)
            if progress:
                progress(downloaded + size, spec.total_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    _check_cancel(cancel)
    if size != item.size or digest.hexdigest() != item.sha256:
        raise ModelDownloadError("模型文件校验未通过，已删除本次下载，请换一条网络线路重试。")
    return downloaded + size


def _write_marker(stage: Path, spec: ModelSpec):
    records = {item.filename: {"size": item.size, "sha256": item.sha256,
                               "mtime_ns": (stage / item.filename).stat().st_mtime_ns}
               for item in spec.files}
    (stage / _NOTICE).write_text(
        f"{spec.name} model — CTranslate2 format\n"
        f"Model source: {_OFFICIAL}/{spec.repo}\n"
        f"Revision: {spec.revision}\nModel card license: MIT\n"
        "See README.md for source attribution. The downloaded model files are unmodified.\n"
        "Original Whisper project: https://github.com/openai/whisper (MIT).\n",
        encoding="utf-8",
    )
    # Both pinned model cards specify MIT. Retain the actual upstream MIT
    # notice alongside the model card rather than relying only on a URL.
    # Source notices: github.com/openai/whisper/blob/main/LICENSE and
    # github.com/huggingface/distil-whisper/blob/main/LICENSE.
    license_text = (ROOT / "models" / BUNDLED_MODEL / _LICENSE).read_text(encoding="utf-8")
    if spec.name == "distil-large-v3.5":
        license_text = license_text.replace(
            "Copyright (c) 2022 OpenAI",
            "Copyright 2023 The OpenAI Authors and The HuggingFace Inc. team. All rights reserved.",
        )
    (stage / _LICENSE).write_text(license_text, encoding="utf-8")
    # Publish the marker only after every individual file's hash was checked.
    # File timestamps permit inexpensive detection of later local modifications.
    with (stage / _MARKER).open("x", encoding="utf-8") as stream:
        json.dump({"repo": spec.repo, "revision": spec.revision, "files": records}, stream)
        stream.flush()
        os.fsync(stream.fileno())


def _clean_stage(root: Path, stage: Path, spec: ModelSpec):
    # Only the immediate directory we just created, and only its known files.
    # Never recursively remove a user-supplied directory or an unexpected file.
    try:
        if not stage.exists():
            return
        _owned_child(root, stage)
        for filename in (*[item.filename for item in spec.files], _MARKER, _NOTICE, _LICENSE):
            path = stage / filename
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)
        stage.rmdir()
    except (OSError, ModelDownloadError):
        # An unexpected item or file lock may prevent cleanup. The staging
        # name cannot be selected as an installed model.
        pass


def download_model(name: str, progress=None, cancel=None, mirror=False) -> Path:
    """Explicitly download one optional model, report bytes, then activate it.

    ``progress(downloaded_bytes, total_bytes)`` runs on the caller's worker
    thread. ``cancel`` is a threading.Event. Mirror selection is explicit;
    there is no automatic third-party fallback or loading of partial artifacts.
    """
    if name not in OPTIONAL_MODELS:
        raise ModelDownloadError("此模型无需下载或不支持下载。")
    spec = OPTIONAL_MODELS[name]
    target = model_path(name)
    root = target.parent
    _check_cancel(cancel)
    try:
        root.mkdir(parents=True, exist_ok=True)
        root = root.resolve()
        target = root / name
        _owned_child(root, target)
        with _model_lock(root, name):
            if model_ready(name):
                if progress:
                    progress(spec.total_bytes, spec.total_bytes)
                return target
            _check_cancel(cancel)
            if shutil.disk_usage(root).free < spec.total_bytes + _SPACE_RESERVE:
                raise ModelDownloadError("磁盘空间不足，无法安全下载此模型。请先释放空间。")
            stage = Path(tempfile.mkdtemp(prefix=".download-" + name + "-", dir=root))
            _owned_child(root, stage)
            try:
                if progress:
                    progress(0, spec.total_bytes)
                downloaded = 0
                with _client() as client:
                    for item in spec.files:
                        _check_cancel(cancel)
                        downloaded = _fetch(client, spec, item, stage, downloaded, progress, cancel, mirror is True)
                _write_marker(stage, spec)
                _check_cancel(cancel)
                # An existing invalid directory is preserved, not deleted.
                # The validated staging directory replaces it in one rename;
                # if activation fails, the old directory is restored.
                backup = None
                if target.exists():
                    _owned_child(root, target)
                    backup = root / (".previous-" + name + "-" + secrets.token_hex(6))
                    _owned_child(root, backup)
                    target.rename(backup)
                try:
                    _owned_child(root, stage)
                    _owned_child(root, target)
                    stage.rename(target)
                except OSError:
                    if backup is not None and backup.exists() and not target.exists():
                        _owned_child(root, backup)
                        _owned_child(root, target)
                        backup.rename(target)
                    raise
                return target
            finally:
                _clean_stage(root, stage, spec)
    except ModelDownloadError:
        raise
    except httpx.HTTPError:
        _check_cancel(cancel)
        raise ModelDownloadError("模型下载失败，请检查网络连接后重试，或选择镜像线路。") from None
    except OSError:
        raise ModelDownloadError("无法保存模型文件，请检查磁盘空间和文件夹写入权限后重试。") from None

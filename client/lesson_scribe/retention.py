"""Remove only this recorder's audio after a verified, opted-in transcript.

The caller must first finish capture and every recognition/save job. This module
does not discover sessions, delete imported source files, or recursively remove
directories.
"""
import json
import logging
from pathlib import Path
import re
import stat
import struct

LOG = logging.getLogger(__name__)
_CHUNK = re.compile(r"chunk_[0-9]+\.wav\Z")


def _is_reparse(path, attributes):
    return path.is_symlink() or bool(
        getattr(attributes, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _checked(path, root, directory=False):
    attributes = path.lstat()
    if _is_reparse(path, attributes):
        raise ValueError("Audio cleanup refuses a symbolic link or reparse point: {}".format(path))
    resolved = path.resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError("Audio cleanup target is outside its session: {}".format(path))
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(attributes.st_mode):
        raise ValueError("Audio cleanup target has an unexpected file type: {}".format(path))
    return resolved


def _optional(path, root, directory=False):
    try:
        return _checked(path, root, directory=directory)
    except FileNotFoundError:
        return None


def cleanup_session_audio(directory):
    """Return the number of owned WAV files removed; reject unsafe sessions.

    Requires kind=class/test and delete_audio_after_transcription=True in this
    session's metadata, plus matching, nonempty saved TXT and JSON transcripts.
    All candidate targets are validated before the first unlink. Unknown files
    remain untouched. Chunk files are removed before recording.wav, preserving
    the full recording if a chunk cannot be removed.

    Raises OSError or ValueError on an incomplete, unauthorized, or unsafe
    session, or when deletion fails. It never follows an audio-directory link.
    """
    session = Path(directory).absolute()
    attributes = session.lstat()
    if _is_reparse(session, attributes) or not stat.S_ISDIR(attributes.st_mode):
        raise ValueError("Audio cleanup requires an ordinary session directory")
    root = session.resolve(strict=True)
    metadata_path = _checked(root / "session.json", root)
    metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
    if (not isinstance(metadata, dict) or metadata.get("kind") not in ("class", "test")
            or metadata.get("delete_audio_after_transcription") is not True):
        raise ValueError("This session has not authorized automatic audio cleanup")

    text_path = _checked(root / "transcript.txt", root)
    json_path = _checked(root / "transcript.json", root)
    text = text_path.read_text(encoding="utf-8-sig").strip()
    data = json.loads(json_path.read_text(encoding="utf-8-sig"))
    lines = data.get("lines") if isinstance(data, dict) else None
    if (not text or not isinstance(lines, list) or not lines
            or any(not isinstance(line, dict) or not isinstance(line.get("text"), str)
                   or not line["text"].strip() for line in lines)):
        raise ValueError("Audio cleanup requires a nonempty saved transcript")
    if "\n".join(line["text"] for line in lines).strip() != text:
        raise ValueError("Saved TXT and JSON transcripts do not match")

    audio = _optional(root / "audio", root, directory=True)
    chunks = []
    if audio is not None:
        for item in sorted(audio.iterdir()):
            if _CHUNK.fullmatch(item.name):
                chunks.append(_checked(item, root))
    recording = _optional(root / "recording.wav", root)
    targets = chunks + ([recording] if recording is not None else [])
    removed = 0
    for target in targets:
        # Recheck immediately before removal as well as validating the full set.
        _checked(target, root)
        target.unlink()
        removed += 1
    if audio is not None:
        try:
            audio.rmdir()
        except OSError:
            # Unknown files and subdirectories deliberately keep this folder.
            pass
    LOG.info("Removed %d owned audio files after successful transcription: %s", removed, root)
    return removed

# Newly created class sessions only. Legacy successful-transcript cleanup
# above remains a separate contract for opt-in trial recordings.
import datetime as dt
from contextlib import contextmanager
import math
import os
import threading
import time
import uuid

EXPIRY_DELAY_SECONDS = 3600
_ALLOWED_DELAYS = (3600, 86400, 604800)
_POLICY_KEY = "audio_expiry_policy"
_MANIFEST = "audio_expiry.json"
_LOCKFILE = ".audio-expiry-lock"
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_SESSION = re.compile(r"\d{3,}\Z")
_OWNED = re.compile(r"(?:recording\.wav|audio/chunk_\d{4,}\.wav|gap_previews/gap_\d{10,}_\d{10,}\.wav)\Z")
_LOCAL_LEASES = set()
_LOCAL_LOCK = threading.Lock()


def _valid_delay(delay):
    return delay is None or (type(delay) is int and delay in _ALLOWED_DELAYS)


def new_class_audio_policy(delay_seconds=EXPIRY_DELAY_SECONDS, *, require_confirmation=False):
    """A marker minted only when creating a new class session."""
    if not _valid_delay(delay_seconds) or type(require_confirmation) is not bool:
        raise ValueError("无效的课堂录音保存期限")
    # The original one-hour policy (v1) remains readable. New retention states
    # use v2 so an older application sharing the directory cannot delete a
    # recording whose review has not yet completed or which is explicitly held.
    version = 2 if require_confirmation or delay_seconds != EXPIRY_DELAY_SECONDS else 1
    policy = {"version": version, "id": uuid.uuid4().hex, "delay_seconds": delay_seconds}
    if require_confirmation:
        policy["require_confirmation"] = True
    return policy


def _session_root(directory):
    path = Path(directory).absolute()
    attributes = path.lstat()
    if _is_reparse(path, attributes) or not stat.S_ISDIR(attributes.st_mode):
        raise ValueError("课堂记录位置必须是普通文件夹。")
    return path.resolve(strict=True)


def _read_json(path, root):
    path = _checked(path, root)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _policy(root):
    metadata = _read_json(root / "session.json", root)
    policy = metadata.get(_POLICY_KEY) if isinstance(metadata, dict) else None
    if (not isinstance(metadata, dict) or metadata.get("kind") != "class" or not isinstance(policy, dict)
            or type(policy.get("version")) is not int or policy["version"] not in (1, 2)
            or "delay_seconds" not in policy or not _valid_delay(policy["delay_seconds"])
            or type(policy.get("require_confirmation", False)) is not bool
            or (policy["version"] == 1 and (policy["delay_seconds"] != EXPIRY_DELAY_SECONDS
                                            or policy.get("require_confirmation", False)))
            or not isinstance(policy.get("id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", policy["id"])):
        return None, metadata
    return policy, metadata


def _atomic_json(path, value):
    # Do not follow an existing unexpected temp or destination link.
    import tempfile
    if path.exists() or path.is_symlink():
        _checked(path, path.parent.resolve(strict=True))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _lock_file(stream):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(stream):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class AudioLease:
    """Process and thread lock for a live recorder/retry or expiry sweep."""
    def __init__(self, root, stream):
        self.root = root
        self.stream = stream

    def release(self):
        if self.stream is None:
            return
        stream, self.stream = self.stream, None
        try:
            _unlock_file(stream)
        finally:
            stream.close()
            with _LOCAL_LOCK:
                _LOCAL_LEASES.discard(self.root)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()


def try_acquire_audio_lease(directory):
    """Return a held lock for a managed class, or None if another operation owns it."""
    root = _session_root(directory)
    policy, _ = _policy(root)
    if not policy:
        return None
    with _LOCAL_LOCK:
        if root in _LOCAL_LEASES:
            return None
        _LOCAL_LEASES.add(root)
    stream = None
    try:
        path = root / _LOCKFILE
        if not path.exists():
            try:
                with path.open("xb") as marker:
                    marker.write(b"0")
            except FileExistsError:
                pass
        _checked(path, root)
        stream = path.open("r+b")
        _lock_file(stream)
        return AudioLease(root, stream)
    except OSError:
        if stream is not None:
            stream.close()
        with _LOCAL_LOCK:
            _LOCAL_LEASES.discard(root)
        return None
    except Exception:
        if stream is not None:
            stream.close()
        with _LOCAL_LOCK:
            _LOCAL_LEASES.discard(root)
        raise


@contextmanager
def audio_operation_lease(directory):
    """Legacy sessions are not managed; managed sessions require a real lock."""
    root = _session_root(directory)
    policy, _ = _policy(root)
    if not policy:
        yield None
        return
    lease = try_acquire_audio_lease(root)
    if lease is None:
        raise ValueError("该课堂录音正在清理或补转，请稍后再试。")
    with lease:
        yield lease


def _require_lease(root):
    with _LOCAL_LOCK:
        if root not in _LOCAL_LEASES:
            raise RuntimeError("Managed audio operation requires a held lease")


def _iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()


def _owned_path(root, relative):
    if not isinstance(relative, str) or not _OWNED.fullmatch(relative):
        raise ValueError("该文件不在录音清理清单中，已取消清理。")
    path = root.joinpath(*relative.split("/"))
    if path.parent != root:
        _checked(path.parent, root, directory=True)
    # Exact path check; never follow a reparse point or another nested tree.
    resolved = _checked(path, root)
    if resolved != path:
        raise ValueError("该录音文件不在原保存位置，已取消操作。")
    return resolved


def _identity(path):
    info = path.lstat()
    return {"size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns, "ino": info.st_ino, "dev": info.st_dev}


def _entry(root, relative):
    return dict(path=relative, **_identity(_owned_path(root, relative)))


def _existing_manifest(root, policy):
    path = root / _MANIFEST
    if not path.exists():
        return None
    value = _read_json(path, root)
    delay = policy["delay_seconds"]
    if (not isinstance(value, dict) or type(value.get("version")) is not int
            or value["version"] != policy["version"]
            or value.get("policy_id") != policy["id"]
            or "delay_seconds" not in value or not _valid_delay(value["delay_seconds"])
            or value["delay_seconds"] != delay):
        raise ValueError("录音定时清理清单与当前课堂的保留设置不一致。")
    end = value.get("completed_at_unix")
    expiry = value.get("expires_at_unix")
    try:
        valid_end = type(end) in (float, int) and math.isfinite(end) and value.get("completed_at") == _iso(end)
        if delay is None:
            valid_expiry = ("expires_at_unix" in value and expiry is None
                            and "expires_at" in value and value["expires_at"] is None)
        else:
            valid_expiry = (valid_end and type(expiry) in (float, int) and math.isfinite(expiry)
                            and expiry > end and abs(expiry - end - delay) <= 1e-6
                            and value.get("expires_at") == _iso(expiry))
    except (ValueError, OSError, OverflowError):
        valid_end = valid_expiry = False
    if not valid_end or not valid_expiry:
        raise ValueError("录音定时清理清单中的时间无效。")
    if policy["version"] == 1:
        statuses = ("pending", "deleted")
    else:
        statuses = ("retained",) if delay is None else ("pending", "held", "deleted")
    if delay is not None and policy.get("require_confirmation", False):
        statuses += ("awaiting_review",)
    if value.get("status") not in statuses:
        raise ValueError("录音定时清理清单中的状态无效。")
    if not isinstance(value.get("files"), list):
        raise ValueError("录音定时清理清单文件无效。")
    return value


def complete_class_audio(directory, owned_paths, duration, *, now=None):
    """Persist capture end and the exact identities of recorder-created files.

    A completed manifest is never reset by retries or app restarts. Only
    the class worker holding the lease calls this function.
    """
    root = _session_root(directory)
    _require_lease(root)
    policy, metadata = _policy(root)
    if not policy:
        raise ValueError("只有新建正式课堂可以创建定时清理清单。")
    existing = _existing_manifest(root, policy)
    if existing is not None:
        return existing
    duration = float(duration)
    if not math.isfinite(duration) or duration < 0:
        raise ValueError("录音时长无效。")
    ended = time.time() if now is None else float(now)
    if not math.isfinite(ended):
        raise ValueError("录音结束时间无效。")
    delay = policy["delay_seconds"]
    expiry = None if delay is None else ended + delay
    entries = []
    seen = set()
    for path in owned_paths:
        relative = Path(path).as_posix()
        if relative in seen:
            continue
        if not (relative == "recording.wav" or relative.startswith("audio/")):
            raise ValueError("录音结束时，仅记录由课畔创建的录音文件。")
        entries.append(_entry(root, relative))
        seen.add(relative)
    status = "retained" if delay is None else ("awaiting_review" if policy.get("require_confirmation", False) else "pending")
    manifest = {"version": policy["version"], "policy_id": policy["id"], "delay_seconds": delay,
                "completed_at": _iso(ended), "completed_at_unix": ended,
                "expires_at": None if expiry is None else _iso(expiry), "expires_at_unix": expiry,
                "duration_seconds": duration, "status": status, "files": entries}
    _atomic_json(root / _MANIFEST, manifest)
    metadata["completed_at"] = manifest["completed_at"]
    metadata["audio_expires_at"] = manifest["expires_at"]
    metadata["audio_duration_seconds"] = duration
    try:
        _atomic_json(root / "session.json", metadata)
    except OSError:
        # The authoritative completed_at and duration are still durable in
        # the manifest. Recording remains eligible under the explicit policy.
        LOG.exception("Could not mirror audio completion into session metadata")
    return manifest


def _review_class_audio(directory, confirmed, reason=None):
    """Record the recognition outcome before releasing the class lease."""
    root = _session_root(directory)
    _require_lease(root)
    policy, _ = _policy(root)
    if not policy:
        raise ValueError("未找到课堂录音保存策略。")
    manifest = _existing_manifest(root, policy)
    if manifest is None:
        raise ValueError("录音尚未完成，无法确认清理策略。")
    status = manifest["status"]
    if confirmed and status == "awaiting_review":
        manifest["status"] = "pending"
    elif not confirmed and status in ("awaiting_review", "pending"):
        if policy["version"] == 1:
            raise ValueError("旧课堂录音的清理策略不支持待核对保留。")
        manifest["status"] = "held"
        if isinstance(reason, str) and reason.strip():
            manifest["hold_reason"] = reason.strip()
    else:
        return manifest
    _atomic_json(root / _MANIFEST, manifest)
    return manifest


def confirm_class_audio(directory):
    """Enable the recorded deadline only after successful transcription."""
    return _review_class_audio(directory, True)


def hold_class_audio(directory, reason=None):
    """Keep this class audio despite its original deadline when review failed."""
    return _review_class_audio(directory, False, reason)


def finish_recording_session(directory):
    """Clear the live marker after both recording and transcript finalization."""
    root = _session_root(directory)
    _require_lease(root)
    metadata = _read_json(root / "session.json", root)
    if metadata.pop("recording_in_progress", None) is True:
        _atomic_json(root / "session.json", metadata)


def _recover_wav_duration(path):
    """Repair the two size fields of our PCM16 writer, leaving audio bytes intact."""
    if path.stat().st_nlink != 1:
        raise ValueError("该录音不是独立文件，已保留原件。")
    with path.open("r+b") as stream:
        data = stream.read(44)
        if (len(data) != 44 or data[:4] != b"RIFF" or data[8:16] != b"WAVEfmt "
                or data[36:40] != b"data"):
            raise ValueError("原始录音头不完整，已保留原件。")
        fmt_size, fmt, channels, rate, byte_rate, block, bits = struct.unpack_from("<IHHIIHH", data, 16)
        if (fmt_size != 16 or fmt != 1 or bits != 16 or not channels or not rate
                or block != channels * 2 or byte_rate != rate * block):
            raise ValueError("原始录音格式无法确认，已保留原件。")
        available = os.fstat(stream.fileno()).st_size - 44
        size = available - available % block
        if not 0 <= size <= 0xffffffff - 36:
            raise ValueError("录音大小超出 WAV 可表示的范围，已保留原件。")
        if struct.unpack_from("<I", data, 4)[0] != size + 36 or struct.unpack_from("<I", data, 40)[0] != size:
            stream.seek(4)
            stream.write(struct.pack("<I", size + 36))
            stream.seek(40)
            stream.write(struct.pack("<I", size))
            stream.flush()
            os.fsync(stream.fileno())
    return size / byte_rate


def _recover_interrupted_class(root):
    """Run with the exclusive class lease; the marker is resolved last."""
    from .gap_retry import read_gap_ranges
    policy, metadata = _policy(root)
    manifest = _existing_manifest(root, policy)
    if manifest and metadata.get("recording_in_progress") is not True:
        return False
    if manifest and manifest["status"] == "deleted":
        return False
    record = _checked(root / "recording.wav", root)
    snapshot_path = root / "transcript.json"
    if _optional(snapshot_path, root):
        snapshot = _read_json(snapshot_path, root)
    else:
        # Do not shadow older unstructured text by creating an empty transcript.
        for name in ("cards.json", "transcript.txt", "transcript_timed.txt", "transcript.srt"):
            path = _optional(root / name, root)
            if path and (bool(_read_json(path, root)) if name == "cards.json" else path.stat().st_size):
                raise ValueError("课堂已有文字但缺少结构化转写，已保留原文件。")
        snapshot = {"pause_seconds": metadata.get("pause_seconds", 1.0), "words": [], "lines": []}
    saved_ends = [float(item["end"]) for item in snapshot["lines"]]
    processed = float(snapshot.get("processed_seconds", 0.0))
    if not all(math.isfinite(value) and value >= 0 for value in [processed] + saved_ends):
        raise ValueError("课堂转写的时间记录无效。")
    # Pre-check existing reports before changing them. Historic sessions have
    # no durable watermark: offer everything after their last saved word.
    ranges = read_gap_ranges(root)
    duration = _recover_wav_duration(record)
    if not duration:
        return False
    start = min(duration, max([processed] + saved_ends))
    reason = "课堂意外中断，原录音已找回，可试听或补转。"
    # A restart in the middle of this recovery must not append duplicate gaps.
    # Old failed intervals, unlike overlap warnings, already cover missing audio.
    added = []
    for item in sorted(ranges, key=lambda r: r["start"]):
        if item["kind"] not in ("failed", "halted", "uncertain_silence", "empty_result"):
            continue
        end = duration if item["end"] is None else min(item["end"], duration)
        if end <= start:
            continue
        if item["start"] > start:
            added.append((start, min(item["start"], duration)))
        start = max(start, end)
    if start < duration:
        added.append((start, duration))
    if added:
        ranges.extend(dict(start=a, end=b, kind="failed", detail=reason) for a, b in added if a < b)
        _atomic_json(root / "transcription_gaps.json", {"ranges": sorted(ranges, key=lambda r: r["start"])})
    if not snapshot_path.exists():
        _atomic_json(snapshot_path, snapshot)
    if not manifest:
        # Keep recovered audio on hold. Only the known continuous recording
        # is adopted; do not grant expiry ownership of files discovered by glob.
        complete_class_audio(root, ["recording.wav"], duration)
    hold_class_audio(root, reason)
    finish_recording_session(root)
    return True


def recover_interrupted_classes(save_root):
    """Recover abandoned managed sessions, including recordings predating the marker."""
    restored, busy = set(), set()
    try:
        base = _session_root(save_root)
    except (OSError, ValueError):
        return restored, busy
    for day in base.iterdir():
        if not _DAY.fullmatch(day.name):
            continue
        try:
            sessions = list(_checked(day, base, directory=True).iterdir())
        except (OSError, ValueError):
            continue
        for session in sessions:
            if not _SESSION.fullmatch(session.name):
                continue
            try:
                root = _checked(session, base, directory=True)
                if not (root / "recording.wav").is_file():
                    continue
                policy, metadata = _policy(root)
                if not policy or policy["version"] != 2 or not policy.get("require_confirmation"):
                    continue
                if metadata.get("recording_in_progress") is not True and (root / _MANIFEST).exists():
                    continue
                lease = try_acquire_audio_lease(root)
                if lease is None:
                    busy.add(root)
                    continue
                with lease:
                    if _recover_interrupted_class(root):
                        restored.add(root)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                LOG.warning("Could not recover interrupted class at %s", session, exc_info=True)
    return restored, busy


def register_managed_preview(directory, path):
    """Add a newly generated preview to the precise expiry allowlist."""
    root = _session_root(directory)
    policy, _ = _policy(root)
    if not policy:
        return
    _require_lease(root)
    relative = Path(path).absolute().relative_to(root).as_posix()
    if not relative.startswith("gap_previews/"):
        raise ValueError("试听文件不在课畔的试听文件夹内。")
    manifest = _existing_manifest(root, policy)
    if manifest is None or manifest["status"] == "deleted":
        raise ValueError("原录音已过期或未完成。")
    entry = _entry(root, relative)
    manifest["files"] = [item for item in manifest["files"] if item["path"] != relative] + [entry]
    _atomic_json(root / _MANIFEST, manifest)


def class_audio_expiry(directory):
    """Read expiry state without touching recordings, including legacy sessions."""
    try:
        root = _session_root(directory)
        policy, _ = _policy(root)
        return _existing_manifest(root, policy) if policy else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _expire_locked(root, policy, now):
    manifest = _existing_manifest(root, policy)
    if not manifest or manifest["status"] != "pending" or now < manifest["expires_at_unix"]:
        return False
    targets = []
    seen = set()
    # Validate EVERY remaining file before deleting anything, and again at
    # removal. A changed file, junction, or malformed path blocks the sweep.
    for item in manifest["files"]:
        relative = item.get("path")
        if not isinstance(relative, str) or not _OWNED.fullmatch(relative) or relative in seen:
            raise ValueError("定时清理清单的保存位置冲突或不可用。")
        seen.add(relative)
        try:
            path = _owned_path(root, relative)
        except FileNotFoundError:
            # An earlier partial cleanup already removed it; do not replace
            # missing files or touch anything beyond the explicit list.
            continue
        if _identity(path) != {key: item.get(key) for key in ("size", "mtime_ns", "ctime_ns", "ino", "dev")}:
            raise ValueError("录音文件在记录后发生过变动，已取消自动删除。")
        targets.append((path, item))
    # Remove duplicates/preview chunks before the continuous recording.
    targets.sort(key=lambda target: target[1]["path"] == "recording.wav")
    for path, item in targets:
        checked = _owned_path(root, item["path"])
        if _identity(checked) != {key: item.get(key) for key in ("size", "mtime_ns", "ctime_ns", "ino", "dev")}:
            raise ValueError("录音文件在记录后发生过变动，已取消自动删除。")
        checked.unlink()
    manifest["status"] = "deleted"
    manifest["deleted_at"] = _iso(now)
    manifest["deleted_at_unix"] = now
    _atomic_json(root / _MANIFEST, manifest)
    LOG.info("Expired explicitly listed class recording files in %s", root)
    return True


def sweep_expired_audio(save_root, *, now=None):
    """Return newly expired session directories; scan only day/number sessions.

    No manifest or no valid new-session policy means no cleanup. Active
    capture, recognition, or retry holds the same nonblocking lease.
    """
    now = time.time() if now is None else float(now)
    if not math.isfinite(now):
        raise ValueError("清理时间无效。")
    try:
        root = _session_root(save_root)
    except (OSError, ValueError):
        return []
    removed = []
    for day in root.iterdir():
        if not _DAY.fullmatch(day.name):
            continue
        try:
            day = _checked(day, root, directory=True)
        except (OSError, ValueError):
            continue
        for session in day.iterdir():
            if not _SESSION.fullmatch(session.name):
                continue
            try:
                session = _checked(session, root, directory=True)
                if not (session / _MANIFEST).is_file():
                    continue
                policy, _ = _policy(session)
                if not policy:
                    continue
                manifest = _existing_manifest(session, policy)
                if not manifest or manifest["status"] != "pending" or now < manifest["expires_at_unix"]:
                    continue
                lease = try_acquire_audio_lease(session)
                if lease is None:
                    continue
                with lease:
                    if _expire_locked(session, policy, now):
                        removed.append(session)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                LOG.warning("Could not safely expire class audio at %s", session, exc_info=True)
    return removed

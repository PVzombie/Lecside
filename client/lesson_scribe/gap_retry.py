"""Explicit, bounded retries of previously recorded transcription gaps.

No recording is opened for capture, and preview stays entirely local. Only
gaps reported for this existing session can be retried. The original audio
and all prior transcript generations are preserved.
"""
import io
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
import wave
from contextlib import closing
from dataclasses import dataclass, field

from . import classroom_notes, companion, engine
from .audio import LOCAL_CHUNK_OVERLAP_SECONDS
from .cards import cards_from_lines
from .transcript import TranscriptLine, Word, lines_from_words
from .openai_transcribe import CloudTranscriptionError
from .retention import audio_operation_lease, class_audio_expiry, register_managed_preview

LOG = logging.getLogger(__name__)
_LOCK = threading.RLock()
_EPS = 0.0001
_REPORT = "transcription_gaps.json"
_EXPORTS = ("transcript.txt", "transcript_timed.txt", "transcript.srt", "cards.json",
            "transcript.json", _REPORT)
_LEGACY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[–—-]\s*(\d+(?:\.\d+)?)\s*秒(未返回英文文本|云端转写失败).*", re.M)
_AUDIO_TYPES = {".wav", ".mp3", ".mp4", ".m4a", ".flac", ".ogg", ".webm", ".mpeg", ".mpga"}


@dataclass(frozen=True)
class AudioSource:
    path: Path
    duration: float
    direct_wav: bool
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class ConflictReview:
    """A tentative local re-recognition; nothing is committed until accepted."""
    start: float
    end: float
    previous_text: str
    candidate_text: str
    _root: Path = field(repr=False)
    _context: tuple = field(repr=False)
    _item: dict = field(repr=False)
    _words: tuple = field(repr=False)
    _model: str = field(repr=False)
    _exports: tuple = field(repr=False)


def _ordinary(path, directory=False):
    try:
        attrs = path.lstat()
        if path.is_symlink() or getattr(attrs, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return False
        return stat.S_ISDIR(attrs.st_mode) if directory else stat.S_ISREG(attrs.st_mode)
    except OSError:
        return False


def _root(directory):
    root = Path(directory).absolute()
    if not _ordinary(root, directory=True):
        raise ValueError("请选择课畔的普通会话文件夹。")
    return root.resolve(strict=True)


def _json(path):
    if not _ordinary(path):
        raise OSError("无法读取会话文件：" + path.name)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _number(value):
    if isinstance(value, bool):
        raise ValueError("时间范围无效。")
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("时间范围无效。")
    return value


def _source(root):
    path = root / "recording.wav"
    if not _ordinary(path):
        info = root / "source.txt"
        if not _ordinary(info):
            return None
        path = Path(info.read_text(encoding="utf-8-sig").strip())
        if not path.is_absolute() or path.suffix.lower() not in _AUDIO_TYPES or not _ordinary(path):
            return None
    try:
        attrs = path.stat()
    except OSError:
        return None
    try:
        with wave.open(str(path), "rb") as audio:
            if audio.getnframes() <= 0 or audio.getframerate() <= 0:
                return None
            return AudioSource(path, audio.getnframes() / audio.getframerate(), True, attrs.st_size, attrs.st_mtime_ns)
    except (OSError, EOFError, wave.Error):
        pass
    # Imported compressed audio can be previewed locally without modifying it.
    try:
        import av
        with av.open(str(path), mode="r") as container:
            if not container.streams.audio:
                return None
            stream = container.streams.audio[0]
            duration = ((float(stream.duration * stream.time_base)
                         if stream.duration is not None and stream.time_base is not None
                         else float(container.duration / av.time_base))
                        if container.duration is not None or stream.duration is not None else 0.0)
            if not math.isfinite(duration) or duration <= 0:
                return None
            return AudioSource(path, duration, False, attrs.st_size, attrs.st_mtime_ns)
    except Exception:
        LOG.warning("Unable to read original audio duration for gap recovery")
        return None


def read_gap_ranges(root, source=None):
    """Read explicit missing or disputed intervals without opening the audio."""
    path = root / _REPORT
    if path.exists():
        ranges = _json(path).get("ranges")
        if not isinstance(ranges, list):
            raise ValueError("缺段报告格式无效。")
        result = []
        for item in ranges:
            start = _number(item["start"])
            end = None if item.get("end") is None else _number(item["end"])
            if end is not None and end <= start:
                raise ValueError("缺段报告中的时间范围无效。")
            result.append({"start": start, "end": end, "kind": str(item["kind"]),
                           "detail": str(item.get("detail", ""))})
        return result
    # Before the new gap report, actual failed time ranges were saved in
    # warnings.txt. Use those explicit ranges only, not every silent window.
    warning = root / "warnings.txt"
    if not _ordinary(warning):
        return []
    report = []
    for start_text, end_text, reason in _LEGACY.findall(warning.read_text(encoding="utf-8-sig")):
        start, end = float(start_text), float(end_text)
        # The old labels rounded to seconds; recover exact end for a short
        # final window using the source length when within one second.
        if source and abs(end - source.duration) < 1.0:
            end = source.duration
        if end > start:
            report.append({"start": start, "end": end, "kind":
                           "failed" if reason == "云端转写失败" else "empty_result",
                           "detail": reason + "（旧课堂记录）"})
    return report


def _context(root):
    metadata = _json(root / "session.json")
    interval = _number(metadata.get("chunk_seconds", 30))
    if not 0.01 <= interval <= 300:
        raise ValueError("会话分段时长无效。")
    model = metadata.get("model", engine.DEFAULT_MODEL)
    if not isinstance(model, str) or not model:
        raise ValueError("会话记录中的识别模型无效。")
    expiry = class_audio_expiry(root)
    if expiry:
        metadata["_audio_expired"] = expiry["status"] == "deleted"
        metadata["_audio_duration"] = expiry.get("duration_seconds")
        metadata["_audio_expiry_delay"] = expiry.get("delay_seconds")
    source = None if metadata.get("_audio_expired") else _source(root)
    ranges = read_gap_ranges(root, source)
    if (root / "transcript.json").exists():
        transcript = _json(root / "transcript.json")
    else:
        # A partial history may still contain the only copy of older English.
        # An entirely untranscribed session, on the other hand, can be recovered.
        cards = root / "cards.json"
        has_text = ((cards.exists() and bool(_json(cards))) or
                    any((root / name).exists() and (root / name).stat().st_size
                        for name in ("transcript.txt", "transcript_timed.txt", "transcript.srt")))
        transcript = None if has_text else {"words": [], "lines": []}
    return metadata, interval, model, source, ranges, transcript


def _intersects(item, start, end):
    return min(float(item["end"]), end) - max(float(item["start"]), start) > _EPS


def _missing_word_window(words, start, end):
    """Keep edge words from adjacent chunks and retry just the empty interior."""
    lower, upper = start, end
    edge = min(LOCAL_CHUNK_OVERLAP_SECONDS, (end - start) / 2)
    for word in words:
        a, b = float(word["start"]), float(word["end"])
        if b < start or a >= end or (b == start and a < start):
            continue
        if b <= start + edge + _EPS:
            lower = max(lower, b)
        elif a >= end - edge - _EPS:
            upper = min(upper, a)
        else:
            return None
    return (lower, upper) if upper > lower + _EPS else None


class _HistoricLineTranscript(engine.SessionTranscript):
    """Keep old line timestamps, grouping pause-separated lines into display cards."""
    def cards(self):
        return cards_from_lines(self.cloud_lines, self.interval_seconds)


def _items(context):
    metadata, interval, model, source, ranges, transcript = context
    cloud = model in engine.CLOUD_MODELS
    can_rebuild = transcript is not None
    words = transcript.get("words", []) if can_rebuild else []
    existing = (transcript or {}).get("lines", []) if cloud or not words else words
    line_only = bool(existing) and not cloud and not words
    result = []
    for report_index, item in enumerate(ranges):
        start, end = item["start"], item["end"]
        # UI always receives finite bounds, including sessions with unknown
        # unprocessed remainder. No existing audio => no executable operation.
        if end is None:
            if source is not None:
                end = source.duration
            elif metadata.get("_audio_duration") is not None:
                end = _number(metadata["_audio_duration"])
            else:
                continue
        if source is not None:
            end = min(end, source.duration)
        while start < end - _EPS:
            next_boundary = (math.floor((start + _EPS) / interval) + 1) * interval
            stop = min(end, next_boundary)
            if stop <= start + _EPS:
                break
            previewable = bool(source and stop <= source.duration + _EPS)
            bounds = (start, stop)
            if model in engine.LOCAL_MODELS and words:
                bounds = _missing_word_window(words, start, stop)
            elif any(_intersects(text, start, stop) for text in existing):
                bounds = None
            aligned = True
            if cloud:
                # Existing fixed-window cards must keep their unique identity.
                key = round(start / interval)
                aligned = abs(start - key * interval) <= _EPS
                if any(round(float(text["start"]) / interval) == key for text in existing):
                    bounds = None
            retryable = can_rebuild and previewable and aligned and bounds is not None and item["kind"] in (
                "uncertain_silence", "empty_result", "failed", "halted")
            # Existing text can only be replaced by a separate, explicitly
            # confirmed review of a recorded local recognition conflict.
            reviewable = (can_rebuild and previewable and model in engine.LOCAL_MODELS and not line_only
                          and item["kind"] == "overlap_conflict")
            detail = item["detail"]
            if retryable and bounds != (start, stop):
                detail += " · 仅补转缺失部分，保留边界已有文字。"
            if not can_rebuild:
                detail += " · 旧课堂留有英文但缺少结构化转写文件，可试听核对。"
            if line_only and item["kind"] == "overlap_conflict":
                detail += " · 旧课堂仅有行级时间，衔接处可试听核对。"
            if metadata.get("_audio_expired"):
                delay = {3600: "1小时", 86400: "24小时", 604800: "7天"}.get(metadata.get("_audio_expiry_delay"))
                rule = "课堂结束后" + delay if delay else "该课堂的录音保存期限"
                detail += " · 原录音已按{}规则清理，无法试听或补转".format(rule)
            result.append(dict(start=start, end=stop, kind=item["kind"],
                               detail=detail, model=model,
                               requires_upload=model in engine.CLOUD_MODELS,
                               previewable=previewable, retryable=retryable,
                               reviewable=reviewable, _report_index=report_index, _retry_bounds=bounds))
            start = stop
    return result


def list_retryable_gaps(directory):
    """Finite reported intervals, with explicit preview/retry availability."""
    with _LOCK:
        return _items(_context(_root(directory)))


def _find(context, requested):
    start, end = _number(requested["start"]), _number(requested["end"])
    for item in _items(context):
        if (abs(item["start"] - start) <= _EPS and abs(item["end"] - end) <= _EPS
                and item["kind"] == requested.get("kind") and
                requested.get("_report_index", item["_report_index"]) == item["_report_index"]):
            return item
    raise ValueError("该缺段已处理或列表已过期，请刷新后再试。")


def _write_preview(root, source, item):
    if not source or not item["previewable"]:
        raise ValueError("原始录音不可用，不能试听或补转。")
    preview_dir = root / "gap_previews"
    if preview_dir.exists() and not _ordinary(preview_dir, directory=True):
        raise ValueError("试听文件夹无效。")
    preview_dir.mkdir(exist_ok=True)
    start, end = item["start"], item["end"]
    name = "gap_{:010d}_{:010d}.wav".format(round(start * 1000), round(end * 1000))
    target = preview_dir / name
    if target.exists() and not _ordinary(target):
        raise ValueError("已有试听文件状态异常，为安全起见无法使用。")
    # Build the clip anew from the original instead of trusting stale cache.
    with tempfile.NamedTemporaryFile(prefix="preview-", suffix=".wav", dir=preview_dir, delete=False) as stream:
        temp = Path(stream.name)
    try:
        if source.direct_wav:
            with wave.open(str(source.path), "rb") as reader:
                rate = reader.getframerate()
                first, last = round(start * rate), round(end * rate)
                if last <= first:
                    raise ValueError("所选录音片段太短，无法试听。")
                reader.setpos(first)
                pcm = reader.readframes(last - first)
                if len(pcm) != (last - first) * reader.getsampwidth() * reader.getnchannels():
                    raise ValueError("所选范围的原始音频不完整。")
                with wave.open(str(temp), "wb") as writer:
                    writer.setparams(reader.getparams())
                    writer.writeframes(pcm)
        else:
            # Decode only until the selected window; use decoded sample clock.
            rate = 16000
            first, last = round(start * rate), round(end * rate)
            if last <= first:
                raise ValueError("所选录音片段太短，无法试听。")
            written = 0
            with wave.open(str(temp), "wb") as writer:
                writer.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                with closing(engine.iter_wav_chunks(source.path, 30)) as chunks:
                    for wav, chunk_start, chunk_end in chunks:
                        a, b = round(chunk_start * rate), round(chunk_end * rate)
                        if a >= last:
                            break
                        if b <= first:
                            continue
                        with wave.open(io.BytesIO(wav), "rb") as reader:
                            lower, upper = max(a, first), min(b, last)
                            reader.setpos(lower - a)
                            data = reader.readframes(upper - lower)
                            writer.writeframesraw(data)
                            written += len(data) // 2
                        if b >= last:
                            break
            if written != last - first:
                raise ValueError("导入录音的时长与缺段范围不符，未执行补转。")
        temp.replace(target)
        try:
            register_managed_preview(root, target)
        except Exception:
            # This is the newly generated clip, not the original audio.
            # Do not leave an unregistered duplicate outside the expiry list.
            target.unlink(missing_ok=True)
            raise
    finally:
        temp.unlink(missing_ok=True)
    return target


def preview_gap(directory, gap):
    """Return a generated local WAV for the specifically selected gap."""
    with _LOCK, audio_operation_lease(directory):
        root = _root(directory)
        context = _context(root)
        item = _find(context, gap)
        return _write_preview(root, context[3], item)


def preview_card_audio(directory, start, end):
    """Listen to an existing subtitle window without re-recognition or edits."""
    start, end = _number(start), _number(end)
    if end <= start or end - start > 300:
        raise ValueError("本段录音时间范围无效。")
    with _LOCK, audio_operation_lease(directory):
        root = _root(directory)
        expiry = class_audio_expiry(root)
        source = None if expiry and expiry["status"] == "deleted" else _source(root)
        if source is None or start >= source.duration:
            raise ValueError("本段原始录音已清理或不可用；英文仍可核对。")
        end = min(end, source.duration)
        return _write_preview(root, source, dict(start=start, end=end, previewable=True))


def _remove_gap(ranges, item, source):
    """Subtract only the successfully recovered interval from the gap report."""
    start, end = item["start"], item["end"]
    remaining = []
    for original in ranges:
        a = original["start"]
        b = original["end"] if original["end"] is not None else source.duration
        if (original["kind"] not in ("uncertain_silence", "empty_result", "failed", "halted")
                or b <= start + _EPS or a >= end - _EPS):
            remaining.append(dict(original))
            continue
        if a < start - _EPS:
            remaining.append(dict(original, end=start))
        if b > end + _EPS:
            remaining.append(dict(original, start=end))
    return remaining


def _remove_reviewed_conflict(ranges, item, source):
    """Subtract just this selected piece of the exact conflict report row."""
    start, end = item["start"], item["end"]
    remaining = []
    for index, original in enumerate(ranges):
        if index != item["_report_index"]:
            remaining.append(dict(original))
            continue
        if original["kind"] != "overlap_conflict":
            raise ValueError("此段冲突记录已变化，请重新复核。")
        a = original["start"]
        b = original["end"] if original["end"] is not None else source.duration
        if a < start - _EPS:
            remaining.append(dict(original, end=start))
        if b > end + _EPS:
            remaining.append(dict(original, start=end))
    return remaining


def _owns_word(word, start, end):
    """Choose a word by its midpoint, never erasing an adjacent crossing word."""
    left, right = float(word.start), float(word.end)
    if not math.isfinite(left) or not math.isfinite(right) or right < left:
        raise ValueError("逐词时间信息无效，已保留原文。")
    return start <= (left + right) / 2 < end


def _export_state(root):
    """Guard the whole displayed transcript, not only its structured JSON."""
    state = []
    for name in _EXPORTS:
        path = root / name
        if not path.exists():
            state.append((name, None))
            continue
        if not _ordinary(path):
            raise ValueError("已有会话输出文件类型异常，无法安全写入。")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
        state.append((name, digest.digest()))
    return tuple(state)


def _commit(root, context, item, result, selected_model, *, review=False, exports=None):
    metadata, interval, original_model, source, ranges, saved = context
    cloud = original_model in engine.CLOUD_MODELS
    current = _context(root)
    if current != context:
        raise ValueError("缺段补转期间会话或录音发生变化，已保留原文，请刷新后再试。")
    current_item = _find(current, item)
    if not current_item["reviewable" if review else "retryable"] or (review and cloud):
        raise ValueError("补转完成前会话状态发生变化，未覆盖原文，请刷新后再试。")
    if review and exports != _export_state(root):
        raise ValueError("转写文件已发生变化，未覆盖原文，请重新复核。")
    # Stage a complete, internally consistent new generation and retain the
    # previous one. Report is replaced LAST, so interruption cannot make a
    # still-missing interval disappear before its text has been saved.
    remaining = (_remove_reviewed_conflict(ranges, item, source) if review else
                 _remove_gap(ranges, item, source))
    backup = Path(tempfile.mkdtemp(prefix="gap_retry_backup_", dir=root))
    (backup / "retry_request.json").write_text(json.dumps({
        "start": item["start"], "end": item["end"], "model": selected_model,
        "original_model": original_model, "requested_at_unix": time.time(),
        "kind": item["kind"], "reviewed": review,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    for name in _EXPORTS:
        old = root / name
        if old.exists():
            if not _ordinary(old):
                raise ValueError("已有会话输出文件类型异常，无法安全写入。")
            shutil.copy2(old, backup / name)
    with tempfile.TemporaryDirectory(prefix="gap_retry_staging_", dir=root) as stage:
        staging = Path(stage)
        pause = float(saved.get("pause_seconds", metadata.get("pause_seconds", 1)))
        line_only = not cloud and bool(saved.get("lines")) and not saved.get("words")
        transcript_type = _HistoricLineTranscript if line_only else engine.SessionTranscript
        output = transcript_type(staging, pause, interval, cloud=cloud or line_only)
        output.duration = source.duration
        if cloud or line_only:
            additions = ([TranscriptLine(item["start"], item["end"], result)] if cloud else
                         lines_from_words(result, pause))
            output.cloud_lines = sorted([TranscriptLine(**x) for x in saved.get("lines", [])] + additions,
                                        key=lambda line: (line.start, line.end))
        else:
            previous = [Word(**x) for x in saved.get("words", [])]
            if review:
                previous = [w for w in previous if not _owns_word(w, item["start"], item["end"])]
            output.words = sorted(previous + list(result),
                                  key=lambda word: (word.start, word.end))
        lines = output.save()
        (staging / _REPORT).write_text(json.dumps({"ranges": remaining}, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        # The comparison dialog may have been open for a long time. Refuse
        # even a last-minute unrelated export edit before replacement begins.
        if review and (context != _context(root) or exports != _export_state(root)):
            raise ValueError("会话内容已发生变化，未覆盖原文，请重新复核。")
        cards = output.cards()
        with classroom_notes.export_lock(root):
            # Background AI replies also take this lock and verify their source.
            # Keep the text, derived exports and gap status in one rollback set.
            if context != _context(root) or (review and exports != _export_state(root)):
                raise ValueError("会话内容已经更新，请刷新后重新核对。")
            for name in ("translations.json", "translation_zh.txt", classroom_notes.RECORDS_FILE,
                         classroom_notes.NOTES_FILE, classroom_notes.SUMMARY_FILE):
                path = root / name
                if os.path.lexists(path) and not _ordinary(path):
                    raise ValueError("课堂陪读文件类型异常，无法安全更新。")
            derived = companion.revised_companion_exports(root, cards, item["start"], item["end"])
            for name, text in derived.items():
                if (root / name).exists():
                    shutil.copy2(root / name, backup / name)
                (staging / name).write_text(text, encoding="utf-8")
            replaced = []
            try:
                for name in (*derived, *_EXPORTS):
                    os.replace(staging / name, root / name)
                    replaced.append(name)
            except OSError:
                for name in reversed(replaced):
                    old = backup / name
                    if old.exists():
                        shutil.copy2(old, root / name)
                    else:
                        (root / name).unlink(missing_ok=True)
                raise
    return lines, cards, remaining


def _words_text(words, pause):
    ordered = sorted(words, key=lambda word: (word.start, word.end))
    return "\n".join(line.text for line in lines_from_words(ordered, pause))


def prepare_conflict_review(directory, gap, model_name=None):
    """Local-only tentative recognition of a reported overlap conflict.

    A small adjacent clip helps recognition of words crossing the gap, but
    candidates are restricted to words owned by the selected interval. The
    actual transcript, gap report and original audio remain unchanged.
    """
    with _LOCK, audio_operation_lease(directory):
        root = _root(directory)
        context = _context(root)
        metadata, _, original_model, source, _, saved = context
        item = _find(context, gap)
        if not item["reviewable"]:
            raise ValueError("这段记录不是支持本机复核的接缝冲突。")
        selected_model = model_name or original_model
        if selected_model not in engine.LOCAL_MODELS:
            raise ValueError("接缝复核仅支持本机词级识别模型。")
        engine._require_local_model(selected_model)
        exports = _export_state(root)
        start, end = item["start"], item["end"]
        old = [Word(**entry) for entry in saved.get("words", [])]
        previous = [word for word in old if _owns_word(word, start, end)]

        # Keep the whole original word if its midpoint belongs to either
        # neighboring window, including its exact crossing time. No clipping
        # or replacement of those adjacent preserved words is permitted.
        lower, upper = start, end
        for word in old:
            if _owns_word(word, start, end):
                continue
            midpoint = (word.start + word.end) / 2
            if midpoint < start and word.end > lower:
                lower = word.end
            if midpoint >= end and word.start < upper:
                upper = word.start
        if upper <= lower + _EPS:
            raise ValueError("选中范围已被相邻词覆盖，无法安全替换。")

        clip_start = max(0.0, start - 1.0)
        clip_end = min(source.duration, end + 1.0)
        clip = _write_preview(root, source, dict(item, start=clip_start, end=clip_end))
        vocabulary = metadata.get("course_vocabulary", {})
        if not isinstance(vocabulary, dict):
            vocabulary = {}
        hints = engine._course_context(str(vocabulary.get("topic", "")),
                                       tuple(x for x in vocabulary.get("keywords", []) if isinstance(x, str)))
        model = engine.load_model(selected_model)
        words = engine.recognize(model, clip, clip_start, manual_retry=True, **hints)
        candidate = []
        for word in words:
            if _owns_word(word, lower, upper) and word.text.strip():
                a, b = max(lower, word.start), min(upper, word.end)
                if b > a:
                    candidate.append(Word(a, b, word.text))
        candidate.sort(key=lambda word: (word.start, word.end))
        pause = float(metadata.get("pause_seconds", 1))
        candidate_text = _words_text(candidate, pause)
        if not candidate_text:
            raise ValueError("此段仍未识别到文字，原有文字和冲突记录保持不变。")
        if context != _context(root) or exports != _export_state(root):
            raise ValueError("补转期间会话发生变化，已保留原文，请重新复核。")
        return ConflictReview(start, end, _words_text(previous, pause), candidate_text,
                              root, context, dict(item), tuple(candidate), selected_model, exports)


def apply_conflict_review(review, events):
    """Apply only an explicitly accepted local candidate and keep a backup."""
    succeeded = False
    directory = getattr(review, "_root", "")
    try:
        if not isinstance(review, ConflictReview) or not review._words:
            raise ValueError("当前没有可确认的接缝补转结果。")
        with _LOCK, audio_operation_lease(directory):
            root = _root(directory)
            lines, cards, remaining = _commit(root, review._context, review._item, review._words,
                                              review._model, review=True, exports=review._exports)
            events.put(("transcript", lines))
            events.put(("cards", cards))
            events.put(("asr_gap", engine.summarize_transcription_gaps(remaining) if remaining else ""))
            events.put(("asr_status", "本段已确认补转并保存，原文备份已保留。"))
            succeeded = True
    except (ValueError, OSError) as exc:
        events.put(("warning", "衔接处补转未完成：" + str(exc)))
    except Exception as exc:
        LOG.error("Unexpected conflict review failure (%s)", type(exc).__name__)
        events.put(("warning", "接缝补转出错，原文和原始录音均已保留，请查看日志。"))
    finally:
        events.put(("retry_complete", succeeded))
        events.put(("finished", str(directory)))
    return succeeded


def retry_gap(directory, gap, events, api_key=None, bailian_endpoint="", allow_upload=False,
              model_name=None):
    """Explicit single-window retry. Returns bool and always emits finished last.

    This bypasses the VAD on the selected window only. All real cloud calls
    require an explicit affirmative allow_upload flag. Nothing is forwarded
    to any other application by this function and no audio is ever cleaned up.
    """
    succeeded = False
    try:
        with _LOCK, audio_operation_lease(directory):
            root = _root(directory)
            context = _context(root)
            metadata, _, original_model, _, _, _ = context
            item = _find(context, gap)
            if not item["retryable"]:
                raise ValueError("该时间段已有文字或仅支持试听核对，无法自动覆盖。")
            selected_model = model_name or original_model
            if selected_model in engine.CLOUD_MODELS:
                if allow_upload is not True:
                    raise ValueError("尚未允许将这段缺失音频上传到云端，已停止补转。")
                if not api_key:
                    raise ValueError("使用所选云端模型补转前，请先填写 API 密钥。")
                if original_model not in engine.CLOUD_MODELS:
                    raise ValueError("原课堂记录包含逐词时间标记，不能用整段云端文本覆盖，请改选本机模型。")
            elif selected_model not in engine.LOCAL_MODELS:
                raise ValueError("无法识别所选本机模型，请重新选择。")
            else:
                engine._require_local_model(selected_model)
            start, end = item["_retry_bounds"]
            preview = _write_preview(root, context[3], dict(item, start=start, end=end))
            events.put(("asr_status", "正在补转 {:.0f}–{:.0f} 秒（只处理此段）".format(start, end)))
            vocabulary = metadata.get("course_vocabulary", {})
            if not isinstance(vocabulary, dict):
                vocabulary = {}
            hints = engine._course_context(str(vocabulary.get("topic", "")),
                                           tuple(x for x in vocabulary.get("keywords", []) if isinstance(x, str)))
            if selected_model in engine.CLOUD_MODELS:
                request = engine._cloud_transcriber(selected_model, engine.transcribe_file,
                    bailian_endpoint, hints, check_speech=False)
                result = " ".join(request(preview, api_key).split())
            else:
                model = engine.load_model(selected_model)
                words = engine.recognize(model, preview, start, manual_retry=True, **hints)
                # Exact preview window; never add timestamps beyond it.
                result = [Word(max(start, w.start), min(end, w.end), w.text)
                          for w in words if w.start < end and w.end > start and w.text.strip()]
                if original_model in engine.CLOUD_MODELS:
                    result = " ".join(line.text for line in lines_from_words(result, float(metadata.get("pause_seconds", 1))))
            if not result:
                raise ValueError("此段仍未识别到文字，原有缺段和录音保持不变。")
            lines, cards, remaining = _commit(root, context, item, result, selected_model)
            events.put(("transcript", lines))
            events.put(("cards", cards))
            events.put(("asr_gap", engine.summarize_transcription_gaps(remaining) if remaining else ""))
            events.put(("asr_status", "本段已补转并保存。"))
            succeeded = True
    except (ValueError, OSError, CloudTranscriptionError) as exc:
        # Expected cloud errors contain only sanitized text. Local file
        # errors may include a path, but never request credentials.
        events.put(("warning", "补转未完成：" + str(exc)))
    except Exception as exc:
        LOG.error("Unexpected gap retry failure (%s)", type(exc).__name__)
        events.put(("warning", "补转出错，原始录音已保留，请查看日志。"))
    finally:
        events.put(("retry_complete", succeeded))
        events.put(("finished", str(directory)))
    return succeeded

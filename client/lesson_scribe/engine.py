"""Local and cloud recognition with durable session output."""
import json
import logging
import os
import re
import time
from contextlib import closing
from dataclasses import asdict
from functools import partial
from pathlib import Path
from queue import Empty

from .bailian_asr import BAILIAN_MODEL, transcribe_bailian_wav
from .classroom_notes import CHECKPOINT_SECONDS
from .doubao_asr import DOUBAO_MODEL, transcribe_doubao_wav
from . import model_download
from .openai_transcribe import (CLOUD_MODEL, CloudTranscriptionError,
                                iter_wav_chunks, transcribe_file, transcribe_wav)
from .transcript import TranscriptLine, Word, lines_from_words
from .retention import cleanup_session_audio
from .speech_guard import has_speech, is_digital_silence
from .transcript_guard import leading_course_title_echo_span, strong_hint_echo, suspected_hint_echo
from . import runtime_paths

ROOT = runtime_paths.resource_root()
DEFAULT_MODEL = "small.en"
CLOUD_MODELS = (CLOUD_MODEL, BAILIAN_MODEL, DOUBAO_MODEL)
LOCAL_MODELS = (DEFAULT_MODEL,) + tuple(model_download.OPTIONAL_MODELS)
RECOGNITION_MODELS = CLOUD_MODELS + LOCAL_MODELS
_CLOUD_PROVIDERS = {CLOUD_MODEL: "OpenAI", BAILIAN_MODEL: "百炼", DOUBAO_MODEL: "豆包"}
_BUNDLED_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
if runtime_paths.is_frozen():
    os.environ["HF_HOME"] = str(runtime_paths.cache_root())
else:
    os.environ.setdefault("HF_HOME", str(ROOT / "models" / "cache"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
LOG = logging.getLogger(__name__)


class ModelNotReadyError(FileNotFoundError):
    """An explicitly selected local model has not been installed completely."""


def cloud_provider_name(model_name):
    return _CLOUD_PROVIDERS.get(model_name, "云端")


def local_model_ready(name):
    """A readiness check only; it must never initiate a model download."""
    if name == DEFAULT_MODEL:
        local = ROOT / "models" / name
        return all((local / filename).is_file() for filename in _BUNDLED_FILES)
    if name in model_download.OPTIONAL_MODELS:
        return model_download.model_ready(name)
    return False


def _require_local_model(name):
    if name not in LOCAL_MODELS:
        raise ValueError("当前课畔不支持该本地识别模型。")
    if not local_model_ready(name):
        if name == DEFAULT_MODEL:
            raise ModelNotReadyError("内置英文模型文件不完整，请重新安装课畔。")
        raise ModelNotReadyError(f"{name} 尚未下载完成，请先在识别模型选项中下载。")
    return ROOT / "models" / name if name == DEFAULT_MODEL else model_download.model_path(name)


def load_model(name=DEFAULT_MODEL):
    local = _require_local_model(name)
    from faster_whisper import WhisperModel
    return WhisperModel(str(local), device="cpu", compute_type="int8",
                        cpu_threads=max(1, min(8, (os.cpu_count() or 4) - 2)),
                        download_root=str(runtime_paths.cache_root() if runtime_paths.is_frozen()
                                          else ROOT / "models" / "cache"),
                        local_files_only=True)


class PublishedCards(list):
    """A UI card list with the audio position whose overlap has been settled."""
    def __init__(self, cards, committed_through):
        super().__init__(cards)
        self.committed_through = committed_through


class SessionTranscript:
    def __init__(self, directory, pause_seconds=1.0, interval_seconds=60.0, cloud=False):
        self.directory = Path(directory)
        self.pause_seconds = pause_seconds
        self.interval_seconds = interval_seconds
        self.duration = None
        self.processed_seconds = None
        self.words = []
        self.cloud_lines = [] if cloud else None

    def append(self, words):
        self.words.extend(words)
        self.save()

    def cards(self):
        from .cards import TranscriptCard, cards_from_words
        if self.cloud_lines is not None:
            return [TranscriptCard(round(line.start / self.interval_seconds),
                                   line.start, line.end, line.text)
                    for line in self.cloud_lines]
        return cards_from_words(self.words, self.interval_seconds,
                                self.pause_seconds, self.duration)

    def publish(self, events, lines=None, *, committed_through=None):
        if lines is None:
            lines = self.save()
        events.put(("transcript", lines))
        events.put(("cards", PublishedCards(self.cards(), committed_through)))

    def save(self):
        from .transcript import format_clock, format_srt_timestamp
        lines = (list(self.cloud_lines) if self.cloud_lines is not None
                 else lines_from_words(self.words, self.pause_seconds))
        plain = "\n".join(line.text for line in lines)
        timed = "\n".join("[{}] {}".format(format_clock(line.start), line.text)
                          for line in lines)
        srt = "\n\n".join("{}\n{} --> {}\n{}".format(
            index, format_srt_timestamp(line.start), format_srt_timestamp(line.end), line.text)
            for index, line in enumerate(lines, 1))
        snapshot = {"pause_seconds": self.pause_seconds,
                    "words": [asdict(w) for w in self.words],
                    "lines": [asdict(line) for line in lines]}
        if self.processed_seconds is not None:
            snapshot["processed_seconds"] = self.processed_seconds
        values = {"transcript.txt": plain + ("\n" if plain else ""),
                  "transcript_timed.txt": timed + ("\n" if timed else ""),
                  "transcript.srt": srt + ("\n" if srt else ""),
                  "transcript.json": json.dumps(snapshot, ensure_ascii=False, indent=2),
                  "cards.json": json.dumps([asdict(card) for card in self.cards()],
                                           ensure_ascii=False, indent=2)}
        for name, value in values.items():
            target = self.directory / name
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_text(value, encoding="utf-8")
            temporary.replace(target)
        return lines


class TranscriptionGaps:
    """Persist known gaps independently of the UI and of exported text."""
    def __init__(self, directory, events):
        self.directory = Path(directory)
        self.events = events
        self.ranges = []
        self.reason = None

    def halt(self, reason):
        self.reason = reason
        self.events.put(("asr_halted", reason))

    def add(self, start, end, kind, detail):
        if self.ranges and self.ranges[-1]["kind"] == kind and self.ranges[-1]["detail"] == detail \
                and self.ranges[-1]["end"] is not None \
                and abs(self.ranges[-1]["end"] - start) < 1e-6:
            self.ranges[-1]["end"] = end
        else:
            self.ranges.append({"start": start, "end": end, "kind": kind, "detail": detail})
        try:
            target = self.directory / "transcription_gaps.json"
            temporary = target.with_suffix(".json.tmp")
            temporary.write_text(json.dumps({"ranges": self.ranges}, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            temporary.replace(target)
        except OSError:
            LOG.exception("Could not persist transcription gap information")
            self.events.put(("warning", "未转写时间范围保存失败，请保留录音并查看日志。"))
        self.events.put(("asr_gap", self.summary()))

    def summary(self):
        return summarize_transcription_gaps(self.ranges)


def summarize_transcription_gaps(ranges):
    intervals = sorted((item["start"], item["end"]) for item in ranges
                       if item["end"] is not None)
    total = right = 0.0
    for start, end in intervals:
        total += max(0.0, end - max(right, start))
        right = max(right, end)
    suffix = "及剩余未处理音频" if any(item["end"] is None for item in ranges) else ""
    return ("未转写或待核对约 {:.0f} 秒{} · 详细时间范围：transcription_gaps.json"
            .format(total, suffix))



def _word_midpoint(word):
    return (word.start + word.end) / 2


def _word_key(word):
    return re.sub(r"^[^\w']+|[^\w']+$", "", word.text.strip().casefold())


def _same_overlap_word(old, new):
    # Adjacent identical words may be deliberate repetition. Match only when
    # times overlap (or nearly coincide for very short timestamp estimates).
    distance = abs(_word_midpoint(old) - _word_midpoint(new))
    return (bool(_word_key(old)) and _word_key(old) == _word_key(new)
            and distance <= 0.35
            and (min(old.end, new.end) > max(old.start, new.start) or distance <= 0.08))


def _match_overlap(old, new):
    """Ordered, one-to-one alignment; prefer maximum matches then minimum drift."""
    rows, cols = len(old), len(new)
    scores = [[(0, 0.0)] * (cols + 1) for _ in range(rows + 1)]
    moves = [[0] * (cols + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        for j in range(1, cols + 1):
            candidates = [(scores[i-1][j], 1), (scores[i][j-1], 2)]
            if _same_overlap_word(old[i-1], new[j-1]):
                count, penalty = scores[i-1][j-1]
                candidates.append(((count + 1, penalty - abs(
                    _word_midpoint(old[i-1]) - _word_midpoint(new[j-1]))), 3))
            scores[i][j], moves[i][j] = max(candidates)
    matches = {}
    i, j = rows, cols
    while i and j:
        move = moves[i][j]
        if move == 3:
            matches[i-1] = j-1
            i, j = i-1, j-1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    return matches


def _merge_overlap(committed, pending, words, chunk_start, committed_until):
    # Already published text is immutable. Match the new overlap against both
    # the committed suffix and uncommitted tail, not just the latter.
    recent = []
    for word in reversed(committed):
        if word.end < chunk_start - 0.35:
            break
        recent.append(word)
    recent.reverse()
    previous = recent + pending
    horizon = max((word.end for word in previous), default=committed_until) + 0.35
    candidates = [word for word in words if word.start <= horizon]
    matches = _match_overlap(previous, candidates)
    matched = {index for index in matches.values()}
    unmatched = [word for index, word in enumerate(candidates) if index not in matched]
    unmatched.extend(word for word in words if word.start > horizon)
    latest_committed = _word_midpoint(committed[-1]) if committed else -1.0
    # A newly heard word between the last published word and cutoff can be
    # recovered too without rewriting already delivered text.
    fresh, conflicts = [], []
    for word in unmatched:
        competing = next((old for old in previous
                          if _word_key(old) != _word_key(word)
                          and min(old.end, word.end) - max(old.start, word.start)
                          >= max(0.04, 0.5 * min(old.end - old.start, word.end - word.start))), None)
        if competing is not None:
            # Do not fabricate an utterance by concatenating different
            # recognitions of the same time interval. Keep prior text stable,
            # retain the alternative and recording in the review report.
            conflicts.append("已有 {!r} / 本次 {!r}".format(competing.text.strip(), word.text.strip()))
        elif (_word_midpoint(word) >= committed_until - 1e-6
              or _word_midpoint(word) > latest_committed + 0.001):
            fresh.append(word)
        else:
            conflicts.append("已保存时段内出现新词 {!r}".format(word.text.strip()))
    fresh.extend(pending)
    return sorted(fresh, key=lambda word: (word.start, word.end)), conflicts


def _publish_cloud_chunk(transcript, events, text, start, end):
    text = " ".join(text.split())
    if not text:
        events.put(("warning", "{:.0f}–{:.0f} 秒未返回英文文本，录音已保留。".format(start, end)))
        return False
    # The cloud API returns text only. Keep the measured capture window and
    # leave the word list empty so exports never imply word-level timestamps.
    transcript.cloud_lines.append(TranscriptLine(start, end, text))
    transcript.processed_seconds = end
    transcript.publish(events, committed_through=end)
    return True


def _warn_cloud_chunk(events, start, end, error):
    LOG.warning("Cloud transcription failed at %.3f–%.3f seconds: %s", start, end, error)
    events.put(("warning", "{:.0f}–{:.0f} 秒云端转写失败。{} 录音已保留。".format(start, end, error)))


def _course_context(course_topic, course_keywords):
    context = {}
    if course_topic:
        context["course_topic"] = course_topic
    if course_keywords:
        context["course_keywords"] = course_keywords
    return context


def _cloud_transcriber(model_name, openai_transcriber, bailian_endpoint, context, *, check_speech=True):
    if model_name == BAILIAN_MODEL:
        transcribe = partial(transcribe_bailian_wav, endpoint=bailian_endpoint)
    elif model_name == DOUBAO_MODEL:
        transcribe = transcribe_doubao_wav
    else:
        transcribe = openai_transcriber

    def filter_title(text):
        span = leading_course_title_echo_span(text, context.get("course_topic", ""))
        if not span:
            return text
        remaining = text[span:].strip()
        LOG.info("Filtered standalone course title from cloud recognition")
        if not remaining:
            raise CloudTranscriptionError("识别内容仅重复课程标题，已过滤文字并保留录音供核对。")
        return remaining

    def checked(audio, api_key):
        # Skip silent/noise-only recording windows before paying for recognition.
        if check_speech and not has_speech(audio):
            return None
        text = filter_title(transcribe(audio, api_key, **context))
        if suspected_hint_echo(text, **context):
            if model_name == DOUBAO_MODEL:
                # Do not start a second billable voice request implicitly.
                # Preserve a possible false positive for an explicit gap retry.
                raise CloudTranscriptionError("豆包疑似重复了课前词表内容，已拦截这段文字，录音已保留供核对。")
            LOG.info("Possible course hint echo; retrying without hints")
            text = filter_title(transcribe(audio, api_key))
            if strong_hint_echo(text, **context):
                raise CloudTranscriptionError("疑似重复了课前词表内容，已拦截这段文字并保留录音。")
        return text

    return checked


def _prepare_long_cloud_wav(path, duration_seconds):
    """Create one bounded mono 16 kHz upload without changing the saved recording.

    Native-rate stereo capture can be too large for a two-minute cloud request.
    Reuse the import decoder, allowing a small margin for sample-rate rounding.
    Do not silently drop audio if its decoded length contradicts the segment.
    """
    with closing(iter_wav_chunks(path, duration_seconds + 1.0)) as chunks:
        prepared = next(chunks, None)
        if prepared is None:
            raise CloudTranscriptionError("这段音频为空。")
        if next(chunks, None) is not None:
            raise CloudTranscriptionError("录音长度与分段时长不匹配，无法安全转写此段。")
        return prepared[0]


def _skip_silent_chunk(events, gaps, audio, start, end):
    LOG.info("Skipped audio without detected speech at %.3f–%.3f seconds", start, end)
    if is_digital_silence(audio):
        events.put(("asr_status", "{:.0f}–{:.0f} 秒完全静音，已跳过转写".format(start, end)))
        return False
    detail = "本机未检测到人声，但并非完全静音；此段未转写，录音需保留。"
    events.put(("warning", "{:.0f}–{:.0f} 秒：{}".format(start, end, detail)))
    gaps.add(start, end, "uncertain_silence", detail)
    return True


def _filter_course_title_words(words, course_topic):
    """Strip only a standalone title prefix; retain other words and their times."""
    if not words or not course_topic:
        return words
    text = " ".join(word.text for word in words)
    span = leading_course_title_echo_span(text, course_topic)
    if not span:
        return words
    LOG.info("Filtered standalone course title from local recognition")
    if span >= len(text):
        return []
    remaining = []
    position = 0
    for word in words:
        end = position + len(word.text)
        if end > span:
            trim = max(0, span - position)
            # If the cutoff is only in this word's leading whitespace, keep
            # its original token and timing exactly as emitted.
            piece = word.text[trim:] if word.text[:trim].strip() else word.text
            if piece.strip():
                remaining.append(word if piece == word.text else Word(word.start, word.end, piece))
        position = end + 1  # the single join separator above
    return remaining


def recognize(model, path, offset=0.0, *, course_topic="", course_keywords=(), manual_retry=False):
    """Keep original audio time through the VAD-to-audio timestamp mapping."""
    # Complete digital silence is known, not a heuristic VAD decision. Never
    # seed the language model with course terms on such input.
    if is_digital_silence(path):
        return []
    hints = {}
    if course_topic:
        hints["initial_prompt"] = course_topic
    if course_keywords:
        hints["hotwords"] = ", ".join(course_keywords)
    started = time.monotonic()
    def decode(prompt):
        # Retain the library's normal 400ms of padding around detected speech
        # to protect weak/short syllables. A wider beam offered no accuracy
        # improvement over beam=5 in a local recording comparison, so keep
        # latency low. Do not feed previous model guesses back as a prompt.
        segments, _ = model.transcribe(str(path), language="en", task="transcribe",
            beam_size=5, word_timestamps=True, vad_filter=not manual_retry,
            vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 400},
            condition_on_previous_text=False, hallucination_silence_threshold=2.0, **prompt)
        return [Word(start=offset + word.start, end=offset + word.end, text=word.word)
                for segment in segments for word in segment.words or [] if word.word.strip()]

    words = _filter_course_title_words(decode(hints), course_topic)
    context = _course_context(course_topic, course_keywords)
    if hints and suspected_hint_echo(" ".join(word.text for word in words), **context):
        LOG.info("Possible local course hint echo; retrying without hints")
        words = _filter_course_title_words(decode({}), course_topic)
        if strong_hint_echo(" ".join(word.text for word in words), **context):
            # Do not publish or translate a probable repetition of the prompt.
            # The calling worker treats this as uncertain, retaining audio.
            LOG.warning("Suspected local course hint echo persisted without hints")
            return []
    LOG.info("Recognized %s in %.2fs (%d words)", path, time.monotonic() - started, len(words))
    return words


def transcription_worker(jobs, events, directory, pause_seconds=1.0, model_name=DEFAULT_MODEL,
                         capture_failed=None, delete_audio_after_transcription=False,
                         interval_seconds=60.0, api_key=None, *, course_topic="", course_keywords=(),
                         bailian_endpoint=""):
    cloud = model_name in CLOUD_MODELS
    provider = cloud_provider_name(model_name)
    context = _course_context(course_topic, course_keywords)
    transcribe_chunk = _cloud_transcriber(model_name, transcribe_file, bailian_endpoint, context)
    transcribe_long_chunk = _cloud_transcriber(model_name, transcribe_wav, bailian_endpoint,
                                               context, check_speech=False)
    transcript = SessionTranscript(directory, pause_seconds, interval_seconds, cloud=cloud)
    gaps = TranscriptionGaps(directory, events)
    transcript.processed_seconds = 0.0
    pending = []
    committed_until = 0.0
    model = None
    load_error = False
    had_failure = False
    no_prefetch = object()
    prefetched = no_prefetch
    chunk = None
    try:
        transcript.save()
        if cloud:
            if not api_key:
                load_error = had_failure = True
                events.put(("warning", f"缺少 {provider} API 密钥，录音已保留，可在设置中填写后导入补转。"))
                gaps.halt(f"缺少 {provider} API 密钥")
            else:
                events.put(("asr_status", "云端英文转写已就绪，等待音频"))
        else:
            events.put(("asr_status", "正在加载英文模型，录音可继续…"))
            model = load_model(model_name)
            events.put(("asr_status", "英文模型已就绪，等待音频"))
    except ModelNotReadyError as exc:
        load_error = True
        had_failure = True
        events.put(("warning", str(exc) + " 录音仍会保存，可在下载完成后补转。"))
        gaps.halt(str(exc))
    except Exception:
        LOG.exception("Model loading failed")
        load_error = True
        had_failure = True
        events.put(("warning", "转写准备失败，录音仍会正常保存。稍后可通过“导入录音”补转，详情请查看日志。"))
        gaps.halt("识别模型或转写准备失败")
    try:
        while True:
            if prefetched is no_prefetch:
                chunk = jobs.get()
            else:
                chunk, prefetched = prefetched, no_prefetch
            if chunk is None:
                jobs.task_done()
                break
            previous_end = transcript.duration or 0.0
            cloud_text_published = False
            try:
                transcript.duration = chunk.end
                if load_error:
                    gaps.add(getattr(chunk, "commit_start", chunk.start), chunk.end, "halted", gaps.reason)
                    continue
                if cloud:
                    start = chunk.commit_start
                    events.put(("asr_status", "正在云端转写 {:.0f}–{:.0f} 秒的录音…".format(start, chunk.end)))
                    duration = chunk.end - chunk.start
                    if duration > 30.0 + 1e-6:
                        # Inspect the original for speech and classify silence
                        # from all original channels, even if downmixing could
                        # cancel a signal. Normalize only the network payload.
                        text = (transcribe_long_chunk(_prepare_long_cloud_wav(chunk.path, duration), api_key)
                                if has_speech(chunk.path) else None)
                    else:
                        text = transcribe_chunk(chunk.path, api_key)
                    if text is None:
                        if _skip_silent_chunk(events, gaps, chunk.path, start, chunk.end):
                            had_failure = True
                        continue
                    if _publish_cloud_chunk(transcript, events, text, start, chunk.end):
                        cloud_text_published = True
                        events.put(("asr_status", "本段已保存 · 待处理 {} 段".format(jobs.qsize())))
                    else:
                        had_failure = True
                        gaps.add(start, chunk.end, "empty_result", "云端未返回文字")
                    continue
                events.put(("asr_status", "正在转写 {:.0f}–{:.0f} 秒的录音…".format(chunk.start, chunk.end)))
                words = recognize(model, chunk.path, chunk.start, **context)
                # Preserve uncertain nonzero audio in local mode too.
                if not words and not is_digital_silence(chunk.path):
                    had_failure = True
                    gaps.add(getattr(chunk, "commit_start", chunk.start), chunk.end,
                             "empty_result", "本机未识别出文字，需核对录音")
                    events.put(("warning", "本机转写有部分段落未识别出文字，录音将保留供核对。"))
                fresh, conflicts = _merge_overlap(transcript.words, pending, words,
                                                  chunk.start, committed_until)
                if conflicts:
                    had_failure = True
                    gaps.add(chunk.start, min(chunk.end, committed_until + 1.0),
                             "overlap_conflict", "分段接缝处识别出不同词语，已保留原有文字和录音供核对："
                             + "；".join(conflicts))
                    events.put(("warning", "有一处分段接缝转写不一致，已保留原录音供核对。"))
                final_chunk = getattr(chunk, "final", False)
                if not final_chunk:
                    # If the recorder already stopped on an exact boundary,
                    # its sentinel may have arrived while ASR was working. A
                    # nonblocking lookahead allows this same publish to include
                    # the last second, without delaying live subtitles or
                    # changing the order of any queued chunks.
                    try:
                        prefetched = jobs.get_nowait()
                    except Empty:
                        pass
                    else:
                        final_chunk = prefetched is None
                if final_chunk:
                    # No successor can improve this tail. Publish it together
                    # with the rest of the final interval, not as an extra
                    # partial phrase on the subsequent shutdown flush.
                    cutoff = max(committed_until, chunk.end)
                    ready, pending = fresh, []
                else:
                    cutoff = max(committed_until, chunk.end - 1.0)
                    ready = [w for w in fresh if _word_midpoint(w) < cutoff]
                    pending = [w for w in fresh if _word_midpoint(w) >= cutoff]
                transcript.processed_seconds = cutoff if pending else chunk.end
                transcript.append(ready)
                committed_until = cutoff
                transcript.publish(events, committed_through=committed_until)
                waiting = jobs.qsize() + int(prefetched is not no_prefetch and prefetched is not None)
                events.put(("asr_status", "本段已保存 · 待处理 {} 段".format(waiting)))
            except CloudTranscriptionError as exc:
                had_failure = True
                load_error = exc.terminal
                _warn_cloud_chunk(events, chunk.commit_start, chunk.end, exc)
                gaps.add(chunk.commit_start, chunk.end, "failed", str(exc))
                if exc.terminal:
                    gaps.halt(str(exc))
            except Exception as exc:
                had_failure = True
                if cloud:
                    # Unexpected transport exceptions may contain request data.
                    LOG.error("Unexpected cloud chunk failure (%s)", type(exc).__name__)
                else:
                    LOG.exception("Transcription failed: %s", chunk.path)
                if pending:
                    transcript.append(pending)
                    pending = []
                committed_until = max(committed_until, chunk.end)
                gaps.add(getattr(chunk, "commit_start", chunk.start), chunk.end, "failed", "分段转写异常")
                events.put(("warning", "有一段转写失败，原始录音已保留，稍后可导入补转，详情请查看日志。"))
            finally:
                jobs.task_done()
                if (cloud and not cloud_text_published and transcript.cloud_lines
                        and previous_end // CHECKPOINT_SECONDS < chunk.end // CHECKPOINT_SECONDS):
                    # A quiet/failed tail settles a ten-minute window too.
                    # Advance only the card watermark, without re-saving the
                    # same transcript or requesting another recognition.
                    events.put(("cards", PublishedCards(transcript.cards(), chunk.end)))
        if pending:
            transcript.append(pending)
        transcript.processed_seconds = transcript.duration
        completed_lines = transcript.save()
        transcript.publish(events, completed_lines, committed_through=transcript.duration)
        # The recorder queues its sentinel only AFTER closing the continuous
        # WAV and final chunk. Never purge a partially failed or empty session.
        if delete_audio_after_transcription:
            if had_failure or (capture_failed is not None and capture_failed.is_set()):
                events.put(("retention", "本次转写出现异常，录音已保留以便补转"))
            elif not completed_lines:
                events.put(("retention", "没有识别到文字，录音已保留以便检查"))
            else:
                try:
                    count = cleanup_session_audio(directory)
                    LOG.info("Removed %d session audio files after successful transcription: %s", count, directory)
                    events.put(("retention", "文本已保存，录音已自动清理"))
                except Exception:
                    LOG.exception("Automatic session audio cleanup failed: %s", directory)
                    events.put(("warning", "文本已保存，但录音自动清理未完成；剩余录音可手动删除。"))
    except Exception:
        LOG.exception("Transcript writer failed")
        events.put(("warning", "文字保存出错，请查看日志；录音文件单独保存。"))
        if chunk is not None:
            reason = "转写文件无法保存"
            gaps.halt(reason)
            gaps.add(getattr(chunk, "commit_start", chunk.start), None, "halted", reason)
            # The UI releases the recording directory on 'finished'. The
            # recorder alone sends the sentinel, after flushing its WAV.
            while True:
                remaining = jobs.get() if prefetched is no_prefetch else prefetched
                prefetched = no_prefetch
                jobs.task_done()
                if remaining is None:
                    break
    finally:
        events.put(("finished", str(directory)))


def _import_cloud_audio(path, transcript, events, model_name, api_key, bailian_endpoint, context):
    gaps = TranscriptionGaps(transcript.directory, events)
    if not api_key:
        provider = cloud_provider_name(model_name)
        reason = f"缺少 {provider} API 密钥"
        events.put(("warning", reason + "，请在设置中填写后重新导入录音。"))
        gaps.halt(reason)
        gaps.add(0, None, "halted", reason)
        return
    transcribe_chunk = _cloud_transcriber(model_name, transcribe_wav, bailian_endpoint, context)
    with closing(iter_wav_chunks(path, transcript.interval_seconds)) as chunks:
        for wav_bytes, start, end in chunks:
            events.put(("asr_status", "正在云端转写 {:.0f}–{:.0f} 秒的录音…".format(start, end)))
            try:
                text = transcribe_chunk(wav_bytes, api_key)
            except CloudTranscriptionError as exc:
                _warn_cloud_chunk(events, start, end, exc)
                gaps.add(start, end, "failed", str(exc))
                if exc.terminal:
                    gaps.halt(str(exc))
                    gaps.add(end, None, "halted", str(exc))
                    break
                continue
            if text is None:
                _skip_silent_chunk(events, gaps, wav_bytes, start, end)
                continue
            if not _publish_cloud_chunk(transcript, events, text, start, end):
                gaps.add(start, end, "empty_result", "云端未返回文字")


def import_audio(path, directory, events, pause_seconds=1.0, model_name=DEFAULT_MODEL,
                 interval_seconds=60.0, api_key=None, *, course_topic="", course_keywords=(),
                 bailian_endpoint=""):
    cloud = model_name in CLOUD_MODELS
    context = _course_context(course_topic, course_keywords)
    try:
        transcript = SessionTranscript(directory, pause_seconds, interval_seconds, cloud=cloud)
        if cloud:
            transcript.save()
            _import_cloud_audio(path, transcript, events, model_name, api_key, bailian_endpoint, context)
            return
        events.put(("asr_status", "正在加载模型并转写导入的录音…"))
        model = load_model(model_name)
        words = recognize(model, path, **context)
        transcript.duration = max((word.end for word in words), default=0.0)
        transcript.append(words)
        transcript.publish(events)
    except CloudTranscriptionError as exc:
        LOG.warning("Cloud audio import failed: %s", exc)
        events.put(("warning", str(exc)))
    except ModelNotReadyError as exc:
        events.put(("warning", str(exc)))
    except Exception as exc:
        if cloud:
            LOG.error("Unexpected cloud import failure (%s)", type(exc).__name__)
            events.put(("warning", "导入录音的云端转写失败，已保存的文字仍可查看，详情请查看日志。"))
        else:
            LOG.exception("Imported audio transcription failed")
            events.put(("warning", "导入录音转写失败，请点击“查看日志”查看原因。"))
    finally:
        events.put(("finished", str(directory)))

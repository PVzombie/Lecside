"""Small, dependency-free helpers for pause-based classroom transcripts.

Word timestamps are estimates supplied by the recognizer. A pause here means
the distance from one recognized word's end to the next word's start, rather
than an independent measurement of physical silence.
"""

from dataclasses import asdict, dataclass
import json
import math
from typing import Iterable, List


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class TranscriptLine:
    start: float
    end: float
    text: str


def _milliseconds(seconds: float) -> int:
    value = float(seconds)
    if not math.isfinite(value):
        raise ValueError("Timestamp must be finite")
    return max(0, int(value * 1000 + 0.5))


def format_clock(seconds: float) -> str:
    """Return an elapsed HH:MM:SS clock (hours are not capped at 24)."""
    value = float(seconds)
    if not math.isfinite(value):
        raise ValueError("Timestamp must be finite")
    total = max(0, int(value))
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def format_srt_timestamp(seconds: float) -> str:
    """Return HH:MM:SS,mmm, rounding once before carrying the time units."""
    total = _milliseconds(seconds)
    seconds, milliseconds = divmod(total, 1000)
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def _is_cjk(character: str) -> bool:
    return (
        "\u3400" <= character <= "\u9fff"
        or "\u3040" <= character <= "\u30ff"
        or "\uac00" <= character <= "\ud7af"
    )


def _append_piece(current: str, piece: str) -> str:
    """Preserve recognizer spacing, with a fallback for bare word tokens."""
    if not current:
        return piece.strip()
    clean = piece.strip()
    if not clean:
        return current
    # Some recognizers emit punctuation or contractions as separate words.
    if clean[0] in ",.;:!?%)]}\u3001\u3002\uff0c\uff1b\uff1a\uff01\uff1f\u201d\u2019" or clean.startswith(("'", "\u2019")):
        return current + clean
    if current[-1] in "([{\u201c\u2018" or (_is_cjk(current[-1]) and _is_cjk(clean[0])):
        return current + clean
    return current + " " + clean


def lines_from_words(words: Iterable[Word], pause_seconds: float = 1.0) -> List[TranscriptLine]:
    """Group ordered words, splitting only at gaps of at least pause_seconds.

    Empty tokens are ignored. Overlapping timestamps stay on the current line.
    Input order is retained; this function does not sort recognizer output.
    """
    pause = float(pause_seconds)
    if not math.isfinite(pause) or pause <= 0:
        raise ValueError("pause_seconds must be a positive, finite number")
    lines: List[TranscriptLine] = []
    start = end = 0.0
    text = ""
    for word in words:
        if not word.text.strip():
            continue
        if not math.isfinite(word.start) or not math.isfinite(word.end):
            raise ValueError("Word timestamps must be finite")
        word_start = max(0.0, float(word.start))
        word_end = max(word_start, float(word.end))
        if text and word_start - end >= pause - 1e-7:
            lines.append(TranscriptLine(start, end, text))
            text = ""
        if not text:
            start, end = word_start, word_end
        else:
            end = max(end, word_end)
        text = _append_piece(text, word.text)
    if text:
        lines.append(TranscriptLine(start, end, text))
    return lines


def offset_words(words: Iterable[Word], seconds: float) -> List[Word]:
    """Convert chunk-relative words to session-relative words."""
    offset = float(seconds)
    if not math.isfinite(offset):
        raise ValueError("Offset must be finite")
    return [Word(word.start + offset, word.end + offset, word.text) for word in words]


def lines_to_text(lines: Iterable[TranscriptLine], timestamps: bool = False) -> str:
    """Render one pause-delimited sentence per line, with a final newline."""
    result = []
    for line in lines:
        prefix = f"[{format_clock(line.start)}] " if timestamps else ""
        result.append(prefix + line.text)
    return "\n".join(result) + ("\n" if result else "")


def lines_to_srt(lines: Iterable[TranscriptLine]) -> str:
    blocks = []
    for index, line in enumerate(lines, 1):
        # Very short words still need a positive duration in subtitle players.
        end = max(line.end, line.start + 0.001)
        blocks.append(
            f"{index}\n{format_srt_timestamp(line.start)} --> "
            f"{format_srt_timestamp(end)}\n{line.text}\n"
        )
    return "\n".join(blocks)


def lines_to_json(lines: Iterable[TranscriptLine], indent: int = 2) -> str:
    return json.dumps([asdict(line) for line in lines], ensure_ascii=False, indent=indent) + "\n"

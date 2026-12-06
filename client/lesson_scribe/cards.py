"""Pure, session-relative transcription cards for the classroom interface."""
from dataclasses import dataclass
import math
from typing import Iterable, List, Mapping, Optional

from .transcript import TranscriptLine, Word, format_clock, lines_from_words


@dataclass(frozen=True)
class TranscriptCard:
    key: int
    start: float
    end: float
    text: str


def _positive(value, name):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("{} must be a positive, finite number".format(name))
    return value


def _duration(value):
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("duration must be a nonnegative, finite number")
    return value


def _bucket(start, interval):
    return int(math.floor((max(0.0, start) + 1e-7) / interval))


def _finish(grouped, interval, horizon):
    cards = []
    for key in sorted(grouped):
        start = key * interval
        # Labels describe recording windows. A word crossing a boundary is
        # kept whole in its start window, and is never duplicated next door.
        end = max(start, min(start + interval, horizon))
        cards.append(TranscriptCard(key, start, end, grouped[key]))
    return cards


def cards_from_words(words: Iterable[Word], interval_seconds: float = 60.0,
                     pause_seconds: float = 1.0,
                     duration: Optional[float] = None) -> List[TranscriptCard]:
    """Group committed words into fixed windows, retaining pause-based lines.

    Card keys stay stable as new words arrive. Without an explicit recording
    duration, the latest word's end caps the last visible window. Empty windows
    are omitted. Supplied duration is a recording label, not word clipping.
    """
    interval = _positive(interval_seconds, "interval_seconds")
    pause = _positive(pause_seconds, "pause_seconds")
    horizon = _duration(duration)
    grouped = {}
    latest_end = 0.0
    for word in words:
        if not word.text.strip():
            continue
        if not math.isfinite(word.start) or not math.isfinite(word.end):
            raise ValueError("Word timestamps must be finite")
        key = _bucket(word.start, interval)
        grouped.setdefault(key, []).append(word)
        latest_end = max(latest_end, word.start, word.end, 0.0)
    rendered = {key: "\n".join(line.text for line in lines_from_words(bucket, pause))
                for key, bucket in grouped.items()}
    return _finish(rendered, interval, latest_end if horizon is None else horizon)


def cards_from_lines(lines: Iterable[TranscriptLine],
                     interval_seconds: float = 60.0) -> List[TranscriptCard]:
    """Restore older transcripts without words, assigning each whole line once.

    A historic line spanning windows cannot be split reliably without word
    timestamps, so it belongs to the window containing its start.
    """
    interval = _positive(interval_seconds, "interval_seconds")
    grouped = {}
    latest_end = 0.0
    for line in lines:
        if not line.text.strip():
            continue
        if not math.isfinite(line.start) or not math.isfinite(line.end):
            raise ValueError("Line timestamps must be finite")
        key = _bucket(line.start, interval)
        grouped.setdefault(key, []).append(line.text.strip())
        latest_end = max(latest_end, line.start, line.end, 0.0)
    return _finish({key: "\n".join(texts) for key, texts in grouped.items()},
                   interval, latest_end)


def card_time_range(card: TranscriptCard) -> str:
    return "{} — {}".format(format_clock(card.start), format_clock(card.end))


def card_is_copied(card: TranscriptCard, copied_text_by_key: Mapping[int, str]) -> bool:
    """An extended/revised card must be copied again to regain its check mark."""
    return copied_text_by_key.get(card.key) == card.text


def card_new_text(card: TranscriptCard, copied_text_by_key: Mapping[int, str]) -> str:
    """Return only this card's uncopied suffix, or all text after a revision."""
    previous = copied_text_by_key.get(card.key, "")
    return card.text[len(previous):].lstrip() if card.text.startswith(previous) else card.text


def card_copy_payload(card: TranscriptCard, text: Optional[str] = None) -> str:
    return "[{}]\n{}".format(card_time_range(card), card.text if text is None else text)

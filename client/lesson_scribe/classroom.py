"""Local classroom workflows; no additional API calls or microphone access."""
import json
import math
from pathlib import Path
import re

from .transcript import format_clock

MODES = {"标准 · 30秒": "standard", "快速 · 15秒": "fast", "代听 · 120秒": "listen"}
MODE_LABELS = {value: key for key, value in MODES.items()}
MODE_PRESETS = {"standard": ("30", "1.0"), "fast": ("15", "0.8"), "listen": ("120", "1.5")}
MARK_KINDS = ("重点", "考试", "作业", "截止日期")


def parse_glossary(value):
    """Keep ASR terms separate from Chinese translations; preserve legacy lists."""
    terms = {}
    for line in value.splitlines():
        entries = [line] if "=" in line or "＝" in line else re.split("[,，、;；]+", line)
        for entry in entries:
            term, _, translation = entry.replace("＝", "=").partition("=")
            term = " ".join(term.split())
            translation = " ".join(translation.split())
            if not term:
                if translation:
                    raise ValueError("填写译名前请先写英文术语。")
                continue
            if any(not item.isprintable() or any(c in item for c in "<>") for item in (term, translation) if item):
                raise ValueError("词表不能包含不可见字符，也请去掉 < 和 >。")
            if len(term) > 80 or len(translation) > 100:
                raise ValueError("每个英文术语最多80字，中文译名最多100字。")
            terms[term.casefold()] = (term, translation)
    if len(terms) > 50 or sum(len(term) + len(translation) for term, translation in terms.values()) > 1800:
        raise ValueError("最多50个术语，词表总长度不超过1800字。")
    return tuple(terms.values())


def _write_atomic(path, text):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def read_marks(directory):
    path = Path(directory) / "class_marks.json"
    if not path.exists():
        return []
    values = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(values, list):
        raise ValueError("标记文件格式无效")
    return values


def add_mark(directory, seconds, kind):
    if kind not in MARK_KINDS or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("课堂标记无效")
    marks = read_marks(directory)
    marks.append({"time": round(seconds, 3), "kind": kind})
    _write_atomic(Path(directory) / "class_marks.json", json.dumps(marks, ensure_ascii=False, indent=2))
    return marks


def marks_report(marks, lines, radius=20.0):
    out = ["# 课堂标记", "", "按录音时间定位。下面仅为附近英文转写，不是已经确认的考试信息、作业要求或截止日期。"]
    for mark in marks:
        t = float(mark["time"])
        out.extend(["", "## {} · {}".format(format_clock(t), mark["kind"])])
        nearby = [line for line in lines if line.end >= max(0, t-radius) and line.start <= t+radius]
        if nearby:
            for line in nearby:
                out.append("> [{}–{}] {}".format(format_clock(line.start), format_clock(line.end), line.text.replace("\n", " ")))
        else:
            out.append("（附近没有已保存的文字；请核对原录音。）")
    return "\n".join(out) + "\n"


def save_marks_report(directory, lines):
    marks = read_marks(directory)
    if not marks:
        return ""
    report = marks_report(marks, lines)
    _write_atomic(Path(directory) / "class_marks.md", report)
    return report

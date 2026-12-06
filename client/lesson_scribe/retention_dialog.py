"""Shared recording retention choices for the welcome guide and settings."""
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk
from pathlib import Path

from .controls import BG, FONT, INK, MUTED
from .dialog_layout import CharacterLabel, ScrollSurface, finish_dialog_body


RETENTION_LABELS = {
    "keep": "不自动删除",
    "1h": "1 小时后删除",
    "24h": "24 小时后删除",
    "7d": "7 天后删除",
}
_CHOICES = (
    ("keep", "不自动删除 · 自行管理录音"),
    ("1h", "课后 1 小时删除"),
    ("24h", "课后 24 小时删除（推荐）"),
    ("7d", "课后 7 天删除"),
)


def render_retention_choices(parent, selected):
    """Return the choice controls; changing them alone never saves settings."""
    radios = []
    for key, label in _CHOICES:
        radio = ttk.Radiobutton(parent, text=label, variable=selected, value=key)
        radio.pack(fill="x", pady=(0, 6))
        radios.append(radio)
    return radios


class AudioRetentionDialog(simpledialog.Dialog):
    def __init__(self, parent, current, *, save_root=None):
        self.current = current
        self.save_root = save_root
        self.pending_save_root = None
        self.result = None
        super().__init__(parent, title="录音保存")

    def body(self, master):
        self._dialog_body = master
        self.selected = tk.StringVar(self, value=self.current if self.current in RETENTION_LABELS else "keep")
        self._scroll = ScrollSurface(master, width=500, height=390 if self.save_root is not None else 330,
                                     bg=BG, autofit=True)
        self._scroll.pack(fill="both", expand=True)
        content = self._scroll.content

        def say(text, *, bold=False, muted=False):
            label = CharacterLabel(content, text=text, bg=BG, fg=MUTED if muted else INK,
                                   anchor="w", justify="left", font=(FONT, 11 if bold else 10,
                                                                     "bold" if bold else "normal"))
            self._scroll.wrap(label)
            label.pack(fill="x", pady=(0, 9))

        say("课堂原始录音保留多久？", bold=True)
        say("选择从停止录音起多久自动清理原始录音。英文文字、译文、字幕和课堂标记仍会保留。")
        self.radios = render_retention_choices(content, self.selected)
        say("只对今后开始的正式课堂生效。异常或待补转的录音会先保留，请处理后自行清理。长期保留会占用磁盘空间。",
            muted=True)
        if self.save_root is not None:
            say("课堂记录保存位置", bold=True)
            self.save_location = tk.StringVar(self, value=str(self.save_root))
            path_label = tk.Label(content, textvariable=self.save_location, bg=BG, fg=MUTED,
                                  anchor="w", justify="left", font=(FONT, 10))
            self._scroll.wrap(path_label)
            path_label.pack(fill="x", pady=(0, 5))
            ttk.Button(content, text="更改保存位置", command=self.choose_save_root).pack(anchor="w")
            say("新位置仅用于之后的课堂；已保存文件不会移动。", muted=True)
        return self.radios[0]

    def choose_save_root(self):
        initial = Path(self.pending_save_root or self.save_root)
        while not initial.is_dir() and initial.parent != initial:
            initial = initial.parent
        selected = filedialog.askdirectory(parent=self, title="选择课堂记录保存位置",
                                           initialdir=str(initial), mustexist=True)
        if selected:
            self.pending_save_root = Path(selected)
            self.save_location.set(str(selected))

    def buttonbox(self):
        finish_dialog_body(self, self._dialog_body)
        box = ttk.Frame(self, padding=(12, 9))
        ttk.Button(box, text="保存", command=self.ok, width=11, style="Primary.TButton").pack(side="right")
        ttk.Button(box, text="取消", command=self.cancel, width=11).pack(side="right", padx=(0, 8))
        box.pack(fill="x")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        return self.selected.get() in RETENTION_LABELS

    def apply(self):
        self.result = self.selected.get()

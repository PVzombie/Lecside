"""In-app diagnostics and session files, independent of Explorer permissions."""
import logging
from pathlib import Path
import shutil
import tkinter as tk
from tkinter import filedialog, font, ttk

from .card_view import ThinScrollbar
from .controls import BG, FIELD, FONT, INDIGO, INK, LINE, MUTED, SOFT, WHITE, RoundedButton
from .desktop import copy_text
from .display import display_scale

LOG = logging.getLogger(__name__)
SAVED_TEXT_TYPES = {".txt": ("文本（.txt）", "*.txt"), ".srt": ("字幕（.srt）", "*.srt")}
SAVED_FILE_NAMES = {
    "transcript.txt": "转写正文.txt",
    "transcript_timed.txt": "带时间的转写.txt",
    "transcript.srt": "字幕.srt",
    "translation_zh.txt": "中文译文.txt",
    "classroom_checkpoints.txt": "课堂阶段笔记.txt",
    "classroom_summary.txt": "课堂总结.txt",
    "warnings.txt": "转写异常说明.txt",
    "source.txt": "导入来源.txt",
}


def read_tail(path, max_bytes=128_000):
    path = Path(path)
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - max_bytes))
            value = stream.read(max_bytes).decode("utf-8-sig", errors="replace")
        if size > max_bytes:
            value = "（仅显示文件末尾部分）\n" + (value.partition("\n")[2] if "\n" in value else value)
        return value or "（文件目前为空）"
    except OSError as exc:
        return "无法读取文件：{}\n\n{}: {}".format(path, type(exc).__name__, exc)


def _viewer_font(window):
    installed = set(font.families(window))
    return next((name for name in ("Noto Sans SC", "DengXian", "等线", FONT) if name in installed), "Segoe UI")


def _viewer_chrome(parent, title, *, height):
    """Shared title, document surface and action bar, sized to the screen DPI."""
    window = tk.Toplevel(parent)
    window.title(title)
    window.configure(bg=BG)
    scale = display_scale(window)
    width = min(round(850 * scale), round(window.winfo_screenwidth() * .9))
    height = min(round(height * scale), round(window.winfo_screenheight() * .86))
    x = max(0, min(window.winfo_screenwidth() - width, parent.winfo_rootx() + (parent.winfo_width() - width) // 2))
    y = max(0, min(window.winfo_screenheight() - height, parent.winfo_rooty() + (parent.winfo_height() - height) // 2))
    window.geometry(f"{width}x{height}+{x}+{y}")
    window.minsize(min(width, round(480 * scale)), min(height, round(330 * scale)))
    window.columnconfigure(0, weight=1)
    window.rowconfigure(1, weight=1)
    family = _viewer_font(window)
    inset = round(22 * scale)
    header = tk.Frame(window, bg=WHITE, padx=inset, pady=round(15 * scale))
    header.grid(row=0, column=0, sticky="ew")
    tk.Label(header, text=title, anchor="w", fg=INK, bg=WHITE,
             font=(family, 17, "bold")).pack(fill="x")
    body = tk.Frame(window, bg=BG, padx=inset, pady=round(14 * scale))
    body.grid(row=1, column=0, sticky="nsew")
    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)
    footer = tk.Frame(window, bg=WHITE, padx=inset, pady=round(11 * scale))
    footer.grid(row=2, column=0, sticky="ew")
    status = tk.StringVar(master=window)
    status_label = tk.Label(footer, textvariable=status, fg=MUTED, bg=WHITE,
                            font=(family, 10), anchor="w", justify="left", wraplength=width - 2 * inset)
    status_label.pack(fill="x", pady=(0, round(9 * scale)))
    footer.bind("<Configure>", lambda event: status_label.configure(wraplength=max(180, event.width - 2 * inset)))
    controls = tk.Frame(footer, bg=WHITE)
    controls.pack(fill="x")
    return window, header, body, controls, status, family, scale


def _subtitle(header, value, family, *, label=None):
    """Keep long paths selectable and horizontally scrollable, without wrapping the header."""
    if label:
        tk.Label(header, text=label, anchor="w", bg=WHITE, fg=MUTED, font=(family, 9)).pack(
            fill="x", pady=(8, 3))
    field = tk.Frame(header, bg=FIELD, highlightbackground=LINE, highlightthickness=1,
                     padx=10, pady=7)
    field.pack(fill="x", pady=(3, 0))
    entry = tk.Entry(field, font=(family, 10), bg=FIELD, fg=INK, readonlybackground=FIELD,
                     selectbackground=SOFT, selectforeground=INDIGO, relief="flat", borderwidth=0,
                     highlightthickness=0, takefocus=1)
    entry.insert(0, value)
    entry.configure(state="readonly")
    entry.pack(fill="x")
    return entry


def _viewer_scrollbar(parent, command, scale):
    scrollbar = ThinScrollbar(parent, command, scale)
    scrollbar.configure(bg=WHITE)
    def wheel(event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            command("scroll", -steps if event.delta > 0 else steps, "units")
        return "break"
    scrollbar.bind("<MouseWheel>", wheel)
    return scrollbar


def _scroll_update(scrollbar, first, last):
    scrollbar.set(first, last)
    if float(first) <= 0 and float(last) >= 1:
        scrollbar.grid_remove()
    else:
        scrollbar.grid()


def _document_surface(body):
    surface = tk.Frame(body, bg=WHITE, highlightthickness=1, highlightbackground=LINE)
    surface.grid(row=0, column=0, sticky="nsew")
    surface.columnconfigure(0, weight=1)
    surface.rowconfigure(0, weight=1)
    return surface


def show_text(parent, title, value, subtitle="", export_name="text.txt", *, export_source=None):
    window, header, body, controls, status, family, scale = _viewer_chrome(parent, title, height=560)
    if subtitle:
        _subtitle(header, subtitle, family)
    extension = ".srt" if Path(export_name).suffix.casefold() == ".srt" else ".txt"
    export_label = "另存为字幕" if extension == ".srt" else "另存为文本"
    status.set(f"选中文字后按 Ctrl+C 复制，也可点击「{export_label}」。")
    surface = _document_surface(body)
    text_font = ("Consolas", 10) if title == "诊断日志" else (family, 11)
    scrollbar = _viewer_scrollbar(surface, lambda *args: area.yview(*args), scale)
    scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 4), pady=4)
    area = tk.Text(surface, wrap="word", font=text_font, undo=False, bg=WHITE, fg=INK,
                   selectbackground=SOFT, selectforeground=INK, insertbackground=INDIGO,
                   relief="flat", highlightthickness=0, borderwidth=0, padx=round(15*scale),
                   pady=round(14*scale), spacing3=round(3*scale),
                   yscrollcommand=lambda first, last: _scroll_update(scrollbar, first, last))
    area.grid(row=0, column=0, sticky="nsew")
    area.insert("1.0", value)
    # Keep the native selection/copy bindings while preventing edits.
    area.bind("<Key>", lambda event: None if event.state & 0x4 or
              event.keysym in ("Left", "Right", "Up", "Down", "Home", "End", "Next", "Prior") else "break")
    area.bind("<<Paste>>", lambda _: "break")
    area.bind("<<Cut>>", lambda _: "break")

    def select_all(_event=None):
        area.tag_add("sel", "1.0", "end-1c")
        return "break"

    area.bind("<Control-a>", select_all)
    def copy():
        try:
            copy_text(window, value)
            status.set("已复制，可直接到其他软件中粘贴。")
        except Exception as exc:
            LOG.exception("Viewer clipboard copy failed")
            select_all()
            area.focus_set()
            status.set(f"复制失败（{exc}）。可尝试按 Ctrl+C，或点击「{export_label}」。")

    def export():
        target = filedialog.asksaveasfilename(parent=window, title=export_label,
            initialfile=export_name, defaultextension=extension, filetypes=[SAVED_TEXT_TYPES[extension]])
        if target:
            try:
                destination = Path(target)
                if export_source is None:
                    destination.write_text(value, encoding="utf-8-sig")
                elif destination.resolve() != export_source.resolve():
                    shutil.copyfile(export_source, destination)
                status.set("已保存到：" + target)
            except OSError as exc:
                status.set("保存失败：" + str(exc))
    RoundedButton(controls, "复制全部", copy, variant="primary", width=112).pack(side="left")
    RoundedButton(controls, export_label, export, variant="surface", width=112).pack(side="left", padx=8)
    RoundedButton(controls, "关闭", window.destroy, variant="quiet", width=80).pack(side="right")
    return window


def show_logs(parent, path):
    for handler in logging.getLogger().handlers:
        handler.flush()
    return show_text(parent, "诊断日志", read_tail(path), str(path), "Lecside-log.txt")


def show_files(parent, directory):
    directory = Path(directory)
    window, header, body, controls, status, family, scale = _viewer_chrome(parent, "已保存的课堂文件", height=520)
    text_font = (family, 11)
    line_height = font.Font(root=window, font=text_font).metrics("linespace")
    style = ttk.Style(window)
    style.configure("SavedFiles.Treeview", font=text_font, rowheight=line_height + round(17*scale),
                    background=WHITE, fieldbackground=WHITE, foreground=INK, borderwidth=0, relief="flat")
    try:
        style.layout("SavedFiles.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    except tk.TclError:
        pass
    style.map("SavedFiles.Treeview", background=[("selected", SOFT)], foreground=[("selected", INDIGO)])
    style.configure("SavedFiles.Treeview.Heading", font=(family, 10, "bold"), padding=(12, 8),
                    background=BG, foreground=MUTED, borderwidth=0, relief="flat")
    style.map("SavedFiles.Treeview.Heading", background=[("active", BG), ("pressed", BG)])
    _subtitle(header, str(directory), family, label="当前目录")
    status.set("双击文件夹可进入，双击文本（.txt）或字幕（.srt）可预览。")
    files = _document_surface(body)
    tree = ttk.Treeview(files, columns=("size",), show="tree headings", selectmode="browse", height=5,
                        style="SavedFiles.Treeview")
    tree.heading("#0", text="文件 / 课堂", anchor="w")
    tree.heading("size", text="大小", anchor="e")
    tree.column("size", width=round(94 * scale), anchor="e", stretch=False)
    tree.grid(row=0, column=0, sticky="nsew", padx=(3, 5), pady=3)
    tree.tag_configure("alternate", background=FIELD)
    scrollbar = _viewer_scrollbar(files, tree.yview, scale)
    scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 4), pady=4)
    tree.configure(yscrollcommand=lambda first, last: _scroll_update(scrollbar, first, last))
    items = {}
    try:
        for index, item in enumerate(sorted(directory.iterdir(), key=lambda item: (not item.is_dir(), item.name))):
            is_directory = item.is_dir()
            if is_directory and item.name.casefold() == "audio":
                continue
            if not is_directory and (item.suffix.casefold() not in SAVED_TEXT_TYPES or not item.is_file()):
                continue
            key = str(index)
            items[key] = item
            size = "文件夹" if is_directory else "{:.1f} KB".format(item.stat().st_size / 1024)
            name = item.name if is_directory else SAVED_FILE_NAMES.get(item.name.casefold(), item.name)
            tree.insert("", "end", iid=key, text=name, values=(size,), tags=("alternate",) if len(items) % 2 == 0 else ())
        if not items:
            status.set("此文件夹暂无可查看的文本或字幕。")
    except OSError as exc:
        status.set("无法读取保存目录：" + str(exc))

    def selected():
        choice = tree.selection()
        return items.get(choice[0]) if choice else None

    def preview(_event=None):
        item = selected()
        if item is None:
            status.set("请先选择一个文件或课堂文件夹。")
        elif item.is_dir():
            show_files(window, item)
        elif item.suffix.casefold() in SAVED_TEXT_TYPES:
            name = SAVED_FILE_NAMES.get(item.name.casefold(), item.name)
            show_text(window, name, read_tail(item, 500_000), str(item), item.name, export_source=item)

    def export():
        item = selected()
        if item is None or item.suffix.casefold() not in SAVED_TEXT_TYPES or not item.is_file():
            status.set("请先选择要另存的文本或字幕。")
            return
        suffix = item.suffix.casefold()
        target = filedialog.asksaveasfilename(parent=window, title="另存选中文件", initialfile=item.name,
            defaultextension=item.suffix, filetypes=[SAVED_TEXT_TYPES[suffix]])
        if target:
            try:
                if Path(target).resolve() != item.resolve():
                    shutil.copyfile(str(item), target)
                status.set("已保存到：" + target)
            except OSError as exc:
                status.set("保存失败：" + str(exc))
    tree.bind("<Double-1>", preview)
    RoundedButton(controls, "查看选中项", preview, variant="primary", width=114).pack(side="left")
    RoundedButton(controls, "另存选中文件", export, variant="surface", width=132).pack(side="left", padx=8)
    RoundedButton(controls, "关闭", window.destroy, variant="quiet", width=80).pack(side="right")
    return window

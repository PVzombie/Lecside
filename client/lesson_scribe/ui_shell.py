"""Lightweight desktop shell for LessonScribe's recording and reading views."""
import tkinter as tk
from tkinter import ttk

from .card_view import TranscriptCards, ThinScrollbar
from .controls import (BG, DANGER, FONT, INDIGO, INK, LINE, MUTED, SOFT, WHITE,
                       RoundedButton, style_selection_controls, style_dialog_buttons)
from .classroom import MARK_KINDS, MODES
from .display import display_scale
from .engine import RECOGNITION_MODELS
from .refresh_art import AnimatedArtwork, load_refresh_image
from .zhihu_search_dialog import open_zhihu_search
from . import __version__

MONITOR = WHITE
SIDEBAR = "#F7F9FC"


class LevelMeter(tk.Canvas):
    """Reflect the actual capture level while the recorder is active."""
    def __init__(self, parent, **kwargs):
        scale = display_scale(parent)
        super().__init__(parent, height=round(11 * scale), width=round(92 * scale),
                         bg=parent.cget("background"),
                         highlightthickness=0, **kwargs)
        self.value = 0.0
        self.recording = False
        self.bind("<Configure>", lambda _event: self._draw())

    def __setitem__(self, key, value):
        if key == "value":
            self.value = max(0.0, min(100.0, float(value)))
            self._draw()
        else:
            super().__setitem__(key, value)

    def __getitem__(self, key):
        return self.value if key == "value" else super().__getitem__(key)

    def set_recording(self, recording):
        if self.recording != bool(recording):
            self.recording = bool(recording)
            self._draw()

    def _draw(self):
        self.delete("all")
        height = max(5, self.winfo_height())
        inset = max(2, height * 0.28)
        left, right = inset, max(inset + 1, self.winfo_width() - inset)
        middle = height / 2
        self.create_line(left, middle, right, middle, fill=LINE,
                         width=2 * inset, capstyle="round")
        if self.recording and self.value:
            end = left + (right - left) * self.value / 100
            self.create_line(left, middle, end, middle, fill=INDIGO,
                             width=2 * inset, capstyle="round")


class ActivityBadge(tk.Canvas):
    """Recording status is visible even when there is no audio input."""
    def __init__(self, parent):
        self._display_scale = display_scale(parent)
        super().__init__(parent, width=round(88 * self._display_scale),
                         height=round(26 * self._display_scale), highlightthickness=0,
                         bg=parent.cget("background"))
        self.recording = self.active = False
        self.attention = False
        self._draw()

    def _draw(self):
        self.delete("all")
        if self.recording:
            text, color, pill = "录音中", DANGER, "#FCECEF"
        elif self.active:
            text, color, pill = "转写中", INDIGO, SOFT
        elif self.attention:
            text, color, pill = "未选模型", "#B45309", "#FEF3C7"
        else:
            text, color, pill = "就绪", MUTED, "#EFF2F9"
        self.create_rectangle(13, 1, 75, 25, fill=pill, outline=pill)
        self.create_oval(1, 1, 25, 25, fill=pill, outline=pill)
        self.create_oval(63, 1, 87, 25, fill=pill, outline=pill)
        self.create_oval(12, 10, 18, 16, fill=color, outline="")
        self.create_text(51, 13, text=text, fill=color, font=(FONT, 9, "bold"))
        self.scale("all", 0, 0, self._display_scale, self._display_scale)

    def set_activity(self, recording, active):
        recording, active = bool(recording), bool(active)
        if (recording, active) == (self.recording, self.active):
            return
        self.recording, self.active = recording, active
        self._draw()

    def set_attention(self,attention):
        if bool(attention)!=self.attention:
            self.attention=bool(attention)
            self._draw()


def _text(parent, text=None, variable=None, *, size=10, color=INK,
          bold=False, bg=None, **kwargs):
    if bg is None:
        bg=parent.cget("background")
    values = {"text": text} if variable is None else {"textvariable": variable}
    return tk.Label(parent, bg=bg, fg=color, font=(FONT, size, "bold" if bold else "normal"),
                    anchor="w", **values, **kwargs)


def _styles(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.option_add("*Font", (FONT, 10))
    root.option_add("*Frame.background", BG)
    root.option_add("*Toplevel.background", BG)
    root.option_add("*Listbox.background", WHITE)
    root.option_add("*Listbox.foreground", INK)
    root.option_add("*Listbox.selectBackground", SOFT)
    root.option_add("*Listbox.selectForeground", INDIGO)
    root.option_add("*Listbox.selectBorderWidth", 0)
    root.option_add("*Listbox.highlightColor", INDIGO)
    root.option_add("*Listbox.relief", "flat")
    root.option_add("*Text.background", WHITE)
    root.option_add("*Text.foreground", INK)
    root.option_add("*Text.selectBackground", SOFT)
    root.option_add("*Text.highlightColor", INDIGO)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=INK, font=(FONT, 10))
    style.configure("TButton", background=SOFT, foreground=INDIGO, borderwidth=0,
                    font=(FONT, 10), padding=(12, 9), focuscolor=SOFT)
    style.map("TButton", background=[("disabled", "#F0F2F7"), ("active", "#E3E7FF")],
              foreground=[("disabled", "#A7AFC0")])
    style.configure("Primary.TButton", background=INDIGO, foreground=WHITE,
                    font=(FONT, 10, "bold"), padding=(17, 11), focuscolor=INDIGO)
    style.map("Primary.TButton", background=[("disabled", "#DEDAEE"), ("active", "#4448A8")],
              foreground=[("disabled", "#9CA5BC")])
    style.configure("Quiet.TButton", background=WHITE, foreground=MUTED,
                    font=(FONT, 9), padding=(8, 7), focuscolor=WHITE)
    style.map("Quiet.TButton", background=[("active", "#F0F3FA")],
              foreground=[("disabled", "#ADB5C5")])
    style_selection_controls(root, style)
    style_dialog_buttons(root, style)
    style.configure("Vertical.TScrollbar", background="#CFD7EB", troughcolor=BG,
                    borderwidth=0, arrowsize=10, relief="flat")
    style.configure("Treeview", background=WHITE, fieldbackground=WHITE,
                    foreground=INK, font=(FONT, 10), rowheight=round(32*display_scale(root)), borderwidth=0)
    style.configure("Treeview.Heading", background=BG, foreground=MUTED,
                    font=(FONT, 10, "bold"), relief="flat")
    style.map("Treeview", background=[("selected", SOFT)], foreground=[("selected", INDIGO)])
    style.configure("TCheckbutton", background=BG, foreground=INK, font=(FONT, 10))
    style.configure("TRadiobutton", background=BG, foreground=INK, font=(FONT, 10))
    style.configure("Horizontal.TProgressbar", background=INDIGO, troughcolor="#E5E8F2",
                    bordercolor=BG, lightcolor=INDIGO, darkcolor=INDIGO, thickness=round(8*display_scale(root)))
    style.configure("TLabelframe", background=BG, bordercolor=LINE)
    style.configure("TLabelframe.Label", background=BG, foreground=MUTED)


def _settings_label(parent, caption, asset, **kwargs):
    icon = load_refresh_image(parent, f"settings-{asset}")
    label = _text(parent, caption, image=icon or "", compound="left", **kwargs)
    label.setting_icon = icon
    return label


def build_shell(app):
    root = app.root
    scale = display_scale(root)
    _styles(root)
    root.configure(bg=BG)
    root.grid_rowconfigure(0, weight=1)
    root.grid_columnconfigure(1, weight=1)
    sidebar = tk.Frame(root, width=round(296 * scale), bg=SIDEBAR,
                       padx=round(20 * scale), pady=round(19 * scale),
                       highlightbackground=LINE, highlightthickness=1)
    sidebar.grid(row=0, column=0, sticky="nsew")
    sidebar.grid_propagate(False)
    sidebar.grid_columnconfigure(0, weight=1)
    sidebar.grid_rowconfigure(2, weight=1)
    def resize_sidebar(event):
        if event.widget is root:
            logical=event.width/max(.1,scale)
            sidebar.configure(width=round((276 if logical<1060 else 296)*scale))
    root.bind("<Configure>",resize_sidebar,add="+")
    app._shell_images = []

    brand = tk.Frame(sidebar, bg=SIDEBAR)
    brand.grid(row=0, column=0, sticky="ew", pady=(0, 15))
    icon = load_refresh_image(root, "brand")
    if icon is not None:
        app._shell_images.append(icon)
        tk.Label(brand, image=icon, bg=SIDEBAR).pack(side="left", padx=(0, 9))
    brand_words = tk.Frame(brand, bg=SIDEBAR)
    brand_words.pack(side="left")
    _text(brand_words, "课畔", size=17, bold=True).pack(anchor="w")
    _text(brand_words, "LECSIDE", size=8, color=MUTED).pack(anchor="w", pady=(3,0))
    tk.Frame(sidebar, bg=LINE, height=1).grid(row=1, column=0, sticky="ew", pady=(0, 13))

    # The recording actions always stay visible, even on a laptop where the
    # effective height is reduced by Windows display scaling.
    settings_host=tk.Frame(sidebar,bg=SIDEBAR)
    settings_host.grid(row=2,column=0,sticky="nsew")
    settings_host.rowconfigure(0,weight=1);settings_host.columnconfigure(0,weight=1)
    settings_canvas=tk.Canvas(settings_host,bg=SIDEBAR,highlightthickness=0,borderwidth=0,height=1,width=1)
    settings_canvas.grid(row=0,column=0,sticky="nsew")
    settings_bar=ThinScrollbar(settings_host,settings_canvas.yview,scale)
    settings_bar.configure(bg=SIDEBAR)
    settings_bar.grid(row=0,column=1,sticky="ns")
    def settings_scroll(first,last):
        settings_bar.set(first,last)
        if float(last)-float(first)<.9999:
            settings_bar.grid()
        else:
            settings_bar.grid_remove()
    settings_canvas.configure(yscrollcommand=settings_scroll)
    settings = tk.Frame(settings_canvas, bg=SIDEBAR)
    settings_window=settings_canvas.create_window(0,0,window=settings,anchor="nw")
    settings_canvas.bind("<Configure>",lambda event:settings_canvas.itemconfigure(settings_window,width=max(1,event.width)))
    settings.bind("<Configure>",lambda event:settings_canvas.configure(scrollregion=settings_canvas.bbox("all")))
    def scroll_settings(event):
        if str(event.widget).startswith(str(settings_host)) and event.widget.winfo_class() not in ("TCombobox","TScrollbar"):
            first,last=settings_canvas.yview()
            if last-first<.999 and event.delta:
                settings_canvas.yview_scroll(-int(event.delta/120) or (-1 if event.delta>0 else 1),"units")
                return "break"
    root.bind("<MouseWheel>",scroll_settings,add="+")
    settings.grid_columnconfigure(0, weight=1)
    settings_head = tk.Frame(settings, bg=SIDEBAR)
    settings_head.grid(row=0, column=0, sticky="ew", pady=(0, 11))
    heading_labels = tk.Frame(settings_head, bg=SIDEBAR)
    heading_labels.pack(side="left", fill="x", expand=True)
    _text(heading_labels, "录音设置", size=11, bold=True, color=INK).pack(anchor="w")
    _text(heading_labels, variable=app.audio_retention_label, size=9, color=MUTED).pack(anchor="w", pady=(3, 0))
    app.audio_retention_button = RoundedButton(settings_head, "录音保存", app.edit_audio_retention,
                                               variant="surface", width=82)
    app.audio_retention_button.pack(side="right", padx=(5, 0))
    _settings_label(settings, " 声音来源", "source", size=10).grid(row=1, column=0, sticky="w", pady=(0, 4))
    app.source_box = ttk.Combobox(settings, textvariable=app.source, state="readonly", width=21, style="Lesson.TCombobox",
        values=["麦克风 · 线下课堂", "电脑声音 · 线上课堂"])
    app.source_box.grid(row=2, column=0, sticky="ew", pady=(0, 10))
    app.source_box.bind("<<ComboboxSelected>>", lambda _event: app.change_audio_source())
    device_head = tk.Frame(settings, bg=SIDEBAR)
    device_head.grid(row=3, column=0, sticky="ew", pady=(0, 3))
    _settings_label(device_head, " 录音设备", "device", size=10).pack(side="left")
    app.refresh_button = RoundedButton(device_head, "刷新", app.refresh_devices, variant="surface", width=48)
    app.refresh_button.pack(side="right")
    app.device_box = ttk.Combobox(settings, textvariable=app.device, state="readonly", width=21, style="Lesson.TCombobox")
    app.device_box.grid(row=4, column=0, sticky="ew", pady=(0, 14))
    app.device_box.bind("<<ComboboxSelected>>", lambda _event: app.remember_audio_device())
    model_head = tk.Frame(settings, bg=SIDEBAR)
    model_head.grid(row=5, column=0, sticky="ew", pady=(0, 4))
    _settings_label(model_head, " 英文识别模型", "model", size=10).pack(side="left")
    app.key_button = RoundedButton(model_head, "云端密钥", app.configure_cloud, variant="surface", width=76)
    app.key_button.pack(side="right")
    app.api_guide_button = RoundedButton(model_head, "攻略", app.open_selected_api_guide, variant="surface", width=44)
    model_box = ttk.Combobox(settings, textvariable=app.model, state="readonly", width=21, style="Lesson.TCombobox",
                            values=RECOGNITION_MODELS)
    model_box.grid(row=6, column=0, sticky="ew", pady=(0, 5))
    model_box.bind("<<ComboboxSelected>>", lambda _event: app.change_model())
    model_note_label=_text(settings, variable=app.model_note, size=9, color=MUTED,
          wraplength=round(255*scale), justify="left")
    model_note_label.grid(row=7, column=0, sticky="ew", pady=(2, 8))
    model_note_label.bind("<Configure>",lambda event:model_note_label.configure(wraplength=max(120,event.width-2)))
    vocabulary = tk.Frame(settings, bg=SIDEBAR)
    vocabulary.grid(row=8, column=0, sticky="ew", pady=(0, 8))
    app.course_vocab_button = RoundedButton(vocabulary, "课前词表", app.edit_course_vocab,
        width=101, variant="surface", icon=load_refresh_image(root, "vocabulary"))
    app.course_vocab_button.pack(side="left", padx=(0, 10))
    _text(vocabulary, variable=app.course_vocab_status, size=9, color=MUTED,
          wraplength=round(125 * scale), justify="left").pack(side="left", fill="x", expand=True)
    two = tk.Frame(settings, bg=SIDEBAR)
    two.grid(row=9, column=0, sticky="ew")
    two.grid_columnconfigure((0, 1), weight=1)
    _settings_label(two, " 转写间隔 / 秒", "interval", size=9, color=MUTED).grid(row=0, column=0, sticky="w", pady=(0, 6))
    _settings_label(two, " 停顿换行 / 秒", "pause", size=9, color=MUTED).grid(row=0, column=1, sticky="w", padx=(10, 0), pady=(0, 6))
    interval_box = ttk.Combobox(two, textvariable=app.interval, state="readonly", width=6,
                                style="Lesson.TCombobox", values=["15", "30", "60", "120"])
    interval_box.grid(row=1, column=0, sticky="ew")
    interval_box.bind("<<ComboboxSelected>>", lambda _event: app.change_interval())
    pause_box = ttk.Combobox(two, textvariable=app.pause, state="readonly", width=6,
                             style="Lesson.TCombobox", values=["0.8", "1.0", "1.2", "1.5", "2.0"])
    pause_box.grid(row=1, column=1, sticky="ew", padx=(10, 0))
    app.option_boxes = [model_box, interval_box, pause_box]
    app.interval_box, app.pause_box = interval_box, pause_box

    actions = tk.Frame(sidebar, bg=SIDEBAR)
    actions.grid(row=4, column=0, sticky="sew", pady=(10, 0))
    actions.grid_columnconfigure((0, 1), weight=1, uniform="recording-actions")
    tk.Frame(actions, bg=LINE, height=1).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 11))
    app.start_button = RoundedButton(actions, "开始上课", app.start, variant="primary", width=104, height=46)
    app.start_button.grid(row=1, column=0, sticky="ew", padx=(0, 4))
    app.stop_button = RoundedButton(actions, "停止并保存", app.stop, variant="danger",
                                   state="disabled", width=104, height=46)
    app.stop_button.grid(row=1, column=1, sticky="ew", padx=(4, 0))
    app.test_button = RoundedButton(actions, "试录 10 秒", lambda: app.start(test=True),
                                   variant="surface", width=100, height=38)
    app.test_button.grid(row=2, column=0, sticky="ew", padx=(0, 4), pady=(7, 0))
    app.import_button = RoundedButton(actions, "导入录音", app.import_file, width=105, height=38, variant="surface",
                                      icon=load_refresh_image(root, "import"))
    app.import_button.grid(row=2, column=1, sticky="ew", padx=(4, 0), pady=(7, 0))
    version_label=_text(actions, "v" + __version__, size=8, color=MUTED)
    version_label.grid(row=3, column=0, columnspan=2, sticky="w", pady=(10,0))
    action_layout=[None]
    def resize_actions(event):
        if event.widget is not root:
            return
        stacked=event.height/max(.1,scale)>=760
        if action_layout[0]==stacked:
            return
        action_layout[0]=stacked
        if stacked:
            app.start_button.grid(row=1,column=0,columnspan=2,sticky="ew",padx=0,pady=0)
            app.stop_button.grid(row=2,column=0,columnspan=2,sticky="ew",padx=0,pady=(6,0))
            app.test_button.grid(row=3,column=0,columnspan=1,sticky="ew",padx=(0,4),pady=(7,0))
            app.import_button.grid(row=3,column=1,columnspan=1,sticky="ew",padx=(4,0),pady=(7,0))
            version_label.grid(row=4,column=0,columnspan=2,sticky="w",pady=(9,0))
        else:
            app.start_button.grid(row=1,column=0,columnspan=1,sticky="ew",padx=(0,4),pady=0)
            app.stop_button.grid(row=1,column=1,columnspan=1,sticky="ew",padx=(4,0),pady=0)
            app.test_button.grid(row=2,column=0,columnspan=1,sticky="ew",padx=(0,4),pady=(7,0))
            app.import_button.grid(row=2,column=1,columnspan=1,sticky="ew",padx=(4,0),pady=(7,0))
            version_label.grid(row=3,column=0,columnspan=2,sticky="w",pady=(9,0))
    root.bind("<Configure>",resize_actions,add="+")

    main = tk.Frame(root, bg=BG)
    main.grid(row=0, column=1, sticky="nsew")
    main.grid_columnconfigure(0, weight=1)
    main.grid_rowconfigure(2, weight=1)
    header = tk.Frame(main, bg=WHITE, padx=round(22 * scale), pady=round(9 * scale))
    header.grid(row=0, column=0, sticky="ew")
    header.grid_columnconfigure(0, weight=1)
    _text(header, "课堂转写", size=19, bold=True).grid(row=0, column=0, sticky="w")
    app.mode_box = ttk.Combobox(header, textvariable=app.mode, state="readonly",
                                width=14, values=list(MODES), style="Lesson.TCombobox")
    app.mode_box.grid(row=0, column=1, sticky="e", padx=(0, round(10 * scale)))
    app.mode_box.bind("<<ComboboxSelected>>", lambda _event: app.change_mode())
    app.companion_button = RoundedButton(header, "AI 陪读设置", app.edit_companion,
                                         variant="surface", width=104, height=34)
    app.companion_button.grid(row=0,column=2,sticky="e")
    companion_copy = _text(header,variable=app.companion_status,size=9,color=MUTED,justify="left",wraplength=560)
    companion_copy.grid(row=1,column=0,columnspan=3,sticky="ew",pady=(5,0))
    header.bind("<Configure>", lambda event: companion_copy.configure(wraplength=max(160, event.width - round(48*scale))))
    tk.Frame(main, bg=LINE, height=1).grid(row=1, column=0, sticky="ew")

    workspace = tk.Frame(main, bg=BG, padx=round(22 * scale), pady=round(11 * scale))
    workspace.grid(row=2, column=0, sticky="nsew")
    workspace.grid_columnconfigure(0, weight=1)
    workspace.grid_rowconfigure(3, weight=1)

    monitor = tk.Frame(workspace, bg=MONITOR, padx=round(13 * scale), pady=round(8 * scale),
                       highlightbackground=LINE, highlightthickness=1)
    monitor.grid(row=0, column=0, sticky="ew", pady=(0, round(12 * scale)))
    monitor.grid_columnconfigure(1, weight=1)
    art = {}
    for state in ("ready", "recording", "working", "saved", "issue"):
        image = load_refresh_image(root, state)
        if image is not None:
            art[state] = image.subsample(2, 2)
    if art:
        app.status_art = AnimatedArtwork(monitor, art)
        app.status_art.grid(row=0, column=0, sticky="w", padx=(0, round(3 * scale)))
        app.status_art.show("ready")
        def compact_monitor(event):
            if event.width<round(565*scale):
                app.status_art.grid_remove()
            else:
                app.status_art.grid()
        monitor.bind("<Configure>",compact_monitor,add="+")
    info = tk.Frame(monitor, bg=MONITOR)
    info.grid(row=0, column=1, sticky="ew")
    app._status_label = _text(info, variable=app.status, size=12, bold=True, bg=MONITOR,
                               wraplength=560, justify="left")
    app._status_label.pack(fill="x", anchor="w", pady=(0, 3))
    app._asr_label = _text(info, variable=app.asr_status, size=9, color=MUTED, bg=MONITOR,
                            wraplength=560, justify="left")
    app._asr_label.pack(fill="x", anchor="w")
    app._progress_label = _text(info, variable=app.progress_text, size=9, color=MUTED, bg=MONITOR,
                               wraplength=560, justify="left")
    app._progress_label.pack(fill="x", anchor="w", pady=(2, 0))

    activity = tk.Frame(monitor, bg=MONITOR)
    activity.grid(row=0, column=2, sticky="e", padx=(round(8 * scale), 0))
    clock_row = tk.Frame(activity, bg=MONITOR)
    clock_row.pack(anchor="e")
    app.activity_badge = ActivityBadge(clock_row)
    app.activity_badge.pack(side="left", padx=(0, round(8 * scale)))
    tk.Label(clock_row, textvariable=app.clock, bg=MONITOR, fg=INDIGO,
             font=("Consolas", 16, "bold")).pack(side="right")
    audio_row = tk.Frame(activity, bg=MONITOR)
    audio_row.pack(anchor="e", pady=(3, 0))
    _text(audio_row, variable=app.level_text, size=9, color=MUTED, bg=MONITOR).pack(
        side="left", padx=(0, round(6 * scale)))
    app.level = LevelMeter(audio_row)
    app.level.pack(side="right")
    app.activity_meter = app.level

    def wrap_status(event):
        for label in (app._status_label, app._asr_label, app._progress_label):
            label.configure(wraplength=max(90, event.width - 4))

    info.bind("<Configure>", wrap_status)

    guide_bg="#FFF8EB"
    app.api_guide_provider=tk.StringVar(master=root,value="API 可能需要收费")
    app.api_guide_banner=tk.Frame(workspace,bg=guide_bg,padx=round(12*scale),pady=round(8*scale),
                                 highlightbackground="#ECD198",highlightthickness=1)
    app.api_guide_banner.grid(row=1,column=0,sticky="ew",pady=(0,round(10*scale)))
    app.api_guide_banner.grid_columnconfigure(0,weight=1)
    guide_text=tk.Frame(app.api_guide_banner,bg=guide_bg)
    guide_text.grid(row=0,column=0,sticky="w")
    _text(guide_text,"不会使用 API？",size=10,bold=True,bg=guide_bg).pack(anchor="w")
    _text(guide_text,variable=app.api_guide_provider,size=8,color=MUTED,bg=guide_bg).pack(anchor="w",pady=(3,0))
    guide_actions=tk.Frame(app.api_guide_banner,bg=guide_bg)
    guide_actions.grid(row=0,column=1,sticky="e",padx=(round(8*scale),0))
    RoundedButton(guide_actions,"看这里攻略",app.open_selected_api_guide,width=100,variant="primary").pack(side="left",padx=(0,6))
    RoundedButton(guide_actions,"忽略",app.ignore_selected_api_guide,width=55,variant="surface").pack(side="left")
    app.api_guide_banner.grid_remove()

    transcript_header = tk.Frame(workspace, bg=BG)
    transcript_header.grid(row=2, column=0, sticky="ew", pady=(0, round(8 * scale)))
    transcript_header.grid_columnconfigure(0, weight=1)
    _text(transcript_header, "转写片段", size=13, bold=True, bg=BG).grid(row=0, column=0, sticky="w")
    toolbar = tk.Frame(transcript_header, bg=BG)
    toolbar.grid(row=0, column=1, sticky="e")
    ttk.Combobox(toolbar, width=9, textvariable=app.mark_kind, state="readonly",
                 values=MARK_KINDS, style="Lesson.TCombobox").pack(side="left")
    gap = round(6 * scale)
    app.mark_button = RoundedButton(toolbar, "标记此刻", app.mark_class, width=77,
                                   state="disabled", variant="surface")
    app.mark_button.pack(side="left", padx=(gap, 0))
    RoundedButton(toolbar, "课堂标记", app.view_marks, width=82, variant="surface").pack(
        side="left", padx=(gap+round(4*scale), 0))
    app.gap_button = RoundedButton(toolbar, "漏段试听与补转", app.open_gap_dialog,
                                  width=110, variant="surface")
    app.gap_button.pack(side="left", padx=(gap, 0))
    health = _text(transcript_header, variable=app.audio_health, size=9, color=MUTED, bg=BG,
                   justify="left", wraplength=550)

    toolbar_stacked=[False]
    def show_health(*_):
        if app.audio_health.get():
            health.grid(row=2 if toolbar_stacked[0] else 1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        else:
            health.grid_remove()

    app.audio_health.trace_add("write", show_health)
    def layout_transcript_header(event):
        health.configure(wraplength=max(180,event.width-4))
        stacked=event.width<toolbar.winfo_reqwidth()+round(110*scale)
        if stacked!=toolbar_stacked[0]:
            toolbar_stacked[0]=stacked
            if stacked:
                toolbar.grid(row=1,column=0,columnspan=2,sticky="e",pady=(5,0))
            else:
                toolbar.grid(row=0,column=1,columnspan=1,sticky="e",pady=0)
            show_health()
    transcript_header.bind("<Configure>",layout_transcript_header)
    app.card_view = TranscriptCards(workspace, app.copy_card, app.copy_translation,
                                   on_play=getattr(app, "play_card_audio", None),
                                   on_search=lambda selection: open_zhihu_search(root, selection))
    app.card_view.grid(row=3, column=0, sticky="nsew")

    tk.Frame(main, bg=LINE, height=1).grid(row=3, column=0, sticky="ew")
    footer = tk.Frame(main, bg=WHITE, padx=round(22 * scale), pady=round(8 * scale))
    footer.grid(row=4, column=0, sticky="ew")
    RoundedButton(footer, "诊断日志", app.open_logs, variant="quiet", width=76).pack(side="left")
    app.onboarding_button = RoundedButton(footer, "新手引导", app.open_onboarding, variant="surface", width=82)
    app.onboarding_button.pack(side="left", padx=(gap, 0))
    app.summary_button = RoundedButton(footer, "课堂总结", app.request_classroom_summary, variant="surface",
                                       width=82, state="disabled")
    app.summary_button.pack(side="left", padx=(gap, 0))
    RoundedButton(footer, "查看保存文件", app.open_directory, variant="surface", width=112).pack(side="right")
    app.copy_button = RoundedButton(footer, "复制新增", app.copy, width=100, state="disabled", variant="primary")
    app.copy_button.pack(side="right", padx=(0, gap))


def update_activity(app, recording, active, *, result="ready"):
    if hasattr(app, "activity_badge"):
        app.activity_badge.set_activity(recording, active)
    if hasattr(app, "activity_meter"):
        app.activity_meter.set_recording(recording)
    if hasattr(app, "status_art"):
        state = "recording" if recording else "working" if active else result
        app.status_art.show(state)

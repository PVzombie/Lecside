"""Interactive, opt-in setup for people using LessonScribe for the first time."""
import tkinter as tk
from tkinter import messagebox, ttk

from . import companion
from .controls import BG, FONT, INDIGO, INK, LINE, MINT, MUTED, SOFT, WHITE
from .dialog_layout import ScrollSurface
from .display import display_scale
from .engine import CLOUD_MODELS, DEFAULT_MODEL, LOCAL_MODELS, RECOGNITION_MODELS, cloud_provider_name, local_model_ready
from .retention_dialog import RETENTION_LABELS, render_retention_choices
from .storage import get_class_audio_retention, get_class_audio_retention_choice, get_onboarding_seen


STEPS = ("声音来源", "识别模型", "试录检查", "AI 陪读", "录音保存")
SOURCES = ("麦克风 · 线下课堂", "电脑声音 · 线上课堂")


def initial_retention_choice():
    """Suggest 24 hours for newcomers; do not override a returning user's choice."""
    choice = get_class_audio_retention_choice()
    if choice in RETENTION_LABELS:
        return choice
    return get_class_audio_retention() if get_onboarding_seen() else "24h"


def trial_result(app, directory):
    """Report only this new test's real result, never previously restored words."""
    if directory is None or app.directory != directory or app.session_kind != "test":
        return "尚未试录。", ""
    transcript = "\n".join(line.text.strip() for line in app.lines if line.text.strip())
    warning = app.asr_halted_reason or app.asr_gap_summary or (
        app.session_warnings[-1] if app.session_warnings else "")
    if warning:
        return ("已识别出部分英文，但有异常：" if transcript else "试录未成功：") + warning, transcript
    if transcript:
        return "试录成功！已识别出英文文字。", transcript
    return "没有识别到英文。可返回检查声音来源、设备和系统麦克风权限，再试一次。", ""


class Onboarding(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.app = app
        self.step = 0
        self._closed = False
        self._tick_id = None
        self._trial_dir = None
        self._trial_starting = False
        self._last_result = ("尚未试录。", "")
        self.retention_choice = tk.StringVar(self, value=initial_retention_choice())
        self._previous_grab = self.grab_current()
        self.title("课畔 · 新手向导")
        self.configure(bg=BG)
        self.transient(app.root)
        self.protocol("WM_DELETE_WINDOW", self.finish)
        self.bind("<Escape>", lambda _event: self.finish())
        scale = display_scale(app.root)
        self.pad = max(12, round(20 * scale))
        width = min(round(670 * scale), round(self.winfo_screenwidth() * .92))
        height = min(round(520 * scale), round(self.winfo_screenheight() * .88))
        self.wrap = width - 3 * self.pad
        x = max(0, app.root.winfo_rootx() + (app.root.winfo_width() - width) // 2)
        y = max(0, app.root.winfo_rooty() + (app.root.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(min(width, round(500*scale)), min(height, round(430*scale)))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self, bg=WHITE, padx=self.pad, pady=(self.pad // 2))
        header.grid(row=0, column=0, sticky="ew")
        self.heading = tk.Label(header, bg=WHITE, fg=INK, font=(FONT, 16, "bold"), anchor="w")
        self.heading.pack(fill="x")
        self.progress_row=tk.Frame(header,bg=WHITE)
        self.progress_row.pack(fill="x",pady=(10,3))
        self.step_badges=[]
        for index,name in enumerate(STEPS):
            step=tk.Label(self.progress_row,text=f"{index+1}  {name}",font=(FONT,9,"bold"),
                          padx=4,pady=6,anchor="center",highlightthickness=max(1,round(scale)))
            step.pack(side="left",fill="x",expand=True,padx=(0,4) if index<len(STEPS)-1 else 0)
            self.step_badges.append(step)
        self._scroll=ScrollSurface(self,width=610,height=400,bg=BG)
        self._scroll.grid(row=1,column=0,sticky="nsew",padx=self.pad,pady=(10,8))
        self.content=self._scroll.content
        footer = tk.Frame(self, bg=WHITE, padx=self.pad, pady=10)
        footer.grid(row=2, column=0, sticky="ew")
        self.skip = ttk.Button(footer, text="跳过向导", style="Quiet.TButton", command=self.finish)
        self.skip.pack(side="left")
        self.next = ttk.Button(footer, text="下一步", style="Primary.TButton", command=self.go_next)
        self.next.pack(side="right")
        self.back = ttk.Button(footer, text="上一步", command=self.go_back)
        self.back.pack(side="right", padx=(0, 8))
        self.render()
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.focus_set()
        self._tick()

    def say(self, text, *, bold=False, color=INK, pady=(0, 10), parent=None):
        host=parent or self.content
        label = tk.Label(host, text=text, bg=host.cget("background"), fg=color,
                         font=(FONT, 11 if bold else 10, "bold" if bold else "normal"),
                         anchor="w", justify="left")
        self._scroll.wrap(label,extra=26 if parent is not None else 0)
        label.pack(fill="x", pady=pady)
        return label

    def _available(self):
        return not self._closed and not self.app.active and not self.app.closing and not self._trial_starting

    def render(self):
        for child in self.content.winfo_children():
            child.destroy()
        self.heading.configure(text=f"第 {self.step + 1} 步 · {STEPS[self.step]}")
        for index,badge in enumerate(self.step_badges):
            badge.configure(bg=INDIGO if index==self.step else SOFT if index<self.step else BG,
                            fg=WHITE if index==self.step else INDIGO if index<self.step else MUTED,
                            highlightbackground=INDIGO if index<=self.step else LINE,
                            highlightcolor=INDIGO if index<=self.step else LINE)
        self.next.configure(text="完成，开始使用" if self.step == len(STEPS)-1 else "下一步")
        self.back.configure(state="disabled" if self.step == 0 else "normal")
        if self.step == 0:
            self.render_source()
        elif self.step == 1:
            self.render_model()
        elif self.step == 2:
            self.render_trial()
        elif self.step == 3:
            self.render_companion()
        else:
            self.render_retention()
        self._scroll.reset()
        self.update_controls()

    def render_source(self):
        self.say("老师的声音从哪里来？", bold=True)
        self.say("老师就在你旁边，选麦克风；老师通过电脑里的网课、会议或视频说话，选电脑声音。")
        self.source_choice = ttk.Combobox(self.content, state="readonly", textvariable=self.app.source,
                              values=SOURCES, style="Lesson.TCombobox")
        self.source_choice.pack(fill="x", pady=(0, 14))
        self.source_choice.bind("<<ComboboxSelected>>", lambda _event: self.change_source())
        self.say("正在使用的录音设备", bold=True, pady=(0, 6))
        row = ttk.Frame(self.content)
        row.pack(fill="x")
        self.devices = ttk.Combobox(row, state="readonly", textvariable=self.app.device,
                                    style="Lesson.TCombobox", values=self.app.device_box["values"])
        self.devices.pack(side="left", fill="x", expand=True)
        self.devices.bind("<<ComboboxSelected>>", lambda _event: self.change_device())
        self.refresh_button = ttk.Button(row, text="刷新设备", command=self.refresh_devices)
        self.refresh_button.pack(side="right", padx=(8, 0))
        self.say("一般保留标有「默认」的设备就行。如果听不到老师，检查电脑声音、麦克风权限或耳机，然后回来切换设备。",
                 color=MUTED, pady=(12, 0))

    def refresh_devices(self):
        if not self._available():
            return
        self.app.refresh_devices()
        self.reset_trial()
        if self.step == 0:
            self.devices.configure(values=self.app.device_box["values"])

    def change_source(self):
        if self._available():
            self.app.change_audio_source()
            self.devices.configure(values=self.app.device_box["values"])
            self.reset_trial()

    def change_device(self):
        if self._available():
            self.app.remember_audio_device()
            self.reset_trial()

    def reset_trial(self):
        self._last_result = ("尚未试录。", "")

    def render_model(self):
        self.say("选择把英文录音变成文字的模型。", bold=True)
        card=tk.Frame(self.content,bg=SOFT,padx=12,pady=10)
        card.pack(fill="x",pady=(0,14))
        self.say("第一次使用建议选择 small.en：软件内置、无需注册或 API，语音识别不收费，录音留在电脑上。",
                 color=INDIGO,pady=(0,9),parent=card)
        self.recommend_model_button = ttk.Button(card, text="使用推荐的 small.en", style="Primary.TButton",
                   command=lambda: self.select_model(DEFAULT_MODEL))
        self.recommend_model_button.pack(anchor="w")
        self.say("也可以选择其他模型", bold=True, pady=(0, 4))
        self.model_choice = ttk.Combobox(self.content, state="readonly", textvariable=self.app.model,
                                         values=RECOGNITION_MODELS, style="Lesson.TCombobox")
        self.model_choice.pack(fill="x", pady=(0, 7))
        self.model_choice.bind("<<ComboboxSelected>>", lambda _event: self.select_model(self.app.model.get()))
        self.model_detail = self.say("", color=MUTED, pady=(3, 9))
        self.model_action = ttk.Button(self.content, text="模型设置", command=self.configure_model)
        self.model_guide = ttk.Button(self.content, text="不会使用 API？查看攻略（API 可能收费）", command=self.open_guide)
        self.render_model_detail()

    def select_model(self, model):
        if not self._available() or model not in RECOGNITION_MODELS:
            return
        self.app.model.set(model)
        self._last_result = ("尚未试录。", "")
        self.call_nested(self.app.change_model)
        self.render_model_detail()

    def render_model_detail(self):
        model = self.app.model.get()
        self.model_action.pack_forget()
        self.model_guide.pack_forget()
        if model == DEFAULT_MODEL:
            text = "已选择内置英文模型。" if local_model_ready(model) else "内置模型文件不完整，请重新安装软件。"
        elif model in CLOUD_MODELS:
            text = f"已选择 {cloud_provider_name(model)} 云端转写。需要自己的 API 密钥，会上传录音，可能收费。"
            self.model_action.configure(text="填写云端密钥")
            self.model_action.pack(anchor="w", pady=(0, 5))
            self.model_guide.pack(anchor="w")
        elif model in LOCAL_MODELS:
            ready = local_model_ready(model)
            text = "较大的离线模型，占用更多资源。" + ("已下载。" if ready else "首次需要手动下载，之后离线使用。")
            if not ready:
                self.model_action.configure(text="下载此模型")
                self.model_action.pack(anchor="w")
        else:
            text = "尚未选择模型。点击上面的推荐模型即可。"
        self.model_detail.configure(text=text)

    def configure_model(self):
        if self._available():
            self.call_nested(self.app.configure_cloud)
            self.render_model_detail()

    def open_guide(self):
        if self._available():
            self.call_nested(self.app.open_selected_api_guide)

    def render_trial(self):
        self.say("用 10 秒确认声音和识别模型都能正常工作。", bold=True)
        is_mic = self.app.source.get().startswith("麦克风")
        self.say("点击「开始试录 10 秒」后，对着麦克风慢慢念下面的英语。" if is_mic else
                 "请先在电脑中播放一段英语视频或语音，再点击「开始试录 10 秒」。也可返回改选麦克风，自己念下面的句子。")
        sample = tk.Label(self.content, bg=WHITE, fg=INDIGO, padx=12, pady=9,
                          text="Hello, everyone. Today we are learning English.",
                          font=(FONT, 13, "bold"), justify="left", anchor="w")
        self._scroll.wrap(sample,extra=26)
        sample.pack(fill="x", pady=(0, 10))
        self.say("试录不会发给 AI 陪读。云端转写会提交录音，可能产生费用。", color=MUTED, pady=(0, 6))
        buttons = ttk.Frame(self.content)
        buttons.pack(fill="x")
        self.trial_button = ttk.Button(buttons, text="开始试录 10 秒", command=self.start_trial, style="Primary.TButton")
        self.trial_button.pack(side="left", padx=(0, 7))
        self.stop_button = ttk.Button(buttons, text="结束录音", command=self.stop_trial, state="disabled")
        self.stop_button.pack(side="left")
        self.skip_trial = ttk.Button(buttons, text="跳过试录", command=self.go_next)
        self.skip_trial.pack(side="right")
        self.trial_status = self.say(self._last_result[0], color=MUTED, pady=(8, 3))
        self.result_text = tk.Text(self.content, width=1, height=3, wrap="word", bg=WHITE, fg=INK,
                                   font=(FONT, 10), relief="flat", padx=8, pady=4)
        self.result_text.pack(fill="x")
        self.set_result_text(self._last_result[1])

    def set_result_text(self, text):
        self.result_text.configure(state="normal")
        self.result_text.delete("1.0", "end")
        self.result_text.insert("1.0", text[:1200])
        self.result_text.configure(state="disabled")

    def start_trial(self):
        if not self._available():
            return
        if self.app.model.get() not in RECOGNITION_MODELS:
            messagebox.showinfo("请先选择识别模型", "请返回上一步，选择一个识别模型。", parent=self)
            return
        if self.app.model.get() in CLOUD_MODELS and not messagebox.askyesno(
                "开始云端试录？", "此次试录会上传音频，可能产生少量 API 费用。继续吗？", parent=self, default="no"):
            return
        before = self.app.directory
        self._trial_starting = True
        self._trial_dir = None
        self.update_controls()
        try:
            self.call_nested(lambda: self.app.start(test=True))
        finally:
            self._trial_starting = False
        if self.app.directory is not None and self.app.directory != before and self.app.session_kind == "test":
            self._trial_dir = self.app.directory
            self._last_result = ("正在试录，请朗读或播放英文…", "")
        else:
            self._last_result = ("试录未开始，请检查设备、模型或云端密钥后再试。", "")
        self.set_result_text("")
        self.update_controls()

    def stop_trial(self):
        if self._trial_dir == self.app.directory and self.app.recording and self.app.session_kind == "test":
            self.app.stop()
            self.stop_button.configure(state="disabled")

    def render_companion(self):
        self.say("AI 陪读是可选的，先只转写英文也完全可以。", bold=True)
        self.say("赛事免费陪读 · DeepSeek：无需注册或配置密钥。本机共 20 次分段陪读（每段 1 次）和 2 次手动总结，不每日重置。")
        self.say("启用后，正式上课或导入录音时自动发送英文转写文字给 DeepSeek，不上传原始音频。随时可在 AI 陪读设置关闭或切换。", color=MUTED)
        self.companion_label = self.say("", color=INDIGO, bold=True)
        self.contest_choice_buttons=None
        if self.app.companion_config.get("mode")=="contest":
            actions=ttk.Frame(self.content)
            actions.pack(fill="x",pady=(0,8))
            enable_button=ttk.Button(actions,text="启用免费陪读",command=lambda:self.choose_contest("on"),style="Primary.TButton")
            enable_button.pack(side="left",padx=(0,8))
            disable_button=ttk.Button(actions,text="仅转写",command=lambda:self.choose_contest("off"))
            disable_button.pack(side="left")
            self.contest_choice_buttons=(enable_button,disable_button)
        self.update_companion_label()
        self.companion_button = ttk.Button(self.content, text="AI 陪读设置 / 其他方式", command=self.edit_companion)
        self.companion_button.pack(anchor="w", pady=(0, 9))
        self.say("完成后如何上课？", bold=True, pady=(4, 5))
        self.say("主界面点击「开始上课」，老师的英文转写会显示在右侧。下课点击「停止并保存」，保存位置会显示在主界面；可点击「查看保存文件」查看课堂文字，或用「复制新增」复制到其他软件。", color=MUTED)

    def update_companion_label(self):
        mode = self.app.companion_config.get("mode", "off")
        status=companion.LABELS.get(mode,"关闭")
        if mode=="contest":
            state=self.app.companion_config.get("contest_consent","unset")
            status += {"on":" · 已启用","off":" · 仅转写","unset":" · 待选择"}.get(state," · 待选择")
        enabled=mode=="contest" and self.app.companion_config.get("contest_consent")=="on"
        self.companion_label.configure(text="当前陪读设置：" + status,fg=MINT if enabled else INDIGO)
        choice_buttons=getattr(self,"contest_choice_buttons",None)
        if choice_buttons is not None:
            active=mode=="contest"
            state=self.app.companion_config.get("contest_consent","unset")
            choice_buttons[0].configure(text="已启用免费陪读" if enabled else "启用免费陪读",state="disabled" if not active or enabled else "normal")
            choice_buttons[1].configure(text="已选择仅转写" if active and state=="off" else "仅转写",state="disabled" if not active or state=="off" else "normal")

    def choose_contest(self, consent):
        if not self._available() or self.app.companion_config.get("mode")!="contest":
            return
        try:
            config=dict(self.app.companion_config,contest_consent=consent)
            self.app.companion_config=companion.save_config(config)
            self.app.update_companion_status()
            self.update_companion_label()
        except (OSError,ValueError,TypeError,RuntimeError):
            messagebox.showwarning("未保存陪读设置","暂时无法保存选择；请稍后从 AI 陪读设置重试。",parent=self)

    def edit_companion(self):
        if self._available():
            self.call_nested(self.app.edit_companion)
            self.update_companion_label()

    def render_retention(self):
        self.say("课堂原始录音保留多久？", bold=True)
        self.say("选择从停止录音起多久自动清理原始录音。英文文字、译文、字幕和课堂标记仍会保留。")
        self.retention_radios = render_retention_choices(self.content, self.retention_choice)
        self.say("异常或待补转的录音会先保留，请处理后自行清理。长期保留会占用磁盘空间。",
                 color=MUTED, pady=(8, 6))
        self.say("设置仅对今后开始的正式课堂生效，日后也可从主界面的「录音保存」修改。跳过向导将保留当前策略。",
                 color=MUTED, pady=(0, 0))

    def call_nested(self, callback):
        """App modal dialogs are parented to the main window; release our modal grab temporarily."""
        self.grab_release()
        self.withdraw()
        try:
            return callback()
        finally:
            if not self._closed and self.winfo_exists():
                self.deiconify()
                self.lift()
                self.grab_set()
                self.focus_set()

    def update_controls(self):
        available = self._available()
        self.skip.configure(state="normal" if available else "disabled")
        self.back.configure(state="normal" if available and self.step else "disabled")
        self.next.configure(state="normal" if available and (self.step != 1 or self.app.model.get() in RECOGNITION_MODELS) else "disabled")
        if self.step == 0:
            self.source_choice.configure(state="readonly" if available else "disabled")
            self.devices.configure(state="readonly" if available else "disabled")
            self.refresh_button.configure(state="normal" if available else "disabled")
        elif self.step == 1:
            self.model_choice.configure(state="readonly" if available else "disabled")
            for button in (self.recommend_model_button, self.model_action, self.model_guide):
                button.configure(state="normal" if available else "disabled")
        elif self.step == 2:
            self.trial_button.configure(state="normal" if available else "disabled")
            self.skip_trial.configure(state="normal" if available else "disabled")
            self.stop_button.configure(state="normal" if self.app.recording and self._trial_dir == self.app.directory
                                       and self.app.session_kind == "test" and not self.app.stop_event.is_set() else "disabled")
        elif self.step == 3:
            self.companion_button.configure(state="normal" if available and not self.app.companion_worker.pending else "disabled")
        else:
            for radio in self.retention_radios:
                radio.configure(state="normal" if available else "disabled")

    def _tick(self):
        if self._closed:
            return
        if self.step == 2:
            if self._trial_dir is not None and self._trial_dir == self.app.directory:
                if self.app.active:
                    detail = ("正在录音 · " + self.app.clock.get() + " · " + self.app.level_text.get()
                              if self.app.recording else "录音结束，正在等待英文转写…")
                    self.trial_status.configure(text=detail[:160], fg=MUTED)
                else:
                    self._last_result = trial_result(self.app, self._trial_dir)
                    self._trial_dir = None
                    self.set_result_text(self._last_result[1])
            if not self.app.active and not self._trial_starting:
                self.trial_status.configure(text=self._last_result[0][:160], fg=MUTED)
        self.update_controls()
        self._tick_id = self.after(200, self._tick)

    def go_back(self):
        if self.step and self._available():
            self.step -= 1
            self.render()

    def go_next(self):
        if not self._available():
            return
        if self.step == 1 and self.app.model.get() not in RECOGNITION_MODELS:
            return
        if self.step == len(STEPS) - 1:
            choice = self.retention_choice.get()
            if choice in RETENTION_LABELS and self.app.save_audio_retention(choice):
                self.finish()
        else:
            self.step += 1
            self.render()

    def finish(self):
        if self._closed:
            return
        if not self._available():
            if self.winfo_viewable():
                self.bell()
            return
        self._closed = True
        if self._tick_id:
            self.after_cancel(self._tick_id)
        try:
            self.grab_release()
            self.app.finish_onboarding()
        finally:
            self.destroy()
            try:
                if self._previous_grab is not None and self._previous_grab.winfo_exists():
                    self._previous_grab.grab_set()
            except tk.TclError:
                pass


def show_onboarding(app):
    if app.active or app.closing:
        return None
    existing = getattr(app, "_onboarding_window", None)
    if existing is not None and existing.winfo_exists():
        existing.deiconify()
        existing.lift()
        return existing
    app._onboarding_window = Onboarding(app)
    return app._onboarding_window

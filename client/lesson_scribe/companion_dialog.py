"""The AI companion setup window; target detection is explicit and read-only."""
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from pathlib import Path
import subprocess

from . import companion, api_guide
from .controls import BG, FONT, INDIGO, INK, LINE, MINT, MUTED, SOFT, WHITE
from .dialog_layout import CharacterLabel, ScrollSurface, dialog_width, finish_dialog_body
from .harness_link import HarnessError


class CompanionDialog(simpledialog.Dialog):
    def __init__(self, parent, config, harness_connection=None):
        self.config = dict(config)
        self.harness_connection = harness_connection
        self.original_connection = harness_connection
        self.result = None
        self.responses = queue.Queue()
        self.closed = threading.Event()
        self.busy = False
        self.targets = []
        self.local_prepare_ticket = None
        self._consume_job=None
        self._detect_job=None
        self._web_refresh_job=None
        self.browser_bridge=None
        self._web_started=False
        self._web_pair_until=0.0
        super().__init__(parent, title="AI 陪读设置")

    def body(self, master):
        self._dialog_body=master
        styles=ttk.Style(self)
        styles.configure("Companion.TLabel",background=WHITE,foreground=INK)
        styles.configure("Companion.Muted.TLabel",background=WHITE,foreground=MUTED)
        styles.configure("Companion.Link.TLabel",background=WHITE,foreground=INDIGO)
        styles.configure("Companion.TFrame",background=WHITE)
        styles.configure("Companion.TCheckbutton",background=WHITE,foreground=INK)
        master.columnconfigure(0, weight=1)
        master.rowconfigure(2, weight=1)
        heading=tk.Frame(master,bg=WHITE,padx=14,pady=12)
        heading.grid(row=0,column=0,sticky="ew",pady=(0,8))
        heading.columnconfigure(1,weight=1)
        tk.Label(heading,text="AI 陪读设置",font=(FONT,16,"bold"),bg=WHITE,fg=INK).grid(
            row=0,column=0,columnspan=2,sticky="w",pady=(0,10))
        tk.Label(heading,text="陪读模式",font=(FONT,10,"bold"),bg=WHITE,fg=INK).grid(row=1,column=0,sticky="w",padx=(0,10))
        self.mode = tk.StringVar(value=companion.LABELS.get(self.config["mode"], "关闭"))
        selector = ttk.Combobox(heading, textvariable=self.mode, state="readonly", values=tuple(companion.MODES), width=20,
                                style="Lesson.TCombobox")
        selector.grid(row=1, column=1, sticky="ew")
        self.selector=selector
        selector.bind("<<ComboboxSelected>>", lambda _event:self.render())
        self._target_bar=tk.Frame(master,bg=WHITE,padx=14,pady=10)
        self._target_bar.grid(row=1,column=0,sticky="ew",pady=(0,8))
        self._target_bar.grid_remove()
        self._scroll=ScrollSurface(master,width=500,height=415,bg=WHITE,autofit=True,pad=12)
        self._scroll.grid(row=2,column=0,sticky="nsew")
        self.detail = self._scroll.content
        self.detail.columnconfigure(1,weight=1)
        self.status = tk.StringVar()
        status=tk.Label(master,textvariable=self.status,wraplength=dialog_width(self,500)-22,
                        justify="left",anchor="w",bg=SOFT,fg=INDIGO,font=(FONT,10),padx=12,pady=9)
        status.grid(row=3,column=0,sticky="ew",pady=(8,0))
        master.bind("<Configure>",lambda event:status.configure(wraplength=max(140,event.width-28)))
        def refresh_status(*_):
            message=self.status.get()
            if message:
                waiting=any(word in message for word in ("尚未","暂未","等待","未响应","没有可选","正在","未连接","未配置","请输入","失败","无法","不兼容","未确认"))
                ready=message.startswith(("已绑定：","Edge 已连接","密钥已保存","已连接 Harness","Harness 桌面版已连接","连接成功"))
                background,foreground=("#FFF3DB","#8A4E0B") if waiting else ("#E8F8F0",MINT) if ready else (SOFT,INDIGO)
                status.configure(bg=background,fg=foreground)
                status.grid()
            else:
                status.grid_remove()
        self.status.trace_add("write",refresh_status)
        refresh_status()
        self.target_id = tk.StringVar()
        self.target_choice = tk.StringVar()
        self.style = tk.StringVar(value=companion.STYLE_LABELS[companion.normalize_style(self.config.get("style"))])
        self.contest_consent=tk.StringVar(value=self.config.get("contest_consent","unset") if self.config.get("mode")=="contest" else "unset")
        self.contest_choice_status=tk.StringVar()
        self.contest_consent.trace_add("write",self.update_contest_choice_status)
        self.update_contest_choice_status()
        self.style_description = tk.StringVar()
        self.style_box = None
        self.checkpoint_enabled = tk.BooleanVar(value=self.config.get("checkpoints")=="on")
        self.checkpoint_box = None
        self._checkpoint_touched = False
        self.target_id.trace_add("write", self.update_checkpoint_default)
        self.web_code = tk.StringVar(value="")
        self.harness_url = tk.StringVar()
        self.endpoint = tk.StringVar(value=self.config["endpoint"])
        self.model = tk.StringVar(value=self.config["model"])
        self.secret = tk.StringVar()
        self.render()
        self._consume_job=self.after(100,self.consume)
        return selector

    def buttonbox(self):
        finish_dialog_body(self,self._dialog_body)
        box=ttk.Frame(self,padding=(12,9))
        ttk.Button(box,text="保存",command=self.ok,width=11,style="Primary.TButton").pack(side="right")
        ttk.Button(box,text="取消",command=self.cancel,width=11).pack(side="right",padx=(0,8))
        box.pack(side="bottom",fill="x",before=self._dialog_body)
        self.bind("<Escape>",self.cancel)

    def hint(self, text, row):
        self._scroll.wrap(CharacterLabel(self.detail,text=text,justify="left",anchor="w",bg=WHITE,fg=MUTED,
                                         font=(FONT,10))).grid(row=row,column=0,columnspan=2,sticky="ew",pady=(0,6))

    def field(self, label, variable, row, show=None):
        ttk.Label(self.detail,text=label,style="Companion.TLabel").grid(row=row,column=0,sticky="w",padx=(0,8),pady=4)
        options = {"show":show} if show is not None else {}
        entry=ttk.Entry(self.detail,textvariable=variable,width=20,**options)
        entry.grid(row=row,column=1,sticky="ew",pady=4)
        return entry

    def selected_style(self):
        return companion.normalize_style(companion.STYLES.get(self.style.get()))

    def update_style_description(self, _event=None):
        mode=companion.MODES.get(self.mode.get())
        descriptions={
            "rapid":"简洁中文译文，补充 1–3 条核心知识点（按内容需要）。",
            "balanced":"完整译文，重点讲懂专业术语、核心原理、关键区别，按需举例。",
            "explain":"完整译文，深入梳理概念关系、机制、适用条件、易混点及应用。"
        } if mode=="contest" else companion.STYLE_DESCRIPTIONS
        self.style_description.set(descriptions[self.selected_style()])

    def update_contest_choice_status(self, *_):
        state=self.contest_consent.get()
        self.contest_choice_status.set({
            "on":"当前选择：已启用赛事免费陪读（保存后生效）",
            "off":"当前选择：仅转写（保存后生效）",
            "unset":"当前选择：待首次启用；保存不会自动上传。"
        }.get(state,"当前选择：待首次启用"))

    def update_checkpoint_default(self, *_):
        if self.checkpoint_box is None or self._checkpoint_touched:
            return
        setting = self.config.get("checkpoints", "unset")
        if setting in ("on", "off"):
            self.checkpoint_enabled.set(setting == "on")
            return
        mode = companion.MODES[self.mode.get()]
        original_target = self.config.get(mode+"_target")
        legacy = mode == self.config["mode"] and original_target and original_target == self.target_id.get()
        self.checkpoint_enabled.set(not legacy)

    def checkpoint_toggled(self):
        self._checkpoint_touched = True

    def render(self):
        if self._detect_job is not None:
            try:
                self.after_cancel(self._detect_job)
            except tk.TclError:
                pass
            self._detect_job=None
        if self._web_refresh_job is not None:
            try:
                self.after_cancel(self._web_refresh_job)
            except tk.TclError:
                pass
            self._web_refresh_job=None
        for child in self.detail.winfo_children():
            child.destroy()
        for child in self._target_bar.winfo_children():
            child.destroy()
        self._target_bar.grid_remove()
        self.style_box=None
        self.checkpoint_box=None
        mode=companion.MODES[self.mode.get()]
        self.targets=[]
        self.target_choice.set("")
        self.status.set("")
        if mode=="off":
            self.hint("仅保存英文转写，不向任何 AI 发送课堂内容。",0)
        elif mode in companion.EXTERNAL_MODES:
            self.target_id.set(self.config[mode+"_target"])
            self.hint("选择自己的课堂聊天，正式上课后只发送新生成的英文转写。建议使用专门的新聊天，减少旧对话的干扰。",0)
            ttk.Label(self.detail,text="陪读风格",style="Companion.TLabel").grid(row=1,column=0,sticky="w",padx=(0,8),pady=4)
            self.style_box=ttk.Combobox(self.detail,textvariable=self.style,state="readonly",
                                       values=tuple(companion.STYLES),width=20,style="Lesson.TCombobox")
            self.style_box.grid(row=1,column=1,sticky="ew",pady=4)
            self.style_box.bind("<<ComboboxSelected>>",self.update_style_description)
            self._scroll.wrap(ttk.Label(self.detail,textvariable=self.style_description,style="Companion.Muted.TLabel",justify="left")).grid(
                row=2,column=0,columnspan=2,sticky="ew",pady=(0,8))
            self.update_style_description()
            row=3
            if mode in ("codex", "harness"):
                self.checkpoint_box=ttk.Checkbutton(self.detail,text="每 10 分钟保存一次阶段笔记",
                    variable=self.checkpoint_enabled,command=self.checkpoint_toggled,style="Companion.TCheckbutton")
                self.checkpoint_box.grid(row=row,column=0,columnspan=2,sticky="w",pady=(0,4))
                self.update_checkpoint_default()
                self.hint("附上该时段转写，在绑定聊天中查询对应笔记回复，只保存本软件请求的笔记。可能增加 AI 输入、输出额度消耗或费用。",row+1)
                row+=2
            if mode=="harness":
                self.hint("打开 Harness 桌面版即可连接。阶段笔记与本地课堂总结需要新版桌面插件，首次使用或提示版本过旧时，请点击「首次准备 / 更新」。Web 备用连接不支持本地笔记。",row)
                controls=ttk.Frame(self.detail,style="Companion.TFrame")
                controls.grid(row=row+1,column=0,columnspan=2,sticky="w",pady=5)
                ttk.Button(controls,text="连接桌面版",command=self.connect_harness_desktop).pack(side="left",padx=(0,6))
                ttk.Button(controls,text="首次准备 / 更新",command=self.prepare_harness_desktop).pack(side="left")
                row+=2
            elif mode in companion.WEB_MODES:
                self.web_code.set("")
                self._web_pair_until=0.0
                # The selected destination is the main action, not a setup step.
                # Keep it outside the scroll surface so setup details never hide it.
                self._target_bar.columnconfigure(1,weight=1)
                tk.Label(self._target_bar,text="选择聊天",font=(FONT,10,"bold"),bg=WHITE,fg=INK).grid(
                    row=0,column=0,sticky="w",padx=(0,10))
                self.target_box=ttk.Combobox(self._target_bar,textvariable=self.target_choice,state="readonly",width=20,
                                             style="Lesson.TCombobox")
                self.target_box.grid(row=0,column=1,sticky="ew")
                self.target_box.bind("<<ComboboxSelected>>",lambda _e:self.choose_target())
                normal=tk.Frame(self._target_bar,bg=WHITE)
                normal.grid(row=1,column=0,columnspan=2,sticky="ew",pady=(8,0))
                normal.columnconfigure((0,1),weight=1,uniform="normal-web-actions")
                ttk.Button(normal,text="打开网页版",command=lambda:self.open_browser_provider(mode)).grid(row=0,column=0,sticky="ew",padx=(0,4))
                ttk.Button(normal,text="刷新聊天",command=lambda:self.refresh_web_targets(mode)).grid(row=0,column=1,sticky="ew",padx=(4,0))
                self._target_bar.grid()
                self.hint("在 Edge 中打开已有聊天，点击课畔扩展即可绑定。首次使用请先安装扩展并完成一键配对。\n长课提醒：网页版 AI 可能因上下文长度限制遗漏较早内容，影响课后总结。可在「查看保存文件」中取得英文转写，再提供给 AI。",row)
                self.web_setup_toggle=tk.Button(self.detail,text="首次安装与连接 ▾",command=self.toggle_web_setup,
                    bg=SOFT,fg=INDIGO,activebackground="#E1E6FF",activeforeground=INDIGO,relief="flat",bd=0,
                    highlightthickness=1,highlightbackground=LINE,highlightcolor=INDIGO,anchor="w",padx=12,pady=7,
                    cursor="hand2",font=(FONT,10,"bold"))
                self.web_setup_toggle.grid(row=row+1,column=0,columnspan=2,sticky="ew",pady=(4,5))
                self.web_setup_frame=ttk.Frame(self.detail,style="Companion.TFrame")
                self.web_setup_frame.grid(row=row+2,column=0,columnspan=2,sticky="ew")
                self.web_setup_frame.columnconfigure(0,weight=1)
                controls=ttk.Frame(self.web_setup_frame,style="Companion.TFrame")
                controls.grid(row=0,column=0,sticky="ew",pady=(0,4))
                controls.columnconfigure((0,1),weight=1,uniform="setup-web-actions")
                ttk.Button(controls,text="安装浏览器扩展",command=self.open_browser_extension).grid(row=0,column=0,sticky="ew",padx=(0,4),pady=3)
                ttk.Button(controls,text="图文攻略",command=self.open_web_guide).grid(row=0,column=1,sticky="ew",padx=(4,0),pady=3)
                ttk.Button(controls,text="一键配对",command=self.pair_web_browser).grid(row=1,column=0,sticky="ew",padx=(0,4),pady=3)
                self.pair_code_toggle=ttk.Button(controls,text="备用码 ▸",command=self.toggle_pair_code)
                self.pair_code_toggle.grid(row=1,column=1,sticky="ew",padx=(4,0),pady=3)
                self.pair_extra=ttk.Frame(self.web_setup_frame,style="Companion.TFrame")
                self.pair_extra.grid(row=1,column=0,sticky="ew",pady=(2,6))
                self.pair_extra.grid_remove()
                ttk.Label(self.pair_extra,text="备用码",style="Companion.TLabel").pack(side="left",padx=(0,4))
                ttk.Entry(self.pair_extra,textvariable=self.web_code,width=12,state="readonly").pack(side="left",padx=(0,6))
                ttk.Button(self.pair_extra,text="复制",command=self.copy_web_code).pack(side="left")
                self._pair_code_visible=False
                self._scroll.wrap(CharacterLabel(self.web_setup_frame,text="首次使用：安装扩展 → 在本软件点击「一键配对」 → 在扩展里点击「一键连接」。之后只需绑定聊天，无需重复配对或填写密钥。",
                                            justify="left",anchor="w",bg=WHITE,fg=MUTED,font=(FONT,10))).grid(row=2,column=0,sticky="ew",pady=(0,6))
                self._web_setup_manual=False
                self._web_setup_open=True
            else:
                ttk.Button(self.detail,text="自动检测并列出聊天",command=lambda:self.refresh_targets("codex")).grid(
                    row=row,column=0,columnspan=2,sticky="w",pady=6)
                row+=1
            if mode not in companion.WEB_MODES:
                self.target_box=ttk.Combobox(self.detail,textvariable=self.target_choice,state="readonly",width=20,style="Lesson.TCombobox")
                ttk.Label(self.detail,text="选择聊天",style="Companion.TLabel").grid(row=row,column=0,sticky="w")
                self.target_box.grid(row=row,column=1,sticky="ew",pady=4)
                self.target_box.bind("<<ComboboxSelected>>",lambda _e:self.choose_target())
            if mode=="harness":
                self.advanced_toggle=ttk.Button(self.detail,text="其他连接方式（Web 备用）",command=self.toggle_web_options)
                self.advanced_toggle.grid(row=row+1,column=0,columnspan=2,sticky="w",pady=4)
                self.web_frame=ttk.Frame(self.detail,style="Companion.TFrame")
                self.web_frame.columnconfigure(1,weight=1)
                self._scroll.wrap(ttk.Label(self.web_frame,text="仅在桌面插件不可用时使用，Web 模式需先退出桌面版。",
                          justify="left",style="Companion.Muted.TLabel")).grid(row=0,column=0,columnspan=2,sticky="ew",pady=5)
                actions=ttk.Frame(self.web_frame,style="Companion.TFrame")
                actions.grid(row=1,column=0,columnspan=2,sticky="w",pady=4)
                ttk.Button(actions,text="启动 Web 并连接",command=self.start_harness).pack(side="left",padx=(0,6))
                ttk.Button(actions,text="打开 Web 聊天",command=self.open_harness_browser).pack(side="left")
                ttk.Label(self.web_frame,text="本机授权链接",style="Companion.TLabel").grid(row=2,column=0,sticky="w",padx=(0,6))
                ttk.Entry(self.web_frame,textvariable=self.harness_url,show="•",width=31).grid(row=2,column=1,sticky="ew")
                ttk.Button(self.web_frame,text="连接已有 Web",command=self.connect_harness_web).grid(row=3,column=0,columnspan=2,sticky="w",pady=4)
                self.web_frame.grid(row=row+2,column=0,columnspan=2,sticky="ew")
                self.web_frame.grid_remove()
                self.web_expanded=False
            elif mode=="codex":
                self.field("聊天编号",self.target_id,row+1)
            if self.config[mode+"_title"]:
                self.status.set("已绑定："+self.config[mode+"_title"]+("（正在检测连接）" if mode=="harness" else ""))
        elif mode=="contest":
            card=tk.Frame(self.detail,bg=SOFT,padx=12,pady=12)
            card.grid(row=0,column=0,columnspan=2,sticky="ew",pady=(0,10))
            tk.Label(card,text="赛事免费陪读",font=(FONT,13,"bold"),bg=SOFT,fg=INDIGO).pack(anchor="w",pady=(0,4))
            self._scroll.wrap(CharacterLabel(card,text="使用 DeepSeek 生成中文翻译和讲解，无需自备密钥。每台安装共 20 次实时陪读（每段 1 次）和 2 次手动课堂总结，额度不每日重置。",justify="left",anchor="w",bg=SOFT,fg=INK,font=(FONT,10)),extra=24).pack(fill="x")
            ttk.Label(self.detail,text="陪读风格",style="Companion.TLabel").grid(row=1,column=0,sticky="w",padx=(0,8),pady=4)
            self.style_box=ttk.Combobox(self.detail,textvariable=self.style,state="readonly",
                                       values=tuple(companion.STYLES),width=20,style="Lesson.TCombobox")
            self.style_box.grid(row=1,column=1,sticky="ew",pady=4)
            self.style_box.bind("<<ComboboxSelected>>",self.update_style_description)
            self._scroll.wrap(ttk.Label(self.detail,textvariable=self.style_description,style="Companion.Muted.TLabel",justify="left")).grid(
                row=2,column=0,columnspan=2,sticky="ew",pady=(0,10))
            self.update_style_description()
            self.hint("启用后，正式上课或导入录音时会自动将英文转写文字发送给 DeepSeek（不上传原始音频）。随时可关闭或切换；选择仅转写不影响英文记录。",3)
            choices=ttk.Frame(self.detail,style="Companion.TFrame")
            choices.grid(row=4,column=0,columnspan=2,sticky="ew",pady=(0,6))
            ttk.Radiobutton(choices,text="启用赛事免费陪读",variable=self.contest_consent,value="on").pack(side="left",padx=(0,12))
            ttk.Radiobutton(choices,text="仅转写",variable=self.contest_consent,value="off").pack(side="left")
            self._scroll.wrap(ttk.Label(self.detail,textvariable=self.contest_choice_status,style="Companion.Link.TLabel",justify="left")).grid(
                row=5,column=0,columnspan=2,sticky="ew",pady=(0,6))
            ttk.Button(self.detail,text="查询剩余额度",command=lambda:self.run("contest_quota",self.check_contest_quota)).grid(
                row=6,column=0,columnspan=2,sticky="ew",pady=6)
        elif mode=="api":
            self.hint("使用你自己的 OpenAI 兼容接口，英文转写会发送至指定服务，可能产生费用。",0)
            ttk.Button(self.detail,text="使用 DeepSeek Flash 推荐参数",command=self.fill_deepseek).grid(
                row=1,column=0,columnspan=2,sticky="ew",pady=4)
            self.field("接口地址",self.endpoint,2)
            self.field("模型名称",self.model,3)
            self.field("API 密钥",self.secret,4,show="•")
            self.hint("密钥由 Windows 加密保存；接口地址不变时可留空，继续使用已保存的密钥；更换接口地址需重新输入密钥。",5)
            ttk.Button(self.detail,text="测试翻译（可能少量计费）",command=self.test_api).grid(
                row=6,column=0,columnspan=2,sticky="ew",pady=4)
            guide=ttk.Frame(self.detail,style="Companion.TFrame")
            guide.grid(row=7,column=0,columnspan=2,sticky="ew",pady=(6,0))
            if not api_guide.is_dismissed("api_translation"):
                self._scroll.wrap(ttk.Label(guide,text="不会使用 API？API 可能需要收费。",style="Companion.Link.TLabel")).pack(anchor="w",pady=(0,5))
                actions=ttk.Frame(guide,style="Companion.TFrame"); actions.pack(fill="x")
                ttk.Button(actions,text="查看攻略",command=self.open_translation_api_guide).pack(side="left",padx=(0,6))
                ttk.Button(actions,text="忽略",command=self.ignore_translation_api_guide).pack(side="left")
            else:
                ttk.Button(guide,text="查看 API 使用攻略",command=self.open_translation_api_guide).pack(anchor="w")
            try:
                has_key=bool(self.endpoint.get().strip()) and companion.load_api_secret(self.endpoint.get()) is not None
            except (companion.api_key.KeyStorageError,companion.CompanionError):
                has_key=False
            self.status.set("密钥已保存" if has_key else "尚未配置密钥")
        elif mode=="local":
            self.hint("使用 Microsoft Edge 的本机翻译功能。每次打开软件需启用一次；首次需下载英文→简体中文语言包，之后启用和翻译都可离线进行。启用后可将专用助手窗口最小化，请勿关闭。搭配 small.en 识别时，全程无需云端 API。",0)
            ttk.Button(self.detail,text="检查设备与语言包",command=lambda:self.run("local_check",self.check_local)).grid(row=1,column=0,columnspan=2,sticky="w",pady=6)
            ttk.Button(self.detail,text="启用本机翻译 / 首次准备",command=self.prepare_local).grid(row=2,column=0,columnspan=2,sticky="w",pady=6)
            ttk.Button(self.detail,text="试译示例",command=lambda:self.run("local_test",self.test_local)).grid(row=3,column=0,columnspan=2,sticky="w",pady=6)
        self.detail.update_idletasks()
        self._scroll.reset()
        if mode in (*companion.EXTERNAL_MODES,"local"):
            self._detect_job=self.after_idle(lambda: self.auto_detect(mode))

    def toggle_pair_code(self):
        self._pair_code_visible=not self._pair_code_visible
        if self._pair_code_visible:
            self.pair_code_toggle.configure(text="备用码 ▾")
            self.pair_extra.grid()
        else:
            self.pair_code_toggle.configure(text="备用码 ▸")
            self.pair_extra.grid_remove()

    def set_web_setup(self,expanded):
        self._web_setup_open=bool(expanded)
        self.web_setup_toggle.configure(text="首次安装与连接 "+("▾" if expanded else "▸"))
        if expanded:
            self.web_setup_frame.grid()
        else:
            self.web_setup_frame.grid_remove()

    def toggle_web_setup(self):
        self._web_setup_manual=True
        self.set_web_setup(not self._web_setup_open)

    def auto_detect(self,mode):
        self._detect_job=None
        if self.closed.is_set() or self.busy or companion.MODES[self.mode.get()]!=mode:
            return
        if mode=="codex":
            self.refresh_targets("codex")
        elif mode in companion.WEB_MODES:
            self.refresh_web_targets(mode)
        elif mode=="local":
            self.run("local_check", self.check_local)
        elif self.harness_connection is not None and self.harness_connection.connected:
            self.refresh_targets("harness")
        else:
            self.connect_harness_desktop()

    def _open_edge(self, url):
        from . import local_translate
        edge=local_translate.discover()
        if not edge:
            raise companion.CompanionError("未找到 Microsoft Edge，请先安装 Edge。")
        try:
            subprocess.Popen([str(edge),url])
        except OSError:
            raise companion.CompanionError("无法打开 Microsoft Edge，请手动打开浏览器。") from None

    def open_browser_provider(self, mode):
        from .web_companion import PROVIDERS
        try:
            self._open_edge(PROVIDERS[companion.WEB_MODES[mode]][1])
        except (OSError,companion.CompanionError) as error:
            messagebox.showwarning("打开网页版",str(error),parent=self)

    def open_browser_extension(self):
        path=Path(__file__).resolve().parents[1]/"extensions"/"web-companion"
        try:
            if not (path/"manifest.json").is_file():
                raise companion.CompanionError("随附的 Edge 扩展文件缺失，请重新安装课畔。")
            self.clipboard_clear()
            self.clipboard_append(str(path))
            self._open_edge("edge://extensions/")
            self.open_web_guide(install_prepared=True)
        except (OSError,companion.CompanionError) as error:
            messagebox.showwarning("安装扩展",str(error),parent=self)

    def open_web_guide(self, *, install_prepared=False):
        from .web_guide import show_guide
        show_guide(self, install_prepared=install_prepared)

    def copy_web_code(self):
        code=self.web_code.get()
        if code:
            self.clipboard_clear()
            self.clipboard_append(code)

    def pair_web_browser(self):
        self._web_started=True
        def work():
            from .web_companion import get_bridge
            bridge=get_bridge().start()
            return bridge,bridge.begin_pairing(allow_auto=True)
        self.run("web_pair",work)

    def refresh_web_targets(self, mode):
        self._web_started=True
        def work():
            from .web_companion import get_bridge
            bridge=get_bridge().start()
            return bridge,bridge.list_targets(companion.WEB_MODES[mode],include_stale=True)
        self.run(mode,work)

    def display_web_targets(self, mode, bridge, targets):
        if self.closed.is_set() or companion.MODES[self.mode.get()]!=mode:
            return
        self.browser_bridge=bridge
        if not self._web_setup_manual and not self._web_pair_until:
            self.set_web_setup(not bridge.paired)
        if self._web_pair_until and time.monotonic()>=self._web_pair_until:
            self._web_pair_until=0.0
            self.web_code.set("")
        targets=list(targets)
        selected=self.target_id.get()
        visible=list(targets)
        # The chosen destination is a saved preference, not a live connection.
        # Keep it selected while the bridge is reconnecting; never silently
        # substitute another bound chat when the original disappears.
        if selected and not any(identifier==selected for identifier,_ in targets):
            title=next((title for identifier,title in self.targets if identifier==selected),
                       self.config.get(mode+"_title","") if self.config.get(mode+"_target")==selected else "")
            visible.append((selected,title or "原选择的聊天"))
        if self.targets!=visible or getattr(self,"_visible_web_targets",None)!=targets:
            self.targets=visible
            self._visible_web_targets=targets
            from collections import Counter
            names=Counter(title or "已绑定聊天" for _,title in visible)
            confirmed={identifier for identifier,_ in targets}
            labels=[(title or "已绑定聊天")+(f" · {identifier[-8:]}" if names[title or "已绑定聊天"]>1 else "")
                    +("（暂未连接）" if identifier not in confirmed else "")
                    for identifier,title in visible]
            self.target_box.configure(values=labels)
            self.target_choice.set("")
            for idx,(identifier,_) in enumerate(visible):
                if identifier==self.target_id.get():
                    self.target_box.current(idx)
                    break
            else:
                # The extension only exposes explicitly bound chats; the user
                # still confirms the destination when saving the configuration.
                if len(targets)==1:
                    self.target_box.current(0)
                    self.choose_target()
                else:
                    self.target_id.set("")
        selected=self.target_id.get()
        if selected and not any(identifier==selected for identifier,_ in targets):
            if bridge.connected:
                self.status.set("原选择的聊天暂未连接。请打开原聊天，或主动选择其他已绑定聊天；不会自动更换。")
            elif bridge.paired:
                self.status.set("已保留原选择；正在等待 Edge 恢复连接，无需重复配对。")
            else:
                self.status.set("已保留原选择；尚未配对，请先连接 Edge。")
        elif targets:
            if bridge.connected:
                self.status.set(f"Edge 已连接 · 找到 {len(targets)} 个已绑定聊天，请选择并保存。")
            else:
                self.status.set("聊天绑定已保留；Edge 暂未响应，等待自动恢复连接。")
        elif bridge.paired:
            self.status.set("浏览器已配对。请打开对应网页聊天并在扩展中绑定，等待自动识别。")
        elif self._web_pair_until:
            self.status.set("配对已开启，请在 Edge 扩展中点击「一键连接」。备用码可在需要时使用。")
        else:
            self.status.set("尚未配对。首次安装扩展后，请点击「一键配对」，再打开扩展点击「一键连接」。")
        if self._web_refresh_job is None:
            self._web_refresh_job=self.after(2000,lambda:self.poll_web_targets(mode))

    def poll_web_targets(self, mode):
        self._web_refresh_job=None
        if self.closed.is_set() or companion.MODES[self.mode.get()]!=mode or self.browser_bridge is None:
            return
        if self.busy:
            self._web_refresh_job=self.after(2000,lambda:self.poll_web_targets(mode))
            return
        try:
            self.display_web_targets(mode,self.browser_bridge,self.browser_bridge.list_targets(companion.WEB_MODES[mode],include_stale=True))
        except Exception as error:
            self.status.set(companion.safe_error(error))
            self._web_refresh_job=self.after(2000,lambda:self.poll_web_targets(mode))

    def toggle_web_options(self):
        self.web_expanded=not self.web_expanded
        if self.web_expanded:
            self.web_frame.grid()
        else:
            self.web_frame.grid_remove()
        self.advanced_toggle.configure(text="收起 Web 备用连接" if self.web_expanded else "其他连接方式（Web 备用）")

    def open_translation_api_guide(self):
        api_guide.show_guide(self,"api_translation")
        self.render()

    def ignore_translation_api_guide(self):
        api_guide.dismiss("api_translation")
        self.render()

    def connect_harness_desktop(self):
        if self.busy:
            return
        existing=self.harness_connection
        def work():
            from . import harness_desktop
            if existing is not None and isinstance(existing,harness_desktop.DesktopConnection) and existing.connected:
                return existing,existing.list_targets()
            conn=harness_desktop.DesktopConnection()
            try:
                return conn,conn.connect()
            except Exception:
                conn.close()
                raise
        self.run("harness",work)

    def prepare_harness_desktop(self):
        if self.busy:
            return
        if not messagebox.askyesno("准备或更新 Harness 陪读",
                "首次使用或需要更新插件时，请进行此操作。\n如果 Harness 正在运行，请先保存任务并从右下角托盘完全退出。\n点击「是」后，软件将自动安装或更新配套插件并重新打开 Harness。",parent=self):
            return
        def work():
            from . import harness_desktop
            return harness_desktop.install_and_start()
        self.run("harness",work)

    def start_harness(self):
        if self.busy:
            return
        if self.harness_connection is not None and self.harness_connection.connected:
            self.status.set("已连接 Harness，请刷新聊天列表。")
            return
        if not messagebox.askyesno("启动 Harness",
                "将启动你本机安装的官方 Harness Web 服务并打开浏览器。\n请先退出正在运行的 Harness 桌面版及其他 Web 服务。继续？",parent=self):
            return
        def work():
            from . import harness_link
            conn=harness_link.HarnessConnection()
            try:
                return conn,conn.start_and_connect(open_browser=True)
            except Exception:
                conn.close()
                raise
        self.run("harness",work)

    def open_harness_browser(self):
        conn=self.harness_connection
        url=getattr(conn,"browser_url",None) if conn is not None else None
        if not conn or not conn.connected or not url:
            self.status.set("当前没有 Web 连接，桌面连接无需打开网页。")
            return
        import webbrowser
        webbrowser.open(url)

    def fill_deepseek(self):
        if self.endpoint.get().rstrip("/") not in ("https://api.deepseek.com","https://api.deepseek.com/chat/completions"):
            self.secret.set("")
        self.endpoint.set("https://api.deepseek.com")
        self.model.set("deepseek-flash")
        self.status.set("已填写 DeepSeek Flash 地址及模型；请输入自己的 API 密钥。")

    def test_api(self):
        try:
            endpoint=companion.normalize_endpoint(self.endpoint.get())
            model=self.model.get().strip()
            secret=self.secret.get().strip() or companion.load_api_secret(endpoint)
            if not secret or not model:
                raise companion.CompanionError("请填写模型和 API 密钥。")
            companion.api_key._validate_key(secret)
        except (companion.CompanionError,companion.api_key.KeyStorageError) as exc:
            self.status.set(str(exc))
            return
        self.run("api_test",lambda:companion.translate_api("The lecture begins now.",
            endpoint=endpoint,model=model,secret=secret))

    def test_local(self):
        from . import local_translate
        return local_translate.translate("The lecture begins now.")

    def run(self, operation, work):
        if self.busy:
            self.status.set("正在处理，请稍候……")
            return
        self.busy=True
        self.selector.configure(state="disabled")
        self.status.set("正在检查或连接，请稍候……")
        def worker():
            try:
                value=work()
                if self.closed.is_set():
                    if operation=="harness" and isinstance(value,tuple) and value[0] is not self.original_connection:
                        value[0].close()
                    elif (operation in companion.WEB_MODES or operation=="web_pair") and self.config["mode"] not in companion.WEB_MODES:
                        value[0].close()
                else:
                    self.responses.put((operation,True,value))
            except Exception as exc:
                # Display only known, sanitized errors, never tokens or provider payloads.
                if not self.closed.is_set():
                    self.responses.put((operation,False,exc))
        threading.Thread(target=worker,daemon=True).start()

    def refresh_targets(self, mode):
        if mode=="harness":
            existing=self.harness_connection
            if existing is not None and existing.connected:
                self.run("harness",lambda:(existing,existing.list_targets()))
            else:
                self.connect_harness_desktop()
            return
        def work():
            from . import codex_link
            status,path=codex_link.discover()
            if not path:
                raise companion.CompanionError(status)
            return codex_link.list_targets()
        self.run("codex",work)

    def connect_harness_web(self):
        if not self.busy:
            url=self.harness_url.get().strip()
            existing=self.harness_connection
            def work():
                from . import harness_link
                status=harness_link.discover()
                if url:
                    conn=harness_link.HarnessConnection()
                    try:
                        return conn,conn.connect(url)
                    except Exception:
                        conn.close()
                        raise
                if isinstance(existing,harness_link.HarnessConnection) and existing.connected:
                    return existing,existing.list_targets()
                raise companion.CompanionError(status.status+"；请填写官方 Web 启动时显示的本地授权链接。")
            self.run("harness",work)

    def check_contest_quota(self):
        from .contest_companion import get_quota
        return get_quota()

    def check_local(self):
        from . import local_translate
        return local_translate.availability()

    def prepare_local(self):
        from . import local_translate
        if self.busy:
            return
        if self.local_prepare_ticket is None:
            self.local_prepare_ticket=local_translate.reserve_prepare()
        ticket=self.local_prepare_ticket
        self.run("local_prepare",lambda:local_translate.prepare(ticket=ticket))

    def consume(self):
        self._consume_job=None
        try:
            while True:
                operation,ok,value=self.responses.get_nowait()
                self.busy=False
                self.selector.configure(state="readonly")
                current=companion.MODES[self.mode.get()]
                if not ok:
                    if operation=="contest_quota":
                        from .contest_companion import ContestCompanionError
                        self.status.set(str(value) if isinstance(value,ContestCompanionError) else "暂时无法查询赛事体验额度。")
                    else:
                        self.status.set(companion.safe_error(value))
                    continue
                if operation in companion.WEB_MODES:
                    bridge,targets=value
                    self.display_web_targets(operation,bridge,targets)
                elif operation=="web_pair" and current in companion.WEB_MODES:
                    bridge,code=value
                    self.web_code.set(code)
                    self._web_pair_until=time.monotonic()+120
                    self.display_web_targets(current,bridge,bridge.list_targets(companion.WEB_MODES[current],include_stale=True))
                    self.status.set("已开启配对，有效期 2 分钟。请在 Edge 扩展中点击「一键连接」，无需输入备用码。")
                elif operation in ("codex","harness"):
                    if operation=="harness":
                        conn,targets=value
                        if self.harness_connection is not None and self.harness_connection is not conn and self.harness_connection is not self.original_connection:
                            self.harness_connection.close()
                        self.harness_connection=conn
                        self.harness_url.set("")
                    else:
                        targets=value
                    if current!=operation:
                        continue
                    self.targets=list(targets)
                    if operation=="harness":
                        from collections import Counter
                        names=Counter(title or "未命名聊天" for _,title in self.targets)
                        labels=[(title or "未命名聊天")+(f" · {identifier[-8:]}" if names[title or "未命名聊天"]>1 else "")
                                for identifier,title in self.targets]
                    else:
                        labels=[f"{title or '未命名聊天'}  ·  {identifier}" for identifier,title in self.targets]
                    self.target_box.configure(values=labels)
                    kind="桌面版已连接" if operation=="harness" and hasattr(self.harness_connection,"bind") else "已连接"
                    self.status.set(f"{kind} · 找到 {len(self.targets)} 个聊天，请选择。" if self.targets else "没有可选聊天，请先新建聊天再刷新。")
                    for idx,(identifier,title) in enumerate(self.targets):
                        if identifier==self.target_id.get():
                            self.target_box.current(idx)
                            break
                elif operation=="harness_detect" and current=="harness":
                    self.status.set(str(value))
                elif current=="contest" and operation=="contest_quota":
                    segments,summaries=value
                    self.status.set(f"实时剩 {segments}/20 次 · 总结剩 {summaries}/2 次")
                elif current=="local":
                    self.status.set("试译结果："+str(value) if operation=="local_test" else (
                        str(value) if isinstance(value,str) else "语言包准备已完成，可再次检查。"))
                elif current=="api" and operation=="api_test":
                    self.status.set("连接成功 · 试译结果："+str(value))
        except queue.Empty:
            pass
        if not self.closed.is_set():
            self._consume_job=self.after(100,self.consume)

    def choose_target(self):
        idx=self.target_box.current()
        if 0<=idx<len(self.targets):
            self.target_id.set(self.targets[idx][0])

    def validate(self):
        if self.busy:
            messagebox.showinfo("正在处理","请等待当前检测或准备完成。",parent=self)
            return False
        mode=companion.MODES[self.mode.get()]
        config=dict(self.config)
        config["mode"]=mode
        config["style"]=self.selected_style()
        # Explicit radio selection authorizes future official-class/import text.
        # Merely navigating to the contest mode and saving does not grant consent.
        config["contest_consent"]=self.contest_consent.get() if mode=="contest" else "unset"
        if mode in ("codex", "harness"):
            config["checkpoints"]="on" if self.checkpoint_enabled.get() else "off"
        secret_to_save=None
        try:
            if mode in companion.EXTERNAL_MODES:
                target=self.target_id.get().strip()
                if not target or len(target)>200:
                    raise companion.CompanionError("请先选择要陪读的聊天。")
                if mode=="codex":
                    import uuid
                    try:
                        target=str(uuid.UUID(target))
                    except ValueError:
                        raise companion.CompanionError("Codex 聊天编号格式不正确（应为 UUID）。") from None
                name=next((title for identifier,title in self.targets if identifier==target),
                          self.config[mode+"_title"] if self.config[mode+"_target"]==target else "")
                config[mode+"_target"]=target
                config[mode+"_title"]=name
                if mode in companion.WEB_MODES:
                    if self.browser_bridge is None:
                        raise companion.CompanionError("该网页聊天尚未连接。请在 Edge 扩展中绑定，等待自动识别。")
                    provider=companion.WEB_MODES[mode]
                    cached=self.browser_bridge.list_targets(provider,include_stale=True)
                    known=any(identifier==target for identifier,_ in cached)
                    saved=self.config.get(mode+"_target")==target
                    # A temporary missed heartbeat is not an authorization
                    # failure. Save even a first choice if the extension has
                    # already explicitly announced it. A previously saved
                    # choice can also survive app startup awaiting its first
                    # poll. Sending still requires live proof of the original
                    # binding; a fresh snapshot missing it is an actual loss.
                    if not known and not (saved and self.browser_bridge.paired and not self.browser_bridge.connected):
                        raise companion.CompanionError("原网页聊天尚未连接。请打开原聊天等待 Edge 识别，或在扩展中重新绑定。")
            elif mode=="api":
                config["endpoint"]=companion.normalize_endpoint(self.endpoint.get())
                config["model"]=self.model.get().strip()
                if not config["model"]:
                    raise companion.CompanionError("请填写模型名称。")
                value=self.secret.get().strip()
                if value:
                    companion.api_key._validate_key(value)
                    secret_to_save=value
                elif not companion.load_api_secret(config["endpoint"]):
                    raise companion.CompanionError("请填写 API 密钥；更换接口地址后需重新输入。")
            changed=mode!=self.config["mode"]
            if mode in companion.EXTERNAL_MODES:
                changed=changed or config[mode+"_target"]!=self.config[mode+"_target"]
            if mode in ("codex", "harness") and config["checkpoints"]=="on":
                changed=changed or self.config.get("checkpoints")!="on"
            if mode=="api":
                changed=changed or config["endpoint"]!=self.config["endpoint"] or config["model"]!=self.config["model"]
            if mode in (*companion.EXTERNAL_MODES,"api") and changed:
                destination=(companion.LABELS[mode]+" · "+(config[mode+"_title"] or config[mode+"_target"])) if mode in companion.EXTERNAL_MODES else config["endpoint"]
                checkpoint_notice = ("已开启阶段笔记，软件会在当前绑定聊天中查询笔记回复，仅保存本软件发起的笔记，可能增加 AI 额度消耗。\n"
                                     if mode in ("codex", "harness") and config["checkpoints"]=="on" else "")
                if not messagebox.askyesno("启用 AI 陪读",
                  f"正式课堂的新英文转写将自动发往：\n{destination}\n"
                  + checkpoint_notice + "请确认有权处理课堂内容，并且目标聊天或 API 是你自己的。继续？",parent=self):
                    return False
            if mode=="harness" and self.harness_connection is not None and self.harness_connection.connected:
                if self.targets and not any(identifier==config["harness_target"] for identifier,_ in self.targets):
                    raise companion.CompanionError("所选聊天不在当前列表中，请重新选择。")
                bind=getattr(self.harness_connection,"bind",None)
                if callable(bind):
                    bind(config["harness_target"])
            if secret_to_save is not None:
                companion.save_api_secret(secret_to_save,config["endpoint"])
            companion.save_config(config)
        except (OSError,ValueError,HarnessError,companion.CompanionError,companion.api_key.KeyStorageError,RuntimeError) as error:
            messagebox.showerror("无法保存",companion.safe_error(error) if isinstance(error,RuntimeError) else "请检查设置及文件写入权限。",parent=self)
            return False
        self.result=(config,self.harness_connection)
        return True

    def cancel(self,event=None):
        self.closed.set()
        for handle in (self._consume_job,self._detect_job,self._web_refresh_job):
            if handle is not None:
                try:
                    self.after_cancel(handle)
                except tk.TclError:
                    pass
        if self.result is None and self.harness_connection is not None and self.harness_connection is not self.original_connection:
            self.harness_connection.close()
        if self.local_prepare_ticket is not None and (self.result is None or self.result[0]["mode"]!="local"):
            from . import local_translate
            local_translate.cancel_prepare(self.local_prepare_ticket)
        if (self._web_started and self.config["mode"] not in companion.WEB_MODES and
                (self.result is None or self.result[0]["mode"] not in companion.WEB_MODES)):
            from .web_companion import get_bridge
            (self.browser_bridge or get_bridge()).close()
        super().cancel(event)

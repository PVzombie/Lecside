import datetime as dt
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import queue
import threading
import time
import wave
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__, companion, model_download, api_guide, runtime_paths, contest_companion
from .api_key import (KeyStorageError, load_api_key, load_bailian_config, load_doubao_key,
                      save_api_key, save_bailian_config, save_doubao_key)
from .audio import LOCAL_CHUNK_OVERLAP_SECONDS, Recorder, discover_devices
from .bailian_asr import BAILIAN_MODEL, normalize_bailian_endpoint
from .doubao_asr import DOUBAO_MODEL
from .engine import (CLOUD_MODELS, LOCAL_MODELS, RECOGNITION_MODELS, ROOT, import_audio, summarize_transcription_gaps,
                     local_model_ready, cloud_provider_name,
                     transcription_worker)
from .openai_transcribe import CLOUD_MODEL, CloudTranscriptionError
from .desktop import copy_text
from .display import display_scale, set_window_icons
from .controls import BG, WHITE, INK, MUTED, INDIGO, LINE, SOFT, FONT
from .card_view import TranscriptCards
from .cards import card_copy_payload, card_new_text, cards_from_lines
from .classroom_notes import saved_cards
from .classroom import (MODES, MODE_LABELS, MODE_PRESETS, MARK_KINDS, parse_glossary,
                        add_mark, save_marks_report)
from .refresh_art import AnimatedArtwork, load_refresh_image
from .storage import (local_time, local_now, delete_audio_after_transcription,
                      CLASS_AUDIO_RETENTION_OPTIONS, get_class_audio_retention, set_class_audio_retention,
                      get_course_vocabulary, get_save_root, get_save_roots, new_session_directory,
                      initialize_release_settings,
                      get_course_profiles,
                      set_course_profile, get_classroom_mode, set_classroom_mode,
                      get_selected_model, set_selected_model, get_onboarding_seen,
                      mark_onboarding_seen, get_recording_preferences,
                      set_recording_preferences)
from .retention import (new_class_audio_policy, try_acquire_audio_lease, complete_class_audio,
                        recover_interrupted_classes, finish_recording_session,
                        class_audio_expiry, sweep_expired_audio, confirm_class_audio, hold_class_audio)
from .transcript import TranscriptLine, format_clock
from .viewers import show_files, show_logs, show_text

LOG = logging.getLogger(__name__)


def audio_retention_status(manifest):
    """Describe the durable per-class policy, including unfinished recognition."""
    if not manifest:
        return "原始录音已保留；尚未确认自动清理时间。"
    status = manifest["status"]
    if status == "deleted":
        return "原始录音已自动清理；文字、标记及其他文件仍保留。"
    if status == "retained":
        return "原始录音已保存，不自动删除；文字保留。"
    if status == "held":
        return "本节录音因转写异常或待核对片段已保留，不自动删除。"
    if status == "awaiting_review":
        return "原始录音已保存，等待确认转写结果；暂不会自动删除。"
    expiry = local_time(dt.datetime.fromisoformat(manifest["expires_at"]))
    return "原始录音将在 {} 自动清理；文字保留。".format(expiry.strftime("%m-%d %H:%M:%S"))


def _read_saved_session(saved):
    """Validate a candidate before applying any of it to the current window."""
    from .gap_retry import read_gap_ranges

    directory = saved.parent
    data = json.loads(saved.read_text(encoding="utf-8-sig"))
    lines = [TranscriptLine(**item) for item in data["lines"]]
    ranges = read_gap_ranges(directory)
    gap_summary = summarize_transcription_gaps(ranges) if ranges else ""
    if ranges and not (directory / "transcription_gaps.json").exists():
        gap_summary = gap_summary.replace("transcription_gaps.json", "warnings.txt")
    if not lines and not gap_summary:
        return None
    metadata_file = directory / "session.json"
    metadata = json.loads(metadata_file.read_text(encoding="utf-8-sig")) if metadata_file.exists() else {}
    cards = saved_cards(directory, transcript=data, metadata=metadata)
    for item in (*lines, *cards):
        if (not isinstance(item.text, str) or not math.isfinite(item.start)
                or not math.isfinite(item.end) or not 0 <= item.start <= item.end):
            raise ValueError("Invalid transcript segment")
    if any(type(card.key) is not int or card.key < 0 for card in cards) or len({card.key for card in cards}) != len(cards):
        raise ValueError("Invalid transcript card identifier")
    expiry = class_audio_expiry(directory)
    retention = audio_retention_status(expiry) if expiry else ""
    return lines, cards, metadata.get("kind") == "class", gap_summary, expiry, retention


def dialog_heading(parent, title, subtitle=None, *, warning=False):
    """A shared compact hierarchy for native configuration dialogs."""
    padding = round(12 * display_scale(parent))
    header = tk.Frame(parent, bg=WHITE, padx=padding, pady=padding,
                      highlightbackground=LINE, highlightthickness=1)
    header.pack(fill="x", pady=(0, 12))
    tk.Label(header, text=title, bg=WHITE, fg=INK, font=(FONT, 14, "bold"),
             anchor="w").pack(fill="x")
    if subtitle:
        tk.Label(header, text=subtitle, bg=WHITE, fg=("#925B20" if warning else MUTED),
                 font=(FONT, 10), wraplength=round(420*display_scale(parent)),
                 justify="left", anchor="w").pack(fill="x", pady=(6, 0))
    return header


def configure_logging():
    log_dir = runtime_paths.runtime_root() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "app.log", maxBytes=2_000_000,
                                 backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


class CourseVocabularyDialog(simpledialog.Dialog):
    def __init__(self, parent, topic, keywords):
        self.saved_topic = topic
        self.saved_keywords = keywords
        _, self.profiles = get_course_profiles()
        self.profiles.setdefault(topic, tuple((keyword, "") for keyword in keywords))
        super().__init__(parent, "课前词表")

    def body(self, parent):
        dialog_heading(parent, "按课程准备词表")
        header = tk.Frame(parent, bg=parent.cget("background"))
        header.pack(fill="x", pady=(0, 7))
        tk.Label(header, text="课程主题（可选）", bg=header.cget("background"),
                 fg="#262540", font=("Microsoft YaHei UI", 10)).pack(side="left")
        image = load_refresh_image(header, "vocabulary-dialog")
        if image is not None:
            artwork = AnimatedArtwork(header, {"vocabulary": image})
            artwork.pack(side="right")
            artwork.show("vocabulary", horizontal=True)
        self.topic = ttk.Combobox(parent, width=49, values=sorted(self.profiles))
        self.topic.set(self.saved_topic)
        self.topic.pack(fill="x", pady=(4, 12))
        ttk.Label(parent, text="每行一条：英文术语 = 中文译名（也可只写英文）").pack(anchor="w")
        self.keywords = tk.Text(parent, width=49, height=8, wrap="word", font=(FONT, 11),
                                bg=WHITE, fg=INK, relief="flat", highlightthickness=1,
                                highlightbackground=LINE, highlightcolor=INDIGO,
                                padx=10, pady=8, selectbackground=SOFT)
        self.keywords.pack(fill="both", pady=(4, 8))
        self.topic.bind("<<ComboboxSelected>>", self.load_profile)
        self.load_profile()
        ttk.Label(parent, text="例如：anthocyanins = 花青素").pack(anchor="w")
        ttk.Label(parent, text="选择旧课程可复用词表；输入新课程名后编辑并保存。").pack(anchor="w", pady=(7, 0))
        ttk.Label(parent, text="英文词用于转写，中文译名供复习时查阅。").pack(anchor="w")
        return self.topic

    def load_profile(self, _event=None):
        entries = self.profiles.get(self.topic.get().strip(), ())
        self.keywords.delete("1.0", "end")
        self.keywords.insert("1.0", "\n".join(term + (" = " + translation if translation else "")
                                               for term, translation in entries))

    def buttonbox(self):
        buttons = ttk.Frame(self)
        buttons.pack(fill="x", padx=10, pady=8)
        ttk.Button(buttons, text="取消", command=self.cancel).pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="保存", command=self.ok, style="Primary.TButton").pack(side="right")
        self.bind("<Escape>", self.cancel)
        self.topic.bind("<Return>", self.ok)
        self.keywords.bind("<Control-Return>", self.ok)

    def validate(self):
        topic = self.topic.get().strip()
        try:
            if len(topic) > 120 or (topic and (not topic.isprintable() or "<" in topic or ">" in topic)):
                raise ValueError("课程主题请填写一行文字（不能只有空格），最多 120 字。")
            entries = parse_glossary(self.keywords.get("1.0", "end-1c"))
            if sum(len(term) for term, _ in entries) > 1000:
                raise ValueError("英文术语总长度不能超过 1000 字。")
            set_course_profile(topic, entries)
        except ValueError as exc:
            messagebox.showerror("无法保存课前词表", str(exc), parent=self)
            return False
        except OSError:
            LOG.exception("Could not save course vocabulary")
            messagebox.showerror("无法保存课前词表", "无法写入课畔设置文件，请检查文件权限或是否被其他程序占用。", parent=self)
            return False
        self.result = topic, tuple(term for term, _ in entries)
        return True


class OpenAIConfigDialog(simpledialog.Dialog):
    def __init__(self,parent):
        super().__init__(parent,"云端识别密钥")

    def body(self,parent):
        dialog_heading(parent,"OpenAI 语音转写",
                       "云端识别会将录音分段发送给 OpenAI，可能产生费用。",warning=True)
        ttk.Label(parent,text="API 密钥").pack(anchor="w")
        self.key=ttk.Entry(parent,width=48,show="*")
        self.key.pack(fill="x",pady=(5,8))
        ttk.Label(parent,text="Windows 会加密保存密钥。之后可直接使用，也可在这里替换。",
                  wraplength=round(420*display_scale(parent))).pack(anchor="w")
        return self.key

    def buttonbox(self):
        buttons=ttk.Frame(self)
        buttons.pack(fill="x",padx=10,pady=8)
        ttk.Button(buttons,text="取消",command=self.cancel).pack(side="right",padx=(8,0))
        ttk.Button(buttons,text="保存",command=self.ok,style="Primary.TButton").pack(side="right")
        self.bind("<Escape>",self.cancel)
        self.bind("<Return>",self.ok)

    def validate(self):
        key=self.key.get().strip()
        try:
            save_api_key(key)
        except KeyStorageError as exc:
            messagebox.showerror("密钥保存失败",str(exc),parent=self)
            return False
        self.result=key
        return True


class BailianConfigDialog(simpledialog.Dialog):
    def __init__(self, parent, config):
        self.config = config
        super().__init__(parent, "百炼识别设置")

    def body(self, parent):
        dialog_heading(parent, "阿里云百炼", "云端语音识别可能产生费用，由你的百炼账户结算。", warning=True)
        ttk.Label(parent, text="百炼接口地址（北京）").pack(anchor="w")
        self.address = ttk.Entry(parent, width=55)
        if self.config:
            host = self.config[1].partition("/api/v1/")[0]
            self.address.insert(0, host)
        self.address.pack(fill="x", pady=(4, 10))
        ttk.Label(parent, text="可粘贴 API Host，或控制台左边的 Base URL。").pack(anchor="w")
        ttk.Label(parent, text="百炼 API 密钥").pack(anchor="w", pady=(12, 0))
        self.key = ttk.Entry(parent, width=55, show="*")
        self.key.pack(fill="x", pady=(4, 8))
        note = "密钥已保存，不修改可直接留空。" if self.config else "请输入完整密钥，Windows 会加密保存。"
        ttk.Label(parent, text=note).pack(anchor="w")
        return self.address

    def buttonbox(self):
        buttons = ttk.Frame(self)
        buttons.pack(fill="x", padx=10, pady=8)
        ttk.Button(buttons, text="取消", command=self.cancel).pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="保存", command=self.ok, style="Primary.TButton").pack(side="right")
        self.bind("<Escape>", self.cancel)
        self.bind("<Return>", self.ok)

    def validate(self):
        key = self.key.get().strip() or (self.config[0] if self.config else "")
        try:
            endpoint = normalize_bailian_endpoint(self.address.get())
            if not key or "*" in key:
                raise KeyStorageError("请输入完整的百炼 API 密钥。")
            save_bailian_config(key, endpoint)
        except (KeyStorageError, CloudTranscriptionError) as exc:
            messagebox.showerror("百炼设置未保存", str(exc), parent=self)
            return False
        self.result = key, endpoint
        return True


class DoubaoConfigDialog(simpledialog.Dialog):
    CONSOLE_URL="https://console.volcengine.com/speech/new/setting/apikeys?projectName=default"

    def __init__(self,parent,saved_key=None):
        self.saved_key=saved_key
        super().__init__(parent,"豆包语音识别设置")

    def body(self,parent):
        dialog_heading(parent, "火山引擎 · 豆包语音", "语音识别 2.0（小时版）")
        ttk.Label(parent,text="请先在豆包语音控制台开通对应服务并创建 API Key。云端识别可能产生费用，由你的账户结算。",
                  wraplength=390).pack(anchor="w",pady=(6,8))
        ttk.Button(parent,text="打开豆包语音控制台",command=lambda:webbrowser.open(self.CONSOLE_URL)).pack(anchor="w",pady=(0,10))
        ttk.Label(parent,text="API 密钥").pack(anchor="w")
        self.key=ttk.Entry(parent,width=48,show="*")
        self.key.pack(fill="x",pady=(4,8))
        note="密钥已加密保存，不修改可直接留空。" if self.saved_key else "请输入完整密钥，Windows 会加密保存。"
        ttk.Label(parent,text=note).pack(anchor="w")
        return self.key

    def buttonbox(self):
        buttons=ttk.Frame(self)
        buttons.pack(fill="x",padx=10,pady=8)
        ttk.Button(buttons,text="取消",command=self.cancel).pack(side="right",padx=(8,0))
        ttk.Button(buttons,text="保存",command=self.ok,style="Primary.TButton").pack(side="right")
        self.bind("<Escape>",self.cancel)
        self.bind("<Return>",self.ok)

    def validate(self):
        key=self.key.get().strip() or self.saved_key or ""
        try:
            if not key or "*" in key:
                raise KeyStorageError("请输入完整的豆包语音 API 密钥。")
            save_doubao_key(key)
        except KeyStorageError as exc:
            messagebox.showerror("豆包设置未保存",str(exc),parent=self)
            return False
        self.result=key
        return True


class ModelDownloadDialog(simpledialog.Dialog):
    """A selected optional model is downloaded only after the user's click."""
    def __init__(self,parent,name):
        self.name=name
        self.spec=model_download.OPTIONAL_MODELS[name]
        self.ready=False
        self.busy=False
        self.cancel_event=threading.Event()
        self.events=queue.Queue()
        self._poll_after=None
        super().__init__(parent,"下载离线识别模型")

    def body(self,parent):
        size=self.spec.total_bytes/1_000_000_000
        dialog_heading(parent,self.name,"下载离线识别模型")
        ttk.Label(parent,text=f"约 {size:.2f} GB · 下载一次后可离线使用，不产生语音识别 API 费用。",
                  wraplength=390).pack(anchor="w",pady=(6,8))
        ttk.Label(parent,text="较大的模型需要更多内存和识别时间，建议在性能较好的电脑上使用。",
                  wraplength=390).pack(anchor="w",pady=(0,8))
        self.mirror=tk.BooleanVar(master=self,value=False)
        self.mirror_checkbox=ttk.Checkbutton(parent,text="使用国内镜像下载（仍校验官方文件）",variable=self.mirror)
        self.mirror_checkbox.pack(anchor="w",pady=(0,7))
        self.progress=ttk.Progressbar(parent,maximum=100,mode="determinate",length=370)
        self.progress.pack(fill="x",pady=(8,5))
        self.detail=tk.StringVar(master=self,value="点击「开始下载」后仅下载此模型，不会自动下载其他模型。")
        ttk.Label(parent,textvariable=self.detail,wraplength=390).pack(anchor="w")

    def buttonbox(self):
        box=ttk.Frame(self)
        box.pack(fill="x",padx=10,pady=8)
        self.cancel_button=ttk.Button(box,text="关闭",command=self.cancel)
        self.cancel_button.pack(side="right",padx=(8,0))
        self.download_button=ttk.Button(box,text="开始下载",command=self.start_download,style="Primary.TButton")
        self.download_button.pack(side="right")
        self.bind("<Escape>",self.cancel)

    def start_download(self):
        if self.busy:
            return
        self.busy=True
        self.cancel_event.clear()
        mirror=self.mirror.get()
        self.mirror_checkbox.configure(state="disabled")
        self.download_button.configure(state="disabled")
        self.cancel_button.configure(text="取消下载",state="normal")
        self.progress.configure(value=0)
        self.detail.set("正在连接下载服务…")

        # Background work captures only plain Python values, never the Tk
        # dialog or its variables; destroying a Tk object from a worker can
        # crash Windows Tk during garbage collection.
        name,events,cancel=self.name,self.events,self.cancel_event

        def worker():
            try:
                path=model_download.download_model(name,
                    progress=lambda complete,total:events.put(("progress",complete,total)),
                    cancel=cancel,mirror=mirror)
                events.put(("done",path))
            except model_download.ModelDownloadCancelled:
                events.put(("cancelled",))
            except model_download.ModelDownloadError as error:
                events.put(("error",str(error)))
            except Exception:
                events.put(("error","下载失败，请检查网络、磁盘空间或下载线路。"))
        threading.Thread(target=worker,daemon=True,name="model-download").start()
        self._poll_after=self.after(100,self.poll_download)

    def poll_download(self):
        self._poll_after=None
        latest=None
        finished=None
        try:
            while True:
                item=self.events.get_nowait()
                if item[0]=="progress":
                    latest=item
                else:
                    finished=item
        except queue.Empty:
            pass
        if latest:
            _,done,total=latest
            percent=min(100,max(0,100*done/max(1,total)))
            self.progress.configure(value=percent)
            self.detail.set(f"{percent:.1f}% · {done/1_000_000_000:.2f} / {total/1_000_000_000:.2f} GB")
        if finished is None:
            self._poll_after=self.after(100,self.poll_download)
            return
        self.busy=False
        if finished[0]=="done":
            self.ready=True
            self.result=True
            super().cancel()
            return
        if finished[0]=="cancelled":
            self.cancel_button.configure(text="关闭",state="normal")
            self.detail.set("已取消下载，未完成的模型不会启用。")
        else:
            self.detail.set(finished[1])
        self.mirror_checkbox.configure(state="normal")
        self.download_button.configure(state="normal")
        self.cancel_button.configure(text="关闭",state="normal")

    def cancel(self,event=None):
        if self.busy:
            self.cancel_event.set()
            self.detail.set("正在取消下载，请稍候…")
            self.cancel_button.configure(state="disabled")
            return
        if self._poll_after is not None:
            try:
                self.after_cancel(self._poll_after)
            except tk.TclError:
                pass
            self._poll_after=None
        super().cancel(event)


class App:
    def __init__(self, root):
        self.root = root
        root.title("Lecside · 课畔")
        for icon in (ROOT / "assets" / "refresh" / "lesson-scribe-taskbar.ico",
                     ROOT / "assets" / "refresh" / "lesson-scribe.ico",
                     ROOT / "assets" / "lesson-scribe.ico"):
            if not icon.is_file():
                continue
            try:
                root.iconbitmap(str(icon))
                root.iconbitmap(default=str(icon))
                set_window_icons(root, icon)
                break
            except tk.TclError:
                LOG.warning("Could not load application icon", exc_info=True)
        scale = display_scale(root)
        available_width = round(root.winfo_screenwidth() * 0.94)
        available_height = round(root.winfo_screenheight() * 0.90)
        width = min(round(1180 * scale), available_width)
        height = min(round(800 * scale), available_height)
        root.geometry(f"{width}x{height}")
        root.minsize(min(round(980 * scale), width), min(round(700 * scale), height))
        root.configure(bg="#F5F7FC")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.events = queue.Queue()
        self.companion_config = companion.get_config()
        self.companion_worker = companion.CompanionWorker(self.events)
        self.companion_status = tk.StringVar()
        self.harness_connection = None
        self.web_bridge = None
        self.translations = {}
        if self.companion_config["mode"] in companion.WEB_MODES:
            try:
                self.start_web_bridge()
            except Exception:
                LOG.warning("Could not start optional browser companion bridge")
        self.update_companion_status()
        self.jobs = None
        self.stop_event = threading.Event()
        self.active = False
        self.recording = False
        self.closing = False
        self._close_prompt_open = False
        self.test_deadline = None
        self.recorder = None
        self.directory = None
        self.lines = []
        self.cards = []
        self.session_kind = None
        self._summary_session_is_class = False
        self._summary_session_is_import = False
        self._summary_request_open = False
        self._card_playback_key = None
        self._card_playback_state = "idle"
        self._card_playback_token = 0
        self._card_playback_timer = None
        self._card_preview_running = False
        self.session_course = "", ()
        self._copied_cards = {}
        self._copied_text = ""
        self.session_warnings = []
        self.asr_halted_reason = ""
        self.asr_gap_summary = ""
        self.retention_status = ""
        self._audio_lease = None
        self._expiry_sweep_busy = False
        self.session_delete_audio = True
        self.capture_failed = threading.Event()
        self.devices = []
        input_source, _ = get_recording_preferences()
        self.source = tk.StringVar(value="电脑声音 · 线上课堂" if input_source=="loopback" else "麦克风 · 线下课堂")
        self.device = tk.StringVar()
        saved_mode = get_classroom_mode()
        self.mode = tk.StringVar(value=MODE_LABELS[saved_mode])
        self.mark_kind = tk.StringVar(value=MARK_KINDS[0])
        self.audio_health = tk.StringVar(value="")
        self.interval = tk.StringVar(value=MODE_PRESETS[saved_mode][0])
        self.pause = tk.StringVar(value=MODE_PRESETS[saved_mode][1])
        self.model = tk.StringVar(value=get_selected_model())
        self.model_note = tk.StringVar()
        self.status = tk.StringVar(value="选择声音来源后即可开始上课" if self.model.get() else "请先选择英文识别模型")
        self.asr_status = tk.StringVar(value="英文转写按段保存，可复制到其他应用")
        self.clock = tk.StringVar(value="00:00:00")
        self.level_text = tk.StringVar(value="录音未开始")
        self.progress_text = tk.StringVar(value="")
        self.course_vocab = get_course_vocabulary()
        self.course_vocab_status = tk.StringVar()
        from .retention_dialog import RETENTION_LABELS
        self.audio_retention_label = tk.StringVar(value=RETENTION_LABELS[get_class_audio_retention()])
        self.update_course_vocab_status()
        self.build()
        self.sync_model_controls()
        self.refresh_devices()
        self.restore_last_session()
        self._onboarding_window = None
        self.root.after(100, self.poll)
        # Catch up on elapsed deadlines even if the app was closed at expiry.
        self.root.after(0, self.schedule_audio_expiry)
        self.root.after(350, self.maybe_show_onboarding)

    def build(self):
        from .ui_shell import build_shell
        build_shell(self)

    def maybe_show_onboarding(self):
        # A previous lesson or model choice may belong to a returning user.
        # Do not interrupt them after an update; the help button still works.
        if (not self.active and not self.closing and self.directory is None
                and self.root.winfo_viewable() and not get_onboarding_seen()):
            self.open_onboarding()

    def open_onboarding(self):
        if self.active or self.closing or self.companion_worker.pending:
            return
        existing = getattr(self, "_onboarding_window", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
        from .onboarding import show_onboarding
        self._onboarding_window = show_onboarding(self)

    def finish_onboarding(self):
        # Closing/skipping only dismisses the guide. It does not change
        # recognition model, enable AI or touch any classroom records.
        self._onboarding_window = None
        try:
            mark_onboarding_seen()
        except (OSError, ValueError, TypeError):
            LOG.warning("Could not save first-use guide dismissal")

    def save_audio_retention(self, key, *, save_root=None):
        from .retention_dialog import RETENTION_LABELS
        if self.active or self.closing:
            return False
        try:
            set_class_audio_retention(key, save_root=save_root)
        except (OSError, ValueError, TypeError) as exc:
            LOG.exception("Could not save audio retention setting")
            detail = str(exc) if isinstance(exc, ValueError) else "请检查用户数据或课堂记录目录是否可写，然后重试。"
            messagebox.showerror("无法保存录音设置", detail, parent=self.root)
            return False
        self.audio_retention_label.set(RETENTION_LABELS[key])
        return True

    def edit_audio_retention(self):
        if self.active or self.closing:
            return
        from .retention_dialog import AudioRetentionDialog
        dialog = AudioRetentionDialog(self.root, get_class_audio_retention(), save_root=get_save_root())
        if dialog.result is not None:
            if self.save_audio_retention(dialog.result, save_root=dialog.pending_save_root):
                if dialog.pending_save_root is not None:
                    self.status.set("今后的课堂记录将保存到新位置；历史记录未移动")

    def start_web_bridge(self):
        from .web_companion import get_bridge
        bridge = get_bridge().start()
        self.web_bridge = bridge
        return bridge

    def browser_target_status(self):
        mode=self.companion_config["mode"]
        if mode not in companion.WEB_MODES:
            return ""
        target=self.companion_config.get(mode+"_target", "")
        bridge=getattr(self,"web_bridge",None)
        if not bridge:
            return "已保存 · 等待浏览器连接" if target else "待连接浏览器"
        if not bridge.connected:
            if target and any(identifier==target for identifier,_ in bridge.list_targets(companion.WEB_MODES[mode],include_stale=True)):
                return "已保留绑定 · 等待浏览器恢复"
            if target:
                return "已保存 · 等待原聊天连接" if bridge.paired else "已保存 · 待连接浏览器"
            return "等待浏览器恢复" if bridge.paired else "待连接浏览器"
        if not any(identifier==target for identifier,_ in bridge.list_targets(companion.WEB_MODES[mode])):
            return "已保存 · 原聊天未连接" if target else "待绑定聊天"
        return ""

    def update_companion_status(self, message=None):
        self._companion_message = message
        config = self.companion_config
        mode = config["mode"]
        label = "已关闭" if mode == "off" else companion.LABELS[mode]
        if mode in companion.EXTERNAL_MODES:
            label += " · " + companion.STYLE_LABELS[companion.normalize_style(config.get("style"))]
            title = config.get(mode+"_title", "") or config.get(mode+"_target", "")
            if title:
                label += " · " + title[:25]
            if mode == "harness" and not (self.harness_connection and self.harness_connection.connected):
                label += "（待连接）"
            elif mode == "harness" and not getattr(self.harness_connection, "supports_checkpoints", False):
                label += "（本地笔记和总结需新版桌面插件）"
            if mode in companion.WEB_MODES:
                state=self.browser_target_status()
                self._browser_target_state=state
                if state:
                    label += "（"+state+"）"
        elif mode == "contest":
            consent = config.get("contest_consent", "unset")
            if consent != "on" and message is None:
                label += "（未启用）" if consent == "off" else "（待首次启用）"
            quota = contest_companion.cached_quota()
            if quota is not None:
                label += (f" · 实时剩 {quota[0]}/{contest_companion.COMPANION_LIMIT} 次"
                          f" · 总结剩 {quota[1]}/{contest_companion.SUMMARY_LIMIT} 次")
            elif message is None:
                label += " · 待确认额度"
        elif mode=="local":
            from . import local_translate
            if not local_translate.is_ready():
                label += "（待启用）"
        message = label if message is None else label + " · " + message
        pending = self.companion_worker.pending
        if pending:
            message += f" · 待处理 {pending} 段"
        self.companion_status.set("AI 陪读：" + message)
        self.update_summary_button()

    def edit_companion(self):
        if self.active or self.closing or self.companion_worker.pending:
            return
        from .companion_dialog import CompanionDialog
        dialog = CompanionDialog(self.root, self.companion_config, self.harness_connection)
        if dialog.result is not None:
            config, connection = dialog.result
            if self.companion_config["mode"]=="local" and config["mode"]!="local":
                from . import local_translate
                local_translate.close()
            if self.companion_config["mode"] in companion.WEB_MODES and config["mode"] not in companion.WEB_MODES:
                if getattr(self,"web_bridge",None):
                    self.web_bridge.close()
                    self.web_bridge = None
            if self.harness_connection and self.harness_connection is not connection:
                if getattr(self.harness_connection,"owns_host",False):
                    stop=messagebox.askyesno("是否关闭旧 Harness 服务",
                        "是否同时停止之前由课畔启动的服务？不停止可继续查看旧聊天。",parent=self.root,default="no")
                    self.harness_connection.close(stop_owned=stop)
                else:
                    self.harness_connection.close()
            self.companion_config, self.harness_connection = config, connection
            if config["mode"] in companion.WEB_MODES:
                try:
                    self.start_web_bridge()
                except Exception:
                    LOG.warning("Could not start optional browser companion bridge")
            self.update_companion_status()

    def companion_route(self):
        config = self.companion_config
        mode = config["mode"]
        if mode == "off":
            return None
        if mode == "contest":
            return companion.Route(mode, contest_companion.request,
                                   style=companion.normalize_style(config.get("style")))
        if mode == "codex":
            from . import codex_link
            status, path = codex_link.discover()
            if not path or not codex_link.is_valid_target(config["codex_target"]):
                raise companion.CompanionError("未检测到 Codex 或没有绑定有效聊天。")
            return companion.Route(mode, codex_link.send, config["codex_target"],
                                   style=companion.normalize_style(config.get("style")),
                                   checkpoint_enabled=config.get("checkpoints")=="on",
                                   checkpoint_read=codex_link.read_checkpoint)
        if mode == "harness":
            target=config["harness_target"]
            if not target:
                raise companion.CompanionError("请先在 AI 陪读设置中选择 Harness 聊天。")
            conn=self.harness_connection
            if conn is None or not conn.connected:
                from . import harness_desktop
                conn=harness_desktop.DesktopConnection()
                try:
                    targets=conn.connect()
                    if not any(identifier==target for identifier,_ in targets):
                        raise companion.CompanionError("已绑定的 Harness 聊天不可用，请重新选择。")
                    conn.bind(target)
                except Exception:
                    conn.close()
                    raise
                self.harness_connection=conn
            else:
                bind=getattr(conn,"bind",None)
                if callable(bind):
                    bind(target)
            supports_checkpoints=getattr(conn,"supports_checkpoints",False) is True
            return companion.Route(mode,conn.send,target,
                                   external_text_only=getattr(conn,"external_text_only",False) is True,
                                   style=companion.normalize_style(config.get("style")),
                                   checkpoint_enabled=config.get("checkpoints")=="on",
                                   checkpoint_send=getattr(conn,"send_checkpoint",None) if supports_checkpoints else None,
                                   checkpoint_read=getattr(conn,"read_checkpoint",None) if supports_checkpoints else None)
        if mode in companion.WEB_MODES:
            provider = companion.WEB_MODES[mode]
            target = config.get(mode+"_target", "")
            if not target:
                raise companion.CompanionError("请先通过 Edge 陪读扩展绑定一个网页聊天。")
            bridge = self.start_web_bridge()
            if not any(identifier==target for identifier,_ in bridge.list_targets(provider)):
                if not any(identifier==target for identifier,_ in bridge.list_targets(provider,include_stale=True)):
                    raise companion.CompanionError("已绑定的网页聊天未连接，请保持 Edge 中对应的聊天页面打开，或重新绑定。")
                # This exact formerly authorized binding is still known; the
                # bridge may queue, but it only releases the job to a fresh,
                # authenticated poll for the original bound target.
            return companion.Route(mode, lambda target_id,message:bridge.send(provider,target_id,message), target,
                                   style=companion.normalize_style(config.get("style")))
        if mode == "api":
            endpoint = companion.normalize_endpoint(config["endpoint"])
            secret = companion.load_api_secret(endpoint)
            model = config["model"]
            if not secret or not model:
                raise companion.CompanionError("请先填写内置翻译的 API 地址、模型和密钥。")
            return companion.Route(mode, lambda text: companion.translate_api(text,
                                        endpoint=endpoint, model=model, secret=secret))
        if mode == "local":
            from . import local_translate
            if not local_translate.discover():
                raise companion.CompanionError("未检测到 Microsoft Edge，请安装或更新后检查本机翻译。")
            # The readiness check uses the already-running private helper only.
            if not local_translate.is_ready():
                raise companion.CompanionError("请先在 AI 陪读设置中启用本机翻译，并保持专用助手窗口打开。")
            return companion.Route(mode, local_translate.translate)
        return None

    def finish_companion_result(self, value):
        self.companion_worker.completed_one()
        if self.directory and Path(self.directory) == value["directory"]:
            if value["translated"]:
                self.translations = companion.read_translations(self.directory)
                self.update_card_marks()
            self.update_companion_status(value["message"])
            if value.get("summary_saved") and not self.closing:
                # This follows only the user's explicit summary button.
                path = Path(self.directory) / "classroom_summary.txt"
                try:
                    summary = path.read_text(encoding="utf-8-sig")
                    show_text(self.root, "课堂总结", summary, "赛事 AI 生成 · 已保存到本节课堂目录",
                              "课堂总结.txt", export_source=path)
                except (OSError, ValueError, tk.TclError):
                    self.update_companion_status("课堂总结已保存，可通过「查看保存文件」阅读。")
        else:
            self.update_companion_status(getattr(self, "_companion_message", None))
        if hasattr(self, "companion_button") and not self.active and not self.companion_worker.pending:
            self.companion_button.configure(state="normal")

    def can_request_summary(self):
        config = self.companion_config
        mode = config.get("mode")
        is_class = getattr(self, "_summary_session_is_class", getattr(self, "session_kind", None) == "class")
        if mode == "contest":
            quota = contest_companion.cached_quota()
            valid_route = ((is_class or getattr(self, "_summary_session_is_import", False))
                           and (quota is None or quota[1] > 0))
        else:
            valid_route = is_class and mode in companion.EXTERNAL_MODES and bool(config.get(mode+"_target"))
        return (
            not self.active and not getattr(self, "recording", False) and not self.closing
            and not getattr(self, "_summary_request_open", False)
            and not self.companion_worker.pending
            and self.directory is not None
            and (any(card.text.strip() for card in self.cards) or any(line.text.strip() for line in self.lines))
            and valid_route
        )

    def update_summary_button(self):
        if hasattr(self, "summary_button"):
            self.summary_button.configure(state="normal" if self.can_request_summary() else "disabled")

    def request_classroom_summary(self):
        if not self.can_request_summary():
            return
        directory, cards = self.directory, tuple(self.cards)
        if not any(card.text.strip() for card in cards):
            cards = tuple(cards_from_lines(self.lines))
        config = self.companion_config
        mode = config["mode"]
        target = config.get(mode+"_target", "")
        title = config.get(mode+"_title")
        destination = companion.LABELS[mode] + " · " + (title or target)
        if title and title != target:
            destination += "\n聊天编号：" + target
        result_notice = ("\n成功取回的总结回复将保存到本节课堂目录。" if mode in ("codex", "harness")
                         else "\n总结回复将在对应的网页聊天中查看。")
        if mode == "contest":
            prompt = (
                "将向赛事 AI 服务发送本节英文转写、时间戳和已有课堂资料（不上传原始音频）。\n"
                "这会消耗 1 次赛事总结额度。超长资料会选取有代表性的片段。\n"
                "成功后将保存并显示课堂总结。确认发送？"
            )
        else:
            prompt = ("将向当前绑定聊天发送课堂总结请求，附上本节课已保存的阶段笔记及必要的英文转写：\n"
                      + destination + result_notice + "\n\n可能消耗 AI 额度或产生费用。确认发送？")
        self._summary_request_open = True
        self.update_summary_button()
        try:
            if not messagebox.askyesno("课堂总结", prompt, parent=self.root, **({"default":"no"} if mode == "contest" else {})):
                return
            current = self.companion_config
            if (self.active or self.closing or self.companion_worker.pending or self.directory != directory
                    or current.get("mode") != mode or current.get(mode+"_target", "") != target):
                raise companion.CompanionError("当前课堂或绑定聊天已变更，请重新确认。")
            route = self.companion_route()
            if route is None or route.mode != mode or route.target != target:
                raise companion.CompanionError("当前绑定聊天不可用，请检查 AI 陪读设置。")
            if self.companion_worker.request_summary(directory, route, cards):
                self.update_companion_status("已请求课堂总结")
                if hasattr(self, "companion_button"):
                    self.companion_button.configure(state="disabled")
            else:
                self.update_companion_status("课堂总结未加入队列")
        except Exception as exc:
            messagebox.showerror("无法生成课堂总结", companion.safe_error(exc), parent=self.root)
        finally:
            self._summary_request_open = False
            self.update_summary_button()

    def destroy_window(self, *, abandon_companion=False):
        if getattr(self, "_destroying", False):
            return
        self._destroying = True
        self.stop_card_playback()
        if abandon_companion:
            self.companion_worker.cancel_pending()
            # Close the UI immediately. The remaining cleanup only stops our
            # local helpers; an in-flight Harness request may hold its lock,
            # so let the process exit without waiting on that connection.
            self.root.destroy()
        conn=getattr(self,"harness_connection",None)
        if conn is not None and not abandon_companion:
            try:
                if getattr(conn,"owns_host",False):
                    stop=messagebox.askyesno("是否关闭 Harness",
                        "要同时停止课畔启动的 Harness 服务吗？\n选「否」可保留服务和正在生成的译文。下次打开课畔时需重新授权；若旧版无法重新授权，请先关闭旧的 Harness 服务。",parent=self.root,default="no")
                    conn.close(stop_owned=stop)
                else:
                    conn.close()
            except Exception:
                LOG.warning("Could not close Harness companion connection")
        bridge = getattr(self,"web_bridge",None)
        if bridge is not None:
            try:
                bridge.close()
            except Exception:
                LOG.warning("Could not close browser companion bridge")
        from . import local_translate
        stop_local=getattr(local_translate,"shutdown",local_translate.close)
        if callable(stop_local):
            try:
                stop_local()
            except Exception:
                LOG.warning("Could not close local translation helper")
        if not abandon_companion:
            self.root.destroy()

    def source_key(self):
        return "microphone" if self.source.get().startswith("麦克风") else "loopback"

    def sync_model_controls(self):
        model = self.model.get()
        selected = model in RECOGNITION_MODELS
        if getattr(self,"option_boxes",None):
            self.option_boxes[0].configure(style="Lesson.TCombobox" if selected else "Attention.TCombobox")
        if hasattr(self,"activity_badge"):
            self.activity_badge.set_attention(not selected)
        cloud = model in CLOUD_MODELS
        optional = model in model_download.OPTIONAL_MODELS
        ready = selected and (cloud or local_model_ready(model))
        mode = MODES[self.mode.get()]
        preset_interval, preset_pause = MODE_PRESETS[mode]
        if mode != "standard" or cloud or self.interval.get() not in ("30", "60"):
            self.interval.set(preset_interval)
        if cloud:
            self.pause.set(preset_pause)
        interval_values = ("15", "30", "120") if cloud else ("15", "30", "60", "120")
        self.interval_box.configure(values=interval_values,
            state="disabled" if self.active or not selected else "readonly")
        state = "disabled" if self.active or not selected or cloud else "readonly"
        self.pause_box.configure(state=state)
        key_text = ("百炼设置" if model == BAILIAN_MODEL else "豆包密钥" if model == DOUBAO_MODEL
                    else "云端密钥" if cloud else "下载模型" if optional and not ready
                    else "已下载" if optional else "已内置" if selected else "模型设置")
        self.key_button.configure(text=key_text,
                                  state="normal" if (cloud or optional and not ready) and not self.active else "disabled")
        for button in (self.start_button, self.test_button, self.import_button):
            button.configure(state="normal" if ready and not self.active else "disabled")
        if not selected:
            self.model_note.set("请先选择英文识别模型")
        elif cloud:
            self.model_note.set(f"{cloud_provider_name(model)} · 可能计费 · {self.interval.get()} 秒/段")
        elif optional:
            size=model_download.OPTIONAL_MODELS[model].total_bytes/1_000_000_000
            self.model_note.set("离线识别已就绪 · 音频留在本机" if ready else f"约 {size:.2f} GB · 首次需下载")
        else:
            self.model_note.set("内置离线识别 · 音频留在本机" if ready else "内置模型文件不完整，请重新安装")
        self.update_api_guide_banner()

    def update_api_guide_banner(self):
        if not hasattr(self,"api_guide_banner"):
            return
        provider=self.model.get()
        applicable=provider in CLOUD_MODELS and api_guide.has_guide(provider)
        if applicable:
            self.api_guide_button.pack(side="right",padx=(0,4))
            self.api_guide_button.configure(state="disabled" if self.active else "normal")
        else:
            self.api_guide_button.pack_forget()
        if applicable and not self.active and not api_guide.is_dismissed(provider):
            self.api_guide_provider.set(f"{cloud_provider_name(provider)} · API 可能需要收费")
            self.api_guide_banner.grid()
        else:
            self.api_guide_banner.grid_remove()

    def open_selected_api_guide(self):
        if self.active or self.closing:
            return
        provider=self.model.get()
        if api_guide.has_guide(provider):
            api_guide.show_guide(self.root,provider)
            self.update_api_guide_banner()

    def ignore_selected_api_guide(self):
        provider=self.model.get()
        if api_guide.has_guide(provider):
            api_guide.dismiss(provider)
            self.update_api_guide_banner()

    def change_model(self):
        if self.active or self.closing:
            return
        model = self.model.get()
        if model not in RECOGNITION_MODELS:
            return
        try:
            set_selected_model(model)
        except (ValueError, OSError):
            LOG.exception("Could not save recognition model")
            messagebox.showerror("模型未保存", "无法写入设置文件，请检查文件夹权限或是否被设为只读。", parent=self.root)
        self.sync_model_controls()
        if model in model_download.OPTIONAL_MODELS and not local_model_ready(model):
            self.status.set("此离线模型尚未下载，下载后即可使用。")
            self.download_selected_model()
        elif self.directory is None:
            self.status.set("已选择识别模型，可试录或开始上课")

    def download_selected_model(self):
        if self.active or self.closing:
            return
        model=self.model.get()
        if model not in model_download.OPTIONAL_MODELS:
            return
        if local_model_ready(model):
            self.sync_model_controls()
            return
        dialog=ModelDownloadDialog(self.root,model)
        self.sync_model_controls()
        if dialog.result and local_model_ready(model):
            self.status.set("离线模型下载完成，可以试录或开始上课。")
        else:
            self.status.set("模型尚未下载，可先更换其他模型或稍后再下载。")

    def require_model(self):
        model=self.model.get()
        if model in CLOUD_MODELS or (model in LOCAL_MODELS and local_model_ready(model)):
            return True
        if model in model_download.OPTIONAL_MODELS:
            self.status.set("选中的离线模型尚未下载。")
            messagebox.showinfo("先下载模型", "请点击识别模型旁边的「下载模型」，或选择其他已就绪的模型。",parent=self.root)
            return False
        if model in LOCAL_MODELS:
            messagebox.showwarning("模型文件不完整", "内置英文模型文件不完整，请重新安装课畔。",parent=self.root)
            return False
        self.status.set("请先选择英文识别模型")
        messagebox.showinfo("先选择模型", "请从英文识别模型下拉框中选择一个模型。", parent=self.root)
        return False

    def change_mode(self, *, reset_interval=True):
        if self.active or self.closing:
            return
        mode = MODES[self.mode.get()]
        interval, pause = MODE_PRESETS[mode]
        if reset_interval:
            self.interval.set(interval)
        self.pause.set(pause)
        try:
            set_classroom_mode(mode)
        except (ValueError, OSError):
            LOG.exception("Could not save classroom mode")
            messagebox.showerror("模式未保存", "无法写入设置文件，请检查文件夹权限或是否被设为只读。")
        self.sync_model_controls()

    def change_interval(self):
        """The left cadence selector and the top presets describe the same choice."""
        if self.active or self.closing:
            return
        interval = self.interval.get()
        choices = ("15", "30", "120") if self.model.get() in CLOUD_MODELS else ("15", "30", "60", "120")
        if interval not in choices:
            self.sync_model_controls()
            return
        mode = {"15": "fast", "120": "listen"}.get(interval, "standard")
        self.mode.set(MODE_LABELS[mode])
        self.change_mode(reset_interval=False)

    def edit_course_vocab(self):
        if self.active or self.closing:
            return
        dialog = CourseVocabularyDialog(self.root, *self.course_vocab)
        if dialog.result is not None:
            self.course_vocab = dialog.result
            self.update_course_vocab_status()

    def update_course_vocab_status(self):
        topic, keywords = self.course_vocab
        parts = [topic[:12]] if topic else []
        if keywords:
            parts.append(f"{len(keywords)} 个术语")
        self.course_vocab_status.set(" · ".join(parts) or "未设置")

    def configure_api_key(self):
        key = OpenAIConfigDialog(self.root).result
        if key is None:
            return None
        self.status.set("云端识别密钥已加密保存")
        return key

    def cloud_key(self):
        try:
            key = load_api_key()
        except KeyStorageError as exc:
            messagebox.showwarning("需要重新设置密钥", str(exc), parent=self.root)
            key = None
        return key or self.configure_api_key()

    def configure_cloud(self):
        if self.model.get() in model_download.OPTIONAL_MODELS:
            self.download_selected_model()
        elif self.model.get() == BAILIAN_MODEL:
            self.bailian_config(edit=True)
        elif self.model.get() == DOUBAO_MODEL:
            self.doubao_key(edit=True)
        elif self.model.get() == CLOUD_MODEL:
            self.configure_api_key()

    def bailian_config(self, *, edit=False):
        try:
            config = load_bailian_config()
            if config:
                config = config[0], normalize_bailian_endpoint(config[1])
        except (KeyStorageError, CloudTranscriptionError) as exc:
            messagebox.showwarning("需要重新设置百炼", str(exc), parent=self.root)
            config = None
        if edit or config is None:
            config = BailianConfigDialog(self.root, config).result
            if config:
                self.status.set("百炼设置已加密保存，可点击「试录 10 秒」")
        return config

    def cloud_credentials(self):
        model = self.model.get()
        if model == BAILIAN_MODEL:
            return self.bailian_config()
        if model == CLOUD_MODEL:
            key = self.cloud_key()
            return (key, "") if key else None
        if model == DOUBAO_MODEL:
            key = self.doubao_key()
            return (key, "") if key else None
        return None, ""

    def doubao_key(self, *, edit=False):
        try:
            key=load_doubao_key()
        except KeyStorageError as exc:
            messagebox.showwarning("需要重新设置豆包",str(exc),parent=self.root)
            key=None
        if edit or not key:
            key=DoubaoConfigDialog(self.root,key).result
            if key:
                self.status.set("豆包语音密钥已加密保存，可点击「试录 10 秒」。")
        return key

    def restore_last_session(self):
        skipped = 0
        candidates = []
        try:
            save_root = get_save_root()
            recovered, busy = recover_interrupted_classes(save_root)
            for saved in save_root.glob("*/*/transcript.json"):
                try:
                    if saved.parent.resolve() in busy:
                        continue
                    candidates.append((saved.stat().st_mtime_ns, saved))
                except OSError:
                    skipped += 1
        except OSError:
            LOG.exception("Could not list classroom recordings")
            self.status.set("暂时无法打开课堂记录目录，请在「录音保存」中检查保存位置。")
            return
        for _, saved in sorted(candidates, reverse=True):
            try:
                session = _read_saved_session(saved)
                if session is None:
                    continue
                translations = companion.read_translations(saved.parent)
                metadata_path = saved.parent / "session.json"
                is_import = (metadata_path.is_file() and
                             json.loads(metadata_path.read_text(encoding="utf-8-sig")).get("kind") == "import")
            except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
                LOG.warning("Skipping unreadable classroom record: %s", saved, exc_info=True)
                skipped += 1
                continue
            self.directory, self.translations = saved.parent, translations
            (self.lines, self.cards, self._summary_session_is_class,
             self.asr_gap_summary, expiry, self.retention_status) = session
            self._summary_session_is_import = is_import
            self.update_card_marks()
            label = "已载入上次转写" if not skipped else f"已跳过 {skipped} 份无法读取的记录，已载入较早的课堂"
            if saved.parent.resolve() in recovered:
                label = "已找回意外中断的课堂录音"
            detail = self.retention_status or "「复制新增」仅复制本次打开后还未复制的文字"
            self.asr_status.set("保存位置：" + str(self.directory))
            if self.asr_gap_summary:
                detail = "有未转写或待核对片段" + ("；" + self.retention_status if expiry else "")
                self.progress_text.set(self.asr_gap_summary)
                if not self.lines:
                    self.set_text("上次转写未完成，未生成文字。"
                                  + ("原录音已按规则清理，无法补转。" if expiry and expiry["status"] == "deleted"
                                     else "点击「漏段试听与补转」，选择要处理的时间段。"))
            self.status.set(label + "；" + detail)
            return
        if skipped:
            self.status.set(f"有 {skipped} 份课堂记录无法读取，原文件已保留。可继续上课或查看诊断日志。")

    def refresh_devices(self):
        try:
            self.devices = discover_devices(self.source_key())
            labels = [("默认 · " if d.is_default else "") + d.name for d in self.devices]
            self.device_box["values"] = labels
            preferred = next((i for i, d in enumerate(self.devices) if d.is_default), 0)
            _, remembered = get_recording_preferences()
            same = [i for i, d in enumerate(self.devices) if d.name == remembered.get(self.source_key())]
            if len(same) == 1:
                preferred = same[0]
            self.device.set(labels[preferred] if labels else "未发现可用设备")
            if not labels:
                self.status.set("未找到录音设备，请接入麦克风后刷新")
        except Exception:
            LOG.exception("Device discovery failed")
            self.status.set("无法读取音频设备，请查看日志")

    def change_audio_source(self):
        if self.active or self.closing:
            return
        try:
            set_recording_preferences(self.source_key())
        except (OSError, ValueError, TypeError):
            LOG.warning("Could not remember audio source")
        self.refresh_devices()

    def remember_audio_device(self):
        if self.active or self.closing:
            return
        index = self.device_box.current()
        if 0 <= index < len(self.devices):
            selected = self.devices[index]
            try:
                # Follow the system's changing default when that was chosen;
                # otherwise remember a specific user's device per audio source.
                set_recording_preferences(self.source_key(), device="" if selected.is_default else selected.name)
            except (OSError, ValueError, TypeError):
                LOG.warning("Could not remember audio device")

    def set_active(self, active, *, result="ready"):
        self.active = active
        if active:
            self.stop_card_playback()
            close_gap = getattr(self, "_close_gap_playback", None)
            if close_gap is not None:
                close_gap()
        for button in (self.start_button, self.test_button, self.import_button,
                       self.refresh_button, self.key_button, self.course_vocab_button):
            button.configure(state="disabled" if active else "normal")
        for box in (self.source_box, self.device_box, *self.option_boxes):
            box.configure(state="disabled" if active else "readonly")
        self.stop_button.configure(state="normal" if self.recording else "disabled")
        if hasattr(self, "companion_button"):
            self.companion_button.configure(state="disabled" if active or self.companion_worker.pending else "normal")
        if hasattr(self, "onboarding_button"):
            self.onboarding_button.configure(state="disabled" if active else "normal")
        if hasattr(self, "audio_retention_button"):
            self.audio_retention_button.configure(state="disabled" if active else "normal")
        self.update_summary_button()
        self.sync_model_controls()
        if hasattr(self, "mode_box"):
            self.mode_box.configure(state="disabled" if active else "readonly")
            self.mark_button.configure(state="normal" if self.recording and self.session_kind == "class" else "disabled")
            self.gap_button.configure(state="disabled" if active else "normal")
        from .ui_shell import update_activity
        update_activity(self, self.recording, self.active, result=result)
        self.update_card_playback()

    def new_session(self, kind, *, import_path=None):
        # Keep the displayed class until the new session can actually be saved.
        self.stop_card_playback()
        try:
            topic, keywords = self.course_vocab
            _, profiles = get_course_profiles()
            glossary = profiles.get(topic, tuple((term, "") for term in keywords))
            delete_audio = kind != "class" and delete_audio_after_transcription()
            metadata = {"created": local_now().isoformat(), "kind": kind,
                "source": self.source_key(), "device": self.device.get(),
                "chunk_seconds": int(self.interval.get()), "pause_seconds": float(self.pause.get()),
                "model": self.model.get(), "language": "en",
                "delete_audio_after_transcription": delete_audio,
                "classroom_mode": MODES[self.mode.get()]}
            if kind == "class":
                retention_key = get_class_audio_retention()
                metadata["recording_in_progress"] = True
                metadata["audio_expiry_policy"] = new_class_audio_policy(
                    CLASS_AUDIO_RETENTION_OPTIONS[retention_key], require_confirmation=True)
            if topic or keywords:
                metadata["course_vocabulary"] = {"topic": topic, "keywords": keywords,
                    "glossary": [{"term": term, "translation": translation} for term, translation in glossary]}
            directory = new_session_directory()
            if import_path is not None:
                companion._atomic_text(directory / "source.txt", str(Path(import_path).resolve()))
            companion._atomic_text(directory / "session.json", json.dumps(metadata, ensure_ascii=False, indent=2))
            if kind == "class":
                lease = try_acquire_audio_lease(directory)
                if lease is None:
                    raise OSError("could not acquire class audio lease")
                self._audio_lease = lease
        except (OSError, ValueError):
            LOG.exception("Could not prepare classroom recording directory")
            messagebox.showerror("无法创建课堂记录",
                "请检查磁盘剩余空间，或在「录音保存」里选择可写的文件夹后重试。", parent=self.root)
            return None
        self.session_delete_audio = delete_audio
        self.session_course = self.course_vocab
        self.session_glossary = glossary
        self.audio_health.set("")
        self.directory = directory
        self.lines = []
        self.cards = []
        self.session_kind = kind
        self._summary_session_is_class = kind == "class"
        self._summary_session_is_import = kind == "import"
        self.translations = {}
        if hasattr(self,"companion_worker"):
            self.companion_worker.new_session(directory, None)
            self.update_companion_status()
        self._copied_cards = {}
        self._copied_text = ""
        self.session_warnings = []
        self.asr_halted_reason = ""
        self.asr_gap_summary = ""
        self.retention_status = ""
        self.recorder = None
        self.clock.set("00:00:00")
        self.set_text("正在等待第一段转写文字…")
        return directory

    def recognition_options(self, api_key, bailian_endpoint):
        topic, keywords = self.session_course
        options = {"api_key": api_key}
        if topic or keywords:
            options.update(course_topic=topic, course_keywords=keywords)
        if bailian_endpoint:
            options["bailian_endpoint"] = bailian_endpoint
        return options

    def confirm_contest_companion(self, *, importing=False):
        """Apply a durable, explicit choice; never transmit if saving consent fails."""
        consent = self.companion_config.get("contest_consent", "unset")
        if consent == "off":
            return False
        quota = contest_companion.cached_quota()
        if quota is not None and not quota[0]:
            return False
        if consent == "on":
            return True
        subject = "这份录音的英文转写" if importing else "本节课堂的英文转写"
        remaining = (f"当前确认的剩余额度：陪读 {quota[0]} 次 / 总结 {quota[1]} 次。"
                     if quota is not None else
                     f"每个安装标识一次性提供 {contest_companion.COMPANION_LIMIT} 次陪读和 "
                     f"{contest_companion.SUMMARY_LIMIT} 次手动总结额度，具体以服务端剩余为准。")
        prompt = (
            f"首次启用赛事免费陪读？\n\n开启后会将{subject}及时间戳分段发送给赛事 AI 服务，"
            "由 DeepSeek 生成中文翻译或讲解；赛事 AI 不接收原始音频。\n"
            + remaining + "\n\n后续正式上课和导入录音也会自动陪读，可在 AI 陪读设置关闭或切换。"
            "\n选择「否」保留该赛事模式但关闭自动陪读，仍可手动请求课堂总结。"
        )
        selected = messagebox.askyesno("赛事免费陪读", prompt, parent=self.root, default="no")
        config = dict(self.companion_config, contest_consent="on" if selected else "off")
        try:
            self.companion_config = companion.save_config(config)
        except (OSError, ValueError, TypeError, companion.CompanionError):
            # Fall back to transcription only. Do not treat a choice which
            # could not be saved as a durable authorization.
            messagebox.showwarning("未保存陪读选择", "暂无法保存赛事陪读设置，本次只转写英文，未发送文字给赛事 AI。",
                                   parent=self.root)
            return False
        return selected and self.companion_config.get("contest_consent") == "on"

    def start(self, test=False):
        if self.active or self.closing:
            return
        if not self.require_model():
            return
        index = self.device_box.current()
        if not self.devices or index < 0:
            messagebox.showinfo("没有可用麦克风", "请连接麦克风后，点击「刷新设备」。")
            return
        selected = self.devices[index]
        model = self.model.get()
        cloud = model in CLOUD_MODELS
        credentials = self.cloud_credentials()
        if credentials is None:
            return
        route = None
        if not test:
            try:
                if (self.companion_config.get("mode") != "contest"
                        or self.confirm_contest_companion()):
                    route = self.companion_route()
            except Exception as exc:
                reason = companion.safe_error(exc)
                if not messagebox.askyesno("AI 陪读未就绪", reason+"\n\n继续本节课，仅转写英文？",parent=self.root):
                    return
        directory = self.new_session("test" if test else "class")
        if directory is None:
            return
        self.companion_worker.new_session(directory, route)
        if self.companion_config.get("mode") == "contest" and not test:
            quota = contest_companion.cached_quota()
            status = ("实时额度已用完（转写继续）" if quota is not None and not quota[0] else
                      "本次仅转写（未发送）" if route is None else "已开启，等待转写文字")
        else:
            status = "本节仅转写英文" if route is None else "已绑定，等待新的转写文字"
        self.update_companion_status(status)
        self.jobs = queue.Queue()
        self.stop_event = threading.Event()
        self.capture_failed = threading.Event()
        self.recording = True
        self.test_deadline = time.monotonic() + 10 if test else None
        self.set_active(True)
        self.status.set("试录中：请说两句英文，中间停顿约一秒" if test else "正在录音，原始声音同步保存")
        self.progress_text.set(f"每 {self.interval.get()} 秒上传一段 · 英文转写" if cloud else
            "每 {} 秒转写一次 · 停顿约 {} 秒换行".format(self.interval.get(), self.pause.get()))
        self.recorder = Recorder(selected, directory, self.stop_event,
            self.jobs.put_nowait, lambda value: self.events.put(("level", value)),
            chunk_seconds=float(self.interval.get()), overlap_seconds=0.0 if cloud else LOCAL_CHUNK_OVERLAP_SECONDS,
            on_health=lambda value: self.events.put(("audio_health", value)))
        threading.Thread(target=transcription_worker, args=(self.jobs, self.events, directory,
            float(self.pause.get()), model, self.capture_failed,
            self.session_delete_audio, float(self.interval.get())), kwargs=self.recognition_options(*credentials),
            daemon=True, name="recognition").start()
        threading.Thread(target=self.record_worker, daemon=True, name="recording").start()

    def record_worker(self):
        try:
            self.recorder.run()
        except Exception as exc:
            self.capture_failed.set()
            LOG.exception("Recording failed")
            self.events.put(("warning", "录音已中断：{}。已录下的声音会尽量保留，请检查麦克风和系统权限。".format(exc)))
        finally:
            if getattr(self, "session_kind", None) == "class":
                try:
                    manifest = complete_class_audio(self.directory, self.recorder.owned_audio_paths,
                        self.recorder.total_frames / self.recorder.device.rate)
                    self.events.put(("retention", audio_retention_status(manifest)))
                except Exception:
                    LOG.exception("Could not schedule completed class audio expiry")
                    self.events.put(("warning", "未能记录录音的自动清理时间，录音已保留，请查看诊断日志。"))
            self.events.put(("capture_stopped", None))
            self.jobs.put(None)

    def finalize_class_retention(self):
        """Commit the deletion schedule only after recognition has finished."""
        try:
            if (self.capture_failed.is_set() or self.session_warnings or self.asr_halted_reason
                    or self.asr_gap_summary or not self.lines):
                manifest = hold_class_audio(self.directory)
            else:
                manifest = confirm_class_audio(self.directory)
            self.retention_status = audio_retention_status(manifest)
            finish_recording_session(self.directory)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            LOG.exception("Could not finish classroom audio retention decision")
            self.retention_status = "无法确认自动清理设置；本节原始录音已保留。"

    def schedule_audio_expiry(self):
        if self.closing:
            return
        if not self._expiry_sweep_busy:
            self._expiry_sweep_busy = True
            threading.Thread(target=self.run_audio_expiry, daemon=True, name="class-audio-expiry").start()
        self.root.after(30000, self.schedule_audio_expiry)

    def run_audio_expiry(self):
        removed = []
        try:
            for root in get_save_roots(get_save_root()):
                removed.extend(sweep_expired_audio(root))
        except Exception:
            LOG.exception("Class audio expiry sweep failed")
        finally:
            self.events.put(("expiry_sweep", removed))

    def stop(self):
        if self.recording:
            self.stop_event.set()
            self.stop_button.configure(state="disabled")
            self.status.set("正在结束录音，处理最后一段…")

    def import_file(self):
        if self.active or self.closing:
            return
        if not self.require_model():
            return
        path = filedialog.askopenfilename(title="选择课堂录音", filetypes=[("音频文件", "*.wav *.mp3 *.m4a *.flac *.ogg *.mp4"), ("所有文件", "*.*")])
        if not path:
            return
        model = self.model.get()
        credentials = self.cloud_credentials()
        if credentials is None:
            return
        route = None
        if self.companion_config.get("mode") == "contest" and self.confirm_contest_companion(importing=True):
            route = self.companion_route()
        directory = self.new_session("import", import_path=path)
        if directory is None:
            return
        if route is not None:
            self.companion_worker.new_session(directory, route)
            self.update_companion_status("已开启，等待转写文字")
        elif self.companion_config.get("mode") == "contest":
            quota = contest_companion.cached_quota()
            self.update_companion_status("实时额度已用完（转写继续）" if quota is not None and not quota[0]
                                         else "本次仅转写（未发送）")
        self.set_active(True)
        self.status.set("正在转写录音文件…")
        threading.Thread(target=import_audio, args=(path, directory, self.events,
            float(self.pause.get()), model, float(self.interval.get())), kwargs=self.recognition_options(*credentials),
            daemon=True, name="import").start()

    def set_text(self, value):
        self.card_view.set_message(value)
        self.update_copy_button()

    def update_card_marks(self):
        if hasattr(self, "card_view"):
            self.card_view.set_cards(self.cards, self._copied_cards)
            if hasattr(self.card_view,"set_translations"):
                self.card_view.set_translations(getattr(self,"translations",{}))
        self.update_card_playback()
        self.update_copy_button()

    def update_card_playback(self):
        view = getattr(self, "card_view", None)
        if view is None or not hasattr(view, "set_playback_state"):
            return
        directory = getattr(self, "directory", None)
        active = getattr(self, "active", False) or getattr(self, "closing", False)
        key = getattr(self, "_card_playback_key", None)
        state = getattr(self, "_card_playback_state", "idle")
        preparing = getattr(self, "_card_preview_running", False)
        if active or not directory:
            view.set_playback_state(state="busy" if active else "idle", available=False)
            return
        directory = Path(directory)
        expiry = class_audio_expiry(directory)
        if expiry and expiry["status"] == "deleted":
            view.set_playback_state(state="expired", available=False)
            return
        has_audio = (directory / "recording.wav").is_file()
        if not has_audio:
            try:
                imported = Path((directory / "source.txt").read_text(encoding="utf-8-sig").strip())
                has_audio = imported.is_absolute() and imported.is_file()
            except (OSError, ValueError, UnicodeError):
                pass
        if not has_audio:
            view.set_playback_state(state="unavailable", available=False)
            return
        view.set_playback_state(key=key, state=state, available=not (preparing and key is None))

    def stop_card_playback(self, *, refresh=True):
        """Invalidate an outstanding preview and stop only our active card sound."""
        self._card_playback_token = getattr(self, "_card_playback_token", 0) + 1
        timer = getattr(self, "_card_playback_timer", None)
        if timer is not None:
            try:
                self.root.after_cancel(timer)
            except tk.TclError:
                pass
        self._card_playback_timer = None
        if getattr(self, "_card_playback_state", "idle") == "playing":
            try:
                import winsound
                winsound.PlaySound(None, 0)
            except (OSError, RuntimeError):
                pass
        self._card_playback_key = None
        self._card_playback_state = "idle"
        if refresh:
            self.update_card_playback()

    def play_card_audio(self, key):
        """Use the visible card's exact session-relative time window, no ASR/API calls."""
        if getattr(self, "active", False) or getattr(self, "closing", False):
            return
        directory = getattr(self, "directory", None)
        card = next((item for item in self.cards if item.key == key), None)
        if directory is None or card is None:
            return
        if getattr(self, "_card_playback_key", None) == key:
            self.stop_card_playback()
            return
        if getattr(self, "_card_preview_running", False):
            return
        gap_window = getattr(self, "_gap_playback_window", None)
        if gap_window is not None and gap_window.winfo_exists():
            self.asr_status.set("请先关闭漏段试听窗口，再回听本段原音。")
            return
        self.stop_card_playback(refresh=False)
        token = self._card_playback_token
        directory = Path(directory)
        self._card_playback_key = key
        self._card_playback_state = "loading"
        self._card_preview_running = True
        self.update_card_playback()

        def prepare():
            try:
                from .gap_retry import preview_card_audio
                path = preview_card_audio(directory, card.start, card.end)
                with wave.open(str(path), "rb") as clip:
                    duration = clip.getnframes() / clip.getframerate()
                result = (path, duration, None)
            except Exception as error:
                detail = str(error) if isinstance(error, ValueError) else "无法读取或生成本段录音，请检查原始录音是否可用。"
                result = (None, 0, detail)
            self.events.put(("card_audio_ready", (token, directory, key, result)))

        threading.Thread(target=prepare, daemon=True, name="card-audio-preview").start()

    def finish_card_playback(self, value):
        token, directory, key, result = value
        self._card_preview_running = False
        if (token != getattr(self, "_card_playback_token", None)
                or self.directory != directory or getattr(self, "active", False)
                or getattr(self, "closing", False)):
            self.update_card_playback()
            return
        path, duration, error = result
        if error is None:
            try:
                import winsound
                winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                self._card_playback_state = "playing"
                self.update_card_playback()
                def finished():
                    if token == self._card_playback_token:
                        self._card_playback_timer = None
                        self.stop_card_playback()
                self._card_playback_timer = self.root.after(max(1, math.ceil(duration * 1000) + 100), finished)
                return
            except (OSError, RuntimeError, tk.TclError):
                error = "无法播放本段录音，请检查音频输出设备后重试。"
        self.stop_card_playback()
        self.asr_status.set("试听失败：" + error)

    def update_copy_button(self):
        if not hasattr(self, "copy_button"):
            return
        has_transcript = bool(self.cards or self.lines)
        if not has_transcript and self.directory:
            try:
                has_transcript = (self.directory / "transcript.txt").stat().st_size > 0
            except FileNotFoundError:
                pass
            except OSError:
                # Keep the existing copy action available to report a read failure.
                has_transcript = True
        self.copy_button.configure(state="normal" if has_transcript else "disabled")
        self.update_summary_button()

    def poll(self):
        for _ in range(150):
            try:
                event, value = self.events.get_nowait()
            except queue.Empty:
                break
            if event == "level":
                db = 20 * math.log10(max(value, 0.000001))
                self.level["value"] = max(0, min(100, (db + 60) / 60 * 100)) if value else 0
                self.level_text.set("收音电平 {:.0f} dB".format(db) if self.recording else "麦克风已关闭")
            elif event == "audio_health":
                self.audio_health.set(value)
            elif event == "asr_status":
                if not self.asr_halted_reason:
                    self.asr_status.set(value)
            elif event == "asr_halted":
                self.asr_halted_reason = value
                self.asr_status.set("转写已暂停：" + value + "；录音仍在进行，结束后可补转。"
                                    if self.recording else "转写已暂停：" + value)
                self.progress_text.set("转写已暂停 · 未处理录音会保留")
            elif event == "asr_gap":
                self.asr_gap_summary = value
                if self.asr_halted_reason:
                    self.progress_text.set("转写已暂停 · " + value)
            elif event == "warning":
                if not self.asr_halted_reason:
                    self.asr_status.set(value)
                self.session_warnings.append(value)
                if self.directory:
                    try:
                        # Retry diagnostics must not erase the original lecture warnings,
                        # especially when those warnings are the legacy gap index.
                        warning_file = "retry_warnings.txt" if getattr(self, "session_kind", None) == "retry" else "warnings.txt"
                        (self.directory / warning_file).write_text(
                            "\n\n".join(self.session_warnings), encoding="utf-8")
                    except OSError:
                        LOG.exception("Could not persist session warning")
                LOG.warning(value)
            elif event == "transcript":
                self.lines = value
                self.update_copy_button()
            elif event == "cards":
                self.cards = list(value)
                self.update_card_marks()
                worker = getattr(self,"companion_worker",None)
                if worker is not None and (self.session_kind == "class" or
                        (self.session_kind == "import" and getattr(getattr(worker, "route", None), "mode", None) == "contest")):
                    before = worker.pending
                    worker.offer(value)
                    if worker.pending > before:
                        self.update_companion_status("已加入陪读队列")
            elif event == "companion_status":
                directory, message = value
                if directory == self.directory:
                    self.update_companion_status(message)
            elif event == "companion_result":
                self.finish_companion_result(value)
                if (self.closing and not self.active and not self.companion_worker.pending
                        and not getattr(self, "_close_prompt_open", False)):
                    self.destroy_window()
                    return
            elif event == "card_audio_ready":
                self.finish_card_playback(value)
            elif event == "expiry_sweep":
                self._expiry_sweep_busy = False
                if self.directory and not self.active and self.directory.resolve() in value:
                    self.stop_card_playback()
                    self.retention_status = "原始录音已按该课堂保存期限自动清理；转写、标记及其他文件仍保留。"
                    self.status.set(self.retention_status)
                    if self.asr_gap_summary:
                        self.asr_status.set("还有未转写片段，但原录音已过期，无法试听或补转。")
                    if not self.lines:
                        self.set_text("本次没有生成文字；原始录音已过期清理。")
            elif event == "retention":
                self.retention_status = value
            elif event == "capture_stopped":
                self.recording = False
                self.test_deadline = None
                self.stop_button.configure(state="disabled")
                if hasattr(self, "mark_button"):
                    self.mark_button.configure(state="disabled")
                self.level["value"] = 0
                self.level_text.set("麦克风已关闭")
                from .ui_shell import update_activity
                update_activity(self, False, self.active)
            elif event == "retry_complete":
                self._retry_result = bool(value)
            elif event == "finished":
                lease = getattr(self, "_audio_lease", None)
                if lease is not None:
                    if self.session_kind == "class":
                        self.finalize_class_retention()
                    try:
                        lease.release()
                    except OSError:
                        LOG.exception("Could not release class audio lease")
                    self._audio_lease = None
                if self.directory:
                    try:
                        save_marks_report(self.directory, self.lines)
                    except (OSError, ValueError, TypeError, KeyError):
                        LOG.exception("Could not populate classroom marks")
                if getattr(self, "session_kind", None) == "retry":
                    self.asr_halted_reason = ""
                # Capture has stopped before the recognition sentinel is read.
                self.recording = False
                self.test_deadline = None
                result = "issue" if self.session_warnings or self.asr_gap_summary else "saved" if self.lines else "ready"
                self.set_active(False, result=result)
                self.progress_text.set(self.asr_gap_summary or "本次转写已结束")
                if self.asr_halted_reason:
                    self.status.set("本次转写未完成；" + (self.retention_status or "原始录音已保留"))
                    self.asr_status.set("转写已暂停：" + self.asr_halted_reason + "；请补转未处理录音")
                elif self.asr_gap_summary:
                    self.status.set("本次有未转写或待核对的片段；" + (self.retention_status or "原始录音已保留"))
                    self.asr_status.set(self.session_warnings[-1] if self.session_warnings else self.asr_gap_summary)
                elif self.session_warnings:
                    self.status.set("本次已结束，有异常提示；" + (self.retention_status or "请查看下方说明或诊断日志"))
                    self.asr_status.set(self.session_warnings[-1])
                else:
                    self.status.set(self.retention_status or ("本次已结束，文字已保存" if self.lines else "本次已结束，没有识别到英文"))
                    self.asr_status.set("保存位置：" + str(self.directory))
                if getattr(self, "session_kind", None) == "retry":
                    if getattr(self, "_retry_result", False):
                        self.status.set("选中片段已补转；原录音仍保留，可手动复制新增文字。")
                    else:
                        self.status.set("选中片段补转未完成；原录音和已有文字仍保留。")
                if not self.lines:
                    self.set_text("本次没有生成文字。\n\n如有声音：请检查收音电平、录音设备和诊断日志。\n如转写失败：可通过“导入录音”重新处理原始 recording.wav。")
                if self.closing and not getattr(self, "_close_prompt_open", False):
                    if not getattr(getattr(self,"companion_worker",None),"pending",0):
                        self.destroy_window()
                        return
                    self.status.set("英文已保存，正在等待陪读完成……")
        if self.recorder is not None and self.active:
            duration = self.recorder.total_frames / self.recorder.device.rate
            self.clock.set(format_clock(duration))
            if self.recording and not self.stop_event.is_set() and not self.asr_halted_reason:
                remaining = int(self.interval.get()) - duration % int(self.interval.get())
                detail = "约 {:.0f} 秒后转写下一段 · 待处理 {} 段".format(remaining, self.jobs.qsize())
                if self.asr_gap_summary:
                    detail += " · 已有未转写/待核对片段（录音保留）"
                self.progress_text.set(detail)
        if self.test_deadline and time.monotonic() >= self.test_deadline:
            self.stop()
            self.test_deadline = None
        if (getattr(self,"companion_config",{}).get("mode") in companion.WEB_MODES and
                not self.active and not getattr(getattr(self,"companion_worker",None),"pending",0)):
            now=time.monotonic()
            if now>=getattr(self,"_web_status_check",0):
                self._web_status_check=now+2
                if self.browser_target_status()!=getattr(self,"_browser_target_state",None):
                    self.update_companion_status()
        self.root.after(100, self.poll)

    def copy_translation(self,key):
        item=self.translations.get(key)
        card=next((card for card in self.cards if card.key==key),None)
        if not item or card is None or item.get("source")!=card.text:
            self.status.set("中文译文尚未就绪，或正在更新。")
            return
        payload=f"[{item.get('time','')}]\n{item['translation']}"
        try:
            if copy_text(self.root,payload) is False:
                raise RuntimeError("复制失败")
            self.status.set(f"已复制第 {key+1} 段中文译文")
        except Exception:
            show_text(self.root,"复制中文译文",payload,"可手动复制","translation.txt")

    def copy_card(self, key):
        card = next((card for card in self.cards if card.key == key), None)
        if card is None:
            self.status.set("这一段内容暂时不可用，请等转写更新后再试")
            return
        payload = card_copy_payload(card)
        try:
            if copy_text(self.root, payload) is False:
                raise RuntimeError("未能写入剪贴板")
            self._copied_cards[key] = card.text
            self.update_card_marks()
            self.status.set("已复制第 {} 段，可粘贴到其他应用；需要时可再次复制这段".format(key + 1))
            LOG.info("Transcript card copied: key=%d (%d characters)", key, len(card.text))
        except Exception as exc:
            LOG.exception("Transcript card copy failed")
            self.status.set("这段复制失败，可重试，或在弹出的窗口中手动复制")
            show_text(self.root, "复制这一段", payload, "自动复制失败：{}".format(exc), "transcript-part.txt")

    def copy_new_cards(self):
        pending = [(card, card_new_text(card, self._copied_cards)) for card in self.cards]
        pending = [(card, text) for card, text in pending if text]
        if not pending:
            self.status.set("没有新增文字，所有当前卡片都已复制")
            return
        payload = "\n\n".join(card_copy_payload(card, text) for card, text in pending)
        try:
            if copy_text(self.root, payload) is False:
                raise RuntimeError("未能写入剪贴板")
            for card, _text in pending:
                self._copied_cards[card.key] = card.text
            self._copied_text = "\n".join(line.text for line in self.lines)
            self.update_card_marks()
            self.status.set("已复制 {} 段新增内容，可粘贴到其他应用".format(len(pending)))
            LOG.info("Copied new content from %d transcript cards", len(pending))
        except Exception as exc:
            LOG.exception("Incremental card copy failed")
            self.status.set("复制失败，尚未标记为已复制，可以重试")
            show_text(self.root, "复制新增内容", payload, "自动复制失败：{}".format(exc), "transcript-new.txt")

    def copy(self):
        if getattr(self, "cards", []):
            self.copy_new_cards()
            return
        value = "\n".join(line.text for line in self.lines)
        if not value and self.directory:
            saved = self.directory / "transcript.txt"
            if saved.exists():
                try:
                    value = saved.read_text(encoding="utf-8-sig").strip()
                except OSError:
                    LOG.exception("Could not read saved transcript for copy")
        if not value:
            self.status.set("目前还没有转写文字，请等第一段识别完成后再复制")
            return
        previous = getattr(self, "_copied_text", "")
        prefix_changed = bool(previous and not value.startswith(previous))
        # Committed words are append-only, but pause-based lines can keep
        # growing across batches. A line/timestamp cursor would miss that tail.
        delta = value[len(previous):].lstrip() if value.startswith(previous) else value
        if not delta:
            self.status.set("没有新增文字，等下一段转写完成后再复制")
            return
        try:
            if copy_text(self.root, delta) is False:
                raise RuntimeError("未能写入剪贴板")
            self._copied_text = value
            self.status.set("内容有变动，本次已重新复制全文；之后继续只复制新增内容" if prefix_changed
                            else "已复制新增文字（{} 字符），可粘贴到其他应用".format(len(delta)))
            LOG.info("Incremental transcript copy submitted (%d new characters)", len(delta))
        except Exception as exc:
            LOG.exception("Incremental transcript copy failed")
            self.status.set("复制失败，已显示本次新增内容；可手动复制或重试")
            show_text(self.root, "复制新增内容", delta,
                "自动复制失败：{}。可手动全选复制（Ctrl+A、Ctrl+C），或另存为文本。".format(exc), "transcript.txt")

    def open_gap_dialog(self):
        if self.active or self.closing:
            return
        previous_review = getattr(self, "_gap_review_inflight", None)
        if previous_review is not None and previous_review.is_alive():
            # A discarded review may still be releasing the ASR model and
            # gap-operation lock. Don't block Tk while reopening its list.
            messagebox.showinfo("漏段试听与补转", "上一段重新识别正在结束，请稍后再打开，不会修改原文。")
            return
        if not self.directory:
            messagebox.showinfo("漏段试听与补转", "当前还没有打开课程。")
            return
        from .gap_retry import (apply_conflict_review, list_retryable_gaps,
                                prepare_conflict_review, preview_gap, retry_gap)
        directory = self.directory
        try:
            gaps = list_retryable_gaps(directory)
        except (OSError, ValueError, TypeError, KeyError):
            LOG.exception("Could not read retryable transcription gaps")
            messagebox.showwarning("漏段试听与补转", "无法读取这节课的漏段信息或录音。")
            return
        if not gaps:
            messagebox.showinfo("漏段试听与补转", "本节课没有记录到转写漏段。")
            return
        import winsound
        existing = getattr(self, "_gap_playback_window", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        self.stop_card_playback()
        w = tk.Toplevel(self.root)
        self._gap_playback_window = w
        w.title("漏段试听与局部补转")
        w.transient(self.root)
        w.configure(bg=BG)
        scale=display_scale(w)
        w.geometry(f"{min(round(760*scale),round(w.winfo_screenwidth()*.90))}x{min(round(500*scale),round(w.winfo_screenheight()*.84))}")
        w.minsize(min(round(540*scale),round(w.winfo_screenwidth()*.82)),
                  min(round(400*scale),round(w.winfo_screenheight()*.76)))
        f = ttk.Frame(w, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="漏段试听与补转",font=(FONT,15,"bold")).pack(anchor="w",pady=(0,5))
        ttk.Label(f, text="只试听或补转选中的录音片段；与原文衔接有冲突的片段，须核对确认后才会替换原文。",
                  wraplength=round(695*scale),justify="left").pack(anchor="w")
        list_frame=tk.Frame(f,bg=WHITE,highlightbackground=LINE,highlightthickness=1)
        list_frame.pack(fill="both",expand=True,pady=(12,8))
        list_frame.columnconfigure(0,weight=1);list_frame.rowconfigure(0,weight=1)
        lb = tk.Listbox(list_frame, exportselection=False, height=7,font=(FONT,11),
                        bg=WHITE,fg=INK,selectbackground=SOFT,selectforeground=INDIGO,
                        selectborderwidth=0,activestyle="none",borderwidth=0,highlightthickness=0)
        lb.grid(row=0,column=0,sticky="nsew",padx=6,pady=6)
        scrollbar=ttk.Scrollbar(list_frame,orient="vertical",command=lb.yview)
        scrollbar.grid(row=0,column=1,sticky="ns")
        lb.configure(yscrollcommand=scrollbar.set)
        for gap in gaps:
            action = ("可核对补转" if gap.get("reviewable") else "可补转" if gap["retryable"]
                      else "仅试听" if gap["previewable"] else "缺少录音")
            lb.insert("end", f"{format_clock(gap['start'])} — {format_clock(gap['end'])}    ·    {action}")
        lb.selection_set(0)
        detail_box=tk.Frame(f,bg=WHITE,padx=12,pady=10,highlightbackground=LINE,highlightthickness=1)
        detail_box.pack(fill="x",pady=(0,10))
        tk.Label(detail_box,text="选中片段说明",bg=WHITE,fg=INDIGO,font=(FONT,10,"bold"),anchor="w").pack(fill="x")
        gap_detail=tk.StringVar(master=w,value="")
        detail_label=tk.Label(detail_box,textvariable=gap_detail,bg=WHITE,fg=MUTED,
                              font=(FONT,10),anchor="w",justify="left",wraplength=round(670*scale))
        detail_label.pack(fill="x",pady=(5,0))
        detail_box.bind("<Configure>",lambda event:detail_label.configure(wraplength=max(160,event.width-24)))

        review_busy = False
        review_job = None
        closed = False

        def stop_playback():
            try:
                winsound.PlaySound(None, 0)
            except RuntimeError:
                pass

        def close():
            # Preparing a comparison never edits the transcript. Closing this
            # window simply discards its result, even if recognition is still
            # running on the selected interval in the background.
            nonlocal closed, review_job
            if closed:
                return
            closed = True
            if review_job is not None:
                w.after_cancel(review_job)
                review_job = None
            stop_playback()
            self._gap_playback_window = None
            self._close_gap_playback = None
            w.destroy()

        self._close_gap_playback = close

        def selected():
            indices = lb.curselection()
            return gaps[indices[0]] if indices else None

        def preview():
            gap = selected()
            if review_busy or not gap or not gap["previewable"]:
                return
            try:
                path = preview_gap(directory, gap)
                winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            except (OSError, ValueError, RuntimeError):
                messagebox.showwarning("试听失败", "无法生成或播放选中的录音片段。", parent=w)

        opts = ttk.Frame(f)
        opts.pack(fill="x")
        ttk.Label(opts, text="补转模型").pack(side="left")
        model_choice = tk.StringVar(value="原会话模型")
        model_box = ttk.Combobox(opts, width=24, textvariable=model_choice, state="readonly",
                                 values=["原会话模型"]+["本机 "+name for name in LOCAL_MODELS if local_model_ready(name)])
        model_box.pack(side="left", padx=5)
        review_status = tk.StringVar(master=w, value="")
        ttk.Label(f, textvariable=review_status, wraplength=690).pack(anchor="w", pady=(6, 0))

        def begin_retry(target, args, kwargs=None):
            close()
            self.session_kind = "retry"
            self.recording = False
            self.recorder = None
            self._retry_result = False
            self.asr_halted_reason = ""
            self.session_warnings = []
            self.set_active(True)
            self.status.set("正在局部补转选中片段…")
            threading.Thread(target=target, args=args, kwargs=kwargs or {},
                             daemon=True, name="gap-retry").start()

        def review_conflict(gap, model):
            nonlocal review_busy, review_job
            review_busy = True
            stop_playback()
            review_status.set("正在本机重新识别，请稍候。关闭窗口即可取消本次核对，不会修改原文。")
            selection_changed()
            result = queue.Queue(maxsize=1)

            def prepare():
                try:
                    result.put((prepare_conflict_review(directory, gap, model_name=model), None))
                except (OSError, ValueError, RuntimeError) as exc:
                    result.put((None, str(exc)))
                except Exception as exc:
                    LOG.warning("Conflict review preparation failed (%s)", type(exc).__name__)
                    result.put((None, "重新识别遇到问题，请查看诊断日志。"))

            def ready():
                nonlocal review_busy, review_job
                review_job = None
                if closed:
                    return
                try:
                    comparison, error = result.get_nowait()
                except queue.Empty:
                    review_job = w.after(100, ready)
                    return
                if self.active or self.closing or self.directory != directory:
                    close()
                    return
                if error is not None:
                    review_busy = False
                    review_status.set("未能生成补转结果，原文保持不变。")
                    selection_changed()
                    messagebox.showwarning("核对补转失败", error, parent=w)
                    return
                confirmed = messagebox.askyesno("核对补转结果",
                    f"时间：{format_clock(comparison.start)}–{format_clock(comparison.end)}\n\n"
                    f"原转写：\n{comparison.previous_text or '（此范围原来没有文字）'}\n\n"
                    f"重新识别：\n{comparison.candidate_text}\n\n"
                    "是否用重新识别的文字替换这一段？其他文字不变，旧稿会备份；"
                    "选「否」保留原文。", parent=w, default=messagebox.NO)
                if confirmed and not closed and not self.active and not self.closing and self.directory == directory:
                    begin_retry(apply_conflict_review, (comparison, self.events))
                elif not closed:
                    review_busy = False
                    review_status.set("未替换，原文保持不变。")
                    selection_changed()

            self._gap_review_inflight = threading.Thread(target=prepare, daemon=True, name="gap-review")
            self._gap_review_inflight.start()
            review_job = w.after(100, ready)

        def run_retry():
            gap = selected()
            if (not gap or not (gap["retryable"] or gap.get("reviewable")) or review_busy
                    or self.active or self.closing or self.directory != directory):
                return
            choice = model_choice.get()
            model = gap["model"] if choice == "原会话模型" else choice.split(" ")[-1]
            cloud = model in CLOUD_MODELS
            if model in LOCAL_MODELS and not local_model_ready(model):
                messagebox.showwarning("模型尚未下载", "请先在主界面下载该本机模型，或选择其他已下载模型。",parent=w)
                return
            if gap.get("reviewable"):
                if cloud:
                    messagebox.showwarning("核对补转", "核对与原文衔接有冲突的片段时，请选择本机模型。", parent=w)
                    return
                review_conflict(gap, model)
                return
            credentials = (None, "")
            if cloud:
                if not messagebox.askyesno("云端补转",
                    "确定只将选中的录音片段上传到这节课使用的云端识别服务吗？可能产生费用，也可取消后改选本机模型。",
                    parent=w):
                    return
                if model == BAILIAN_MODEL:
                    credentials = self.bailian_config()
                elif model == DOUBAO_MODEL:
                    key = self.doubao_key()
                    credentials = (key, "") if key else None
                else:
                    key = self.cloud_key()
                    credentials = (key, "") if key else None
                if not credentials:
                    return
            begin_retry(retry_gap, (directory, gap, self.events),
                        {"api_key": credentials[0], "bailian_endpoint": credentials[1],
                         "allow_upload": cloud, "model_name": model})

        controls = ttk.Frame(f)
        controls.pack(fill="x", pady=(10, 0))
        play = ttk.Button(controls, text="试听", command=preview)
        play.pack(side="left")
        stop = ttk.Button(controls, text="停止试听", command=stop_playback)
        stop.pack(side="left", padx=6)
        retry = ttk.Button(controls, text="补转选中片段", command=run_retry,style="Primary.TButton")
        retry.pack(side="left")
        ttk.Button(controls, text="关闭", command=close).pack(side="right")

        def selection_changed(_event=None):
            lb.configure(state="disabled" if review_busy else "normal")
            gap = selected()
            gap_detail.set(gap["detail"] if gap else "")
            model_box.configure(state="disabled" if review_busy else "readonly")
            stop.configure(state="disabled" if review_busy else "normal")
            play.configure(state="normal" if gap and gap["previewable"] and not review_busy else "disabled")
            retry.configure(text="核对补转选中片段" if gap and gap.get("reviewable") else "补转选中片段",
                            state="normal" if gap and (gap["retryable"] or gap.get("reviewable"))
                            and not review_busy else "disabled")

        lb.bind("<<ListboxSelect>>", selection_changed)
        w.protocol("WM_DELETE_WINDOW", close)
        selection_changed()
        w.grab_set()

    def mark_class(self):
        if not self.recording or self.session_kind != "class" or self.recorder is None:
            return
        try:
            seconds = self.recorder.total_frames / self.recorder.device.rate
            add_mark(self.directory, seconds, self.mark_kind.get())
            save_marks_report(self.directory, self.lines)
            self.status.set(f"已标记 {self.mark_kind.get()} · {format_clock(seconds)}（下课可查看课堂标记）")
        except (ValueError, OSError, TypeError, KeyError):
            LOG.exception("Could not save classroom mark")
            messagebox.showerror("标记失败", "请检查录音是否正常，以及保存目录是否可用。")

    def view_marks(self):
        if not self.directory:
            messagebox.showinfo("课堂标记", "当前还没有打开课程。")
            return
        try:
            report = save_marks_report(self.directory, self.lines)
            if not report:
                messagebox.showinfo("课堂标记", "这节课还没有课堂标记。")
                return
            show_text(self.root, "课堂标记", report,
                      "可直接复制整理，保存文件夹中已生成 class_marks.md。",
                      "课堂标记.txt")
        except (ValueError, OSError, TypeError, KeyError):
            LOG.exception("Could not read classroom marks")
            messagebox.showerror("课堂标记", "无法读取课堂标记。")

    def open_directory(self):
        target = self.directory or get_save_root()
        try:
            if self.directory is None:
                target.mkdir(parents=True, exist_ok=True)
        except OSError:
            messagebox.showerror("无法查看保存文件", "保存位置不可用，请在「录音保存」中更改保存位置。", parent=self.root)
            return
        show_files(self.root, target)

    def open_logs(self):
        show_logs(self.root, runtime_paths.runtime_root() / "logs" / "app.log")

    def close(self):
        if getattr(self, "_close_prompt_open", False) or getattr(self, "_destroying", False):
            return
        if self.active:
            self._close_prompt_open = True
            try:
                save_then_close = messagebox.askyesno("保存后关闭",
                    "正在录音或转写，是否先停止录音，等最后一段保存完成后再关闭？", parent=self.root)
            finally:
                self._close_prompt_open = False
            if not save_then_close:
                return
            self.closing = True
            # Tk runs poll() inside a modal dialog. The final result can arrive
            # before the user answers, leaving no later event to close us.
            if self.active:
                self.stop()
                self.status.set("正在保存，完成后会自动关闭窗口…")
            elif getattr(getattr(self, "companion_worker", None), "pending", 0):
                self.status.set("英文已保存，正在等待陪读完成……")
            else:
                self.destroy_window()
        elif getattr(getattr(self,"companion_worker",None),"pending",0):
            self._close_prompt_open = True
            try:
                wait = messagebox.askyesno("等待陪读",
                    "还有未完成的 AI 陪读内容。\n\n选「是」：等处理完后自动关闭。\n选「否」：立即退出，退出不会删除已保存的英文和录音。",
                    parent=self.root)
            finally:
                self._close_prompt_open = False
            if not wait:
                self.destroy_window(abandon_companion=True)
            elif not self.companion_worker.pending:
                self.destroy_window()
            else:
                self.closing = True
                self.status.set("正在等待 AI 陪读完成…")
        else:
            self.destroy_window()


def main():
    from .display import enable_system_dpi_awareness, set_taskbar_identity

    configure_logging()
    LOG.info("System DPI awareness active: %s", enable_system_dpi_awareness())
    LOG.info("Taskbar application identity active: %s", set_taskbar_identity())
    LOG.info("Lecside started")
    root = tk.Tk()
    try:
        backup = initialize_release_settings()
    except OSError:
        LOG.exception("Could not initialize user settings")
        root.withdraw()
        messagebox.showerror("无法打开用户设置", "请检查用户数据目录的访问权限和剩余空间，然后重新打开课畔。\n"
                             + str(runtime_paths.runtime_root()), parent=root)
        root.destroy()
        return
    if backup:
        root.withdraw()
        messagebox.showwarning("已恢复默认设置",
            "设置文件损坏，原件已备份到：\n" + str(backup)
            + "\n\n请重新选择英文识别模型、保存位置和陪读方式。自动陪读已关闭，录音清理已暂停。"
              "重新选择定时清理后，历史课堂也会按各自保存期限继续清理。", parent=root)
        root.deiconify()
    def report_error(kind, value, trace):
        LOG.error("UI callback failed", exc_info=(kind, value, trace))
        messagebox.showerror("操作未完成", "{}：{}\n\n日志文件：{}".format(
            kind.__name__, value, runtime_paths.runtime_root() / "logs" / "app.log"), parent=root)
    root.report_callback_exception = report_error
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

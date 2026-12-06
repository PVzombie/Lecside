"""First-use, offline API instructions for the commercial Windows edition."""
import json
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
import webbrowser

from . import storage
from .controls import BG, FONT, INDIGO, INK, LINE, MUTED, WHITE
from .dialog_layout import dialog_height, dialog_width, finish_dialog_body


DISMISSED_FIELD = "api_guide_dismissed"
COST_NOTICE = (
    "API（各平台提供的云端接口）可能需要收费。免费额度可能有上限、有效期和适用条件；"
    "使用前请核对计费规则及余额，避免产生意外费用。"
)
SECRET_NOTICE = "请勿把完整 API 密钥发给别人或贴到聊天中；只在本软件的密钥设置中填写。"


GUIDES = {
    "gpt-transcribe": {
        "title": "OpenAI 语音转写",
        "steps": (
            "注册或登录 OpenAI API 平台，按提示完成账号验证。",
            "检查 API 平台的账单与余额。ChatGPT 会员和 API 计费分开。",
            "进入 API 密钥页面，新建并妥善保存完整的 API 密钥。",
            "回到课畔，选择 gpt-transcribe，点击「云端密钥」，粘贴完整密钥并保存。接口地址由软件预设。",
            "点击「试录 10 秒」，确认能够获得英文转写。一次短测试也可能产生少量 API 费用。",
        ),
        "data_notice": "使用该云端模型时，录音片段会提交到 OpenAI 进行转写。",
        "links": (
            ("创建 API 密钥", "https://platform.openai.com/api-keys"),
            ("账单与余额", "https://platform.openai.com/settings/organization/billing/overview"),
            ("官方模型与计费说明", "https://developers.openai.com/api/docs/models/gpt-transcribe"),
        ),
    },
    "qwen-audio-3.1-asr-flash": {
        "title": "阿里云百炼语音转写",
        "steps": (
            "注册或登录阿里云，按提示完成实名认证并开通百炼（大模型服务平台）。选择华北2（北京）。",
            "进入百炼 API 密钥页面，创建适用于该业务空间的按量付费 API 密钥。不要使用仅适用于 Token Plan 或 Coding Plan 的密钥。",
            "记下完整密钥，并复制同一业务空间提供的接口地址（即 API Host，或控制台左侧 OpenAI 兼容格式的 Base URL）。",
            "回到课畔，选择 qwen-audio-3.1-asr-flash，点击「百炼设置」，填写北京接口地址和密钥并保存。",
            "查看该模型的免费额度、用完即停和计费设置，再点击「试录 10 秒」测试英文转写。",
        ),
        "data_notice": "使用该云端模型时，录音片段会提交到阿里云百炼进行转写。",
        "links": (
            ("北京百炼 API 密钥", "https://bailian.console.aliyun.com/cn-beijing/model/settings/api-key"),
            ("官方密钥与接口说明", "https://help.aliyun.com/zh/model-studio/get-api-key/"),
            ("官方模型及价格", "https://help.aliyun.com/zh/model-studio/model-pricing"),
        ),
    },
    "doubao-asr-2.0": {
        "title": "火山引擎豆包语音转写",
        "steps": (
            "注册或登录火山引擎，完成账号验证，并按官方控制台提示开通豆包语音服务。",
            "在语音服务项目中开通流式语音识别模型2.0（小时版，资源标识 volc.seedasr.sauc.duration），核对试用额度、计费方式和余额。",
            "在同一语音服务项目的 API 密钥页面创建并保存完整 API 密钥。豆包网页版账号、普通文本模型密钥并非这里需要的语音 API 密钥。",
            "回到课畔，选择 doubao-asr-2.0，点击「豆包密钥」，填写语音 API 密钥并保存。接口地址由软件预设。",
            "点击「试录 10 秒」，确认能够获得英文转写；测试可能产生少量 API 费用。",
        ),
        "data_notice": "使用该云端模型时，录音片段会提交到火山引擎进行转写。",
        "links": (
            ("豆包语音控制台密钥", "https://console.volcengine.com/speech/new/setting/apikeys?projectName=default"),
            ("官方服务开通教程", "https://docs.volcengine.com/docs/doubao-voice/quick-start-new-console?lang=zh"),
            ("官方计费说明", "https://docs.volcengine.com/docs/doubao-voice/billing-instructions?lang=zh"),
        ),
    },
    "api_translation": {
        "title": "内置 API 翻译（以 DeepSeek 为例）",
        "steps": (
            "注册或登录 DeepSeek 开放平台，查看 API 余额和计费规则。网页版聊天账号不能替代 API 密钥。",
            "在开放平台新建并保存完整的 API 密钥。",
            "回到课畔，打开「AI 陪读设置」，选择「内置 API 翻译」。点击「使用 DeepSeek Flash 推荐参数」（接口 https://api.deepseek.com，模型 deepseek-flash），再输入你的 API 密钥。",
            "若使用其他兼容 OpenAI 接口的文本翻译服务，请按其官方文档填写对应接口地址、模型名称和密钥，只使用你信任的服务。",
            "点击「测试翻译（可能少量计费）」，确认能正常翻译后再保存。此模式只翻译英文文本，不负责录音转写。",
        ),
        "data_notice": "此模式会将英文转写文本提交到你设置的 API 服务；翻译费用依该服务规则计费。",
        "links": (
            ("DeepSeek 开放平台", "https://platform.deepseek.com/"),
            ("DeepSeek 创建 API 密钥", "https://platform.deepseek.com/api_keys"),
            ("DeepSeek 官方 API 文档", "https://api-docs.deepseek.com/zh-cn/"),
        ),
    },
}


def has_guide(provider):
    return isinstance(provider, str) and provider in GUIDES


def _load_settings():
    try:
        data = json.loads(storage.SETTINGS.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _dismissed_providers(settings):
    values = settings.get(DISMISSED_FIELD, []) if isinstance(settings, dict) else []
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value for value in values if has_guide(value)))


def is_dismissed(provider):
    """A viewed or ignored guide is remembered independently for each API."""
    return has_guide(provider) and provider in _dismissed_providers(_load_settings())


def dismiss(provider):
    """Mark the guide handled without changing unrelated settings or secrets."""
    if not has_guide(provider):
        return False
    try:
        with storage.settings_transaction():
            return _dismiss_locked(provider)
    except OSError:
        return False


def _dismiss_locked(provider):
    settings = _load_settings()
    if settings is None:
        return False
    providers = _dismissed_providers(settings)
    if provider not in providers:
        providers.append(provider)
    if settings.get(DISMISSED_FIELD) == providers:
        return True
    settings[DISMISSED_FIELD] = providers
    storage._write_settings(settings)
    return True


class _GuideDialog(simpledialog.Dialog):
    def __init__(self, parent, guide):
        self.guide = guide
        super().__init__(parent, title="API 使用攻略")

    def body(self, master):
        self._dialog_body=master
        width=dialog_width(self,560)
        master.columnconfigure(0, weight=1)
        title=tk.Label(master,text=self.guide["title"],font=(FONT,16,"bold"),bg=WHITE,fg=INK,
                       padx=12,pady=10,anchor="w",justify="left",wraplength=width-24)
        title.grid(row=0,column=0,sticky="ew",padx=8,pady=(7,8))
        cost=tk.Label(master,text=COST_NOTICE,wraplength=width-24,justify="left",anchor="w",
                      font=(FONT,10),bg="#FFF5E7",fg="#875015",padx=12,pady=10)
        cost.grid(row=1,column=0,sticky="ew",padx=8,pady=(0,8))
        master.bind("<Configure>",lambda event:[label.configure(wraplength=max(140,event.width-42)) for label in (title,cost)])
        content = tk.Frame(master,bg=WHITE,width=width,height=dialog_height(self,280,.40),
                           highlightthickness=1,highlightbackground=LINE)
        content.grid(row=2, column=0, sticky="nsew", padx=8)
        content.grid_propagate(False)
        master.rowconfigure(2, weight=1)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        scroll = ttk.Scrollbar(content)
        article = tk.Text(content, wrap="word", width=1, height=1,
                          font=(FONT, 10), relief="flat", padx=13, pady=10,
                          background=WHITE, foreground=INK,
                          yscrollcommand=scroll.set, cursor="arrow")
        article.grid(row=0, column=0, sticky="nsew")
        scroll.configure(command=article.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        article.tag_configure("number",font=(FONT,11,"bold"),foreground=INDIGO)
        article.tag_configure("note",foreground=MUTED,spacing1=4)
        for i,step in enumerate(self.guide["steps"],1):
            article.insert("end",f"{i}. ","number")
            article.insert("end",step+"\n\n")
        article.insert("end",f"{self.guide['data_notice']}\n\n{SECRET_NOTICE}","note")
        article.configure(state="disabled")
        links = ttk.Frame(master)
        links.grid(row=3, column=0, sticky="ew", padx=8, pady=(9, 4))
        links.columnconfigure((0,1),weight=1,uniform="guide-links")
        ttk.Label(links,text="官方入口（点击后在浏览器打开）",foreground=MUTED,
                  font=(FONT,10,"bold")).grid(row=0,column=0,columnspan=2,sticky="w",pady=(0,5))
        for index,(label,url) in enumerate(self.guide["links"]):
            last=index==len(self.guide["links"])-1 and index%2==0
            ttk.Button(links,text=label,command=lambda target=url:self.open_link(target)).grid(
                row=1+index//2,column=index%2,columnspan=2 if last else 1,sticky="ew",pady=2,
                padx=0 if last else (0,4) if index%2==0 else (4,0))
        return article

    def buttonbox(self):
        finish_dialog_body(self,self._dialog_body)
        box = ttk.Frame(self, padding=(12,9))
        ttk.Button(box,text="关闭攻略",command=self.cancel,width=12,style="Primary.TButton").pack(side="right")
        box.pack(fill="x")
        self.bind("<Escape>", self.cancel)

    def open_link(self, url):
        # Only these static, official addresses can be opened, on an explicit click.
        if url not in {target for _, target in self.guide["links"]}:
            return
        try:
            opened = webbrowser.open_new_tab(url)
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            messagebox.showwarning("无法打开浏览器", f"可在浏览器中手动打开：\n{url}", parent=self)


def show_guide(parent, provider):
    """Show a local guide even if its first-use nudge has already been handled."""
    if not has_guide(provider):
        return False
    previous_grab = None
    try:
        previous_grab = parent.grab_current()
        _GuideDialog(parent, GUIDES[provider])
    except tk.TclError:
        return False
    finally:
        # A guide can open from AI companion settings (already a modal dialog).
        # Keep those settings modal after the child is closed.
        if previous_grab is not None:
            try:
                if previous_grab.winfo_exists():
                    previous_grab.grab_set()
            except tk.TclError:
                pass
    dismiss(provider)
    return True

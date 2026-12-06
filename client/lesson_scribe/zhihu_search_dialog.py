"""A lightweight, opt-in Zhihu lookup beside a classroom transcript card."""
import queue
import threading
import tkinter as tk
import webbrowser

from .controls import BG, FIELD, FONT, INDIGO, INK, LINE, MUTED, WHITE, RoundedButton
from .desktop import copy_text
from .dialog_layout import ScrollSurface
from .display import display_scale
from .zhihu_search import (SearchError, ZhihuSearchClient, normalize_query,
                           official_result_url, search_web_url)


# Quota and service availability errors have a distinct recovery path. A retry
# cannot restore a daily or cumulative allowance, so direct users to web search.
_FALLBACK_GUIDANCE = {
    "client_daily_quota": "今日应用内查证额度已用完，明日恢复，可使用下方网页搜索。",
    "daily_quota": "今日服务查证额度已达上限，可使用下方网页搜索。",
    "quota_exhausted": "应用内查证额度已用完，可使用下方网页搜索。",
    "service_expired": "赛事查证服务已结束，仍可使用下方网页搜索。",
    "service_disabled": "应用内查证当前不可用，仍可使用下方网页搜索。",
    "upstream_auth": "仍可使用下方网页搜索。",
    "identity_unavailable": "仍可使用下方网页搜索。",
}


class ZhihuSearchDialog(tk.Toplevel):
    def __init__(self, parent, initial_query="", *, client=None, open_browser=None, clipboard=None):
        super().__init__(parent)
        self.withdraw()
        self.title("知乎查证")
        self.configure(bg=BG)
        self.transient(parent)
        self._scale = display_scale(self)
        self.client = client if client is not None else ZhihuSearchClient()
        self.open_browser = open_browser if open_browser is not None else webbrowser.open
        self.clipboard = clipboard if clipboard is not None else copy_text
        self._closed = False
        self._poll_job = None
        self._pending = False
        self._outcome = queue.Queue()
        # A selection is local draft text only. The user can revise it before any network action.
        self.query = tk.StringVar(self, value=" ".join(initial_query.split()) if isinstance(initial_query, str) else "")
        self.status = tk.StringVar(self)

        width = min(self._px(660), round(self.winfo_screenwidth() * .9))
        height = min(self._px(520), round(self.winfo_screenheight() * .86))
        x = max(0, min(self.winfo_screenwidth() - width, parent.winfo_rootx() + (parent.winfo_width() - width) // 2))
        y = max(0, min(self.winfo_screenheight() - height, parent.winfo_rooty() + (parent.winfo_height() - height) // 2))
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(min(width, self._px(420)), min(height, self._px(320)))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        inset = self._px(22)

        header = tk.Frame(self, bg=WHITE, padx=inset, pady=self._px(15))
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text="知乎查证", fg=INK, bg=WHITE, font=(FONT, 17, "bold"), anchor="w").pack(fill="x")
        hint = tk.Label(header, text="在知乎社区查找课堂术语的相关解释与讨论。", fg=MUTED,
                        bg=WHITE, anchor="w", justify="left", font=(FONT, 10))
        hint.pack(fill="x", pady=(self._px(3), self._px(12)))
        bar = tk.Frame(header, bg=WHITE)
        bar.pack(fill="x")
        bar.columnconfigure(0, weight=1)
        field = tk.Frame(bar, bg=FIELD, highlightbackground=LINE, highlightcolor=INDIGO,
                         highlightthickness=1, padx=self._px(10), pady=self._px(6))
        field.grid(row=0, column=0, sticky="nsew", padx=(0, self._px(8)))
        self.entry = tk.Entry(field, textvariable=self.query, bg=FIELD, fg=INK,
                              font=(FONT, 11), relief="flat", borderwidth=0, highlightthickness=0)
        self.entry.pack(fill="x", expand=True)
        self.entry.bind("<FocusIn>", lambda _event: field.configure(highlightbackground=INDIGO))
        self.entry.bind("<FocusOut>", lambda _event: field.configure(highlightbackground=LINE))
        self.search_button = RoundedButton(bar, "查证", self.start_search, variant="primary", width=80, height=34,
                                            state="normal" if self.client.available else "disabled")
        self.search_button.grid(row=0, column=1, sticky="e")
        example = tk.Label(header, text="示例：LayerNorm 和 BatchNorm 有什么区别？",
                           fg=MUTED, bg=WHITE, anchor="w", justify="left", font=(FONT, 9))
        example.pack(fill="x", pady=(self._px(8), 0))
        privacy = tk.Label(header, text="仅提交上方确认的查询词与匿名体验标识，不上传课堂音频。", fg=MUTED,
                           bg=WHITE, anchor="w", justify="left", font=(FONT, 9))
        privacy.pack(fill="x", pady=(self._px(2), 0))
        def wrap_header(event):
            for label in (hint, example, privacy):
                label.configure(wraplength=max(150, event.width - 2 * inset))
        header.bind("<Configure>", wrap_header)

        main = tk.Frame(self, bg=BG, padx=inset, pady=self._px(12))
        main.grid(row=1, column=0, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)
        self.status_label = tk.Label(main, textvariable=self.status, bg=BG, fg=MUTED,
                                     anchor="w", justify="left", font=(FONT, 10))
        self.status_label.grid(row=0, column=0, sticky="ew", pady=(0, self._px(8)))
        main.bind("<Configure>", lambda event: self.status_label.configure(wraplength=max(150, event.width - 2 * inset)))
        self.surface = ScrollSurface(main, width=540, height=270, bg=BG, pad=6)
        self.surface.grid(row=1, column=0, sticky="nsew")

        footer = tk.Frame(self, bg=WHITE, padx=inset, pady=self._px(12))
        footer.grid(row=2, column=0, sticky="ew")
        if self.client.available:
            tk.Label(footer, text="应用内查证每日最多 20 次 · 网页搜索不占此额度", fg=MUTED, bg=WHITE,
                     anchor="w", font=(FONT, 9)).pack(fill="x", pady=(0, self._px(7)))
        footer_actions = tk.Frame(footer, bg=WHITE)
        footer_actions.pack(fill="x")
        self.web_button = RoundedButton(footer_actions, "网页搜索", self.web_search, variant="surface",
                                         width=100, height=34)
        self.web_button.pack(side="left")
        self.copy_button = RoundedButton(footer_actions, "复制问题", self.copy_query, variant="surface",
                                          width=100, height=34)
        self.copy_button.pack(side="left", padx=(self._px(7), 0))
        RoundedButton(footer_actions, "关闭", self.close, variant="quiet", width=76, height=34).pack(side="right")

        if self.client.available:
            self._show_message("已带入选中内容，可直接查证或补充中文问题。" if self.query.get()
                               else "输入要查证的术语或问题。", "搜索结果将在这里显示。")
        else:
            self._show_message(str(SearchError("service_disabled")), "仍可打开知乎网页搜索相关内容。")
            self._emphasize_web(True)
        self.entry.bind("<Return>", lambda _event: (self.start_search(), "break")[1])
        self.bind("<Escape>", lambda _event: self.close())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.deiconify()
        self.grab_set()
        self.entry.focus_set()
        if self.query.get():
            self.entry.icursor("end")

    def _px(self, value):
        return round(value * self._scale)

    def _clear_results(self):
        for child in self.surface.content.winfo_children():
            child.destroy()
        self.surface.reset()

    def _show_message(self, status, message):
        self.status.set(status)
        self._clear_results()
        label = tk.Label(self.surface.content, text=message, bg=BG, fg=MUTED, font=(FONT, 11),
                         anchor="w", justify="left", pady=self._px(15))
        self.surface.wrap(label)
        label.pack(fill="x")
        self.surface.reset()

    def _emphasize_web(self, active):
        variant = "secondary" if active else "surface"
        if self.web_button.variant != variant:
            self.web_button.variant = variant
            self.web_button.configure(state="normal")

    def _validated_query(self):
        try:
            return normalize_query(self.query.get())
        except SearchError as exc:
            self.status.set(str(exc))
            self.entry.focus_set()
            return None

    def start_search(self):
        if self._closed or self._pending:
            return
        if not self.client.available:
            self.status.set(str(SearchError("service_disabled")))
            return
        query = self._validated_query()
        if query is None:
            return
        self._pending = True
        self._emphasize_web(False)
        self.search_button.configure(text="查证中…", state="disabled")
        self.entry.configure(state="disabled")
        self._show_message("正在查询知乎内容…", "正在获取相关内容，请稍候。")
        client, outcome = self.client, self._outcome

        # No Tk objects are touched by the worker. A closed window simply stops polling.
        def request():
            try:
                outcome.put((client.search(query), None))
            except SearchError as exc:
                outcome.put((None, exc))
            except Exception:
                outcome.put((None, SearchError("upstream_unavailable")))

        threading.Thread(target=request, name="zhihu-search", daemon=True).start()
        self._poll_job = self.after(60, self._poll)

    def _poll(self):
        self._poll_job = None
        if self._closed:
            return
        try:
            results, error = self._outcome.get_nowait()
        except queue.Empty:
            self._poll_job = self.after(60, self._poll)
            return
        self._pending = False
        self.entry.configure(state="normal")
        self.search_button.configure(text="查证", state="normal")
        if error is not None:
            guidance = _FALLBACK_GUIDANCE.get(error.code)
            self._show_message(str(error), guidance or "可以重试，或使用下方的网页搜索。")
            self._emphasize_web(guidance is not None)
        elif not results:
            self._show_message("未找到直接匹配的知乎内容。", "试试缩短问题，或换一个中文关键词。")
        else:
            self._render_results(results)

    def _render_results(self, results):
        self.status.set(f"找到 {len(results)} 条相关内容 · 来源：知乎")
        self._clear_results()
        for result in results:
            item = tk.Frame(self.surface.content, bg=WHITE, highlightbackground=LINE, highlightthickness=1,
                            padx=self._px(12), pady=self._px(10))
            item.pack(fill="x", pady=(0, self._px(8)))
            title = tk.Label(item, text=result["title"], fg=INDIGO, bg=WHITE, anchor="w", justify="left",
                             font=(FONT, 11, "bold"), cursor="hand2", takefocus=True)
            self.surface.wrap(title, extra=self._px(28))
            title.pack(fill="x")
            url = result["url"]
            title.bind("<Button-1>", lambda _event, link=url: self.open_result(link))
            title.bind("<Return>", lambda _event, link=url: self.open_result(link))
            if result["author"]:
                author = tk.Label(item, text=result["author"], fg=MUTED, bg=WHITE, anchor="w", justify="left", font=(FONT, 9))
                self.surface.wrap(author, extra=self._px(28))
                author.pack(fill="x", pady=(self._px(4), 0))
            if result["summary"]:
                summary = tk.Label(item, text=result["summary"], fg=INK, bg=WHITE, anchor="w", justify="left", font=(FONT, 10))
                self.surface.wrap(summary, extra=self._px(28))
                summary.pack(fill="x", pady=(self._px(5), 0))
            RoundedButton(item, "查看原文", lambda link=url: self.open_result(link), variant="secondary", width=88,
                          height=27).pack(anchor="e", pady=(self._px(5), 0))
        self.surface.reset()

    def _open(self, url):
        try:
            if self.open_browser(url, new=2):
                return True
        except Exception:
            pass
        self.status.set("无法打开浏览器，可先复制问题再手动搜索。")
        return False

    def open_result(self, url):
        target = official_result_url(url)
        if target is None:
            self.status.set("此内容没有可用的知乎原文链接。")
            return
        self._open(target)

    def web_search(self):
        query = self._validated_query()
        if query is not None and self._open(search_web_url(query)):
            self.status.set("已打开知乎网页搜索。")

    def copy_query(self):
        query = self._validated_query()
        if query is not None:
            try:
                if self.clipboard(self, query):
                    self.status.set("已复制查询问题。")
                    return
            except Exception:
                pass
            self.status.set("复制失败，可选中输入框中的问题手动复制。")

    def close(self):
        if not self._closed:
            self.destroy()

    def _on_destroy(self, event):
        if event.widget is not self:
            return
        self._closed = True
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None


def open_zhihu_search(parent, initial_query=""):
    return ZhihuSearchDialog(parent, initial_query)

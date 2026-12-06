"""Scrollable classroom transcript cards with a subtle latest-card marker."""
import math
import tkinter as tk
from tkinter import font as tkfont, ttk

from .cards import card_is_copied, card_time_range
from .controls import BG as PAPER
from .controls import FONT, INDIGO, INK, LINE, MUTED, RoundedButton
from .controls import MINT as SAGE
from .controls import WHITE as SURFACE
from .display import display_scale
from .refresh_art import load_refresh_image


EMPTY_SURFACE = "#FAFBFE"
LATEST_BORDER = "#AAB6E9"


class ThinScrollbar(tk.Canvas):
    """Scrollbar with a six-pixel thumb and a wider pointer target."""

    def __init__(self, parent, command, scale):
        super().__init__(parent, width=round(10 * scale), bg=PAPER,
                         borderwidth=0, highlightthickness=0)
        self.command = command
        self.scale_factor = scale
        self.range = (0.0, 1.0)
        self.drag_offset = None
        self.hovered = False
        self.bind("<Configure>", lambda _event: self._draw())
        self.bind("<Enter>", lambda _event: self._hover(True))
        self.bind("<Leave>", lambda _event: self._hover(False))
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)

    def set(self, first, last):
        self.range = (float(first), float(last))
        self._draw()

    def _geometry(self):
        first, last = self.range
        visible = max(0.0, min(1.0, last - first))
        height = max(1, self.winfo_height())
        size = min(height, max(round(30 * self.scale_factor), height * visible))
        travel = height - size
        start = travel * first / (1 - visible) if visible < 1 else 0
        return start, size, travel, visible

    def _draw(self):
        self.delete("thumb")
        start, size, _, visible = self._geometry()
        if visible >= 1:
            return
        width = max(1, round(6 * self.scale_factor))
        radius = min(width / 2, size / 2)
        x = self.winfo_width() / 2
        color = "#9DA8BC" if self.hovered or self.drag_offset is not None else "#C8CFDC"
        self.create_line(x, start + radius, x, start + size - radius,
                         fill=color, width=width, capstyle="round", tags="thumb")

    def _hover(self, hovered):
        self.hovered = hovered
        self._draw()

    def _press(self, event):
        start, size, _, _ = self._geometry()
        within_thumb = start <= event.y <= start + size
        self.drag_offset = event.y - start if within_thumb else size / 2
        self._drag(event)

    def _drag(self, event):
        _, _, travel, visible = self._geometry()
        if self.drag_offset is None or travel <= 0:
            return
        ratio = min(1, max(0, (event.y - self.drag_offset) / travel))
        self.command("moveto", ratio * (1 - visible))

    def _release(self, _event):
        self.drag_offset = None
        self._draw()


class TranscriptCards(ttk.Frame):
    def __init__(self, parent, on_copy, on_copy_translation=None, on_play=None, on_search=None):
        super().__init__(parent)
        self.on_copy = on_copy
        self.on_copy_translation = on_copy_translation
        self.on_play = on_play
        self.on_search = on_search
        self._playback_key = None
        self._playback_state = "idle"
        self._playback_available = True
        self._display_scale = display_scale(parent)
        self.nodes = {}
        self.order = []
        self._jobs = set()
        self._scroll_target = None
        self._scroll_job = None
        self._follow_bottom = False
        self._showing_empty = True
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=PAPER, highlightthickness=0, height=self._px(170))
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ThinScrollbar(self, self._scroll_command, self._display_scale)
        self.canvas.configure(yscrollcommand=self._scrollbar_changed)
        self.inner = tk.Frame(self.canvas, bg=PAPER)
        self.inner_window = self.canvas.create_window((0, 0), anchor="nw", window=self.inner)
        self.inner.bind("<Configure>", self._content_changed)
        self.canvas.bind("<Configure>", self._resized)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.scrollbar.bind("<MouseWheel>", self._wheel)
        self.bind("<Destroy>", self._on_destroy, add="+")

        self.empty = tk.Frame(self.inner, bg=EMPTY_SURFACE, padx=self._px(22), pady=self._px(18),
                              highlightbackground=LINE, highlightthickness=1)
        self.empty.columnconfigure((0, 2), weight=1)
        self.empty.rowconfigure((0, 3), weight=1)
        self._empty_image = load_refresh_image(self.empty, "transcript-empty")
        self.empty_art = None
        if self._empty_image is not None:
            self.empty_art = tk.Label(self.empty, image=self._empty_image, bg=EMPTY_SURFACE,
                                      borderwidth=0, highlightthickness=0, padx=0, pady=0)
            self.empty_art.grid(row=1, column=1, pady=(0, self._px(14)))
            self.empty_art.bind("<MouseWheel>", self._wheel)
        empty_copy = tk.Frame(self.empty, bg=EMPTY_SURFACE)
        empty_copy.grid(row=2, column=1, sticky="ew")
        self.empty_title = tk.Label(empty_copy, text="还没有转写片段", bg=EMPTY_SURFACE,
                                    fg=INK, font=(FONT, 16, "bold"), anchor="center", justify="center")
        self.empty_title.pack(fill="x", pady=(0, self._px(6)))
        self.placeholder = tk.Label(empty_copy, bg=EMPTY_SURFACE, fg=MUTED, justify="center",
                                    font=(FONT, 11), wraplength=self._px(380), anchor="center")
        self.placeholder.pack(fill="x")
        for widget in (self.empty, empty_copy, self.empty_title, self.placeholder):
            widget.bind("<MouseWheel>", self._wheel)
        self.set_message("开始上课或导入录音后，英文转写会按时间分段显示。")

    def _px(self, value):
        return round(value * self._display_scale)

    def _later(self, callback, delay=None):
        def invoke():
            self._jobs.discard(token)
            try:
                if self.winfo_exists():
                    callback()
            except tk.TclError:
                pass
        token = self.after_idle(invoke) if delay is None else self.after(delay, invoke)
        self._jobs.add(token)
        return token

    def _cancel(self, token):
        if token is not None:
            self._jobs.discard(token)
            try:
                self.after_cancel(token)
            except tk.TclError:
                pass

    def _on_destroy(self, event):
        if event.widget is self:
            for token in tuple(self._jobs):
                self._cancel(token)
            self._scroll_job = None

    def _content_changed(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self._follow_bottom:
            self.canvas.yview_moveto(1.0)

    def _resized(self, event):
        self.canvas.itemconfigure(self.inner_window, width=max(1, event.width))
        if not self._showing_empty:
            return
        self._resize_empty(event.width, event.height)

    def _resize_empty(self, width, height):
        copy_width = width - self._px(52)
        if self.empty_art is not None:
            if copy_width >= self._empty_image.width() and height >= self._px(175):
                self.empty_art.grid()
            else:
                self.empty_art.grid_remove()
        wrap_width = max(self._px(100), min(self._px(440), copy_width))
        self.empty_title.configure(wraplength=wrap_width)
        self.placeholder.configure(wraplength=wrap_width)
        min_height = self.empty.winfo_reqheight()
        self.canvas.itemconfigure(self.inner_window, height=max(height, min_height))

    def _scrollbar_changed(self, first, last):
        self.scrollbar.set(first, last)
        # Reserve a thin gutter only when the reading pane actually overflows.
        if float(last) - float(first) < 0.99999:
            self.scrollbar.grid(row=0, column=1, sticky="ns")
        else:
            self.scrollbar.grid_remove()

    def _wheel(self, event):
        bounds = self.canvas.bbox("all")
        if not bounds or not event.delta:
            return "break"
        self._follow_bottom = False
        height = max(1, bounds[3] - bounds[1])
        current = self.canvas.yview()[0] * height
        distance = -event.delta / 120 * self._px(70)
        limit = max(0, height - self.canvas.winfo_height())
        self._scroll_target = max(0, min(limit, (self._scroll_target if self._scroll_job else current) + distance))
        if self._scroll_job is None:
            self._scroll_job = self._later(self._smooth_scroll, 0)
        return "break"

    def _scroll_command(self, *args):
        self._follow_bottom = False
        self._cancel(self._scroll_job)
        self._scroll_job = self._scroll_target = None
        self.canvas.yview(*args)

    def _smooth_scroll(self):
        self._scroll_job = None
        bounds = self.canvas.bbox("all")
        if not bounds or self._scroll_target is None:
            return
        height = max(1, bounds[3] - bounds[1])
        current = self.canvas.yview()[0] * height
        gap = self._scroll_target - current
        target = self._scroll_target if abs(gap) < 1 else current + gap * 0.35
        self.canvas.yview_moveto(target / height)
        if abs(gap) >= 1:
            self._scroll_job = self._later(self._smooth_scroll, 16)
        else:
            self._scroll_target = None

    def set_message(self, message):
        self._cancel(self._scroll_job)
        self._scroll_job = self._scroll_target = None
        self._follow_bottom = False
        for node in self.nodes.values():
            node["frame"].destroy()
        self.nodes.clear()
        self.order.clear()
        self._playback_key = None
        self._playback_state = "idle"
        self._showing_empty = True
        self.placeholder.configure(text=message)
        self.empty.pack(fill="both", expand=True)
        self._resize_empty(self.canvas.winfo_width(), self.canvas.winfo_height())
        self.canvas.yview_moveto(0)

    def set_playback_state(self, key=None, state="idle", available=True):
        """Refresh all per-card playback actions, including newly added cards."""
        self._playback_state = state if state in ("loading", "playing", "expired", "unavailable", "busy") else "idle"
        self._playback_key = key if self._playback_state in ("loading", "playing") else None
        self._playback_available = bool(available) and self._playback_state not in ("expired", "unavailable", "busy")
        for card_key, node in self.nodes.items():
            self._apply_playback_state(card_key, node)

    def _apply_playback_state(self, key, node):
        play_button = node["play_button"]
        if play_button is None:
            return
        label = "试听原音"
        if self._playback_state == "expired":
            label = "原音已清理"
        elif self._playback_state == "unavailable":
            label = "原音不可用"
        elif self._playback_state == "busy":
            label = "结束后可听"
        elif key == self._playback_key:
            if self._playback_state == "loading":
                label = "取消试听"
            elif self._playback_state == "playing":
                label = "停止试听"
        enabled = self._playback_available and (self._playback_state != "loading" or key == self._playback_key)
        state = "normal" if enabled else "disabled"
        variant = "secondary" if key == self._playback_key and self._playback_state == "playing" else "surface"
        if play_button.cget("text") != label or play_button.cget("state") != state or play_button.variant != variant:
            play_button.variant = variant
            play_button.configure(text=label, state=state)

    def _search_selection(self, body):
        if self.on_search is None:
            return
        # Only an explicit selection becomes the editable query draft.
        # The whole card is never selected or submitted implicitly.
        try:
            selection = body.get("sel.first", "sel.last") if body.tag_ranges("sel") else ""
        except tk.TclError:
            selection = ""
        self.on_search(selection)

    def _create_node(self, card):
        frame = tk.Frame(self.inner, bg=PAPER, borderwidth=0)
        frame.columnconfigure(0, weight=1)
        surface=tk.Canvas(frame,bg=PAPER,highlightthickness=0,borderwidth=0)
        surface.place(x=0,y=0,relwidth=1,relheight=1)
        content = tk.Frame(frame, bg=SURFACE, padx=self._px(8), pady=self._px(6))
        content.grid(row=0, column=0, sticky="ew", padx=self._px(9), pady=self._px(8))
        header = tk.Frame(content, bg=SURFACE)
        header.pack(fill="x", pady=(0, self._px(10)))
        header.columnconfigure(0, weight=1)
        heading = tk.Frame(header, bg=SURFACE)
        heading.grid(row=0, column=0, sticky="w")
        index = tk.Label(heading, text="第 {} 段".format(card.key + 1), bg="#F1F3F9",
                         fg=MUTED, font=(FONT, 10, "bold"), anchor="w",
                         padx=self._px(8), pady=self._px(5))
        index.pack(side="left", padx=(0, self._px(10)))
        stamp = tk.Label(heading, bg=SURFACE, fg=MUTED, font=("Consolas", 10),
                         anchor="w", padx=0, pady=0)
        stamp.pack(side="left")
        # Keep the original actions in the same order; the new lookup is last.
        # Group the actions so a narrow card can wrap them without clipping timestamps.
        actions = tk.Frame(header, bg=SURFACE)
        actions.grid(row=0, column=2, sticky="e")
        play_button = None
        if self.on_play is not None:
            play_button = RoundedButton(actions, "试听原音",
                command=lambda key=card.key: self.on_play(key),
                variant="surface", width=90, height=32)
            play_button.pack(side="left", padx=(0, self._px(6)))
        button = RoundedButton(actions, "复制这段", command=lambda key=card.key: self.on_copy(key),
                               variant="surface", width=90, height=32)
        button.pack(side="left")
        badge = tk.Label(header, bg=SURFACE, fg=MUTED, padx=self._px(8), pady=self._px(4),
                         font=(FONT, 9))
        badge.grid(row=0, column=1, sticky="e", padx=(self._px(8), self._px(10)))
        separator=tk.Frame(content,bg=LINE,height=1)
        separator.pack(fill="x",pady=(0,self._px(10)))
        body = tk.Text(content, bg=SURFACE, fg=INK, relief="flat", borderwidth=0,
            highlightthickness=1, highlightbackground=SURFACE, highlightcolor=INDIGO,
            wrap="word", font=("Segoe UI", 12), height=1, padx=0, pady=self._px(1),
            spacing2=self._px(4), spacing3=self._px(6), selectbackground="#EEF0FF", selectforeground=INK,
            state="disabled", cursor="xterm", takefocus=True, exportselection=False)
        body.pack(fill="x", expand=True)
        search_button = None
        if self.on_search is not None:
            search_button = RoundedButton(actions, "知乎查证", command=lambda: self._search_selection(body),
                                          variant="secondary", width=90, height=32)
            search_button.pack(side="left", padx=(self._px(6), 0))
        def layout_header(_event=None):
            width = header.winfo_width()
            required = heading.winfo_reqwidth() + badge.winfo_reqwidth() + actions.winfo_reqwidth() + self._px(24)
            stacked = width > 5 and width < required
            current = int(actions.grid_info().get("row", 0))
            if stacked and current == 0:
                actions.grid(row=1, column=0, columnspan=3, sticky="e", pady=(self._px(6), 0))
            elif not stacked and current != 0:
                actions.grid(row=0, column=2, columnspan=1, sticky="e", pady=0)
        header.bind("<Configure>", layout_header)
        heading.bind("<Configure>", layout_header)
        badge.bind("<Configure>", layout_header)
        translation_box=tk.Frame(content,bg="#F0F5FD",padx=self._px(13),pady=self._px(10))
        translation_head=tk.Frame(translation_box,bg="#F0F5FD")
        translation_head.pack(fill="x")
        translation_title=tk.Label(translation_head,text="中文译文",bg="#F0F5FD",fg=INDIGO,font=(FONT,9,"bold"))
        translation_title.pack(side="left")
        translation_copy=None
        if self.on_copy_translation is not None:
            translation_copy=RoundedButton(translation_head,"复制译文",command=lambda key=card.key:self.on_copy_translation(key),
                          variant="surface",width=88,height=26)
            translation_copy.pack(side="right")
        translation = tk.Label(translation_box,bg="#F0F5FD",fg=INK,font=(FONT,11),
                               anchor="w",justify="left",pady=self._px(4))
        translation.pack(fill="x")
        translation_box.bind("<Configure>",lambda event:translation.configure(wraplength=max(80,event.width-self._px(36))))
        for widget in (translation_box,translation_head,translation):
            widget.bind("<MouseWheel>",self._wheel)
        body_font = tkfont.Font(font=body.cget("font"))
        node = {"frame": frame, "surface": surface, "content": content, "header": header,
                "heading": heading, "index": index, "stamp": stamp, "body": body,
                "badge": badge, "button": button, "translation": translation, "translation_box":translation_box,
                "translation_title":translation_title, "translation_copy":translation_copy,
                "play_button": play_button, "search_button": search_button, "actions": actions,
                "text": None, "latest": None}
        self._apply_playback_state(card.key, node)
        def paint(_event=None):
            width,height=frame.winfo_width(),frame.winfo_height()
            if width<=4 or height<=4:
                return
            surface.delete("all")
            x1,y1,x2,y2=1,1,width-1,height-1
            r=min(self._px(10),max(2,min(width,height)//4))
            border=LATEST_BORDER if node["latest"] else LINE
            surface.create_polygon(x1+r,y1, x2-r,y1, x2,y1,x2,y1+r,
                x2,y2-r,x2,y2,x2-r,y2,x1+r,y2,x1,y2,x1,y2-r,x1,y1+r,x1,y1,
                smooth=True,splinesteps=16,fill=SURFACE,outline=border,width=max(1,self._px(1)))
            if node["latest"]:
                surface.create_line(self._px(3),r+2,self._px(3),height-r-2,
                                    fill=INDIGO,width=max(2,self._px(3)),capstyle="round")
        frame.bind("<Configure>",paint)
        node["paint"]=paint

        def fit(_event=None):
            if not body.winfo_exists() or body.winfo_width() <= 5:
                return
            row_height = max(1, body_font.metrics("linespace") + self._px(6))
            # Tk's count -update recalculates wrapping at the current width.
            pixels = body.tk.call(body._w, "count", "-update", "-ypixels", "1.0", "end")
            height = max(1, math.ceil(int(pixels or 0) / row_height))
            if int(body.cget("height")) != height:
                body.configure(height=height)
        node["fit"] = fit
        body.bind("<Configure>", fit)
        for widget in (frame, surface, content, header, heading, index, stamp, badge, body, button, actions):
            widget.bind("<MouseWheel>", self._wheel)
        if play_button is not None:
            play_button.bind("<MouseWheel>", self._wheel)
        if search_button is not None:
            search_button.bind("<MouseWheel>", self._wheel)
        return node

    def _style_card(self, node, latest):
        if node["latest"] == latest:
            return
        node["latest"] = latest
        node["index"].configure(fg=INDIGO if latest else MUTED, bg="#EEF0FF" if latest else "#F1F3F9")
        node["stamp"].configure(fg=INDIGO if latest else MUTED)
        node["paint"]()

    def set_translations(self, records):
        for key,node in self.nodes.items():
            translation=node["translation"]
            record=records.get(key)
            if record and record.get("source")==node["text"] and record.get("translation"):
                translation.configure(text=record["translation"])
                is_contest=record.get("mode")=="contest"
                title=node.get("translation_title")
                if title is not None:
                    title.configure(text="AI 陪读 · DeepSeek" if is_contest else "中文译文")
                button=node.get("translation_copy")
                if button is not None:
                    button.configure(text="复制陪读" if is_contest else "复制译文")
                node["translation_box"].pack(fill="x",pady=(self._px(9),0))
            else:
                node["translation_box"].pack_forget()

    def set_cards(self, cards, copied):
        cards = list(cards)
        if not cards:
            self.set_message("还没有转写文字。\n第一段识别完成后，会出现在这里。")
            return
        self._follow_bottom = self.canvas.yview()[1] >= 0.97
        self.empty.pack_forget()
        if self._showing_empty:
            self._showing_empty = False
            self.canvas.itemconfigure(self.inner_window, height=0)
        keys = [card.key for card in cards]
        latest_key = keys[-1]
        for key in list(self.nodes):
            if key not in keys:
                self.nodes.pop(key)["frame"].destroy()
        for card in cards:
            if card.key not in self.nodes:
                self.nodes[card.key] = self._create_node(card)
            node = self.nodes[card.key]
            latest = card.key == latest_key
            self._style_card(node, latest)
            node["stamp"].configure(text=card_time_range(card))
            if node["text"] != card.text:
                body = node["body"]
                body.configure(state="normal")
                body.delete("1.0", "end")
                body.insert("1.0", card.text)
                body.configure(state="disabled")
                node["text"] = card.text
                self._later(node["fit"])
            done = card_is_copied(card, copied)
            updated = bool(copied.get(card.key)) and not done
            label = "已复制" if done else ("有新增" if updated else "未复制")
            fg, bg = ((SAGE, "#E8F4EE") if done else
                      ("#92601D", "#FBF0DA") if updated else (MUTED, SURFACE))
            node["badge"].configure(text=label, fg=fg, bg=bg)
        if self.order != keys:
            for card in cards:
                frame = self.nodes[card.key]["frame"]
                frame.pack_forget()
                frame.pack(fill="x", pady=(self._px(2), self._px(10)), padx=(0, self._px(3)))
            self.order = keys
        if self._follow_bottom:
            self._cancel(self._scroll_job)
            self._scroll_job = self._scroll_target = None
            self._later(self._content_changed)

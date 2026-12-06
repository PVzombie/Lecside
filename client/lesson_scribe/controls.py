"""Shared styles and interactive controls for the classroom window."""
import math
import time
import tkinter as tk

from .display import display_scale

BG = "#F4F6FB"
WHITE = "#FFFFFF"
INK = "#141B2D"
MUTED = "#475569"
INDIGO = "#313BB8"
MINT = "#047857"
LINE = "#E2E8F2"
SOFT = "#EEF0FF"
DANGER = "#D92D46"
FONT = "Microsoft YaHei UI"
CONTROL_HEIGHT = 34
CONTROL_RADIUS = 7
FOCUS = "#6974D4"
FIELD = "#F7F9FC"
FIELD_HOVER = "#EEF0F7"
DISABLED = "#EDF1F7"


def _pill(image, box, radius, color):
    left, top, right, bottom = box
    for y in range(top, bottom):
        edge = max(top + radius - y - 0.5, y - bottom + radius + 0.5, 0)
        inset = round(radius - math.sqrt(max(0, radius ** 2 - edge ** 2)))
        image.put(color, to=(left + inset, y, right - inset, y + 1))


def _down_chevron(root, height, scale, color):
    half_width = round(4 * scale)
    left = round(3 * scale)
    width = left + half_width * 2 + 1 + round(11 * scale)
    image = tk.PhotoImage(master=root, width=width, height=height)
    top = (height - half_width) // 2
    stroke = max(1, round(1.3 * scale))
    for x in range(half_width * 2 + 1):
        y = top + min(x, half_width * 2 - x)
        image.put(color, to=(left + x, y, left + x + 1, y + stroke))
    return image


def style_selection_controls(root, style):
    scale = display_scale(root)
    height = round(CONTROL_HEIGHT * scale)
    radius = round(CONTROL_RADIUS * scale)
    border = max(1, round(scale))
    field_images = []
    for fill, outline in ((FIELD, "#CBD5E1"), (FIELD_HOVER, "#A8B5CC"), (FIELD, FOCUS), (DISABLED, LINE)):
        image = tk.PhotoImage(master=root, width=height, height=height)
        _pill(image, (0, 0, height, height), radius, outline)
        _pill(image, (border, border, height - border, height - border), radius - border, fill)
        field_images.append(image)

    default, hover, focus, disabled = field_images
    style.element_create("Lesson.field", "image", default, ("disabled", disabled),
                         ("focus", focus), ("active", hover), border=radius, padding=0, sticky="nsew")
    arrow = _down_chevron(root, height, scale, MUTED)
    arrow_disabled = _down_chevron(root, height, scale, "#7D899F")
    style.element_create("Lesson.downarrow", "image", arrow, ("disabled", arrow_disabled))
    style.layout("Lesson.TCombobox", [("Lesson.field", {"sticky": "nsew", "children": [
        ("Lesson.downarrow", {"side": "right", "sticky": "e"}),
        ("Combobox.padding", {"sticky": "nsew", "children": [("Combobox.textarea", {"sticky": "nsew"})]})
    ]})])
    style.configure("Lesson.TCombobox", font=(FONT, 9), padding=(round(10 * scale), 1, round(7 * scale), 1),
                    background=FIELD, bordercolor=FIELD, lightcolor=FIELD, darkcolor=FIELD,
                    gripcount=0, foreground=INK)
    style.map("Lesson.TCombobox", foreground=[("disabled", "#827D94")],
              selectbackground=[("readonly", SOFT)],
              selectforeground=[("readonly", INK)],
              **{option: [("disabled", DISABLED), ("active", "!focus", FIELD_HOVER)]
                 for option in ("background", "bordercolor", "lightcolor", "darkcolor")})
    # Every dialog uses the same rounded form controls, including widgets
    # created with the standard ttk style instead of the main shell alias.
    style.layout("TCombobox", style.layout("Lesson.TCombobox"))
    style.configure("TCombobox", **style.configure("Lesson.TCombobox"))
    style.map("TCombobox", **style.map("Lesson.TCombobox"))
    style.layout("TEntry", [("Lesson.field", {"sticky": "nsew", "children": [
        ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})
    ]})])
    style.configure("TEntry", font=(FONT, 10),
                    padding=(round(12*scale), 2, round(12*scale), 2),
                    fieldbackground=FIELD, background=FIELD, borderwidth=0, relief="flat",
                    foreground=INK, selectbackground=SOFT, selectforeground=INK)
    style.map("TEntry", foreground=[("disabled", "#8190A7")],
              fieldbackground=[("disabled", DISABLED), ("readonly", FIELD)])
    attention=tk.PhotoImage(master=root,width=height,height=height)
    _pill(attention,(0,0,height,height),radius,"#C68A20")
    _pill(attention,(border,border,height-border,height-border),radius-border,"#FFF9ED")
    style.element_create("Lesson.attentionfield","image",attention,("disabled",disabled),
                         ("focus",focus),border=radius,padding=0,sticky="nsew")
    style.layout("Attention.TCombobox",[("Lesson.attentionfield",{"sticky":"nsew","children":[
        ("Lesson.downarrow",{"side":"right","sticky":"e"}),
        ("Combobox.padding",{"sticky":"nsew","children":[("Combobox.textarea",{"sticky":"nsew"})]})
    ]})])
    style.configure("Attention.TCombobox",**style.configure("Lesson.TCombobox"))
    style.map("Attention.TCombobox",**style.map("Lesson.TCombobox"))
    for option, value in {
        "font": (FONT, 10), "background": FIELD, "foreground": INK,
        "selectBackground": SOFT, "selectForeground": INDIGO,
        # Tk draws a dark beveled edge around the selection when this is nonzero.
        "selectBorderWidth": 0, "borderWidth": 0, "highlightThickness": 0,
        "activestyle": "none",
    }.items():
        root.option_add(f"*TCombobox*Listbox.{option}", value)
    style.configure("ComboboxPopdownFrame", borderwidth=1, relief="solid", bordercolor=LINE)

    root._selection_images = field_images + [arrow, arrow_disabled, attention]


def style_dialog_buttons(root, style):
    """Native keyboard-operable ttk buttons with consistent rounded surfaces."""
    scale = display_scale(root)
    side = round(36 * scale)
    radius = round(7 * scale)
    stroke = max(1, round(scale))
    images = []

    def paint(fill, outline=None):
        image = tk.PhotoImage(master=root, width=side, height=side)
        if outline:
            _pill(image, (0, 0, side, side), radius, outline)
            _pill(image, (stroke, stroke, side-stroke, side-stroke), radius-stroke, fill)
        else:
            _pill(image, (0, 0, side, side), radius, fill)
        images.append(image)
        return image

    variants = (
        ("TButton", WHITE, FIELD_HOVER, "#E3E7F2", INK, LINE),
        ("Primary.TButton", INDIGO, "#27309C", "#202779", WHITE, None),
        ("Quiet.TButton", WHITE, "#F0F3FA", "#E5E9F4", MUTED, None),
        ("Danger.TButton", DANGER, "#B12B3A", "#9A2431", WHITE, None),
    )
    for name, base, hover, pressed, foreground, outline in variants:
        element = "Lesson." + name.replace(".", "_") + ".surface"
        style.element_create(element, "image", paint(base, outline),
                             ("disabled", paint(DISABLED)),
                             ("pressed", paint(pressed, outline)),
                             ("focus", paint(base, FOCUS)),
                             ("active", paint(hover, outline)),
                             border=radius, sticky="nsew")
        style.layout(name, [(element, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})
        ]})])
        canvas_bg=WHITE if name=="Quiet.TButton" else BG
        style.configure(name, font=(FONT, 10, "bold" if name in ("Primary.TButton", "Danger.TButton") else "normal"),
                        padding=(round(12 * scale), round(7 * scale)), foreground=foreground,
                        background=canvas_bg, borderwidth=0, relief="flat", anchor="center")
        style.map(name, foreground=[("disabled", "#8793A7")],
                  background=[("disabled",canvas_bg),("active",canvas_bg),("pressed",canvas_bg),("focus",canvas_bg)])
    root._dialog_button_images = images


class RoundedButton(tk.Canvas):
    """Sharp native text on a rounded, keyboard-operable interactive control."""
    def __init__(self, parent, text, command=None, *, variant="secondary",
                 state="normal", width=140, height=CONTROL_HEIGHT, icon=None, **kwargs):
        self._text = text
        self.command = command
        self.variant = variant
        self.icon = icon
        self._disabled_icon = None
        self._state = state
        self.hovered = self.pressed = False
        self._transition_job=None
        self._transition_color=None
        self._last_fill=None
        self._display_scale = display_scale(parent)
        super().__init__(parent, width=round(width * self._display_scale),
            height=round(height * self._display_scale),
            background=parent.cget("background"), highlightthickness=0,
            borderwidth=0, takefocus=state != "disabled",
            cursor="arrow" if state == "disabled" else "hand2", **kwargs)
        self.bind("<Configure>", lambda _event: self._paint())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda _event: self._paint())
        self.bind("<FocusOut>", lambda _event: self._paint())
        self.bind("<Return>", self._keyboard)
        self.bind("<space>", self._keyboard)
        self.bind("<Destroy>",self._destroy_transition,add="+")
        self._paint()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        elif cnf is not None:
            return super().configure(cnf, **kwargs)
        if "state" in kwargs:
            self._cancel_transition()
            self._state = kwargs.pop("state")
            self.pressed = False
            kwargs.update(takefocus=self._state != "disabled",
                          cursor="arrow" if self._state == "disabled" else "hand2")
        if "text" in kwargs:
            self._text = kwargs.pop("text")
        if "command" in kwargs:
            self.command = kwargs.pop("command")
        result = super().configure(**kwargs) if kwargs else None
        self._paint()
        return result

    config = configure

    def cget(self, key):
        if key == "state":
            return self._state
        if key == "text":
            return self._text
        return super().cget(key)

    def __getitem__(self, key):
        return self.cget(key)

    def _round(self, x1, y1, x2, y2, radius, color):
        self.create_polygon(x1+radius,y1, x2-radius,y1, x2,y1, x2,y1+radius,
            x2,y2-radius, x2,y2, x2-radius,y2, x1+radius,y2, x1,y2,
            x1,y2-radius, x1,y1+radius, x1,y1, smooth=True,
            splinesteps=18, fill=color, outline="")

    def _palette(self):
        if self._state == "disabled":
            color = self.cget("background") if self.variant == "quiet" else DISABLED
            foreground = "#6B768C"
        elif self.variant == "primary":
            color = "#202779" if self.pressed else ("#27309C" if self.hovered else INDIGO)
            foreground = WHITE
        elif self.variant == "danger":
            color = "#9A2431" if self.pressed else ("#B12B3A" if self.hovered else DANGER)
            foreground = WHITE
        elif self.variant == "quiet":
            color = "#E1E6F2" if self.pressed else (FIELD_HOVER if self.hovered else self.cget("background"))
            foreground = MUTED
        elif self.variant == "surface":
            color = "#E1E6F2" if self.pressed else (FIELD_HOVER if self.hovered else WHITE)
            foreground = MUTED
        else:
            color = "#DDE3FA" if self.pressed else ("#E3E8FC" if self.hovered else SOFT)
            foreground = INDIGO
        return color,foreground

    def _paint(self):
        if not self.winfo_exists():
            return
        self.delete("all")
        width = max(10, self.winfo_width() if self.winfo_width() > 1 else int(super().cget("width")))
        height = max(10, self.winfo_height() if self.winfo_height() > 1 else int(super().cget("height")))
        color,foreground=self._palette()
        if self._transition_color is not None and self._state!="disabled":
            color=self._transition_color
        self._last_fill=color
        focus = self.focus_get() is self and self._state != "disabled"
        scale = self._display_scale
        if focus:
            self._round(0, 0, width, height, (CONTROL_RADIUS + 2) * scale, FOCUS)
        inset = 2 * scale if focus else 0
        if self.variant == "surface" and not focus:
            self._round(0, 0, width, height, CONTROL_RADIUS * scale, LINE)
            inset = max(1, round(scale))
        self._round(inset, inset, width - inset, height - inset, CONTROL_RADIUS * scale, color)
        center_y = height / 2 + (scale if self.pressed else 0)
        label = self.create_text(width / 2, center_y,
            text=self._text, fill=foreground,
            font=(FONT, 10 if self.variant in ("primary", "danger") else 9,
                  "bold" if self.variant in ("primary", "danger") else "normal"))
        if self.icon is not None:
            image=self.icon
            if self._state=="disabled":
                if self._disabled_icon is None:
                    muted=tk.PhotoImage(master=self,width=image.width(),height=image.height())
                    for y in range(image.height()):
                        for x in range(image.width()):
                            try:
                                if image.transparency_get(x,y):
                                    continue
                                value=image.get(x,y)
                                if isinstance(value,str):
                                    value=tuple(map(int,value.split()))
                                gray=round(.30*value[0]+.59*value[1]+.11*value[2])
                                gray=round(gray*.55+240*.45)
                                muted.put(f"#{gray:02x}{gray:02x}{gray:02x}",(x,y))
                            except (tk.TclError,TypeError,ValueError):
                                continue
                    self._disabled_icon=muted
                image=self._disabled_icon
            icon_width = image.width()
            gap = round(6 * scale)
            left, _, _, _ = self.bbox(label)
            self.create_image(left - gap / 2, center_y, image=image)
            self.move(label, (icon_width + gap) / 2, 0)

    def _cancel_transition(self):
        if self._transition_job is not None:
            try:
                self.after_cancel(self._transition_job)
            except tk.TclError:
                pass
        self._transition_job=None
        self._transition_color=None

    def _destroy_transition(self,event):
        if event.widget is self:
            self._cancel_transition()

    def _animate_state(self,duration_ms):
        """Interpolate paint only; clicks and keyboard callbacks remain immediate."""
        previous=self._last_fill
        target=self._palette()[0]
        self._cancel_transition()
        if self._state=="disabled" or not previous or previous==target:
            self._paint()
            return
        try:
            a=tuple(round(c/257) for c in self.winfo_rgb(previous))
            b=tuple(round(c/257) for c in self.winfo_rgb(target))
        except tk.TclError:
            self._paint()
            return
        started=time.monotonic()
        def tick():
            self._transition_job=None
            if not self.winfo_exists():
                return
            fraction=min(1.0,(time.monotonic()-started)*1000/max(1,duration_ms))
            if fraction>=1:
                self._transition_color=None
                self._paint()
                return
            eased=1-(1-fraction)**3
            self._transition_color="#"+"".join(f"{round(x+(y-x)*eased):02x}" for x,y in zip(a,b))
            self._paint()
            self._transition_job=self.after(16,tick)
        tick()

    def _enter(self, _event):
        self.hovered = True
        self._animate_state(110)

    def _leave(self, _event):
        self.hovered = self.pressed = False
        self._animate_state(110)

    def _press(self, _event):
        if self._state != "disabled":
            self.focus_set()
            self.pressed = True
            self._animate_state(70)

    def _release(self, event):
        invoke = self.pressed and 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        self.pressed = False
        self._animate_state(90)
        if invoke:
            self.invoke()

    def _keyboard(self, _event):
        self.invoke()
        return "break"

    def invoke(self):
        if self._state != "disabled" and self.command is not None:
            return self.command()

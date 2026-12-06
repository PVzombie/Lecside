"""Load the raster artwork prepared for Windows display scaling."""
import math
from pathlib import Path
import time
import tkinter as tk

from .display import display_scale


_ART = Path(__file__).resolve().parent.parent / "assets" / "refresh"
_SCALES = (100, 125, 150, 175, 200, 225, 250, 275, 300)
_REFRESHED = frozenset({
    "settings-source", "settings-device", "settings-model", "settings-interval",
    "settings-pause", "vocabulary", "import", "ready", "recording", "working",
    "saved", "issue",
})


def load_refresh_image(widget, name):
    percent = display_scale(widget) * 100
    scale = min(_SCALES, key=lambda candidate: abs(candidate - percent))
    filename = f"{name}-{scale}.png"
    paths = (_ART / "icons-v2" / filename, _ART / filename) if name in _REFRESHED else (_ART / filename,)
    for path in paths:
        if path.is_file():
            try:
                return tk.PhotoImage(master=widget, file=str(path))
            except tk.TclError:
                continue
    return None


class AnimatedArtwork(tk.Canvas):
    """Present transparent art without resizing surrounding controls."""

    def __init__(self, parent, images):
        self.images = images
        self.travel = round(5 * display_scale(parent))
        width = max(image.width() for image in images.values()) + 2 * self.travel
        height = max(image.height() for image in images.values()) + 2 * self.travel
        super().__init__(parent, width=width, height=height, bg=parent.cget("background"),
                         highlightthickness=0, borderwidth=0)
        self.center = (width // 2, height // 2)
        self.item = self.create_image(*self.center)
        self.state = None
        self.job = None
        self.bind("<Destroy>", self._cancel)

    def show(self, state, *, loop=False, horizontal=False):
        if state == self.state:
            return
        self._cancel()
        self.state = state
        if state not in self.images:
            self.itemconfigure(self.item, image="")
            return
        self.itemconfigure(self.item, image=self.images[state])
        started = time.monotonic()

        def animate():
            self.job = None
            elapsed = time.monotonic() - started
            x, y = self.center
            if loop:
                offset = round(self.travel * math.sin(elapsed * 2.5))
            else:
                remaining = max(0, 1 - elapsed / 0.21)
                offset = round(self.travel * remaining ** 3)
            self.coords(self.item, x + offset if horizontal else x, y if horizontal else y + offset)
            if loop or offset:
                self.job = self.after(16, animate)

        animate()

    def _cancel(self, _event=None):
        if self.job is not None:
            self.after_cancel(self.job)
            self.job = None

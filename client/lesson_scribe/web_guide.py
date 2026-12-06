"""Local, illustrated setup help for the shared Edge companion extension."""
from pathlib import Path
import tkinter as tk
from tkinter import simpledialog, ttk

from .controls import FONT, INDIGO, INK, LINE, SOFT, WHITE
from .dialog_layout import dialog_height, dialog_width, finish_dialog_body


GUIDE_ASSETS = Path(__file__).resolve().parents[1] / "assets" / "guide"
ENTRY_IMAGE = GUIDE_ASSETS / "edge-extension-entry.png"


class WebGuideDialog(simpledialog.Dialog):
    def __init__(self, parent, install_prepared=False):
        self.install_prepared = install_prepared
        super().__init__(parent, title="网页陪读 · 图文攻略")

    def body(self, master):
        self._dialog_body=master
        width=dialog_width(self,590)
        master.columnconfigure(0, weight=1)
        master.rowconfigure(2, weight=1)
        heading=tk.Label(master,text="首次连接 Edge 网页陪读",font=(FONT,16,"bold"),bg=WHITE,fg=INK,
                         padx=13,pady=10,anchor="w",wraplength=width-26,justify="left")
        heading.grid(row=0,column=0,sticky="ew",padx=8,pady=(8,8))
        notice = ("已复制扩展文件夹路径，并打开 Edge 扩展管理。" if self.install_prepared
                  else "豆包、DeepSeek 和 Gemini 网页共用同一个浏览器扩展。")
        notice_label=tk.Label(master,text=notice,wraplength=width-26,justify="left",anchor="w",bg=SOFT,fg=INDIGO,
                              font=(FONT,10),padx=13,pady=10)
        notice_label.grid(row=1,column=0,sticky="ew",padx=8,pady=(0,8))
        master.bind("<Configure>",lambda event:[label.configure(wraplength=max(140,event.width-42)) for label in (heading,notice_label)])
        pane=tk.Frame(master,bg=WHITE,width=width,height=dialog_height(self,445,.62),
                      highlightthickness=1,highlightbackground=LINE)
        pane.grid(row=2,column=0,sticky="nsew",padx=8)
        pane.grid_propagate(False)
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(0, weight=1)
        scroll = ttk.Scrollbar(pane)
        article = tk.Text(pane,width=1,height=1,wrap="word",
                          font=(FONT,10),relief="flat",padx=13,pady=10,
                          background=WHITE,foreground=INK,
                          yscrollcommand=scroll.set, cursor="arrow")
        article.grid(row=0, column=0, sticky="nsew")
        scroll.configure(command=article.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        article.tag_configure("heading",font=(FONT,11,"bold"),foreground=INDIGO,spacing1=3,spacing3=4)
        self.guide_images = []

        def insert_image(path, fallback):
            try:
                original = tk.PhotoImage(master=self, file=str(path))
                name = article.image_create("end", image=original, padx=2, pady=5)
                self.guide_images.append([name, original, original, 1])
                article.insert("end", "\n")
            except tk.TclError:
                article.insert("end", fallback + "\n")

        def fit_images(event):
            available = max(100, event.width - 35)
            for image in self.guide_images:
                name, original, displayed, old_factor = image
                factor = max(1, (original.width() + available - 1) // available)
                if factor != old_factor:
                    image[2] = original if factor == 1 else original.subsample(factor, factor)
                    image[3] = factor
                    article.image_configure(name, image=image[2])

        article.bind("<Configure>", fit_images, add="+")
        article.insert("end", "1. 安装浏览器扩展\n", "heading")
        article.insert("end", "先点击课畔的「安装浏览器扩展」，软件会复制扩展文件夹路径并自动打开 Edge 的扩展管理页面。如果页面已经打开，直接从下面的 C 开始。\n\n")
        article.insert("end", "A. 还没进入扩展管理时，点击 Edge 右上角的拼图按钮。\n")
        insert_image(ENTRY_IMAGE, "扩展按钮位于地址栏右侧，图标形状像拼图。")
        article.insert("end", "B. 在弹出的菜单里点击「管理扩展」。\n")
        insert_image(GUIDE_ASSETS / "edge-manage-extensions.png", "选中菜单中的「管理扩展」。")
        article.insert("end", "C. 找到并打开左下方的「开发人员模式」开关。\n")
        insert_image(GUIDE_ASSETS / "edge-developer-mode.png", "在扩展管理页面左侧开启开发人员模式。")
        article.insert("end", "D. 点击「加载解压缩的扩展」。在弹出的文件夹窗口地址栏粘贴刚才软件复制的路径，按回车后点击「选择文件夹」，完成安装。\n")
        insert_image(GUIDE_ASSETS / "edge-load-unpacked.png", "开发人员模式开启后，页面顶部会显示「加载解压缩的扩展」。")
        article.insert("end", "\n2. 打开已安装的网页陪读扩展\n", "heading")
        article.insert("end", "安装成功后，再次点击 Edge 右上角的拼图按钮，就能找到「课畔 · 网页陪读」。点击打开后即可配对和绑定，也可以点右侧图钉固定到工具栏。\n")
        insert_image(GUIDE_ASSETS / "edge-companion-menu.png", "安装成功后，扩展菜单会显示「课畔 · 网页陪读」。")
        article.insert("end", "\n3. 首次配对\n", "heading")
        article.insert("end", "回到课畔点击「一键配对」，两分钟内点击 Edge 扩展里的「一键连接」。若扩展已显示连接成功，无须重新配对。\n\n")
        article.insert("end", "4. 绑定自己的课堂聊天\n", "heading")
        article.insert("end", "登录对应网页版并打开已创建的正式聊天，点击扩展里的「绑定当前聊天」。绑定成功后，再次打开右上角的「课畔 · 网页陪读」扩展，即可在「已绑定聊天」中查看刚刚绑定的聊天。回到课畔，选择该聊天并保存。正常课堂开始后，软件才会发送新的转写。")
        article.configure(state="disabled")
        return article

    def buttonbox(self):
        finish_dialog_body(self,self._dialog_body)
        box = ttk.Frame(self,padding=(12,9))
        ttk.Button(box,text="关闭攻略",command=self.cancel,width=12,style="Primary.TButton").pack(side="right")
        box.pack(fill="x")
        self.bind("<Escape>", self.cancel)


def show_guide(parent, *, install_prepared=False):
    """Keep the parent settings dialog modal after this guide closes."""
    previous_grab = parent.grab_current()
    try:
        WebGuideDialog(parent, install_prepared)
    finally:
        if previous_grab is not None:
            try:
                if previous_grab.winfo_exists():
                    previous_grab.grab_set()
            except tk.TclError:
                pass

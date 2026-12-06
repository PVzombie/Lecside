"""Small shared, DPI-aware scroll surfaces for long settings dialogs."""
import tkinter as tk
from tkinter import font as tkfont

from .controls import BG, LINE, WHITE
from .display import display_scale
from .card_view import ThinScrollbar


def dialog_width(window, logical=560):
    return min(round(logical * display_scale(window)), round(window.winfo_screenwidth() * .86))


def dialog_height(window, logical=420, fraction=.58):
    return min(round(logical * display_scale(window)), round(window.winfo_screenheight() * fraction))


def finish_dialog_body(window, master):
    """Keep the standard dialog lifecycle while allowing its body to resize."""
    window.configure(bg=BG)
    master.pack_configure(fill="both", expand=True)
    scale=display_scale(window)
    maximum=(round(window.winfo_screenwidth()*.94),round(window.winfo_screenheight()*.86))
    window.maxsize(*maximum)
    window.minsize(min(maximum[0],round(410*scale)),min(maximum[1],round(270*scale)))


class CharacterLabel(tk.Label):
    """Draw CJK help text by measured characters, never by Latin-space words."""
    def __init__(self,master,*,text,**kwargs):
        self._original_text=text
        super().__init__(master,text=text,**kwargs)
        self._measure_font=tkfont.Font(root=self,font=self.cget("font"))
        self._measured_width=None

    def configure(self,cnf=None,**kwargs):
        width=kwargs.pop("wraplength",None)
        if width is not None and width!=self._measured_width:
            self._measured_width=width
            lines=[]
            for paragraph in self._original_text.split("\n"):
                line=""
                for char in paragraph:
                    if line and self._measure_font.measure(line+char)>width:
                        # Keep closing Chinese punctuation with the preceding
                        # character, and opening punctuation with what follows.
                        if char in "，。！？；：、）》】」』）…·" and len(line)>1:
                            lines.append(line[:-1])
                            line=line[-1]+char
                        elif line[-1] in "（《【「『" and len(line)>1:
                            lines.append(line[:-1])
                            line=line[-1]+char
                        else:
                            lines.append(line)
                            line=char
                    else:
                        line+=char
                lines.append(line)
            kwargs.update(text="\n".join(lines),wraplength=0)
        return super().configure(cnf,**kwargs)


class ScrollSurface(tk.Frame):
    """Width follows the viewport; height can fit content or consume remaining space."""
    def __init__(self, master, *, width=540, height=410, bg=WHITE, autofit=False,pad=14):
        super().__init__(master, bg=bg, highlightthickness=1,
                         highlightbackground=LINE, highlightcolor=LINE)
        self._pad=max(10,round(pad*display_scale(master)))
        self._max_height=dialog_height(master,height)
        self._autofit=autofit
        self._wrapping=[]
        self.columnconfigure(0,weight=1)
        self.rowconfigure(0,weight=1)
        self.canvas=tk.Canvas(self,width=dialog_width(master,width),height=self._max_height,
                              bg=bg,relief="flat",highlightthickness=0,borderwidth=0)
        self.canvas.grid(row=0,column=0,sticky="nsew")
        self.bar=ThinScrollbar(self,self.canvas.yview,display_scale(master))
        self.bar.configure(bg=bg)
        self.bar.grid(row=0,column=1,sticky="ns")
        self.bar.grid_remove()
        self.canvas.configure(yscrollcommand=self._set_bar)
        self.content=tk.Frame(self.canvas,bg=bg,padx=self._pad,pady=self._pad)
        self._item=self.canvas.create_window(0,0,window=self.content,anchor="nw")
        self.canvas.bind("<Configure>",self._resize)
        self.content.bind("<Configure>",self._content_changed)
        self.bind("<Destroy>",self._destroy,add="+")
        self._top=self.winfo_toplevel()
        self._wheel_binding=self._top.bind("<MouseWheel>",self._wheel,add="+")

    def wrap(self,widget,extra=0):
        self._wrapping.append((widget,extra))
        width=self.canvas.winfo_width()
        if width<=1:
            width=int(self.canvas.cget("width"))
        widget.configure(wraplength=max(100,width-2*self._pad-extra))
        return widget

    def reset(self):
        self._wrapping=[pair for pair in self._wrapping if pair[0].winfo_exists()]
        self.canvas.yview_moveto(0.0)
        self._content_changed()

    def _resize(self,event):
        self.canvas.itemconfigure(self._item,width=max(1,event.width))
        live=[]
        for widget,extra in self._wrapping:
            if widget.winfo_exists():
                widget.configure(wraplength=max(100,event.width-2*self._pad-extra))
                live.append((widget,extra))
        self._wrapping=live

    def _content_changed(self,_event=None):
        if not self.winfo_exists():
            return
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self._autofit:
            required=min(self._max_height,max(84,self.content.winfo_reqheight()))
            if int(self.canvas.cget("height"))!=required:
                self.canvas.configure(height=required)

    def _set_bar(self,first,last):
        self.bar.set(first,last)
        if float(last)-float(first)>=.999 or self.content.winfo_reqheight()<=self.canvas.winfo_height()+2:
            self.bar.grid_remove()
        else:
            self.bar.grid(row=0,column=1,sticky="ns")

    def _wheel(self,event):
        if not str(event.widget).startswith(str(self)) or event.widget.winfo_class() in (
                "Text","TCombobox","Listbox","Scrollbar","TScrollbar"):
            return None
        first,last=self.canvas.yview()
        if last-first>=.999:
            return None
        if event.delta:
            self.canvas.yview_scroll(-max(1,abs(event.delta)//120) if event.delta>0 else max(1,abs(event.delta)//120),"units")
        return "break"

    def _destroy(self,event):
        if event.widget is self and self._wheel_binding:
            try:
                self._top.unbind("<MouseWheel>",self._wheel_binding)
            except tk.TclError:
                pass

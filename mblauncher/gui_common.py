"""Shared tkinter look and helpers for the launcher and the server manager."""
import os
import queue
import random
import subprocess
import sys
import traceback
import tkinter as tk
from tkinter import font as tkfont, ttk

C = {
    "bg": "#10141b", "panel": "#161c26", "field": "#1e2531", "border": "#2a3342",
    "fg": "#d9dee8", "muted": "#8791a3", "accent": "#e9a23b", "accent_hi": "#f3b85e",
    "accent_fg": "#12151b", "select": "#2b3a52", "ok": "#6cc47a", "bad": "#e06c75", "warn": "#e5c07b",
}


def enable_dpi_awareness():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def apply_theme(root):
    """Dark ttk theme; returns the fonts it set up."""
    root.configure(bg=C["bg"])
    base = tkfont.nametofont("TkDefaultFont")
    family, size = base.actual("family"), abs(int(base.actual("size"))) or 10
    fonts = {"base": (family, size), "bold": (family, size, "bold"), "big": (family, size + 3, "bold"),
             "title": (family, size + 13, "bold"), "play": (family, size + 5, "bold")}
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    root.option_add("*TCombobox*Listbox.background", C["field"])
    root.option_add("*TCombobox*Listbox.foreground", C["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["select"])
    root.option_add("*TCombobox*Listbox.selectForeground", C["fg"])
    style.configure(".", background=C["bg"], foreground=C["fg"], fieldbackground=C["field"],
                    bordercolor=C["border"], focuscolor=C["accent"], selectbackground=C["select"],
                    selectforeground=C["fg"], insertcolor=C["fg"], troughcolor=C["field"], font=fonts["base"])
    style.configure("Panel.TFrame", background=C["panel"])
    for name, bg, fg, font in (("Panel.TLabel", C["panel"], C["fg"], fonts["base"]),
                               ("PanelMuted.TLabel", C["panel"], C["muted"], fonts["base"]),
                               ("PanelTitle.TLabel", C["panel"], C["fg"], fonts["big"]),
                               ("PanelOk.TLabel", C["panel"], C["ok"], fonts["base"]),
                               ("PanelBad.TLabel", C["panel"], C["bad"], fonts["base"]),
                               ("Muted.TLabel", C["bg"], C["muted"], fonts["base"]),
                               ("Ok.TLabel", C["bg"], C["ok"], fonts["base"]),
                               ("Error.TLabel", C["bg"], C["bad"], fonts["base"]),
                               ("Warn.TLabel", C["bg"], C["warn"], fonts["base"]),
                               ("Big.TLabel", C["bg"], C["fg"], fonts["big"]),
                               ("Address.TLabel", C["panel"], C["accent"], fonts["title"])):
        style.configure(name, background=bg, foreground=fg, font=font)
    style.configure("TButton", background=C["field"], foreground=C["fg"], bordercolor=C["border"],
                    lightcolor=C["field"], darkcolor=C["border"], padding=(12, 5))
    style.map("TButton", background=[("disabled", C["panel"]), ("pressed", C["select"]), ("active", C["select"])],
              foreground=[("disabled", C["muted"])])
    style.configure("Accent.TButton", background=C["accent"], foreground=C["accent_fg"], bordercolor=C["accent"],
                    lightcolor=C["accent_hi"], darkcolor=C["accent"], font=fonts["play"], padding=(34, 10))
    style.map("Accent.TButton", background=[("disabled", C["field"]), ("pressed", C["accent"]), ("active", C["accent_hi"])],
              foreground=[("disabled", C["muted"])], bordercolor=[("disabled", C["border"])])
    style.configure("TEntry", fieldbackground=C["field"], foreground=C["fg"], padding=4)
    style.configure("TSpinbox", fieldbackground=C["field"], foreground=C["fg"], background=C["field"],
                    arrowcolor=C["fg"], padding=3)
    style.configure("TCombobox", fieldbackground=C["field"], foreground=C["fg"], background=C["field"],
                    arrowcolor=C["fg"], padding=3)
    style.map("TCombobox", fieldbackground=[("readonly", C["field"])], foreground=[("readonly", C["fg"])],
              selectbackground=[("readonly", C["field"])], selectforeground=[("readonly", C["fg"])])
    style.configure("TCheckbutton", background=C["bg"], foreground=C["fg"], indicatorbackground=C["field"],
                    indicatorforeground=C["accent"], indicatormargin=(0, 0, 6, 0))
    style.map("TCheckbutton", indicatorbackground=[("selected", C["field"])])
    style.configure("TNotebook", background=C["bg"], bordercolor=C["border"], tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", background=C["panel"], foreground=C["muted"], bordercolor=C["border"],
                    lightcolor=C["panel"], padding=(18, 7), font=fonts["bold"])
    style.map("TNotebook.Tab", background=[("selected", C["bg"])], foreground=[("selected", C["accent"])])
    row = tkfont.Font(font=fonts["base"]).metrics("linespace")
    style.configure("Treeview", background=C["panel"], fieldbackground=C["panel"], foreground=C["fg"],
                    bordercolor=C["border"], rowheight=int(row * 1.8))
    style.map("Treeview", background=[("selected", C["select"])], foreground=[("selected", C["fg"])])
    style.configure("Treeview.Heading", background=C["field"], foreground=C["muted"], bordercolor=C["border"],
                    lightcolor=C["field"], padding=(6, 5), font=fonts["bold"])
    style.configure("TLabelframe", background=C["bg"], bordercolor=C["border"], lightcolor=C["bg"])
    style.configure("TLabelframe.Label", background=C["bg"], foreground=C["accent"], font=fonts["bold"])
    style.configure("TScrollbar", background=C["field"], troughcolor=C["panel"], bordercolor=C["panel"],
                    lightcolor=C["field"], darkcolor=C["field"])
    root.iconphoto(True, _icon(root))
    return fonts


def _icon(root, size=32):
    """A crescent moon, drawn pixel by pixel (no image files to ship)."""
    img = tk.PhotoImage(master=root, width=size, height=size)
    c, r = size / 2, size / 2 - 1
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            px, py = x + 0.5 - c, y + 0.5 - c
            moon = px * px + py * py <= r * r
            shadow = (px - size * 0.26) ** 2 + (py + size * 0.14) ** 2 <= (r * 0.86) ** 2
            row.append(C["accent"] if moon and not shadow else C["bg"])
        rows.append("{" + " ".join(row) + "}")
    img.put(" ".join(rows))
    root._mb_icon = img            # keep a reference
    return img


class Header(tk.Canvas):
    """Title banner with a starfield."""

    def __init__(self, parent, title, subtitle, fonts, height=86):
        super().__init__(parent, height=height, bg=C["bg"], highlightthickness=0, bd=0)
        self.title, self.subtitle, self.fonts = title, subtitle, fonts
        rng = random.Random(208030)
        self.stars = [(rng.random(), rng.random(), rng.random()) for _ in range(110)]
        self.bind("<Configure>", self._draw)

    def _draw(self, _event=None):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        bands = 14
        for i in range(bands):                                   # vertical gradient
            t = i / (bands - 1)
            col = "#%02x%02x%02x" % (int(10 + 12 * t), int(13 + 14 * t), int(20 + 18 * t))
            self.create_rectangle(0, h * i / bands, w, h * (i + 1) / bands + 1, fill=col, outline="")
        for x, y, b in self.stars:
            s = 2 if b > 0.85 else 1
            self.create_rectangle(x * w, y * h, x * w + s, y * h + s, outline="",
                                  fill="#9aa4b8" if b > 0.85 else "#465064")
        cx, cy, r = w - 90, h + 40, 120                          # a big moon rising on the right
        self.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#1c2330", outline="#2e3848")
        self.create_oval(cx - r + 26, cy - r + 14, cx + r + 26, cy + r + 14, fill="#161c26", outline="")
        self.create_text(24, h / 2 - 10, anchor="w", text=self.title, font=self.fonts["title"], fill=C["accent"])
        self.create_text(26, h / 2 + 22, anchor="w", text=self.subtitle, font=self.fonts["base"], fill=C["muted"])
        self.create_line(0, h - 1, w, h - 1, fill=C["border"])


class Dispatcher:
    """Run callables on the Tk thread: worker threads call ui(fn, *args)."""

    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.root.after(40, self._drain)

    def __call__(self, fn, *args):
        self.q.put((fn, args))

    def _drain(self):
        while True:
            try:
                fn, args = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:
                traceback.print_exc()
        try:
            self.root.after(40, self._drain)
        except tk.TclError:
            pass                                                  # window closed


class ScrollFrame(ttk.Frame):
    """Vertically scrolling container for tall forms: put children in .inner. The scrollbar
    only shows when the content is taller than the space."""
    _NO_WHEEL = {"Text", "Treeview", "TCombobox", "TSpinbox", "Listbox"}

    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg=C["bg"], highlightthickness=0, bd=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vsb.grid(row=0, column=1, sticky="ns")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.inner.bind("<Configure>", lambda _e: self._update())
        self.canvas.bind("<Configure>", lambda e: (self.canvas.itemconfigure(self._win, width=e.width), self._update()))
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(seq, self._wheel, add="+")

    def _update(self):
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(), self.inner.winfo_reqheight()))
        if self.inner.winfo_reqheight() > self.canvas.winfo_height() > 1:
            self.vsb.grid()
        else:
            self.vsb.grid_remove()
            self.canvas.yview_moveto(0)

    def _wheel(self, event):
        widget = self.winfo_containing(event.x_root, event.y_root)
        if widget is None or not str(widget).startswith(str(self)) or widget.winfo_class() in self._NO_WHEEL:
            return
        if self.inner.winfo_reqheight() <= self.canvas.winfo_height():
            return
        step = -1 if event.num == 4 or getattr(event, "delta", 0) > 0 else 1
        self.canvas.yview_scroll(step * 3, "units")


def scrolled_text(parent, height=10):
    frame = ttk.Frame(parent)
    text = tk.Text(frame, height=height, wrap="none", bg=C["panel"], fg=C["fg"], insertbackground=C["fg"],
                   selectbackground=C["select"], relief="flat", borderwidth=0, highlightthickness=1,
                   highlightbackground=C["border"], highlightcolor=C["border"], font="TkFixedFont",
                   padx=8, pady=6, state="disabled")
    ys = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    xs = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
    text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    text.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    xs.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    return frame, text


def append_text(text, s, max_lines=None):
    follow = text.yview()[1] >= 0.999
    text.configure(state="normal")
    text.insert("end", s)
    if max_lines:
        lines = int(text.index("end-1c").split(".")[0])
        if lines > max_lines:
            text.delete("1.0", f"{lines - max_lines + 1}.0")
    text.configure(state="disabled")
    if follow:
        text.see("end")


def set_text(text, s):
    text.configure(state="normal")
    text.delete("1.0", "end")
    text.insert("end", s)
    text.configure(state="disabled")
    text.see("end")


def copy_to_clipboard(root, s):
    root.clipboard_clear()
    root.clipboard_append(s)


def open_path(path):
    try:
        if sys.platform == "win32":
            os.startfile(path)                                    # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def center_on(win, parent):
    win.update_idletasks()
    x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 3
    win.geometry(f"+{max(x, 0)}+{max(y, 0)}")


def modal(win, parent):
    center_on(win, parent)
    try:
        win.wait_visibility()
        win.grab_set()
    except tk.TclError:
        pass
    win.wait_window()

"""The one Moon Breakers window: PLAY (launcher), HOST (run a server), ADMIN (players + live match).

    ┌ MOON BREAKERS ─────────────────────────────── header ┐
    │ PLAY  │                                              │
    │ HOST  │   the selected page                          │
    │ ADMIN │                                              │
    ├───────┴──────────────────────────────────────────────┤
    │ ● Server running · 2 online · 192.168.1.20      v1.x │  status bar
    └──────────────────────────────────────────────────────┘

PLAY is gui_client.LauncherApp, HOST + ADMIN are gui_server.ServerManagerApp, each built into its page
frame. The pages are just stacked frames, so the server keeps running while you look at PLAY, and the
game can be started from PLAY while you host. Closing the window stops a server this window started
(it asks first).
"""
import sys
import tkinter as tk
from tkinter import ttk

from . import VERSION, server
from .gui_common import C, Header, apply_theme, enable_dpi_awareness

PAGES = (("play", "PLAY", "Join a server and start the game"),
         ("host", "HOST", "Run a server for your friends"),
         ("admin", "ADMIN", "Players, live match and live settings"))
STATUS_MS = 1000


def _style_nav(root, fonts):
    style = ttk.Style(root)
    style.configure("Side.TFrame", background=C["panel"])
    style.configure("Nav.TButton", background=C["panel"], foreground=C["muted"], bordercolor=C["panel"],
                    lightcolor=C["panel"], darkcolor=C["panel"], anchor="w", padding=(18, 12),
                    font=fonts["big"])
    style.map("Nav.TButton", background=[("active", C["field"])], foreground=[("active", C["fg"])])
    style.configure("NavOn.TButton", background=C["bg"], foreground=C["accent"], bordercolor=C["bg"],
                    lightcolor=C["bg"], darkcolor=C["bg"], anchor="w", padding=(18, 12), font=fonts["big"])
    style.map("NavOn.TButton", background=[("active", C["bg"])], foreground=[("active", C["accent_hi"])])
    style.configure("SideHint.TLabel", background=C["panel"], foreground=C["muted"])
    style.configure("Status.TFrame", background=C["panel"])
    for name, fg in (("Status.TLabel", C["fg"]), ("StatusMuted.TLabel", C["muted"]),
                     ("StatusOk.TLabel", C["ok"]), ("StatusBad.TLabel", C["bad"]),
                     ("StatusWarn.TLabel", C["warn"])):
        style.configure(name, background=C["panel"], foreground=fg)


class Shell:
    def __init__(self, root, page="play", cfg_path=None):
        self.root, self.page = root, None
        self.fonts = apply_theme(root)
        _style_nav(root, self.fonts)
        root.title("Moon Breakers")
        root.geometry("1180x820")
        root.minsize(980, 640)
        Header(root, "MOON BREAKERS", f"LAN launcher + server  ·  v{VERSION}", self.fonts).pack(fill="x")

        self._build_status()                     # packed before the body so it keeps its row
        body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        side = ttk.Frame(body, style="Side.TFrame", width=170)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        content = ttk.Frame(body)
        content.pack(side="left", fill="both", expand=True)
        content.rowconfigure(0, weight=1)
        content.columnconfigure(0, weight=1)

        self.frames, self.nav = {}, {}
        for key, label, hint in PAGES:
            frame = ttk.Frame(content)
            frame.grid(row=0, column=0, sticky="nsew")
            self.frames[key] = frame
            btn = ttk.Button(side, text=label, style="Nav.TButton", command=lambda k=key: self.show(k))
            btn.pack(fill="x", pady=(12 if key == "play" else 0, 0))
            self.nav[key] = btn
        self.side_hint = ttk.Label(side, text="", style="SideHint.TLabel", wraplength=140, justify="left")
        self.side_hint.pack(side="bottom", anchor="w", padx=14, pady=14)

        from .gui_client import LauncherApp
        self.launcher = LauncherApp(root, parent=self.frames["play"], shell=self)
        self.server = None
        if getattr(sys, "frozen", False):        # a packaged launcher has no Python to run the stubs with
            for key in ("host", "admin"):
                ttk.Label(self.frames[key], style="Big.TLabel", wraplength=700, text=(
                    "This launcher build can join servers but not host them. To host, install Python 3 and "
                    "run ./mb host (mb.bat host on Windows) from the Moon Breakers LAN folder.")).pack(
                    anchor="w", padx=24, pady=24)
        else:
            from .gui_server import ServerManagerApp
            self.server = ServerManagerApp(root, cfg_path, host=self.frames["host"],
                                           admin=self.frames["admin"], shell=self)
            self._add_host_shortcuts()

        self.show(page if page in self.frames else "play")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._refresh_status()

    # ── layout ────────────────────────────────────────────────────────────────
    def _build_status(self):
        bar = ttk.Frame(self.root, style="Status.TFrame", padding=(16, 6))
        bar.pack(side="bottom", fill="x")
        self.status_server = ttk.Label(bar, text="", style="StatusMuted.TLabel")
        self.status_server.pack(side="left")
        self.status_extra = ttk.Label(bar, text="", style="StatusMuted.TLabel")
        self.status_extra.pack(side="left", padx=(14, 0))
        ttk.Label(bar, text=f"v{VERSION}", style="StatusMuted.TLabel").pack(side="right")

    def _add_host_shortcuts(self):
        """What the launcher's old "Host a server" tab offered, next to the server it runs."""
        row = ttk.Frame(self.frames["host"])
        row.pack(fill="x", padx=14, pady=(0, 12))
        ttk.Button(row, text="Add this computer to my servers (PLAY)",
                   command=self._add_local_and_play).pack(side="left")

    def _add_local_and_play(self):
        self.launcher.add_local_server()
        self.show("play")

    # ── pages ─────────────────────────────────────────────────────────────────
    def show(self, key):
        if key == self.page:
            return
        self.page = key
        self.frames[key].tkraise()
        for k, btn in self.nav.items():
            btn.configure(style="NavOn.TButton" if k == key else "Nav.TButton")
        self.side_hint.configure(text=next(h for k, _l, h in PAGES if k == key))
        if key == "admin" and self.server is not None:
            self.server._tab_changed()             # fill the visible admin tab now

    # ── status bar ────────────────────────────────────────────────────────────
    def _refresh_status(self):
        if self.server is None:
            self.status_server.configure(text="Hosting unavailable in this build", style="StatusMuted.TLabel")
        else:
            # mirror the HOST page's own state line (ServerManagerApp._refresh_services keeps it current)
            text = (self.server.state_label.cget("text") or "○  Stopped").strip()
            style = ("StatusWarn.TLabel" if "problems" in text or text.startswith("◌")
                     else "StatusOk.TLabel" if text.startswith("●") else "StatusMuted.TLabel")
            self.status_server.configure(text=f"Server: {text}", style=style)
            extra = []
            if self.server._running():
                extra.append(self.server.state_detail.cget("text"))
                extra.append(f"join address {self.server.join_label.cget('text')}")
            self.status_extra.configure(text="  ·  ".join(e for e in extra if e))
        try:
            self.root.after(STATUS_MS, self._refresh_status)
        except tk.TclError:
            pass

    # ── closing ───────────────────────────────────────────────────────────────
    def close(self):
        if self.server is not None and not self.server.confirm_stop():
            return
        self.launcher._save_now()
        self.root.destroy()

    def close_after_launch(self):
        """The launcher's "close when the game starts": never take a hosted server down with it."""
        if self.server is not None and self.server._running():
            self.root.iconify()
        else:
            self.close()


def run(page="play", cfg_path=None):
    enable_dpi_awareness()
    root = tk.Tk(className="MoonBreakers")
    Shell(root, page=page, cfg_path=cfg_path)
    root.mainloop()

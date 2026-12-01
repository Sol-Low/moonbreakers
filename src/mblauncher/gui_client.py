"""Player launcher window: server list, settings, hosting shortcut, log."""
import copy
import os
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import ROOT, SRC, VERSION, client, server, settings, steam
from .gui_common import (C, Dispatcher, Header, ScrollFrame, append_text, apply_theme, copy_to_clipboard,
                         enable_dpi_awareness, modal, open_path, scrolled_text)

REFRESH_MS = 15000
VIEW_FAR_LABELS = {8000: "8 km (original)", 15000: "15 km", 20000: "20 km"}
AUTO_PROTON = "Automatic"
METHODS = ["auto", "proton", "protontricks", "wine"]


def game_log_path():
    return os.path.join(settings.config_dir(), "logs", "game.log")


class ServerDialog(tk.Toplevel):
    def __init__(self, parent, title, entry=None):
        super().__init__(parent)
        self.result = None
        self.title(title)
        self.configure(bg=C["bg"])
        self.transient(parent)
        self.resizable(False, False)
        body = ttk.Frame(self, padding=18)
        body.pack(fill="both", expand=True)
        self.name = tk.StringVar(value=(entry or {}).get("name", ""))
        self.addr = tk.StringVar(value=(entry or {}).get("address", ""))
        ttk.Label(body, text="Server name").grid(row=0, column=0, sticky="w", pady=5)
        name_entry = ttk.Entry(body, textvariable=self.name, width=36)
        name_entry.grid(row=0, column=1, sticky="ew", pady=5, padx=(12, 0))
        ttk.Label(body, text="Address").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Entry(body, textvariable=self.addr, width=36).grid(row=1, column=1, sticky="ew", pady=5, padx=(12, 0))
        ttk.Label(body, text="The host's IP address, e.g. 192.168.1.50 — add :port if the host changed it from 8080.",
                  style="Muted.TLabel", wraplength=360).grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 4))
        self.error = ttk.Label(body, text="", style="Error.TLabel", wraplength=360)
        self.error.grid(row=3, column=0, columnspan=2, sticky="w")
        buttons = ttk.Frame(body)
        buttons.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", command=self._ok).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        name_entry.focus_set()
        modal(self, parent)

    def _ok(self):
        addr = self.addr.get().strip()
        try:
            client.server_url(addr)
        except ValueError as e:
            self.error.configure(text=str(e))
            return
        self.result = {"name": self.name.get().strip() or addr, "address": addr}
        self.destroy()


class LauncherApp:
    """The player side. Standalone it owns `root`; inside the combined window (gui_shell) it builds
    into `parent` (the PLAY page) and leaves the title, header, hosting and closing to `shell`."""

    def __init__(self, root, parent=None, shell=None):
        self.root, self.shell = root, shell
        parent = parent or root
        self.prefs = client.load_settings()
        self.ui = Dispatcher(root)
        self.statuses = {}              # address -> ServerStatus
        self.inflight = set()
        self.local_status = None
        self._save_job = None
        self.local_label = None
        if shell is None:
            self.fonts = apply_theme(root)
            root.title("Moon Breakers Launcher")
            root.geometry("1000x660")
            root.minsize(820, 560)
            Header(root, "MOON BREAKERS", f"LAN launcher  ·  v{VERSION}", self.fonts).pack(fill="x")
        else:
            self.fonts = shell.fonts
        self.nb = ttk.Notebook(parent)
        self.nb.pack(fill="both", expand=True, padx=14, pady=(10, 0))
        self._build_play()
        self._build_settings()
        if shell is None:
            self._build_host()           # combined window: the HOST page does this
        self._build_log()
        self._build_footer(parent)
        if not steam.is_game_dir(self.prefs.get("game_dir")):
            self.detect_game_dir(quiet=True)
        self._update_game_status()
        self.render_servers()
        self.refresh_all()
        root.after(REFRESH_MS, self._periodic)
        if shell is None:
            root.protocol("WM_DELETE_WINDOW", self.close)

    # ── layout ────────────────────────────────────────────────────────────────
    def _build_play(self):
        tab = ttk.Frame(self.nb, padding=(0, 12))
        self.nb.add(tab, text="Play")
        tab.columnconfigure(0, weight=1)
        tab.columnconfigure(1, minsize=310)
        tab.rowconfigure(0, weight=1)

        left = ttk.Frame(tab)
        left.grid(row=0, column=0, sticky="nsew")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        cols = (("name", "Server", 230, "w", True), ("status", "Status", 110, "w", False),
                ("players", "Players", 80, "center", False), ("ping", "Ping", 80, "center", False),
                ("address", "Address", 170, "w", True))
        self.tree = ttk.Treeview(left, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        for key, label, width, anchor, stretch in cols:
            self.tree.heading(key, text=label, anchor=anchor)
            self.tree.column(key, width=width, anchor=anchor, stretch=stretch)
        self.tree.tag_configure("offline", foreground=C["muted"])
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())
        self.tree.bind("<Double-1>", lambda _e: self.play())
        buttons = ttk.Frame(left)
        buttons.grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 0))
        for text, cmd in (("Add server", self.add_server), ("Edit", self.edit_server),
                          ("Remove", self.remove_server), ("Refresh", self.refresh_all)):
            ttk.Button(buttons, text=text, command=cmd).pack(side="left", padx=(0, 8))

        self.details = ttk.Frame(tab, style="Panel.TFrame", padding=16)
        self.details.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(14, 0))

    def _build_settings(self):
        page = ttk.Frame(self.nb, padding=(2, 12))
        self.nb.add(page, text="Settings")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(0, weight=1)
        scroll = ScrollFrame(page)
        scroll.grid(row=0, column=0, sticky="nsew")
        tab = scroll.inner
        tab.configure(padding=(0, 0, 12, 0))
        tab.columnconfigure(0, weight=1)

        game = ttk.LabelFrame(tab, text="Game files", padding=12)
        game.grid(row=0, column=0, sticky="ew")
        game.columnconfigure(0, weight=1)
        self.game_dir_var = tk.StringVar(value=self.prefs.get("game_dir", ""))
        ttk.Entry(game, textvariable=self.game_dir_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(game, text="Browse…", command=self.browse_game_dir).grid(row=0, column=1, padx=(8, 0))
        ttk.Button(game, text="Find in Steam", command=self.detect_game_dir).grid(row=0, column=2, padx=(8, 0))
        self.game_status = ttk.Label(game, text="", wraplength=760)
        self.game_status.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(game, text="The launcher never modifies your game: it writes a patched copy, "
                             f"{client.CLIENT_EXE}, next to the original.",
                  style="Muted.TLabel", wraplength=760).grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.game_dir_var.trace_add("write", lambda *_: self._game_dir_changed())

        row = 1
        if sys.platform != "win32":
            run = ttk.LabelFrame(tab, text="Running the game on Linux", padding=12)
            run.grid(row=row, column=0, sticky="ew", pady=(12, 0))
            row += 1
            ttk.Label(run, text="Launch with").grid(row=0, column=0, sticky="w")
            self.method_var = tk.StringVar(value=client.LAUNCH_METHODS.get(self.prefs.get("launch_method"), "Automatic"))
            ttk.Combobox(run, textvariable=self.method_var, state="readonly", width=30,
                         values=[client.LAUNCH_METHODS[m] for m in METHODS]).grid(row=0, column=1, sticky="w", padx=10)
            ttk.Label(run, text="Proton version").grid(row=1, column=0, sticky="w", pady=(8, 0))
            self.proton_var = tk.StringVar(value=self.prefs.get("proton") or AUTO_PROTON)
            ttk.Combobox(run, textvariable=self.proton_var, state="readonly", width=30,
                         values=[AUTO_PROTON] + [b.name for b in steam.proton_builds()]).grid(
                row=1, column=1, sticky="w", padx=10, pady=(8, 0))
            self.method_info = ttk.Label(run, text="", style="Muted.TLabel", wraplength=640)
            self.method_info.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
            for var in (self.method_var, self.proton_var):
                var.trace_add("write", lambda *_: (self._update_method_info(), self._save_soon()))

        opts = ttk.LabelFrame(tab, text="Client options", padding=12)
        opts.grid(row=row, column=0, sticky="ew", pady=(12, 0))
        ttk.Label(opts, text="Ship update rate (Hz)").grid(row=0, column=0, sticky="w")
        self.send_hz_var = tk.StringVar(value=str(self.prefs.get("send_hz", 30)))
        ttk.Spinbox(opts, from_=15, to=60, increment=5, width=6, textvariable=self.send_hz_var).grid(
            row=0, column=1, sticky="w", padx=10)
        ttk.Label(opts, text="How often your ship reports its position. 30 is smooth on a LAN; 60 is smoother still.",
                  style="Muted.TLabel").grid(row=0, column=2, sticky="w")
        self.countdown_var = tk.BooleanVar(value=bool(self.prefs.get("launch_countdown", True)))
        ttk.Checkbutton(opts, text="Show the “Launching in N” countdown in the hangar",
                        variable=self.countdown_var).grid(row=1, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.close_var = tk.BooleanVar(value=bool(self.prefs.get("close_on_launch", False)))
        ttk.Checkbutton(opts, text="Close the launcher once the game starts",
                        variable=self.close_var).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(opts, text="View distance").grid(row=4, column=0, sticky="w", pady=(12, 0))
        self.view_far_var = tk.StringVar(value=VIEW_FAR_LABELS.get(self.prefs.get("view_far", 20000), "20 km"))
        ttk.Combobox(opts, textvariable=self.view_far_var, values=list(VIEW_FAR_LABELS.values()),
                     state="readonly", width=12).grid(row=4, column=1, sticky="w", padx=10, pady=(12, 0))
        ttk.Label(opts, style="Muted.TLabel", text="How far away things are drawn. The original game "
                                                   "drew 8 km.").grid(row=4, column=2, sticky="w", pady=(12, 0))
        self.focus_var = tk.BooleanVar(value=bool(self.prefs.get("ui_keep_focus", False)))
        ttk.Checkbutton(opts, text="Keep the HUD and chat updating when the game window isn't focused "
                                   "(experimental)", variable=self.focus_var).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(opts, text="Player name").grid(row=3, column=0, sticky="w", pady=(12, 0))
        self.name_var = tk.StringVar(value=self.prefs.get("player_name", ""))
        ttk.Entry(opts, textvariable=self.name_var, width=22).grid(row=3, column=1, sticky="w", padx=10, pady=(12, 0))
        account = steam.steam_account()
        persona = f" ({account.persona})" if account and account.persona else ""
        ttk.Label(opts, style="Muted.TLabel", text=f"Blank = your Steam name{persona}. "
                                                   "A name the host sets for you wins.").grid(
            row=3, column=2, sticky="w", pady=(12, 0))
        for var in (self.send_hz_var, self.countdown_var, self.close_var, self.name_var,
                    self.view_far_var, self.focus_var):
            var.trace_add("write", lambda *_: self._save_soon())

        ttk.Label(tab, text=f"Settings are saved automatically to {os.path.join(settings.config_dir(), client.SETTINGS_FILE)}",
                  style="Muted.TLabel").grid(row=row + 1, column=0, sticky="w", pady=(14, 0))
        if sys.platform != "win32":
            self._update_method_info()

    def _build_host(self):
        tab = ttk.Frame(self.nb, padding=(2, 12))
        self.nb.add(tab, text="Host a server")
        tab.columnconfigure(0, weight=1)
        ttk.Label(tab, style="Big.TLabel", text="Run a server for your friends").grid(row=0, column=0, sticky="w")
        ttk.Label(tab, wraplength=820, text=(
            "Hosting uses the Server Manager, a separate program: the servers keep running when you close this "
            "launcher, and you can still play on your own server from the Play tab. Everyone who joins needs "
            "their own copy of Moon Breakers and this launcher.")).grid(row=1, column=0, sticky="w", pady=(6, 14))

        panel = ttk.Frame(tab, style="Panel.TFrame", padding=16)
        panel.grid(row=2, column=0, sticky="ew")
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="Friends add this address to their server list:", style="PanelMuted.TLabel").grid(
            row=0, column=0, sticky="w")
        self.lan_ip = server.detect_lan_ip()
        ttk.Label(panel, text=self.lan_ip, style="Address.TLabel").grid(row=1, column=0, sticky="w", pady=(4, 4))
        ttk.Button(panel, text="Copy", command=lambda: self._copy(self.lan_ip)).grid(row=1, column=1, sticky="e")
        self.local_label = ttk.Label(panel, text="Checking for a server on this computer…", style="PanelMuted.TLabel")
        self.local_label.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(tab)
        buttons.grid(row=3, column=0, sticky="w", pady=(14, 0))
        ttk.Button(buttons, text="Open Server Manager", command=self.open_server_manager).pack(side="left")
        ttk.Button(buttons, text="Add this computer to my servers", command=self.add_local_server).pack(
            side="left", padx=(8, 0))
        ttk.Label(tab, style="Muted.TLabel", wraplength=820, text=(
            "Friends can't connect? Allow incoming TCP on ports 8080, 9090, 9091, 9092 and 9093 in this computer's "
            "firewall (Linux with ufw: sudo ufw allow 8080,9090:9093/tcp).")).grid(row=4, column=0, sticky="w", pady=(16, 0))

    def _build_log(self):
        tab = ttk.Frame(self.nb, padding=(0, 12))
        self.nb.add(tab, text="Log")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)
        frame, self.log_text = scrolled_text(tab)
        frame.grid(row=0, column=0, sticky="nsew")
        buttons = ttk.Frame(tab)
        buttons.grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Button(buttons, text="Open game log", command=lambda: open_path(game_log_path())).pack(side="left")
        ttk.Button(buttons, text="Open settings folder",
                   command=lambda: open_path(settings.config_dir())).pack(side="left", padx=(8, 0))

    def _build_footer(self, parent):
        bar = ttk.Frame(parent, padding=(16, 12))
        bar.pack(fill="x")
        self.play_btn = ttk.Button(bar, text="PLAY", style="Accent.TButton", command=self.play)
        self.play_btn.pack(side="right")
        info = ttk.Frame(bar)
        info.pack(side="left", fill="x", expand=True)
        self.target_label = ttk.Label(info, text="", style="Big.TLabel")
        self.target_label.pack(anchor="w")
        self.status_label = ttk.Label(info, text="Ready", style="Muted.TLabel")
        self.status_label.pack(anchor="w")

    # ── servers ───────────────────────────────────────────────────────────────
    def servers(self):
        return self.prefs.setdefault("servers", [])

    def selected(self):
        sel = self.tree.selection()
        if not sel:
            return None
        idx = int(sel[0])
        return self.servers()[idx] if idx < len(self.servers()) else None

    def render_servers(self):
        self.tree.delete(*self.tree.get_children())
        for i, entry in enumerate(self.servers()):
            self.tree.insert("", "end", iid=str(i), values=self._row(entry), tags=self._tags(entry))
        last = self.prefs.get("last_server")
        pick = next((str(i) for i, e in enumerate(self.servers()) if e.get("address") == last), None)
        if pick is None and self.servers():
            pick = "0"
        if pick is not None:
            self.tree.selection_set(pick)
            self.tree.see(pick)
        self._on_select()

    def _row(self, entry):
        st = self.statuses.get(entry["address"])
        if st is None:
            return entry["name"], "…  checking", "", "", entry["address"]
        if not st.online:
            return entry["name"], "○  Offline", "—", "—", entry["address"]
        players = str(st.info.get("players_online", 0)) if st.info else "?"
        return entry["name"], "●  Online", players, f"{st.ping_ms:.0f} ms", entry["address"]

    def _tags(self, entry):
        st = self.statuses.get(entry["address"])
        return ("offline",) if st is not None and not st.online else ()

    def _on_select(self):
        entry = self.selected()
        if entry:
            self.prefs["last_server"] = entry["address"]
            self._save_soon()
        self._show_details(entry)

    def _show_details(self, entry):
        for w in self.details.winfo_children():
            w.destroy()
        wrap = 280
        if entry is None:
            self.target_label.configure(text="No server selected")
            ttk.Label(self.details, text="Add a server to get started.", style="PanelMuted.TLabel",
                      wraplength=wrap).pack(anchor="w")
            return
        self.target_label.configure(text=entry["name"])
        st = self.statuses.get(entry["address"])
        ttk.Label(self.details, text=entry["name"], style="PanelTitle.TLabel", wraplength=wrap).pack(anchor="w")
        ttk.Label(self.details, text=entry["address"], style="PanelMuted.TLabel").pack(anchor="w", pady=(0, 10))
        if st is None:
            ttk.Label(self.details, text="Checking…", style="PanelMuted.TLabel").pack(anchor="w")
            return
        if not st.online:
            ttk.Label(self.details, text="Not reachable", style="PanelBad.TLabel").pack(anchor="w")
            ttk.Label(self.details, text=st.error, style="PanelMuted.TLabel", wraplength=wrap).pack(anchor="w", pady=(2, 0))
            ttk.Label(self.details, style="PanelMuted.TLabel", wraplength=wrap, text=(
                "Check the address, that the host's Server Manager shows Running, and the host's firewall.")).pack(
                anchor="w", pady=(10, 0))
            return
        if not st.info:
            ttk.Label(self.details, text=f"Online · {st.ping_ms:.0f} ms", style="PanelOk.TLabel").pack(anchor="w")
            ttk.Label(self.details, text="This server doesn't report game details (older server version).",
                      style="PanelMuted.TLabel", wraplength=wrap).pack(anchor="w", pady=(4, 0))
            return
        info = st.info
        if info.get("name") and info["name"] != entry["name"]:
            ttk.Label(self.details, text=f"Calls itself “{info['name']}”", style="PanelMuted.TLabel",
                      wraplength=wrap).pack(anchor="w")
        if info.get("motd"):
            ttk.Label(self.details, text=info["motd"], style="Panel.TLabel", wraplength=wrap).pack(anchor="w", pady=(4, 8))
        ttk.Label(self.details, text=f"Online · {st.ping_ms:.0f} ms · {info.get('players_online', 0)} playing",
                  style="PanelOk.TLabel").pack(anchor="w", pady=(0, 10))
        if client.needs_update(info):
            ttk.Label(self.details, style="PanelBad.TLabel", wraplength=wrap, text=(
                f"This server wants launcher {info['launcher']['min_version']} or newer (you have {VERSION}). "
                "Update your copy of the launcher.")).pack(anchor="w", pady=(0, 10))
        for mode in info.get("modes", []):
            ttk.Label(self.details, text=mode.get("name", "?"), style="Panel.TLabel",
                      font=self.fonts["bold"]).pack(anchor="w", pady=(6, 0))
            if mode.get("online"):
                players = mode.get("players") or []
                line = " · ".join(x for x in (mode.get("phase"), mode.get("level"),
                                              f"{len(players)} player{'s' if len(players) != 1 else ''}") if x)
                ttk.Label(self.details, text=line, style="PanelMuted.TLabel", wraplength=wrap).pack(anchor="w")
                if players:
                    ttk.Label(self.details, text=", ".join(players), style="Panel.TLabel", wraplength=wrap).pack(anchor="w")
            else:
                ttk.Label(self.details, text="not running", style="PanelBad.TLabel").pack(anchor="w")
        ttk.Label(self.details, style="PanelMuted.TLabel", wraplength=wrap, text=(
            "In game: Play → pick one of these as your region → Matchmake.")).pack(anchor="w", pady=(14, 0))

    def add_server(self):
        dlg = ServerDialog(self.root, "Add server")
        if dlg.result:
            self.servers().append(dlg.result)
            self.prefs["last_server"] = dlg.result["address"]
            self._changed_servers(dlg.result["address"])

    def edit_server(self):
        entry = self.selected()
        if not entry:
            return
        dlg = ServerDialog(self.root, "Edit server", entry)
        if dlg.result:
            entry.update(dlg.result)
            self.prefs["last_server"] = entry["address"]
            self._changed_servers(entry["address"])

    def remove_server(self):
        entry = self.selected()
        if entry and messagebox.askyesno("Remove server", f"Remove “{entry['name']}” from your list?", parent=self.root):
            self.servers().remove(entry)
            self._changed_servers()

    def add_local_server(self):
        port = server.load_settings().get("ubernet_port", 8080)
        address = "localhost" if int(port) == 8080 else f"localhost:{port}"
        if not any(e["address"] == address for e in self.servers()):
            self.servers().insert(0, {"name": "This computer", "address": address})
        self.prefs["last_server"] = address
        self._changed_servers(address)
        self.nb.select(0)

    def _changed_servers(self, refresh=None):
        self._save_now()
        self.render_servers()
        if refresh:
            self._refresh(refresh)

    def refresh_all(self):
        for entry in self.servers():
            self._refresh(entry["address"])
        self._refresh_local()

    def _refresh(self, address):
        if address in self.inflight:
            return
        self.inflight.add(address)
        threading.Thread(target=lambda: self.ui(self._got_status, address, client.query_server(address)),
                         daemon=True).start()

    def _got_status(self, address, st):
        self.inflight.discard(address)
        self.statuses[address] = st
        for iid in self.tree.get_children():
            entry = self.servers()[int(iid)]
            if entry["address"] == address:
                self.tree.item(iid, values=self._row(entry), tags=self._tags(entry))
        entry = self.selected()
        if entry and entry["address"] == address:
            self._show_details(entry)

    def _refresh_local(self):
        port = server.load_settings().get("ubernet_port", 8080)

        def work():
            st = client.query_server(f"localhost:{port}", timeout=1.5)
            self.ui(self._got_local, st)
        threading.Thread(target=work, daemon=True).start()

    def _got_local(self, st):
        if self.local_label is None:
            return
        if st.online:
            name = (st.info or {}).get("name", "a server")
            self.local_label.configure(text=f"●  {name} is running on this computer.", style="PanelOk.TLabel")
        else:
            self.local_label.configure(text="No server is running on this computer right now.",
                                       style="PanelMuted.TLabel")

    def _periodic(self):
        self.refresh_all()
        self.root.after(REFRESH_MS, self._periodic)

    # ── settings ──────────────────────────────────────────────────────────────
    def browse_game_dir(self):
        path = filedialog.askdirectory(parent=self.root, title="Choose the Moon Breakers folder",
                                       initialdir=self.game_dir_var.get() or os.path.expanduser("~"))
        if path:
            self.game_dir_var.set(path)

    def detect_game_dir(self, quiet=False):
        dirs = steam.find_game_dirs()
        if dirs:
            self.game_dir_var.set(dirs[0])
            self.log(f"Found Moon Breakers at {dirs[0]}")
        elif not quiet:
            messagebox.showinfo("Moon Breakers not found", (
                "Couldn't find Moon Breakers in your Steam libraries. If it's installed, choose its folder with "
                "Browse… — it's …/steamapps/common/Moon Breakers."), parent=self.root)

    def _game_dir_changed(self):
        self._update_game_status()
        if hasattr(self, "method_info"):
            self._update_method_info()          # auto method depends on the game's Proton prefix
        self._save_soon()

    def _update_game_status(self):
        path = self.game_dir_var.get().strip()
        if not path:
            self.game_status.configure(text="✗  Not set — click Find in Steam, or Browse… to the install folder.",
                                       style="Error.TLabel")
        elif steam.is_game_dir(path):
            self.game_status.configure(text="✓  Moon Breakers install found", style="Ok.TLabel")
        else:
            self.game_status.configure(text="✗  That folder doesn't contain Moon Breakers (mb_debug.exe and media/).",
                                       style="Error.TLabel")

    def _update_method_info(self):
        prefs = self._collect(copy.deepcopy(self.prefs))
        try:
            method = client.resolve_method(prefs)
        except client.LaunchError as e:
            self.method_info.configure(text=str(e), style="Error.TLabel")
            return
        desc = client.LAUNCH_METHODS.get(method, method)
        if method in ("proton", "protontricks"):
            build = steam.pick_proton(prefs.get("proton", ""))
            if build is None and method == "proton":
                self.method_info.configure(text="No Proton build found — install one through Steam.",
                                           style="Error.TLabel")
                return
            if build is not None:
                desc += f" · {build.name}"
        self.method_info.configure(text=f"Will launch with: {desc}", style="Muted.TLabel")

    def _collect(self, prefs):
        prefs["game_dir"] = self.game_dir_var.get().strip()
        if sys.platform != "win32":
            labels = {v: k for k, v in client.LAUNCH_METHODS.items()}
            prefs["launch_method"] = labels.get(self.method_var.get(), "auto")
            prefs["proton"] = "" if self.proton_var.get() == AUTO_PROTON else self.proton_var.get()
        try:
            prefs["send_hz"] = max(5, min(120, int(float(self.send_hz_var.get()))))
        except (ValueError, tk.TclError):
            prefs["send_hz"] = 30
        prefs["launch_countdown"] = bool(self.countdown_var.get())
        prefs["close_on_launch"] = bool(self.close_var.get())
        prefs["player_name"] = " ".join(self.name_var.get().split())[:32]
        prefs["view_far"] = next((k for k, v in VIEW_FAR_LABELS.items() if v == self.view_far_var.get()), 20000)
        prefs["ui_keep_focus"] = bool(self.focus_var.get())
        return prefs

    def _save_soon(self):
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(600, self._save_now)

    def _save_now(self):
        self._save_job = None
        try:
            client.save_settings(self._collect(self.prefs))
        except OSError as e:
            self.log(f"Couldn't save settings: {e}")

    # ── hosting ───────────────────────────────────────────────────────────────
    def open_server_manager(self):
        if getattr(sys, "frozen", False):
            messagebox.showinfo("Hosting needs Python", (
                "This launcher build can join servers but not host them. To host, install Python 3 and run "
                "src/server_manager.py from the Moon Breakers LAN folder."), parent=self.root)
            return
        python = sys.executable
        kwargs = {}
        if os.name == "nt":
            pythonw = os.path.join(os.path.dirname(python), "pythonw.exe")
            python = pythonw if os.path.isfile(pythonw) else python
            kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([python, os.path.join(SRC, "server_manager.py")], cwd=ROOT, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
        self.set_status("Server Manager opened in its own window.")
        self.root.after(8000, self._refresh_local)

    # ── play ──────────────────────────────────────────────────────────────────
    def play(self):
        if str(self.play_btn.cget("state")) == "disabled":
            return
        entry = self.selected()
        if not entry:
            messagebox.showinfo("Pick a server", "Select a server first (or add one).", parent=self.root)
            return
        self._save_now()
        self.play_btn.configure(state="disabled")
        self.set_status(f"Connecting to {entry['name']}…")
        threading.Thread(target=self._play_worker, args=(dict(entry), copy.deepcopy(self.prefs)), daemon=True).start()

    def _play_worker(self, entry, prefs):
        try:
            game_dir = prefs.get("game_dir", "")
            if not steam.is_game_dir(game_dir):
                raise client.LaunchError("Moon Breakers isn't set up yet: choose its install folder in Settings.")
            try:
                url = client.server_url(entry["address"])
            except ValueError as e:
                raise client.LaunchError(str(e)) from e
            st = client.query_server(entry["address"])
            self.ui(self._got_status, entry["address"], st)
            if not st.online and not self._ask("Server not responding", (
                    f"{entry['name']} isn't answering ({st.error}).\n\nStart the game anyway?")):
                self.ui(self._play_done, "Cancelled")
                return
            if st.info and not any(m.get("online") for m in st.info.get("modes", [])):
                self.log("Warning: the server is up but none of its game modes are running.")
            if client.needs_update(st.info) and not self._ask("Launcher update recommended", (
                    f"{entry['name']} wants launcher {st.info['launcher']['min_version']} or newer; this is "
                    f"{VERSION}. Things may break until you update.\n\nPlay anyway?")):
                self.ui(self._play_done, "Cancelled")
                return
            shown = client.announce_name(entry["address"], prefs, st.info)
            if shown:
                self.log(f"{entry['name']} will show you as “{shown}”.")
            self.ui(self.set_status, "Preparing the game…")
            client.ensure_steam_appid(game_dir)
            exe, rebuilt = client.ensure_client(game_dir, url, client.patch_options(prefs, st.info),
                                                log=lambda m: self.log(m))
            if rebuilt:
                self.log(f"Patched client ready: {exe}")
            proc, desc = client.launch(prefs, game_dir, exe, game_log_path())
            self.log(f"Started Moon Breakers with {desc} (pid {proc.pid}) → {url}")
            self.ui(self._launched, entry, proc)
        except client.LaunchError as e:
            self.log(f"Can't start: {e}")
            self.ui(self._play_failed, str(e))
        except Exception as e:                                       # a bug: show it rather than hang
            self.log(traceback.format_exc())
            self.ui(self._play_failed, f"Unexpected error: {e}")

    def _ask(self, title, message):
        done, box = threading.Event(), {}

        def ask():
            box["answer"] = messagebox.askyesno(title, message, parent=self.root)
            done.set()
        self.ui(ask)
        done.wait()
        return box.get("answer", False)

    def _launched(self, entry, proc):
        self._play_done(f"Game started — joining {entry['name']}. In game: Play → Matchmake.")
        started = time.time()
        threading.Thread(target=lambda: self.ui(self._game_exited, proc.wait(), time.time() - started),
                         daemon=True).start()
        if self.prefs.get("close_on_launch"):
            self.root.after(1500, self._close_after_launch)

    def _close_after_launch(self):
        if self.shell is not None:
            self.shell.close_after_launch()     # keeps a hosted server alive
        else:
            self.close()

    def _game_exited(self, code, elapsed):
        if elapsed < 20 and code != 0:
            self.set_status("The game closed right away — see the Log tab.")
            try:
                with open(game_log_path(), encoding="utf-8", errors="replace") as fh:
                    tail = fh.readlines()[-25:]
                self.log("Game output (last lines):\n" + "".join(tail))
            except OSError:
                pass
        else:
            self.set_status(f"Game closed (exit code {code}).")

    def _play_failed(self, message):
        self._play_done("Couldn't start the game.")
        messagebox.showerror("Can't start Moon Breakers", message, parent=self.root)

    def _play_done(self, status):
        self.play_btn.configure(state="normal")
        self.set_status(status)

    # ── misc ──────────────────────────────────────────────────────────────────
    def set_status(self, text):
        self.status_label.configure(text=text)

    def log(self, message):
        line = f"[{time.strftime('%H:%M:%S')}] {message}\n"
        if threading.current_thread() is threading.main_thread():
            append_text(self.log_text, line, max_lines=5000)
        else:
            self.ui(append_text, self.log_text, line, 5000)

    def _copy(self, text):
        copy_to_clipboard(self.root, text)
        self.set_status(f"Copied {text}")

    def close(self):
        if self.shell is not None:
            self.shell.close()
            return
        self._save_now()
        self.root.destroy()


def run():
    enable_dpi_awareness()
    root = tk.Tk(className="MoonBreakersLauncher")
    LauncherApp(root)
    root.mainloop()

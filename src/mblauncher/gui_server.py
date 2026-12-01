"""Server Manager window: start/stop the stubs, settings, players, logs."""
import os
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import VERSION, server, settings, steam
from .gui_common import (C, Dispatcher, Header, ScrollFrame, append_text, apply_theme, copy_to_clipboard,
                         enable_dpi_awareness, open_path, scrolled_text, set_text)

AUTO_IP = "Automatic"
STATE_TEXT = {"running": "●  Running", "restarting": "◌  Restarting", "crashed": "✕  Crashed", "stopped": "○  Stopped"}
TEAM_NAMES = {0: "Government", 1: "Pirates"}
KEEP = "(keep)"


def _fmt_uptime(secs):
    secs = int(secs)
    if secs <= 0:
        return ""
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


def _fmt_clock(secs):
    secs = max(0, int(secs or 0))
    return f"{secs // 60}:{secs % 60:02d}"


def _api_error(e):
    return str(getattr(e, "message", e))


class FormDialog(simpledialog.Dialog):
    """A small modal form: fields = [(key, label, choices or None, default)]; .values = {key: text} or None."""

    def __init__(self, parent, title, fields):
        self.fields, self.values = fields, None
        super().__init__(parent, title)

    def body(self, master):
        self.vars, first = {}, None
        for row, (key, label, choices, default) in enumerate(self.fields):
            ttk.Label(master, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
            var = tk.StringVar(value="" if default is None else str(default))
            widget = (ttk.Combobox(master, textvariable=var, values=choices, width=24) if choices
                      else ttk.Entry(master, textvariable=var, width=26))
            widget.grid(row=row, column=1, sticky="ew", pady=4)
            self.vars[key] = var
            first = first or widget
        return first

    def apply(self):
        self.values = {key: var.get().strip() for key, var in self.vars.items()}


class ServerManagerApp:
    """The host side. Standalone it owns `root` with one tab strip. Inside the combined window
    (gui_shell) the controls + Overview / Settings / Logs build into `host` (the HOST page) and
    Players / Live match / Live settings into `admin` (the ADMIN page); `shell` owns closing."""

    def __init__(self, root, cfg_path=None, host=None, admin=None, shell=None):
        self.root, self.cfg_path, self.shell = root, cfg_path, shell
        self.cfg = server.load_settings(cfg_path)
        self.sup = None
        self.busy = False
        self.ui = Dispatcher(root)
        self.log_key = "ubernet"
        self._pending, self._pending_lock = [], threading.Lock()
        self._ticks = 0
        if shell is None:
            self.fonts = apply_theme(root)
            root.title("Moon Breakers Server Manager")
            root.geometry("1080x800")
            root.minsize(900, 620)
            Header(root, "MOON BREAKERS", f"Server manager  ·  v{VERSION}", self.fonts).pack(fill="x")
        else:
            self.fonts = shell.fonts
        host = host or root
        self._build_controls(host)
        self.nb = ttk.Notebook(host)
        self.nb.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        if admin is not None:
            self.anb = ttk.Notebook(admin)       # the admin tabs get their own strip
            self.anb.pack(fill="both", expand=True, padx=14, pady=(12, 14))
        else:
            self.anb = self.nb
        self._build_overview()
        self._build_settings()
        self._build_players()
        self._build_match()
        self._build_live_settings()
        self._build_logs()
        self._load_form(self.cfg)
        self._refresh_join()
        self._tick()
        if shell is None:
            root.protocol("WM_DELETE_WINDOW", self.close)

    # ── layout ────────────────────────────────────────────────────────────────
    def _build_controls(self, parent):
        bar = ttk.Frame(parent, padding=(14, 12))
        bar.pack(fill="x")
        self.start_btn = ttk.Button(bar, text="START", style="Accent.TButton", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(10, 0))
        self.restart_btn = ttk.Button(bar, text="Restart", command=self.restart, state="disabled")
        self.restart_btn.pack(side="left", padx=(8, 0))
        info = ttk.Frame(bar)
        info.pack(side="left", padx=(18, 0))
        self.state_label = ttk.Label(info, text="○  Stopped", style="Big.TLabel")
        self.state_label.pack(anchor="w")
        self.state_detail = ttk.Label(info, text="Press Start to run the server.", style="Muted.TLabel")
        self.state_detail.pack(anchor="w")

    def _build_overview(self):
        tab = ttk.Frame(self.nb, padding=(0, 12))
        self.nb.add(tab, text="Overview")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)

        join = ttk.Frame(tab, style="Panel.TFrame", padding=16)
        join.grid(row=0, column=0, sticky="ew")
        join.columnconfigure(0, weight=1)
        ttk.Label(join, text="Players add this address in their launcher:", style="PanelMuted.TLabel").grid(
            row=0, column=0, sticky="w")
        self.join_label = ttk.Label(join, text="", style="Address.TLabel")
        self.join_label.grid(row=1, column=0, sticky="w", pady=(2, 2))
        ttk.Button(join, text="Copy", command=lambda: self._copy(self.join_label.cget("text"))).grid(
            row=1, column=1, sticky="e")
        self.join_hint = ttk.Label(join, text="", style="PanelMuted.TLabel", wraplength=880)
        self.join_hint.grid(row=2, column=0, columnspan=2, sticky="w")

        ttk.Label(tab, text="Services", style="Big.TLabel").grid(row=1, column=0, sticky="w", pady=(14, 6))
        cols = (("label", "Service", 250, "w"), ("port", "Port", 70, "center"), ("state", "State", 120, "w"),
                ("pid", "PID", 80, "center"), ("uptime", "Uptime", 90, "center"),
                ("restarts", "Restarts", 80, "center"), ("info", "Now", 280, "w"))
        self.proc_tree = ttk.Treeview(tab, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        for key, label, width, anchor in cols:
            self.proc_tree.heading(key, text=label, anchor=anchor)
            self.proc_tree.column(key, width=width, anchor=anchor, stretch=key in ("label", "info"))
        for tag, colour in (("running", C["fg"]), ("restarting", C["warn"]), ("crashed", C["bad"]), ("stopped", C["muted"])):
            self.proc_tree.tag_configure(tag, foreground=colour)
        self.proc_tree.grid(row=2, column=0, sticky="nsew")
        self.proc_tree.bind("<Double-1>", lambda _e: self._show_log_for_selected())
        ttk.Label(tab, style="Muted.TLabel", wraplength=900, text=(
            "Players can't connect? Open the ports above for incoming TCP in this computer's firewall "
            "(Linux with ufw: sudo ufw allow 8080,9090:9093/tcp; Windows: allow Python when it asks). "
            "Double-click a service to see its output.")).grid(row=3, column=0, sticky="w", pady=(10, 0))

    def _build_settings(self):
        tab = ttk.Frame(self.nb, padding=(2, 12))
        self.nb.add(tab, text="Settings")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)
        scroll = ScrollFrame(tab)
        scroll.grid(row=0, column=0, sticky="nsew")
        outer = scroll.inner
        outer.configure(padding=(0, 0, 12, 0))
        outer.columnconfigure(0, weight=1)
        outer.columnconfigure(1, weight=1)
        v = self.vars = {}

        general = ttk.LabelFrame(outer, text="Server", padding=12)
        general.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        general.columnconfigure(1, weight=1)
        v["name"], v["motd"] = tk.StringVar(), tk.StringVar()
        self._field(general, 0, "Name", ttk.Entry(general, textvariable=v["name"]))
        self._field(general, 1, "Message of the day", ttk.Entry(general, textvariable=v["motd"]))
        v["advertise_ip"] = tk.StringVar()
        self._field(general, 2, "Address to advertise",
                    ttk.Combobox(general, textvariable=v["advertise_ip"], values=[AUTO_IP] + server.local_ipv4s()))
        ttk.Label(general, text=f"Automatic = {server.detect_lan_ip()}. Clients connect to this address for matches.",
                  style="Muted.TLabel", wraplength=380).grid(row=3, column=0, columnspan=2, sticky="w")
        v["ubernet_port"], v["websocket_port"] = tk.StringVar(), tk.StringVar()
        self._field(general, 4, "UberNet port", ttk.Entry(general, textvariable=v["ubernet_port"], width=8), sticky="w")
        self._field(general, 5, "WebSocket port", ttk.Entry(general, textvariable=v["websocket_port"], width=8), sticky="w")

        modes = ttk.LabelFrame(outer, text="Game modes (one game server each)", padding=12)
        modes.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        ttk.Label(modes, text="Port", style="Muted.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 0))
        for i, m in enumerate(server.MODES, 1):
            v[f"mode_{m['key']}"] = tk.BooleanVar()
            v[f"port_{m['key']}"] = tk.StringVar()
            ttk.Checkbutton(modes, text=m["name"], variable=v[f"mode_{m['key']}"]).grid(row=i, column=0, sticky="w", pady=4)
            ttk.Entry(modes, textvariable=v[f"port_{m['key']}"], width=8).grid(row=i, column=1, sticky="w", padx=(12, 0))
        ttk.Label(modes, style="Muted.TLabel", wraplength=380, text=(
            "Each mode shows up in game as a region. Matches still rotate modes through the lobby vote.")).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        gameplay = ttk.LabelFrame(outer, text="Matches", padding=12)
        gameplay.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(12, 0))
        v["match_minutes"], v["lobby_seconds"] = tk.StringVar(), tk.StringVar()
        self._field(gameplay, 0, "Match length (minutes, 0 = none)",
                    ttk.Spinbox(gameplay, from_=0, to=120, increment=5, width=6, textvariable=v["match_minutes"]), sticky="w")
        self._field(gameplay, 1, "Lobby time (seconds)",
                    ttk.Spinbox(gameplay, from_=10, to=600, increment=10, width=6, textvariable=v["lobby_seconds"]), sticky="w")
        v["wave_seconds"] = tk.StringVar()
        self._field(gameplay, 2, "Launch wave (seconds, 0 = launch on pick)",
                    ttk.Spinbox(gameplay, from_=0, to=120, increment=5, width=6, textvariable=v["wave_seconds"]), sticky="w")
        for row, (key, text) in enumerate((("target_dummies", "Target dummies to shoot at"),
                                           ("rematch", "Start a new lobby after each match"),
                                           ("auto_restart", "Restart a service automatically if it crashes")), 3):
            v[key] = tk.BooleanVar()
            ttk.Checkbutton(gameplay, text=text, variable=v[key]).grid(row=row, column=0, columnspan=2, sticky="w", pady=3)

        files = ttk.LabelFrame(outer, text="Folders", padding=12)
        files.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(12, 0))
        files.columnconfigure(1, weight=1)
        v["game_dir"], v["data_dir"] = tk.StringVar(), tk.StringVar()
        self._field(files, 0, "Game folder", ttk.Entry(files, textvariable=v["game_dir"]))
        gbtn = ttk.Frame(files)
        gbtn.grid(row=1, column=1, sticky="w")
        ttk.Button(gbtn, text="Browse…", command=lambda: self._browse("game_dir")).pack(side="left")
        ttk.Button(gbtn, text="Find in Steam", command=self._detect_game).pack(side="left", padx=(6, 0))
        self._field(files, 2, "Data folder", ttk.Entry(files, textvariable=v["data_dir"]))
        dbtn = ttk.Frame(files)
        dbtn.grid(row=3, column=1, sticky="w")
        ttk.Button(dbtn, text="Browse…", command=lambda: self._browse("data_dir")).pack(side="left")
        ttk.Button(dbtn, text="Open", command=lambda: open_path(server.data_dir(self._form_cfg()))).pack(
            side="left", padx=(6, 0))
        ttk.Label(files, style="Muted.TLabel", wraplength=380, text=(
            f"Game folder: ship specs are read from it (empty = find in Steam). Data folder: player database "
            f"and logs (empty = {server.data_dir({})}).")).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))

        adv = ttk.LabelFrame(outer, text="Advanced: extra server settings (KEY=VALUE per line, see gs_stub.py)", padding=12)
        adv.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(12, 0))
        adv.columnconfigure(0, weight=1)
        adv.rowconfigure(0, weight=1)
        frame, self.extra_text = scrolled_text(adv, height=5)
        self.extra_text.configure(state="normal", wrap="none")
        frame.grid(row=0, column=0, sticky="nsew")

        buttons = ttk.Frame(tab)
        buttons.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Save settings", command=self.save).pack(side="left")
        ttk.Button(buttons, text="Revert", command=lambda: self._load_form(self.cfg)).pack(side="left", padx=(8, 0))
        self.save_label = ttk.Label(buttons, text="", style="Muted.TLabel")
        self.save_label.pack(side="left", padx=(12, 0))

    def _field(self, parent, row, label, widget, sticky="ew"):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4, padx=(0, 10))
        widget.grid(row=row, column=1, sticky=sticky, pady=4)
        return widget

    def _build_players(self):
        tab = self.players_tab = ttk.Frame(self.anb, padding=(0, 12))
        self.anb.add(tab, text="Players")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)
        tab.rowconfigure(3, weight=2)

        ttk.Label(tab, text="Online now", style="Big.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 6))
        cols = (("player", "Player", 220), ("server", "Game server", 200), ("phase", "Phase", 120), ("level", "Level", 160))
        self.online_tree = ttk.Treeview(tab, columns=[c[0] for c in cols], show="headings", height=4)
        for key, label, width in cols:
            self.online_tree.heading(key, text=label, anchor="w")
            self.online_tree.column(key, width=width, anchor="w")
        self.online_tree.grid(row=1, column=0, sticky="nsew")

        head = ttk.Frame(tab)
        head.grid(row=2, column=0, sticky="ew", pady=(14, 6))
        ttk.Label(head, text="Everyone who has played here", style="Big.TLabel").pack(side="left")
        ttk.Button(head, text="Refresh", command=self.refresh_players).pack(side="right")
        cols = (("id", "#", 50, "center"), ("name", "Name", 220, "w"), ("steam", "Steam ID", 190, "w"),
                ("cred", "Cred", 90, "e"), ("seen", "Last seen", 150, "w"), ("flags", "", 90, "w"))
        self.player_tree = ttk.Treeview(tab, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        for key, label, width, anchor in cols:
            self.player_tree.heading(key, text=label, anchor=anchor)
            self.player_tree.column(key, width=width, anchor=anchor)
        self.player_tree.grid(row=3, column=0, sticky="nsew")
        actions = ttk.Frame(tab)
        actions.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        for text, cmd in (("Rename…", self.rename_player), ("Give Cred…", self.grant_cred),
                          ("Set balance…", self.set_balance), ("Give upgrade…", lambda: self._upgrade(True)),
                          ("Take upgrade…", lambda: self._upgrade(False)), ("Ban / unban", self.toggle_ban),
                          ("Notes…", self.edit_notes), ("Reset stats…", self.reset_stats)):
            ttk.Button(actions, text=text, command=cmd).pack(side="left", padx=(0, 8))
        self.players_note = ttk.Label(tab, text="", style="Muted.TLabel")
        self.players_note.grid(row=5, column=0, sticky="w", pady=(6, 0))
        self.anb.bind("<<NotebookTabChanged>>", lambda _e: self._tab_changed())

    def _build_match(self):
        tab = self.match_tab = ttk.Frame(self.anb, padding=(0, 12))
        self.anb.add(tab, text="Live match")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)
        self._match_busy = self._config_busy = False
        self._match_state = None

        top = ttk.Frame(tab)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="Game server").pack(side="left")
        self.match_mode = tk.StringVar(value=server.MODES[0]["name"])
        combo = ttk.Combobox(top, textvariable=self.match_mode, state="readonly", width=22,
                             values=[m["name"] for m in server.MODES])
        combo.pack(side="left", padx=(8, 0))
        combo.bind("<<ComboboxSelected>>", lambda _e: (self._match_refresh(), self._config_refresh()))
        ttk.Label(top, style="Muted.TLabel", text=(
            "Changes apply immediately; nothing here needs a server restart unless it says so.")).pack(
            side="left", padx=(14, 0))

        info = ttk.Frame(tab, style="Panel.TFrame", padding=12)
        info.grid(row=1, column=0, sticky="ew", pady=(10, 8))
        self.match_info = ttk.Label(info, text="Start the server to see and control live matches.",
                                    style="PanelMuted.TLabel", justify="left", wraplength=980)
        self.match_info.pack(anchor="w")

        cols = (("slot", "Slot", 50, "center"), ("name", "Player", 210, "w"), ("team", "Team", 100, "w"),
                ("state", "State", 90, "w"), ("hp", "Health", 110, "center"), ("kda", "K / D / A", 90, "center"),
                ("ship", "Ship", 150, "w"), ("bot", "Dummy", 90, "w"))
        self.match_tree = ttk.Treeview(tab, columns=[c[0] for c in cols], show="headings", selectmode="browse",
                                       height=7)
        for key, label, width, anchor in cols:
            self.match_tree.heading(key, text=label, anchor=anchor)
            self.match_tree.column(key, width=width, anchor=anchor, stretch=key == "name")
        self.match_tree.grid(row=2, column=0, sticky="nsew")

        def bar(row, title, buttons):
            frame = ttk.Frame(tab)
            frame.grid(row=row, column=0, sticky="ew", pady=(8, 0))
            ttk.Label(frame, text=title, width=10).pack(side="left")
            for text, cmd in buttons:
                ttk.Button(frame, text=text, command=cmd).pack(side="left", padx=(0, 6))
            return frame

        bar(3, "Match", (
            ("Start now", lambda: self._match_do("start the match", lambda c, m: c.match_start(m))),
            ("Government wins", lambda: self._match_end(0)), ("Pirates win", lambda: self._match_end(1)),
            ("End (leader wins)", lambda: self._match_end(None))))
        bar(4, "Flow", (
            ("Back to lobby…", self._match_lobby), ("Next mode / level…", self._match_next),
            ("Set clock…", self._match_clock), ("Set score…", self._match_score),
            ("Say to everyone…", self._match_say)))
        bar(5, "Selected", (
            ("Kill", self._player_kill), ("Set health…", self._player_hp), ("Set K/D/A…", self._player_stats),
            ("Kick…", self._player_kick)))
        dummies = bar(6, "Dummies", ())
        self.dummy_count = tk.StringVar(value="1")
        ttk.Spinbox(dummies, from_=1, to=20, width=4, textvariable=self.dummy_count).pack(side="left", padx=(0, 6))
        self.dummy_pattern = tk.StringVar(value="any pattern")
        ttk.Combobox(dummies, textvariable=self.dummy_pattern, state="readonly", width=12,
                     values=["any pattern", "parked", "strafe", "orbit"]).pack(side="left", padx=(0, 6))
        self.dummy_team = tk.StringVar(value="both teams")
        ttk.Combobox(dummies, textvariable=self.dummy_team, state="readonly", width=12,
                     values=["both teams", "Government", "Pirates"]).pack(side="left", padx=(0, 6))
        for text, cmd in (("Add", self._dummies_add), ("Remove selected", self._dummies_remove),
                          ("Remove all", self._dummies_clear)):
            ttk.Button(dummies, text=text, command=cmd).pack(side="left", padx=(0, 6))

        self.match_note = ttk.Label(tab, text="", style="Muted.TLabel")
        self.match_note.grid(row=7, column=0, sticky="w", pady=(8, 0))

    def _build_live_settings(self):
        tab = self.live_settings_tab = ttk.Frame(self.anb, padding=(0, 12))
        self.anb.add(tab, text="Live settings")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)
        top = ttk.Frame(tab)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(top, text="Game server").pack(side="left")
        combo = ttk.Combobox(top, textvariable=self.match_mode, state="readonly", width=22,
                             values=[m["name"] for m in server.MODES])
        combo.pack(side="left", padx=(8, 0))
        combo.bind("<<ComboboxSelected>>", lambda _e: (self._match_refresh(), self._config_refresh()))
        for text, cmd in (("Restart this game server…", self._mode_restart),
                          ("Revert all", lambda: self._config_revert(True)),
                          ("Revert selected", lambda: self._config_revert(False)),
                          ("Edit selected…", self._config_edit), ("Reload", self._config_refresh)):
            ttk.Button(top, text=text, command=cmd).pack(side="right", padx=(8, 0))
        cols = (("name", "Setting", 210, "w"), ("value", "Value", 90, "w"), ("default", "Default", 90, "w"),
                ("when", "Applies", 100, "w"), ("changed", "", 70, "w"), ("help", "What it does", 420, "w"))
        self.config_tree = ttk.Treeview(tab, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        for key, label, width, anchor in cols:
            self.config_tree.heading(key, text=label, anchor=anchor)
            self.config_tree.column(key, width=width, anchor=anchor, stretch=key == "help")
        self.config_tree.grid(row=1, column=0, sticky="nsew")
        self.config_tree.bind("<Double-1>", lambda _e: self._config_edit())
        ttk.Label(tab, style="Muted.TLabel", wraplength=1000, text=(
            "Double-click a setting to change it. “now” settings take effect immediately; “on restart” ones are kept "
            "and applied by Restart this game server (players on it reconnect after a few seconds; changed settings "
            "stay). Stopping and starting the whole server goes back to the Settings tab.")).grid(
            row=2, column=0, sticky="w", pady=(8, 0))
        self.config_note = ttk.Label(tab, text="", style="Muted.TLabel")
        self.config_note.grid(row=3, column=0, sticky="w", pady=(6, 0))

    def _build_logs(self):
        tab = self.logs_tab = ttk.Frame(self.nb, padding=(0, 12))
        self.nb.add(tab, text="Logs")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)
        top = ttk.Frame(tab)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(top, text="Service").pack(side="left")
        self.log_choice = tk.StringVar()
        self.log_combo = ttk.Combobox(top, textvariable=self.log_choice, state="readonly", width=34)
        self.log_combo.pack(side="left", padx=(8, 0))
        self.log_combo.bind("<<ComboboxSelected>>", lambda _e: self._select_log())
        ttk.Button(top, text="Open log folder", command=lambda: open_path(server.data_dir(self.cfg))).pack(side="right")
        frame, self.log_text = scrolled_text(tab)
        frame.grid(row=1, column=0, sticky="nsew")
        self._fill_log_choices()

    # ── settings form ─────────────────────────────────────────────────────────
    def _load_form(self, cfg):
        v = self.vars
        v["name"].set(cfg.get("name", ""))
        v["motd"].set(cfg.get("motd", ""))
        v["advertise_ip"].set(cfg.get("advertise_ip") or AUTO_IP)
        for key in ("ubernet_port", "websocket_port", "match_minutes", "lobby_seconds", "wave_seconds",
                    "game_dir", "data_dir"):
            v[key].set(str(cfg.get(key, "")))
        for m in server.MODES:
            mc = cfg["modes"].get(m["key"], {})
            v[f"mode_{m['key']}"].set(bool(mc.get("enabled")))
            v[f"port_{m['key']}"].set(str(mc.get("port", m["port"])))
        for key in ("target_dummies", "rematch", "auto_restart"):
            v[key].set(bool(cfg.get(key)))
        self.extra_text.delete("1.0", "end")
        self.extra_text.insert("1.0", cfg.get("extra_env", ""))
        self.save_label.configure(text="")

    def _form_cfg(self):
        v = self.vars

        def num(key):
            text = v[key].get().strip()
            try:
                return int(text)
            except ValueError:
                try:
                    return float(text)
                except ValueError:
                    return text
        ip = v["advertise_ip"].get().strip()
        cfg = settings.merge(self.cfg, {
            "name": v["name"].get().strip(), "motd": v["motd"].get().strip(),
            "advertise_ip": "" if ip in ("", AUTO_IP) else ip,
            "ubernet_port": num("ubernet_port"), "websocket_port": num("websocket_port"),
            "match_minutes": num("match_minutes"), "lobby_seconds": num("lobby_seconds"),
            "wave_seconds": num("wave_seconds"),
            "game_dir": v["game_dir"].get().strip(), "data_dir": v["data_dir"].get().strip(),
            "target_dummies": v["target_dummies"].get(), "rematch": v["rematch"].get(),
            "auto_restart": v["auto_restart"].get(),
            "extra_env": self.extra_text.get("1.0", "end").strip(),
        })
        cfg["modes"] = {m["key"]: {"enabled": v[f"mode_{m['key']}"].get(), "port": num(f"port_{m['key']}")}
                        for m in server.MODES}
        return cfg

    def save(self):
        cfg = self._form_cfg()
        errors = server.validate(cfg)
        if errors:
            messagebox.showerror("Settings need fixing", "\n".join(errors), parent=self.root)
            return None
        self.cfg = cfg
        path = server.save_settings(cfg, self.cfg_path)
        running = self.sup is not None and self.sup.running
        self.save_label.configure(text=f"Saved to {path}" + (" — restart the server to apply." if running else ""))
        self._refresh_join()
        self._fill_log_choices()
        return cfg

    def _browse(self, key):
        path = filedialog.askdirectory(parent=self.root, initialdir=self.vars[key].get() or os.path.expanduser("~"))
        if path:
            self.vars[key].set(path)

    def _detect_game(self):
        dirs = steam.find_game_dirs()
        if dirs:
            self.vars["game_dir"].set(dirs[0])
        else:
            messagebox.showinfo("Not found", "Moon Breakers wasn't found in your Steam libraries. Choose its folder "
                                             "with Browse…", parent=self.root)

    # ── server control ────────────────────────────────────────────────────────
    def start(self):
        if self.busy or (self.sup and self.sup.running):
            return
        cfg = self.save()
        if cfg is None:
            return
        self.sup = server.Supervisor(cfg, on_output=self._on_output)
        self._fill_log_choices()
        self._set_busy("Starting…")
        threading.Thread(target=self._start_worker, daemon=True).start()

    def _start_worker(self):
        try:
            self.sup.start()
            self.ui(self._after_start, None)
        except server.ServerError as e:
            self.ui(self._after_start, str(e))
        except Exception as e:
            self.ui(self._after_start, f"{e}\n\n{traceback.format_exc()}")

    def _after_start(self, error):
        self.busy = False
        if error:
            self.sup = None
            messagebox.showerror("Server didn't start", error, parent=self.root)
        self._update_controls()

    def stop(self):
        if self.busy or not (self.sup and self.sup.running):
            return
        self._set_busy("Stopping…")
        threading.Thread(target=lambda: (self.sup.stop(), self.ui(self._after_stop)), daemon=True).start()

    def _after_stop(self):
        self.busy = False
        self._update_controls()

    def restart(self):
        if self.busy or not (self.sup and self.sup.running):
            return
        self._set_busy("Restarting…")

        def work():
            self.sup.stop()
            self.ui(self._restart_start)
        threading.Thread(target=work, daemon=True).start()

    def _restart_start(self):
        self.busy = False
        self.start()

    def _set_busy(self, text):
        self.busy = True
        for btn in (self.start_btn, self.stop_btn, self.restart_btn):
            btn.configure(state="disabled")
        self.state_label.configure(text=text, style="Big.TLabel")

    def _update_controls(self):
        running = self.sup is not None and self.sup.running
        self.start_btn.configure(state="disabled" if running or self.busy else "normal")
        self.stop_btn.configure(state="normal" if running and not self.busy else "disabled")
        self.restart_btn.configure(state="normal" if running and not self.busy else "disabled")

    # ── periodic refresh ──────────────────────────────────────────────────────
    def _tick(self):
        self._flush_log()
        if self._ticks % 4 == 0:
            self._refresh_services()
        if self._ticks % 10 == 0:
            self._refresh_online()
        if self._ticks % 4 == 2 and self._match_tab_visible():
            self._match_refresh()
        self._ticks += 1
        self.root.after(250, self._tick)

    def _refresh_services(self):
        running = self.sup is not None and self.sup.running
        status = self.sup.game_status() if running else {}
        rows = self.sup.rows() if self.sup else [
            {"key": key, "label": label, "port": port, "state": "stopped", "pid": None, "uptime": 0,
             "restarts": 0, "exit_code": None} for key, label, port in self._preview()]
        existing = set(self.proc_tree.get_children())
        wanted = []
        for r in rows:
            st = status.get(r["port"])
            if st:
                n = len(st.get("players") or [])
                now = f"{st.get('phase', '')} · {st.get('mode_name', '')} · {n} player{'s' if n != 1 else ''}"
            elif r["key"] == "ubernet" and r["state"] == "running":
                now = "login, matchmaking, player data"
            elif r["state"] == "crashed" and r["exit_code"] is not None:
                now = f"exit code {r['exit_code']}"
            else:
                now = ""
            values = (r["label"], r["port"], STATE_TEXT.get(r["state"], r["state"]), r["pid"] or "",
                      _fmt_uptime(r["uptime"]), r["restarts"] or "", now)
            wanted.append(r["key"])
            if r["key"] in existing:
                self.proc_tree.item(r["key"], values=values, tags=(r["state"],))
            else:
                self.proc_tree.insert("", "end", iid=r["key"], values=values, tags=(r["state"],))
        for iid in existing - set(wanted):
            self.proc_tree.delete(iid)

        if self.busy:
            return
        self._update_controls()
        if running:
            bad = [r for r in rows if r["state"] != "running"]
            players = sum(len(s.get("players") or []) for s in status.values())
            self.state_label.configure(text="●  Running" if not bad else "◌  Running with problems")
            self.state_detail.configure(text=(f"{players} player{'s' if players != 1 else ''} online"
                                              if not bad else ", ".join(f"{r['label']}: {r['state']}" for r in bad)))
        else:
            self.state_label.configure(text="○  Stopped")
            self.state_detail.configure(text="Press Start to run the server.")

    def _preview(self):
        """(key, label, port) of the services the saved settings would start."""
        try:
            return ([("ubernet", server.UBERNET_LABEL, int(self.cfg["ubernet_port"]))]
                    + [(m["key"], m["name"], server.mode_port(self.cfg, m)) for m in server.enabled_modes(self.cfg)])
        except (ValueError, TypeError, KeyError):
            return []

    def _refresh_join(self):
        ip = self.cfg.get("advertise_ip") or server.detect_lan_ip()
        port = self.cfg.get("ubernet_port", 8080)
        self.join_label.configure(text=ip if str(port) == "8080" else f"{ip}:{port}")
        self.join_hint.configure(text=(
            "Players on this computer can use “localhost”. Everyone else needs this machine's LAN address and the "
            "ports below open; over the internet you'd need a VPN such as Tailscale or ZeroTier (the game has no NAT "
            "traversal)."))

    def _refresh_online(self):
        status = server.read_status(server.data_dir(self.cfg), [server.mode_port(self.cfg, m) for m in server.MODES])
        names = {server.mode_port(self.cfg, m): m["name"] for m in server.MODES}
        self.online_tree.delete(*self.online_tree.get_children())
        for port, st in sorted(status.items()):
            for player in st.get("players") or []:
                self.online_tree.insert("", "end", values=(player, names.get(port, port), st.get("phase", ""),
                                                           st.get("level", "")))

    def _admin_visible(self):
        return self.shell is None or self.shell.page == "admin"

    def _tab_changed(self):
        """Refresh whichever admin tab just came into view (tab switch, or the shell showing ADMIN)."""
        if not self._admin_visible():
            return
        current = self.anb.select()
        if current == str(self.players_tab):
            self.refresh_players()
        elif current == str(self.match_tab):
            self._match_refresh()
        elif current == str(self.live_settings_tab):
            self._config_refresh()

    def _match_tab_visible(self):
        return self._admin_visible() and self.anb.select() == str(self.match_tab)

    def _running(self):
        return self.sup is not None and self.sup.running

    # ── players ───────────────────────────────────────────────────────────────
    def _store(self):
        try:
            return server.open_player_store(self.cfg)
        except Exception as e:
            self.players_note.configure(text=f"Can't open the player database: {e}")
            return None

    def refresh_players(self):
        self._refresh_online()
        store = self._store()
        if store is None:
            return
        import mbdata
        try:
            players = [(p, store.balances(p.id)) for p in store.players()]
        finally:
            store.close()
        self.player_tree.delete(*self.player_tree.get_children())
        for p, bal in players:
            seen = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.last_seen_at)) if p.last_seen_at else ""
            flags = " ".join(f for f, on in (("admin", p.is_admin), ("banned", p.is_banned), ("2nd client", p.is_shadow)) if on)
            self.player_tree.insert("", "end", iid=str(p.id), values=(p.id, p.display_name, p.steam_id,
                                                                     bal.get(mbdata.CUR_CRED, 0), seen, flags))
        self.players_note.configure(text=f"{len(players)} players in {os.path.join(server.data_dir(self.cfg), 'moonbreakers.db')}")

    def _selected_player(self):
        sel = self.player_tree.selection()
        if not sel:
            messagebox.showinfo("Pick a player", "Select a player in the list first.", parent=self.root)
            return None
        return int(sel[0]), self.player_tree.item(sel[0], "values")[1]

    def _player_do(self, what, api_call, store_call):
        """A player edit: through the live admin API while the server runs (the game servers then show a
        rename and kick a ban), otherwise straight on the database file."""
        try:
            if self._running():
                api_call(server.api_client(self.cfg))
            else:
                store = self._store()
                if store is None:
                    return
                try:
                    store_call(store)
                finally:
                    store.close()
        except Exception as e:
            messagebox.showerror(f"Couldn't {what}", _api_error(e), parent=self.root)
            return
        self.refresh_players()

    def _ask_form(self, title, fields):
        return FormDialog(self.root, title, fields).values

    def rename_player(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        new = simpledialog.askstring("Rename player", f"New name for {name}:", initialvalue=name, parent=self.root)
        if not new or not new.strip():
            return
        new = new.strip()
        self._player_do("rename the player", lambda c: c.edit_player(pid, display_name=new),
                        lambda s: s.set_display_name(pid, new))

    def grant_cred(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        amount = simpledialog.askinteger("Give Cred", f"Cred to give {name} (negative takes it away):", parent=self.root)
        if not amount:
            return
        self._player_do("change Cred", lambda c: c.grant(pid, "CR", amount, "server manager"),
                        lambda s: s.grant(pid, "CR", amount, "server manager"))

    def set_balance(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        vals = self._ask_form(f"Set balance: {name}", [("currency", "Currency", ["CR", "H3"], "CR"),
                                                        ("value", "New balance", None, "")])
        if not vals:
            return
        try:
            value = int(vals["value"])
        except ValueError:
            messagebox.showerror("Set balance", "The balance must be a whole number.", parent=self.root)
            return
        cur = vals["currency"].upper()
        self._player_do("set the balance", lambda c: c.set_balance(pid, cur, value, "server manager"),
                        lambda s: s.set_balance(pid, cur, value, "server manager"))

    def _upgrade(self, give):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        ann = simpledialog.askstring(
            "Give upgrade" if give else "Take upgrade",
            f"Upgrade for {name} as ship + upgrade + level, e.g. LT_FTR_1_ENG_3.\n"
            + ("Lower levels are granted too." if give else "Higher levels are removed too."), parent=self.root)
        if not ann or not ann.strip():
            return
        ann = ann.strip()

        def offline(store):
            import admin_api
            targets = admin_api.item_targets(None, ann, upward=not give)
            owned = {(i["ObjectName"], i["Annotation"]) for i in store.items(pid)}
            if give:
                for obj, note in targets:
                    if (obj, note) not in owned:
                        store.buy_item(pid, obj, note, price=0, reason="server manager")
            elif not [1 for obj, note in targets if store.revoke_item(pid, obj, note)]:
                raise ValueError(f"{name} doesn't own {ann}")
        self._player_do("give the upgrade" if give else "take the upgrade",
                        lambda c: c.give_item(pid, ann) if give else c.take_item(pid, ann), offline)

    def toggle_ban(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        banned = "banned" in str(self.player_tree.item(str(pid), "values")[5])
        if not banned and not messagebox.askokcancel(
                "Ban player", f"Ban {name}? They are kicked from any match and logged out.", parent=self.root):
            return

        def offline(store):
            store.set_flags(pid, is_banned=not banned)
            if not banned:
                store.revoke_all(pid)
        self._player_do("unban the player" if banned else "ban the player",
                        lambda c: c.edit_player(pid, is_banned=not banned), offline)

    def edit_notes(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        store = self._store()
        if store is None:
            return
        try:
            current = store.player_detail(pid).get("notes") or ""
        finally:
            store.close()
        new = simpledialog.askstring("Notes", f"Notes about {name}:", initialvalue=current, parent=self.root)
        if new is None:
            return
        self._player_do("save the notes", lambda c: c.edit_player(pid, notes=new),
                        lambda s: s.set_flags(pid, notes=new))

    def reset_stats(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        rebuild = messagebox.askyesnocancel(
            "Reset stats", f"Rebuild {name}'s stats from their match history?\n\n"
                           "Yes = rebuild    No = clear them    Cancel = leave them", parent=self.root)
        if rebuild is None:
            return
        self._player_do("reset the stats", lambda c: c.reset_stats(pid, rebuild=rebuild),
                        lambda s: s.reset_stats(pid, rebuild=rebuild))

    # ── live match ────────────────────────────────────────────────────────────
    def _match_key(self):
        return next((m["key"] for m in server.MODES if m["name"] == self.match_mode.get()), "ca")

    def _match_refresh(self):
        if not self._running():
            self.match_info.configure(text="Start the server to see and control live matches.")
            self.match_tree.delete(*self.match_tree.get_children())
            return
        if self._match_busy:
            return
        self._match_busy = True
        key, cfg = self._match_key(), self.cfg

        def work():
            try:
                state, err = server.api_client(cfg).state(key), None
            except Exception as e:
                state, err = None, _api_error(e)
            self.ui(self._match_show, key, state, err)
        threading.Thread(target=work, daemon=True).start()

    def _match_show(self, key, s, err):
        self._match_busy = False
        if key != self._match_key():
            return
        if err:
            self._match_state = None
            self.match_info.configure(text=err)
            self.match_tree.delete(*self.match_tree.get_children())
            return
        self._match_state = s
        clock = s.get("clock") or {}
        line1 = f"{s['phase']}{' (over)' if s.get('match_over') else ''}  ·  {s['mode_name']} on {s['level_name']}"
        if clock:
            line1 += f"  ·  {_fmt_clock(clock['elapsed'])} played"
            if clock.get("remaining") is not None:
                line1 += f", {_fmt_clock(clock['remaining'])} left"
        if s.get("lobby_remaining") is not None:
            line1 += f"  ·  lobby {s['lobby_remaining']:.0f}s left"
        if s["mode_name"] == "Carrier Assault":
            score = "Carriers: " + "   ".join(f"{TEAM_NAMES.get(c['team'])} {100 * c['hp'] / c['max_hp']:.0f}%"
                                              for c in s["carriers"])
        else:
            score = "Score: " + "   ".join(f"{TEAM_NAMES.get(int(k), k)} {v:g}" for k, v in s["scores"].items())
        line2 = f"{score}  ·  turrets {s['turrets']['alive']}/{s['turrets']['total']}"
        line3 = f"Next: {s['next']['mode_name']} on {s['next']['level_name']}"
        if s.get("overrides"):
            line3 += f"  ·  {len(s['overrides'])} setting(s) changed from the defaults"
        self.match_info.configure(text="\n".join((line1, line2, line3)))
        existing, wanted = set(self.match_tree.get_children()), set()
        for p in s["players"]:
            iid = str(p["slot"])
            wanted.add(iid)
            st = p["stats"]
            values = (p["slot"], p["name"], TEAM_NAMES.get(p["team"], p["team"]),
                      "flying" if p["deployed"] else ("in match" if p["in_match"] else "lobby"),
                      f"{p['hp']:.0f} / {p['max_hp']:.0f}",
                      f"{st.get('kills', 0)} / {st.get('deaths', 0)} / {st.get('assists', 0)}", p["ship"],
                      (p.get("pattern") or "dummy") if p["dummy"] else "")
            if iid in existing:
                self.match_tree.item(iid, values=values)
            else:
                self.match_tree.insert("", "end", iid=iid, values=values)
        for iid in existing - wanted:
            self.match_tree.delete(iid)

    def _match_do(self, what, fn, refresh_config=False, note=None):
        if not self._running():
            messagebox.showinfo("Server stopped", "Start the server first.", parent=self.root)
            return
        key, cfg, note = self._match_key(), self.cfg, note or self.match_note
        note.configure(text=f"{what[0].upper()}{what[1:]}…", foreground=C["muted"])

        def work():
            try:
                fn(server.api_client(cfg), key)
                err = None
            except Exception as e:
                err = _api_error(e)
            self.ui(self._match_done, what, err, refresh_config, note)
        threading.Thread(target=work, daemon=True).start()

    def _match_done(self, what, err, refresh_config, note):
        if err:
            note.configure(text=f"Couldn't {what}: {err}", foreground=C["bad"])
        else:
            note.configure(text=f"Done: {what}.", foreground=C["muted"])
        self._match_refresh()
        if refresh_config:
            self._config_refresh()

    def _match_selected(self, want_dummy=False):
        sel = self.match_tree.selection()
        if not sel:
            messagebox.showinfo("Pick a player", "Select a player or dummy in the list first.", parent=self.root)
            return None
        values = self.match_tree.item(sel[0], "values")
        if want_dummy and not values[7]:
            messagebox.showinfo("Not a dummy", f"{values[1]} is a player. Use Kick… for players.", parent=self.root)
            return None
        return int(sel[0]), values[1]

    def _match_end(self, team):
        who = "the leading team" if team is None else TEAM_NAMES[team]
        if messagebox.askokcancel("End the match", f"End the match now with {who} winning?", parent=self.root):
            self._match_do(f"end the match ({who} wins)", lambda c, m: c.match_end(m, team))

    def _match_lobby(self):
        secs = simpledialog.askinteger("Back to the lobby", "Lobby countdown in seconds:", initialvalue=30,
                                       minvalue=1, maxvalue=3600, parent=self.root)
        if secs:
            self._match_do("go back to the lobby", lambda c, m: c.match_lobby(m, secs))

    def _match_next(self):
        vals = self._ask_form("Next match", [
            ("mode", "Mode", [KEEP] + [m["name"] for m in server.MODES], KEEP),
            ("level", "Level", [KEEP, "broken-moon", "rock-field", "broadsides"], KEEP)])
        if not vals:
            return
        mode = None if vals["mode"] in ("", KEEP) else vals["mode"]
        level = None if vals["level"] in ("", KEEP) else vals["level"]
        if mode or level:
            self._match_do("set the next match", lambda c, m: c.match_next(m, mode, level))

    def _match_clock(self):
        secs = simpledialog.askinteger("Match clock", "Seconds left on the match clock (the in-game HUD clock "
                                                      "doesn't follow):", minvalue=0, parent=self.root)
        if secs is not None:
            self._match_do("set the match clock", lambda c, m: c.match_clock(m, secs))

    def _match_score(self):
        vals = self._ask_form("Set score", [
            ("team", "Team", list(TEAM_NAMES.values()), TEAM_NAMES[0]),
            ("value", "Carrier Assault: carrier health %   ·   CTF: captures", None, "")])
        if not vals:
            return
        try:
            value = float(vals["value"])
        except ValueError:
            messagebox.showerror("Set score", "The value must be a number.", parent=self.root)
            return
        team = 1 if vals["team"] == TEAM_NAMES[1] else 0
        self._match_do("set the score", lambda c, m: c.set_score(m, team, value))

    def _match_say(self):
        text = simpledialog.askstring("Say to everyone", "Chat line for every player on this game server:",
                                      parent=self.root)
        if text and text.strip():
            self._match_do("send the message", lambda c, m: c.broadcast(m, text.strip()))

    def _player_kill(self):
        picked = self._match_selected()
        if picked:
            self._match_do(f"kill {picked[1]}", lambda c, m: c.kill(m, picked[0]))

    def _player_hp(self):
        picked = self._match_selected()
        if not picked:
            return
        hp = simpledialog.askfloat("Set health", f"Health for {picked[1]} (0 destroys the ship):", minvalue=0,
                                   parent=self.root)
        if hp is not None:
            self._match_do(f"set {picked[1]}'s health", lambda c, m: c.set_hp(m, picked[0], hp))

    def _player_stats(self):
        picked = self._match_selected()
        if not picked:
            return
        current = [x.strip() for x in str(self.match_tree.item(str(picked[0]), "values")[5]).split("/")]
        vals = self._ask_form(f"Set K/D/A: {picked[1]}", [("kills", "Kills", None, current[0]),
                                                           ("deaths", "Deaths", None, current[1]),
                                                           ("assists", "Assists", None, current[2])])
        if vals:
            self._match_do(f"set {picked[1]}'s stats", lambda c, m: c.set_player_stats(m, picked[0], **vals))

    def _player_kick(self):
        picked = self._match_selected()
        if not picked:
            return
        reason = simpledialog.askstring("Kick", f"Kick {picked[1]}? Optional reason shown to them:",
                                        parent=self.root)
        if reason is not None:
            self._match_do(f"kick {picked[1]}", lambda c, m: c.kick(m, picked[0], reason.strip()))

    def _dummies_add(self):
        try:
            count = int(self.dummy_count.get())
        except ValueError:
            count = 1
        pattern = None if self.dummy_pattern.get() == "any pattern" else self.dummy_pattern.get()
        team = {"Government": 0, "Pirates": 1}.get(self.dummy_team.get())
        self._match_do(f"add {count} dummy(ies)", lambda c, m: c.add_dummies(m, count, team, pattern))

    def _dummies_remove(self):
        picked = self._match_selected(want_dummy=True)
        if picked:
            self._match_do(f"remove {picked[1]}", lambda c, m: c.remove_dummy(m, picked[0]))

    def _dummies_clear(self):
        if messagebox.askokcancel("Remove dummies", "Remove every target dummy from this game server?",
                                  parent=self.root):
            self._match_do("remove all dummies", lambda c, m: c.clear_dummies(m))

    # ── live settings ─────────────────────────────────────────────────────────
    def _config_refresh(self):
        if not self._running():
            self.config_tree.delete(*self.config_tree.get_children())
            return
        if self._config_busy:
            return
        self._config_busy = True
        key, cfg = self._match_key(), self.cfg

        def work():
            try:
                data, err = server.api_client(cfg).config(key), None
            except Exception as e:
                data, err = None, _api_error(e)
            self.ui(self._config_show, key, data, err)
        threading.Thread(target=work, daemon=True).start()

    def _config_show(self, key, data, err):
        self._config_busy = False
        if key != self._match_key():
            return
        selected = self.config_tree.selection()
        self.config_tree.delete(*self.config_tree.get_children())
        if err:
            self.config_note.configure(text=f"Settings unavailable: {err}", foreground=C["bad"])
            return
        for s in data["settings"]:
            changed = "" if s["override"] is None else ("changed" if s["live"] else "pending")
            self.config_tree.insert("", "end", iid=s["name"], values=(
                s["name"], s["value"], s["default"], "now" if s["live"] else "on restart", changed, s["help"]))
        if selected and self.config_tree.exists(selected[0]):
            self.config_tree.selection_set(selected[0])

    def _config_selected(self):
        sel = self.config_tree.selection()
        if not sel:
            messagebox.showinfo("Pick a setting", "Select a setting in the list first.", parent=self.root)
            return None
        return sel[0], self.config_tree.item(sel[0], "values")

    def _config_edit(self):
        picked = self._config_selected()
        if not picked:
            return
        name, values = picked
        new = simpledialog.askstring(f"Change {name}", f"{values[5]}\n\nNew value (default {values[2]}):",
                                     initialvalue=values[1], parent=self.root)
        if new is None or new.strip() == "":
            return
        new = new.strip()
        self._match_do(f"set {name}", lambda c, m: c.set_config(m, {name: new}), refresh_config=True,
                       note=self.config_note)

    def _config_revert(self, everything):
        if everything:
            self._match_do("revert every setting", lambda c, m: c.revert_config(m), refresh_config=True,
                           note=self.config_note)
            return
        picked = self._config_selected()
        if picked:
            self._match_do(f"revert {picked[0]}", lambda c, m: c.revert_config(m, picked[0]), refresh_config=True,
                           note=self.config_note)

    def _mode_restart(self):
        name = self.match_mode.get()
        if messagebox.askokcancel("Restart game server",
                                  f"Restart the {name} game server? Everyone on it is disconnected for a few "
                                  f"seconds; changed settings are kept.", parent=self.root):
            self._match_do(f"restart the {name} game server", lambda c, m: c.restart(m), refresh_config=True,
                           note=self.config_note)

    # ── logs ──────────────────────────────────────────────────────────────────
    def _log_sources(self):
        procs = self.sup.procs if self.sup else []
        if procs:
            return [(p.spec.key, p.spec.label) for p in procs]
        return [(key, label) for key, label, _ in self._preview()]

    def _fill_log_choices(self):
        sources = self._log_sources()
        self.log_combo.configure(values=[label for _, label in sources])
        keys = [k for k, _ in sources]
        if sources and self.log_key not in keys:
            self.log_key = keys[0]
        label = dict(sources).get(self.log_key, "")
        self.log_choice.set(label)
        self._select_log()

    def _select_log(self):
        sources = self._log_sources()
        key = next((k for k, label in sources if label == self.log_choice.get()), self.log_key)
        self.log_key = key
        proc = self.sup.process(key) if self.sup else None
        with self._pending_lock:
            self._pending = []
        if self.sup is None:
            set_text(self.log_text, "(no output yet — start the server)\n")
        else:
            set_text(self.log_text, "\n".join(proc.lines) + "\n" if proc and proc.lines else "")

    def _show_log_for_selected(self):
        sel = self.proc_tree.selection()
        if sel:
            self.log_key = sel[0]
            self._fill_log_choices()
            self.nb.select(self.logs_tab)

    def _on_output(self, key, line):
        if key == self.log_key:
            with self._pending_lock:
                self._pending.append(line)
                if len(self._pending) > 4000:
                    del self._pending[:-4000]

    def _flush_log(self):
        with self._pending_lock:
            lines, self._pending = self._pending, []
        if lines:
            append_text(self.log_text, "\n".join(lines) + "\n", max_lines=server.LOG_LINES)

    # ── misc ──────────────────────────────────────────────────────────────────
    def _copy(self, text):
        copy_to_clipboard(self.root, text)
        self.state_detail.configure(text=f"Copied {text}")

    def confirm_stop(self):
        """Before the window closes: False when the user wants to keep it open; otherwise stops a running
        server and returns True."""
        if self.sup and self.sup.running:
            if not messagebox.askokcancel("Stop the server?", "Closing this window stops the server and "
                                                              "disconnects everyone. Close anyway?", parent=self.root):
                return False
            self.sup.stop()
        return True

    def close(self):
        if self.shell is not None:
            self.shell.close()
            return
        if self.confirm_stop():
            self.root.destroy()


def run(cfg_path=None):
    enable_dpi_awareness()
    root = tk.Tk(className="MoonBreakersServer")
    ServerManagerApp(root, cfg_path)
    root.mainloop()

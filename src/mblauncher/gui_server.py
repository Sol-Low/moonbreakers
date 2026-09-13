"""Server Manager window: start/stop the stubs, settings, players, logs."""
import os
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import ROOT, VERSION, server, settings, steam
from .gui_common import (C, Dispatcher, Header, ScrollFrame, append_text, apply_theme, copy_to_clipboard,
                         enable_dpi_awareness, open_path, scrolled_text, set_text)

AUTO_IP = "Automatic"
STATE_TEXT = {"running": "●  Running", "restarting": "◌  Restarting", "crashed": "✕  Crashed", "stopped": "○  Stopped"}


def _fmt_uptime(secs):
    secs = int(secs)
    if secs <= 0:
        return ""
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


class ServerManagerApp:
    def __init__(self, root, cfg_path=None):
        self.root, self.cfg_path = root, cfg_path
        self.cfg = server.load_settings(cfg_path)
        self.sup = None
        self.busy = False
        self.ui = Dispatcher(root)
        self.log_key = "ubernet"
        self._pending, self._pending_lock = [], threading.Lock()
        self._ticks = 0
        self.fonts = apply_theme(root)
        root.title("Moon Breakers Server Manager")
        root.geometry("1040x700")
        root.minsize(860, 580)
        Header(root, "MOON BREAKERS", f"Server manager  ·  v{VERSION}", self.fonts).pack(fill="x")
        self._build_controls()
        self.nb = ttk.Notebook(root)
        self.nb.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self._build_overview()
        self._build_settings()
        self._build_players()
        self._build_logs()
        self._load_form(self.cfg)
        self._refresh_join()
        self._tick()
        root.protocol("WM_DELETE_WINDOW", self.close)

    # ── layout ────────────────────────────────────────────────────────────────
    def _build_controls(self):
        bar = ttk.Frame(self.root, padding=(14, 12))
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
        for row, (key, text) in enumerate((("target_dummies", "Target dummies to shoot at"),
                                           ("rematch", "Start a new lobby after each match"),
                                           ("auto_restart", "Restart a service automatically if it crashes")), 2):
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
            f"and logs (empty = {ROOT}).")).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))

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
        tab = ttk.Frame(self.nb, padding=(0, 12))
        self.nb.add(tab, text="Players")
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
        for text, cmd in (("Refresh", self.refresh_players), ("Give Cred…", self.grant_cred), ("Rename…", self.rename_player)):
            ttk.Button(head, text=text, command=cmd).pack(side="right", padx=(8, 0))
        cols = (("id", "#", 50, "center"), ("name", "Name", 220, "w"), ("steam", "Steam ID", 190, "w"),
                ("cred", "Cred", 90, "e"), ("seen", "Last seen", 150, "w"), ("flags", "", 90, "w"))
        self.player_tree = ttk.Treeview(tab, columns=[c[0] for c in cols], show="headings", selectmode="browse")
        for key, label, width, anchor in cols:
            self.player_tree.heading(key, text=label, anchor=anchor)
            self.player_tree.column(key, width=width, anchor=anchor)
        self.player_tree.grid(row=3, column=0, sticky="nsew")
        self.players_note = ttk.Label(tab, text="", style="Muted.TLabel")
        self.players_note.grid(row=4, column=0, sticky="w", pady=(6, 0))
        self.nb.bind("<<NotebookTabChanged>>", lambda _e: self._tab_changed())

    def _build_logs(self):
        tab = ttk.Frame(self.nb, padding=(0, 12))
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
        for key in ("ubernet_port", "websocket_port", "match_minutes", "lobby_seconds", "game_dir", "data_dir"):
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

    def _tab_changed(self):
        if self.nb.index("current") == 2:
            self.refresh_players()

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

    def rename_player(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        new = simpledialog.askstring("Rename player", f"New name for {name}:", initialvalue=name, parent=self.root)
        if not new or not new.strip():
            return
        store = self._store()
        if store is None:
            return
        try:
            store.set_display_name(pid, new.strip())
        finally:
            store.close()
        self.refresh_players()

    def grant_cred(self):
        picked = self._selected_player()
        if not picked:
            return
        pid, name = picked
        amount = simpledialog.askinteger("Give Cred", f"Cred to give {name} (negative takes it away):", parent=self.root)
        if not amount:
            return
        store = self._store()
        if store is None:
            return
        import mbdata
        try:
            store.grant(pid, mbdata.CUR_CRED, amount, "server manager")
        except mbdata.MbDataError as e:
            messagebox.showerror("Couldn't change Cred", str(e), parent=self.root)
        finally:
            store.close()
        self.refresh_players()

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
            self.nb.select(3)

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

    def close(self):
        if self.sup and self.sup.running:
            if not messagebox.askokcancel("Stop the server?", "Closing the Server Manager stops the server and "
                                                              "disconnects everyone. Close anyway?", parent=self.root):
                return
            self.sup.stop()
        self.root.destroy()


def run(cfg_path=None):
    enable_dpi_awareness()
    root = tk.Tk(className="MoonBreakersServer")
    ServerManagerApp(root, cfg_path)
    root.mainloop()

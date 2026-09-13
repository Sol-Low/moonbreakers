"""Lobby veto rules — the retail lobby's "next match / next level" panels (s68 RE, mb_debug.exe).

Client side (Lobby::VetoDetailPanel FUN_00468ce0, filled by FUN_00467460):
  "The next %0% is going to be %1% %2%/%3% of players needed to Veto." for kind "match"
  (W+0x12c game mode -> lobby gametype image/name) and kind "level" (W+0x120 level spec -> the
  level's lobby image/name). %2% = veto count W+0x13c (mode) / W+0x140 (level), both sent by the
  server in the MCO world-state; %3% = needed(), computed by the client from its own player count.
  The Veto button shows while count < needed and sends Player message type 1 [kind byte]
  (Player::sendVeto FUN_00477b90; kind 0 = match, 1 = level).
Server side (roidsworld.cpp):
  Player::serverProcessMessage 0x479e90 case 1 sets player+0xb8 (match) / +0xb9 (level), only while
  the world is in Lobby (W+0x134 == 2). The lobby tick FUN_00493760 counts the flags
  (FUN_00495770); once a count reaches needed() the server rerolls that choice — mode
  FUN_00495400 = rand()%3 until it differs, level FUN_00495370 = random level until it differs —
  and clears that flag on every player (FUN_0047a720). Lobby start FUN_00494710 rerolls both and
  zeroes the counts; the match starts (FUN_004939b0) when the 120 s lobby timer runs out or the
  ready fraction (FUN_00495870) exceeds 0.59, and only then is the world built from the chosen
  level + mode (FUN_00495470).
"""
import json
import os
import random
import re

MODE_CARRIER_ASSAULT = 0
MODE_SEARCH_AND_DESTROY = 1   # client-only (LOC0396 "Team with the most kills wins")
MODE_CAPTURE_THE_FLAG = 2
MODE_NAMES = {MODE_CARRIER_ASSAULT: "Carrier Assault", MODE_SEARCH_AND_DESTROY: "Search and Destroy",
              MODE_CAPTURE_THE_FLAG: "Capture the Flag"}

VETO_MODE = 0          # Player message type 1 kind byte: the "next match" panel
VETO_LEVEL = 1         # the "next level" panel

LOBBY_SECS = 120.0     # retail lobby length (0x908ec0)
READY_FRACTION = 0.59  # match starts early once MORE than this share is ready (0x909dc0)


def needed(players):
    """Vetoes needed out of `players` (FUN_00495800): everyone below 3 players, else half rounded up."""
    return players if players < 3 else (players >> 1) + players % 2


def should_start(ready, players, now, deadline):
    """Retail lobby exit (FUN_004939b0): timer over, or ready share above READY_FRACTION."""
    if players <= 0:
        return False
    return now >= deadline or ready / players > READY_FRACTION


def _loc_name(raw):
    """'!LOC0225:<Broken Moon>.\\n' -> 'Broken Moon'."""
    m = re.search(r"<([^>]*)>", raw or "")
    return m.group(1) if m else (raw or "").split(":", 1)[-1].strip()


def load_levels(specs_root):
    """The level list in client order (media/roids/specs/levels/levels.json). The MCO map byte is
    this index + 1 (0 = no level: FUN_0046e4f0 -> FUN_0046edf0(byte - 1))."""
    root = os.path.join(specs_root, "levels")
    with open(os.path.join(root, "levels.json"), encoding="utf-8") as f:
        paths = json.load(f)
    levels = []
    for p in paths:
        with open(os.path.join(root, os.path.basename(p)), encoding="utf-8") as f:
            spec = json.load(f)
        levels.append({"key": spec.get("factory") or os.path.splitext(os.path.basename(p))[0],
                       "name": _loc_name(spec.get("name")),
                       "skybox": os.path.splitext(os.path.basename(spec.get("skybox", "")))[0],
                       "texture": spec.get("texture", "")})
    return levels


def level_index(levels, key, default=0):
    """Index of the level whose key (factory name, e.g. "rock-field") or name matches `key`."""
    k = (key or "").strip().lower()
    for i, lv in enumerate(levels):
        if k in (lv["key"].lower(), lv["name"].lower()):
            return i
    return default


class LobbyVote:
    """Next mode + level and the players' vetoes against them. Voters are any hashable keys."""

    def __init__(self, modes, level_count, mode, level, rng=None):
        self.modes = tuple(modes)
        self.level_count = level_count
        self.mode = mode
        self.level = level                       # 0-based index into the level list
        self.rng = rng or random.Random()
        self.vetoes = {VETO_MODE: set(), VETO_LEVEL: set()}

    def counts(self):
        return len(self.vetoes[VETO_MODE]), len(self.vetoes[VETO_LEVEL])

    def wire_level(self):
        return self.level + 1

    def veto(self, voter, kind, electorate):
        """Record voter's veto of `kind`, then tally. Returns the tally's changes."""
        if kind in self.vetoes and voter in electorate:
            self.vetoes[kind].add(voter)
        return self.tally(electorate)

    def tally(self, electorate):
        """FUN_00493760: drop vetoes from players who left; reroll a choice whose vetoes reached
        needed(). Returns [(kind, old, new)] for each reroll that happened."""
        electorate = set(electorate)
        for votes in self.vetoes.values():
            votes &= electorate
        need = needed(len(electorate))
        changes = []
        if need > 0 and len(self.vetoes[VETO_MODE]) >= need:
            old = self.mode
            self.reroll_mode()
            self.vetoes[VETO_MODE].clear()
            changes.append((VETO_MODE, old, self.mode))
        if need > 0 and len(self.vetoes[VETO_LEVEL]) >= need:
            old = self.level
            self.reroll_level()
            self.vetoes[VETO_LEVEL].clear()
            changes.append((VETO_LEVEL, old, self.level))
        return changes

    def reroll_mode(self):
        """A different mode from the allowed set (retail: rand()%3 over all three)."""
        others = [m for m in self.modes if m != self.mode]
        if others:
            self.mode = self.rng.choice(others)
        return self.mode

    def reroll_level(self):
        others = [i for i in range(self.level_count) if i != self.level]
        if others:
            self.level = self.rng.choice(others)
        return self.level

    def rotate(self):
        """Lobby start (FUN_00494710): a fresh level + mode, no vetoes."""
        self.reroll_level()
        self.reroll_mode()
        self.clear()

    def clear(self):
        for votes in self.vetoes.values():
            votes.clear()


def wire_timer(remaining):
    """MCO Lobby(2) timer that makes the lobby panel show its countdown (s72 RE).

    The panel (FUN_00467460, run every frame by HumanUI FUN_0044f5b0) prints "Match starts in m:ss"
    with value = world clock - W+0x138 (FUN_00468ca0: FLD +0x130, FSUB +0x138), and only when that
    is > 0; the world clock W+0x130 counts up (RoidsWorld_Update FUN_00493a10: += dt) and the client
    sets W+0x138 = clock + timer (SetPhase FUN_00494630). A positive remaining time — what gs_stub
    sent, like retail's SetPhase(2, 120) — keeps the countdown hidden for the whole lobby. -(whole
    seconds left) shows exactly that, drifting up until the next update, so the server re-sends the
    lobby state every second."""
    return -float(int(max(0.0, remaining)))

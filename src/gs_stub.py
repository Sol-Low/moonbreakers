#!/usr/bin/env python3
"""
Moon Breakers game server stub — port 9090 (TCP).

Protocol (observed):
  Client login:  [uint8 len][ticket bytes]
  Server reply:  [uint8 len][b"okay"]   → enters game (state 10)
                 [uint8 len][b"denied"] → kicked

Replicator wire format (server → client):
  Each framed msg [uint8 len][payload]:
    payload[0..] = LEB128-encoded message type, then fields

  Type 1 (create/update object):
    [type=1 VLE][net_id VLE][obj_type VLE][dirty_flags VLE][name_len VLE][name bytes]
    → client calls createObject(obj_type, net_id), then reads initial state
    → obj_type=1 is roids::Player; adding one Player populates RoidsWorld+0x134
      and triggers state machine 1→2 (Idle→Lobby)
"""
import socket, threading, struct, time, sys, os, json, glob, random, math, collections

# Player DB, logs and status/ default to the repo root (this file lives in src/).
import mbpaths
_DATA_DIR = mbpaths.resolve_data_dir()   # MB_DATA_DIR, else the per-user folder (mbpaths.py)
GAMESERVER_PORT = int(os.environ.get("GAMESERVER_PORT", "9090"))
# Env-overridable so a 2nd instance (alt game mode on another port) logs separately.
LOG = os.environ.get("MB_GS_LOG", os.path.join(_DATA_DIR, "gs_stub.log"))
# Shared player DB (same file ubernet_stub writes; SQLite WAL = multi-process safe).
# Used to resolve the matchmake ticket → player identity and to record match results.
import mbdata
import turret_ballistics
import secondary_sim
import match_stats
import target_dummies
import engine_quat
import lobby_vote
import level_layout
import upgrades
import weapon_damage
STORE = mbdata.Store(os.path.join(_DATA_DIR, "moonbreakers.db"))

def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

# Per-connection send lock: in multiplayer, a client's own thread AND other clients'
# relay threads both write to its socket. Without serialization those sendall()s
# interleave -> corrupted message stream (stalls the launch, desyncs ships). One lock
# per connection so writes to a given socket are atomic (different sockets stay parallel).
_conn_locks = {}
_conn_locks_meta = threading.Lock()

def _send_lock_for(conn):
    with _conn_locks_meta:
        lk = _conn_locks.get(conn)
        if lk is None:
            lk = threading.Lock()
            _conn_locks[conn] = lk
        return lk

# s71: per-packet hex logging is OFF by default — it wrote 0.7–1 GB per server in 18 min (mostly
# target-dummy traffic nobody reads). MB_LOG_PACKETS=1 brings it back for protocol work.
LOG_PACKETS = os.environ.get("MB_LOG_PACKETS", "0") == "1"

def send_msg(conn, payload: bytes):
    """Send a length-prefixed message (serialized per-connection)."""
    msg = bytes([len(payload)]) + payload
    if LOG_PACKETS:
        log(f"  → send {len(msg)}b: {msg.hex()} {msg!r}")
    with _send_lock_for(conn):
        conn.sendall(msg)

def recv_msg(conn):
    """Read one length-prefixed message."""
    hdr = conn.recv(1)
    if not hdr:
        return None
    length = hdr[0]
    data = b""
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        if not chunk:
            return None
        data += chunk
    return data

def vle(n):
    """Encode unsigned int as LEB128 (variable-length encoding used by Replicator)."""
    out = []
    while True:
        b = n & 0x7f
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)

def zigzag(n):
    """Zigzag-encode signed int then LEB128. -1 → 1, used for null obj refs."""
    return vle(((n << 1) ^ (n >> 31)) & 0xFFFFFFFF)

def repl_create(net_id, obj_type, dirty_flags=0, name=b""):
    """Build a Replicator type-1 (create/update object) payload.
    Player (obj_type=1): Deserialize 0x42fd40 reads dirty_flags + name."""
    name_enc = vle(len(name)) + name
    return vle(1) + vle(net_id) + vle(obj_type) + vle(dirty_flags) + name_enc

def repl_create_bare(net_id, obj_type):
    """Create an object whose Deserialize (vtable[5]) is empty (0x510160) —
    reads NO state bytes. Used for MCO (type 0) and Skybox (type 8).
    Just [1][net_id][obj_type]; trailing bytes would mis-parse as next msg."""
    return vle(1) + vle(net_id) + vle(obj_type)

def repl_submsg(net_id, sub_payload):
    """Replicator type-2 sub-message: [2][net_id][sub_payload].
    Dispatched to obj.vtable[6] (HandleSubMsgClient). NOTE: many objects
    (e.g. Skybox vtable[6]=0x4e94b0) THROW 'unexpected server->client
    message' — their data goes in the CREATE (Deserialize) instead."""
    return vle(2) + vle(net_id) + sub_payload

def repl_create_skybox(net_id, name):
    """Skybox create — name read by Skybox::Deserialize (vtable[5]=0x477b90)
    IN the create message: [1][net_id][8][VLE name_len][name].
    FUN_00452a30 resolves name in spec registry, FUN_00477980 applies cubemap.
    From broken-moon.json: /roids/specs/skyboxes/starcube3.json"""
    nb = name.encode() if isinstance(name, str) else name
    return vle(1) + vle(net_id) + vle(OBJ_SKYBOX) + vle(len(nb)) + nb

def repl_create_carrier(net_id, team_idx=0, pos=(0.0, 0.0, 0.0),
                        orient=(0.0, 0.0, 0.0, 1.0)):
    """Carrier create (obj_type=3), Carrier::Deserialize FUN_0040fe10 (debug build):
      [1B dirty][zz team_idx][7x4B floats = pos(3) + orient(4)]
      (the dirty&1 health field omitted since dirty=0)
    While fresh (carrier+0x9c == 0) it calls FUN_0040f1d0(team, &pos, &orient) with
    team = the world's Team list (world+0x10c, FUN_00412320)[team_idx] — the same list
    Player dirty 0x2 and the turret faction index. (Decoded 2026-05-30 on release mb.exe,
    FUN_00405bc0 / world+0xf8; re-checked on the debug build 2026-11-30.)"""
    payload = bytes([0x00])          # dirty flags = 0
    payload += zigzag(team_idx)       # index into the world's Team list (world+0x10c)
    for f in pos:
        payload += struct.pack("<f", f)
    for f in orient:
        payload += struct.pack("<f", f)
    return vle(1) + vle(net_id) + vle(OBJ_CARRIER) + payload

def repl_create_turret(net_id, type_idx=0, faction=0, pos=(0.0, 0.0, 0.0),
                       orient=(0.0, 0.0, 0.0, 1.0)):
    """Carrier defensive turret create (obj_type=6). Turret::Deserialize
    (vtable[5] = FUN_0056a970) wire format, decoded 2026-06-15 via GhydraMCP:

      [1B dirty][4B orient ×4][1B type][1B faction]   <- the CREATE block, read
                                                         unconditionally while the
                                                         RepObj is fresh (this+0xf0
                                                         == -1, init'd by the base
                                                         ctor FUN_00568fb0)
      (dirty&0x01) [4B f32]      -> this+0xf8  (spec-derived scalar override)
      (dirty&0x02) [4B px,py,pz] -> this+0x158 (WORLD position)
      (dirty&0x04) [4B orient×4] -> this+0x10c (orientation override)
      (dirty&0x08) [1B]          -> this+0x170
      (dirty&0x10) [varint nid]  -> this+0x14c (current target RepObj)

    The CREATE block calls the turret ctor FUN_0056a070(type, mTeam, pos=(0,0,0),
    orient) — so the *position* is NOT in the create block; it MUST come via the
    dirty&0x02 field (hence dirty=0x02 below). mTeam = world+0x10c[faction]
    (FUN_00412320); the ctor then asserts
      type < speclib->turrets[mTeam->faction->id].size()
    so `faction` must index a populated team (0 = team0/gov, 1 = team1/pir, to
    match the carriers) and `type` must be a loaded turret spec (heavy_/hangar_,
    loaded by FUN_004ef740). type 0 is the safe first spec.

    NOTE the field readers (verified): byte=FUN_00411390, f32=FUN_00411510,
    varint=FUN_00411450 — type/faction are PLAIN bytes (not zigzag)."""
    dirty = 0x02                          # position supplied (required to place it)
    payload = bytes([dirty])
    for f in orient:                      # 4×f32 — create-block orient (-> ctor)
        payload += struct.pack("<f", f)
    payload += bytes([type_idx & 0xFF])   # turret spec index (plain byte)
    payload += bytes([faction & 0xFF])    # team index into world+0x10c (plain byte)
    for f in pos:                         # dirty&0x02 world position
        payload += struct.pack("<f", f)
    return vle(1) + vle(net_id) + vle(OBJ_TURRET) + payload

def repl_create_flag(net_id, team=0, pos=(0.0, 0.0, 0.0),
                     orient=(0.0, 0.0, 0.0, 1.0)):
    """CTF flag create (obj_type=7). The CTF "flag" is the He3 payload model;
    the team byte picks the gov/pir variant. Flag::Deserialize (vtable[5] =
    FUN_00439240) decoded 2026-06-20 via GhydraMCP. NO create block — the
    handler starts straight at the dirty mask:

      [VLE dirty]                                  (FUN_00411450, plain LEB128)
      (dirty&0x01) [3×f32 px,py,pz]  -> obj+0x08   (free/dropped position)
      (dirty&0x02) [7×f32 = quat(4)+pos(3)]        (quat -> obj+0x90; pos -> obj+0xa0)
      (dirty&0x04) [3×f32]           -> obj+0xac   (velocity)
      (dirty&0x08) [1×f32]           -> obj+0x14
      (dirty&0x10) [zz team]         -> world+0x10c[team] (picks He3 gov/pir model;
                                        team<0 = no team. ZIGZAG, FUN_00411410)
      (dirty&0x20) [zz nid]          -> world+0xc[nid] -> obj+0x11c (carried-by/base ref)
      (dirty&0x40) [zz state]        -> obj+0xc0  (AUFlagShadowState enum)
      (dirty&0x80) [1×f32]           -> obj+0x124
      (dirty&0x100)[zz uint]         -> obj+0x128

    ★ POSITION MODEL (getter FUN_00438430, branches on the state enum obj+0xc0):
      state==0 (AT BASE) -> render pos = obj+0xa0 (the pos half of the 0x02 field)
      state==1 + base set -> render pos = the attached base/carrier's pos
      else (dropped/loose) -> render pos = obj+0x08 (the 0x01 field)
    The ctor defaults state=0, so a flag with ONLY the 0x01 pos renders at the
    uninitialised obj+0xa0 = origin (s51 bug: both flags piled at world centre).
    Fix: send 0x02 with the base position in its pos half so the at-base render
    places it correctly. So spawn = dirty 0x13 (0x01 + 0x02 + 0x10):
      0x01 pos      (also fills obj+0x08 in case it's later dropped)
      0x02 quat+pos (quat=orient, pos=base position -> drives the at-base render)
      0x10 team     (He3 gov/pir model)
    Fields read in ASCENDING bit order, so payload order follows the bits."""
    dirty = 0x13                          # 0x01 pos + 0x02 transform + 0x10 team
    payload = vle(dirty)
    payload += struct.pack("<3f", *pos)            # 0x01 free/dropped position
    payload += struct.pack("<4f", *orient)         # 0x02a quaternion -> obj+0x90
    payload += struct.pack("<3f", *pos)            # 0x02b at-base position -> obj+0xa0
    payload += zigzag(team)                        # 0x10 team -> He3 model
    return vle(1) + vle(net_id) + vle(OBJ_FLAG) + payload

# Flag state enum (obj+0xc0, set by the 0x40 field; read by the position getter
# FUN_00438430). 0 = AT BASE -> render pos = obj+0xa0 (the 0x02 transform's pos half).
# Non-zero (and no live attach object at obj+0xbc) -> render pos = obj+0x08 (the streamed
# 0x01 field). We drive carried+dropped flags by streaming obj+0x08 each frame, so any
# non-zero state works; 2 keeps clear of the engine's own 0/1 (base/attached) meanings.
STATE_FLAG_BASE = 0
STATE_FLAG_FREE = 2

def repl_flag_streamed(net_id, pos, state=STATE_FLAG_FREE):
    """Type-1 flag UPDATE that places the flag at a SERVER-STREAMED world position
    (carried by a ship, or dropped in space). type-1 to an EXISTING net_id is an
    update -> Flag::Deserialize re-applies the dirty fields. NOTE: an UPDATE has NO
    objtype byte (only CREATE does) — the client dispatches by "net_id already exists".
    state!=0 makes the getter render at obj+0x08 (our streamed pos). dirty 0x41 = 0x01
    pos + 0x40 state."""
    return vle(1) + vle(net_id) + vle(0x41) + struct.pack("<3f", *pos) + zigzag(state)

def repl_flag_at_base(net_id, home, orient=(0.0, 0.0, 0.0, 1.0)):
    """Type-1 flag UPDATE (no objtype byte) returning the flag to its base: state 0 ->
    the getter renders at obj+0xa0 (the pos half of the 0x02 transform), so resend the
    0x02 base position. dirty 0x42 = 0x02 quat+pos + 0x40 state(=0)."""
    return (vle(1) + vle(net_id) + vle(0x42) + struct.pack("<4f", *orient)
            + struct.pack("<3f", *home) + zigzag(STATE_FLAG_BASE))

STATE_FLAG_ATTACHED = 1

def repl_flag_attached(net_id, player_nid):
    """2026-11-29: retail carried flag. Type-1 flag UPDATE dirty 0x60 = 0x20 attach nid
    (zigzag; Flag::Deserialize FUN_00439240 -> world object table -> obj+0xbc) + 0x40 state 1.
    The position getter FUN_00438430 then renders the flag on that object's ship every frame
    (state==1 && obj+0xbc -> player+0x60 = current ship), so it follows the ship with no server
    streaming. Each ship model has an `Attach` node ((0,0,-3.7) papa, x4.0 by the ship-spec
    loader FUN_004ec060 -> spec+0xe4).
    ★ The attach object is the PLAYER, not the ship: retail pickup FUN_004384d0 stores
    flag+0xbc = ship->owner (FUN_00427090 = ship+0x104). Sending a SHIP nid crashed both clients
    (2026-11-29: ship+0x60 read as a ship pointer -> AV at 0x58A30D). `player_nid` = the
    RECIPIENT's net id for the carrier's player (own player_nid, others' rplayer)."""
    return vle(1) + vle(net_id) + vle(0x60) + zigzag(player_nid) + zigzag(STATE_FLAG_ATTACHED)

def repl_flag_detached(net_id, pos, state=STATE_FLAG_FREE):
    """Dropped: clear the attach ref (0x20 = -1 -> obj+0xbc = 0) and float at `pos`.
    dirty 0x61 = 0x01 pos + 0x20 nid + 0x40 state."""
    return (vle(1) + vle(net_id) + vle(0x61) + struct.pack("<3f", *pos) + zigzag(-1)
            + zigzag(state))

def repl_flag_home(net_id, home, orient=(0.0, 0.0, 0.0, 1.0)):
    """At base with the attach ref cleared: dirty 0x62 = 0x02 quat+pos + 0x20 nid(-1) + 0x40 state 0."""
    return (vle(1) + vle(net_id) + vle(0x62) + struct.pack("<4f", *orient)
            + struct.pack("<3f", *home) + zigzag(-1) + zigzag(STATE_FLAG_BASE))

def repl_flag_score(net_id, captures):
    """Type-1 flag UPDATE carrying the per-flag CAPTURE COUNT (dirty 0x100, zigzag
    svarint) -> flag+0xC8. This single field is the whole CTF scoreboard:

      ★ RE 2026-06-21 (GhydraMCP): the live HUD team-progress meter FUN_004959e0
      (gametype 2) returns team T's fill as FUN_004935f0(world, T) / 10.0, and
      FUN_004935f0 reads team T's score as the count (FUN_00495ce0 = *(flag+0xC8))
      on the ENEMY flag — i.e. the flag NOT owned by T (owner = FUN_00423030 =
      *(flag+0xB8), the team set by the 0x10 create field). So the score for a team
      lives on the flag IT captures (the enemy's), and we just bump that flag's
      +0xC8 and stream it. The win check (RoidsWorld_MatchStep CTF branch) uses the
      same value (> 9 = win). NO objtype byte (update). dirty 0x100 = 0x80,0x02 LEB128
      then the zigzag count. Flags live in world+0x1fc (factory case 7 -> FUN_00497370),
      ticked client-side every frame in CTF mode, so this updates the meter live."""
    return vle(1) + vle(net_id) + vle(0x100) + zigzag(captures)

def repl_create_rock(net_id, spec_sel=1, pos=(0.0, 0.0, 0.0),
                     quat=(0.0, 0.0, 0.0, 1.0), scale=(1.0, 1.0, 1.0)):
    """Asteroid/rock create (obj_type=2). Rock::Deserialize (vtable[5]=0x48aaf0,
    rock.cpp) decoded 2026-06-04. Wire (static rock, NO dirty byte):
      [1B specSel][1B dynamicFlag=0][3f pos][4f quat][3f vec3]
    specSel selects the rock spec: 0 -> speclib+0x84 = the DEFAULT moon spec;
    N -> speclib->rocks[N-1]. The rocks vector (filled in FUN_004ef740 order,
    moon stored separately at +0x84) is:
      1=asteroid_01 2=asteroid_02 3=asteroid_03 4=asteroid_04 5=asteroid_05
      6=asteroid_06 7=fogcloud   (0=moon).
    dynamicFlag=1 would switch to the 6-float linear/angular-velocity layout;
    we keep 0 (static field rock). The trailing vec3 is passed to FUN_0048a130 as
    the model's 3rd transform arg (treated as scale here; (1,1,1)=stock size).
    Final FUN_0048a130(spec,&pos,&quat,&vec3) builds the .papa mesh + LOD."""
    p = bytes([spec_sel & 0xFF, 0x00])       # spec selector + static flag
    p += struct.pack("<3f", *pos)
    p += struct.pack("<4f", *quat)
    p += struct.pack("<3f", *scale)
    return vle(1) + vle(net_id) + vle(OBJ_ROCK) + p

# --- Per-ship wire-config table -------------------------------------------------
# The 10 config floats (ship+0x424..0x448) are authoritative from gs_stub.
# ★s58 (2026-09-09): the REAL server fills them in Ship::serverInit FUN_00532c60 (called
# from the Ship ctor under isServer) — each = upgradeMult(bit) * a spec field:
#   0x424 = controlSpec+0x88 maxSpeed        0x428 = controlSpec+0x0c afterBurnerMultiplier
#   0x42c = shipConfig+0x8c **maxHealth**    0x430 = controlSpec+0x14 afterBurnerTankSize
#   0x434 = controlSpec+0x18 afterBurnerRechargeRate   0x438 = gun mount mult
#   0x43c = shipConfig+0x90 **regenRate**    0x440/0x444/0x448 = weapon mults
# The ctor then does ship+0x3d8 = ship+0x42c, i.e. HEALTH = maxHealth. Slots 2 and 6 were
# mislabeled "AB tank / AB recharge" from s31..s57 — that is why every ship had 30 HP on
# the client and the dashboard damage bar looked frozen (30/30 vs the server's 500/500).
#   cfg = [maxSpeed, abMult, maxHealth, abTank, abRecharge, 1.0, regenRate, 1.0, 1.0, 1.0]
# Slot 1 (0x428) is the afterburner SPEED multiplier (AB top speed = maxSpeed*0x428)
# AND the launch-fling scalar — see the field-map note in the create builder below.
# DEFAULT_CFG = Mamba (fallback for unknown specs). SHIP_CFG keyed by json config.ID.
DEFAULT_CFG = [108.0, 2.5, 500.0, 30.0, 1.3, 1.0, 50.0, 1.0, 1.0, 1.0]
# {config.ID: (regenRate hp/s, regenDelay s)} — the client tick FUN_00531590 regens
# ship+0x3d8 += dt*0x43c after shipConfig+0x94 regenDelay seconds without damage (the op3
# FX handler resets the timer ship+0x3dc). gs_stub mirrors that so server HP == HUD HP.
SHIP_REGEN = {}
SPECS_DIR = os.environ.get(
    "MB_SPECS_DIR",
    "/home/sol/.local/share/Steam/steamapps/common/Moon Breakers/media/roids/specs/ships",
)

def _load_ship_cfg(specs_dir=SPECS_DIR):
    """Scan *_government.json for config.ID + config.controlSpec, read each control
    json for maxSpeed / afterBurnerTankSize / afterBurnerRechargeRate, and build the
    {config.ID: [10 cfg floats]} table. Any unreadable spec is skipped (falls back to
    DEFAULT_CFG at lookup time). Temporary baseline = the ships' own stock stats."""
    table = {}
    # s41: scan BOTH *_government.json AND *_pirates.json (keyed by config.ID, e.g.
    # LT_FTR_1_GOV / LT_FTR_1_PIR) so pirate ships get their real stats, not DEFAULT_CFG.
    for gov in glob.glob(os.path.join(specs_dir, "*_government.json")) \
             + glob.glob(os.path.join(specs_dir, "*_pirates.json")):
        try:
            with open(gov) as f:
                g = json.load(f)
            conf = g.get("config", g)
            ship_id = conf.get("ID")
            ctrl_ref = conf.get("controlSpec")
            if not ship_id or not ctrl_ref:
                continue
            ctrl_path = os.path.join(specs_dir, os.path.basename(ctrl_ref))
            with open(ctrl_path) as f:
                c = json.load(f)
            ab_tank = float(c.get("afterBurnerTankSize", 30))
            ab_rech = float(c.get("afterBurnerRechargeRate", 1.3))
            max_hp  = float(conf.get("maxHealth", conf.get("startingHealth", DEFAULT_CFG[2])))
            regen   = float(conf.get("regenRate", 0.0))
            cfg = [
                float(c.get("maxSpeed", 108)),
                float(c.get("afterBurnerMultiplier", 2.5)),
                max_hp,         # 0x42c maxHealth -> ship+0x3d8 health at create (HUD bars read
                                #       health/0x42c via FUN_00426ef0; s58)
                ab_tank,        # 0x430 AB fuel tank — gates local AB in FUN_00531350
                ab_rech,        # 0x434 AB recharge rate
                1.0,            # 0x438 gun mount mult
                regen,          # 0x43c health regenRate (client tick regen, s58)
                1.0, 1.0, 1.0,  # 0x440/0x444/0x448 weapon mults
            ]
            table[ship_id] = cfg
            SHIP_REGEN[ship_id] = (regen, float(conf.get("regenDelay", 10.0)))
        except Exception as e:
            print(f"[cfg] skip {os.path.basename(gov)}: {e}")
    print(f"[cfg] loaded per-ship stats for {len(table)} ships")
    return table

SHIP_CFG = _load_ship_cfg()

# Per-ship max health for the Track A combat model. gs_stub is the authoritative server
# (the op3 client damage handler is FX-only, ship.cpp:0x5f8) so it owns HP in Python.
# Pulled from each ship's *_government.json config.maxHealth/startingHealth (s31).
DEFAULT_HP = 100.0
def _load_ship_hp(specs_dir=SPECS_DIR):
    """{config.ID: maxHealth} from *_government.json + *_pirates.json (s41: was gov-only ->
    pirate ships fell back to DEFAULT_HP=100; a 4000hp bomber died in one hit)."""
    table = {}
    for gov in glob.glob(os.path.join(specs_dir, "*_government.json")) \
             + glob.glob(os.path.join(specs_dir, "*_pirates.json")):
        try:
            with open(gov) as f:
                conf = json.load(f).get("config", {})
            sid = conf.get("ID")
            hp = conf.get("maxHealth", conf.get("startingHealth"))
            if sid and hp:
                table[sid] = float(hp)
        except Exception:
            pass
    print(f"[cfg] loaded HP for {len(table)} ships")
    return table
SHIP_HP = _load_ship_hp()

# ── Per-ship WEAPONS (s42). Source: ship json "weapons" array — entry[0] = primary
# cannon, entry[1] = secondary (rocket/torpedo/tracking missile/beam). Each weaponSpec
# json carries shot.poolID (the runtime shot-pool index — explicit, no guessing),
# shot.shotType ("networked" = safe to server-spawn; "Simulated"/"simulated" =
# CLIENT-ONLY, server-spawning asserts shot.cpp:565), shot.damage, shot.desiredSpeed
# and shotLifetime. This kills the "every ship fires the same nuclear torpedo" bug:
# pool/speed/lifetime/damage now follow the picked ship.
def _load_ship_weapons(specs_dir=SPECS_DIR):
    """{config.ID: {"primary": w, "secondary": w}} where w = {pool, networked, dmg,
    speed, life, count}. count = weaponCount * shots (volley size, for damage)."""
    media_root = os.path.dirname(os.path.dirname(os.path.dirname(specs_dir)))  # .../media
    table = {}
    for sf in glob.glob(os.path.join(specs_dir, "*_government.json")) \
            + glob.glob(os.path.join(specs_dir, "*_pirates.json")):
        try:
            with open(sf) as f:
                d = json.load(f)
            sid = d.get("config", {}).get("ID")
            weps = d.get("weapons")
            if not sid or not weps:
                continue
            slots = []
            for w in weps:
                with open(media_root + w["weaponSpec"]) as f:
                    wd = json.load(f)
                shot = wd.get("shot", {})
                slots.append({
                    "name": os.path.basename(w["weaponSpec"]).replace(".json", ""),
                    "pool": int(shot.get("poolID", -1)),
                    "networked": shot.get("shotType", "").lower() == "networked",
                    "dmg": float(shot.get("damage", 0.0)),
                    "speed": float(shot.get("desiredSpeed", 150.0)),
                    "life": float(wd.get("shotLifetime", 8.0)),
                    "arming": float(shot.get("armingTime", 0.0)),  # s45b: seconds before the
                    #   shot arms; an impact before this phases through (no detonation/damage)
                    "explrad": float(shot.get("explosionRadius", 0.0)),
                    "explmult": float(shot.get("explosionDamageMultiplier", 1.0)),  # s62: damage
                    #   to ships/turrets = damage × this (torpedo 2e6 × 0.001 = 2000)
                    "collision": shot.get("collision", ""),       # s62: shot hit radius source
                    "dmgtype": shot.get("damageType", ""),        # "torpedo" = hurts carriers
                    "bonus": float(shot.get("bonusDamagePercent", 0.0)),  # s62: ships take
                    #   max(damage, current hp × this) per hit (Ship takeDamage FUN_00533fd0)
                    "turn": float(shot.get("rotationRate", 0.0)),     # s62: homing rad/server tick
                    "lock": bool(wd.get("requiresLockOn", False)),    # s62: fired at a lock target
                    "trigger": bool(shot.get("useTrigger", False)),   # s74: fire again = detonate
                    "awards_kill": bool(shot.get("awardsTorpedoKill", False)),  # spec+0x99
                    "ignore_bullets": bool(shot.get("ignoreBullets", False)),  # s74: guns and
                    #   turret rounds pass through it (rockets) — spec+0x9b, FUN_00556b10
                    "count": int(w.get("weaponCount", 1)) * int(w.get("shots", 1)),
                })
            table[sid] = {"primary": slots[0],
                          "secondary": slots[1] if len(slots) > 1 else None}
        except Exception as e:
            print(f"[cfg] weapons skip {os.path.basename(sf)}: {e}")
    print(f"[cfg] loaded weapons for {len(table)} ships")
    return table
SHIP_WEAPONS = _load_ship_weapons()

# ── s70: SHIP UPGRADES (upgrades.py) — the owner's upgrade levels scale the ship at spawn ─────────
# The retail client computes a ship's 10 config floats as upgradeMult × spec (FUN_00532c60) from the
# owner's inventory, but a pure client takes them from the Ship CREATE — so gs_stub applies the
# owner's bought upgrades (ubernet_stub store -> mbdata item table) to every create of that ship
# (own ship, remote copies, tube spawn) and to the server-owned max HP and regen. The missile /
# torpedo / beam mults ride the create; the server secondary sim is unchanged.
SHIP_UPGRADES = os.environ.get("MB_SHIP_UPGRADES", "1") != "0"

def _load_upgrade_masks(specs_dir=SPECS_DIR):
    """{config.ID: upgrade category bitmask} from each ship spec's config.upgrades."""
    table = {}
    for sf in glob.glob(os.path.join(specs_dir, "*_government.json")) \
            + glob.glob(os.path.join(specs_dir, "*_pirates.json")):
        try:
            with open(sf) as f:
                conf = json.load(f).get("config", {})
            if conf.get("ID"):
                table[conf["ID"]] = upgrades.ship_mask(conf.get("upgrades"))
        except Exception:
            pass
    print(f"[cfg] loaded upgrade categories for {len(table)} ships")
    return table
SHIP_UPGRADE_MASK = _load_upgrade_masks()

def _upgrade_mults(c, spec=None):
    """{bit: multiplier} from c's bought upgrades for `spec` (default c.spec); {} = stock ship."""
    spec = spec or c.spec
    if not SHIP_UPGRADES or c.is_dummy or c.player_id is None:
        return {}
    try:
        owned = [i["Annotation"] for i in STORE.items(c.player_id)
                 if upgrades.item_level(i["ObjectName"])]
    except Exception as e:
        log(f"  [upgrades] {c.name}: inventory read failed: {e}")
        return {}
    return upgrades.multipliers(upgrades.owned_levels(owned, spec), SHIP_UPGRADE_MASK.get(spec, 0))

def _ship_cfg(c):
    """The 10 Ship config floats for c's current ship with its upgrades applied."""
    return upgrades.apply_config(SHIP_CFG.get(c.spec, DEFAULT_CFG), c.upgrade_mults)

def _load_pool_dmg(specs_dir=SPECS_DIR):
    """{poolID: damage} from every weapon spec json. s42b: the primary-fire burst's
    per-bullet f32 'damage' arrives as 1.0 (the client doesn't fill it; the engine's
    server derives damage from weaponSpecIdx) — so adjudicate per bullet via this
    table keyed by the burst's widx."""
    media_root = os.path.dirname(os.path.dirname(os.path.dirname(specs_dir)))
    table = {}
    for wf in glob.glob(os.path.join(media_root, "roids", "specs", "weapons", "*.json")):
        try:
            with open(wf) as f:
                shot = json.load(f).get("shot", {})
            if "poolID" in shot:
                table[int(shot["poolID"])] = float(shot.get("damage", 0.0))
                POOL_BONUS[int(shot["poolID"])] = float(shot.get("bonusDamagePercent", 0.0))
        except Exception:
            pass
    print(f"[cfg] loaded dmg for {len(table)} shot pools")
    return table
POOL_BONUS = {}     # {poolID: bonusDamagePercent} — ships take max(damage, health × this) per hit
POOL_DMG = _load_pool_dmg()

def repl_create_ship(net_id, spec_name="mamba", owner_nid=1, ship_state=0,
                     pos=None, orient=None, cfg=None):
    """Ship create (obj_type=4) — spawn the local player's flyable ship.
    Client Ship::Deserialize (debug FUN_00533380) first-time read order:
      [VLE dirty][VLE spec_len][spec][VLE owner_nid+1][10x4B config floats]
      (if dirty&0x10) 3x4B pos ; (if dirty&0x40) 4x4B orient quat (x,y,z,w; else identity)
      ; <bind: FUN_0052f840>
      (if dirty&0x1)  1B -> ship+0xf8 (launch-state enum)
    dirty=0 skips everything past the config floats (the OLD behavior: ship is born
    inert at state 0 -> "Launching in 0" forever). ship_state!=0 sets dirty bit 0x1
    and appends ONE trailing byte = ship+0xf8 (1=FLYING) so the ship launches.
    owner_nid+1 -> FUN_004e9540(owner_nid) -> Player; an owner == LOCAL player makes
    this the local/followed ship. spec_name is the json config.ID (e.g. LT_FTR_1_GOV)."""
    nb = spec_name.encode()
    # dirty bits (Ship::Deserialize FUN_00533380): 0x01=launch-state byte,
    # 0x10=position vec3, 0x40=orientation quat (else identity). Spawning at a tube
    # needs 0x10 (and 0x40 to face out). NOTE: any of bits 0x7e (incl. pos 0x10)
    # triggers the movement-apply block, which reads ONE extra interp float — so a
    # positioned create ends with that trailing float. This matches the real server
    # protocol (our old no-position create was the anomaly that spawned ships at 0,0,0).
    dirty = 0x00
    if ship_state: dirty |= 0x01
    if pos is not None: dirty |= 0x10
    if orient is not None: dirty |= 0x40
    p = vle(1) + vle(net_id) + vle(OBJ_SHIP)
    p += bytes([dirty])              # dirty flags
    p += vle(len(nb)) + nb            # spec name (json config.ID)
    p += vle(owner_nid + 1)          # owner = net_id + 1 (0 = none)
    # 10x4B config-floats block, ship+0x424..0x448 (Ship::Deserialize FUN_00533380).
    # Decoded 2026-06-03 from bind FUN_0052f840 + launch-tick FUN_00531350 + weapon
    # ctor FUN_0056ffe0 (turret ctor FUN_0056a070 proves the weapon scalars' neutral
    # value is 1.0). Layout / meaning:
    #   0x424 throttle MAX speed (cruise cap)            -> 108 (= maxSpeed). The throttle
    #         clamp FUN_00531240 does ship+0x184=clamp(target,minSpeed,smoothed(0x424)),
    #         so 0x424 is the top speed the throttle can command. Was 1.0 -> throttle
    #         pinned at ~minSpeed (the "~10%" cap); afterburner bypasses it -> full.
    #   0x428 afterburner speed multiplier AND launch-fling scalar (DUAL-USE) -> real
    #         afterBurnerMultiplier (1.5-2.75, Mamba 2.5). In FLYING (FUN_00531350 state 1,
    #         afterburner-on branch) AB target speed = maxSpeed(0x424)*0x428, so 1.0 = NO
    #         boost (the "afterburner doesn't go faster" bug, s48 2026-06-15). Same field
    #         scales the tube fling (state 3 = 0x424*0x428) + launch time (550/(0x424*0x428*0.5),
    #         K=0.5 confirmed s53). ★ The tube velocity (maxSpeed*0x428 ~= 270) is held for the
    #         ENTIRE state-3 duration, NOT "a couple frames"; velocity*duration = 550/0.5 = 1100u
    #         is the engine's constant tube travel. Our 10s backstop overrode that -> 2700u
    #         overshoot (s53). ★ 0x428 is CREATE-ONLY (Deserialize config block gated ship+0x118==0)
    #         so it can't be lowered for launch then raised for AB — the dual-use is locked.
    #   0x42c ★s58 = shipConfig **maxHealth** (FUN_00532c60: mult(4) * config+0x8c). The
    #         ctor copies it into ship+0x3d8 = current HEALTH, and the HUD health fraction
    #         FUN_00426ef0 = [0x3d8]/[0x42c]. (s31..s57 sent afterBurnerTankSize=30 here,
    #         so every client ship had 30 HP and the s46 "-22 cratered the bar" test was
    #         the HEALTH bar working, not an AB gauge.)
    #   0x430 afterBurnerTankSize (controlSpec+0x14): the dead-reckon AB fuel cap in
    #         FUN_00531350 (param_2[0x45] = clamp(fuel+dt*0x434, 0, 0x430)). Was 1.0 ->
    #         local AB drained in ~0.2s and cut out (s48).
    #   0x434 afterBurnerRechargeRate (controlSpec+0x18) -> abRecharge
    #   0x438 gun mount multiplier (FUN_0056ffe0 +0x18)  -> 1.0
    #   0x43c ★s58 = shipConfig **regenRate** (config+0x90): the ship tick FUN_00531590
    #         does health(0x3d8) += dt*0x43c, clamped to 0x42c, once ship+0x3dc (time since
    #         last damage, reset by the op3 FX handler) exceeds config+0x94 regenDelay.
    #   0x440 rocket mount mult, cfg-flag 0x80           -> 1.0
    #   0x444 rocket mount mult, cfg-flag 0x100          -> 1.0
    #   0x448 weapon mult (default/both)                 -> 1.0
    # Launch math (FUN_00531590 state 2): ship+0xfc = 550 / (0x424*0x428*K) + gametime,
    # tube velocity (FUN_00531350 state 3) = 0x424*0x428 forward. BOTH require 0x424,
    # 0x428 != 0 (zeros = NaN launch time + no tube motion = the "stuck in hangar" bug).
    # Per-ship values pulled from each ship's controlSpec json (SHIP_CFG); the rest are
    # safe constants (launch scalars + no-upgrade weapon mults = 1.0).
    cfg = cfg or SHIP_CFG.get(spec_name, DEFAULT_CFG)     # s70: cfg = the owner's upgraded floats
    p += struct.pack("<10f", *cfg)
    # Field order in Deserialize: pos (0x10), orient (0x40), state byte (0x1),
    # then the 0x7e movement block's leading interp float (present iff dirty & 0x7e).
    if pos is not None:
        p += struct.pack("<3f", *pos)
    if orient is not None:
        p += struct.pack("<4f", *orient)
    if ship_state:
        p += bytes([ship_state & 0xFF])   # ship+0xf8 launch-state (dirty 0x1)
    if dirty & 0x7e:
        # ★s38 CLOCK-DOMAIN FIX (winedbg 2026-06-08): this interp scalar SEEDS the
        # remote ship's playback clock (ship+0x294) via the create's first movement-
        # apply (gate clock=-1.0 from bind -> SEED). Sending 0.0 seeded the clock into
        # the WRONG domain (0.0 + client wall-clock), leaving it ~0.47s AHEAD of the
        # sender-off3 sample stream -> no future sample to interp toward -> forward
        # dead-reckon = frozen rotation / "extremely delayed". A NEGATIVE seed keeps
        # clock<0 so the FIRST real repl_update_ship_transform re-seeds it to a genuine
        # in-domain sample_t. Spawn pos/orient still apply. winedbg clockwatch:
        # HIT3 clock=10.60 vs sample_t=10.13 (gap +0.47).
        p += struct.pack("<f", -1.0)      # movement-apply block interp scalar (defer clock seed)
    return p

def repl_update_ship_state(net_id, state):
    """Ship STATE UPDATE. ★2026-06-03: the replicator client dispatcher (debug
    FUN_00734400, found via winedbg bt of Ship::Deserialize) reads a msg-type varint:
      0=timing/ack  1=CREATE-OR-UPDATE  2=process(clientProcessMessage)  3/4=other.
    case 1: read net_id -> lookup mObjects[net_id]; if it EXISTS, go STRAIGHT to
    Deserialize (NO objtype read); only if absent does it read objtype + instantiate.
    So the UPDATE wire OMITS the objtype byte that the CREATE includes:
      CREATE: [1][net_id][objtype][deser...]
      UPDATE: [1][net_id][deser...]            <- this
    Deserialize on the existing Ship (ship+0x118!=0) skips both create-only blocks and
    reads only dirty-gated fields; dirty=0x01 -> exactly ONE byte -> ship+0xf8.
    (Prior bug: we sent the objtype byte on updates -> Deserialize read it as the dirty
    mask -> misparse -> dropped, ship stuck at its create state.)
    Wire: [1][net_id][0x01 dirty][state byte]."""
    return vle(1) + vle(net_id) + bytes([0x01, state & 0xFF])

def repl_update_ship_health(net_id, hp):
    """Ship HEALTH UPDATE — the wire the real server used to move the HUD health bars.
    ★s58 (2026-09-09, static RE of mb_debug): the client's health field is **ship+0x3d8**
    (mislabeled "AB fuel" since s46). Proof chain:
      • Ship::takeDamage (server, FUN_00533fd0 = Damageable vtable[2], ship.cpp:0x565) does
        `this+0x3c0 -= dmg` with this = Damageable = ship+0x18 -> ship+0x3d8, then calls
        FUN_00534230 (op1 death) when it drops below 0.
      • The server's dirty-mask builder (0x536cc5) sets **dirty 0x80** when the snapshot's
        +0x4c (= ship+0x3d8 at last send, Ship::Serialize FUN_005331f0) != ship+0x3d8.
      • Ship::Deserialize FUN_00533380: `if (dirty & 0x80) ship+0x3d8 = f32` — NOT gated on
        is-local, so it lands on the victim's own ship too (same as the dirty-0x1 state byte).
      • HUD: FUN_00426ef0 = health/maxHealth = [ship+0x3d8]/[ship+0x42c]; called by the
        per-frame HUD update FUN_0041dbc0 both for the local dashboard (-> FUN_0044a290
        param -> HumanUI+0xec -> 12-image damage bar) and in the remote-ship marker loop
        (-> FUN_004230b0, the ClientUI::roids::HealthBar under each ship), and by the ship
        tick for the low-health smoke.
    Deserialize reads the 0x80 field AFTER the 0x7e movement block and the 0x1 state byte,
    so a health-only update is just [1][nid][vle 0x80 = 80 01][f32 hp]."""
    return vle(1) + vle(net_id) + vle(0x80) + struct.pack("<f", float(hp))

def repl_player_launch_time(player_nid, secs):
    """Player UPDATE — drives the "Launching in N" hangar countdown. ★s54: Player::Deserialize
    (vtable @0x9058c4 slot5 @0x479c50) dirty bit 0x40 reads ONE f32 and sets
    player+0x50 = world+0x130 (the client's phase clock) + f32. The hangar overlay shows
    "Launching in N" = player+0x50 − clock, so f32 = seconds until the ship launches.
    The player object already exists (created with a name via _player_create_msg → player+0x4b=1),
    so this UPDATE skips Deserialize's create name-block and omits the objtype byte:
      [1][player_nid][dirty=0x40][f32 secs]
    NB: requires the overlay un-suppressed in the exe (patch_url_permanent.py
    MB_LAUNCH_COUNTDOWN=1, s54) — otherwise the text is patched out and nothing shows."""
    return vle(1) + vle(player_nid) + bytes([0x40]) + struct.pack("<f", float(secs))

def repl_ship_launched(ship_nid):
    """Ship SUBMSG op 0 — the client's OWN "I have launched" signal; hides the
    "Launching in N" hangar overlay the authentic way.

    ★s56 (static RE, mb_debug): the overlay is a UI widget at HumanUI+0x224, and its whole
    lifecycle hangs off the Ship object, NOT off any launch state:
      • CREATE:  Ship::Ship/init FUN_0052f840 @0x5301bb calls
                 (*(*(ship+0x100 mWorld)+0x104 client_ui))->vtable[0x3c] = FUN_00451310,
                 which news the widget into HumanUI+0x224 — but ONLY under the @0x530182 gate
                 `FUN_00536560(ship)` = `*(byte*)(ship+0x110)` = is-LOCAL-ship (s56b), so a
                 remote ship create never touches the overlay.
      • REMOVE:  Ship::clientProcessMessage FUN_00533ab0 **op 0** @0x533b16 calls the same
                 client_ui vtable[0x44] = FUN_004514d0: shows the team launch message
                 (team spec strings +0x138/+0x158, one-shot flag HumanUI+0x230), then
                 unparents the widget (HumanUI+0x214 container) and nulls HumanUI+0x224.
      • The death path Player op3 -> FUN_00478160 -> vtable[0x40] FUN_004512a0 removes the
        SAME widget but also clears mShip + runs "lost ship" (that's why OP3_LAUNCH is a
        regression at launch — op 0 is the "gentler clear" that comment asked for).
    The per-frame draw gate (HumanUI vtable[0x58] FUN_0044f890 -> base FUN_00421d10) is only
    chat-open (+0x17c) / in-game-menu (+0x234 mInGameMenu) / ui::Root activated (root+0x74 =
    app window focus) / roster non-empty / local player HAS a ship / no popup child (+0xd8) —
    NOTHING launch-related, which is why the text stuck forever with the ship in flight.
    Payload is the bare op byte (FUN_00411390 reads 1 byte, op 0 takes no fields).
    ★ SEND IT EXACTLY ONCE PER SHIP SPAWN. A second op 0 runs the removal with +0x224 already
    NULL, and FUN_00576760(child=NULL) asserts `item && item->parent() == this`
    (engine/ui/ui.cpp:332) — that killed a client on hardware, see s56b.
    SAFETY: FUN_004514d0 derefs *(player+0x4c mTeam)+4 with no null check — safe here because
    _player_create_msg already creates the player with dirty 0x02 + zigzag(carrier_idx), which
    is what sets player+0x4c (Player::Deserialize FUN_00479c50 bit 0x02 -> world+0x10c[team]).
    Wire: [2][ship_nid][0x00]."""
    return repl_submsg(ship_nid, bytes([0x00]))

def repl_update_ship_transform(net_id, pos, orient, vel=(0.0, 0.0, 0.0), interp=0.0,
                               fire=None, aim=None):
    """Ship TRANSFORM UPDATE (server->client) for a REMOTE ship: type-1 update routed to
    Ship::Deserialize (client-apply path), NOT the [2][nid][00] state stream (that runs
    Ship::serverProcessMessage which asserts isServer -> crashes a client).

    ★s24 DEAD-RECKON FIX: the per-ship tick FUN_00531590 ALWAYS advances the ship's 0x294
    physics buffer via the flight integrator FUN_00531350 (dead reckoning), regardless of
    local/remote. The is_local binary patch only stops the SECOND (0x17c) sim; for a remote
    ship the renderer now mirrors 0x294, which is still extrapolated by VELOCITY between our
    snapshots. So the velocity MUST be correct or the ship drifts/overshoots ("goes faster").
    The wire vecD is mis-scaled, so instead we pass an EXPLICITLY COMPUTED velocity
    (delta-pos / delta-t across successive snapshots, world units/s) into the 0x20 vel field.
    With correct vel, extrapolation between snapshots is accurate and each snapshot re-anchors
    position. pos goes to both 0x10 (FUN_00536d90, vecC/0x294 buffer) and 0x100 (ship+0x16c).
    Deserialize field order (FUN_00533380) for dirty 0x170: 0x10 3f pos (pre-block),
    0x40 4f orient (pre-block); 0x7e block -> 1f interp lead, [0x2 fire bools], 0x20 3f vel;
    then 0x100 3f pos. dirty >= 0x80 -> VLE-encoded.
    Wire: [1][nid][vle dirty][3f pos][4f orient][1f interp]([3B fire])[3f vel][3f aim].

    s44 FIRING: pass fire=(b0,b1[,b3]) to set dirty bit 0x2 — the 0x2 block in
    Ship::Deserialize reads exactly three bytes (b0->ship+0x178, b1->0x179 for a remote
    ship, b3->ship+0x180) IN THE BLOCK, AFTER the interp lead and BEFORE the 0x20 vel
    (source bit order: 0x10,0x40,0x2,0x4,0x8,0x20). Setting 0x178/9 makes the remote ship's
    weapon tick draw its muzzle/tracer. pass aim=(x,y,z) to send the real crosshair world
    point as the 0x100 field (-> ship+0x16c, the gun convergence point) so tracers point
    correctly; default aim=pos keeps the historical behaviour (aim-at-self, harmless)."""
    dirty = 0x10 | 0x20 | 0x40 | 0x100
    if fire is not None:
        dirty |= 0x02
    p = vle(1) + vle(net_id) + vle(dirty)
    p += struct.pack("<3f", *pos)            # 0x10  vecC field (-> 0x294 dead-reckon buffer)
    p += struct.pack("<4f", *orient)         # 0x40  orientation
    p += struct.pack("<f", interp)           # 0x7e block leading interp float (sample timestamp)
    if fire is not None:                     # 0x2  primary-firing bools (in-block, pre-vel)
        b0, b1 = (tuple(fire) + (0, 0))[:2]
        b3 = fire[2] if len(fire) > 2 else 0
        p += bytes([1 if b0 else 0, 1 if b1 else 0, 1 if b3 else 0])
    p += struct.pack("<3f", *vel)            # 0x20  velocity (computed dpos/dt)
    p += struct.pack("<3f", *(aim if aim is not None else pos))  # 0x100 ship+0x16c aim point
    return p

def repl_create_shot(net_id, spec_idx, owner_nid, shooter_nid, target_nid,
                     pos, quat, vel, scalar=1.0):
    """NetPersistentShot CREATE (obj_type=OBJ_SHOT=5) — spawn a secondary-weapon
    projectile (missile/torpedo). Reversed from NetPersistentShot::Deserialize
    FUN_00558480 (RepObj-base vtable slot5). NO leading dirty byte (it just checks
    bytes-remaining via FUN_0042ff70). Wire after [1][nid][5]:
      [zz owner_nid -> Player][zz shooter_nid -> Shooter/ship, -1=none]
      [zz target_nid -> Targetable, -1=none][vle spec_idx -> shot-pool index]
      [3f pos][4f quat][3f vel][1f scalar]
    spec_idx indexes the shot-pool vector (manager+0x1c0); live probe found 22 pools
    (0..21 valid, idx 13 null), so any 0..21 is crash-safe to try. owner=local player
    (1), shooter=ship (NID_SHIP=5), target=-1 (no lock; arena has no enemies)."""
    p = vle(1) + vle(net_id) + vle(OBJ_SHOT)
    p += zigzag(owner_nid)
    p += zigzag(shooter_nid)
    p += zigzag(target_nid)
    p += vle(spec_idx)
    p += struct.pack("<3f", *pos)
    p += struct.pack("<4f", *quat)
    p += struct.pack("<3f", *vel)
    p += struct.pack("<f", scalar)
    return p

def repl_damage(ship_nid, dmg, impact=(0.0, 0.0, 0.0),
                instigator_nid=-1, weapon_idx=-1, idx2=-1):
    """Ship DAMAGE event (server->client). Routed to Ship::clientProcessMessage
    (FUN_00533ab0) message type 3 -> FUN_0042f330 parses a DamageInfo, then
    FUN_00534ca0 (ship.cpp:0x5f8, asserts !isServer) renders it: hit FX on remote
    ships, damage-indicator numbers for the local player. Decoded 2026-06-08 (s39).
    The client handler is FX-ONLY — gs_stub owns the authoritative HP.
    DamageInfo wire (read order FUN_0042f330):
      [uvarint weaponSpecIdx]  (FUN_00411450; -1 -> 0xFFFFFFFF = none/no-FX)
      [3f impact x,y,z]        (FUN_00411510)
      [svle instigatorNid]     (FUN_00411410; attacker roids::Player nid, -1=none)
      [svle idx2]              (FUN_00411410; FUN_00412320 lookup, -1=none/safe)
      [f32 damage]             (FUN_00411510; HP removed)"""
    p  = bytes([0x03])                          # Ship clientProcessMessage type 3 = damage
    p += vle(weapon_idx & 0xFFFFFFFF)           # uvarint; -1 -> 0xFFFFFFFF (client cmp == -1)
    p += struct.pack("<3f", *impact)            # impact world pos
    p += zigzag(instigator_nid)                 # signed VLE attacker Player nid (-1 = none)
    p += zigzag(idx2)                           # signed VLE (-1 = none)
    p += struct.pack("<f", float(dmg))          # damage amount
    return repl_submsg(ship_nid, p)             # -> [2][ship_nid][03]...

def repl_death(ship_nid):
    """Ship DEATH (server->client). Ship::clientProcessMessage type 1 = FUN_00535180
    (death/explosion FX, killcam gate). The server emits this op1 at mHealth<0 from
    FUN_00534230 (same op1 the turret death uses). Decoded 2026-06-08 (s39b).
    Reads no wire fields -> bare opcode."""
    return repl_submsg(ship_nid, bytes([0x01]))

def repl_turret_damage(turret_nid, dmg, impact=(0.0, 0.0, 0.0),
                       instigator_nid=-1, weapon_idx=-1, idx2=-1):
    """Turret DAMAGE FX (server->client). Turret::clientProcessMessage (FUN_0056ac50)
    op0 -> FUN_0042f330 parses a DamageInfo (SAME wire as ship op3 / repl_damage) and
    applies hit FX; turret HP is server-owned (gs_stub). weapon_idx must be >=0 or the
    client treats it as 'none' and skips the FX."""
    p  = bytes([0x00])                          # Turret clientProcessMessage op0 = damage
    p += vle(weapon_idx & 0xFFFFFFFF)
    p += struct.pack("<3f", *impact)
    p += zigzag(instigator_nid)
    p += zigzag(idx2)
    p += struct.pack("<f", float(dmg))
    return repl_submsg(turret_nid, p)           # -> [2][turret_nid][00]...

def repl_turret_death(turret_nid):
    """Turret DEATH/explosion (server->client). Turret::clientProcessMessage op1 ->
    FUN_0056b2d0 (explosion FX + teardown). No payload."""
    return repl_submsg(turret_nid, bytes([0x01]))

def repl_turret_target(turret_nid, target_nid):
    """Turret AIM-target UPDATE (server->client) — makes the barrel visually track a ship.
    An UPDATE [1][nid][dirty][...] re-runs Turret::Deserialize (FUN_0056a970); since the
    turret already exists its this+0xf0 = type (0) != -1, so the CREATE block is skipped and
    only the dirty fields apply (verified s48). dirty&0x10 reads a PLAIN-LEB128 nid
    (FUN_00411450), looks it up in the net-object table (FUN_00735a90 — bounds-checked,
    returns NULL out of range) and __RTDynamicCast's it to Targetable -> this+0x14c; a value
    that reads as int<0 stores NULL (idle, FUN_004556e0). The target then flows into the
    TurretShadowState render snapshot (FUN_0056a8b0 -> +0x2c via FUN_0055abc0), which drives
    the barrel orientation, so the gun continuously tracks the LIVE target node between
    updates (we only re-send when WHICH target changes, not per frame).

    CRASH-SAFE: the table lookup is bounds-checked and the dynamic cast is null-safe, so an
    unknown/stale nid simply idles — no exception (this retires the old RTDynamicCast fear).
    NID IS PER-RECIPIENT: the targeted player sees its own ship as NID_SHIP(5); every other
    client sees it as victim.rship. target_nid<0 (e.g. -1 -> 0xFFFFFFFF) => idle/no aim."""
    return vle(1) + vle(turret_nid) + bytes([0x10]) + vle(target_nid & 0xFFFFFFFF)

def repl_turret_fireflag(turret_nid, on):
    """Turret +0x170 byte UPDATE (dirty&0x08). s49 PROBE for the fire visual: +0x170 is the
    turret's single streamable state byte (buildShadowState copies it to shadow+0x28); it's the
    best candidate for a 'firing' flag (analog of the ship's +0x178 firing bools that make the
    ship's weapon tick draw muzzle/tracer on remotes). Deserialize dirty&8 just stores the byte
    (FUN_00411390), so setting it is safe; whether it triggers the turret's own weapon fire is
    what we're testing. Held =1 while firing (ship-bool semantics)."""
    return vle(1) + vle(turret_nid) + bytes([0x08]) + bytes([1 if on else 0])

def repl_turret_orient(turret_nid, quat):
    """Turret AIM ORIENTATION UPDATE (server->client) — actually swings the model. An UPDATE
    re-runs Turret::Deserialize; dirty&0x04 reads 4 floats into this+0x10c (FUN_00410e60), the
    same field the create block seeds with the mount quat. +0x10c is what the render snapshot
    copies (slot4 FUN_0056a8b0 -> shadow+0x18 via the FUN_007a65c0 slerp) and draws, so this is
    the lever that VISIBLY rotates the turret. World-space quat, order (x,y,z,w) — same as the
    create-block orient. Broadcast to all (world-space => identical on every client). The client
    slerps between updates, so even our ~per-volley cadence reads as a smooth swing."""
    return vle(1) + vle(turret_nid) + bytes([0x04]) + struct.pack("<4f", *quat)

def repl_update_turret_health(turret_nid, hp):
    """Turret HEALTH UPDATE — drives the HealthBar under a turret (s59, static RE).
    Turret health = **turret+0xf8**: the ctor FUN_0056a070 inits it from turretSpec+4
    (= json `startingHealth`, heavy 10000 / hangar 20000, loader FUN_004ede40); the server's
    Turret::takeDamage FUN_0056ade0 (`this` = Damageable = turret+0x18, `+0xe0 -= dmg`) is the
    same field; Turret::Serialize FUN_0056a8b0 snapshots it FIRST (snapshot+8) = dirty bit
    **0x01**, and Turret::Deserialize FUN_0056a970 `dirty&1` reads ONE f32 into +0xf8. The HUD
    marker loop (FUN_0041dbc0, hud_icon_turret_white.png) draws +0xf8 / spec+4 via
    FUN_00427140. The value MUST be on the client's spec scale (see TURRET_SPEC_HP), not on
    gs_stub's TURRET_HP balance scale. Wire: [1][tnid][0x01][f32]."""
    return vle(1) + vle(turret_nid) + bytes([0x01]) + struct.pack("<f", float(hp))

def repl_update_carrier_health(carrier_nid, hp):
    """Carrier HEALTH UPDATE — drives the carrier HealthBar (s59, static RE of carrier.cpp).
    Carrier health = **carrier+0xd4**: bind FUN_0040f1d0 sets it from carrierSpec+0xc4, which
    the CarrierSpec ctor hardcodes from the constant @0x8f73b8 = **30,000,000** (the carrier
    json has no health field; a raw torpedo is 2,000,000 -> 15 torpedoes). Carrier::takeDamage
    FUN_00410360 (`this` = Damageable = carrier+0x18, `+0xbc -= dmg`, "carrier is under
    attack!" toast) is the same field. Carrier::Serialize FUN_0040fdd0 snapshots +0xd4 first
    (dirty **0x01**) and the dirty builder (0x40fda2) ftol's it: Carrier::Deserialize
    FUN_0040fe10 `dirty&1` reads a **signed VLE INTEGER** (FUN_00411410) and stores
    float(int) into +0xd4. HUD: FUN_004270c0 = +0xd4 / spec+0xc4 in the carrier marker loop
    (hud_icon_carrier_white.png). Wire: [1][nid][0x01][zigzag int(hp)]."""
    return vle(1) + vle(carrier_nid) + bytes([0x01]) + zigzag(int(max(0.0, hp)))

def repl_carrier_damage(carrier_nid, dmg, impact=(0.0, 0.0, 0.0),
                        instigator_nid=-1, weapon_idx=-1, idx2=-1):
    """Carrier DAMAGE FX (server->client). Carrier::clientProcessMessage FUN_0040ffe0 op0 ->
    FUN_0042f330 parses the SAME DamageInfo wire as ship op3 / turret op0 and hands it to the
    Damageable FX slot (hit sparks). FX only; the value rides repl_update_carrier_health."""
    p  = bytes([0x00])
    p += vle(weapon_idx & 0xFFFFFFFF)
    p += struct.pack("<3f", *impact)
    p += zigzag(instigator_nid)
    p += zigzag(idx2)
    p += struct.pack("<f", float(dmg))
    return repl_submsg(carrier_nid, p)

def repl_carrier_death(carrier_nid):
    """Carrier DEATH (server->client): Carrier::clientProcessMessage op1 -> FUN_00410890 =
    the big explosion cue + FX at the hull (no payload)."""
    return repl_submsg(carrier_nid, bytes([0x01]))

def _ray_aabb_hit(origin, direction, center, half, max_range):
    """Slab test: distance along the (normalised) ray to the first face of the axis-aligned
    box (center, half-extents), or None if it misses / is behind / beyond max_range. The
    carriers spawn with the identity orientation, so their hull box is axis-aligned."""
    dlen = math.sqrt(sum(c * c for c in direction)) or 1.0
    d = tuple(c / dlen for c in direction)
    t0, t1 = 0.0, max_range
    for i in range(3):
        lo, hi = center[i] - half[i], center[i] + half[i]
        if abs(d[i]) < 1e-9:
            if origin[i] < lo or origin[i] > hi:
                return None
            continue
        ta = (lo - origin[i]) / d[i]
        tb = (hi - origin[i]) / d[i]
        if ta > tb:
            ta, tb = tb, ta
        t0, t1 = max(t0, ta), min(t1, tb)
        if t0 > t1:
            return None
    return t0

def _carrier_ray_span(c, origin, direction, half, max_range):
    """_ray_aabb_span against a carrier's hull box, which is axis-aligned in the CARRIER's frame:
    turn the ray into carrier-local coordinates first (a no-op for a yaw-0 carrier)."""
    frame = c.get("frame")
    if frame is None or not frame.yaw:
        return _ray_aabb_span(origin, direction, c["pos"], half, max_range)
    return _ray_aabb_span(frame.to_local(origin), frame.unrotate(direction), (0.0, 0.0, 0.0),
                          half, max_range)

def _ray_aabb_span(origin, direction, center, half, max_range):
    """(entry, exit) distances of the ray through the box, or None. entry is 0 when the
    origin is already inside."""
    dlen = math.sqrt(sum(c * c for c in direction)) or 1.0
    d = tuple(c / dlen for c in direction)
    t0, t1 = 0.0, max_range
    for i in range(3):
        lo, hi = center[i] - half[i], center[i] + half[i]
        if abs(d[i]) < 1e-9:
            if origin[i] < lo or origin[i] > hi:
                return None
            continue
        ta = (lo - origin[i]) / d[i]
        tb = (hi - origin[i]) / d[i]
        if ta > tb:
            ta, tb = tb, ta
        t0, t1 = max(t0, ta), min(t1, tb)
        if t0 > t1:
            return None
    return t0, t1

def _cross(a, b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])

def _qrot(q, v):
    """Rotate vec3 v by quaternion q=(x,y,z,w). (v + 2w(q×v) + 2 q×(q×v).)"""
    x, y, z, w = q
    tx = 2.0*(y*v[2]-z*v[1]); ty = 2.0*(z*v[0]-x*v[2]); tz = 2.0*(x*v[1]-y*v[0])
    return (v[0]+w*tx+(y*tz-z*ty), v[1]+w*ty+(z*tx-x*tz), v[2]+w*tz+(x*ty-y*tx))

def _norm(v):
    l = math.sqrt(v[0]*v[0]+v[1]*v[1]+v[2]*v[2]) or 1.0
    return (v[0]/l, v[1]/l, v[2]/l)

def _mat_to_quat(r):
    """3x3 rotation matrix (row-major tuple of 3 rows) -> quaternion (x,y,z,w)."""
    (m00,m01,m02),(m10,m11,m12),(m20,m21,m22) = r
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        return ((m21-m12)/s, (m02-m20)/s, (m10-m01)/s, 0.25*s)
    if m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        return (0.25*s, (m01+m10)/s, (m02+m20)/s, (m21-m12)/s)
    if m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        return ((m01+m10)/s, 0.25*s, (m12+m21)/s, (m02-m20)/s)
    s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
    return ((m02+m20)/s, (m12+m21)/s, 0.25*s, (m10-m01)/s)

def _aim_quat(src, dst, fwd=None, up=None, world_up=None):
    """ROLL-CONSTRAINED look-at quaternion (x,y,z,w): rotates the turret so its local forward
    axis (TURRET_FWD = barrel) points src->dst AND its local up axis (TURRET_UP) stays aligned
    with world up — keeps the hinge upright instead of free-rolling (which clips the mount into
    the body). Builds the world basis (f, u', s') from the aim dir + world up and maps the local
    basis (fwd, up, fwd×up) onto it: R = f⊗fwd + u'⊗up + s'⊗(fwd×up). If src==dst, identity.
    world_up is per-turret (side-wall turrets use their wall normal, not world +Z)."""
    fwd = _norm(fwd if fwd is not None else TURRET_FWD)
    up  = _norm(up  if up  is not None else TURRET_UP)
    dx = (dst[0]-src[0], dst[1]-src[1], dst[2]-src[2])
    if math.sqrt(dx[0]*dx[0]+dx[1]*dx[1]+dx[2]*dx[2]) < 1e-6:
        return (0.0, 0.0, 0.0, 1.0)
    f = _norm(dx)                                   # world barrel dir
    wup = world_up if world_up is not None else TURRET_WORLD_UP
    if abs(f[0]*wup[0]+f[1]*wup[1]+f[2]*wup[2]) > 0.999:   # barrel ~vertical: world up degenerate
        wup = (0.0, 1.0, 0.0)                       # fall back to carrier long axis
    uw = _norm((wup[0]-(wup[0]*f[0]+wup[1]*f[1]+wup[2]*f[2])*f[0],   # Gram-Schmidt world up
                wup[1]-(wup[0]*f[0]+wup[1]*f[1]+wup[2]*f[2])*f[1],
                wup[2]-(wup[0]*f[0]+wup[1]*f[1]+wup[2]*f[2])*f[2]))
    sw = _cross(f, uw)                              # world side
    sl = _cross(fwd, up)                            # local side
    # R = f⊗fwd + uw⊗up + sw⊗sl ; R[i][j] = f[i]*fwd[j] + uw[i]*up[j] + sw[i]*sl[j]
    R = tuple(tuple(f[i]*fwd[j] + uw[i]*up[j] + sw[i]*sl[j] for j in range(3)) for i in range(3))
    return _mat_to_quat(R)

def repl_destroy(net_id):
    """Replicator DESTROY-OBJECT (server->client), msg type 3 = [3][net_id].
    Client dispatcher FUN_00734400 case 3 (client-only branch): reads ONE uvarint
    (the net_id), bounds-checks it against the object table, looks the slot up
    (FUN_00737b20) and removes/teardowns it (FUN_00744750 + map-erase). s42:
    untested hypothesis from static decomp — the only wire candidate for removing
    a replicated object (corpses, spent shots, leavers). Re-CREATE of the same
    nid after a destroy is the clean respawn path (a create on a LIVE nid would
    mis-parse: update payloads carry no objtype byte)."""
    return vle(3) + vle(net_id)

def parse_ship_state(data, ship_nid=5):   # default 5 = NID_SHIP (defined below)
    """Parse a client->server ship-state stream msg [2][NID_SHIP=5][00][...] (86 bytes),
    reversed from Ship state reader FUN_00533c10. Returns a dict of the fields we need
    to spawn a shot at the ship. Byte layout (after the 3-byte header):
      off3  f32 A          off7  bool       off8  f32 B
      off12 quat? 4f (block A, set via FUN_00536580)   off28 f32=1.0
      off32 vec3 C (FUN_00536d90)   off44 vec3 D (FUN_00536d60, ~velocity)
      off56 quat E 4f (FUN_00536d30, orientation)   off72/73 2 firing bools
      off74 vec3 @ship+0x16c  (AIM point, not hull pos)
    vecC (off32) is the stable hull world position. off74 = ship+0x16c is the AIM /
    crosshair world point (where the guns converge) — it diverges far from vecC because
    it tracks the camera/aim, not the hull. off72/73 = the two primary-firing bools
    (ship+0x178/0x179) the remote weapon tick consumes (s44). Returns None if too short."""
    if len(data) < 86 or data[:3] != bytes([0x02, ship_nid, 0x00]):
        return None
    f = lambda off: struct.unpack_from("<f", data, off)[0]
    vec = lambda off: (f(off), f(off + 4), f(off + 8))
    return {
        "interp": f(3),                        # off3 = interp/time lead (sample timestamp)
        "vecC": vec(32),                       # large; pos candidate / state pos
        "vecD": vec(44),                       # medium; ~velocity
        "quat": (f(56), f(60), f(64), f(68)),  # unit orientation quat
        "pos":  vec(74),                       # ship+0x16c, AIM point (NOT hull pos)
        "fire": (data[72], data[73]),          # ship+0x178/0x179 primary-firing bools (s44)
    }

def _read_vle(data, off):
    shift = 0; result = 0
    while True:
        b = data[off]; off += 1
        result |= (b & 0x7f) << shift
        if not (b & 0x80):
            return result, off
        shift += 7

def _read_zz(data, off):
    u, off = _read_vle(data, off)
    return ((u >> 1) ^ -(u & 1)), off

def parse_shot_event(data, ship_nid=5):   # default 5 = NID_SHIP (defined below)
    """Parse a client->server Ship SHOT-EVENT [2][shipNid][02][...] (the ACTUAL
    weapon fire, incl. torpedo). Reversed from Ship::serverProcessMessage subtype 2
    = FUN_00535a90: [zz weaponIdx][zz targetNid, -1=none][3f pos][4f quat]. The fire
    message carries the muzzle position + orientation, so we can spawn a projectile
    right here. (op7 [2][1][07] is only the fire-REQUEST, spammed during cooldown.)"""
    if len(data) < 5 or data[:3] != bytes([0x02, ship_nid, 0x02]):
        return None
    off = 3
    widx, off = _read_zz(data, off)
    tgt, off = _read_zz(data, off)
    if len(data) < off + 28:
        return None
    pos = struct.unpack_from("<3f", data, off); off += 12
    quat = struct.unpack_from("<4f", data, off)
    return {"widx": widx, "target": tgt, "pos": pos, "quat": quat}

def parse_primary_burst(data, ship_nid, op=0x01):
    """Parse a PRIMARY hitscan-fire burst [2][nid][op][...] (client->server). op=0x01 for
    ships (Ship::serverProcessMessage sub1), op=0x02 for turrets (Turret::serverProcessMessage
    accepts only op2 -> the SAME FUN_0042fbb0 handler, identical payload).
    From FUN_0042fbb0: reads a uvarint count, then
    `count` per-bullet DamageInfos (FUN_0042f330). Each DamageInfo:
      [uvarint weaponSpecIdx][3f DIRECTION (unit, world)][svle instigator][svle idx2][f32 dmg]
    The vec3 is the firing DIRECTION (a ~unit vector), NOT a hit position. s42: also
    returns each bullet's f32 DAMAGE — the client computes the real per-bullet number
    (weapon spec incl. its upgrades), so summing the burst gives the exact damage for
    this message, no rate guessing. Returns [(dir_vec3, dmg_f32), ...] or None.
    s47: the nid is a VARINT — turret nids (700+) are multi-byte, so decode it (don't
    assume the single byte data[1])."""
    if len(data) < 4 or data[0] != 0x02:
        return None
    try:
        nid, off = _read_vle(data, 1)
        if nid != ship_nid or data[off] != op:
            return None
        off += 1
        count, off = _read_vle(data, off)
        if count > 64:                       # sanity guard against a misparse
            return None
        bullets = []
        for _ in range(count):
            widx, off = _read_vle(data, off)                # weaponSpecIdx (shot-pool id)
            d = struct.unpack_from("<3f", data, off); off += 12   # firing direction
            _inst, off = _read_zz(data, off)                # instigator nid
            _idx2, off = _read_zz(data, off)                # team
            dmg = struct.unpack_from("<f", data, off)[0]; off += 4
            bullets.append((d, widx, dmg))
        return bullets
    except Exception:
        return None

def quat_forward(q):
    """World nose direction of an engine quaternion (x,y,z,w) — local -Y (s67 RE, see
    engine_quat). The old (w,x,y,z) / +Z guess turned homing-missile updates the wrong way."""
    return engine_quat.forward(q)

def player_deploy_ship(spec_idx=0, pos=(0.0, 0.0, 0.0), owner_nid=1,
                       carrier_idx=0, flag=0):
    """Player sub-message opcode 2 = SHIP DEPLOY (launch from hangar).
    Decoded 2026-05-30 (retail Player::HandleSubMsgClient FUN_0042ffc0 case2 →
    FUN_00412a70). Sub-payload after the opcode byte:
      [VLE spec_idx][4B px][4B py][4B pz][zz owner_nid][zz carrier_idx][4B flag]
    Deploy fires only if player+0x46 (local, set by op0) && player+0x64 (carrier
    bind, set by localPlayerTeamAssigned — CONFIRMED fired). spec_idx→world+0x190
    ship-spec table; owner_nid→replicator lookup; carrier_idx→Team list (world+0x10c in the
    debug build; the release-build offsets above are unverified there)."""
    p = bytes([0x02])                 # opcode 2 = deploy
    p += vle(spec_idx)                # ship-spec index (world+0x190[spec_idx])
    for f in pos:
        p += struct.pack("<f", f)     # spawn transform vec3
    p += zigzag(owner_nid)            # owner player net_id
    p += zigzag(carrier_idx)          # team index
    p += struct.pack("<I", flag & 0xFFFFFFFF)
    return p

def repl_mco_state(net_id, state, map_idx=0, game_mode=0, winner=-1,
                   mode_vetoes=0, level_vetoes=0, timer=300.0):
    """Replicator type-2 sub-message → MasterControlObject::HandleSubMsgClient
    (MCO vtable[6] @0x46e4f0, vftable @0x902a94; the MCO is a thin replicated
    proxy whose this+0x14 → RoidsWorld 'W', where all match state actually lives).
    Opcode 0 = world-state. Wire order = read order in FUN_0046e4f0 (★ RE
    2026-06-17; supersedes the stale FUN_0042bfd0 offsets — wire is unchanged):
      [op=0]
      [state  byte → W+0x134]
      [map    byte → W+0x120]   s68: level list index + 1 (FUN_0046edf0(byte-1)); 0 = no level
                                  (the lobby's "next level" panel shows a magenta box + no name)
      [GAME_MODE byte → W+0x12C] ★ gametype: 0=Carrier Assault, 2=Capture the Flag
                                  (drives scoring spec in FUN_0047c8f0 + CTF HUD)
      [winner zigzag-varint → W+0x148]   (object-nid lookup; -1 = none)
      [mode_vetoes  byte → W+0x13c]  s68: lobby "next match" veto count (NOT a faction byte —
      [level_vetoes byte → W+0x140]  only the lobby panel/tally read these; lobby_vote.py)
      [float32 timer → W+0x138 (= W+0x130 base + this)]
    On state change (old!=new) fires (W+0x104)->vtable[0x2c](old,new) = client
    match/screen transition (may be skipped if W+0x104 null on client)."""
    payload = bytes([0x00, state & 0xFF, map_idx & 0xFF, game_mode & 0xFF])
    payload += zigzag(winner)
    payload += bytes([mode_vetoes & 0xFF, level_vetoes & 0xFF])
    payload += struct.pack("<f", timer)
    return vle(2) + vle(net_id) + payload

def repl_mco_scoreboard(rows, header=""):
    """Replicator type-2 MCO sub-message, OPCODE 1 = text rows shown as a centre-screen TOAST
    (s52 GUI test — NOT the Tab table; that is the Player stats block, repl_player_stats).
    ★ RE 2026-06-21: MCO_HandleSubmsg FUN_0046e4f0 opcode-1 branch reads
      [op=1][count zigzag-svarint]
      count==0 -> [1 string]              -> FUN_00421200(W+0x104, str)  (single line)
      count>0  -> [header string][row string × count]
                                          -> FUN_00421370(W+0x104, header, rows[])
    Each string = [varint len (plain LEB128)][utf-8 bytes] (FUN_0046ec00 -> Stream_
    ReadVarint + bytes). FUN_00421370 just sets free-text rows on the scoreboard UI
    (W+0x104 +0x164), so the column layout is ours to format. Gated client-side by
    (W+0x104)->vtable[0x58]() so it's a no-op if the scoreboard isn't up — safe to push
    freely. We always send count>=1 (>=1 player row) to stay on the header+rows path."""
    def s(text):
        b = text.encode("utf-8", "replace")
        return vle(len(b)) + b
    payload = bytes([0x01]) + zigzag(len(rows))
    payload += s(header)
    for r in rows:
        payload += s(r)
    return vle(2) + vle(NID_MCO) + payload

def repl_player_stats(player_nid, values):
    """roids::Player UPDATE carrying only the Tab-table stats block: [1][nid][dirty 0x04][12 plain
    varints] -> Player::Deserialize 0x479c50 -> Player_ReadStatsBlock 0x4797e0 -> player+0x70..0x9c
    (order: match_stats.PLAYER_STATS_ORDER). The scoreboard UI FUN_00526d30 shows them and computes
    Score from them with the mode's scoring spec (FUN_0047b220). No name block: it is only read
    while player+0x4b == 0 (first create)."""
    p = vle(1) + vle(player_nid) + vle(0x04)
    for v in values:
        p += vle(max(0, int(v)))
    return p

def repl_mco_toast(fmt, *args):
    """The retail centre-screen event line: MCO op1 = a localized format string ("!LOCnnnn:text
    with %0% %1%") + its arguments, substituted client-side (server FUN_0046e0a0 -> client
    FUN_00421370)."""
    return repl_mco_scoreboard([str(a) for a in args], fmt)

def repl_player_bounty(player_nid, cred):
    """Player UPDATE dirty 0x80: varint -> player+0xa4, the bounty on that player's head (HUD
    marker "BOUNTY nCR"). Server dirty builder FUN_0047ce50, Deserialize 0x479c50."""
    return vle(1) + vle(player_nid) + vle(0x80) + vle(max(0, int(cred)))

def repl_player_bounty_collected(player_nid, cred):
    """Player UPDATE dirty 0x100: varint -> player+0xac, the bounties that player collected."""
    return vle(1) + vle(player_nid) + vle(0x100) + vle(max(0, int(cred)))

def repl_player_has_flag(player_nid, has):
    """Player UPDATE dirty 0x200: bool -> player+0xd0 = carrying a flag. The client's own flight
    model then caps the ship's top speed at 80 + 0.2 x (maxSpeed - 80) (FUN_005364d0)."""
    return vle(1) + vle(player_nid) + vle(0x200) + bytes([1 if has else 0])

# Object type IDs (createObject factory roidsworld.cpp FUN_00494ad0):
#   0=MCO  1=Player  2=Rock  3=Carrier  4=Ship  5=Shot  6=Turret  7=Flag  8=Skybox
OBJ_MCO, OBJ_PLAYER, OBJ_ROCK, OBJ_CARRIER = 0, 1, 2, 3
OBJ_SHIP, OBJ_SHOT, OBJ_TURRET, OBJ_FLAG, OBJ_SKYBOX = 4, 5, 6, 7, 8

# ── Game mode (gametype) ──────────────────────────────────────────────────
# Sent as the gametype byte in the MCO world-state submsg (repl_mco_state →
# W+0x12C). The client picks its scoring spec + mode HUD from this (FUN_0047c8f0):
#   0 = Carrier Assault (destroy enemy carrier)   ← default, fully the boot mode
#   1 = Search and Destroy (most kills when the match clock runs out; s69, see MATCH CLOCK)
#   2 = Capture the Flag (most He3-payload captures)
#   else → default scoring. (s48 RE: docs/sessions/GAMEMODES_2026-06-17.md)
# NOTE: CA is playable as-is; CTF=2 switches the client UI/scoring but is not yet
# *playable* until gs_stub spawns the flag objects (OBJ_FLAG) + drives the flag
# state machine. Use 2 now to smoke-test the mode switch (lobby gametype + HUD).
MODE_CARRIER_ASSAULT = 0
MODE_SEARCH_AND_DESTROY = 1
MODE_CAPTURE_THE_FLAG = 2
# Env-overridable so two gs_stub instances (different GAMESERVER_PORT) can run as
# different modes simultaneously — see mblauncher/server.py build_specs + ubernet_stub region routing.
GAME_MODE = int(os.environ.get("MB_GAME_MODE", str(MODE_CARRIER_ASSAULT)))

# Replicator net_id assignments (direct index into objects vector, FUN_004ead90)
NID_MCO     = 0   # MasterControlObject (world state holder)
NID_PLAYER  = 1   # roids::Player
NID_SKYBOX  = 2   # Skybox (zero-state visual; black→stars test)
NID_CARRIER = 3   # Carrier (gov, team 0)
NID_SHIP    = 5   # Ship (local player's flyable ship)
NID_CARRIER2 = 4  # second (pirate) Carrier, team_idx 1

# ★2026-06-03 s15: spawn the enemy PIRATE carrier (team 1). The carrier's faction
# comes from the world's Team list [team_idx] (government=0, pirates=1 per the faction strings
# @0x915810/1c).
PIRATE_CARRIER     = True
# Carriers face off on OPPOSITE horizontal sides at the SAME height. +Z is "up" in
# this game (pirate carrier at (0,0,3000) rendered "way above"), so we separate the
# two carriers along X and keep Z equal -> they sit side-by-side, same altitude, easy
# to read. (Was stacked vertically when they differed only in Z.)
# s36: pulled in from 8000 to 1000 so the two spawns are ~700-900u apart (carriers are
# ~400-500u wide via the ±200 tube span, so ±500 = no model overlap) -> can see each
# other right after launch instead of flying across the map every test. Bump back up
# (e.g. 8000) for "real match" spacing.
CARRIER_SEPARATION = 5000.0   # s48: proper match spacing — far enough that enemy carrier
                              # turrets (TURRET_RANGE 2500) can't spawn-camp the other team's
                              # launch point. Was 1000 for close-range combat confirmation.
# 2026-11-30: each carrier has a FRAME (position + yaw, carrier_frame.py); everything mounted on it
# (turrets, tubes, hull mesh/box, Flag_Platform) is carrier-local and goes through the frame.
# MB_RETAIL_CARRIERS (default on since 2026-12-01) places them like retail's level factory for the
# current level and re-creates them on every level change (CarrierWorld, below). =0: gs_stub's
# classic side-by-side placement for every level, rocks fitted around it.
import carrier_frame
RETAIL_CARRIERS = os.environ.get("MB_RETAIL_CARRIERS", "1") != "0"   # 2026-12-01: default on
_START_LEVEL_KEY = os.environ.get("MB_LEVEL", "rock-field").strip().lower().replace(" ", "-")
_retail_frames = carrier_frame.retail_frames(_START_LEVEL_KEY) if RETAIL_CARRIERS else None
RETAIL_CARRIERS = _retail_frames is not None          # an unknown level falls back to the default
CARRIER_FRAMES = _retail_frames or carrier_frame.default_frames(CARRIER_SEPARATION)
GOV_FRAME, PIRATE_FRAME = CARRIER_FRAMES
GOV_CARRIER_POS    = GOV_FRAME.pos      # team 0
PIRATE_CARRIER_POS = PIRATE_FRAME.pos   # team 1

def _frame(team):
    return PIRATE_FRAME if team == 1 else GOV_FRAME

def _spawn_orient(cl):
    """A ship spawned in a tube faces along its carrier: the client flings it out along its own
    facing (state 3), so a turned carrier needs its yaw on the ship create (dirty 0x40). None for
    an unturned carrier = identity, the classic bytes."""
    frame = _frame(cl.carrier_idx)
    return frame.quat if frame.yaw else None
# s68: the two MCO bytes once taken for team factions (s17 "TEAM1/TEAM2_FACTION") are the lobby
# veto counts W+0x13c/W+0x140 — nothing but the lobby panel and the veto tally reads them.

# ★2026-06-04 s16: replicate an asteroid field (obj_type=2 Rock). The real maps
# place rocks via server-side "factory" routines (rock-field/broken-moon/broadsides,
# FUN_0045ccf0 -> FUN_0045f6e0 etc). Those factories are PROCEDURAL random scatter
# (FUN_00460b10 loops N times, random box pos via FUN_00411060, type-filtered spec
# via FUN_00460d30), NOT static placement files — so "using a map" = reproducing its
# recipe here. gs_stub is the server, so we send the Rock creates directly.
# specSel: 0 = moon (LARGE, speclib+0x84) ; 1..6 = asteroid_01..06 ; 7 = fogcloud.
#
# rock-field recipe (decoded from FUN_0045f6e0 + box globals @0x900cac..):
#   FUN_00460b10(75) + FUN_00460b10(200) type-filtered asteroid scatter in a wide,
#   vertically-thin SLAB (~±4000-7500 horizontal, ~±75 vertical) + 2 large features.
# We mirror that: a thin asteroid slab (NO moons mixed in) + a few distant moons.
ASTEROID_FIELD   = True
NID_ROCK_BASE    = level_layout.ROCK_NID_BANDS[0]   # rock net_ids (s74: 6000.. / 7000..)
ASTEROID_COUNT   = 200   # asteroids in the slab (real rock-field ≈ 275)
# Per-axis half-extents of the slab. +Z is "up", so the belt plane is wide in X/Y and
# THIN in Z (flattened vertically). Mirrors the real rock-field box: wide horizontal,
# flat vertical. X spans past both carriers (±4000) so the field fills between them.
ASTEROID_EXTENT  = (6000.0, 6000.0, 700.0)
MOON_COUNT       = 2     # large bodies placed separately + far (NOT in the scatter)
MOON_DISTANCE    = 6000.0  # roughly how far out the moons sit
# The trailing vec3 in Rock::Deserialize is ANGULAR VELOCITY (spin rad/s), NOT scale
# (confirmed 2026-06-04: (1,1,1) made every rock tumble fast). Size comes from the
# spec. Give each rock a small random spin for life; 0.0 = dead still.
ASTEROID_SPIN_MAX = 0.12  # max |rad/s| per axis, randomized per rock
MOON_SPIN_MAX     = 0.02  # moons turn very slowly
ASTEROID_SEED    = 1337  # deterministic layout so reconnects look identical
# Rocks COLLIDE (confirmed 2026-06-04): level_layout.py keeps each rock's collision radius off both
# carrier hulls and their launch corridors (s72 — the old 1200 u centre bubble let rocks clip the hull).

# Replicate the carriers on join (named from the s15 probe; no longer experimental).
CARRIER_PROBE = True
# Experimental: assign local Player to the carrier (Player Deserialize bit 0x2).
CARRIER_ASSIGN = True
# Experimental: step through Lobby(2) before Match(3) so the HumanUI builds the
# lobby/ship-select UI (createLobby/showShipSelect) instead of being skipped.
LOBBY_FIRST = True
# Stay in the Lobby phase (don't transition to Match) so the ship-select menu
# stays on screen for the user to interact with.
SEND_MATCH = False
# FALLBACK display name for slot 0 (shown in the lobby roster + in-match) when the
# login ticket can't be resolved. Normally the client's login msg is the matchmake
# ticket ubernet_stub minted, and the name comes from the shared player DB (mbdata).
PLAYER_NAME = "Player1"
# Ship spec key (= json config.ID = ShipSpec+0x80; winedbg 2026-06-02). Verbatim
# wire key looked up by FUN_004f0d10. NOT the path, NOT 'mamba'. Wrong => null spec
# => crash 0x52f8dc. With this correct, ship+cockpit+HUD render in the hangar.
SHIP_SPEC = "LT_FTR_1_GOV"
# ── LAUNCH FLOW (2026-06-02): drive the NATURAL ship-select instead of forcing ──
# Client launch chain (docs/sessions/LAUNCH_2026-06-02.md): op0 -> localPlayerTeamAssigned ->
# ship-select hangar UI -> user picks -> HumanUI::localPlayerSelectShip() registers a
# launch callback @HumanUI+0x20c AND sends client->server ship-request [2][1][0] ->
# server spawns the ship -> the launch callback fires -> close hangar -> FLY.
# So: do NOT force the ship on Ready (that skips select, so the launch callback is
# never registered -> stuck "Launching in 0"). Wait for the client's [2][1][0] pick,
# THEN spawn the ship — that completes the natural deploy.
SHIP_SPAWN = False          # do NOT force-spawn on Ready (let select drive it)
OP2_DEPLOY = False          # no proactive deploy during lobby setup
OP2_AFTER_MATCH = False     # no forced deploy/ship on Ready -> hangar select appears
# On the client's natural ship-pick ([2][1][0] from localPlayerSelectShip), spawn the
# Ship + op2 deploy so the registered launch callback fires and we launch out.
SPAWN_ON_REQUEST = True
OP2_ON_REQUEST = True
# ★2026-06-02 s2: after entering Match, send Player op1 -> HumanUI vtable[0x38]
# (localPlayerSelectShip, FUN_004510e0) -> createHangar = the in-match ship-select
# hangar. This is the trigger gs_stub was missing (it only ever sent op0/op2/op4).
OP1_SELECT_SHIP = True
# ★2026-06-02 s2: after deploy, send Player op3 -> FUN_0042fcd0 -> HumanUI
# vtable[0x40]. ✗ DISPROVEN 2026-06-02 s2 LIVE: vtable[0x40]=FUN_004512a0->
# FUN_0041fff0 logs "lost ship" = the DEATH/lost-ship handler, NOT launch. op3
# closed the hangar by telling the client it LOST its ship -> spectator (carrier
# void). The real launch-out trigger is still TBD (see LAUNCH doc). Leave OFF.
OP3_LAUNCH = False  # op3 close-hangar tears down the WHOLE HUD + snaps camera to the
                    # carrier/void (loses ship-follow). Net regression -> keep disabled;
                    # the "Launching in 0" overlay is cosmetic. Needs a gentler clear.
SECONDARY_ECHO = False  # ★2026-06-03 s10 experiment RESULT: echoing op7 does NOTHING
                        # (no projectile, no crash) -> client won't spawn a missile from a
                        # bare server op7 ack. The NetPersistentShot RepObj must be
                        # server-CREATED + replicated (player+0xd8). Full build in progress.
# ★2026-06-03 s13/s14: spawn a NetPersistentShot on secondary fire (op7 [2][1][07]).
SECONDARY_SPAWN = True   # on op7, send a repl_create_shot at the tracked ship position
SHOT_SPEC_IDX   = 5      # shot-pool index (live probe: HUD drew idx 5; 0..21 all valid)
SHOT_SPEED      = 150.0  # forward speed applied to the missile
SHOT_NID_BASE   = 100    # net_id of the first spawned shot; increments per shot
SHOT_POS_FIELD  = "pos"  # which parsed field to spawn from: "pos"(off74) or "vecC"(off32)

# ── Track A: combat hit/damage (s39, docs/sessions/COMBAT_2026-06-08.md) ─────────────────
# gs_stub adjudicates shot->ship hits server-side and replicates op3 (damage FX +
# numbers) / op1 (death/explosion). The op3 client handler is FX-ONLY, so gs_stub
# owns HP (per-ship maxHealth in SHIP_HP).
COMBAT_ENABLED   = True    # master switch for hit/damage adjudication
COMBAT_SELF_TEST = False   # True = wire smoke-test (fire damages the SHOOTER'S OWN ship, even
                           # solo). False = REAL COMBAT: ray-cast each shot vs ENEMY ships and
                           # damage the ones in the line of fire (server-authoritative).
COMBAT_PRIMARY_DMG   = 25.0   # damage per PRIMARY-fire msg that hits (s41c: bumped 12->25 so gun
                              # fire is more perceptible — gun fires rapidly, ~150 dps held).
COMBAT_SECONDARY_DMG = 150.0  # damage per SECONDARY (torpedo) hit -> ~3-4 torpedoes kill a mamba
COMBAT_TEST_DMG  = 200.0   # damage used in COMBAT_SELF_TEST mode only
COMBAT_HIT_RADIUS = 400.0  # enemy hit-sphere radius (world units) for the ray test. s41c: 120 was
                           # too tight for PRIMARY (gun aim + interp lag rarely put the ray within
                           # 120u of the enemy -> "gun does nothing"). 400 = generous/auto-aim-ish so
                           # gunfire connects when roughly pointed at the foe.
COMBAT_DIAG       = True   # s41c: log primary-fire adjudication (received? parsed? nearest enemy
                           # ray distance?) to diagnose misses. Rate-limited ~1/s per shooter.
COMBAT_MAX_RANGE  = 9000.0 # max shot reach for the ray hit test (covers the wider arena)
TURRET_HIT_RADIUS = 350.0  # s47: hit-sphere radius for server-side turret ray adjudication.
                           # Forgiving (carrier turrets are small + the burst dir vs visual aim
                           # isn't pixel-exact); damage concentrates on the most-aimed-at turret.
COMBAT_WEAPON_FX_IDX = -1  # weaponSpecIdx for op3 hit FX (-1 = none/safe; 0..21 = pool idx)
COMBAT_ATTRIBUTION = False # send attacker Player net_id as op3 instigator (kill credit);
                           # -1 (none) first for max safety, enable once the wire is proven
COMBAT_RESPAWN_HP = True   # reset HP to max after death (instant; full respawn flow TBD)
# ── s58: HUD health bars via the real wire (Ship dirty 0x80 -> ship+0x3d8) ─────────
HEALTH_SYNC    = os.environ.get("MB_HEALTH_SYNC", "1") != "0"   # send HP to victim + others
HEALTH_REGEN   = os.environ.get("MB_HEALTH_REGEN", "1") != "0"  # mirror the client's regen
HEALTH_SYNC_HZ = float(os.environ.get("MB_HEALTH_SYNC_HZ", "4"))  # re-anchor rate while regenerating
HEALTHBAR_TEST = os.environ.get("MB_HB_TEST", "0") != "0"  # DIAGNOSTIC for the Patch 6 health
                           # bar: on any hit, fire a burst of op3 damage at the VICTIM's OWN ship
                           # without touching server HP or killing them (briefly invincible). The
                           # client-side patch subtracts each op3's damage from the health field
                           # (MB_HEALTH_OFF, s57 default ship+0x70 = meter cur), so the burst drives
                           # it far down in ONE frame, beating any client regen or per-frame rewrite.
                           # Bar craters -> right field, real combat is just too slow/regen-masked;
                           # nothing -> wrong field or something re-writes it every frame.
HEALTHBAR_TEST_BURST = tuple(float(x) for x in
                             os.environ.get("MB_HB_BURST", "100,100").split(","))
                           # (count, dmg each). Default 100x100 = 10000 >> the 4000 max HP of the
                           # test ships, so cur goes hard negative -> bar must bottom out if the
                           # field is bound. s47 used 40x30=1200, which is only ~30% of 4000 —
                           # a drop that small is easy to miss on a 12-step bar.
DEATH_CLOSE_HANGAR = True  # s41c: on death also send the dead player Player op3 (close-hangar) so
                           # they actually LOSE the ship -> lost-ship/killcam UI + respawn timer
                           # (FUN_00478160) instead of flying on after the op1 explosion VFX.
DEATH_RESPAWN      = True   # s41c: after op3 (lose ship -> spectator/killcam), send op0 (team-assign)
                           # to bring the dead player back to the ship-SELECT to relaunch (respawn).
RESPAWN_DELAY      = 4.0    # seconds after death before op0 (let the killcam play)

# ── s54: WAVE-BATCHED SPAWN + "Launching in N" countdown ──────────────────────────
# Original feel: players don't spawn the instant they pick a ship — they ARM and then launch
# together on a fixed wave interval (~15s). The countdown rides the Player wire (player+0x50,
# dirty 0x40 via repl_player_launch_time); the hangar overlay shows the remaining seconds.
# Requires the launch-overlay un-suppressed in the exe: rebake with MB_LAUNCH_COUNTDOWN=1
# (patch_url_permanent.py s54). Disable WAVE_SPAWN to revert to instant launch-on-pick.
# 2026-11-30: MB_WAVE_SECS sets the interval (Server Manager "Launch wave"); 0 = no waves.
_WAVE_SECS     = float(os.environ.get("MB_WAVE_SECS", "15") or 15)
WAVE_SPAWN     = os.environ.get("MB_WAVE", "1") != "0" and _WAVE_SECS > 0   # MB_WAVE=0 -> instant launch on
                        # pick (no countdown). Use it for winedbg runs: the 15s wave wait makes
                        # frame-counted debug scripts fire while you're still sitting in the tube.
WAVE_INTERVAL  = _WAVE_SECS if _WAVE_SECS > 0 else 15.0   # s between spawn waves (retail guide: "every 15s or so")
WAVE_MIN       = min(3.0, WAVE_INTERVAL / 2)   # if the next wave is sooner than this, roll to the FOLLOWING wave so the
                        # countdown is always visible (avoids a ~0s instant launch on a lucky pick)
# ★s56: hide the "Launching in N" overlay the authentic way — Ship submsg op 0
# (repl_ship_launched). Sent to the launching client the moment the tube fires, i.e. exactly
# when their countdown reaches 0. Replaces the OP3_LAUNCH hack (Player op3 = the DEATH path:
# it clears mShip + snaps the camera). Set False to go back to a stuck overlay.
SHIP_OP0_LAUNCHED = True
# ★s56b DISPROVEN — DO NOT RE-ADD (it crashed Player1 on hardware, 2026-09-07 19:05:04).
# The theory was: since Ship::Ship builds the overlay, a REMOTE ship create rebuilds it on an
# already-flying client, so op 0 must be re-sent after each remote-ship broadcast. Both halves
# are wrong:
#   • the create is GATED — Ship::Ship @0x530182 does `if (FUN_00536560(ship))` =
#     `*(byte*)(ship+0x110)` = the is-LOCAL-ship flag, so a remote ship never touches the
#     overlay at all;
#   • so the second op 0 ran with HumanUI+0x224 already NULL, and the removal path
#     FUN_00576760(child=NULL) takes its assert branch — `item && item->parent() == this`,
#     engine/ui/ui.cpp:332 — which kills the debug client.
# One op 0 per ship spawn (in fire_launch_tube) is exactly right; never send it twice.

_wave_t0 = None         # server epoch (monotonic) that wave boundaries are anchored to
_wave_lock = threading.Lock()

def _secs_to_next_wave():
    """Seconds from now until the next spawn-wave boundary (anchored at first use), bumped to
    the following wave if it's within WAVE_MIN so the countdown is always meaningful."""
    global _wave_t0
    with _wave_lock:
        now = time.monotonic()
        if _wave_t0 is None:
            _wave_t0 = now
        n = int((now - _wave_t0) // WAVE_INTERVAL) + 1
        secs = (_wave_t0 + n * WAVE_INTERVAL) - now
        if secs < WAVE_MIN:
            secs += WAVE_INTERVAL
        return secs

# ── Track A: replicator DESTROY wire [3][nid] (s42, dispatcher case-3 — UNTESTED) ──
# One wire, three uses: despawn spent projectiles, remove corpses for the OTHER
# player, drop a leaver's objects. Also makes respawn re-CREATEs clean (create on a
# live nid mis-parses, see repl_destroy). Each use individually flagged for testing.
DESTROY_SHOTS_TTL  = 8.0    # s45: FALLBACK lifetime (seconds) for a spawned secondary
                            # projectile, in case the client never reports its detonation
                            # (e.g. it flew into empty space). 0 = never. The PRIMARY despawn
                            # path is the client's own [4][shotNid] collision report -> the
                            # shot vanishes at the real impact (see _destroy_shot + the [4]
                            # handler). Per-ship shots cap this at spec shotLifetime + 1s.
DESTROY_CORPSE     = True   # on death, destroy the victim's REMOTE ship (rship) on the
                            # other clients so the corpse stops lingering/flying there.
DESTROY_OWN_SHIP   = True   # also destroy the victim's OWN ship (nid 5) on their client
                            # after close-hangar, so the respawn re-CREATE parses clean.
DESTROY_DELAY      = 1.5    # seconds after the op1 explosion before the destroys (let
                            # the death FX play on a still-existing object).
DESTROY_ON_DISCONNECT = True  # on client disconnect, destroy its rship+rplayer on others.

# ── Track A: PER-SHIP WEAPONS (s42) — each ship fires ITS OWN secondary ─────────────
PER_SHIP_WEAPONS = True       # use SHIP_WEAPONS (pool/speed/lifetime/damage from the ship
                              # + weapon spec jsons). False = old behavior (one fixed
                              # SHOT_SPEC_IDX torpedo + flat COMBAT_*_DMG for everyone).
COMBAT_SECONDARY_DMG_CAP = 2500.0  # clamp spec damage (torpedo = 2,000,000 raw "nuke" —
                              # cap still one-shots every fighter, which is its role, but
                              # keeps the number sane for logs/balance tweaks).
PRIMARY_BONUS_DMG = os.environ.get("MB_PRIMARY_BONUS_DMG", "1") != "0"  # guns apply the shot
                              # spec's bonusDamagePercent to ships like retail takeDamage
                              # (weapon_damage.py): cannons / beams scale with the target's
                              # health, machine guns stay flat. 0 = flat damage for every gun.
COMBAT_PRIMARY_SCALE = 0.5    # primary dmg per fire-MESSAGE = spec_dmg * weaponCount *
                              # this. The client streams several hit msgs/sec while the
                              # trigger is held on-target; 0.5 approximates per-bullet
                              # rates until we decode the burst counter. Tune on hardware.

# ── Track A: incoming PRIMARY (gun) fire VISIBILITY ──────────────────────────────
# SOLVED in s44 by replicating the firing STATE (ship+0x178/9 bools) on the remote ship
# so its own weapon tick draws the muzzle/tracer — see the "Hitscan / primary-fire visual
# relay (s44)" block below + MP_FIRE_RELAY. The earlier s41-s43 approach (spawn a networked
# ROCKET as a fake "tracer" toward the victim) was abandoned: a rocket isn't a gun visual,
# and the real Simulated gun pools crash the recipient (shot.cpp:565 isServer assert).
SHOT_VEL_MODE   = "shipvel"  # "shipvel" = ship's travel dir (vecD) * speed [robust];
                             # "quat" = quat_forward(orientation) * speed [convention guess];
                             # "zero" = no velocity (test if the shot self-propels)
# ★2026-06-03: the LAUNCH-OUT fix. ship+0xf8 = the ship's launch-state enum,
# decoded from the server ship-tick FUN_00531590 + setter FUN_00530fe0:
#   2 = SPAWN/launch-start (server computes launch-tube end time -> ship+0xfc)
#   3 = LAUNCHING (in tube; server waits ship+0xfc < clock, then -> 1)
#   1 = FLYING/active (full flight+weapons; controls live)
#   0 = inert/docked (default — what gs_stub left it at -> "Launching in 0" forever)
# It is a REPLICATED field: client Ship::Deserialize (FUN_00533380) reads it when
# dirty bit 0x1 is set (`if (mask&1) ship+0xf8 = read_byte()`), AFTER it has bound
# mShip via FUN_0052f840. gs_stub sent dirty=0 -> client ship stuck at state 0.
# Setting SHIP_STATE=1 in the create makes the ship be born FLYING (skip the launch
# animation entirely — cleanest for a stub). If the client needs the hangar->flight
# camera/HUD transition, fall back to sending 2 then updating 3 then 1.
SHIP_STATE = 1   # 0 = old behavior (dirty=0); 1/2/3 = set ship+0xf8 via dirty 0x1
# ★2026-06-03 s2: play the server launch chain so the client's launch-UI lifecycle
# completes and the "Launching in 0" overlay is removed. Create the ship at state 2
# (SPAWN), then send Ship state UPDATES 3 (LAUNCHING) then 1 (FLYING/CS_Freefly),
# spaced so the client per-frame UI observes each transition. If updates DON'T work
# (i.e. re-sent type-1 re-creates instead of updating), the ship would stick at
# state 2 (no controls) -> set LAUNCH_SEQ=False to revert to the proven single
# create at SHIP_STATE=1 (flies + controls, overlay residue remains).
#  ★2026-06-03 s2: UPDATE protocol CRACKED (replicator dispatcher FUN_00734400, found
#  via winedbg bt). case-1 = create-OR-update: existing net_id -> Deserialize with NO
#  objtype byte. repl_update_ship_state now omits objtype. Earlier "disproven" failure
#  was just the stray objtype byte being misread as the dirty mask. Re-enabled to test
#  the real launch chain 2->3->1 (clears the "Launching in 0" overlay if it tracks the
#  ship-state transitions; if not, the overlay is player/HumanUI-driven -> next target).
LAUNCH_SEQ = True
LAUNCH_SEQ_CREATE = 2        # ship+0xf8 in the initial create (SPAWN/docked in tube)
LAUNCH_SEQ_STATES = [3]      # push to 3 (LAUNCHING) -> client tube motion runs; the
                             # client's own launch SM (FUN_00531590) self-transitions
                             # 3->1 when its launch timer (ship+0xfc) expires.
LAUNCH_SEQ_DELAY = 0.3       # seconds between create and the LAUNCHING push
LAUNCH_BACKSTOP_STATE = 1    # state pushed to end the tube = FLYING/CS_Freefly.
LAUNCH_BACKSTOP_DELAY = 10.0 # ★s53 now only a DEGENERATE FALLBACK (maxSpeed*ab==0). The real
                             # state-3 hold = engine tube duration 1100/(maxSpeed*0x428),
                             # computed per-ship in send_launch_sequence. The old fixed 10s
                             # held LAUNCHING ~2.5x too long -> the ~2700u tube overshoot.

# ★s55 DIAGNOSTIC (overlay-stick): at the wave boundary, DESTROY the docked tube ship and
# re-CREATE it FLYING (state 1) instead of state-updating 2->3->1 in place. Tests the
# hypothesis that the HumanUI cockpit-build keys off ship CREATE-state (so a fresh FLYING
# create would clear the stuck "Launching in N"), vs a state-only UPDATE that it never
# re-evaluates. Trade-off: loses the smooth tube-fling visual (ship just appears flying at
# the tube mouth) — fine for the diagnostic. Set False to restore the normal s53/s54 tube fling.
# ★s55 RESULT: False — recreate-FLYING did NOT hide the overlay (the cockpit-build is NOT keyed
# to ship create/state at all), AND destroying the local ship mid-flight crashed the client.
# Hypothesis disproven; reverted to the stable tube fling.
LAUNCH_RECREATE_FLYING = False

# ★2026-06-04 s17: spawn the ship AT a real carrier launch tube instead of origin.
# Tubes are "spawn"-named bones in the carrier .papa, collected into carrier_spec+0x5c
# by FUN_004e7ca0. Extracted the 12 gov-carrier tube LOCAL positions via winedbg
# (tools/re/cmds_tubes.txt, bp 0x4e7fe2, read the vec3 at EAX). World pos = carrier world
# pos + carrier_rot * tube_local; with the carrier created at identity orientation we
# add the local offset directly. Player is assigned a tube; world spawn = carrier + tube.
SHIP_SPAWN_AT_CARRIER = True
CARRIER_TUBES = [
    (197.6, -12.4, -21.4), (158.8, -12.4, -21.4), (120.0, -12.5, -21.4), (81.1, -12.5, -21.4),
    (-79.7, -12.5, -21.4), (-118.5, -12.5, -21.4), (-157.3, -12.5, -21.4), (-196.2, -12.5, -21.4),
    (197.6, 26.5, -21.4), (158.8, 26.5, -21.4), (120.0, 26.5, -21.4), (81.1, 26.5, -21.4),
]
SHIP_TUBE_INDEX = 0   # which tube the local player launches from (0..11)

# ★2026-06-04 s18: target dummies to verify combat (weapons hit / projectiles fly).
# Enemy-visual Ships (pirate spec, identical stats), FLYING + stationary, no owner.
# Placed as a BRACKET around the local player's launch point (all sides except toward
# the carrier) so at least one is visible right after launch regardless of launch
# facing — and which one the player sees tells us the launch direction. net_ids 300+.
DUMMY_TARGETS  = False            # s66: superseded by TARGET_DUMMIES (bot players that
                                  # render, take damage and respawn) — ownerless ships are invisible
DUMMY_SPEC     = "LT_FTR_1_PIR"   # pirate mamba (visual enemy; same stats as gov)
NID_DUMMY_BASE = 300
DUMMY_RELATIVE_TO_SPAWN = True
DUMMY_BRACKET  = 500.0            # distance from the launch point to each dummy
# offsets (×DUMMY_BRACKET) around the launch point: +X, +Y, -Y, +Z(up), -Z(down).
# -X is omitted (it points back into the carrier hull).
DUMMY_OFFSETS = [
    ( 1.0,  0.0,  0.0),
    ( 0.0,  1.0,  0.0),
    ( 0.0, -1.0,  0.0),
    ( 0.0,  0.0,  1.0),
    ( 0.0,  0.0, -1.0),
]

# ── Carrier turrets (s47, 2026-06-15) ───────────────────────────────────────────
# Replicate Turret RepObjs (obj_type 6) at each carrier so the carriers get their
# defensive turrets. Wire format decoded from Turret::Deserialize (FUN_0056a970)
# — see repl_create_turret(). Two known crash gates (both should be satisfied in
# the working gs_stub flow, but this is the FIRST live test, hence the flag):
#   1. world+0x10c[faction] must be a real team (carriers already populate teams).
#   2. speclib->turrets[faction] must be non-empty & type < size (specs load when
#      ships do; type 0 = first turret spec = safest).
# Positions are CARRIER-RELATIVE offsets (turret bones not yet extracted from the
# .papa — TODO via winedbg like CARRIER_TUBES s17). Start with a few obvious hull
# points just to confirm they render; refine to real bone offsets once visible.
SPAWN_TURRETS    = True
NID_TURRET_BASE  = 700            # well clear of rocks(200..~400)/dummies(300)/tracers(600)
TURRET_TYPE      = 0              # speclib->turrets[faction] index (0 = first / safest) [default]
# Per-bone turret TYPE (s49). The carrier spec loads TWO turret specs per faction, in this
# order (FUN_004ef740): index 0 = heavy_*.json ("0.3 Cal Machine Gun", destroyable), index 1
# = hangar_*.json ("Hvy. Beam Cannon" = LASER, indestructible). On the real server the per-
# bone type comes from the bone-name classifier (hangar bones -> 1). We classify by local Y:
# the 4 hangar/interior bones are the ONLY mounts at Y~=-339.42 (front pt/sb) or ~=+293.01
# (rear) — see _turret_is_hangar. Hangar turrets => laser + indestructible (anti-spawn-camp).
TURRET_TYPE_HEAVY  = 0
TURRET_TYPE_HANGAR = 1
# REAL turret bone offsets (carrier-LOCAL, same space as CARRIER_TUBES), extracted
# 2026-06-16 via winedbg (tools/re/cmds_turrets.txt, bp 0x4e814e in FUN_004e7ca0, read
# the vec3 from FUN_004269f0; decoded big-endian). 20 turret bones per carrier. Both
# carriers share 16; gov & pirate differ only on the 4 hangar turrets' X. World pos =
# carrier world pos + local (carriers spawned at identity orientation). Z is "up".
CARRIER_TURRETS_GOV = [
    (248.30, -339.42, -30.04), (-248.30, -339.42, -29.86),
    (-0.12, -698.71, -155.84), (-0.12, -702.36, 154.28),
    (-0.12, 635.89, 172.60),   (-0.12, 707.61, -119.86),
    (360.46, -711.82, 168.95), (370.38, 784.36, 194.20),
    (-365.70, -711.82, 167.42),(-368.32, 784.36, 194.23),
    (360.74, -707.72, -167.61),(370.12, 786.98, -191.57),
    (-368.13, 786.97, -191.67),(-365.71, -723.98, -167.75),
    (-451.22, 401.06, 1.37),   (-438.62, -369.61, 0.93),
    (432.84, -369.88, 0.59),   (453.40, 398.16, 0.90),
    (-248.30, 293.01, -29.86), (248.30, 293.01, -30.04),
]
CARRIER_TURRETS_PIR = [
    (-0.12, -698.71, -155.84), (-0.12, -702.36, 154.28),
    (-0.12, 635.89, 172.60),   (-0.12, 707.61, -119.86),
    (360.46, -711.82, 168.95), (370.38, 784.36, 194.20),
    (-365.70, -711.82, 167.42),(-368.32, 784.36, 194.23),
    (360.74, -707.72, -167.61),(370.12, 786.98, -191.57),
    (-368.13, 786.97, -191.67),(-365.71, -723.98, -167.75),
    (-451.22, 401.06, 1.37),   (-438.62, -369.61, 0.93),
    (432.84, -369.88, 0.59),   (453.40, 398.16, 0.90),
    (263.85, -339.42, -30.04), (-232.75, -339.42, -29.86),
    (-232.75, 293.01, -29.86), (263.85, 293.01, -30.04),
]
# Per-turret mount QUATERNIONS (x,y,z,w), bone+0x2c, same winedbg capture/order as the
# positions above (1:1). Without these the side/door & underside turrets clip (default
# identity = upright). All unit-norm. Decoded big-endian 2026-06-16.
CARRIER_TURRET_ORIENTS_GOV = [
    (0.00046, -0.00046, -0.70778, 0.70643), (0.00053, -0.00043, 0.70716, 0.70706),
    (0.0, 0.99539, -0.09586, 0.0),          (0.10603, 0.0, 0.0, 0.99436),
    (0.0, 0.0, 1.0, 0.0),                   (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),                   (0.0, 0.0, 1.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),                   (0.0, 0.0, 1.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),                   (1.0, 0.0, 0.0, 0.0),
    (1.0, 0.0, 0.0, 0.0),                   (0.0, 1.0, 0.0, 0.0),
    (0.0, -0.70711, 0.0, 0.70711),          (0.0, -0.70711, 0.0, 0.70711),
    (0.0, 0.70757, 0.0, 0.70664),           (0.0, 0.70757, 0.0, 0.70664),
    (0.00053, -0.00043, 0.70716, 0.70706),  (0.00046, -0.00046, -0.70778, 0.70643),
]
CARRIER_TURRET_ORIENTS_PIR = [
    (0.0, 0.99539, -0.09586, 0.0),          (0.10603, 0.0, 0.0, 0.99436),
    (0.0, 0.0, 1.0, 0.0),                   (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),                   (0.0, 0.0, 1.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),                   (0.0, 0.0, 1.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),                   (1.0, 0.0, 0.0, 0.0),
    (1.0, 0.0, 0.0, 0.0),                   (0.0, 1.0, 0.0, 0.0),
    (0.0, -0.70711, 0.0, 0.70711),          (0.0, -0.70711, 0.0, 0.70711),
    (0.0, 0.70757, 0.0, 0.70664),           (0.0, 0.70757, 0.0, 0.70664),
    (0.00046, -0.00046, -0.70778, 0.70643), (0.00053, -0.00043, 0.70716, 0.70706),
    (0.00053, -0.00043, 0.70716, 0.70706),  (0.00046, -0.00046, -0.70778, 0.70643),
]
# Combat: server-authoritative turret HP (gs_stub owns it, like SHIP_HP). Turrets are
# Damageable; a client reports a hit as [2][turret_nid][02] (Turret::serverProcessMessage
# op2 = FUN_0042fbb0 primary). gs_stub subtracts HP and broadcasts op0 (DamageInfo FX) +
# op1 (death) to ALL clients (turret nids are shared/identical across clients).
TURRET_HP = 1500.0   # s48: reasonable — turrets are tanky emplacements (sustained fire to kill,
                     # not a one-shot). Confirmed destroy works (op1 explosion + [3][nid] remove).
TURRET_DESTROY_WIRE = True  # on death also send repl_destroy([3][nid]) so the turret model is
                            # physically REMOVED (op1 is FX-only and leaves it standing otherwise).
# s59: the client's turret HealthBar = turret+0xf8 / turretSpec startingHealth. gs_stub keeps
# its own balance scale (TURRET_HP) and sends hp on the SPEC scale so the bar fraction is right.
TURRET_HEALTH_SYNC = os.environ.get("MB_TURRET_HEALTH_SYNC", "1") != "0"
def _load_turret_spec_hp(specs_dir=SPECS_DIR):
    """{TURRET_TYPE_*: startingHealth} from specs/turrets/{heavy,hangar}_government.json
    (= turretSpec+4 on the client, the HealthBar denominator). gov/pir files match."""
    tdir = os.path.join(os.path.dirname(specs_dir), "turrets")
    out = {TURRET_TYPE_HEAVY: 10000.0, TURRET_TYPE_HANGAR: 20000.0}
    for ttype, fname in ((TURRET_TYPE_HEAVY, "heavy_government.json"),
                         (TURRET_TYPE_HANGAR, "hangar_government.json")):
        try:
            with open(os.path.join(tdir, fname)) as f:
                out[ttype] = float(json.load(f).get("startingHealth", out[ttype]))
        except Exception as e:
            print(f"[cfg] turret spec {fname}: {e} (default {out[ttype]:.0f})")
    return out
TURRET_SPEC_HP = _load_turret_spec_hp()

# ── s59: CARRIER health (Carrier Assault). The client's carrier max is the hardcoded
# 30,000,000 @0x8f73b8 (CarrierSpec ctor -> spec+0xc4 -> carrier+0xd4 at bind); the HUD
# HealthBar under the carrier = +0xd4 / 30e6. A raw torpedo (2,000,000) = 1/15 of it, which is
# the original CA pacing, so carrier damage uses the UNCAPPED weapon spec damage. Only armed
# secondaries (torpedoes/rockets) hurt carriers: primary hitscan does not (original design —
# the scoring spec only knows "torpedo hits carrier").
CARRIER_MAX_HP     = 30_000_000.0
CARRIER_DAMAGE     = os.environ.get("MB_CARRIER_DAMAGE", "1") != "0"   # carriers only die in CA
                                                                    # (mode checked at use — s68 votes)
CARRIER_HEALTH_SYNC = os.environ.get("MB_CARRIER_HEALTH_SYNC", "1") != "0"
CARRIER_HULL_HALF  = (453.0, 787.0, 192.0)   # hull half-extents (turret envelope), axis-aligned
CARRIER_HULL_PAD   = 120.0                   # detection slop around the hull box (NOT fuse distance)
CARRIER_DMG_SCALE  = float(os.environ.get("MB_CARRIER_DMG_SCALE", "1.0"))  # tune TTK
# s59c: apply carrier damage at the torpedo's predicted ARRIVAL (dist/speed after launch),
# when it visibly reaches the hull, instead of at fire time. The client's [4][shotNid] is
# only a lifetime-expiry signal (life+1s, never a collision), so the server simulates it.
CARRIER_HIT_AT_ETA = os.environ.get("MB_CARRIER_HIT_AT_ETA", "1") != "0"
# s59d: torpedoes DESPAWN at their predicted impact (the client never removes a shot on
# collision — it only plays the FX and lets the model fly on; see COLLISION doc) and can be
# SHOT DOWN: the client reports gun hits on a shot as [2][shotNid][00][burst]
# (NetPersistentShot::serverProcessMessage FUN_005587d0 op0 -> FUN_0042fbb0, same burst
# wire as ships/turrets/carriers). Shot op1 (clientProcessMessage FUN_00558860 ->
# FUN_00558e80) plays the destruction FX; then [3][nid] removes the model.
SHOT_DESPAWN_AT_ETA = os.environ.get("MB_SHOT_DESPAWN_AT_ETA", "1") != "0"
TORPEDO_SHOOTDOWN   = os.environ.get("MB_TORPEDO_SHOOTDOWN", "1") != "0"
TORPEDO_HP          = float(os.environ.get("MB_TORPEDO_HP", "0"))   # s74: 0 = retail, any hit
                                # destroys a torpedo or missile (shot takeDamage FUN_00558960 has
                                # no health); >0 = gun damage to kill one
SHOT_REMOVE_DELAY   = float(os.environ.get("MB_SHOT_REMOVE_DELAY", "0.1"))  # s after the op1
                                # detonation FX before [3][nid] removes the model (was 0.5 ->
                                # visible lag between the explosion and the torpedo vanishing)

# ── Offensive turrets (s48): server-driven. The client never simulates turret firing
# (client = no authority), so gs_stub IS the turret AI: pick nearest ENEMY-faction player
# in range, deal server-authoritative damage, spawn a visible shot turret->target, and set
# the turret's target field so the model aims. Faction F turret targets players whose
# carrier_idx != F (gov turret faction 0 shoots pirate players carrier_idx 1, & vice versa).
TURRET_OFFENSIVE     = True
TURRET_AIM           = True     # stream a dirty&0x04 ORIENTATION update (repl_turret_orient) so the
                                # turret model visibly swings to face its victim. +0x10c is the field
                                # the render snapshot draws; the client slerps between our updates.
TURRET_FWD           = (0.0, -1.0, 0.0)  # turret model's LOCAL forward axis (barrel direction at
                                # identity orient). CONFIRMED s49: +0x10c is ABSOLUTE (not mount-
                                # composed); identity points every barrel along the carrier's long
                                # axis. +Y aimed 180° away, so the barrel forward is -Y.
TURRET_UP            = (0.0, 0.0, 1.0)   # turret model's LOCAL up axis. _aim_quat keeps this aligned
                                # with world up so the hinge stays upright (no free-roll => no mount
                                # clipping into the body). If turrets aim right but look ROLLED/upside
                                # down, this is the wrong local axis — try (1,0,0) or sign flips.
TURRET_WORLD_UP      = (0.0, 0.0, 1.0)   # world "up" the turret up is kept aligned to (Z is up here).
# s49 DIAGNOSTIC: stream a FIXED known orientation to ALL turrets (ignores targets, no damage)
# so the user can report which way the barrels actually point for a known quat. This resolves
# the absolute-vs-composed question that static RE can't: with identity, IF +0x10c is a pure
# world orientation and f_local=+Z, ALL barrels point +Z (world up) identically; if barrels
# point DIFFERENT ways per turret, +0x10c is composed with a per-turret base transform and the
# aim quat must be sent relative to the mount. Set False for normal aiming.
TURRET_AIM_DEBUG      = False
TURRET_AIM_DEBUG_QUAT = (0.0, 0.0, 0.0, 1.0)   # identity first; barrels should all point +Z (up)
TURRET_FIRE_DEBUG     = False   # old isolated probe (fire flag only, no aim/target) — superseded.
# s50: REAL turret fire via the client's OWN weapon tick (no server-spawned shot, no crash). RE
# (FUN_005693c0 turret tick, runs on BOTH server & client since replicated turrets are added to
# world+0x1e8 by the replicator factory FUN_00494ad0 case 6) shows the tick fires the turret's
# real weapon LOCALLY via FUN_00570340 (weapon.cpp, NO isServer assert — same client-safe path
# ships use) gated purely on turret+0x170. The SERVER sets +0x170=1 when aimed at a target; we
# emulate that by streaming the FULL retail fire state per volley: aim (+0x10c) + target (+0x14c)
# + fire flag (+0x170). The client then auto-fires the loaded weapon at its own cooldown (MG for
# heavy turrets, beam for hangar) while +0x170=1. Edge-triggered: set 1 when a target is in range,
# 0 when not, so turrets stop firing when the player leaves.
TURRET_FIRE           = True
TURRET_AIM_TARGET    = True     # send the dirty&0x10 target REF (repl_turret_target). Doesn't drive
                                # the barrel (aim is +0x10c), but it's part of the full retail fire
                                # state the client tick reads when firing (turret+0x14c). Per-recipient.
TURRET_RANGE         = float(os.environ.get("MB_TURRET_RANGE", "0"))   # heavy/MG engage radius
                                # (world units); 0 = the MG round's reach from its weapon spec
                                # (speed × lifetime = 2500 u; set below). < CARRIER_SEPARATION
TURRET_TARGET_SHOTS  = os.environ.get("MB_TURRET_TARGET_SHOTS", "1") != "0"   # s74: turrets also
                                # engage enemy rockets / missiles / torpedoes when one is nearer
                                # than any ship (retail); 0 = ships only
TURRET_RANGE_HANGAR  = 600.0    # interior/hangar LASER engage radius — SHORT (close-in defense,
                                # high dmg up close, doesn't reach out across the map)
# s50: LINE-OF-SIGHT gate. A turret physically can't aim through its own hull, so it only engages
# players in its mount's FORWARD hemisphere/cone (the barrel's resting direction = the mount quat
# applied to the barrel-local axis = "outward" from the hull, stored per-turret as "outward").
# Blocks the through-the-ship firing the side + interior/hangar turrets were doing. Player must
# satisfy dot(dir_to_player, outward) >= TURRET_FOV_COS. (Doesn't yet occlude rocks / the OTHER
# carrier — hull-facing is the dominant case the user reported.)
TURRET_LOS           = True
TURRET_FOV_DEG       = 110.0    # hull turrets: past the hemisphere over the mount (s60c: the real
                                # hull mesh now blocks through-the-ship shots, so the cone no
                                # longer has to be conservative). Half-angle around the outward
                                # hull-face normal (can't fire back through the ship)
TURRET_FOV_COS       = math.cos(math.radians(TURRET_FOV_DEG))
# Interior/hangar turrets face INWARD (toward the bay/carrier center) to defend the hangar — a
# player flying INTO the bay is on the inboard side. Wider cone so they cover the bay volume.
TURRET_FOV_DEG_HANGAR = 110.0
TURRET_FOV_COS_HANGAR = math.cos(math.radians(TURRET_FOV_DEG_HANGAR))
# s50: damage is now DPS (per-second), applied in small ticks and SCALED BY ACCURACY so it tracks
# the visual — when the client's bullets clearly miss (player dodging / at range) little damage
# lands; point-blank on-target = full. (Was a flat per-1.5s volley regardless of hits = "hitscan"
# feel.) DPS values ~match the old volley feel: 15/1.5s≈10 dps MG, 40/1.5s≈27 dps laser.
TURRET_DPS           = 10.0     # MG (heavy) damage per second of accurate sustained fire
TURRET_DPS_HANGAR    = 27.0     # LASER (hangar/interior) dps — high, anti-spawn-camp
TURRET_AIM_PERIOD    = 0.2      # aim/track + fire-flag update cadence (fast => barrel follows the
                                # moving player so the client's bullets actually lead onto them)
TURRET_DMG_PERIOD    = 0.6      # how often server-auth damage is applied (coarser than aim so the
                                # HUD damage indicator isn't spammed); dmg = dps * elapsed * accuracy
TURRET_ACC_MIN       = 0.08     # floor accuracy at max range (bullets mostly miss but a trickle lands)
TURRET_ACC_FALLOFF   = 1.6      # accuracy = max(ACC_MIN, (1 - d/RANGE) ** FALLOFF); >1 = sharper
                                # drop with distance, matching how MG spread widens downrange
TURRET_SPAWN_GRACE   = 3.0      # don't fire at a player within this many seconds of (re)deploy
TURRET_VISIBLE_SHOT  = False    # spawn a NetPersistentShot projectile turret->target. s49 RE
                                # RETRACTS the old "owner/shooter=-1 crashes" claim (the 0x559484
                                # attribution was a mislabeled stub): NetPersistentShot::Deserialize
                                # (FUN_00558480) + init (FUN_00555a60) only STORE owner/shooter via
                                # null-guarded setters (FUN_0042d6f0/FUN_005407e0) and the casts are
                                # null-safe — so owner=shooter=target=-1 with a valid pool is safe,
                                # and all-(-1) also avoids per-client nid ambiguity on broadcast.
TURRET_SHOT_POOL     = 20       # networked shot spec for the visible projectile (rocket = safe)
# s49: the turret's OWN weapon shot pools (from heavy_/hangar_*.json). Both are shotType
# "Simulated". TESTED 2026-06-18: network-spawning pool 8/12 via the shot CREATE CRASHES the
# client with a C++ "struct Aborted" (the isServer assert, shot.cpp:565) — so the old invariant
# ("only networked shot specs are safe to server-spawn") holds for the turret pools too. The
# turret's real MG/laser fire CANNOT be replicated as a shot; it must come from the turret's own
# client-side weapon tick (trigger not yet found) OR stay a networked-pool placeholder (rocket).
TURRET_SHOT_POOL_MG    = 8      # heavy_cannon_turret "0.3 Cal Machine Gun" (Simulated -> unspawnable)
TURRET_SHOT_POOL_LASER = 12     # heavy_beam_cannon (hangar/laser) (Simulated -> unspawnable)
TURRET_SHOT_SPEED    = 1200.0   # projectile speed (world units/s)
TURRET_SHOT_TTL      = 3.0      # despawn the turret shot after this many seconds
NID_TURRET_SHOT_BASE = 5000     # turret-shot net_ids 5000.. (clear of shots 1000.., turrets 700..)
# ── s61: turret PROJECTILES — server-simulated rounds instead of a damage roll ───────────────
# The s50 path rolled dps × distance-accuracy every TURRET_DMG_PERIOD, so a turret hit you no
# matter where its bullets went. RE of the client fire block (FUN_005693c0, runs while
# turret+0x170=1): every shotPeriod each round leaves the pivot along the streamed barrel orient
# (+0x10c), jittered uniform ±0.01 rad pitch/yaw (DAT_00925f8c via FUN_00411060), at the weapon's
# desiredSpeed for shotLifetime. Those rounds are client-local Simulated shots (unspawnable, never
# report a hit), so gs_stub fires the same rounds (turret_ballistics.RoundSim) and damages a ship
# only when one reaches its hull. Aim leads the target like the retail server AI (t = distance /
# shot speed; FUN_00570a20 = weapon spec+0x94 speed) — the client's bullets fly down that barrel,
# so the rounds you see coming are the ones the server simulates, and jinking dodges them.
TURRET_PROJECTILES   = os.environ.get("MB_TURRET_PROJECTILES", "1") != "0"  # 0 = s50 damage roll
TURRET_LEAD          = os.environ.get("MB_TURRET_LEAD", "1") != "0"         # 0 = aim at current pos
TURRET_ROUND_HZ      = 30.0     # round integration rate (swept hit test, so no tunnelling)
TURRET_VEL_WINDOW    = 0.2      # s of ship state samples behind the lead/sweep velocity estimate
TURRET_HIT_FLUSH     = 0.25     # s: coalesce a victim's round hits into one op3 (no HUD spam)
SHIP_MESH_SCALE      = float(os.environ.get("MB_SHIP_MESH_SCALE", "2.0"))  # papa -> world: the client
                                # draws every model at 2.0x (measured on the carrier, s60)
TURRET_ROUND_HIT_PAD = float(os.environ.get("MB_TURRET_ROUND_HIT_PAD", "15"))  # u on top of the
                                # hull radius: our ship pos trails the client by ~1 state packet
TURRET_ROUND_HIT_RADIUS_DEFAULT = 12.0   # hull radius (u) for a ship spec without a collision mesh

def _load_turret_weapons(specs_dir=SPECS_DIR):
    """{TURRET_TYPE_*: {speed, life, period, count}} from the weaponSpec each turret spec mounts
    (heavy -> heavy_cannon_turret MG 500 u/s, 5 s, 0.4 s ×2; hangar -> heavy_beam_cannon 2000 u/s,
    0.3 s, 0.5 s ×2). gov/pir weapon numbers match."""
    media_root = os.path.dirname(os.path.dirname(os.path.dirname(specs_dir)))  # .../media
    tdir = os.path.join(os.path.dirname(specs_dir), "turrets")
    out = {TURRET_TYPE_HEAVY: {"speed": 500.0, "life": 5.0, "period": 0.4, "count": 2},
           TURRET_TYPE_HANGAR: {"speed": 2000.0, "life": 0.3, "period": 0.5, "count": 2}}
    for ttype, fname in ((TURRET_TYPE_HEAVY, "heavy_government.json"),
                         (TURRET_TYPE_HANGAR, "hangar_government.json")):
        try:
            with open(os.path.join(tdir, fname)) as f:
                mount = json.load(f)["weapons"][0]
            with open(media_root + mount["weaponSpec"]) as f:
                wd = json.load(f)
            out[ttype] = {"speed": float(wd["shot"]["desiredSpeed"]),
                          "life": float(wd["shotLifetime"]),
                          "period": float(wd["shotPeriod"]),
                          "count": int(mount.get("weaponCount", 1))}
        except Exception as e:
            print(f"[cfg] turret weapon {fname}: {e} (default)")
    return out
TURRET_WEAPONS = _load_turret_weapons()
if TURRET_RANGE <= 0:
    TURRET_RANGE = TURRET_WEAPONS[TURRET_TYPE_HEAVY]["speed"] * TURRET_WEAPONS[TURRET_TYPE_HEAVY]["life"]

def _load_ship_hit_radii(specs_dir=SPECS_DIR):
    """{config.ID: hull radius (world u)} from each ship spec's collision .papa: the farthest vertex
    from the mesh's box centre × SHIP_MESH_SCALE (mamba ≈ 5.1 papa u, timberwolf ≈ 8.5)."""
    media_root = os.path.dirname(os.path.dirname(os.path.dirname(specs_dir)))
    out = {}
    try:
        import collision_mesh as cm
    except Exception as e:
        print(f"[cfg] ship hull radii unavailable ({e}) -> {TURRET_ROUND_HIT_RADIUS_DEFAULT:g}u")
        return out
    cache = {}
    for sf in glob.glob(os.path.join(specs_dir, "*_government.json")) \
            + glob.glob(os.path.join(specs_dir, "*_pirates.json")):
        try:
            with open(sf) as f:
                d = json.load(f)
            sid, coll = d.get("config", {}).get("ID"), d.get("collision")
            if not sid or not coll:
                continue
            if coll not in cache:
                V, _ = cm.load_papa_mesh(media_root + coll)
                ctr = (V.min(axis=0) + V.max(axis=0)) / 2.0
                cache[coll] = float((((V - ctr) ** 2).sum(axis=1)).max() ** 0.5)
            out[sid] = cache[coll] * SHIP_MESH_SCALE
        except Exception as e:
            print(f"[cfg] ship hull {os.path.basename(sf)}: {e}")
    print(f"[cfg] loaded hull radii for {len(out)} ships")
    return out
SHIP_HIT_RADII = _load_ship_hit_radii()

# s61b: the barrel PIVOT the client aims and fires from is NOT the mount position. Turret tick
# FUN_005693c0 sets +0x164 = +0x158 (mount pos) + rotate(+0xfc mount orient, turretSpec+0xa0),
# and turretSpec+0xa0 (loader FUN_004ede40) = the base model's "Link" attach point × model
# matrix × the 2.0 scene scale: Turret_Base_Govt/Pirate.papa Link (-0.014, 13.06, -0.005)
# through the Y-up->Z-up axis swap = (0.005, 0.014, 13.06) × 2. Same ×2 check on the carrier:
# bone turret_45_-5_5_pt_hangar (131.923 - 7.773, -169.711, -15.019) × 2 = (248.30, -339.42,
# -30.04) = CARRIER_TURRETS_GOV[0]. Aiming from the mount put every barrel ~26u "above" its
# target along the mount's up axis, so the client's rounds flew over the ship.
TURRET_PIVOT_LOCAL = ((0.010, 0.028, 26.120) if os.environ.get("MB_TURRET_PIVOT", "1") != "0"
                      else (0.0, 0.0, 0.0))

def _turret_pivot(pos, orient):
    """World barrel pivot (client turret+0x164) for a mount at `pos` with mount quat `orient`."""
    off = _qrot(orient, TURRET_PIVOT_LOCAL)
    return (pos[0] + off[0], pos[1] + off[1], pos[2] + off[2])

def _turret_world_up(ox, oz):
    """Per-turret up reference for _aim_quat's roll constraint. The 4 side-mounted turrets sit on
    the vertical side walls (|X|≈450, Z≈0); their base-plate up is the wall normal (±X), not world
    up — keeping them world-upright lays them on their side / clips the mount. Everyone else
    (top/bottom/hull-flat mounts) keeps world +Z."""
    if abs(ox) > 400.0 and abs(oz) < 50.0:
        return (1.0 if ox > 0.0 else -1.0, 0.0, 0.0)
    return (0.0, 0.0, 1.0)

def _turret_outward(ox, oy, oz):
    """Approx hull-outward normal at a turret = the carrier-box FACE it sits on (the dominant axis
    of its carrier-local offset, scaled by the hull half-extents). Side turrets -> ±X, fore/aft ->
    ±Y, top/bottom -> ±Z; corner turrets pick the strongest face. Used for the LOS engage cone so a
    turret can't fire through its own hull. (Resting BARREL dir from the mount quat is NOT the hull
    normal — many barrels rest pointing fore/aft — so we derive it from position, not orientation.)"""
    Hx, Hy, Hz = 453.0, 787.0, 192.0          # carrier hull half-extents (turret envelope)
    rx, ry, rz = abs(ox)/Hx, abs(oy)/Hy, abs(oz)/Hz
    if rx >= ry and rx >= rz:
        return (1.0 if ox >= 0 else -1.0, 0.0, 0.0)
    if ry >= rz:
        return (0.0, 1.0 if oy >= 0 else -1.0, 0.0)
    return (0.0, 0.0, 1.0 if oz >= 0 else -1.0)

def _turret_is_hangar(oy):
    """Classify a turret bone as hangar/interior (laser, indestructible) by its carrier-LOCAL Y.
    The 4 hangar mounts per carrier are the ONLY ones at Y~=-339.42 (front port/starboard hangar
    pair) or Y~=+293.01 (rear hangar pair); every other mount's Y is well outside those bands
    (next nearest |Y|~=369/398), so tight windows uniquely select them on BOTH carriers."""
    return (-360.0 < oy < -320.0) or (270.0 < oy < 320.0)

def _build_turret_registry(frames=None, base=None):
    """Deterministic turret table nid -> {pos(world), faction, orient, world_up, type,
    indestructible, dmg}. Single source of truth shared by the spawn loop and combat.
    Mirrors CARRIER_TURRETS_*/ORIENTS_*; per-bone type via _turret_is_hangar.
    frames = (gov, pirate) carrier frames, base = first nid (default: the current world)."""
    gov, pir = frames or (GOV_FRAME, PIRATE_FRAME)
    reg = {}
    nid = NID_TURRET_BASE if base is None else base
    groups = [(gov, 0, CARRIER_TURRETS_GOV, CARRIER_TURRET_ORIENTS_GOV)]
    if PIRATE_CARRIER:
        groups.append((pir, 1, CARRIER_TURRETS_PIR, CARRIER_TURRET_ORIENTS_PIR))
    for frame, faction, offs, oris in groups:
        for (ox, oy, oz), q in zip(offs, oris):
            hangar = _turret_is_hangar(oy)
            wpos, wq = frame.to_world((ox, oy, oz)), frame.orient(q)
            reg[nid] = {"pos": wpos, "faction": faction, "orient": wq,
                        "pivot": _turret_pivot(wpos, wq),
                        "world_up": frame.rotate(_turret_world_up(ox, oz)),
                        "type": TURRET_TYPE_HANGAR if hangar else TURRET_TYPE_HEAVY,
                        "indestructible": hangar,
                        "dps": TURRET_DPS_HANGAR if hangar else TURRET_DPS,
                        "range": TURRET_RANGE_HANGAR if hangar else TURRET_RANGE,
                        "shot_pool": TURRET_SHOT_POOL_LASER if hangar else TURRET_SHOT_POOL_MG,
                        # engage direction + cone for the LOS gate (TURRET_LOS). Hull turrets face
                        # OUTWARD (hull-face normal); interior/hangar face INWARD toward the bay
                        # center (defend the hangar) with a wider cone.
                        "outward": frame.rotate(_norm((-ox, -oy, -oz)) if hangar else _turret_outward(ox, oy, oz)),
                        "fov_cos": TURRET_FOV_COS_HANGAR if hangar else TURRET_FOV_COS}
            nid += 1
    return reg

TURRETS = _build_turret_registry()

# ── CTF flags (s51, 2026-06-20) ─────────────────────────────────────────────────
# CTF "flag" = the He3 payload (obj_type 7). One per carrier; the team byte picks
# the gov/pir model. Wire decoded from Flag::Deserialize (FUN_00439240) — see
# repl_create_flag(). FIRST live test, so guarded like the turrets were:
#   1. world+0x10c[team] must be a live team — flags spawn AFTER the carriers, and
#      teams 0/1 are already proven good (turrets index the same table).
#   2. obj_type 7 factory (ctor FUN_00438120) registers into world+0x1fc; no create
#      block, so a wrong dirty mask just mis-reads fields — watch for silent no-spawn.
# Only spawned in Capture-the-Flag mode (this gs_stub instance runs MB_GAME_MODE=2).
SPAWN_FLAGS   = (GAME_MODE == MODE_CAPTURE_THE_FLAG)
NID_FLAG_BASE = 800          # clear of turrets(700..) / tracers(600) / rocks(200..)
# Flag base = the carrier model's `Flag_Platform` node (2026-11-29). Both carrier .papa files
# put it at model (132.77, 215.0, 140.0); the papa node table is 32-byte records [i16 name,
# pad, 3f pos, 4f quat] at the model's 2nd offset. Model -> carrier-local = ((x - 7.773) * 2,
# 2y, 2z) (model translation -7.773 X, world scale 2.0) — the same rule reproduces the
# winedbg-measured turret mounts exactly (turret01 188,-355.91,84.48 -> 360.46,-711.82,168.95).
# In game this is the green capture ring on the carrier's top rear corner. Was (0, 0, 200).
FLAG_BASE_OFFSET = (250.0, 430.0, 280.0)

def _build_flag_registry(frames=None, base=None):
    """nid -> {pos(world), team}. One flag per carrier (gov team 0, pir team 1),
    positioned at that carrier's world pos + FLAG_BASE_OFFSET."""
    gov, pir = frames or (GOV_FRAME, PIRATE_FRAME)
    base = NID_FLAG_BASE if base is None else base
    reg = {}
    groups = [(gov, 0)]
    if PIRATE_CARRIER:
        groups.append((pir, 1))
    for i, (frame, team) in enumerate(groups):
        reg[base + i] = {"pos": frame.to_world(FLAG_BASE_OFFSET), "team": team}
    return reg

FLAGS = _build_flag_registry()

# ── CTF flag STATE MACHINE (s51) ────────────────────────────────────────────────
# Server-authoritative, like everything else. gs_stub owns each flag's position +
# state; the client just renders what we stream (type-1 Flag::Deserialize updates).
# A flag belongs to a team and sits at that team's base. The ENEMY steals it by
# flying near it, carries it (the flag follows their ship), and CAPTURES by bringing
# it back to their OWN base while their own flag is home. On the carrier's death the
# flag DROPS in space and auto-returns after a timer (or instantly if a teammate of
# the owning team touches it). Proximity is measured against each ship's last known
# world pos (cl.last_pos, the off74 field gs_stub already tracks for hit-tests).
FLAG_PICKUP_RADIUS  = 180.0   # enemy ship within this of the flag -> pickup
FLAG_CAPTURE_RADIUS = 100.0   # carrier within this of its OWN base (Flag_Platform) -> capture (350 felt loose, 2026-11-29)
FLAG_RETURN_RADIUS  = 180.0   # owning-team ship within this of a dropped flag -> return
FLAG_RETURN_SECS    = 30.0    # a dropped flag auto-returns after this long untouched
FLAG_DROP_GRACE     = 4.0     # a freshly-dropped flag just FLOATS this long before it can
                              # be returned/re-grabbed — so killing the carrier leaves a
                              # visible dropped flag instead of an instant teammate-return.
# Carried-flag offset from the ship hull, WORLD space (Z up). The He3 payload at the hull
# centre sits right in the chase-cam's view; drop it below the ship so it stops blocking
# the screen. Tune freely (refine to ship-local once a good magnitude is found).
FLAG_CARRY_OFFSET   = (0.0, 0.0, -80.0)
# 2026-11-29: a carried flag is ATTACHED to the carrier's ship like retail (client draws it at the
# ship's Attach node). MB_FLAG_ATTACH=0 = the old server-streamed position (FLAG_CARRY_OFFSET).
FLAG_ATTACH         = os.environ.get("MB_FLAG_ATTACH", "1") != "0"
CTF_CAPTURE_LIMIT   = int(os.environ.get("MB_CTF_CAPTURE_LIMIT", "10"))  # retail: first to 10 (guide; HUD meter /10); 1 = quick win for tests
                              # first team to this many captures wins. NOTE: the client's
                              # HUD team-progress meter is hard-calibrated to 10 (FUN_004959e0
                              # returns score/10.0), so at 3 the bar only fills ~30% on win —
                              # set to 10 to make the meter top out exactly at the win.
_ctf_score = {0: 0, 1: 0}     # team -> captures (0=gov, 1=pir)

def _team_base(team):
    """Where team `team` scores a capture: its own flag's home on the carrier's Flag_Platform
    (the green ring in game) — was the carrier centre until 2026-11-29."""
    for f in FLAGS.values():
        if f["team"] == team:
            return f["pos"]
    return GOV_CARRIER_POS if team == 0 else PIRATE_CARRIER_POS

def _dist2(a, b):
    return (a[0]-b[0])**2 + (a[1]-b[1])**2 + (a[2]-b[2])**2

class FlagRuntime:
    """Live state for one flag (shared across all clients, like turrets)."""
    def __init__(self, nid, team, home):
        self.nid = nid
        self.team = team            # the team this flag BELONGS to (0=gov, 1=pir)
        self.home = home            # base world pos
        self.state = "base"         # base | carried | dropped
        self.carrier = None         # ClientState carrying it (an enemy of self.team)
        self.pos = home             # current world pos
        self.drop_t = 0.0           # monotonic time it was dropped (return timer)
        self.captures = 0           # times THIS flag has been captured (= the score of
                                    # the team that captures it; -> flag+0xC8 wire field)

    def msg(self, viewer=None):
        """The wire update reflecting the current runtime state, for client `viewer` (needed
        for an attached flag: each client knows the carrier's ship under its own net id)."""
        if not FLAG_ATTACH:
            if self.state == "base":
                return repl_flag_at_base(self.nid, self.home)
            return repl_flag_streamed(self.nid, self.pos)   # carried / dropped
        if self.state == "base":
            return repl_flag_home(self.nid, self.home)
        if self.state == "carried" and self.carrier is not None and viewer is not None:
            cr = self.carrier
            return repl_flag_attached(self.nid, cr.player_nid if viewer is cr else cr.rplayer)
        return repl_flag_detached(self.nid, self.pos)

def _send_flag(fr):
    """fr's current state to every synced client, each with its own view of the carrier."""
    with _clients_lock:
        cs = [c for c in _clients if c.alive and c.synced and not c.is_dummy]
    for c in cs:
        try:
            send_msg(c.conn, fr.msg(c))
        except Exception as e:
            log(f"  [ctf] flag -> {c.name} failed: {e}")

_flags_rt = {nid: FlagRuntime(nid, f["team"], f["pos"]) for nid, f in FLAGS.items()}

_match_over = False           # set once a team reaches CTF_CAPTURE_LIMIT (latches the win)

def _reset_flags():
    """Return every flag home + zero the score (call when a match empties)."""
    global _match_over
    for fr in _flags_rt.values():
        fr.state, fr.carrier, fr.pos, fr.captures = "base", None, fr.home, 0
    _ctf_score[0] = _ctf_score[1] = 0
    _match_over = False

# ── Multiplayer: shared client registry + relay (s22) ───────────────────────────
# Each connection = one player in ONE shared match. The static world (MCO, skybox,
# carriers, rocks, dummies) is deterministic and recreated identically per connection
# (same net_ids -> consistent across clients). What differs per client is its Player +
# Ship net_ids; clients learn about each other via cross-broadcast, and each client's
# ship-state stream is relayed to the others so everyone sees everyone move.
MULTIPLAYER = True
MP_SHIPS = True                    # share+relay ships between clients (see each other
                                   # fly). If a ship-handling bug crashes clients, set
                                   # False for a stable lobby-only baseline.
MP_DIAG = False                    # verbose per-frame [diag] dump of a ship's transform
                                   # fields (pos/vecC/vecD/quat) — for sync debugging.
MP_TELEMETRY = True                # log periodic [tel] (receive cadence: rate, arr_dt,
                                   # pos_step, rot_deg/samp) + [emit] (upsampler output
                                   # rot_deg) summaries. Diagnostic; off by default (it
                                   # measured: client sends ~14Hz, off3 even, arrivals
                                   # jittery, and the upsampler emits rotation correctly).
MP_TELEMETRY_WINDOW = 90           # samples per [tel] summary line.

# ── Remote-ship interpolation timing (s34) ──────────────────────────────────────
# A remote ship's orientation ONLY updates when the client's interp ring CONSUMES a
# sample (FUN_00536580); between samples FUN_00531350 dead-reckons position forward
# along the facing but does NOT rotate. The ring consumes samples while
# sample.time <= playback_clock(ship+0x294), where the playback clock seeds from the
# first sample and free-runs at the RECEIVER's real frame-dt. So consume cadence —
# i.e. how smoothly rotation tracks — is governed entirely by the timestamp we put on
# each relayed sample. Relaying the SENDER's raw stream timestamp (off3) carries its
# frame-time + network jitter, so samples land out of cadence with the receiver's
# smooth clock and orientation gets consumed in BURSTS (frozen, then snaps) = "rotation
# delayed / not happening". MP_SMOOTH_INTERP re-stamps each sample on a smooth
# real-wall-rate clock (anchored to the sender's first off3 so the absolute scale /
# seed / threshold behave exactly as before, just jitter-free).
MP_SMOOTH_INTERP = True
# Seconds the relayed sample time trails the smooth clock. Must exceed inter-sample +
# network jitter so samples are reliably "due" each frame (else they wait in the future
# = stall); larger = more forward dead-reckon between the last sample and render time
# (slight position lead). ~one send interval is a good start.
INTERP_LAG = 0.05

# Which position to relay as the sample (s34 jitter pass):
#   "interp"   = off32 = vecC, the sender's stable world position (centroid). CORRECT.
#   "official" = off74 = ship+0x16c — TESTED s34: NOT a stable world pos, it moves with
#                orientation (forward/bone-relative point) -> position FLINGS on rotation.
MP_POS_FIELD = "interp"
# The remote ship is propelled by the client's OWN spec-speed dead-reckon (FUN_00531350),
# NOT by the velocity we send, and our computed velocity (dpos / network-jittery dt) is a
# noise source. Default off. Flip True only if disabling it reintroduces drift.
MP_SEND_VELOCITY = False

# ── Snapshot interpolation / upsampling (s34, the jitter fix) ────────────────────
# Telemetry showed the client sends state at only ~14Hz (72ms) while rendering at ~60Hz;
# the client's dead-reckon bridges each 72ms gap by flying FORWARD at spec speed along a
# STALE facing -> diverges, worst while turning = position fling + jitter. Fix: gs_stub
# buffers received samples and EMITS smooth interpolated transforms at MP_UPSAMPLE_HZ,
# rendered INTERP_DELAY in the past so it interpolates BETWEEN two real samples (never
# extrapolates). The client then gets a fresh sample every frame -> its dead-reckon barely
# acts -> smooth on-path motion. Set False for the legacy 1:1 relay.
# DEBUG: pin every player to one team (0=gov, 1=pirate) to split a team-correlated bug
# from a slot-order bug. None = normal opposite teams. (Forced-pirate test confirmed both
# ships rotate accurately up close -> sync pipeline is sound; "gov can't see rotation" is
# likely the ~2000u opposite-team spawn distance, not a team bug.)
MP_FORCE_CARRIER_IDX = None
MP_INTERP_UPSAMPLE = True    # REQUIRED for smooth remote ships. The client only updates a
                             # remote ship's orientation (and re-anchors its position) when its
                             # interp ring CONSUMES a sample; between consumes it dead-reckons
                             # FORWARD along the last facing (FUN_00531350). So it needs a
                             # sample every render frame. A 1:1 relay at the ~24Hz source rate
                             # consumes too sparsely -> long forward-fly along a frozen heading
                             # = "no visible rotation + position drifts far then snaps". The
                             # 60Hz emitter interpolates between the sparse source samples so
                             # the client consumes every frame. (The earlier "4-5s bloat" was
                             # actually the s36 timestamp-crawl bug, now fixed, NOT the 60Hz.)
MP_UPSAMPLE_HZ = 60          # emit rate of the interpolated stream (match client fps)
# Render this far behind real-time. Must exceed one source interval (~72ms) + arrival
# jitter so a future sample is (almost) always available to interpolate toward.
# TUNING (s34, hardware): 0.15 gave accurate position+rotation (verified close-range), but
# ~0.5s total perceived latency (our 0.15 + the CLIENT's own interp ring stacks on top).
# Dropping to 0.10 (with LAG 0.03) STARVED the consume -> client fell back to spec-speed
# forward dead-reckon = rocket-away DESYNC. So ~0.13-0.15 was the floor for the stock 14Hz source.
# s36: reverted to the s35 known-good 0.15 to re-establish the working baseline before
# changing the client send rate. (0.08 was part of a multi-change regression.)
INTERP_DELAY = 0.15

# ★s38 INTERP BUFFER (winedbg 2026-06-08): after the clock-domain fix, the client
# clock seeds in-domain and tracks the sample frontier VERY closely (LAN latency ~1ms),
# so the interp buffer is ~0 -> bursty TCP arrival (s36: 130-260ms spikes) starves the
# consume between bursts -> micro forward dead-reckon = jitter. A uniform offset on every
# sample cancels at seed (client seeds from the same stream), so we make ONLY the FIRST
# emitted sample per ship arrive this much "older" -> the receiver seeds its clock this
# far BEHIND the frontier and permanently trails it, keeping future samples buffered
# through bursts. Trades a little latency for smoothness. 0 = old (no buffer / jittery).
MP_INTERP_BUFFER = 0.12

# ── Hitscan / primary-fire visual relay (s44) ────────────────────────────────────
# The non-missile weapons (machine gun, cannon, beam) spawn NO networked object — they
# are client-local FX driven by the ship's per-frame tick FUN_00531590. That tick fires
# the muzzle/tracer/beam whenever ship+0x178[i] (the two "primary firing" bools) are set
# AND ship+0xf8==1 (alive) — and CRUCIALLY that fire block is NOT gated on is_local
# (FUN_00536560), so setting those bools on a REMOTE ship makes its guns fire visibly on
# the other player's screen. The bools replicate through Ship::Deserialize (FUN_00533380)
# dirty bit 0x2: [bool->0x178][bool->0x179][bool->0x180] (the !local gate writes 0x178/9).
# We already receive the client's firing bools in its [2][5][00] state stream (off72/73)
# and its aim point in off74 (ship+0x16c, the crosshair world point the guns converge on —
# NOT the hull position, which is why off74 "diverges" from vecC). So: carry the firing
# bools (bit 0x2) + the real aim (bit 0x100 -> ship+0x16c) on the relayed transform update
# and the remote ship's own weapon code draws the fire. No server-spawned shot (those crash
# clients via the Simulated-shot isServer assert).
MP_FIRE_RELAY = True   # relay primary (hitscan) firing state so others SEE the gun fire
MP_FIRE_AIM   = True   # also relay the real aim point (off74 -> 0x16c) so tracers point
                       # the right way. If a firing ship visibly TELEPORTS to its crosshair,
                       # 0x16c turned out to drive render too -> set this False (muzzle FX
                       # only, aim degenerate) and report.

_clients = []                      # list[ClientState] currently connected
_clients_lock = threading.Lock()

# Shared, server-authoritative turret HP (turret nids are identical across clients).
_turret_hp = {nid: TURRET_HP for nid in TURRETS}
_turret_lock = threading.Lock()
# s59: shared, server-authoritative carrier HP, keyed by carrier nid; team = index into it.
CARRIERS = {NID_CARRIER: {"team": 0, "pos": GOV_CARRIER_POS, "frame": GOV_FRAME}}
if PIRATE_CARRIER:
    CARRIERS[NID_CARRIER2] = {"team": 1, "pos": PIRATE_CARRIER_POS, "frame": PIRATE_FRAME}
_carrier_hp = {nid: CARRIER_MAX_HP for nid in CARRIERS}
_carrier_lock = threading.Lock()

# ── s60: REAL carrier collision geometry (ship_carrier_collision.papa) ──────────────────
# The client renders/collides the carrier model at exactly 2.0x its .papa coordinates (fit:
# all 20 turret mounts land within 1.3u of the scaled collision surface at 2.00, off it at
# 1.95/2.05). Carriers spawn at the identity orientation, so world = papa * 2 + carrier pos.
# Used for torpedo impact (replaces the turret-envelope AABB) and turret line-of-sight.
CARRIER_MESH_SCALE = float(os.environ.get("MB_CARRIER_MESH_SCALE", "2.0"))
CARRIER_MESH       = os.environ.get("MB_CARRIER_MESH", "1") != "0"
CARRIER_COLLISION_PAPA = os.path.join(os.path.dirname(os.path.dirname(SPECS_DIR)),
                                      "ship_carrier_collision.papa")
TURRET_LOS_MESH    = os.environ.get("MB_TURRET_LOS_MESH", "1") != "0"  # hull occludes turrets
TURRET_LOS_SKIP    = 40.0    # u: start the LOS ray this far off the mount (it sits on the hull)
_carrier_meshes = {}         # carrier nid -> collision_mesh.CollisionMesh in WORLD space
_carrier_mesh_src = None     # (module, verts, faces) once loaded
_carrier_mesh_status = "carrier collision mesh disabled (MB_CARRIER_MESH=0) -> AABB"
if CARRIER_MESH:
    try:
        import collision_mesh as _cm
        _cv, _cf = _cm.load_papa_mesh(CARRIER_COLLISION_PAPA)
        _carrier_mesh_src = (_cm, _cv, _cf)          # 2026-12-01: rebuilt per level
        for _nid, _c in CARRIERS.items():
            _carrier_meshes[_nid] = _cm.CollisionMesh(_cv, _cf, CARRIER_MESH_SCALE, _c["pos"],
                                                      yaw_deg=_c["frame"].yaw)
        _carrier_mesh_status = (f"carrier collision mesh: {len(_cf)} tris x{CARRIER_MESH_SCALE:g} "
                                f"for {len(_carrier_meshes)} carriers (turret LOS "
                                f"{'on' if TURRET_LOS_MESH else 'off'})")
    except Exception as _e:
        _carrier_mesh_status = f"carrier collision mesh UNAVAILABLE ({_e}) -> AABB fallback"
        _carrier_meshes = {}

def _turret_wire_hp(tnid, hp):
    """gs_stub HP (TURRET_HP scale) -> the client's spec scale (turretSpec startingHealth)."""
    spec_max = TURRET_SPEC_HP.get(TURRETS.get(tnid, {}).get("type", TURRET_TYPE_HEAVY), 10000.0)
    return max(0.0, hp) / TURRET_HP * spec_max

def _send_turret_health(tnid, hp, conn=None):
    """Push a turret's health to every client (or just `conn` for a late joiner)."""
    if not TURRET_HEALTH_SYNC:
        return
    msg = repl_update_turret_health(tnid, _turret_wire_hp(tnid, hp))
    if conn is not None:
        send_msg(conn, msg)
    else:
        _broadcast_all(msg)

def _send_carrier_health(nid, hp, conn=None):
    if not CARRIER_HEALTH_SYNC:
        return
    msg = repl_update_carrier_health(nid, hp)
    if conn is not None:
        send_msg(conn, msg)
    else:
        _broadcast_all(msg)

def _reset_carriers():
    """Carriers + turrets back to full and the CA win latch cleared (match emptied)."""
    global _match_over
    _match_over = False
    with _carrier_lock:
        for nid in _carrier_hp:
            _carrier_hp[nid] = CARRIER_MAX_HP
    with _turret_lock:
        for nid in _turret_hp:
            _turret_hp[nid] = TURRET_HP
# Current aim target per turret: nid -> victim.rship (or None=idle). Tracked so the AI loop
# only re-sends a dirty&0x10 target UPDATE when the target actually changes (see TURRET_AIM).
_turret_target = {}
# Current fire state per turret: nid -> bool. Edge-triggered so we only send a +0x170 UPDATE when
# firing actually starts/stops (target acquired / lost), not every volley (see TURRET_FIRE).
_turret_firing = {}
# s61: barrel direction each engaged turret's rounds fly along (set by the AI loop, lead included;
# absent = not firing) and when its weapon is next ready (TURRET_PROJECTILES).
_turret_aim_dir = {}
_turret_next_fire = {}

# ── 2026-12-01: CARRIER WORLD per level (ROADMAP 14) ─────────────────────────────────────────
# Retail rebuilds the whole level every match while players stay connected (lobby entry clears the
# server world FUN_004950c0, match start builds a new Level FUN_00495470); players hold their Team,
# not a carrier. With MB_RETAIL_CARRIERS the carriers follow the level, so a level change destroys
# the carriers, turrets and flags and creates them at the new level's placement. Carriers take
# pos/orient only at create (Carrier::Deserialize binds while fresh), so they can't be moved.
# Each rebuild uses the OTHER nid band — destroying and re-creating one nid in a burst broke the
# skybox (s69) and the rocks (s72). Everything carrier-derived is one CarrierWorld, swapped whole
# under _world_lock; the module globals (NID_CARRIER, CARRIERS, TURRETS, FLAGS, frames, HP tables,
# meshes) are rebound to it, so code that reads them at call time follows automatically.
CW_BANDS = ({"carrier": (NID_CARRIER, NID_CARRIER2), "turret": NID_TURRET_BASE, "flag": NID_FLAG_BASE},
            {"carrier": (20000, 20001), "turret": 20100, "flag": 20200})

class CarrierWorld:
    def __init__(self, band, frames, carriers, turrets, flags, meshes):
        self.band, self.frames = band, frames
        self.carriers, self.turrets, self.flags, self.meshes = carriers, turrets, flags, meshes
        self.carrier_nids = CW_BANDS[band]["carrier"]

    def create_msgs(self):
        """Carrier creates, then turret creates (full health)."""
        msgs = [repl_create_carrier(nid, team_idx=c["team"], pos=c["pos"], orient=c["frame"].quat)
                for nid, c in sorted(self.carriers.items())]
        if SPAWN_TURRETS:
            msgs += [repl_create_turret(tnid, type_idx=t["type"], faction=t["faction"],
                                        pos=t["pos"], orient=t["orient"])
                     for tnid, t in sorted(self.turrets.items())]
        return msgs

    def destroy_msgs(self):
        """Retail world-clear order (FUN_004950c0): carriers, then turrets."""
        msgs = [repl_destroy(nid) for nid in sorted(self.carriers)]
        if SPAWN_TURRETS:
            msgs += [repl_destroy(tnid) for tnid in sorted(self.turrets)]
        return msgs

    def flag_create_msgs(self):
        return [repl_create_flag(fnid, team=f["team"], pos=f["pos"]) for fnid, f in sorted(self.flags.items())]

    def flag_destroy_msgs(self):
        return [repl_destroy(fnid) for fnid in sorted(self.flags)]

def _level_frames(level_idx):
    """(gov, pirate) frames for a level: retail placement with MB_RETAIL_CARRIERS, else classic."""
    key = LEVELS[level_idx]["key"] if 0 <= level_idx < len(LEVELS) else ""
    frames = carrier_frame.retail_frames(key) if RETAIL_CARRIERS else None
    return tuple(frames or carrier_frame.default_frames(CARRIER_SEPARATION))

def _make_carrier_world(level_idx, band):
    frames = _level_frames(level_idx)
    gov, pir = frames
    b = CW_BANDS[band]
    carriers = {b["carrier"][0]: {"team": 0, "pos": gov.pos, "frame": gov}}
    if PIRATE_CARRIER:
        carriers[b["carrier"][1]] = {"team": 1, "pos": pir.pos, "frame": pir}
    meshes = {}
    if _carrier_mesh_src is not None:
        cm, cv, cf = _carrier_mesh_src
        meshes = {nid: cm.CollisionMesh(cv, cf, CARRIER_MESH_SCALE, c["pos"], yaw_deg=c["frame"].yaw)
                  for nid, c in carriers.items()}
    return CarrierWorld(band, frames, carriers, _build_turret_registry(frames, b["turret"]),
                        _build_flag_registry(frames, b["flag"]), meshes)

def _install_carrier_world(cw):
    """Make `cw` the server's carrier world (call under _world_lock, between the old world's
    destroys and the new one's creates). HP full, turret AI state cleared, flags home."""
    global _cw, GOV_FRAME, PIRATE_FRAME, GOV_CARRIER_POS, PIRATE_CARRIER_POS, NID_CARRIER, NID_CARRIER2
    global CARRIERS, TURRETS, FLAGS, _carrier_meshes, _carrier_hp, _turret_hp, _flags_rt
    with _carrier_lock, _turret_lock:
        _cw = cw
        GOV_FRAME, PIRATE_FRAME = cw.frames
        GOV_CARRIER_POS, PIRATE_CARRIER_POS = GOV_FRAME.pos, PIRATE_FRAME.pos
        NID_CARRIER, NID_CARRIER2 = cw.carrier_nids
        CARRIERS, TURRETS, FLAGS, _carrier_meshes = cw.carriers, cw.turrets, cw.flags, cw.meshes
        _carrier_hp = {nid: CARRIER_MAX_HP for nid in CARRIERS}
        _turret_hp = {nid: TURRET_HP for nid in TURRETS}
        _flags_rt = {nid: FlagRuntime(nid, f["team"], f["pos"]) for nid, f in FLAGS.items()}
    for d in (_turret_target, _turret_firing, _turret_aim_dir, _turret_next_fire):
        d.clear()
    _reset_flags()

# the world the module-level tables above were built for (band 0, the starting level)
_cw = CarrierWorld(0, (GOV_FRAME, PIRATE_FRAME), CARRIERS, TURRETS, FLAGS, _carrier_meshes)

# ── s45 client-driven shot despawn ───────────────────────────────────────────────
# A server-spawned NetPersistentShot (torpedo/rocket) doesn't simulate its own flight on
# our stub, and the client never self-removes a replicated object — it waits for the
# server's [3][nid] destroy. The real server knew when the shot collided because IT ran
# the physics; we don't. BUT the firing client runs its OWN collision detection (that's
# what plays the detonation FX) and, on detonation, sends a replicator type-4 message
# [4][shotNid] (decoded s45 from live capture: arrives exactly one flight-time after the
# spawn, references our shot nids 1000+, sent by each client that saw the hit). So we mirror
# that: on [4][shotNid] destroy the shot on ALL clients — it despawns at the REAL client
# collision (asteroid / carrier / ship / armed / unarmed, all handled by the client). A
# long lifetime timer is kept only as a fallback for a shot that never reports (flew into
# the void). _live_shots gates this to shot nids so a [4][shipNid] never deletes a ship.
_live_shots = {}                   # shot net_id -> firer ClientState (live server-spawned shots)
_shot_spawn_t = {}                 # shot net_id -> monotonic spawn time (diag: [4] arrival delta)
_shot_hp = {}                      # shot net_id -> remaining HP (s59d: torpedoes can be shot down)
_live_shots_lock = threading.Lock()

def _destroy_shot(nid):
    """Destroy a live server-spawned shot on every client (idempotent — only the first call
    for a given nid does anything). Returns True if it was a live shot."""
    with _live_shots_lock:
        firer = _live_shots.pop(nid, None)
        _shot_spawn_t.pop(nid, None)
        _shot_hp.pop(nid, None)
        # (s59c: _pending_carrier is NOT popped here — the lifetime [4] can beat a long ETA by
        #  a hair; _carrier_torpedo_arrives checks liveness itself.)
    if firer is None:
        return False
    msg = repl_destroy(nid)
    try:
        if firer.alive:
            send_msg(firer.conn, msg)
    except Exception:
        pass
    _broadcast_others(firer, msg)
    return True

def _detonate_shot(snid):
    """s59e: full detonation on every client — shot op1 (clientProcessMessage FUN_00558860 ->
    FUN_00558e80 -> FUN_00556170: plays shotSpec+0x134 = `impactParticleSpec` (the torpedo's
    nuke_explosion) + the impact sound at the shot's position) — then remove the model a
    moment later ([3][nid] alone only gives the small removal poof)."""
    with _live_shots_lock:
        if snid not in _live_shots:
            return
    _broadcast_all(repl_submsg(snid, bytes([0x01])))
    threading.Timer(SHOT_REMOVE_DELAY, _destroy_shot, args=(snid,)).start()

def _hit_shot(snid, shooter, dmg):
    """s59d: a client's guns hit live shot `snid`. Torpedoes have TORPEDO_HP; when it runs out:
    op1 destruction FX on every client, cancel any queued carrier damage, remove the model."""
    if not TORPEDO_SHOOTDOWN:
        return
    with _sec_lock:
        info = _sec_info.get(snid)
    w = info["weapon"] if info else {}
    if w.get("ignore_bullets"):
        return                                       # s74: bullets pass through rockets
    with _live_shots_lock:
        if snid not in _live_shots:
            return
        firer = _live_shots[snid]
        prev = _shot_hp.get(snid, TORPEDO_HP)
        if prev < 0.0:
            return                                   # already killed; model removal pending
        hp = prev - dmg
        _shot_hp[snid] = -1.0 if hp <= 0.0 else hp
        if hp > 0.0:
            return
        _pending_carrier.pop(snid, None)
    _detonate_shot(snid)
    by = shooter.name if shooter is not None else "a turret"
    log(f"  [combat] {by} SHOT DOWN {w.get('name', 'shot')} nid={snid} (fired by {firer.name})")
    if shooter is not None and shooter is not firer and w.get("awards_kill", True):
        _stat(shooter, "torpedo_kills")              # s63; retail: spec awardsTorpedoKill (+0x99)
        _toast("!LOC0106:%0% has taken out a torpedo!\n", shooter.name)
        _broadcast_scoreboard()

_used_slots = set()                # slots currently in use; reused on disconnect so two
                                   # players always get slot0+slot1 -> gov+pirate (the slot
                                   # %2 team rule broke when a monotonic counter climbed
                                   # across reconnects, spawning everyone on one team).

def _alloc_slot():                 # lowest free slot; call under _clients_lock
    s = 0
    while s in _used_slots:
        s += 1
    _used_slots.add(s)
    return s

class ClientState:
    def __init__(self, conn, addr):
        self.conn = conn
        self.addr = addr
        with _clients_lock:
            self.slot = _alloc_slot()
        # SELF ids: EVERY client is net_id 1 (player) / 5 (ship) in its OWN view — the
        # proven single-player path. The engine assumes the local player is net_id 1
        # (s22: a slot at player_nid=21 asserted/crashed on deploy after "Creating
        # hangar"). So each client sends/receives its own objects as 1/5, and we give
        # it distinct REMOTE ids for how the OTHER clients see it; the relay translates
        # 5 -> rship when forwarding so everyone has a consistent, collision-free view.
        self.player_nid = 1
        self.ship_nid = 5
        # s37b: SMALL remote net_ids (was 2000+/2100+). The freeze is a client-side
        # consume failure where our type-1 UPDATES don't land on the remote ship's
        # Deserialize (create works/renders, but ship+0x294 never seeds). Prime suspect:
        # the replicator indexes objects by net_id as a DIRECT vector index, so big ids
        # (2100+) may route create-vs-update differently / land OOB (heap-dependent =
        # intermittent). Use ids in the free 6-199 band (taken: 0-5 fixed, 200+ rocks,
        # 300+ dummies, 1000+ shots) to test that.
        self.rplayer = 10 + self.slot * 2   # how others see this client's player (10,12,..)
        self.rship   = 11 + self.slot * 2   # how others see this client's ship   (11,13,..)
        # Placeholder until the login ticket resolves the real player (see the
        # connect handler); player_id stays None for clients with no valid ticket.
        self.name = PLAYER_NAME if self.slot == 0 else f"Player{self.slot + 1}"
        self.player_id = None
        # Opposite teams: even slots = gov carrier (team 0, -X), odd slots = pirate
        # carrier (team 1, +X). carrier_idx = the player's Team index (player+0x4c) drives its team;
        # the spawn carrier + ship-spec UI follow it. Each client is its own player_nid 1
        # at its carrier_idx, and sees the other client on the opposite team.
        # MP_FORCE_CARRIER_IDX (debug): pin EVERY player to one team to disentangle a
        # team-correlated bug from a slot-order bug. None = normal opposite-teams.
        if MP_FORCE_CARRIER_IDX is None:
            self.carrier_idx = self.slot % 2
            self.tube = (self.slot // 2) % len(CARRIER_TUBES)
        else:
            self.carrier_idx = MP_FORCE_CARRIER_IDX
            self.tube = self.slot % len(CARRIER_TUBES)   # keep same-team ships apart
        self.spec = SHIP_SPEC
        self.deployed = False
        self.spawn_pos = None
        self.deploy_t = 0.0           # last (re)deploy time — turret-AI respawn grace
        self.alive = True
        # s51: relay-eligibility gate. A client is `alive` the instant it connects, but
        # it must NOT receive relayed remote-ship/world messages until it has been
        # introduced to those objects (the MP-sync step). Otherwise the 60Hz upsampler
        # relays an existing ship's UPDATE (its rship net_id) before this client got that
        # ship's CREATE -> client crashes on an unknown net_id. Set True after MP sync.
        self.synced = False
        self.captures = 0          # CTF: flags this player personally carried home (Tab scoreboard)
        self.stats = {}            # s63: match counters (mbdata.SCORING_EVENTS names + "deaths")
        self.life_score0 = 0       # live score when the current life began (bounty tiers)
        self.bounty = 0            # s74: Cred on this player's head (player+0xa4, dirty 0x80)
        self.last_shot_nid = None  # s74: newest secondary (rocket remote detonation)
        self.has_flag = False      # s74: carrying a CTF flag (player+0xd0, dirty 0x200)
        self.life_gen = 0          # s64: bumped by a rematch reset; stale launch/respawn timers bail
        self.chat_t = 0.0          # s65: last relayed chat line (retail 0.5 s rate limit)
        self.is_dummy = False      # s66: server-side target dummy (TARGET_DUMMIES)
        self.ready = False         # s68: pressed Ready in the shared lobby
        self.in_match = False      # s68: past the lobby (sent Match(3) + ship select)
        # Track A combat: server-owned HP + latest world pos (off74) for hit tests.
        self.upgrade_mults = {}      # s70: {bit: mult} from the owner's upgrades for self.spec
        self.max_hp = SHIP_HP.get(self.spec, DEFAULT_HP)
        self.hp = self.max_hp
        self.last_damage_t = 0.0     # s58: monotonic time of last hit (regen delay gate)
        self.hp_synced = None        # s58: last HP value pushed over the wire (None = fresh)
        self.hp_sync_t = 0.0         # s58: monotonic time of that push
        self.hp_tick_t = 0.0         # s58: last regen integration time
        self.last_pos = None
        self.last_render_pos = None  # s43: accurate rendered world pos (vecC) for tracers/visuals
        self.fire = (0, 0)           # s44: latest primary-firing bools (ship+0x178/0x179)
        self.aim_point = None        # s44: latest aim/crosshair world point (off74 -> ship+0x16c)
        self.last_diag_t = 0.0     # s41c: COMBAT_DIAG primary-fire log rate-limit
        self.prev_vecC = None         # last relayed world pos (for velocity calc)
        self.clk_seeded = False       # s38: first emitted transform seeds the receiver's
                                      # clock MP_INTERP_BUFFER behind the frontier (see emitter)
        self.prev_t = 0.0             # monotonic time of last snapshot
        self.ts0 = None               # sender off3 at first relayed sample (scale anchor)
        self.relay_t0 = 0.0           # monotonic time of that first relayed sample
        self.tel = None               # telemetry accumulator (see relay block)
        self.samples = collections.deque(maxlen=24)  # (recv_t, pos, quat) for upsampling
        self.samples_lock = threading.Lock()

# 2026-12-01: Player dirty 0x01 = player+0x48 "connected" (Player::Deserialize FUN_00479c50). Never
# sent before, so every player read as disconnected: the lobby chat panel's send (FUN_00466fb0)
# silently refuses for a disconnected local player, the roster sorts connected players first
# (FUN_00465810), and the player label gets ", disconnected" (FUN_0052b310). MB_PLAYER_CONNECTED=0
# reverts to the old create.
PLAYER_CONNECTED = os.environ.get("MB_PLAYER_CONNECTED", "1") != "0"

def _player_create_msg(nid, name, carrier_idx):
    """[1][nid][OBJ_PLAYER][dirty=0x03][name][connected=1][zigzag carrier_idx] — Deserialize reads
    the name (first create), then the 0x01 byte, then the 0x02 team. Used both for a client's own
    player (nid=1) and for remote players (nid=rplayer, no op0)."""
    nb = name.encode()
    if not PLAYER_CONNECTED:
        return (vle(1) + vle(nid) + vle(OBJ_PLAYER)
                + vle(0x02) + vle(len(nb)) + nb + zigzag(carrier_idx))
    return (vle(1) + vle(nid) + vle(OBJ_PLAYER)
            + vle(0x03) + vle(len(nb)) + nb + b"\x01" + zigzag(carrier_idx))

# s23: a remote ship self-simulates iff ship+0x110 != 0, and the bind sets
# ship+0x110 = ownerPlayer+0x4a (the "is local player" flag). In this DEBUG build
# remote players never init +0x4a (0xCD garbage) -> remote ship reads as local ->
# self-propels. Creating the remote ship with NO owner makes the bind skip setting
# ship+0x110, leaving it at the ctor value (expected 0 = non-local -> interpolate).
# Trade-off: no owner association (name/kill attribution); fine for motion sync.
# s23 test: owner-less remote ship DID drop the self-sim path but ALSO removed the
# ally HUD indicator (no owner -> no team -> no marker), making it untrackable. So keep
# the owner; the real fix is zeroing the remote player's +0x4a (binary patch) so the
# owned ship reads as non-local. Left here as a toggle for experiments.
MP_REMOTE_SHIP_OWNERLESS = False  # s36: ownerless made the remote ship INVISIBLE (not just
                                  # marker-less) -> not viable. The owner is needed for the ship
                                  # to render/associate. Keep owned; if the intermittent self-sim
                                  # (ship+0x110 from owner+0x4a) needs fixing, do it via a binary
                                  # patch that forces ship+0x110=0 for remote ships, not this.

# ── s66: TARGET DUMMIES — practice ships to shoot at ─────────────────────────────────────
# Each dummy is a bot player: a ClientState with no socket whose ship-state samples come from
# target_dummies.pose() instead of a game client. Everything built for players then works on it —
# joiners are introduced to it (player + owned remote ship, so it renders), the 60 Hz relay
# emitter draws it moving, guns / torpedoes / missiles (incl. homing locks) damage it, health
# bars and the explosion play, and it respawns DUMMY_RESPAWN_SECS after dying. One group per
# carrier, on the OTHER team, DUMMY_DISTANCE in front of that carrier (so each team has targets):
# a parked Mamba, a strafing Stingray, an orbiting Rhino. Turrets ignore dummies; practice kills
# give no kill credit / Cred unless MB_DUMMY_CREDIT=1. Fixed slots 40+ (remote ids 90+) so real
# players keep slots 0/1 and their team parity.
TARGET_DUMMIES      = os.environ.get("MB_DUMMIES", "1") != "0"
DUMMY_CREDIT        = os.environ.get("MB_DUMMY_CREDIT", "0") != "0"
DUMMY_DISTANCE      = float(os.environ.get("MB_DUMMY_DISTANCE", "1200"))  # u in front of carrier
DUMMY_RESPAWN_SECS  = 6.0       # after death (> DESTROY_DELAY, so the corpse is gone first)
DUMMY_HZ            = 15.0      # sample rate, like a client's state stream
DUMMY_SLOT_BASE     = 40
DUMMY_TS0           = 10.0      # sample clock anchor (keeps emitted interp times positive)
DUMMY_LAYOUT = (                # (pattern, ship spec prefix, offset from the group anchor)
    ("parked", "LT_FTR_1",  (0.0, -600.0, 0.0)),
    ("strafe", "HVY_FTR_1", (0.0,    0.0, 150.0)),
    ("orbit",  "BMR_1",     (0.0,  600.0, 0.0)),
)
_dummies = []
_dummy_t0 = time.monotonic()

class _NullConn:
    """Socket stand-in for a bot player: every send is dropped."""
    def sendall(self, data):
        return None

    def send(self, data):
        return len(data)

    def __getattr__(self, name):
        return lambda *a, **k: None

class DummyClient(ClientState):
    def __init__(self, idx, team, spec, pattern, anchor, toward):
        ClientState.__init__(self, _NullConn(), ("dummy", idx))
        with _clients_lock:
            _used_slots.discard(self.slot)       # real players keep the low slots
        self.slot = DUMMY_SLOT_BASE + idx
        self.rplayer, self.rship = 10 + self.slot * 2, 11 + self.slot * 2
        self.is_dummy = True
        self.name = f"Target ({pattern})"
        self.carrier_idx = team
        self.spec = spec
        self.max_hp = self.hp = SHIP_HP.get(spec, DEFAULT_HP)
        self.pattern, self.anchor, self.toward = pattern, anchor, toward
        self.synced = True
        self.dead_t = None

def _dummy_pose(d, now):
    pos, heading = target_dummies.pose(d.pattern, d.anchor, now - _dummy_t0, toward=d.toward)
    return pos, engine_quat.facing(heading)

def _respawn_dummy(d, now):
    """(Re)create a dummy's ship where its pattern has it now, on every synced player."""
    pos, quat = _dummy_pose(d, now)
    d.spawn_pos = d.last_render_pos = d.last_pos = pos
    with d.samples_lock:
        d.samples.clear()
        d.samples.append((now, pos, quat))
    d.hp, d.hp_synced, d.last_damage_t = d.max_hp, None, 0.0
    d.ts0, d.relay_t0, d.clk_seeded = DUMMY_TS0, now, False
    d.deployed, d.deploy_t, d.dead_t = True, now, None
    _broadcast_others(d, _remote_ship_msg(d))

def _spawn_target_dummies():
    if not TARGET_DUMMIES:
        return
    now = time.monotonic()
    # each team's targets sit DUMMY_DISTANCE out from its own carrier, toward the enemy carrier
    toward_pir = _norm(tuple(PIRATE_CARRIER_POS[i] - GOV_CARRIER_POS[i] for i in range(3)))
    groups = [(1, GOV_CARRIER_POS, toward_pir)]                 # pirate targets for gov players
    if PIRATE_CARRIER:
        groups.append((0, PIRATE_CARRIER_POS, tuple(-c for c in toward_pir)))  # gov targets for pirates
    for team, cpos, toward in groups:
        base = tuple(cpos[i] + toward[i] * DUMMY_DISTANCE for i in range(3))
        suffix = "_PIR" if team == 1 else "_GOV"
        for pattern, spec, off in DUMMY_LAYOUT:
            anchor = tuple(base[i] + off[i] for i in range(3))
            d = DummyClient(len(_dummies), team, spec + suffix, pattern, anchor, toward)
            with _clients_lock:
                _clients.append(d)
            _dummies.append(d)
            _respawn_dummy(d, now)
    log(f"[*] target dummies: {len(_dummies)} ("
        + ", ".join(f"{d.name} {d.spec} team{d.carrier_idx} hp{d.max_hp:.0f}" for d in _dummies)
        + f"), respawn {DUMMY_RESPAWN_SECS:g}s, kill credit {'on' if DUMMY_CREDIT else 'off'}")

def _dummy_loop():
    """Feed every live dummy a fresh ship-state sample at DUMMY_HZ; respawn dead ones."""
    period = 1.0 / DUMMY_HZ
    while True:
        time.sleep(period)
        now = time.monotonic()
        for d in list(_dummies):
            try:
                if not d.deployed:
                    if d.dead_t is None:
                        d.dead_t = now
                        log(f"  [dummy] {d.name} destroyed — respawn in {DUMMY_RESPAWN_SECS:g}s")
                    elif now - d.dead_t >= DUMMY_RESPAWN_SECS:
                        _respawn_dummy(d, now)
                        log(f"  [dummy] {d.name} respawned")
                    continue
                pos, quat = _dummy_pose(d, now)
                d.last_render_pos = d.last_pos = pos
                with d.samples_lock:
                    d.samples.append((now, pos, quat))
            except Exception as e:
                log(f"  [dummy] {d.name} tick failed: {e}")

def _remote_ship_msg(cl):
    """Plain FLYING ship create (REMOTE ids) so OTHER clients see cl's ship — no launch
    sequence / op2 / op3 (those are the owning client's local UI only)."""
    owner = -1 if MP_REMOTE_SHIP_OWNERLESS else cl.rplayer
    return repl_create_ship(cl.rship, spec_name=cl.spec,
                            owner_nid=owner, ship_state=1, pos=cl.spawn_pos, cfg=_ship_cfg(cl),
                            orient=_spawn_orient(cl))

def _broadcast_others(cl, msg):
    """Send a framed message to every connected client except cl."""
    if not MULTIPLAYER:
        return
    with _clients_lock:
        # s51: only relay to clients past MP-sync (synced) — an un-introduced joiner
        # would get an UPDATE for a remote rship it has no CREATE for and crash.
        others = [c for c in _clients if c is not cl and c.alive and c.synced]
    for c in others:
        try:
            send_msg(c.conn, msg)
        except Exception as e:
            log(f"  [mp] broadcast -> slot{c.slot} failed: {e}")

def _broadcast_all(msg):
    """Send a framed message to EVERY connected client (shared world objects: turrets)."""
    with _clients_lock:
        # s51: gate on synced too — a joiner mid-setup may not yet hold the shared
        # object (e.g. turret) a death/FX message targets.
        cs = [c for c in _clients if c.alive and c.synced]
    for c in cs:
        try:
            send_msg(c.conn, msg)
        except Exception as e:
            log(f"  [turret] broadcast -> slot{c.slot} failed: {e}")

def _hit_turret(tnid, attacker, dmg):
    """Apply `dmg` to turret `tnid` (server-authoritative shared HP). Broadcast op0
    (DamageInfo FX) to all clients, and op1 (explosion) when destroyed."""
    indestructible = TURRETS.get(tnid, {}).get("indestructible", False)
    with _turret_lock:
        hp = _turret_hp.get(tnid, 0.0)
        if hp <= 0.0:                                    # already destroyed
            return
        if not indestructible:                           # hangar/laser turrets never die (spec
            hp -= dmg                                    # marks them indestructible) — show the
            _turret_hp[tnid] = hp                        # hit FX but keep HP, so they keep firing
        dead = hp <= 0.0 and not indestructible
    impact = TURRETS[tnid]["pos"]
    inst = attacker.rplayer if COMBAT_ATTRIBUTION else -1
    _broadcast_all(repl_turret_damage(tnid, dmg, impact, instigator_nid=inst,
                                      weapon_idx=COMBAT_WEAPON_FX_IDX))
    if not indestructible:
        _send_turret_health(tnid, hp)                    # s59: moves the HealthBar under it
    if dead:
        _stat(attacker, "turret_kills")                  # s63
        _broadcast_scoreboard()
        _broadcast_all(repl_turret_death(tnid))          # op1 = explosion FX
        if TURRET_DESTROY_WIRE:
            _broadcast_all(repl_destroy(tnid))           # [3][nid] = remove the model
    if COMBAT_DIAG:
        log(f"  [turret] {attacker.name} hit turret {tnid} -{dmg:.0f} "
            f"-> hp={max(hp,0.0):.0f}/{TURRET_HP:.0f}{' DESTROYED' if dead else ''}")

_pending_carrier = {}   # shot nid -> {nid, attacker, dmg, impact, t_pred} (torpedo en route)

def _combat_hit_carrier(shooter, origin, direction, dmg, arm_time, shot_nid=None, speed=None):
    """s59 Carrier Assault: a TORPEDO whose flight path enters the ENEMY carrier's hull box.
    Returns True if the path reaches a carrier. Ships are tested first by the caller; this
    only runs when no ship was in the way.
    s59f: the server mirrors the client's own rules instead of a distance guess —
      * the torpedo ARMS `arm_time` seconds after launch (spec `armingTime`);
      * it HITS when it reaches the hull, at ETA = distance-to-hull / speed
        (the un-padded hull box; the pad is only detection slop, not fuse distance);
      * armed at impact  -> damage + full detonation (op1 nuke FX) + remove;
        unarmed at impact -> no damage, small poof + remove (it does NOT fly on).
    The client's [4][shotNid] is a lifetime-expiry signal only (re-verified s59c), so the
    ETA timer is the only server-side stand-in for the collision."""
    if not (CARRIER_DAMAGE and GAME_MODE == MODE_CARRIER_ASSAULT and COMBAT_ENABLED) or dmg <= 0.0:
        return False
    for nid, c in CARRIERS.items():
        if c["team"] == shooter.carrier_idx:
            continue                                     # own carrier
        mesh = _carrier_meshes.get(nid)
        if mesh is not None:
            # s60: first crossing of the REAL hull (bay walls included) along the path.
            t = mesh.raycast(origin, direction, COMBAT_MAX_RANGE)
            if t is None:
                continue
            t = max(t, 1.0)                         # >0 so the ETA timer fires after registration
        else:
            span = _carrier_ray_span(c, origin, direction, CARRIER_HULL_HALF, COMBAT_MAX_RANGE)
            if span is None:
                half = tuple(h + CARRIER_HULL_PAD for h in CARRIER_HULL_HALF)
                span = _carrier_ray_span(c, origin, direction, half, COMBAT_MAX_RANGE)
                if span is None:
                    continue
            t_in, t_out = span
            arm_dist = arm_time * speed if speed else 0.0
            if t_in <= 0.0:
                # launched INSIDE the envelope (no mesh): detonate when armed if still inside
                if arm_dist < t_out:
                    t = max(arm_dist, 1.0)
                else:
                    log(f"  [carrier] {shooter.name} torpedo nid={shot_nid} launched inside "
                        f"carrier {nid} envelope, exits at {t_out:.0f}u before arming -> miss")
                    return True
            else:
                t = t_in
        dlen = math.sqrt(sum(v * v for v in direction)) or 1.0
        impact = tuple(origin[i] + t * direction[i] / dlen for i in range(3))
        eta = (t / speed) if speed else 0.0
        armed = eta >= arm_time
        if not (CARRIER_HIT_AT_ETA and shot_nid is not None and speed):
            if armed:
                _hit_carrier(nid, shooter, dmg * CARRIER_DMG_SCALE, impact)
            return True
        with _live_shots_lock:
            _pending_carrier[shot_nid] = {"nid": nid, "attacker": shooter, "armed": armed,
                                          "dmg": dmg * CARRIER_DMG_SCALE, "impact": impact}
        threading.Timer(eta, _carrier_torpedo_arrives, args=(shot_nid,)).start()
        log(f"  [carrier] {shooter.name} torpedo nid={shot_nid} -> carrier {nid} in "
            f"{eta:.1f}s ({t:.0f}u); arms at {arm_time:.1f}s -> "
            f"{'ARMED' if armed else 'UNARMED'} at impact")
        return True
    return False

def _carrier_torpedo_arrives(snid):
    """ETA timer: the torpedo reaches the carrier hull now. Armed -> damage + nuke;
    unarmed -> poof + remove. Skipped if the shot was already torn down (shot down / firer
    left)."""
    with _live_shots_lock:
        p = _pending_carrier.pop(snid, None)
        live = snid in _live_shots
    if p is None:
        return
    if not live:
        log(f"  [carrier] torpedo nid={snid} gone before reaching the carrier -> no damage")
        return
    if p["armed"]:
        _hit_carrier(p["nid"], p["attacker"], p["dmg"], p["impact"])
        if SHOT_DESPAWN_AT_ETA:
            _detonate_shot(snid)               # s59e: nuke FX at the hull, then remove
    else:
        log(f"  [carrier] torpedo nid={snid} reached carrier {p['nid']} UNARMED -> "
            f"no damage, despawn")
        if SHOT_DESPAWN_AT_ETA:
            _destroy_shot(snid)                # small removal poof only

def _hit_carrier(nid, attacker, dmg, impact):
    """Apply `dmg` to carrier `nid` (shared HP), broadcast FX + the health value, and on
    death: explosion (op1) + declare the attacker's team the winner (CA win condition)."""
    if not (CARRIER_DAMAGE and GAME_MODE == MODE_CARRIER_ASSAULT):
        return                                   # s68: carriers only take damage in Carrier Assault
    with _carrier_lock:
        hp = _carrier_hp.get(nid, 0.0)
        if hp <= 0.0:
            return
        hp -= dmg
        _carrier_hp[nid] = hp
        dead = hp <= 0.0
    inst = attacker.rplayer if COMBAT_ATTRIBUTION else -1
    _broadcast_all(repl_carrier_damage(nid, dmg, impact, instigator_nid=inst,
                                       weapon_idx=COMBAT_WEAPON_FX_IDX))
    _send_carrier_health(nid, hp)
    log(f"  [carrier] {attacker.name} hit carrier {nid} -{dmg:.0f} "
        f"-> hp={max(hp,0.0):.0f}/{CARRIER_MAX_HP:.0f}{' DESTROYED' if dead else ''}")
    _stat(attacker, "torpedo_hits")                     # s63: every armed torpedo on a hull
    if dead:
        _stat(attacker, "carrier_kills")
    _broadcast_scoreboard()                             # CA header shows carrier health
    if dead:
        _broadcast_all(repl_carrier_death(nid))
        if not _match_over:
            _declare_winner(attacker.carrier_idx)

def _combat_hit_turrets(shooter, total_dmg):
    """Server-side turret hit adjudication. The client does NOT report turret hits, but its
    ship-state stream carries off74 = ship+0x16c = the AIM POINT (where the guns converge /
    the crosshair lands in the world). So just damage the turret NEAREST that aim point —
    robust, no ray origin/direction guesswork (which was ~983u off, off74 vs hull vecC)."""
    aim = shooter.last_pos                      # = off74 aim point (see parse_ship_state)
    if aim is None or total_dmg <= 0.0:
        return
    best = None
    best_d = None
    for tnid, t in TURRETS.items():
        with _turret_lock:
            if _turret_hp.get(tnid, 0.0) <= 0.0:
                continue
        d = math.dist(aim, t["pos"])
        if best_d is None or d < best_d:
            best_d, best = d, tnid
    if best is not None and best_d <= TURRET_HIT_RADIUS:
        _hit_turret(best, shooter, total_dmg)
    elif COMBAT_DIAG and best is not None and (time.monotonic() - shooter.last_diag_t) > 1.0:
        shooter.last_diag_t = time.monotonic()
        log(f"  [turret] {shooter.name} aim MISS (nearest turret {best} dist={best_d:.0f} "
            f"> {TURRET_HIT_RADIUS:.0f}; aim={tuple(round(v) for v in aim)})")

def _turret_accuracy(d, rng):
    """Fraction of sustained fire that lands at range `d` (vs this turret's max `rng`) — scales
    turret damage so it tracks the visual (bullets spread + lead-error more downrange). 1.0
    point-blank -> TURRET_ACC_MIN at/over max range. accuracy = max(MIN, (1 - d/rng) ** FALLOFF)."""
    frac = 1.0 - d / rng
    return TURRET_ACC_MIN if frac <= 0.0 else max(TURRET_ACC_MIN, frac ** TURRET_ACC_FALLOFF)

def _turret_ai_loop():
    """Offensive turrets — server-driven (the client renders the fire from its own weapon tick).
    Runs every TURRET_AIM_PERIOD: each LIVE turret tracks the nearest ENEMY-faction player in range
    (stream aim +0x10c + target +0x14c + fire flag +0x170 so the client auto-fires its real weapon).
    Server-authoritative damage is applied every TURRET_DMG_PERIOD, SCALED BY ACCURACY (distance) so
    it matches the visual instead of flat 'hitscan' chip. Turret faction F shoots carrier_idx != F."""
    shot_seq = 0
    last_dmg_t = time.monotonic()
    while True:
        time.sleep(TURRET_AIM_PERIOD)
        if not (COMBAT_ENABLED and SPAWN_TURRETS and TURRET_OFFENSIVE):
            continue
        if TURRET_AIM_DEBUG:
            # Calibration: point EVERY live turret at a fixed known quat; no targeting, no damage.
            for tnid in TURRETS:
                with _turret_lock:
                    if _turret_hp.get(tnid, 0.0) <= 0.0:
                        continue
                _broadcast_all(repl_turret_orient(tnid, TURRET_AIM_DEBUG_QUAT))
            continue
        now = time.monotonic()
        do_damage = (now - last_dmg_t) >= TURRET_DMG_PERIOD
        dmg_dt = now - last_dmg_t
        with _clients_lock:
            players = [c for c in _clients if c.alive and c.deployed
                       and (c.last_render_pos or c.last_pos)
                       and (now - c.deploy_t) >= TURRET_SPAWN_GRACE     # respawn grace
                       and not c.is_dummy]                              # s66
        shots = _turret_shot_targets()             # s74: enemy secondaries are targets too
        if not players and not shots:
            # No targets: cease fire on any turret still firing (don't leave +0x170 stuck on).
            _turret_aim_dir.clear()
            if TURRET_FIRE:
                for tnid in list(_turret_firing):
                    if _turret_firing.get(tnid):
                        _turret_firing[tnid] = False
                        _broadcast_all(repl_turret_fireflag(tnid, False))
            if do_damage:
                last_dmg_t = now
            continue
        for tnid, t in TURRETS.items():
            with _turret_lock:
                if _turret_hp.get(tnid, 0.0) <= 0.0:
                    continue                       # destroyed turret doesn't fire
            tpos, fac = t["pivot"], t["faction"]   # s61b: aim/range/LOS from the barrel pivot
            best = None
            best_d = None
            outward = t.get("outward")
            fov_cos = t["fov_cos"]
            trange = t["range"]
            def in_sight(pos, d):
                if TURRET_LOS and outward and d > 1e-3:
                    # facing/LOS: target must be in the mount's forward cone (else hull blocks).
                    dirx = ((pos[0]-tpos[0])/d, (pos[1]-tpos[1])/d, (pos[2]-tpos[2])/d)
                    if (dirx[0]*outward[0] + dirx[1]*outward[1] + dirx[2]*outward[2]) < fov_cos:
                        return False               # outside the engage cone -> no line of sight
                if TURRET_LOS_MESH and _carrier_meshes:
                    # s60: the turret's own hull (real collision mesh) must not be in the way.
                    own_nid = NID_CARRIER if fac == 0 else NID_CARRIER2
                    mesh = _carrier_meshes.get(own_nid)
                    if mesh is not None and mesh.segment_blocked(tpos, pos, skip_near=TURRET_LOS_SKIP):
                        return False               # hull between mount and target
                return True
            for c in players:
                if c.carrier_idx == fac:           # same team -> friendly
                    continue
                ppos = c.last_render_pos or c.last_pos
                d = math.dist(tpos, ppos)
                if d > trange or not in_sight(ppos, d):
                    continue
                if best_d is None or d < best_d:
                    best_d, best, best_pos = d, c, ppos
            # s74: the retail AI (turret tick FUN_005693c0) takes the NEAREST enemy Targetable it
            # can see — ships and secondaries alike — so a rocket fired ahead draws the fire.
            best_shot = None
            for snid, steam, spos, svel in shots:
                if steam == fac:
                    continue
                d = math.dist(tpos, spos)
                if d > trange or (best_d is not None and d >= best_d) or not in_sight(spos, d):
                    continue
                best_d, best, best_pos, best_shot = d, None, spos, (snid, svel)
            found = best is not None or best_shot is not None
            aim_pos = None
            if found:
                aim_pos = best_pos
                if TURRET_LEAD:
                    # s61: lead the target like the retail AI. The client's own rounds fly down
                    # this barrel, so the visible bullets go where the simulated ones do.
                    aim_pos = turret_ballistics.lead_point(
                        tpos, best_pos, _ship_vel(best) if best is not None else best_shot[1],
                        TURRET_WEAPONS[t["type"]]["speed"])
            aim_dir = turret_ballistics.direction(tpos, aim_pos) if aim_pos is not None else None
            if aim_dir is None:
                _turret_aim_dir.pop(tnid, None)
            else:
                _turret_aim_dir[tnid] = aim_dir
            if TURRET_AIM and found:
                # Swing the model to face the victim by streaming its orientation (+0x10c) every
                # tick (fast => smooth track; world-space => broadcast; client slerps between).
                _broadcast_all(repl_turret_orient(
                    tnid, _aim_quat(tpos, aim_pos, world_up=t.get("world_up"))))
                if TURRET_AIM_TARGET:   # also set the target ref (per-recipient) — full fire state
                    cur_key = best.rship if best is not None else ("shot", best_shot[0])
                    if _turret_target.get(tnid) != cur_key:
                        _turret_target[tnid] = cur_key
                        if best is None:           # a shot has the same net id on every client
                            _broadcast_all(repl_turret_target(tnid, best_shot[0]))
                        else:
                            send_msg(best.conn, repl_turret_target(tnid, NID_SHIP))
                            _broadcast_others(best, repl_turret_target(tnid, best.rship))
            if TURRET_FIRE:
                # Drive the client's own weapon tick: +0x170=1 while a target is in range makes the
                # turret auto-fire its real weapon locally (MG/beam) at its cooldown. Edge-triggered.
                want = found
                if _turret_firing.get(tnid, False) != want:
                    _turret_firing[tnid] = want
                    _broadcast_all(repl_turret_fireflag(tnid, want))
            if best is None:
                continue
            if do_damage and not TURRET_PROJECTILES:   # s50 fallback: damage roll × accuracy
                acc = _turret_accuracy(best_d, trange)
                dmg = t["dps"] * dmg_dt * acc
                apply_damage(best, dmg, best_pos, attacker=None)
                if COMBAT_DIAG:
                    log(f"  [turret] {tnid} (fac{fac},{'laser' if t['indestructible'] else 'mg'}) "
                        f"-> {best.name} d={best_d:.0f} acc={acc:.2f} -{dmg:.1f} (hp {best.hp:.0f})")
            if TURRET_VISIBLE_SHOT:
                dx = tuple(best_pos[i] - tpos[i] for i in range(3))
                dlen = math.sqrt(sum(v * v for v in dx)) or 1.0
                vel = tuple(v / dlen * TURRET_SHOT_SPEED for v in dx)
                snid = NID_TURRET_SHOT_BASE + (shot_seq % 1000)
                shot_seq += 1
                # NetPersistentShot requires a NON-NULL owner Player: the factory FUN_00557040
                # UNCONDITIONALLY does owner->0xD8 = shot (FUN_00559470), so owner=-1 => null
                # deref crash @0x559484 (the real cause, RE'd s49 — NOT the parse, which null-
                # guards owner). Owner is cosmetic bookkeeping only here (the rocket renders from
                # its own pos/vel and turret damage is server-auth + separate), so send PER-
                # RECIPIENT with each client's OWN local player nid (=1) — always resolves on that
                # client, no per-client rplayer mapping needed. shooter/target=-1 are null-safe.
                with _clients_lock:
                    recips = [c for c in _clients if c.alive]
                for c in recips:
                    try:
                        send_msg(c.conn, repl_create_shot(
                            snid, t["shot_pool"], owner_nid=c.player_nid, shooter_nid=-1,
                            target_nid=-1, pos=tpos, quat=(0.0, 0.0, 0.0, 1.0), vel=vel))
                    except Exception as e:
                        log(f"  [turret] shot -> slot{c.slot} failed: {e}")
                threading.Timer(TURRET_SHOT_TTL,
                                lambda n=snid: _broadcast_all(repl_destroy(n))).start()
        if do_damage:
            last_dmg_t = now

# ── s61: turret projectile sim (see TURRET_PROJECTILES) ──────────────────────────────────
_turret_rounds = turret_ballistics.RoundSim()   # owned by _turret_round_loop only

def _turret_shot_targets(hittable=False):
    """Live secondaries the turrets can see: [(nid, team, pos, vel)], or with hittable=True the
    ones a round can hit [(nid, team, pos, vel, radius)] (not the bullet-proof rockets)."""
    if not (TURRET_TARGET_SHOTS and SECONDARY_SIM):
        return []
    with _sec_lock:
        if hittable:
            return [(nid, sh.team, sh.pos, sh.vel, sh.radius) for nid, sh in _sec_sim.shots.items()
                    if nid in _sec_info and not _sec_info[nid]["weapon"].get("ignore_bullets")]
        return [(nid, sh.team, sh.pos, sh.vel) for nid, sh in _sec_sim.shots.items()]

def _ship_vel(c):
    """World velocity of c's ship from its recent state samples (lead + the swept hit test)."""
    with c.samples_lock:
        samples = list(c.samples)
    return turret_ballistics.estimate_velocity(samples, TURRET_VEL_WINDOW)

def _ship_hit_radius(c):
    """Turret-round hit sphere for c's ship: its collision hull radius + TURRET_ROUND_HIT_PAD."""
    return SHIP_HIT_RADII.get(c.spec, TURRET_ROUND_HIT_RADIUS_DEFAULT) + TURRET_ROUND_HIT_PAD

def _round_reach(t, aim_dir, reach):
    """Clip a volley's flight at the first carrier hull along the barrel, so rounds don't pass
    through ships (own hull: start past the mount, which sits on it)."""
    if not (TURRET_LOS_MESH and _carrier_meshes):
        return reach
    tpos = t["pivot"]
    own = NID_CARRIER if t["faction"] == 0 else NID_CARRIER2
    for nid, mesh in _carrier_meshes.items():
        skip = TURRET_LOS_SKIP if nid == own else 0.0
        if skip >= reach:
            continue
        origin = tuple(tpos[i] + aim_dir[i] * skip for i in range(3))
        if not turret_ballistics.ray_aabb_enters(origin, aim_dir, mesh.bounds[0], mesh.bounds[1],
                                                 reach - skip):
            continue
        hit = mesh.raycast(origin, aim_dir, max_t=reach - skip)
        if hit is not None:
            reach = skip + hit
    return reach

def _turret_round_loop():
    """s61: fire and fly turret rounds. Every engaged turret (aim in _turret_aim_dir) fires its
    weapon's `count` rounds each shotPeriod along its barrel; rounds fly at spec speed until they
    reach an enemy ship's hull sphere (-> damage at the impact point), a carrier hull, or their
    range. A victim's hits are coalesced into one apply_damage per TURRET_HIT_FLUSH."""
    period = 1.0 / TURRET_ROUND_HZ
    last = time.monotonic()
    pending = {}                        # victim -> [dmg, impact, rounds]
    last_flush = stats_t = last
    fired = landed = 0
    while True:
        time.sleep(period)
        now = time.monotonic()
        dt, last = min(now - last, 0.25), now
        if not (COMBAT_ENABLED and SPAWN_TURRETS and TURRET_OFFENSIVE and TURRET_PROJECTILES):
            _turret_rounds.clear()
            pending.clear()
            continue
        for tnid, aim_dir in list(_turret_aim_dir.items()):
            with _turret_lock:
                if _turret_hp.get(tnid, 0.0) <= 0.0:
                    continue
            ready = _turret_next_fire.get(tnid, 0.0)
            if now < ready:
                continue
            t = TURRETS[tnid]
            w = TURRET_WEAPONS[t["type"]]
            # weapon cooldown: hold the cadence while firing continuously, restart it after idle
            _turret_next_fire[tnid] = (ready if now - ready < w["period"] else now) + w["period"]
            reach = _round_reach(t, aim_dir, w["speed"] * w["life"])
            dmg = t["dps"] * w["period"] / max(1, w["count"])    # t["dps"] if every round lands
            _turret_rounds.fire(t["pivot"], aim_dir, w["speed"], reach, dmg, t["faction"], tnid,
                                w["count"])
            fired += w["count"]
        if len(_turret_rounds):
            with _clients_lock:
                victims = [c for c in _clients if c.alive and c.deployed and _ship_pos(c)
                           and (now - c.deploy_t) >= TURRET_SPAWN_GRACE and not c.is_dummy]
            targets = [(c, c.carrier_idx, _ship_pos(c), _ship_vel(c), _ship_hit_radius(c))
                       for c in victims]
            # s74: rounds also hit enemy torpedoes / missiles (any hit destroys one); rockets
            # ignore bullets, so they soak up the fire untouched
            targets += [(("shot", snid), team, pos, vel, radius + TURRET_ROUND_HIT_PAD)
                        for snid, team, pos, vel, radius in _turret_shot_targets(hittable=True)]
            for c, _tnid, dmg, impact in _turret_rounds.step(dt, targets):
                if isinstance(c, tuple):
                    _hit_shot(c[1], None, max(dmg, TORPEDO_HP))
                    continue
                hit = pending.setdefault(c, [0.0, impact, 0])
                hit[0] += dmg
                hit[1] = impact
                hit[2] += 1
                landed += 1
        if pending and now - last_flush >= TURRET_HIT_FLUSH:
            for c, (dmg, impact, n) in pending.items():
                apply_damage(c, dmg, impact, attacker=None)
            pending.clear()
            last_flush = now
        if COMBAT_DIAG and now - stats_t >= 5.0:
            if fired:
                log(f"  [turret] rounds last {now - stats_t:.0f}s: {fired} fired, {landed} hit "
                    f"({100.0 * landed / fired:.0f}%), {len(_turret_rounds)} in flight")
            stats_t, fired, landed = now, 0, 0

# ── s62: SECONDARY projectile sim (torpedoes / rockets / missiles) ─────────────────────────
# A server-spawned NetPersistentShot flies straight on every client from its create pos/vel and
# never detonates by itself (the client's [4][shotNid] is only its lifetime expiry). The s42
# path ray-cast ONCE at fire time against where the enemy was then (and against last_pos, the
# aim point), so a moving ship was long gone when a 100 u/s torpedo arrived and it flew straight
# through. Now every secondary flies the line the clients draw (secondary_sim.SecondarySim) and
# is resolved when it actually reaches something:
#   * an enemy ship hull (collision-hull radius + the shot's own collision radius + pad), or the
#     enemy carrier's collision mesh;
#   * armed (flight time >= spec armingTime) -> op1 detonation FX + damage; unarmed -> poof;
#   * retail damage (shot.cpp FUN_00557710 -> blast FUN_00556700; Ship takeDamage FUN_00533fd0):
#     the ship/turret it hits takes the spec damage (a torpedo's full 2,000,000), then the blast
#     hits every enemy centre within explosionRadius R for damage × explosionDamageMultiplier ×
#     (R - d)/R (torpedo up to 2000 in 500u, advanced 1500, rocket 225 in 100u) unless a carrier
#     hull blocks the line; each hit on a ship is max(amount, its current hp × bonusDamagePercent);
#   * an armed TORPEDO reaching the enemy carrier also deals its raw damage to the hull;
#   * lock-on missiles home like the retail shot tick FUN_00557a00 (turn at most rotationRate per
#     server tick toward the target) and the server pushes shot UPDATEs so clients draw the curve.
SECONDARY_SIM        = os.environ.get("MB_SECONDARY_SIM", "1") != "0"   # 0 = s42 fire-time ray
SECONDARY_SIM_HZ     = 30.0
SECONDARY_HIT_PAD    = float(os.environ.get("MB_SECONDARY_HIT_PAD", "15"))  # u, as the turret pad
TURRET_SPLASH_RADIUS = 20.0     # u: turret body radius around its pivot (direct hits)
MISSILE_TURN_HZ      = float(os.environ.get("MB_MISSILE_TURN_HZ", "60"))  # retail server ticks/s
                                # a homing shot turns rotationRate per — ASSUMED 60 (0.06 rad ->
                                # 3.6 rad/s); lower it if tracking missiles feel inescapable
MISSILE_UPDATE_HZ    = float(os.environ.get("MB_MISSILE_UPDATE_HZ", "15"))  # steered-shot UPDATE
                                # rate (0 = never send: homing still decides hits, clients see a
                                # straight flight)
TRIGGER_DETONATE     = os.environ.get("MB_TRIGGER_DETONATE", "1") != "0"   # s74: rockets detonate
                                # where they are when their firer presses fire again
SECONDARY_DIRECT_CAP = float(os.environ.get("MB_SECONDARY_DIRECT_CAP", "0"))  # 0 = retail: a direct
                                # torpedo hit is its full 2,000,000; >0 caps direct-hit ship damage
BLAST_LOS_SKIP       = 5.0      # u: blast line-of-sight ray starts this far from the blast point
_sec_sim = secondary_sim.SecondarySim()
_sec_info = {}                  # shot nid -> {"shooter", "weapon"} for every simulated shot
_sec_lock = threading.Lock()
_shot_radius_cache = {}

def _shot_radius(collision):
    """World collision radius of a shot model: its _collision.papa farthest vertex × 2.0
    (torpedo ≈ 10u, missiles/rockets ≈ 8u)."""
    if collision not in _shot_radius_cache:
        r = 8.0
        try:
            import collision_mesh as cm
            media_root = os.path.dirname(os.path.dirname(os.path.dirname(SPECS_DIR)))
            V, _ = cm.load_papa_mesh(media_root + collision)
            ctr = (V.min(axis=0) + V.max(axis=0)) / 2.0
            r = float((((V - ctr) ** 2).sum(axis=1)).max() ** 0.5) * SHIP_MESH_SCALE
        except Exception as e:
            log(f"  [sec] shot collision {collision!r}: {e} (radius {r:g})")
        _shot_radius_cache[collision] = r
    return _shot_radius_cache[collision]

def repl_update_shot(net_id, spec_idx, owner_nid, shooter_nid, target_nid, pos, quat, vel,
                     scalar=1.0):
    """NetPersistentShot UPDATE: the create payload minus the objtype byte (UPDATE wire has none).
    Deserialize FUN_00558480 re-applies pos (snapped when it diverged), orient, vel and target on a
    live shot — how the retail server pushed a homing missile's new course."""
    p = vle(1) + vle(net_id)
    p += zigzag(owner_nid)
    p += zigzag(shooter_nid)
    p += zigzag(target_nid)
    p += vle(spec_idx)
    p += struct.pack("<3f", *pos)
    p += struct.pack("<4f", *quat)
    p += struct.pack("<3f", *vel)
    p += struct.pack("<f", scalar)
    return p

def _quat_retarget(q0, fwd0, fwd1):
    """Engine quat q0 (x,y,z,w) turned so its nose moves from unit fwd0 to unit fwd1 (s67: was a
    (w,x,y,z) product, so steered missiles pointed nowhere near their travel)."""
    return engine_quat.retarget(q0, fwd0, fwd1)

def _secondary_target(shooter, nid):
    """The lock target a firer named in its shot event (its own view: an enemy's rship or a turret
    nid) as a sim key — that enemy's ClientState or ("turret", nid) — or None."""
    if nid is None or nid < 0:
        return None
    if nid in TURRETS:
        return ("turret", nid)
    with _clients_lock:
        return next((c for c in _clients if c is not shooter and c.rship == nid), None)

def _target_nid_for(tkey, viewer):
    """How `viewer` knows target `tkey`: its own ship is its ship_nid, another ship its rship."""
    if tkey is None:
        return -1
    if isinstance(tkey, tuple):
        return tkey[1]
    return tkey.ship_nid if tkey is viewer else tkey.rship

def _send_others_each(cl, build):
    """_broadcast_others with a per-recipient message: build(viewer) -> framed message."""
    if not MULTIPLAYER:
        return
    with _clients_lock:
        others = [c for c in _clients if c is not cl and c.alive and c.synced]
    for c in others:
        try:
            send_msg(c.conn, build(c))
        except Exception as e:
            log(f"  [mp] shot -> slot{c.slot} failed: {e}")

def _secondary_launch(nid, shooter, sec, pos, vel, pool=0, quat=(1.0, 0.0, 0.0, 0.0),
                      target=None):
    """Hand a freshly spawned secondary to the flight sim (target = lock key for homing)."""
    w = sec or {"name": "default", "dmg": COMBAT_SECONDARY_DMG, "life": DESTROY_SHOTS_TTL,
                "arming": 0.0, "explrad": 0.0, "explmult": 1.0, "collision": "", "dmgtype": "",
                "bonus": 0.0, "turn": 0.0, "lock": False, "trigger": False,
                "ignore_bullets": False}
    radius = _shot_radius(w["collision"]) if w.get("collision") else 8.0
    turn = w.get("turn", 0.0) if target is not None else 0.0
    with _sec_lock:
        _sec_info[nid] = {"shooter": shooter, "weapon": w, "pool": pool, "quat": quat,
                          "fwd0": _norm(quat_forward(quat)), "target": target, "sent_t": 0.0}
        _sec_sim.add(nid, pos, vel, w["life"], w["arming"], radius, shooter.carrier_idx,
                     target=target, turn=turn)
    shooter.last_shot_nid = nid          # retail player+0xd8: the shot a trigger press detonates

def _sec_locate(key):
    """Where a homing shot steers: a live enemy ship's hull or a live turret's pivot."""
    if isinstance(key, tuple):
        with _turret_lock:
            alive = _turret_hp.get(key[1], 0.0) > 0.0
        return TURRETS[key[1]]["pivot"] if alive else None
    return _ship_pos(key) if key.alive and key.deployed else None

def _sec_targets():
    """Everything a secondary can hit directly: deployed ships and live turrets."""
    with _clients_lock:
        ships = [c for c in _clients if c.alive and c.deployed and _ship_pos(c)]
    out = [(c, c.carrier_idx, _ship_pos(c), _ship_vel(c),
            SHIP_HIT_RADII.get(c.spec, TURRET_ROUND_HIT_RADIUS_DEFAULT) + SECONDARY_HIT_PAD)
           for c in ships]
    if SPAWN_TURRETS:
        with _turret_lock:
            live = [tnid for tnid in TURRETS if _turret_hp.get(tnid, 0.0) > 0.0]
        out += [(("turret", tnid), TURRETS[tnid]["faction"], TURRETS[tnid]["pivot"],
                 (0.0, 0.0, 0.0), TURRET_SPLASH_RADIUS) for tnid in live]
    return out

def _sec_carrier_hit(shot, p0, p1):
    """First ENEMY carrier hull crossing on the step p0->p1 as (fraction, carrier nid), or None
    (a bomber's own hull is ignored — its torpedoes launch from inside it)."""
    seg = tuple(p1[i] - p0[i] for i in range(3))
    L = math.sqrt(sum(v * v for v in seg))
    if L < 1e-6:
        return None
    d = tuple(v / L for v in seg)
    best = None
    for nid, c in CARRIERS.items():
        if c["team"] == shot.team:
            continue
        mesh = _carrier_meshes.get(nid)
        if mesh is not None:
            if not turret_ballistics.ray_aabb_enters(p0, d, mesh.bounds[0], mesh.bounds[1], L):
                continue
            t = mesh.raycast(p0, d, max_t=L)
        else:
            span = _carrier_ray_span(c, p0, d, CARRIER_HULL_HALF, L)
            t = None if span is None else max(span[0], 0.0)
        if t is not None and t <= L and (best is None or t / L < best[0]):
            best = (t / L, nid)
    return best

def _turret_dmg_from_spec(tnid, spec_dmg):
    """Spec-scale damage (against turretSpec startingHealth) -> gs_stub's TURRET_HP scale."""
    return spec_dmg * TURRET_HP / TURRET_SPEC_HP.get(TURRETS[tnid]["type"], 10000.0)

def _blast_blocked(origin, pos):
    """A retail blast only reaches what a ray from it hits first; carrier hulls are the blockers
    gs_stub has geometry for."""
    return any(mesh.segment_blocked(origin, pos, skip_near=BLAST_LOS_SKIP)
               for mesh in _carrier_meshes.values())

def _secondary_resolve(kind, shot, key, point, armed):
    """A simulated secondary reached a target ("target": a ClientState or ("turret", nid)), a
    carrier hull ("obstacle", key = carrier nid) or the end of its life ("expire")."""
    with _sec_lock:
        info = _sec_info.pop(shot.nid, None)
    if info is None or kind == "expire":
        return                       # end of life: the TTL timer / client [4] removes the model
    shooter, w = info["shooter"], info["weapon"]
    turret_hit = kind == "target" and isinstance(key, tuple)
    if kind == "obstacle":
        what = f"carrier {key}"
    elif kind == "trigger":
        what = "its trigger"
    else:
        what = f"turret {key[1]}" if turret_hit else key.name
    if not armed:
        log(f"  [sec] {shooter.name} {w['name']} nid={shot.nid} reached {what} UNARMED "
            f"({shot.age:.1f}s < {w['arming']:.1f}s) -> no damage")
        _destroy_shot(shot.nid)
        return
    _detonate_shot(shot.nid)
    ship_events = {}                 # ClientState -> [amount, ...] in retail order (hit, blast)
    turret_hits = {}                 # tnid -> spec-scale damage
    if turret_hit:
        turret_hits[key[1]] = w["dmg"]
    elif kind == "target":
        direct = w["dmg"] if SECONDARY_DIRECT_CAP <= 0.0 else min(w["dmg"], SECONDARY_DIRECT_CAP)
        ship_events[key] = [direct]
    if w["explrad"] > 0.0:
        sp = math.sqrt(sum(v * v for v in shot.vel)) or 1.0
        origin = tuple(point[i] - shot.vel[i] / sp * shot.radius for i in range(3))
        centre = w["dmg"] * w["explmult"]
        with _clients_lock:
            ships = [(c, c.carrier_idx, _ship_pos(c)) for c in _clients
                     if c.alive and c.deployed and _ship_pos(c)]
        for c, falloff in secondary_sim.blast_victims(origin, w["explrad"], shooter.carrier_idx,
                                                      ships):
            if not _blast_blocked(origin, _ship_pos(c)):
                ship_events.setdefault(c, []).append(centre * falloff)
        if SPAWN_TURRETS:
            turrets = [(tnid, t["faction"], t["pivot"]) for tnid, t in TURRETS.items()]
            for tnid, falloff in secondary_sim.blast_victims(origin, w["explrad"],
                                                             shooter.carrier_idx, turrets):
                if not _blast_blocked(origin, TURRETS[tnid]["pivot"]):
                    turret_hits[tnid] = turret_hits.get(tnid, 0.0) + centre * falloff
    dealt = []
    for c, amounts in ship_events.items():
        for amount in amounts:       # takeDamage per event: max(amount, current hp × bonus%)
            dmg = max(amount, c.hp * w.get("bonus", 0.0))
            apply_damage(c, dmg, point, attacker=shooter)
            dealt.append(f"{c.name} -{dmg:.0f}")
    for tnid, amount in turret_hits.items():
        _hit_turret(tnid, shooter, _turret_dmg_from_spec(tnid, amount))
    hull = kind == "obstacle" and w["dmgtype"] == "torpedo"
    if hull:
        _hit_carrier(key, shooter, w["dmg"] * CARRIER_DMG_SCALE, point)
    log(f"  [sec] {shooter.name} {w['name']} nid={shot.nid} DETONATED on {what} after "
        f"{shot.age:.1f}s: ships [{', '.join(dealt)}], {len(turret_hits)} turret(s)"
        f"{' + carrier hull' if hull else ''}")

def _trigger_detonate(cl):
    """s74: rocket remote detonation. The client sends Player message type 7 when fire is pressed
    with a `useTrigger` shot in flight; the retail server (Player serverProcessMessage 0x479e90
    case 7 -> FUN_0047ca90 -> shot FUN_00558e80) takes the player's newest shot (player+0xd8) and,
    if its spec has useTrigger and it has armed (shot+0xf0 <= 0), blasts where it is (FUN_00556700),
    sends op1 and destroys it."""
    if not TRIGGER_DETONATE:
        return
    with _sec_lock:
        nid = cl.last_shot_nid
        shot = _sec_sim.shots.get(nid)
        info = _sec_info.get(nid)
        if shot is None or info is None or not info["weapon"].get("trigger") \
                or shot.age < shot.arming:
            return
        _sec_sim.remove(nid)
    _secondary_resolve("trigger", shot, None, shot.pos, True)

def _push_shot_update(nid, pos, vel, info):
    """Send a steered shot's new course to every client (per-recipient owner/shooter/target ids)."""
    firer = info["shooter"]
    sp = math.sqrt(sum(v * v for v in vel)) or 1.0
    quat = _quat_retarget(info["quat"], info["fwd0"], tuple(v / sp for v in vel))
    tkey = info["target"]

    def build(viewer):
        own = viewer is firer
        return repl_update_shot(nid, info["pool"],
                                owner_nid=firer.player_nid if own else firer.rplayer,
                                shooter_nid=firer.ship_nid if own else firer.rship,
                                target_nid=_target_nid_for(tkey, viewer),
                                pos=pos, quat=quat, vel=vel)
    try:
        if firer.alive:
            send_msg(firer.conn, build(firer))
    except Exception:
        pass
    _send_others_each(firer, build)

def _secondary_sim_loop():
    """s62: fly every live server-spawned secondary, steer homing ones, push their new course and
    resolve impacts (see SECONDARY_SIM)."""
    period = 1.0 / SECONDARY_SIM_HZ
    last = time.monotonic()
    while True:
        time.sleep(period)
        now = time.monotonic()
        dt, last = min(now - last, 0.25), now
        with _sec_lock:
            if not len(_sec_sim):
                continue
            with _live_shots_lock:
                gone = [nid for nid in _sec_sim.shots if nid not in _live_shots]
            for nid in gone:                     # shot down, expired or its firer left
                _sec_sim.remove(nid)
                _sec_info.pop(nid, None)
        targets = _sec_targets()
        due = []
        with _sec_lock:
            events = _sec_sim.step(dt, targets, obstacle=_sec_carrier_hit, locate=_sec_locate,
                                   turn_hz=MISSILE_TURN_HZ)
            if MISSILE_UPDATE_HZ > 0.0:
                for nid, shot in _sec_sim.shots.items():
                    info = _sec_info.get(nid)
                    if shot.steered and info and now - info["sent_t"] >= 1.0 / MISSILE_UPDATE_HZ:
                        shot.steered = False
                        info["sent_t"] = now
                        due.append((nid, shot.pos, shot.vel, info))
        for nid, pos, vel, info in due:
            try:
                _push_shot_update(nid, pos, vel, info)
            except Exception as e:
                log(f"  [sec] update failed for nid={nid}: {e}")
        for ev in events:
            try:
                _secondary_resolve(*ev)
            except Exception as e:
                log(f"  [sec] resolve failed for nid={ev[1].nid}: {e}")

def _ray_sphere_hit(origin, direction, center, radius, max_range):
    """True if the ray from `origin` along `direction` passes within `radius` of `center`
    within `max_range`. Cheap projection test (NOT a full per-tick projectile sim) — good
    enough to adjudicate "did this shot hit that ship" at fire time."""
    dlen = math.sqrt(sum(c * c for c in direction)) or 1.0
    d = tuple(c / dlen for c in direction)
    dx = tuple(center[i] - origin[i] for i in range(3))
    t = sum(dx[i] * d[i] for i in range(3))           # projection of center onto the ray
    if t < 0.0 or t > max_range:
        return False
    closest = tuple(origin[i] + t * d[i] for i in range(3))
    return math.dist(closest, center) <= radius

def _ray_closest_dist(origin, direction, center, max_range):
    """Closest approach distance from `center` to the ray (origin, direction), or None if the
    point is behind the origin / beyond max_range. For COMBAT_DIAG primary-miss logging."""
    dlen = math.sqrt(sum(c * c for c in direction)) or 1.0
    d = tuple(c / dlen for c in direction)
    dx = tuple(center[i] - origin[i] for i in range(3))
    t = sum(dx[i] * d[i] for i in range(3))
    if t < 0.0 or t > max_range:
        return None
    closest = tuple(origin[i] + t * d[i] for i in range(3))
    return math.dist(closest, center)

def _send_health(cl, now):
    """s58: push cl.hp to the client's OWN ship nid (cockpit dashboard damage bar) and to
    everyone else's copy of it (rship -> the HealthBar drawn under the ship). One wire for
    both: Ship UPDATE dirty 0x80 -> ship+0x3d8 (see repl_update_ship_health)."""
    if not HEALTH_SYNC:
        return
    hp = max(0.0, float(cl.hp))
    try:
        send_msg(cl.conn, repl_update_ship_health(cl.ship_nid, hp))
    except Exception as e:
        log(f"  [health] hp -> {cl.name} failed: {e}")
    _broadcast_others(cl, repl_update_ship_health(cl.rship, hp))
    cl.hp_synced = hp
    cl.hp_sync_t = now

def _health_tick(now):
    """s58 (runs from the 60Hz emitter): mirror the CLIENT's health regen so gs_stub's
    authoritative HP tracks what the HUD shows, and re-anchor the wire at HEALTH_SYNC_HZ
    while the value is moving. Client side (ship tick FUN_00531590, every flying ship):
    after shipConfig+0x94 regenDelay seconds without damage, ship+0x3d8 += dt * 0x43c
    (regenRate) clamped to 0x42c (maxHealth). We integrate the same curve here; the periodic
    push only corrects drift (the client regens smoothly on its own between pushes).
    Gated on cl.ts0 (first relayed state sample) so we never send an UPDATE for a ship a
    client has not been handed the CREATE for (an unknown nid makes the dispatcher read the
    dirty byte as an objtype -> crash)."""
    with _clients_lock:
        clients = [c for c in _clients if c.alive and c.deployed and c.ts0 is not None]
    for cl in clients:
        dt = (now - cl.hp_tick_t) if cl.hp_tick_t else 0.0
        cl.hp_tick_t = now
        if HEALTH_REGEN and 0.0 < cl.hp < cl.max_hp and 0.0 < dt < 1.0:
            rate, delay = SHIP_REGEN.get(cl.spec, (0.0, 10.0))
            rate *= cl.upgrade_mults.get(0x040, 1.0)      # s70: Shield Regenerator upgrade
            if rate > 0.0 and (now - cl.last_damage_t) > delay:
                cl.hp = min(cl.max_hp, cl.hp + rate * dt)
        if cl.hp_synced is None:
            # Fresh ship: the client ctor already set health = maxHealth (0x42c). Nothing to
            # send; just record the baseline so the first real change triggers a push.
            cl.hp_synced = cl.hp
            cl.hp_sync_t = now
            continue
        if abs(cl.hp - cl.hp_synced) < 0.5:
            continue
        if (now - cl.hp_sync_t) < 1.0 / max(HEALTH_SYNC_HZ, 0.1):
            continue
        _send_health(cl, now)

COLLISION_DAMAGE   = os.environ.get("MB_COLLISION_DAMAGE", "1") != "0"
COLLISION_WIDX     = 0xFFFFFFFF        # "no weapon" in a client damage record = a collision
COLLISION_MAX      = 100000.0          # per-message sanity cap

def _collision_damage(burst):
    """Total client-reported collision damage in an op1 burst, or None if it holds no collision
    record (then it's gunfire). Mixed bursts aren't expected; their bullets are ignored."""
    if not burst:
        return None
    hits = [bl[2] for bl in burst if bl[1] == COLLISION_WIDX]
    if not hits:
        return None
    return min(COLLISION_MAX, sum(max(0.0, d) for d in hits if d == d))

def _primary_damage(cl, burst, target_hp=None):
    """Damage of one PRIMARY hit message from `cl`. The burst's f32 dmg arrives as 1.0 (the
    client leaves it for the server), so each bullet is POOL_DMG[its weaponSpecIdx] ×
    COMBAT_PRIMARY_SCALE; a misparsed / unknown-pool burst falls back to the shooter's primary
    spec. target_hp = the hit SHIP's health: its bullets then follow the retail takeDamage bonus
    rule (PRIMARY_BONUS_DMG). Turrets and shots pass None (flat)."""
    base = sum(POOL_DMG.get(bl[1], 0.0) for bl in burst) * COMBAT_PRIMARY_SCALE if burst else 0.0
    if not (0.0 < base <= 2000.0):
        prim = SHIP_WEAPONS.get(cl.spec, {}).get("primary") if PER_SHIP_WEAPONS else None
        return (prim["dmg"] * prim["count"] * COMBAT_PRIMARY_SCALE) if prim else COMBAT_PRIMARY_DMG
    if target_hp is None or not PRIMARY_BONUS_DMG:
        return base
    return weapon_damage.burst_damage(
        [(POOL_DMG.get(bl[1], 0.0), POOL_BONUS.get(bl[1], 0.0)) for bl in burst],
        target_hp, COMBAT_PRIMARY_SCALE)

def apply_damage(victim, dmg, impact, attacker=None):
    """Server-authoritative damage (Track A). Subtract victim HP, replicate the hit to the
    victim's client (op3 = FX + damage numbers, on its own ship nid 5) and to every other
    client (op3 on the victim's REMOTE ship -> hit sparks where they see it). On death send
    op1 (explosion/killcam) to all and reset HP (instant respawn). The op3 client handler is
    FX-only (ship.cpp:0x5f8), so HP lives here only. Decoded wires: s39/s39b."""
    if not victim.alive or not victim.deployed:
        return
    if HEALTHBAR_TEST:
        # Diagnostic: blast the victim's OWN-ship +0x74 down hard via the real op3->patch path,
        # no HP change / no death, so we can see whether the dashboard bar reads +0x74 at all.
        n, d = int(HEALTHBAR_TEST_BURST[0]), float(HEALTHBAR_TEST_BURST[1])
        for _ in range(n):
            try:
                send_msg(victim.conn, repl_damage(victim.ship_nid, d, impact,
                                                  weapon_idx=COMBAT_WEAPON_FX_IDX))
            except Exception as e:
                log(f"  [hbtest] op3 burst -> {victim.name} failed: {e}")
                break
        log(f"  [hbtest] {victim.name} hit -> sent {n}x op3 dmg={d:.0f} to own ship "
            f"(no HP change; watch the dashboard bar). server hp stays {victim.hp:.0f}")
        return
    victim.hp -= dmg
    victim.last_damage_t = time.monotonic()
    if attacker is not None and attacker is not victim:
        _kill_log_record(victim, attacker)       # s63: kill / assist credit
    dead = victim.hp <= 0.0
    is_self = attacker is victim
    if COMBAT_ATTRIBUTION and attacker is not None:
        inst_victim = victim.player_nid if is_self else attacker.rplayer
        inst_others = attacker.rplayer
    else:
        inst_victim = inst_others = -1
    try:
        send_msg(victim.conn, repl_damage(victim.ship_nid, dmg, impact,
                                          instigator_nid=inst_victim,
                                          weapon_idx=COMBAT_WEAPON_FX_IDX))
    except Exception as e:
        log(f"  [combat] op3 -> victim failed: {e}")
    _broadcast_others(victim, repl_damage(victim.rship, dmg, impact,
                                          instigator_nid=inst_others,
                                          weapon_idx=COMBAT_WEAPON_FX_IDX))
    # s58: push the new HP right behind the FX so the dashboard bar + the enemy HealthBar
    # move on this very hit (op3 itself never touches health on the client).
    _send_health(victim, time.monotonic())
    log(f"  [combat] {'SELF-' if is_self else ''}hit {victim.name} -{dmg:.0f} "
        f"-> hp={victim.hp:.0f}/{victim.max_hp:.0f}{' DEAD' if dead else ''}")
    if dead:
        _credit_death(victim)                    # s63: before the flag drops / HP resets
        try:
            send_msg(victim.conn, repl_death(victim.ship_nid))
        except Exception as e:
            log(f"  [combat] op1 -> victim failed: {e}")
        _broadcast_others(victim, repl_death(victim.rship))
        log(f"  [combat] {victim.name} DESTROYED"
            + (f" by {attacker.name}" if attacker and not is_self else ""))
        if DEATH_CLOSE_HANGAR:
            try:
                # Player op3 = close-hangar -> lost-ship/killcam UI + respawn timer (FUN_00478160).
                # Takes the ship away from the dead player (op1 only plays the explosion VFX).
                send_msg(victim.conn, repl_submsg(victim.player_nid, bytes([0x03])))
                log(f"  [combat] {victim.name} -> op3 close-hangar (lose ship -> respawn)")
            except Exception as e:
                log(f"  [combat] op3 -> victim failed: {e}")
        victim.deployed = False           # dead: stop adjudicating hits until they re-deploy
        if DESTROY_CORPSE or DESTROY_OWN_SHIP:
            def _cleanup(v):
                # s42: remove the dead ship objects AFTER the explosion FX played.
                if DESTROY_CORPSE:
                    _broadcast_others(v, repl_destroy(v.rship))
                    log(f"  [combat] destroy corpse rnid={v.rship} on others")
                if DESTROY_OWN_SHIP:
                    try:
                        send_msg(v.conn, repl_destroy(v.ship_nid))
                        log(f"  [combat] destroy own ship nid={v.ship_nid} ({v.name})")
                    except Exception as e:
                        log(f"  [combat] destroy own ship -> {v.name} failed: {e}")
            threading.Timer(DESTROY_DELAY, _cleanup, args=(victim,)).start()
        if COMBAT_RESPAWN_HP:
            victim.hp = victim.max_hp     # HP reset for the respawn (re-deploy also resets it)
            victim.hp_synced = None       # s58: the respawned ship is created at full health
        if DEATH_RESPAWN:
            def _respawn(v, gen=victim.life_gen):
                try:
                    if gen != v.life_gen:
                        return                    # s64: the rematch reopens ship select itself
                    # s42c: op0 alone leaves the dead player in spectator (hardware-
                    # verified). Replay the match-start pair: op0 (team-assign) THEN
                    # op1 (localPlayerSelectShip -> createHangar) = ship-SELECT UI.
                    send_msg(v.conn, repl_submsg(v.player_nid, bytes([0x00])))
                    time.sleep(0.3)
                    send_msg(v.conn, repl_submsg(v.player_nid, bytes([0x01])))
                    log(f"  [combat] {v.name} -> op0+op1 respawn (ship-select)")
                except Exception as e:
                    log(f"  [combat] respawn -> {v.name} failed: {e}")
            threading.Timer(RESPAWN_DELAY, _respawn, args=(victim,)).start()

def _combat_hit_enemies(shooter, rays, dmg):
    """Server-side hit adjudication: `rays` = list of (origin, direction). Apply `dmg` ONCE to
    each ENEMY ship (opposite team) hit by ANY ray. Returns the list of victims hit. Used by
    primary (per-bullet directions); the secondary torpedo uses _combat_nearest_hit so it can
    tell an armed detonation from an unarmed phase-collision (see the secondary block)."""
    with _clients_lock:
        enemies = [c for c in _clients
                   if c is not shooter and c.alive and c.deployed
                   and c.last_pos is not None and c.carrier_idx != shooter.carrier_idx]
    victims = []
    for tgt in enemies:
        for (origin, direction) in rays:
            if _ray_sphere_hit(origin, direction, tgt.last_pos,
                               COMBAT_HIT_RADIUS, COMBAT_MAX_RANGE):
                apply_damage(tgt, dmg, tgt.last_pos, attacker=shooter)
                victims.append(tgt)
                break
    return victims

def _combat_nearest_hit(shooter, origin, direction):
    """Nearest ENEMY ship the ray (origin, direction) collides with, as
    (target, along_ray_distance), or (None, None). Arming-agnostic — the caller compares the
    distance against the arming range to tell an armed detonation (damage + nuke FX) from an
    unarmed phase-collision (despawn at the hit, no damage). Used to time the torpedo despawn."""
    with _clients_lock:
        enemies = [c for c in _clients
                   if c is not shooter and c.alive and c.deployed
                   and c.last_pos is not None and c.carrier_idx != shooter.carrier_idx]
    dlen = math.sqrt(sum(c * c for c in direction)) or 1.0
    d = tuple(c / dlen for c in direction)
    best_tgt, best_t = None, None
    for tgt in enemies:
        dx = tuple(tgt.last_pos[i] - origin[i] for i in range(3))
        t = sum(dx[i] * d[i] for i in range(3))          # along-ray distance to closest approach
        if t < 0.0 or t > COMBAT_MAX_RANGE:
            continue
        closest = tuple(origin[i] + t * d[i] for i in range(3))
        if math.dist(closest, tgt.last_pos) <= COMBAT_HIT_RADIUS and (best_t is None or t < best_t):
            best_tgt, best_t = tgt, t
    return best_tgt, best_t

def _nlerp(q0, q1, a):
    """Normalized linear quaternion interp. nlerp (not slerp) is cheap, can't produce a
    garbage/non-unit quat, and is visually ~identical to slerp for the small angles between
    14Hz samples. Flips q1 to the near hemisphere so it takes the short path."""
    if sum(q0[i] * q1[i] for i in range(4)) < 0.0:
        q1 = tuple(-c for c in q1)
    q = tuple(q0[i] + a * (q1[i] - q0[i]) for i in range(4))
    n = math.sqrt(sum(c * c for c in q))
    return tuple(c / n for c in q) if n > 1e-6 else q1

def _sample_at(samples, t):
    """Interpolate (pos, quat) at time t from ascending [(recv_t,pos,quat)]. Clamps to the
    ends (hold) when t is outside the buffered window — i.e. never extrapolates."""
    if t <= samples[0][0]:
        return samples[0][1], samples[0][2]
    if t >= samples[-1][0]:
        return samples[-1][1], samples[-1][2]
    for i in range(len(samples) - 1):
        t0, p0, q0 = samples[i]
        t1, p1, q1 = samples[i + 1]
        if t0 <= t < t1:
            a = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
            pos = tuple(p0[k] + a * (p1[k] - p0[k]) for k in range(3))
            return pos, _nlerp(q0, q1, a)
    return samples[-1][1], samples[-1][2]

def _ship_pos(c):
    """Hull world position (vecC) for proximity/flag-follow — NOT last_pos (=off74 aim
    point, which diverges hundreds of units from the hull)."""
    return c.last_render_pos or c.last_pos

# ── s63: in-match stats — kill credit, per-player counters, Tab scoreboard (both modes) ─────
# Counters live on ClientState.stats under mbdata.SCORING_EVENTS names (+ "deaths"), so the live
# Tab score and the end-of-match Cred (_record_match) come from the same numbers and the same
# per-mode scoring spec. Kill credit: match_stats.DamageLog (last enemy player to damage a ship
# within 30 s of its death = kill, the one before = assist).
SCOREBOARD_TOAST = os.environ.get("MB_SCOREBOARD_TOAST", "0") != "0"   # s52 GUI test: MCO op1 is the
                                # centre-screen toast feed, NOT the Tab table -> off by default
BOUNTIES = os.environ.get("MB_BOUNTIES", "1") != "0"   # high-value-target bounty: a player who
                                # scored 500 / 800 / 1500 in one life carries 250 / 500 / 1000 Cred
                                # (scoring spec highValueTargetList) for whoever kills them. s74:
                                # replicated like retail (HUD marker + event lines).
_kill_log = match_stats.DamageLog()
_kill_log_lock = threading.Lock()

def _stat(c, name, n=1):
    if c is not None:
        c.stats[name] = c.stats.get(name, 0) + n

def _kill_log_record(victim, attacker):
    if attacker.carrier_idx == victim.carrier_idx:
        return                                   # no credit for friendly damage
    with _kill_log_lock:
        _kill_log.hit(victim, attacker, time.monotonic())

# 2026-12-01: KILL FEED. Retail Ship death (server-only FUN_00534320, ship.cpp:0x599) toasts one
# line per death after Player::onKill, each wording a coin flip (rand() & 1):
#   killer + assist: LOC0108 obliterated / LOC0109 erased "... assisted by %2%"
#   killer only:     LOC0110 obliterated / LOC0111 erased
#   no killer:       LOC0112 "has augered in" / LOC0113 "has left behind a hole in space"
KILL_FEED = os.environ.get("MB_KILL_FEED", "1") != "0"
_KILL_LINES = {
    "assist": ("!LOC0108:%0% has obliterated %1% assisted by %2%!\n",
               "!LOC0109:%0% has erased %1% assisted by %2%!\n"),
    "kill":   ("!LOC0110:%0% has obliterated %1%!\n", "!LOC0111:%0% has erased %1%!\n"),
    "none":   ("!LOC0112:%0% has augered in!\n", "!LOC0113:%0% has left behind a hole in space!\n"),
}

def _kill_feed(victim, killer, assist):
    if not KILL_FEED:
        return
    if killer is None:
        _toast(random.choice(_KILL_LINES["none"]), victim.name)
    elif assist is None:
        _toast(random.choice(_KILL_LINES["kill"]), killer.name, victim.name)
    else:
        _toast(random.choice(_KILL_LINES["assist"]), killer.name, victim.name, assist.name)

def _credit_death(victim):
    """Death + kill/assist (+ flag-carrier kill) counters for `victim` dying now."""
    with _kill_log_lock:
        killer, assist = _kill_log.credit(victim, time.monotonic())
    if victim.is_dummy and not DUMMY_CREDIT:
        return                                   # s66: practice kills don't touch stats / Cred
    _stat(victim, "deaths")
    _stat(killer, "kills")
    _stat(assist, "assists")
    if killer is not None and BOUNTIES and victim.bounty > 0:
        # retail Player::onKill FUN_00478600: the killer collects the bounty on the victim's head
        _stat(killer, mbdata.BOUNTY_COUNTER, victim.bounty)
        log(f"  [stats] bounty: {killer.name} +{victim.bounty} for {victim.name}")
        _toast("!LOC0228:%0% has collected %1%'s %2%CR bounty!\n",
               killer.name, victim.name, victim.bounty)
        _send_player_update(killer, lambda nid: repl_player_bounty_collected(
            nid, killer.stats.get(mbdata.BOUNTY_COUNTER, 0)))
    _kill_feed(victim, killer, assist)           # after onKill's bounty line, as retail
    victim.life_score0 = _event_score(victim)    # the next life starts counting here
    if killer is not None and any(fr.state == "carried" and fr.carrier is victim
                                  for fr in _flags_rt.values()):
        _stat(killer, "flag_kills")
    log(f"  [stats] {victim.name} died: kill={killer.name if killer else '-'} "
        f"assist={assist.name if assist else '-'}")
    _broadcast_scoreboard()
    if killer is not None and GAME_MODE == MODE_SEARCH_AND_DESTROY and not _match_over:
        kills = _team_scores()                   # s69: retail S&D ends early at the kill limit
        if match_stats.kill_limit_reached(kills, SAD_KILL_LIMIT):
            log(f"  [sad] kill limit {SAD_KILL_LIMIT} reached: {kills[0]}-{kills[1]}")
            _declare_winner(match_stats.leader(kills))

def _live_score(c):
    """Score so far from the mode's scoring spec (no play/win bonus until the match ends)."""
    return mbdata.match_score(SCORING_SPEC, c.stats, won=False, played=False)

def _event_score(c):
    """The client's own Score (FUN_0047b220): the event counters only, no collected bounties."""
    return _live_score(c) - int(c.stats.get(mbdata.BOUNTY_COUNTER, 0))

def _toast(fmt, *args):
    """A retail event line on every client's HUD (repl_mco_toast)."""
    with _clients_lock:
        to = [c.name for c in _clients if c.alive and c.synced and not c.is_dummy]
    log(f"  [toast] {fmt.split(':', 1)[-1].strip()!r} {list(args)} -> {to}")
    _broadcast_all(repl_mco_toast(fmt, *args))

def _send_player_update(c, build):
    """A Player UPDATE about c: build(nid) to c itself (its own player nid) and to everyone else
    (c's remote player nid)."""
    try:
        if c.alive and c.synced:
            send_msg(c.conn, build(c.player_nid))
    except Exception as e:
        log(f"  [stats] player update -> {c.name} failed: {e}")
    _broadcast_others(c, build(c.rplayer))

def _update_bounty(c):
    """Retail Player::updateBounty FUN_0047c620, run after every scoring event: the bounty on a
    player's head is the highValueTargetList tier (FUN_0052ac80 = match_stats.bounty) for the
    score made in the current life. Replicated (dirty 0x80 -> the HUD marker) and announced."""
    new = match_stats.bounty(SCORING_SPEC, _event_score(c) - c.life_score0) if BOUNTIES else 0
    old, c.bounty = c.bounty, new
    if new == old == 0:
        return
    _send_player_update(c, lambda nid: repl_player_bounty(nid, new))   # also re-sent unchanged,
    if new > 0 and new != old:                                         # for players who joined since
        _toast("!LOC0188:A %1%CR bounty has been placed on %0%!\n" if old < 1 else
               "!LOC0189:%0%'s bounty has been raised to %1%CR!\n", c.name, new)

def _scoreboard_msg():
    """Build the Tab/stat scoreboard: header = team standings (CTF captures, S&D kills, CA carrier
    health),
    one row per connected player with live score and K/D/A plus mode columns."""
    ctf = GAME_MODE == MODE_CAPTURE_THE_FLAG
    with _clients_lock:
        players = [(c.name, c.carrier_idx, dict(c.stats), _live_score(c))
                   for c in _clients if c.alive]
    if ctf:
        header = f"GOVERNMENT {_ctf_score[0]}    -    PIRATES {_ctf_score[1]}"
    elif GAME_MODE == MODE_SEARCH_AND_DESTROY:
        kills = match_stats.team_kills((team, st) for _, team, st, _ in players)
        header = f"GOVERNMENT {kills[0]} kills    -    PIRATES {kills[1]} kills"
    else:
        with _carrier_lock:
            hp = {CARRIERS[nid]["team"]: _carrier_hp.get(nid, 0.0) for nid in CARRIERS}
        pct = lambda team: max(0.0, hp.get(team, 0.0)) / CARRIER_MAX_HP * 100.0
        header = (f"GOVERNMENT carrier {pct(0):.0f}%    -    "
                  f"PIRATES carrier {pct(1):.0f}%")
    rows = match_stats.scoreboard_rows(players, ctf)
    return repl_mco_scoreboard(rows or ["(waiting for players)"], header)

def _send_player_stats(c):
    """c's counters as its Player stats block: to c itself (its own player nid) and to everyone
    else (c's remote player nid)."""
    values = match_stats.stats_block(c.stats)
    try:
        if c.alive and c.synced:
            send_msg(c.conn, repl_player_stats(c.player_nid, values))
    except Exception as e:
        log(f"  [stats] stats -> {c.name} failed: {e}")
    _broadcast_others(c, repl_player_stats(c.rplayer, values))

def _broadcast_scoreboard():
    """Refresh the Tab table: every player's stats block to every synced client (+ the MCO op1
    text toast when SCOREBOARD_TOAST)."""
    with _clients_lock:
        players = [c for c in _clients if c.alive]
    for c in players:
        _send_player_stats(c)
        _update_bounty(c)
    if SCOREBOARD_TOAST:
        _broadcast_all(_scoreboard_msg())

# ── s65: PLAYER CHAT ─────────────────────────────────────────────────────────────────────
# Client -> server: Player message type 2 or 3 = [2][player][2|3][varint len][text]
# (Player::serverProcessMessage 0x479e90 -> chat relay FUN_0047a3c0: 0.5 s per-player rate limit,
# a team-only flag that differs between the two types, logs "chat from <name>").
# Server -> every recipient: SMT_Chat = Player message type 4 carrying the text (FUN_00477fc0
# asserts chatType == SMT_Chat). The client shows it in the lobby chat panel during Lobby(2),
# otherwise as a HUD line (Player HandleMessage 0x47a760 case 4). The retail relay forwards the
# raw text, so gs_stub prefixes the sender's name. Lines starting with "!" go to _chat_command.
CHAT_RELAY       = os.environ.get("MB_CHAT", "1") != "0"
CHAT_TEAM_TYPE   = int(os.environ.get("MB_CHAT_TEAM_TYPE", "2"))   # which of 2/3 is team-only —
                                # ASSUMED 2 from the relay's argument layout; swap if team chat
                                # reaches the enemy
# 2026-11-29 GUI test: type 2 = CMT_TeamChat (relay arg team=1), type 3 = CMT_LobbyChat — the client
# has NO all-chat in a match, so retail players never talk across teams. For a LAN group that just
# looks broken, so in-match chat goes to everyone unless MB_CHAT_TEAM_ONLY=1 (retail).
CHAT_TEAM_ONLY   = os.environ.get("MB_CHAT_TEAM_ONLY", "0") != "0"
CHAT_RATE_SECS   = 0.5          # retail per-player minimum interval (0x8f4c90)
CHAT_NAME_PREFIX = os.environ.get("MB_CHAT_NAME_PREFIX", "1") != "0"
CHAT_MAX_LEN     = 200

def parse_player_chat(data, player_nid):
    """(chat_type, text) from a client Player chat message [2][player][2|3][varint len][text],
    else None."""
    try:
        kind, off = _read_vle(data, 0)
        nid, off = _read_vle(data, off)
        if kind != 2 or nid != player_nid or off >= len(data) or data[off] not in (0x02, 0x03):
            return None
        chat_type = data[off]
        n, off = _read_vle(data, off + 1)
        if n > 4096 or off + n > len(data):
            return None
        return chat_type, data[off:off + n].decode("utf-8", "replace")
    except Exception:
        return None

def repl_player_chat(player_nid, text):
    """SMT_Chat (Player message type 4) to the client that owns `player_nid` locally."""
    b = text.encode("utf-8", "replace")
    return repl_submsg(player_nid, bytes([0x04]) + vle(len(b)) + b)

def _chat_line_for(c, text):
    """Every line newline-terminated, like retail: the client sends its own chat text ending in
    "\n" and the retail relay passed it through raw. Both the lobby panel (0x47a760 case 4 ->
    FUN_00451dd0 -> FUN_004679d0 -> FUN_0057a530, s72) and the in-flight HUD (FUN_00421200 ->
    FUN_0057a530) append to one text buffer, so without it the next message runs on
    (2026-12-01 GUI: in-flight lines joined + mis-wrapped; s72 had only fixed the lobby)."""
    return text + "\n"

def _chat_command(cl, text):
    """Hook for "!" chat commands (map / mode voting). True = handled, don't relay."""
    return False

def _relay_chat(cl, text, team_only, now=None):
    """Retail chat relay: rate limit, then SMT_Chat to every player (same team only for team chat)."""
    now = time.monotonic() if now is None else now
    text = " ".join(text.split())[:CHAT_MAX_LEN]
    if not text:
        return 0
    if now - cl.chat_t < CHAT_RATE_SECS:
        log(f"  [chat] {cl.name} rate-limited")
        return 0
    cl.chat_t = now
    if text.startswith("!") and _chat_command(cl, text):
        return 0
    # The client already formats its team chat as "[color:<team>]Name[color:white] says: text";
    # only add the name when it isn't there.
    named = " says: " in text and cl.name in text.split(" says: ", 1)[0]
    line = f"{cl.name}: {text}" if CHAT_NAME_PREFIX and not named else text
    team_only = team_only and CHAT_TEAM_ONLY
    with _clients_lock:
        recipients = [c for c in _clients if c.alive and c.synced and not c.is_dummy
                      and (not team_only or c.carrier_idx == cl.carrier_idx)]
    for c in recipients:
        try:
            send_msg(c.conn, repl_player_chat(c.player_nid, _chat_line_for(c, line)))
        except Exception as e:
            log(f"  [chat] -> {c.name} failed: {e}")
    log(f"  [chat] {'team ' if team_only else ''}from {cl.name}: {text!r} -> {len(recipients)}")
    return len(recipients)

# ── s68: LOBBY VETO — "next match / next level" voting in the lobby (lobby_vote.py) ──────────────
# The retail lobby shows the next game mode and level with a Veto button each. gs_stub now runs a
# shared, retail-shaped lobby: players veto (Player message type 1 [kind]); a veto count reaching
# lobby_vote.needed() rerolls that choice; the match starts when MORE than 59% of the humans in the
# lobby pressed Ready or the lobby timer runs out. Only then is the world switched to the voted
# mode (CTF flags created/destroyed, scoring, carrier damage) and level (skybox + asteroid layout),
# and everyone goes to ship select. A player joining a match already running still lands in the
# lobby and joins on Ready (vetoes are ignored until the next lobby). After a rematch the next
# lobby rolls a fresh mode + level like retail (MB_ROTATE=0 keeps them unless vetoed).
LOBBY_VOTE   = os.environ.get("MB_LOBBY_VOTE", "1") != "0"
LOBBY_SECS   = float(os.environ.get("MB_LOBBY_SECS", str(lobby_vote.LOBBY_SECS)))
VOTE_MODES   = tuple(int(m) for m in os.environ.get("MB_VOTE_MODES", "0,1,2").split(",") if m.strip())
                                # modes a veto can pick (0 CA, 1 Search and Destroy, 2 CTF)
ROTATE_ON_REMATCH = os.environ.get("MB_ROTATE", "1") != "0"
LEVEL_SWAP   = os.environ.get("MB_LEVEL_SWAP", "1") != "0"   # rebuild skybox + rocks for the new level
SKYBOX_SWAP  = os.environ.get("MB_SKYBOX_SWAP", "1") != "0"  # re-create the Skybox (destroy+create)
SKYBOX_GAP   = float(os.environ.get("MB_SKYBOX_GAP", "1.0"))  # s69: seconds from destroy to create
NID_SKYBOX_BASE = 900          # s69: a rebuilt level's Skybox gets a fresh net_id 900, 901, ... 999
_sky_nid = NID_SKYBOX          # net_id of the Skybox every synced client has (guarded by _world_lock)
_rock_base = NID_ROCK_BASE     # s72: first rock nid of the built level's band (guarded by _world_lock)
PHASE_LOBBY, PHASE_MATCH, PHASE_POST = 2, 3, 4
SPECS_ROOT = os.path.dirname(SPECS_DIR.rstrip("/"))
_RETAIL_LEVELS = (             # levels.json order — used only if the specs can't be read
    {"key": "broken-moon", "name": "Broken Moon", "skybox": "starcube3", "texture": ""},
    {"key": "rock-field",  "name": "Rock Field",  "skybox": "starcube4", "texture": ""},
    {"key": "broadsides",  "name": "Broadsides",  "skybox": "starcube2", "texture": ""},
)

def _load_levels():
    try:
        levels = lobby_vote.load_levels(SPECS_ROOT)
        if levels:
            return levels
    except Exception as e:
        log(f"  [lobby] level specs unavailable ({e}); using the retail list")
    return [dict(lv) for lv in _RETAIL_LEVELS]

LEVELS = _load_levels()
INITIAL_LEVEL = lobby_vote.level_index(LEVELS, os.environ.get("MB_LEVEL", "rock-field"))
# Per-level asteroid field for the generator below. rock-field = the pre-s68 layout (unchanged);
# broken-moon / broadsides are PROVISIONAL shapes (a tighter, taller cluster with more moons / a
# long flat lane) until their retail recipes (FUN_0045ce80 / FUN_0045fb20) are decoded.
RETAIL_LEVELS = os.environ.get("MB_RETAIL_LEVELS", "1") != "0"   # s74: the shipped rock recipes
                                # (level_layout.RETAIL_RECIPES); 0 = the layouts below
LEVEL_ROCKS = {
    "rock-field":  {"seed": ASTEROID_SEED, "count": ASTEROID_COUNT, "extent": ASTEROID_EXTENT,
                    "moons": MOON_COUNT, "moon_distance": MOON_DISTANCE},
    "broken-moon": {"seed": 2201, "count": 140, "extent": (4500.0, 4500.0, 1800.0),
                    "moons": 4, "moon_distance": 3800.0},
    "broadsides":  {"seed": 3301, "count": 220, "extent": (7000.0, 2600.0, 450.0),
                    "moons": 1, "moon_distance": 7500.0},
}

_lobby_lock = threading.RLock()      # phase, deadline, _vote (take before _clients_lock, never after)
_world_lock = threading.Lock()       # _built + the broadcasts that change it
_phase = PHASE_LOBBY
_lobby_deadline = None               # monotonic; set when the first human reaches the lobby
_lobby_sent = None                   # last (counts, mode, level) pushed to the lobby
_vote = lobby_vote.LobbyVote(VOTE_MODES or (GAME_MODE,), len(LEVELS), GAME_MODE, INITIAL_LEVEL)
_built = (GAME_MODE, INITIAL_LEVEL)  # the mode + level the clients' world objects are built for

def _mode_name(mode):
    return lobby_vote.MODE_NAMES.get(mode, f"mode {mode}")

def _level_name(idx):
    return LEVELS[idx]["name"] if 0 <= idx < len(LEVELS) else f"level {idx}"

def _rock_layout(level_idx, base=NID_ROCK_BASE, cw=None):
    """[(nid, create msg)] for a level's asteroid field (level_layout.py): a wide asteroid slab plus a
    few large moons, every rock kept off both carrier hulls and launch corridors. Deterministic per
    level, so every client and every reconnect agree; `base` = the nid band the world uses (s72: a
    level swap moves to the other band so no nid is destroyed and re-created in one burst)."""
    if not ASTEROID_FIELD:
        return []
    key = LEVELS[level_idx]["key"] if 0 <= level_idx < len(LEVELS) else ""
    gov, pir = (cw or _cw).frames                  # the carrier world these rocks keep clear of
    carriers = [gov] + ([pir] if PIRATE_CARRIER else [])
    # with MB_RETAIL_CARRIERS the carriers follow the level (CarrierWorld), so the rocks are
    # always retail's own coordinates (the moon between the carriers, not cleared away)
    native = RETAIL_CARRIERS
    rocks = (level_layout.retail_rock_layout(key, carriers, base, native=native)
             if RETAIL_LEVELS else None)
    if rocks is not None:
        return [(nid, repl_create_rock(nid, spec_sel=sel, pos=pos, quat=quat, scale=spin))
                for nid, sel, pos, quat, spin in rocks]
    params = dict(LEVEL_ROCKS.get(key, LEVEL_ROCKS["rock-field"]),
                  spin_max=ASTEROID_SPIN_MAX, moon_spin_max=MOON_SPIN_MAX)
    return [(nid, repl_create_rock(nid, spec_sel=sel, pos=pos, quat=quat, scale=spin))
            for nid, sel, pos, quat, spin in level_layout.rock_layout(params, carriers, base)]

def _next_sky_nid(nid):
    """A fresh Skybox net_id for a rebuilt level: 900, 901, ... 999, then 900 again."""
    if nid == NID_SKYBOX:
        return NID_SKYBOX_BASE
    return NID_SKYBOX_BASE + (nid - NID_SKYBOX_BASE + 1) % 100

def _world_diff_msgs(old, new, old_sky=NID_SKYBOX, new_sky=NID_SKYBOX,
                     old_rocks=NID_ROCK_BASE, new_rocks=NID_ROCK_BASE, old_cw=None, new_cw=None):
    """(destroys, creates) that turn a world built for (mode, level) `old` into `new`; send them with
    _send_world_diff (creates SKYBOX_GAP s after the destroys).
    s69: re-creating Skybox nid 2 right after destroying it left clients with a black sky (GUI test:
    only the client that went through the swap). Retail never did that: each match builds a new level
    object whose Skybox gets a fresh net_id (FUN_0045ccf0 -> FUN_0055b140 with id -1), and the old
    level (and its Skybox) died at lobby start, a whole lobby earlier.
    s72: the rocks had the same problem — a Rock Field -> Broken Moon swap destroyed nids 200.. and
    re-created 200.. at once, and the new level had no asteroids (a fresh join showed them). The new
    level's rocks now use the other nid band (level_layout.other_band) and arrive after the gap too.
    2026-12-01: a new CarrierWorld (old_cw -> new_cw, MB_RETAIL_CARRIERS level change) also
    destroys the old carriers / turrets / flags and creates the new ones, in their other band."""
    (old_mode, old_level), (new_mode, new_level) = old, new
    old_cw, new_cw = old_cw or _cw, new_cw or _cw
    swap_cw = new_cw is not old_cw
    old_flags = old_mode == MODE_CAPTURE_THE_FLAG
    new_flags = new_mode == MODE_CAPTURE_THE_FLAG
    swap_sky = new_sky != old_sky
    destroys = [repl_destroy(old_sky)] if swap_sky else []
    creates = []
    if swap_cw:
        destroys += old_cw.destroy_msgs()
        creates += new_cw.create_msgs()
    if old_flags and (swap_cw or not new_flags):
        destroys += old_cw.flag_destroy_msgs()
    if new_level != old_level or new_rocks != old_rocks or swap_cw:
        destroys += [repl_destroy(nid) for nid, _ in _rock_layout(old_level, old_rocks, old_cw)]
        creates += [m for _, m in _rock_layout(new_level, new_rocks, new_cw)]
    if new_flags and (swap_cw or not old_flags):
        creates += new_cw.flag_create_msgs()
    if swap_sky:
        creates.append(repl_create_skybox(new_sky, LEVELS[new_level]["skybox"] or "starcube3"))
    return destroys, creates

def _send_world_diff(send, destroys, creates):
    """Send a world diff: the destroys, then — SKYBOX_GAP s later when anything was destroyed — the
    creates, so no replacement lands in the same burst as the removal of what it replaces."""
    for m in destroys:
        send(m)
    if destroys and creates:
        time.sleep(SKYBOX_GAP)
    for m in creates:
        send(m)

def _apply_vote_to_world(mode, level):
    """Match start: switch the shared world to the voted mode + level on every client."""
    global _built, _sky_nid, _rock_base, GAME_MODE, SPAWN_FLAGS, SCORING_SPEC
    with _world_lock:
        old, old_sky, old_rocks, old_cw = _built, _sky_nid, _rock_base, _cw
        new = (mode, level if LEVEL_SWAP else old[1])
        if new == old:
            return
        if mode != GAME_MODE:
            GAME_MODE = mode
            SPAWN_FLAGS = mode == MODE_CAPTURE_THE_FLAG
            SCORING_SPEC = _load_scoring_spec()
            _reset_flags()
        new_sky = _next_sky_nid(old_sky) if SKYBOX_SWAP and new[1] != old[1] else old_sky
        new_rocks = level_layout.other_band(old_rocks) if new[1] != old[1] else old_rocks
        # MB_RETAIL_CARRIERS: the carriers follow the level (a fresh CarrierWorld, other nid band)
        new_cw = (_make_carrier_world(new[1], 1 - old_cw.band)
                  if RETAIL_CARRIERS and new[1] != old[1] else old_cw)
        destroys, creates = _world_diff_msgs(old, new, old_sky, new_sky, old_rocks, new_rocks,
                                             old_cw, new_cw)
        _built, _sky_nid, _rock_base = new, new_sky, new_rocks
        if new_cw is not old_cw:
            _install_carrier_world(new_cw)
        # still under _world_lock: a joiner's catch-up waits until the creates went out
        _send_world_diff(_broadcast_all, destroys, creates)
    sky = f", skybox nid {old_sky} -> {new_sky}" if new_sky != old_sky else ""
    rocks = f", rock nids {old_rocks}.. -> {new_rocks}.." if new_rocks != old_rocks else ""
    if _cw is not old_cw:
        rocks += f", carriers {old_cw.carrier_nids} -> {_cw.carrier_nids}"
    log(f"  [lobby] world: {_mode_name(old[0])} on {_level_name(old[1])} -> "
        f"{_mode_name(new[0])} on {_level_name(new[1])} ({len(destroys)} destroys, "
        f"{len(creates)} creates{sky}{rocks})")

def _mco_state(state, winner=-1, timer=300.0):
    """MCO world-state carrying the lobby's next mode + level and their veto counts."""
    with _lobby_lock:
        mode, level = _vote.mode, _vote.wire_level()
        mode_vetoes, level_vetoes = _vote.counts()
    return repl_mco_state(NID_MCO, state=state, map_idx=level, game_mode=mode, winner=winner,
                          mode_vetoes=mode_vetoes, level_vetoes=level_vetoes, timer=timer)

def _lobby_humans():
    """Real players currently in the lobby screen (call without _clients_lock held)."""
    with _clients_lock:
        return [c for c in _clients
                if c.alive and c.synced and not c.is_dummy and not c.in_match]

def _send_safe(c, msg, what):
    try:
        send_msg(c.conn, msg)
    except Exception as e:
        log(f"  [lobby] {what} -> {c.name} failed: {e}")

def _chat_notice(players, text):
    for c in players:
        _send_safe(c, repl_player_chat(c.player_nid, _chat_line_for(c, text)), "notice")

def _lobby_timer():
    with _lobby_lock:
        if _phase != PHASE_LOBBY or _lobby_deadline is None:
            return LOBBY_SECS
        return max(0.0, _lobby_deadline - time.monotonic())

def _lobby_join_timer():
    """Countdown for a joiner's Lobby(2) state; the first human to arrive starts the lobby timer."""
    global _lobby_deadline
    with _lobby_lock:
        if _phase != PHASE_LOBBY:
            return 300.0                          # a match is running: Ready joins it
        now = time.monotonic()
        if _lobby_deadline is None:
            _lobby_deadline = now + LOBBY_SECS
        return lobby_vote.wire_timer(_lobby_deadline - now)   # s72: countdown the panel can show

def _broadcast_lobby_state():
    msg = _mco_state(2, -1, lobby_vote.wire_timer(_lobby_timer()))
    for c in _lobby_humans():
        _send_safe(c, msg, "Lobby(2)")

def _announce_vote_changes(changes):
    if not changes:
        return
    lines = []
    for kind, old, new in changes:
        if kind == lobby_vote.VETO_MODE:
            lines.append(f"Veto passed: the next match is now {_mode_name(new)}"
                         if new != old else f"Veto passed, but {_mode_name(new)} is the only mode here")
        else:
            lines.append(f"Veto passed: the next level is now {_level_name(new)}"
                         if new != old else f"Veto passed, but {_level_name(new)} is the only level")
    players = _lobby_humans()
    for line in lines:
        log(f"  [vote] {line}")
        _chat_notice(players, line)

def _enter_match(players):
    """Lobby -> ship select for `players`: Match(3), op0 team-assign, op1 select-ship (the pair that
    brings up the hangar — the pre-s68 READY path and the rematch used the same sequence)."""
    players = [c for c in players if c.alive]
    if not players:
        return
    time.sleep(0.2)
    state = _mco_state(3, -1, _match_timer())
    for c in players:
        _send_safe(c, state, "Match(3)")
    # Re-fire op0 AFTER entering Match so localPlayerTeamAssigned runs in the hangar context, then op1
    # = HumanUI::localPlayerSelectShip -> createHangar (the ship-select UI). The player's pick sends
    # [2][1][0] -> the spawn handler in handle().
    time.sleep(0.5)
    for c in players:
        _send_safe(c, repl_submsg(c.player_nid, bytes([0x00])), "op0 team-assign")
    if OP1_SELECT_SHIP:
        time.sleep(0.3)
        for c in players:
            _send_safe(c, repl_submsg(c.player_nid, bytes([0x01])), "op1 select-ship")
    if OP2_AFTER_MATCH:
        time.sleep(0.8)
        for c in players:
            _send_safe(c, repl_submsg(c.player_nid, player_deploy_ship(
                spec_idx=0, owner_nid=c.player_nid, carrier_idx=c.carrier_idx)), "op2 deploy")
    if SHIP_SPAWN:
        time.sleep(0.8)
        for c in players:
            _send_safe(c, repl_create_ship(c.ship_nid, spec_name=c.spec, owner_nid=c.player_nid,
                                           ship_state=SHIP_STATE, cfg=_ship_cfg(c)), "ship spawn")
    log(f"  [lobby] -> Match(3) + ship select for {', '.join(c.name for c in players)}")
    _broadcast_scoreboard()

def _lobby_check(now=None):
    """One lobby tick (FUN_004939b0/FUN_00493760): drop leavers' vetoes, push changed counts,
    start the match on the ready share or the timer."""
    global _phase, _lobby_deadline, _lobby_sent, _match_start_t
    now = time.monotonic() if now is None else now
    start, push, changes = None, False, []
    with _lobby_lock:
        if _phase != PHASE_LOBBY:
            return
        humans = _lobby_humans()
        if not humans:
            _lobby_deadline = None
            return
        if _lobby_deadline is None:
            _lobby_deadline = now + LOBBY_SECS
        changes = _vote.tally(set(humans)) if LOBBY_VOTE else []
        ready = sum(1 for c in humans if c.ready)
        if lobby_vote.should_start(ready, len(humans), now, _lobby_deadline):
            _phase, _lobby_deadline, _match_start_t = PHASE_MATCH, None, now
            for c in humans:
                c.in_match, c.ready = True, False
            start = (humans, _vote.mode, _vote.level, ready)
        else:
            # s72: the whole seconds left are part of the view, so the lobby state (and with it the
            # panel's "Match starts in" countdown, lobby_vote.wire_timer) is re-sent every second
            view = (_vote.counts(), _vote.mode, _vote.level, int(max(0.0, _lobby_deadline - now)))
            push = view != _lobby_sent
            _lobby_sent = view
    _announce_vote_changes(changes)
    if push:
        _broadcast_lobby_state()
    if start:
        humans, mode, level, ready = start
        log(f"  [lobby] starting {_mode_name(mode)} on {_level_name(level)} "
            f"({ready}/{len(humans)} ready)")
        _apply_vote_to_world(mode, level)
        _open_match_record()                     # s72: the match row starts with the match
        _enter_match(humans)

def _lobby_loop():
    while True:
        time.sleep(0.25)
        try:
            _lobby_check()
            _match_clock_check()
        except Exception as e:
            log(f"  [lobby] tick failed: {e}")

def _lobby_veto(cl, kind):
    """Player message type 1: cl vetoes the next match (kind 0) or level (kind 1)."""
    if cl.is_dummy:
        return
    what = "match" if kind == lobby_vote.VETO_MODE else "level"
    if not LOBBY_VOTE:
        log(f"  [vote] {cl.name} vetoed the next {what} (voting disabled, MB_LOBBY_VOTE=0)")
        return
    with _lobby_lock:
        ok = _phase == PHASE_LOBBY and not cl.in_match
        changes = _vote.veto(cl, kind, set(_lobby_humans())) if ok else []
        counts = _vote.counts()
    if not ok:
        log(f"  [vote] {cl.name} vetoed the next {what} — ignored, a match is running")
        _chat_notice([cl], "Vetoes count in the lobby before a match starts.")
        return
    log(f"  [vote] {cl.name} vetoed the next {what} -> vetoes match {counts[0]} / level {counts[1]}")
    _announce_vote_changes(changes)
    _lobby_check()

def _player_ready(cl, on):
    """Player message type 4 [on]: Ready in the lobby, or join a match already running."""
    if cl.is_dummy:
        return
    join = False
    with _lobby_lock:
        if cl.in_match:
            return
        phase = _phase
        if phase == PHASE_LOBBY:
            cl.ready = bool(on)
        elif phase == PHASE_MATCH and on:
            cl.in_match = join = True
    if phase == PHASE_LOBBY:
        log(f"  [lobby] {cl.name} {'READY' if on else 'not ready'}")
        _lobby_check()
    elif join:
        log(f"  [lobby] {cl.name} READY -> joining the running match")
        _enter_match([cl])
    else:
        log(f"  [lobby] {cl.name} READY ignored (post-match)")

def _begin_lobby(secs, rotate):
    """Lobby start (FUN_00494710): everyone back to the lobby screen with a fresh vote."""
    global _phase, _lobby_deadline, _lobby_sent, _match_start_t
    with _lobby_lock:
        _phase, _match_start_t = PHASE_LOBBY, None
        _lobby_deadline = time.monotonic() + secs
        if rotate and LOBBY_VOTE:
            _vote.rotate()
        else:
            _vote.clear()
        with _clients_lock:
            for c in _clients:
                c.in_match, c.ready = False, False
        _lobby_sent = (_vote.counts(), _vote.mode, _vote.level, int(secs))
        mode, level = _vote.mode, _vote.level
    log(f"  [lobby] -> Lobby(2) for {secs:g}s: next {_mode_name(mode)} on {_level_name(level)}")
    _broadcast_all(_mco_state(2, -1, lobby_vote.wire_timer(secs)))

def _lobby_reset_empty():
    """The last real player left: an empty server waits in the lobby with no vetoes."""
    global _phase, _lobby_deadline, _match_start_t
    with _lobby_lock:
        if _phase == PHASE_MATCH:
            _phase = PHASE_LOBBY
        _lobby_deadline = _match_start_t = None
        _vote.clear()

# ── s69: MATCH CLOCK + SEARCH AND DESTROY — retail win check FUN_00493120 (match_stats.py) ────────
# Match(3) is SetPhase(3, 0): the MCO timer is phase start - now (W+0x138 = W+0x130 + timer) and the
# HUD clock (FUN_0044a290) shows FUN_00494a70 - elapsed = 900 s - elapsed in every mode (gs_stub sent
# +300 before s69, i.e. a 20:00 clock). When the clock runs out the leading team wins — carrier
# health (CA), kills (S&D), captures (CTF) — and a tie picks a random team. Search and Destroy also
# ends early once the kill totals differ and a team reaches SAD_KILL_LIMIT: 70, the shipped game's
# target (community guide; this debug client build says 1000). The HUD meter divides by the
# client's own copy, baked by src/patch_url_permanent.py MB_SAD_KILLS — keep the two equal.
# S&D has no flags and no carrier damage (both are mode-gated already).
MATCH_SECS     = float(os.environ.get("MB_MATCH_SECS", str(match_stats.MATCH_SECS)))  # 0 = no limit
SAD_KILL_LIMIT = int(os.environ.get("MB_SAD_KILL_LIMIT", str(match_stats.SAD_KILL_LIMIT)))
_match_start_t = None          # monotonic time Match(3) began (guarded by _lobby_lock)

def _match_timer(now=None):
    """MCO timer for Match(3): phase start - now (0 at the start, -elapsed for a later joiner)."""
    now = time.monotonic() if now is None else now
    with _lobby_lock:
        if _phase != PHASE_MATCH or _match_start_t is None:
            return 0.0
        return _match_start_t - now

def _team_scores():
    """{team: score} the retail win check compares in the current mode."""
    if GAME_MODE == MODE_SEARCH_AND_DESTROY:
        with _clients_lock:
            players = [(c.carrier_idx, dict(c.stats)) for c in _clients if c.alive]
        return match_stats.team_kills(players)
    if GAME_MODE == MODE_CAPTURE_THE_FLAG:
        return dict(_ctf_score)
    with _carrier_lock:
        hp = {CARRIERS[nid]["team"]: max(0.0, _carrier_hp.get(nid, 0.0)) for nid in CARRIERS}
    return {0: hp.get(0, 0.0), 1: hp.get(1, 0.0)}

def _match_clock_check(now=None):
    """Match tick: end the match when the clock runs out (FUN_00493120)."""
    global _match_start_t
    if MATCH_SECS <= 0:
        return
    now = time.monotonic() if now is None else now
    with _lobby_lock:
        if (_phase != PHASE_MATCH or _match_start_t is None or _match_over
                or now - _match_start_t <= MATCH_SECS):
            return
        _match_start_t = None                    # claim the timeout once
    scores = _team_scores()
    team = match_stats.timeout_winner(scores, random)
    tie = " (tie: random team)" if match_stats.leader(scores) is None else ""
    log(f"  [match] clock ran out ({MATCH_SECS:g}s): {_mode_name(GAME_MODE)} "
        f"{scores.get(0, 0):g}-{scores.get(1, 0):g} -> team {team}{tie}")
    _declare_winner(team, "timeout")

# ── s64: MATCH RESTART — rematch without restarting the stubs ─────────────────────────────
# Retail (RoidsWorld_Update 0x493a10, server-gated; SetPhase FUN_00494630): Post-match(4) 8 s ->
# Match over(5) 1 s -> Results submit(6) -> UberNet new match -> Lobby(2) 120 s (FUN_00494710;
# world torn down + rebuilt by FUN_004950c0) -> Match(3) (FUN_00494790). The client UI only reacts
# to phase edges (HumanUI FUN_004516a0): entering 4 shows the results screen, leaving 5 hides it,
# entering 2 builds the lobby, leaving 2/3 tears down. gs_stub drives 4 -> 5 -> [world reset in
# place] -> 2 -> 3, then reopens every player's ship select (op0 team-assign + op1 select-ship,
# the same pair the death respawn replays). Carriers are NOT re-created (players' team refs point
# at them) — a destroyed carrier just gets its health back.
REMATCH                = os.environ.get("MB_REMATCH", "1") != "0"
REMATCH_POSTMATCH_SECS = float(os.environ.get("MB_POSTMATCH_SECS", "8"))       # retail 8
REMATCH_MATCHOVER_SECS = float(os.environ.get("MB_MATCHOVER_SECS", "1"))       # retail 1
REMATCH_LOBBY_SECS     = float(os.environ.get("MB_REMATCH_LOBBY_SECS", str(LOBBY_SECS)))
                                # s68: a real lobby (vetoes + Ready); was a 5 s hop
_rematch_lock = threading.Lock()
_rematch_running = False

def _start_rematch(winner):
    global _rematch_running
    if not REMATCH:
        return
    with _rematch_lock:
        if _rematch_running:
            return
        _rematch_running = True
    threading.Thread(target=_rematch_sequence, args=(winner,), daemon=True).start()

def _rematch_sequence(winner):
    """Post-match results -> Match over -> world reset -> Lobby -> Match + ship select."""
    global _rematch_running
    try:
        time.sleep(REMATCH_POSTMATCH_SECS)
        log("  [rematch] post-match over -> MCO Match over(5)")
        _broadcast_all(_mco_state(5, winner, REMATCH_MATCHOVER_SECS))
        time.sleep(REMATCH_MATCHOVER_SECS)
        _reset_world_for_rematch()
        # s68: the shared lobby takes it from here — vetoes, Ready, the lobby timer — then applies
        # the voted mode/level and sends every player to ship select (_lobby_check).
        _begin_lobby(REMATCH_LOBBY_SECS, rotate=ROTATE_ON_REMATCH)
    except Exception as e:
        log(f"  [rematch] sequence failed: {e}")
    finally:
        with _rematch_lock:
            _rematch_running = False

def _reset_world_for_rematch():
    """Put the shared world back to a fresh match without dropping anyone (see REMATCH)."""
    with _clients_lock:
        players = [c for c in _clients if c.alive]
    # ships: anyone flying or docked in a tube loses the ship; HP and counters start over
    for c in players:
        c.life_gen += 1                          # cancels pending wave launches / respawns
        if c.deployed:
            c.deployed = False
            try:
                send_msg(c.conn, repl_destroy(c.ship_nid))
            except Exception as e:
                log(f"  [rematch] destroy own ship -> {c.name} failed: {e}")
            _broadcast_others(c, repl_destroy(c.rship))
        c.hp, c.hp_synced, c.last_damage_t = c.max_hp, None, 0.0
        if c.bounty:
            _send_player_update(c, lambda nid: repl_player_bounty(nid, 0))
        if c.stats.get(mbdata.BOUNTY_COUNTER):
            _send_player_update(c, lambda nid: repl_player_bounty_collected(nid, 0))
        if c.has_flag:
            _send_player_update(c, lambda nid: repl_player_has_flag(nid, False))
        c.stats, c.captures, c.life_score0, c.bounty, c.has_flag = {}, 0, 0, 0, False
        with c.samples_lock:
            c.samples.clear()
    # projectiles in flight
    with _live_shots_lock:
        shots = list(_live_shots)
    for nid in shots:
        _destroy_shot(nid)
    with _sec_lock:
        _sec_sim.shots.clear()
        _sec_info.clear()
    _pending_carrier.clear()
    _turret_aim_dir.clear()
    # turrets and carriers back to full (destroyed turrets re-created, damaged bars refilled)
    with _turret_lock:
        dead_turrets = sorted(t for t, hp in _turret_hp.items() if hp <= 0.0)
        damaged_turrets = sorted(t for t, hp in _turret_hp.items() if 0.0 < hp < TURRET_HP)
    _reset_carriers()                            # carrier + turret HP, CA win latch cleared
    if SPAWN_TURRETS:
        for tnid in dead_turrets:
            t = TURRETS[tnid]
            _broadcast_all(repl_create_turret(tnid, type_idx=t["type"], faction=t["faction"],
                                              pos=t["pos"], orient=t["orient"]))
        for tnid in damaged_turrets:
            if not TURRETS[tnid]["indestructible"]:
                _send_turret_health(tnid, TURRET_HP)
    for nid in CARRIERS:
        _send_carrier_health(nid, CARRIER_MAX_HP)
    # flags home, score 0
    if SPAWN_FLAGS:
        _reset_flags()
        for fr in _flags_rt.values():
            _send_flag(fr)
            _broadcast_all(repl_flag_score(fr.nid, 0))
    with _kill_log_lock:
        _kill_log.hits.clear()
    log(f"  [rematch] world reset: {len(players)} player(s), {len(shots)} shot(s) cleared, "
        f"{len(dead_turrets)} turret(s) re-created, {len(damaged_turrets)} refilled")

_winner_lock = threading.Lock()   # s72: two win triggers in the same instant declare ONE winner

def _declare_winner(team, reason="win"):
    """Broadcast the match-over MCO world-state so every client shows the result.
    The phase machine (RoidsWorld_Update switch) is server-gated (Replicator_IsServer),
    so a pure client NEVER computes the winner itself — phase + winner arrive entirely
    over the wire. The original server's MatchStep, on win, calls SetPhase(4, 8.0) =
    'Post-match wrapup' with the winner already in W+0x148; we mirror that: state=4 +
    winner=team (svarint -> world+0x10c[team]). The MCO state-change fires the client's
    match-end UI transition (W+0x104 vtable[0x2c]). s72: returns False (and does nothing) when the
    match was already won; reason = match.end_reason (win | timeout | admin)."""
    global _match_over, _phase, _match_start_t, _match_mins_left
    with _winner_lock:
        if _match_over:
            return False
        _match_over = True
    with _lobby_lock:
        started = _match_start_t
        _match_start_t = None                    # s69: the match clock stops
    _match_mins_left = (max(0.0, MATCH_SECS - (time.monotonic() - started)) / 60.0
                        if reason == "win" and MATCH_SECS > 0 and started is not None else 0.0)
    if REMATCH:
        with _lobby_lock:
            _phase = PHASE_POST                  # s68: no Ready/veto until the next lobby
    log(f"  [match] *** team {team} WINS the match -> MCO state=Post-match(4) winner={team}")
    _broadcast_all(_mco_state(4, team, REMATCH_POSTMATCH_SECS))
    _record_match(team, reason)
    _start_rematch(team)                         # s64: 4 -> 5 -> reset -> 2 -> 3
    return True

def _load_scoring_spec():
    """Per-mode scoring table from media/roids/specs/scoring/<mode>.json (sibling of
    the ships spec dir). Multipliers on xpBase=100; Cred earned == score."""
    name = {MODE_CARRIER_ASSAULT: "carrier_assault",
            MODE_SEARCH_AND_DESTROY: "default",      # the client (FUN_0047c8f0) has no S&D spec
            MODE_CAPTURE_THE_FLAG: "capture_the_flag"}.get(GAME_MODE, "default")
    path = os.path.join(os.path.dirname(SPECS_DIR.rstrip("/")), "scoring", f"{name}.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log(f"  [stats] scoring spec {path} unavailable ({e}); using built-in defaults")
        return {"xpBase": 100.0, "xpBonusForPlaying": 5.0, "xpBonusForWinning": 5.0,
                "xpPerFlagCapture": 2.0, "xpPerShipKill": 1.0}

SCORING_SPEC = _load_scoring_spec()

# s72: the match row is opened when the match starts (real start time + level) and closed by
# _record_match with end_reason; region = the server that hosted it, so a restarted server can
# close the rows it left open. Players who leave mid-match keep their line (extra.left_early,
# no Cred, no win/loss), summed with a later return.
MODE_CODES = {MODE_CARRIER_ASSAULT: "CA", MODE_SEARCH_AND_DESTROY: "SaD", MODE_CAPTURE_THE_FLAG: "CTF"}
MATCH_REGION = f"gs:{GAMESERVER_PORT}"
_match_id = None               # DB row of the running match
_match_leavers = {}            # player_id -> {"team", "ship", "stats"} of players who left it
_match_mins_left = 0.0         # match clock left when the winner was declared (scoring spec
                               # xpBonusPerMinuteRemaining, winners only; 0 on a timeout)

def _mode_code(mode):
    return MODE_CODES.get(mode, str(mode))

def _level_key(idx):
    return LEVELS[idx]["key"] if 0 <= idx < len(LEVELS) else str(idx)

def _open_match_record():
    """Lobby -> match: open the match row (after _apply_vote_to_world, so _built is the real world)."""
    global _match_id
    _match_leavers.clear()
    if _match_id is not None:
        try:
            STORE.match_end(_match_id, None, end_reason="abandoned")
        except Exception as e:
            log(f"  [stats] closing stale match {_match_id} failed: {e}")
        _match_id = None
    mode, level = _built
    try:
        _match_id = STORE.match_start(_mode_code(mode), MATCH_REGION, _level_key(level))
    except Exception as e:
        log(f"  [stats] match start record failed: {e}")

def _note_leaver(cl):
    """A player leaving a running match: keep their counters for the match record."""
    if cl.is_dummy or cl.player_id is None or not cl.in_match or _match_id is None or _match_over:
        return
    stats = dict(cl.stats)
    prev = _match_leavers.get(cl.player_id)
    if prev:
        for k, v in prev["stats"].items():
            stats[k] = stats.get(k, 0) + v
    _match_leavers[cl.player_id] = {"team": cl.carrier_idx, "ship": cl.spec, "stats": stats}

def _abandon_match_record(reason="abandoned"):
    """Close the running match's row with no winner and no Cred (server emptied, admin reset,
    restart). No-op when no match row is open or the match was already won."""
    if _match_id is not None and not _match_over:
        _record_match(None, reason, pay=False)

def _match_line(pid, team, ship, stats, won, left=False):
    counters = {k: v for k, v in stats.items()
                if k in mbdata.SCORING_EVENTS or k == mbdata.BOUNTY_COUNTER}
    score = mbdata.match_score(SCORING_SPEC, counters, won and not left, played=not left,
                               minutes_remaining=_match_mins_left)
    extra = {k: v for k, v in counters.items() if k not in ("kills", "assists")}
    if left:
        extra["left_early"] = 1
    return counters, score, {"player_id": pid, "team": team, "ship_id": ship, "score": score,
                             "kills": stats.get("kills", 0), "deaths": stats.get("deaths", 0),
                             "assists": stats.get("assists", 0), "extra": extra or None}

def _record_match(winner_team, end_reason="win", pay=True):
    """Persist the match outcome for every identified player and pay Cred = match
    score per the mode's scoring spec (play + win bonuses, flag captures; kill/assist/
    turret/torpedo counters are 0 until Track A tracks them). Rolls matches/wins/
    losses/score (+flag_caps) into lifetime stats. Never lets a DB problem disturb
    the match-end wire."""
    global _match_id
    try:
        mid, _match_id = _match_id, None
        leavers = dict(_match_leavers)
        _match_leavers.clear()
        with _clients_lock:
            present = [c for c in _clients if c.player_id is not None and not c.is_dummy]
        mode = _mode_code(GAME_MODE)
        if mid is None:
            if not present and not leavers:
                return
            mid = STORE.match_start(mode, MATCH_REGION, _level_key(_built[1]))
        players, rewards, seen = [], [], set()
        for c in present:
            if c.player_id in seen:
                continue
            seen.add(c.player_id)
            stats = dict(c.stats)
            back = leavers.pop(c.player_id, None)          # left earlier and came back
            if back:
                for k, v in back["stats"].items():
                    stats[k] = stats.get(k, 0) + v
            won = winner_team is not None and c.carrier_idx == winner_team
            counters, score, line = _match_line(c.player_id, c.carrier_idx, c.spec, stats, won)
            players.append(line)
            if pay and score > 0:
                rewards.append({"player_id": c.player_id, "currency": mbdata.CUR_CRED,
                                "delta": score, "reason": "match_win" if won else "match_play"})
            log(f"  [stats] {c.name}: {'WIN' if won else 'loss'} counters={counters} "
                f"-> score {score}{'' if pay else ' (no Cred)'}")
        for pid, lv in leavers.items():
            if pid in seen:
                continue
            counters, score, line = _match_line(pid, lv["team"], lv["ship"], lv["stats"], False, left=True)
            players.append(line)
            log(f"  [stats] player {pid} left early: counters={counters}")
        STORE.match_end(mid, winner_team, players=players, rewards=rewards, end_reason=end_reason)
        log(f"  [stats] match {mid} ({mode}) recorded for {len(players)} player(s), "
            f"winner team {winner_team}, {end_reason}")
    except Exception as e:
        log(f"  [stats] match record failed: {e}")

def _flag_tick(now):
    """Drive the CTF flag state machine one step + stream each flag's position.
    Called every emitter frame. Server-authoritative; broadcasts type-1 flag updates
    to all (synced) clients. Returns quietly when not in CTF mode."""
    if not SPAWN_FLAGS:
        return
    with _clients_lock:
        ships = [c for c in _clients
                 if c.alive and c.deployed and _ship_pos(c) is not None and not c.is_dummy]
    for fr in _flags_rt.values():
        prev_state = fr.state

        if fr.state == "carried":
            cr = fr.carrier
            crp = _ship_pos(cr) if cr is not None else None
            if cr is None or not cr.alive or not cr.deployed or crp is None:
                fr.state, fr.pos, fr.carrier, fr.drop_t = "dropped", fr.pos, None, now
                log(f"  [ctf] flag {fr.nid} (team {fr.team}) DROPPED at {fr.pos}")
            else:
                ox, oy, oz = FLAG_CARRY_OFFSET           # hang it below the ship, off-camera
                fr.pos = (crp[0]+ox, crp[1]+oy, crp[2]+oz)
                own = cr.carrier_idx                     # carrier's OWN team
                own_flag = next((g for g in _flags_rt.values() if g.team == own), None)
                at_own_base = _dist2(crp, _team_base(own)) < FLAG_CAPTURE_RADIUS**2
                if at_own_base and own_flag is not None and own_flag.state == "base":
                    # The captured flag (fr) is the ENEMY flag w.r.t. `own`, and team
                    # `own`'s HUD score IS this flag's +0xC8 count (see repl_flag_score).
                    fr.captures += 1
                    cr.captures += 1                     # personal tally (Tab scoreboard)
                    _stat(cr, "flag_caps")               # s63
                    _ctf_score[own] = fr.captures        # keep the log mirror in sync
                    log(f"  [ctf] CAPTURE! team {own} ({cr.name}) -> score "
                        f"{_ctf_score[0]}-{_ctf_score[1]}")
                    fr.state, fr.carrier, fr.pos = "base", None, fr.home
                    # Score wire: bump the meter for team `own` (flag+0xC8). Sent in
                    # addition to the at-base transition msg emitted below.
                    smsg = repl_flag_score(fr.nid, fr.captures)
                    with _clients_lock:
                        nrecip = sum(1 for c in _clients if c.alive and c.synced)
                    log(f"  [ctf] score wire flag {fr.nid} +0xC8={fr.captures} "
                        f"-> {nrecip} client(s): {smsg.hex()}")
                    _broadcast_all(smsg)
                    _broadcast_scoreboard()              # refresh the Tab/stat screen
                    # Win: server-authoritative (client can't compute it). Latch once.
                    if not _match_over and fr.captures >= CTF_CAPTURE_LIMIT:
                        _declare_winner(own)

        elif fr.state == "base":
            for c in ships:
                if c.carrier_idx != fr.team and _dist2(_ship_pos(c), fr.home) < FLAG_PICKUP_RADIUS**2:
                    fr.state, fr.carrier = "carried", c
                    _stat(c, "flag_pickups")             # s63: stolen from its base
                    _broadcast_scoreboard()
                    log(f"  [ctf] flag {fr.nid} (team {fr.team}) PICKED UP by {c.name} "
                        f"(team {c.carrier_idx})")
                    break

        elif fr.state == "dropped":
            # Grace window: the flag just floats, neither returnable nor grabbable, so a
            # close-range kill leaves a visible dropped flag instead of snapping home.
            if now - fr.drop_t >= FLAG_DROP_GRACE:
                picked = returned = False
                for c in ships:
                    d2 = _dist2(_ship_pos(c), fr.pos)
                    if c.carrier_idx == fr.team and d2 < FLAG_RETURN_RADIUS**2:
                        returned = c; break                  # s63: who returned it
                    if c.carrier_idx != fr.team and d2 < FLAG_PICKUP_RADIUS**2:
                        fr.state, fr.carrier, picked = "carried", c, True
                        _stat(c, "flag_retrievals")      # s63: grabbed out of space
                        _broadcast_scoreboard()
                        log(f"  [ctf] flag {fr.nid} re-grabbed by {c.name}")
                        break
                if returned or (not picked and now - fr.drop_t > FLAG_RETURN_SECS):
                    fr.state, fr.carrier, fr.pos = "base", None, fr.home
                    log(f"  [ctf] flag {fr.nid} (team {fr.team}) RETURNED to base")
                    if returned:
                        _stat(returned, "flag_returns")  # s63 (not on the auto-return timer)
                        _broadcast_scoreboard()

        # Stream the flag's position. While carried it must update every frame to
        # follow the ship; at base/dropped a single update on the transition suffices,
        # but re-sending is cheap and keeps late/again-synced clients consistent.
        if fr.state != prev_state or (fr.state == "carried" and not FLAG_ATTACH):
            _send_flag(fr)
    # s74: tell every client who carries a flag (Player dirty 0x200 -> player+0xd0); the client
    # slows a flag carrier's ship itself.
    carriers = {fr.carrier for fr in _flags_rt.values() if fr.state == "carried"}
    with _clients_lock:
        changed = [c for c in _clients if c.has_flag != (c in carriers)]
    for c in changed:
        c.has_flag = c in carriers
        _send_player_update(c, lambda nid, has=c.has_flag: repl_player_has_flag(nid, has))

def _interp_emitter():
    """Emit a smooth interpolated transform for every remote ship at MP_UPSAMPLE_HZ,
    rendered INTERP_DELAY in the past (interpolate between two real ~14Hz samples instead
    of letting the client extrapolate). Decouples receiver smoothness from the slow source
    rate. Wrapped so a transient error can never kill the stub."""
    period = 1.0 / MP_UPSAMPLE_HZ
    etel = {}   # slot -> [prev_quat, n, sum_rot, max_rot] : telemetry of EMITTED orientation
    while True:
        loop_t = time.monotonic()
        try:
            if MULTIPLAYER and MP_SHIPS and MP_INTERP_UPSAMPLE:
                render_t = loop_t - INTERP_DELAY
                with _clients_lock:
                    clients = [c for c in _clients if c.alive and c.deployed]
                for cl in clients:
                    if cl.ts0 is None:
                        continue
                    with cl.samples_lock:
                        samples = list(cl.samples)
                    if len(samples) < 2:
                        continue
                    pos, quat = _sample_at(samples, render_t)
                    # Even 60Hz timestamps on the anchored off3 scale (so the client's interp
                    # ring seed/threshold behave as before) -> one sample consumed per frame.
                    sample_t = cl.ts0 + (loop_t - cl.relay_t0) - INTERP_LAG
                    # s38: seed the receiver's clock MP_INTERP_BUFFER behind the frontier
                    # on the FIRST emit only (subsequent emits use the true sample_t). This
                    # builds a persistent interp buffer that absorbs bursty arrival -> the
                    # clock always has future samples to interpolate through = smooth.
                    if not cl.clk_seeded:
                        cl.clk_seeded = True
                        sample_t -= MP_INTERP_BUFFER
                    # s44: replicate the firing bools + aim so the remote ship's weapon
                    # tick draws the gun fire on the other player's screen.
                    # Always send the bools (not just when set) so the STOP-firing
                    # transition (true->false) propagates; omitting bit 0x2 would leave the
                    # remote's 0x178/0x179 stuck true -> it fires forever.
                    fire = cl.fire if MP_FIRE_RELAY else None
                    aim  = cl.aim_point if (MP_FIRE_RELAY and MP_FIRE_AIM) else None
                    upd = repl_update_ship_transform(cl.rship, pos, quat, (0.0, 0.0, 0.0),
                                                     interp=sample_t, fire=fire, aim=aim)
                    _broadcast_others(cl, upd)
                    if MP_TELEMETRY:   # is the EMITTED orientation actually changing?
                        e = etel.get(cl.slot)
                        if e is None:
                            etel[cl.slot] = [quat, 0, 0.0, 0.0]
                        else:
                            qd = abs(sum(quat[k] * e[0][k] for k in range(4)))
                            deg = math.degrees(2 * math.acos(min(1.0, qd)))
                            e[0] = quat; e[1] += 1; e[2] += deg; e[3] = max(e[3], deg)
                            if e[1] >= MP_UPSAMPLE_HZ:   # ~1s of emits
                                log(f"  [emit] -> rship={cl.rship} ({cl.name}) {e[1]} emits "
                                    f"rot_deg/emit avg/max={e[2]/e[1]:.2f}/{e[3]:.2f}")
                                etel[cl.slot] = [quat, 0, 0.0, 0.0]
            # CTF: advance the flag state machine + stream flag positions each frame.
            _flag_tick(loop_t)
            # s58: health regen + periodic HP re-anchor (dashboard bar / enemy HealthBar).
            _health_tick(loop_t)
        except Exception as e:
            log(f"  [interp] emitter error: {e}")
        slp = period - (time.monotonic() - loop_t)
        if slp > 0:
            time.sleep(slp)

def spawn_ship_in_tube(conn, net_id, spec, owner_nid, spawn_pos, cfg=None, orient=None):
    """★s54: create the ship DOCKED in the launch tube (state 2 = SPAWN). No motion yet
    (Ship_DeadReckonIntegrate only moves in state 3), so the player sits in their ship in the
    tube — this is what engages the launch-wait camera + the 'Launching in N' overlay. Held in
    state 2 (the server-gated state machine never self-advances on a pure client) until
    fire_launch_tube pushes 3->1 at the wave boundary."""
    ship = repl_create_ship(net_id, spec_name=spec, owner_nid=owner_nid,
                            ship_state=LAUNCH_SEQ_CREATE, pos=spawn_pos, cfg=cfg, orient=orient)
    log(f"  [server][LAUNCH] spawn Ship nid={net_id} ({spec!r}) DOCKED "
        f"state={LAUNCH_SEQ_CREATE} pos={spawn_pos}: {ship.hex()}")
    send_msg(conn, ship)

def fire_launch_tube(conn, net_id, spec, owner_nid, spawn_pos=None, cfg=None, orient=None):
    """★s54: fire the tube — push state 2->3 (LAUNCHING) then ->1 (FLYING) after the engine's
    own tube duration. Call once the countdown has elapsed (wave boundary).
    ★s55 DIAGNOSTIC: if LAUNCH_RECREATE_FLYING, instead DESTROY the docked tube ship and
    re-CREATE it FLYING — tests whether the HumanUI cockpit-build keys off ship CREATE-state."""
    if LAUNCH_RECREATE_FLYING and spawn_pos is not None:
        send_msg(conn, repl_destroy(net_id))
        log(f"  [server][LAUNCH][s55] destroy docked tube ship nid={net_id}")
        time.sleep(0.1)
        ship = repl_create_ship(net_id, spec_name=spec, owner_nid=owner_nid,
                                ship_state=LAUNCH_BACKSTOP_STATE, pos=spawn_pos, cfg=cfg,
                                orient=orient)
        log(f"  [server][LAUNCH][s55] RE-CREATE Ship nid={net_id} FLYING(state="
            f"{LAUNCH_BACKSTOP_STATE}) at tube pos={spawn_pos}: {ship.hex()}")
        send_msg(conn, ship)
        return
    for st in LAUNCH_SEQ_STATES:
        upd = repl_update_ship_state(net_id, st)
        log(f"  [server][LAUNCH] update Ship nid={net_id} state={st} (fire tube): {upd.hex()}")
        send_msg(conn, upd)
    if OP3_LAUNCH:
        launch = repl_submsg(owner_nid, bytes([0x03]))
        log(f"  [server][LAUNCH] op3 close-hangar: {launch.hex()}")
        send_msg(conn, launch)
    if SHIP_OP0_LAUNCHED:
        # ★s56: the countdown hits 0 exactly here (player+0x50 was set to this wave boundary),
        # so clear the overlay now, before the ~4s tube fling. Ship op 0 -> client_ui
        # vtable[0x44] FUN_004514d0: unparents HumanUI+0x224 and prints the team launch line.
        done = repl_ship_launched(net_id)
        log(f"  [server][LAUNCH] ship op0 LAUNCHED (clear 'Launching in N') nid={net_id}: {done.hex()}")
        send_msg(conn, done)
    # ★s53: state 3 (LAUNCHING) flings the ship at maxSpeed*0x428 (~270 u/s) for the WHOLE
    # window. The engine's own tube duration is ship+0xfc = 550/(maxSpeed*0x428*0.5) =
    # 1100/(maxSpeed*0x428) (Ship_Tick 0x531590 state 2). On a pure client the state machine
    # is server-gated (Replicator_IsServer false) so it never self-advances — WE time 3->1.
    # The old fixed 10s backstop held state 3 ~2.5x too long -> ~2700u overshoot vs the
    # engine's constant ~1100u tube travel. Match the engine: hold exactly tube_dur.
    cfg = cfg or SHIP_CFG.get(spec, DEFAULT_CFG)          # s70: upgraded speed/boost set the tube time
    max_speed, ab_mult = cfg[0], cfg[1]
    tube_dur = 1100.0 / (max_speed * ab_mult) if (max_speed * ab_mult) > 0 else LAUNCH_BACKSTOP_DELAY
    tube_dur = max(1.5, min(tube_dur, 8.0))   # clamp out degenerate specs
    log(f"  [server][LAUNCH] tube_dur={tube_dur:.2f}s (maxSpeed={max_speed:.0f}*ab={ab_mult:.2f}"
        f" -> ~{max_speed*ab_mult*tube_dur:.0f}u travel)")
    time.sleep(tube_dur)
    upd = repl_update_ship_state(net_id, LAUNCH_BACKSTOP_STATE)
    log(f"  [server][LAUNCH] state->FLYING(1) after tube nid={net_id}: {upd.hex()}")
    send_msg(conn, upd)

def send_launch_sequence(conn, net_id, spec, owner_nid, spawn_pos, cfg=None, orient=None):
    """Legacy one-shot launch (instant, no countdown): spawn docked then fire immediately.
    Used by the WAVE_SPAWN=False path."""
    spawn_ship_in_tube(conn, net_id, spec, owner_nid, spawn_pos, cfg=cfg, orient=orient)
    time.sleep(LAUNCH_SEQ_DELAY)
    fire_launch_tube(conn, net_id, spec, owner_nid, spawn_pos, cfg=cfg, orient=orient)

def handle(conn, addr):
    log(f"[CONN] {addr}")
    conn.settimeout(300)  # was 30 — too short for slow menu/hangar navigation
    cl = ClientState(conn, addr)
    with _clients_lock:
        _clients.append(cl)
    log(f"[mp] client slot={cl.slot} player_nid={cl.player_nid} ship_nid={cl.ship_nid} "
        f"name={cl.name!r} tube={cl.tube} (connected={len(_clients)})")
    try:
        # Step 1: read login ticket
        msg = recv_msg(conn)
        if msg is None:
            log("[CONN] no login msg, closing")
            return
        log(f"  ← login msg {len(msg)}b: {msg.hex()} {msg!r}")
        # The login msg is the matchmake Ticket verbatim = a single-use 'match'
        # session minted by ubernet_stub. Resolve it to the persistent player so the
        # lobby/HUD name and match stats follow the DB, not the connect order.
        try:
            player = STORE.consume_match_ticket(msg.decode("ascii", "replace"))
        except Exception as e:
            player = None
            log(f"  [auth] ticket lookup failed: {e}")
        if player is not None:
            cl.player_id = player.id
            cl.name = player.display_name
            log(f"  [auth] ticket -> player {player.id} {player.display_name!r}")
        else:
            log(f"  [auth] WARN unknown/expired ticket; keeping placeholder {cl.name!r}")

        # Step 2: accept
        send_msg(conn, b"okay")

        # Step 3: create MasterControlObject (obj_type=0) — world-state holder.
        # Client only instantiates MCO via replication (ctor skips it client-side).
        # Must exist before state sub-message can target it.
        mco_msg = repl_create_bare(NID_MCO, OBJ_MCO)
        log(f"  [repl] creating MCO net_id={NID_MCO}: {mco_msg.hex()}")
        send_msg(conn, mco_msg)

        # Step 3b: create Skybox (obj_type=8) with cubemap name embedded.
        # Skybox::Deserialize (vtable[5]=0x477b90) reads the name FROM the
        # create message and loads the starfield cubemap.
        # Skybox lookup key = the json "id" ("starcube3"), NOT the path — the spec
        # registry (FUN_004eef80) is keyed by id; sending the path silently fails the
        # resolve -> no cubemap + no scene lights (black + very dark). 2026-06-04.
        with _world_lock:
            built_at_join = _built               # s68: the voted mode + level this world is built for
            sky_at_join = _sky_nid               # s69: the current Skybox's net_id
            rocks_at_join = _rock_base           # s72: the current rock nid band
            cw_at_join = _cw                     # 2026-12-01: the current carrier world
        sky_msg = repl_create_skybox(sky_at_join, LEVELS[built_at_join[1]]["skybox"] or "starcube3")
        log(f"  [repl] creating Skybox net_id={sky_at_join}: {sky_msg.hex()}")
        send_msg(conn, sky_msg)

        # ---- CORRECTED ORDER 2026-05-30 (so the ship-select menu can populate) ----
        # The hangar ship-select screen is brought up by localPlayerTeamAssigned
        # (fired by op0). That screen needs the player's team (Deserialize bit 0x2 ->
        # player+0x4c = Team*) ALREADY set, else it has nothing to populate (no menu). So:
        # carriers, then the Player WITH its team, Match state, and op0 LAST.
        # 2026-11-30 audit: bit 0x2 indexes the world's Team list, not a carrier — the
        # carrier-first order is what has always run (kept), but not because the player
        # points at its carrier. Retail destroys + recreates carriers every match.

        # Step 4: create Carrier (obj_type=3) before the player. This also spawns the hangar.
        # Step 4b: + the enemy PIRATE carrier (team 1, team_idx=1 = the pirate Team). Both come
        # from the carrier world snapshotted with _built (CarrierWorld, other band after a swap).
        for cnid, c in sorted(cw_at_join.carriers.items()):
            if c["team"] == 0 and not CARRIER_PROBE:
                continue
            car_msg = repl_create_carrier(cnid, team_idx=c["team"], pos=c["pos"],
                                          orient=c["frame"].quat)
            log(f"  [repl] creating carrier net_id={cnid} team={c['team']} pos={c['pos']}: "
                f"{car_msg.hex()}")
            send_msg(conn, car_msg)
            time.sleep(0.3)
        # s59: a mid-match joiner's carriers are created at full health — send the real value.
        with _carrier_lock:
            damaged = [(n, h) for n, h in _carrier_hp.items() if h < CARRIER_MAX_HP]
        for n, h in damaged:
            _send_carrier_health(n, h, conn=conn)

        # Step 4b2: carrier turrets (obj_type=6). Spawn TURRET_OFFSETS turrets per
        # carrier, positioned relative to that carrier's world pos. faction must
        # match the carrier so speclib->turrets[faction] resolves: gov carrier
        # (team_idx 0) -> faction 0, pirate carrier (team_idx 1) -> faction 1.
        # net_ids run NID_TURRET_BASE.. deterministically (gov block, then pirate).
        if SPAWN_TURRETS:
            for tnid in sorted(cw_at_join.turrets):
                t = cw_at_join.turrets[tnid]
                tmsg = repl_create_turret(tnid, type_idx=t["type"],
                                          faction=t["faction"], pos=t["pos"],
                                          orient=t["orient"])
                send_msg(conn, tmsg)
                # s59: joiner sees the turret's CURRENT health, not the spec full value.
                with _turret_lock:
                    thp = _turret_hp.get(tnid, TURRET_HP)
                if 0.0 < thp < TURRET_HP and not t["indestructible"]:
                    _send_turret_health(tnid, thp, conn=conn)
            log(f"  [repl] turrets: {len(cw_at_join.turrets)} spawned "
                f"(nid {min(cw_at_join.turrets)}..{max(cw_at_join.turrets)})")
            time.sleep(0.3)

        # Step 4b3: CTF flags (obj_type=7) — one He3 payload per carrier, team byte
        # picks the gov/pir model. Only in Capture-the-Flag mode (SPAWN_FLAGS gates on
        # GAME_MODE). Spawned AFTER the carriers so world+0x10c[team] is populated.
        if built_at_join[0] == MODE_CAPTURE_THE_FLAG:
            for fnid in sorted(cw_at_join.flags):
                f = cw_at_join.flags[fnid]
                fmsg = repl_create_flag(fnid, team=f["team"], pos=f["pos"])
                log(f"  [repl] creating Flag net_id={fnid} team={f['team']} "
                    f"pos={f['pos']}: {fmsg.hex()}")
                send_msg(conn, fmsg)
                # Mid-match joiner: the create always places the flag at base with a
                # zero count; correct both the live position (if carried/dropped) and
                # the accumulated capture score so the joiner's HUD meter matches.
                fr = _flags_rt.get(fnid)
                if fr is not None and fr.state != "base":
                    send_msg(conn, fr.msg(cl))
                if fr is not None and fr.captures:
                    send_msg(conn, repl_flag_score(fnid, fr.captures))
            time.sleep(0.3)

        # Step 4c: build a rock-field-style environment (obj_type=2 Rock), mirroring
        # the real server factory's recipe: a wide, vertically-thin asteroid SLAB
        # (no moons mixed in) plus a few large moons placed separately and far out.
        # Deterministic RNG so the layout is stable across reconnects; rocks are kept
        # clear of both carriers' launch zones.
        if ASTEROID_FIELD:
            rocks = _rock_layout(built_at_join[1], rocks_at_join, cw_at_join)
            for _rnid, rock in rocks:
                send_msg(conn, rock)
            log(f"  [repl] {_level_name(built_at_join[1])} rocks: {len(rocks)} "
                f"(nid {rocks_at_join}..{rocks_at_join + len(rocks) - 1})")
            time.sleep(0.3)

        # Step 4d: target dummies — enemy-visual Ships parked in the arena so we can
        # verify weapons connect. owner_nid=-1 -> owner field 0 (no player); state 1 =
        # FLYING (free in space, not docked); no velocity sent -> stationary.
        if DUMMY_TARGETS:
            base = GOV_FRAME.to_world(CARRIER_TUBES[SHIP_TUBE_INDEX % len(CARRIER_TUBES)])  # launch point
            for i, (ox, oy, oz) in enumerate(DUMMY_OFFSETS):
                dpos = (base[0] + ox * DUMMY_BRACKET,
                        base[1] + oy * DUMMY_BRACKET,
                        base[2] + oz * DUMMY_BRACKET)
                d = repl_create_ship(NID_DUMMY_BASE + i, spec_name=DUMMY_SPEC,
                                     owner_nid=-1, ship_state=1, pos=dpos)
                log(f"  [repl] dummy target nid={NID_DUMMY_BASE+i} "
                    f"({DUMMY_SPEC}) pos={dpos}: {d.hex()}")
                send_msg(conn, d)
            time.sleep(0.3)

        # Step 5: create Player (obj_type=1, net_id=1) WITH carrier assignment.
        # Deserialize FUN_00479c50 reads [dirty][name (first-time)][bit2: zigzag team idx ->
        # player+0x4c = Team list[idx]]. dirty=0x02 selects the team field. The on-carrier local setup is skipped here (player+0x46
        # not yet set) and runs later when op0 sets local.
        if CARRIER_ASSIGN:
            # [1][nid][objtype=1][dirty=0x02][name_len][name][zigzag carrier_idx]
            player_msg = _player_create_msg(cl.player_nid, cl.name, cl.carrier_idx)
            log(f"  [repl] creating Player+carrier net_id={cl.player_nid} ({cl.name!r}): {player_msg.hex()}")
        else:
            player_msg = repl_create(net_id=cl.player_nid, obj_type=1)
            log(f"  [repl] creating Player net_id={cl.player_nid}: {player_msg.hex()}")
        send_msg(conn, player_msg)
        time.sleep(0.3)

        # Step 6: mark Player net_id=1 as the LOCAL player (opcode 0) — BEFORE the
        # state transitions. This identifies the local player so HumanUI.mPlayer is
        # set; the lobby UI (lobby_ui.cpp) asserts mPlayer when it's created, so the
        # local player MUST be known before the Lobby/Match phase builds its UI.
        # The player's team (player+0x4c) is already set from the create above.
        local_msg = repl_submsg(cl.player_nid, bytes([0x00]))
        log(f"  [repl] Player net_id={cl.player_nid} LOCAL-assign (opcode 0): {local_msg.hex()}")
        send_msg(conn, local_msg)
        time.sleep(0.3)

        # ── MP sync: introduce this client and the already-connected ones to each
        # other. This client learns every other player (+ their ship if deployed);
        # the others learn this new player. Ship broadcasts on deploy (below).
        if MULTIPLAYER:
            with _clients_lock:
                others = [c for c in _clients if c is not cl and c.alive]
            for c in others:
                send_msg(conn, _player_create_msg(c.rplayer, c.name, c.carrier_idx))
                log(f"  [mp] -> slot{cl.slot}: remote player {c.name!r} rnid={c.rplayer}")
                if c.bounty:             # 2026-12-01: a late joiner sees an existing bounty marker
                    send_msg(conn, repl_player_bounty(c.rplayer, c.bounty))
                if MP_SHIPS and c.deployed and c.spawn_pos is not None:
                    send_msg(conn, _remote_ship_msg(c))
                    log(f"  [mp] -> slot{cl.slot}: remote ship rnid={c.rship}")
            _broadcast_others(cl, _player_create_msg(cl.rplayer, cl.name, cl.carrier_idx))
            log(f"  [mp] announced player {cl.name!r} rnid={cl.rplayer} to {len(others)} other(s)")
        # s51: this client now knows every existing remote ship/player -> it is safe to
        # receive relayed updates. Set AFTER the introduction (and unconditionally, so a
        # single-client / MULTIPLAYER-off run still gets shared-world _broadcast_all FX).
        with _world_lock:
            with _clients_lock:
                cl.synced = True
            if (_built, _sky_nid, _rock_base) != (built_at_join, sky_at_join, rocks_at_join) \
                    or _cw is not cw_at_join:
                # s68: rebuilt during the join
                _send_world_diff(lambda m: send_msg(conn, m),
                                 *_world_diff_msgs(built_at_join, _built, sky_at_join, _sky_nid,
                                                   rocks_at_join, _rock_base, cw_at_join, _cw))

        # Step 7: MCO world-state. The HumanUI screen state machine expects the
        # phase progression Idle->Lobby->Match (each transition fires
        # (world+0xf0)->vtable[0x2c] to set up that phase's UI). Jumping straight
        # to Match skips the lobby/ship-select UI creation, so step through Lobby(2)
        # first, then Match(3). Watch logs for "Creating lobby"/"Creating hangar".
        if LOBBY_FIRST:
            lobby_msg = _mco_state(2, -1, _lobby_join_timer())
            log(f"  [repl] MCO state=Lobby(2) next {_mode_name(_vote.mode)} on "
                f"{_level_name(_vote.level)}: {lobby_msg.hex()}")
            send_msg(conn, lobby_msg)
            time.sleep(0.6)
        # The lobby UI (with ship-select) lives in the LOBBY phase. Sending Match(3)
        # tears it down and snaps to the spectator view. STAY in Lobby so the menu
        # stays up and the user can pick a ship. Re-enable SEND_MATCH once deploy works.
        if SEND_MATCH:
            state_msg = _mco_state(3, -1, _match_timer())
            log(f"  [repl] MCO state=Match(3): {state_msg.hex()}")
            send_msg(conn, state_msg)
            time.sleep(0.3)
            # CTF Tab/stat scoreboard: now that this client is in the Match phase its
            # scoreboard UI (W+0x104) exists — push the current standings (and refresh
            # everyone so the new player's row appears).
            _broadcast_scoreboard()

        # Step 8 (optional): force ship deploy via op2. Disabled — let the in-game
        # ship-select UI / user drive the launch now that the menu should appear.
        if OP2_DEPLOY:
            time.sleep(1.0)
            dep = repl_submsg(cl.player_nid, player_deploy_ship(
                spec_idx=0, owner_nid=cl.player_nid, carrier_idx=cl.carrier_idx))
            log(f"  [repl][DEPLOY] Player op2 ship-deploy: {dep.hex()}")
            send_msg(conn, dep)

        # Step 9: receive loop — now RESPONDS to lobby/deploy messages.
        # Client->server Player sub-messages (Player::HandleSubMsgServer FUN_00432b20):
        #   [2][nid=1][op][...]: op4 = READY (player+0x45 = val), op1 = team/spectator,
        #   op0 = "requested ship type" (the actual ship spawn request).
        match_started = False
        ship_state = None       # last parsed [2][shipNid][00] (pos/quat/vel) for shot spawn
        shot_nid = 1000 + cl.slot * 100   # per-client shot net_id range (avoid collisions)
        _diag_n = 0             # frame counter for periodic state-field diagnostics
        _ss_n = 0               # raw ship-state capture counter (MP_DIAG)
        while True:
            hdr = conn.recv(1)
            if not hdr:
                log("[CONN] closed by client")
                break
            length = hdr[0]
            data = b""
            while len(data) < length:
                chunk = conn.recv(length - len(data))
                if not chunk:
                    log("[CONN] truncated")
                    break
                data += chunk
            # Suppress two kinds of per-frame spam so rare events (weapon fire,
            # object creates) are visible: 9b type-0 heartbeats, and the local
            # ship's continuous state stream [2][NID_SHIP][..] (pos/vel/orient).
            # Ship msgs are [2][NID_SHIP][subtype]: subtype 0 = per-frame pos/vel/orient
            # state (spam, suppress); subtype 2 = SHOT FIRE event (Ship::serverProcessMessage
            # FUN_00535a90 — weapon idx + target net_id + pos + orient); 1/3 = other. Keep
            # everything except the heartbeat + subtype-0 state flood so weapon fire is visible.
            is_heartbeat = (len(data) == 9 and data[0] == 0)
            is_shipstate = (len(data) >= 3 and data[0] == 0x02
                            and data[1] == cl.ship_nid and data[2] == 0x00)
            if not (is_heartbeat or is_shipstate):
                log(f"  ← msg {len(data)}b: {data.hex()} {data!r}")

            # s45: client SHOT-DETONATION report. The firing client runs its own collision
            # detection (it plays the explosion FX) and, when the shot ends, sends replicator
            # type-4 [4][shotNid]. We mirror it: destroy that shot on ALL clients so it
            # despawns at the REAL client collision (asteroid/carrier/ship, armed or unarmed).
            # Gated to live SHOT nids so a [4][shipNid] (ships also send type-4) never deletes
            # a ship. repl_destroy is idempotent, so the duplicate report from the 2nd client
            # is a harmless no-op.
            if len(data) >= 2 and data[0] == 0x04:
                try:
                    snid, _ = _read_vle(data, 1)
                except Exception:
                    snid = None
                if snid is not None and snid >= 1000:   # shot-nid range (ships are < 1000)
                    with _live_shots_lock:
                        age = _shot_spawn_t.get(snid)
                    dt = f"{time.monotonic()-age:.2f}s after spawn" if age else "untracked"
                    if _destroy_shot(snid):
                        log(f"  [combat] [4] end-of-shot nid={snid} ({dt}) -> destroyed on all")
                    else:
                        log(f"  [combat] [4] nid={snid} ({dt}) but NOT live (fallback beat it)")
                    continue

            # RAW CAPTURE (MP_DIAG): dump len + full hex + the off56 quat bytes of the
            # first few ship-state packets so we can see whether the orientation field is
            # actually changing on the wire (rot_deg=0 telemetry suggests a frozen quat).
            if is_shipstate and MP_DIAG:
                _ss_n += 1
                if _ss_n % 12 == 0 and _ss_n <= 12 * 30:   # ~every 0.5s for ~15s
                    q56 = data[56:72].hex() if len(data) >= 72 else "?"
                    log(f"  [ss] slot{cl.slot} len={len(data)} quat@56={q56} | {data.hex()}")

            # Track the ship's live transform from its per-frame state stream so a
            # spawned shot can originate at the ship (not the world origin).
            if is_shipstate:
                st = parse_ship_state(data, cl.ship_nid)
                if st:
                    ship_state = st
                    cl.last_pos = st["pos"]   # off74 world pos, for server-side hit tests
                    # DIAG (MP_DIAG): every ~40 frames dump the transform fields to see
                    # if quat changes when rotating + velocity magnitude.
                    if MP_DIAG:
                        _diag_n += 1
                        if _diag_n % 40 == 0:
                            r = lambda v: tuple(round(c, 1) for c in v)
                            log(f"  [diag] slot{cl.slot} interp={round(st['interp'],3)} "
                                f"pos={r(st['pos'])} vecC={r(st['vecC'])} "
                                f"vecD={r(st['vecD'])} quat={tuple(round(c,3) for c in st['quat'])}")
                    # MP RELAY: the raw [2][5][00] stream is client->server (runs
                    # Ship::serverProcessMessage, asserts isServer -> crashes a client).
                    # So convert it to a type-1 transform UPDATE on this client's REMOTE
                    # ship id and send THAT to the others (Ship::Deserialize, client-safe).
                    if MP_SHIPS:
                        now = time.monotonic()
                        cur = st["pos"] if MP_POS_FIELD == "official" else st["vecC"]
                        # The accurate position OTHER clients render this ship at (vecC),
                        # as opposed to last_pos=off74 which diverges. Tracers/visuals must
                        # originate here or they spawn hundreds of units off the ship (the
                        # s42 "rockets didn't render" bug).
                        cl.last_render_pos = cur
                        # s44: stash this client's primary-firing bools + aim point so the
                        # 60Hz emitter can replicate them onto its remote ship (the other
                        # player then SEES the gun fire). off74 = aim/crosshair world point.
                        if MP_FIRE_RELAY:
                            cl.fire = st.get("fire", (0, 0))
                            cl.aim_point = st["pos"]
                        # Anchor the sample-time scale to the sender's first off3 (s35
                        # known-good). The "crawl fix" (ts0=INTERP_LAG, start at 0) was tested
                        # cleanly and did NOT change the frozen-rotation symptom -> reverted.
                        if cl.ts0 is None:
                            cl.ts0 = st["interp"]
                            cl.relay_t0 = now
                        if MP_INTERP_UPSAMPLE:
                            # Buffer the sample; _interp_emitter broadcasts a smooth 60Hz
                            # interpolated stream from these (see its docstring).
                            with cl.samples_lock:
                                cl.samples.append((now, cur, st["quat"]))
                        else:
                            # Legacy 1:1 relay (no upsampling).
                            vel = (0.0, 0.0, 0.0)
                            if MP_SEND_VELOCITY and cl.prev_vecC is not None:
                                dt = now - cl.prev_t
                                if dt > 1e-4:
                                    vel = tuple((cur[i] - cl.prev_vecC[i]) / dt for i in range(3))
                            cl.prev_vecC = cur
                            cl.prev_t = now
                            if MP_SMOOTH_INTERP:
                                sample_t = cl.ts0 + (now - cl.relay_t0) - INTERP_LAG
                            else:
                                sample_t = st["interp"]   # relay sender off3 verbatim
                            fire = cl.fire if MP_FIRE_RELAY else None
                            aim  = cl.aim_point if (MP_FIRE_RELAY and MP_FIRE_AIM) else None
                            upd = repl_update_ship_transform(cl.rship, cur, st["quat"], vel,
                                                             interp=sample_t, fire=fire, aim=aim)
                            _broadcast_others(cl, upd)

                        # TELEMETRY: accumulate relay cadence stats and log a summary every
                        # MP_TELEMETRY_WINDOW samples. Reveals whether jitter is from the
                        # SEND RATE (arrival dt large/uneven), sender-clock mismatch (off3 dt
                        # vs arrival dt), or big per-sample position steps. div = |off74-vecC|.
                        if MP_TELEMETRY:
                            t = cl.tel
                            if t is None or t["arr_prev"] is None:
                                cl.tel = {"n": 0, "arr_prev": now, "off3_prev": st["interp"],
                                          "pos_prev": cur, "quat_prev": st["quat"],
                                          "arr": [], "off3": [], "step": [], "div": [], "rot": []}
                            else:
                                t["arr"].append(now - t["arr_prev"]); t["arr_prev"] = now
                                t["off3"].append(st["interp"] - t["off3_prev"]); t["off3_prev"] = st["interp"]
                                t["step"].append(math.dist(cur, t["pos_prev"])); t["pos_prev"] = cur
                                t["div"].append(math.dist(st["pos"], st["vecC"]))
                                # per-sample orientation change in degrees: 2*acos(|dot|).
                                # NOTE: the wire quats are NOT unit-normalized, so dot can be
                                # >1 and clamp to 0 (= falsely "no rotation"). Normalize both
                                # before the dot (the [emit] metric already nlerp-normalizes).
                                def _qn(q):
                                    n = math.sqrt(sum(c * c for c in q)) or 1.0
                                    return tuple(c / n for c in q)
                                qa, qb = _qn(st["quat"]), _qn(t["quat_prev"])
                                qd = abs(sum(qa[k] * qb[k] for k in range(4)))
                                t["rot"].append(math.degrees(2 * math.acos(min(1.0, qd))))
                                t["quat_prev"] = st["quat"]
                                t["n"] += 1
                                if t["n"] >= MP_TELEMETRY_WINDOW:
                                    def stat(a): return (sum(a)/len(a), min(a), max(a)) if a else (0,0,0)
                                    am = stat(t["arr"]); om = stat(t["off3"])
                                    sm = stat(t["step"]); dm = stat(t["div"]); rm = stat(t["rot"])
                                    rate = 1.0/am[0] if am[0] > 0 else 0
                                    log(f"  [tel] {cl.name} slot{cl.slot} n={t['n']} rate={rate:.0f}Hz "
                                        f"arr_dt avg/max={am[0]*1e3:.0f}/{am[2]*1e3:.0f}ms "
                                        f"pos_step avg/max={sm[0]:.1f}/{sm[2]:.1f} "
                                        f"rot_deg/samp avg/max={rm[0]:.1f}/{rm[2]:.1f} "
                                        f"off74-vecC avg/max={dm[0]:.1f}/{dm[2]:.1f}")
                                    cl.tel = None

            # SECONDARY-FIRE experiment: client sends [2][1][07] (Player op7, no payload)
            # on FireSecondary. Server-authoritative; gs_stub normally ignores it -> no
            # missile. EXPERIMENT: echo op7 back to see if the client's op7 handler
            # (FUN_0047ca90) fires the secondary locally on receipt. If a projectile
            # appears -> trivial fix; if not -> the NetPersistentShot RepObj must be
            # server-created (full build). Toggle with SECONDARY_ECHO.
            if SECONDARY_ECHO and data[:3] == bytes([0x02, cl.player_nid, 0x07]):
                echo = repl_submsg(cl.player_nid, bytes([0x07]))
                log(f"  [server][SEC] op7 secondary-fire -> echo back: {echo.hex()}")
                send_msg(conn, echo)
                continue

            # SECONDARY FIRE: the actual weapon shot-event [2][5][02] carries the muzzle
            # pos + orientation quat. Spawn a NetPersistentShot there with forward velocity
            # so a projectile renders. (specIdx -> shot-pool; 0..21 valid, iterate to match
            # the torpedo. target=-1: no lock, arena has no enemies.)
            if SECONDARY_SPAWN and data[:3] == bytes([0x02, cl.ship_nid, 0x02]):
                ev = parse_shot_event(data, cl.ship_nid)
                if ev is None:
                    log(f"  [server][SEC] shot-event parse failed: {data.hex()}")
                    continue
                pos, quat = ev["pos"], ev["quat"]
                # s42: the picked ship's OWN secondary (pool/speed/lifetime/damage),
                # not the one-torpedo-for-everyone default.
                sec = SHIP_WEAPONS.get(cl.spec, {}).get("secondary") if PER_SHIP_WEAPONS else None
                spawnable = sec is None or sec["networked"]   # Simulated (cobra beam) = no spawn
                pool   = sec["pool"]  if sec and spawnable else SHOT_SPEC_IDX
                speed  = sec["speed"] if sec else SHOT_SPEED
                ttl    = (sec["life"] + 1.0) if sec else DESTROY_SHOTS_TTL
                secdmg = min(sec["dmg"], COMBAT_SECONDARY_DMG_CAP) if sec else COMBAT_SECONDARY_DMG
                shipvel = ship_state["vecD"] if ship_state else (0.0, 0.0, 0.0)
                if SHOT_VEL_MODE == "zero":
                    vel = (0.0, 0.0, 0.0)
                elif SHOT_VEL_MODE == "shipvel":
                    mag = (shipvel[0]**2 + shipvel[1]**2 + shipvel[2]**2) ** 0.5
                    if mag > 1.0:
                        vel = tuple(c / mag * speed for c in shipvel)
                    else:                       # ~stationary -> fall back to orientation
                        vel = tuple(c * speed for c in quat_forward(quat))
                else:                           # "quat"
                    vel = tuple(c * speed for c in quat_forward(quat))
                # s62: a lock-on weapon's target (the firer's own view: an enemy rship or a turret
                # nid) rides the create so every client knows what the missile is chasing.
                tkey = _secondary_target(cl, ev["target"]) if sec and sec.get("lock") else None
                shot = repl_create_shot(shot_nid, pool, owner_nid=cl.player_nid,
                                        shooter_nid=cl.ship_nid,
                                        target_nid=_target_nid_for(tkey, cl),
                                        pos=pos, quat=quat, vel=vel, scalar=1.0)
                log(f"  [server][SEC] shot-event widx={ev['widx']} tgt={ev['target']} "
                    f"-> spawn nid={shot_nid} pool={pool} "
                    f"({sec['name'] if sec else 'default'}) dmg={secdmg:.0f} "
                    f"pos={tuple(round(c,1) for c in pos)} vel={tuple(round(c,1) for c in vel)}")
                if spawnable:
                    send_msg(conn, shot)
                # MP: replicate the shot to the OTHER clients so they SEE the projectile.
                # Translate the firer's local ids to its REMOTE ids (owner -> rplayer,
                # shooter -> rship; both objects exist on the other clients). shot_nid is
                # already globally unique (per-client 1000+slot*100 range), so reuse it as
                # the shot's net_id everywhere. target=-1 (no lock translation; arena
                # damage is server-authoritative and not simulated here anyway).
                if MP_SHIPS and spawnable and tkey is None:
                    relay = repl_create_shot(shot_nid, pool, owner_nid=cl.rplayer,
                                             shooter_nid=cl.rship, target_nid=-1,
                                             pos=pos, quat=quat, vel=vel, scalar=1.0)
                    _broadcast_others(cl, relay)
                elif MP_SHIPS and spawnable:            # s62: the victim knows itself as NID_SHIP
                    _send_others_each(cl, lambda viewer: repl_create_shot(
                        shot_nid, pool, owner_nid=cl.rplayer, shooter_nid=cl.rship,
                        target_nid=_target_nid_for(tkey, viewer),
                        pos=pos, quat=quat, vel=vel, scalar=1.0))
                    log(f"  [mp] relay shot nid={shot_nid} owner={cl.rplayer} "
                        f"shooter={cl.rship} to others")

                if spawnable:
                    # s45: track the live shot (the [4][shotNid] is only its lifetime expiry;
                    # the TTL timer is the fallback for a shot that never hits anything).
                    # s59g: registered BEFORE adjudication — an interior/short ETA timer may
                    # fire immediately and must find the shot live.
                    with _live_shots_lock:
                        _live_shots[shot_nid] = cl
                        _shot_spawn_t[shot_nid] = time.monotonic()
                    if DESTROY_SHOTS_TTL > 0:
                        threading.Timer(ttl, _destroy_shot, args=(shot_nid,)).start()

                # ── Track A: SECONDARY damage adjudication (s39/s42) ──
                # Server-authoritative DAMAGE only (a fire-time hitscan ray vs enemy ships);
                # the DESPAWN is driven separately by the client's own collision report (the
                # [4][shotNid] handler), so we no longer guess impact timing here. Arming gate:
                # a torpedo that reaches the target inside armingTime*speed hasn't armed -> it
                # phases through, so no damage (matches the engine; s45b).
                arm_range = (sec["arming"] * speed) if sec else 0.0
                if COMBAT_ENABLED and spawnable and SECONDARY_SIM and not COMBAT_SELF_TEST:
                    # s62: fly it — impact, arming, splash and carrier damage are decided when the
                    # simulated shot actually reaches something (_secondary_sim_loop).
                    _secondary_launch(shot_nid, cl, sec, pos, vel, pool=pool, quat=quat,
                                      target=tkey)
                elif COMBAT_ENABLED and spawnable:
                    if COMBAT_SELF_TEST:
                        apply_damage(cl, COMBAT_TEST_DMG, pos, attacker=cl)
                    else:
                        tgt, hitdist = _combat_nearest_hit(cl, pos, vel)
                        if tgt is not None and hitdist >= arm_range:
                            apply_damage(tgt, secdmg, tgt.last_pos, attacker=cl)
                            log(f"  [combat] {cl.name} secondary ARMED hit {tgt.name} "
                                f"@ {hitdist:.0f}u")
                            if SHOT_DESPAWN_AT_ETA and speed:
                                # s59d/e: detonate (op1 impact FX) + remove when it arrives
                                threading.Timer(hitdist / speed, _detonate_shot,
                                                args=(shot_nid,)).start()
                        elif tgt is not None:
                            log(f"  [combat] {cl.name} secondary UNARMED (no dmg) {tgt.name} "
                                f"@ {hitdist:.0f}u (< {arm_range:.0f})")
                        elif sec and "torpedo" in sec["name"]:
                            # s59: nothing in the way -> does the TORPEDO reach the enemy
                            # carrier? Only bomber torpedoes (2,000,000 raw) hurt the
                            # 30,000,000 hull — rockets/missiles never did in the original.
                            _combat_hit_carrier(cl, pos, vel, sec["dmg"], sec["arming"],
                                                shot_nid=shot_nid, speed=speed)

                shot_nid += 1
                continue

            # PRIMARY FIRE: hitscan burst [2][shipNid][01] (client-predicted gun). gs_stub
            # adjudicates it server-side (Track A combat): the burst carries per-bullet firing
            # DIRECTIONS, so ray-cast each from the shooter's tracked position and damage any
            # enemy in the line of fire. (Not relayed as visible tracers — the victim gets the
            # op3 hit FX from apply_damage; the visible gun fire is the s44 firing-state relay.)
            # PRIMARY FIRE: [2][victimShipNid][01][burst]. ★s41d: the client already did the
            # hitscan — the NID is the ENEMY SHIP IT HIT (that victim's rship as this shooter
            # sees it, e.g. 11/13). So we don't ray-cast; we map the nid -> victim and apply
            # damage directly (client detects the hit, server adjudicates the damage = standard
            # hitscan model). nid = our own ship(5) / player(1) / unknown -> not a tracked enemy
            # -> fall through so Player messages ([2][1][..]) still route correctly.
            # s47: the client reports the hit on the TURRET's nid ([2][turret_nid][02],
            # Turret::serverProcessMessage op2 = FUN_0042fbb0) — names the exact turret the
            # player is shooting. The nid is a VARINT (turret nids 700+ are multi-byte, e.g.
            # 731 = 0xdb 0x05), so decode it; data[1] alone is just the first varint byte.
            _tnid = _tturop = None
            if COMBAT_ENABLED and SPAWN_TURRETS and len(data) >= 4 and data[0] == 0x02:
                try:
                    _tnid, _toff = _read_vle(data, 1)
                    _tturop = data[_toff]
                except Exception:
                    _tnid = None
            if _tnid in TURRETS and _tturop == 0x02:
                tnid = _tnid
                _hit_turret(tnid, cl, _primary_damage(cl, parse_primary_burst(data, tnid, op=0x02)))
                continue
            # s59d: gun hits on a live SHOT — [2][shotNid][00][burst] (NetPersistentShot::
            # serverProcessMessage op0 -> the same FUN_0042fbb0 burst handler). Shoot-down.
            if _tnid is not None and _tnid >= 1000 and _tturop == 0x00:
                with _live_shots_lock:
                    is_live = _tnid in _live_shots
                if is_live:
                    _hit_shot(_tnid, cl,
                              _primary_damage(cl, parse_primary_burst(data, _tnid, op=0x00)))
                    continue

            # 2026-12-01: COLLISION DAMAGE. The owning client computes its own ship's collision
            # damage (Ship collision handler FUN_005353e0, local ship only: speed x closing factor
            # x 4.0 vs rocks/carriers, x 1.0 vs ships, which also damages the other ship) and
            # reports it as Ship op1 damage records with weaponSpecIdx = 0xFFFFFFFF, instigator
            # and team -1 (bullets carry a real pool idx). Retail serverProcessMessage op1
            # (FUN_0042fbb0) feeds each record to takeDamage. Before this, records aimed at the
            # sender's OWN ship were dropped and a ram on an enemy counted as a gun hit.
            if COLLISION_DAMAGE and COMBAT_ENABLED and len(data) >= 4 and data[0] == 0x02 \
                    and data[2] == 0x01:
                coll = _collision_damage(parse_primary_burst(data, data[1]))
                if coll is not None:
                    if data[1] == cl.ship_nid:
                        victim = cl
                    else:
                        with _clients_lock:
                            victim = next((c for c in _clients if c.rship == data[1] and c is not cl
                                           and c.alive and c.deployed), None)
                    if victim is not None and coll > 0.0:
                        log(f"  [combat] collision {victim.name} -{coll:.0f}"
                            f"{'' if victim is cl else f' (rammed by {cl.name})'}")
                        apply_damage(victim, coll, victim.last_pos or (0.0, 0.0, 0.0))
                    continue

            if COMBAT_ENABLED and len(data) >= 3 and data[0] == 0x02 and data[2] == 0x01:
                # s42b: real per-bullet damage = POOL_DMG[widx] (weapon spec by the burst's own
                # weaponSpecIdx), scaled for the high msg rate (~20 hit-msgs/s on-target).
                burst = parse_primary_burst(data, data[1])
                with _clients_lock:
                    victim = next((c for c in _clients if c.rship == data[1] and c is not cl
                                   and c.alive and c.deployed), None)
                if victim is not None:
                    bdmg = _primary_damage(cl, burst, target_hp=victim.hp)
                    # (s44: the gun fire the victim SEES is driven by the firing-state relay
                    # in the transform emitter — MP_FIRE_RELAY; this is purely damage adjud.)
                    apply_damage(victim, bdmg, victim.last_pos or (0.0, 0.0, 0.0),
                                 attacker=cl)
                    if COMBAT_DIAG and (time.monotonic() - cl.last_diag_t) > 1.0:
                        cl.last_diag_t = time.monotonic()
                        log(f"  [combat] {cl.name} primary hit {victim.name} "
                            f"(nid {data[1]}, hp {victim.hp:.0f}/{victim.max_hp:.0f})")
                    continue

            # s68: lobby veto — Player message type 1 [2][player][1][kind] (Player::sendVeto 0x477b90)
            if len(data) >= 4 and data[0] == 0x02 and data[1] == cl.player_nid and data[2] == 0x01:
                _lobby_veto(cl, data[3])
                continue

            # s65: chat — Player message type 2/3 [2][player][2|3][len][text] -> relay SMT_Chat.
            if CHAT_RELAY and len(data) >= 4 and data[0] == 0x02 and data[1] == cl.player_nid \
                    and data[2] in (0x02, 0x03):
                chat = parse_player_chat(data, cl.player_nid)
                if chat is not None:
                    _relay_chat(cl, chat[1], team_only=(chat[0] == CHAT_TEAM_TYPE))
                    continue

            # s74: trigger — Player message type 7, no payload (rocket remote detonation).
            if data[:3] == bytes([0x02, cl.player_nid, 0x07]):
                _trigger_detonate(cl)
                continue

            # READY pressed: [2][1][4][on]. s68: counts toward the shared lobby start (ready share
            # > 0.59 or the lobby timer), or joins a match that is already running.
            if data[:3] == bytes([0x02, cl.player_nid, 0x04]):
                _player_ready(cl, data[3] if len(data) > 3 else 1)

            # Ship spawn request: [2][1][0][shiptype...]. Player picked a ship in
            # the hangar -> respond with op2 NATIVE deploy (engine's own
            # FUN_00412a00 builds the ship incl. cockpit, unlike raw Ship create
            # which left ship+0x5c null). Preconditions met here: op0 set local
            # (player+0x46), team-assign set carrier bind (player+0x64).
            elif data[:3] == bytes([0x02, cl.player_nid, 0x00]):
                # NATURAL PICK: client ran localPlayerSelectShip() (registered the
                # launch callback @HumanUI+0x20c) and is requesting deployment. Now
                # the server spawns the ship -> the callback fires -> we launch out.
                log(f"  [server] SHIP-REQUEST (natural pick) received: {data.hex()}")
                # The client's pick is in the message: [2][1][0][len][spec_id...].
                # Honor it so the spawned ship matches what the user chose (was
                # always hardcoded to SHIP_SPEC -> everyone got the Mamba).
                picked = SHIP_SPEC
                if len(data) > 4:
                    slen = data[3]
                    if 0 < slen <= len(data) - 4:
                        try:
                            picked = data[4:4 + slen].decode("ascii")
                        except UnicodeDecodeError:
                            picked = SHIP_SPEC
                log(f"  [server] requested spec = {picked!r}")
                cl.spec = picked
                cl.upgrade_mults = _upgrade_mults(cl)          # s70: the owner's upgrades for this ship
                ups = {upgrades.name(b): round(m, 2) for b, m in cl.upgrade_mults.items() if m != 1.0}
                if ups:
                    log(f"  [upgrades] {cl.name} {picked}: {ups}")
                # HP from the picked ship (× the Shielding upgrade)
                cl.max_hp = SHIP_HP.get(cl.spec, DEFAULT_HP) * cl.upgrade_mults.get(0x004, 1.0)
                cl.hp = cl.max_hp
                cl.hp_synced = None          # s58: fresh ship = full health on every client
                cl.last_damage_t = 0.0
                # spawn point = this client's carrier + its assigned launch tube
                cl.spawn_pos = _frame(cl.carrier_idx).to_world(CARRIER_TUBES[cl.tube])
                # s48: reset cached world pos to the (safe) spawn so the turret AI doesn't keep
                # hitting the STALE death-spot position (which was near the enemy carrier) and
                # instakill the player before their first post-respawn state update arrives.
                cl.last_render_pos = cl.spawn_pos
                cl.last_pos = cl.spawn_pos

                if WAVE_SPAWN:
                    # ★s54: WAVE-BATCHED launch with a REAL countdown. The "Launching in N"
                    # overlay only shows while the player is sitting in their ship in the tube
                    # (the ship must exist for the launch-wait camera/UI to engage — GUI finding:
                    # deferring the whole ship to the boundary = 15s of bare map view, overlay
                    # only popping up at 0). So: spawn the ship DOCKED in the tube NOW + send the
                    # countdown (player+0x50), then FIRE the tube (3->1) at the wave boundary.
                    secs = _secs_to_next_wave()
                    cl.deployed = True
                    cl.deploy_t = time.monotonic()
                    spawn_ship_in_tube(conn, cl.ship_nid, picked, cl.player_nid, cl.spawn_pos,
                                       cfg=_ship_cfg(cl), orient=_spawn_orient(cl))
                    if MP_SHIPS:
                        _broadcast_others(cl, _remote_ship_msg(cl))
                        log(f"  [mp] broadcast remote ship rnid={cl.rship} ({cl.name!r}) to others")
                    if OP2_ON_REQUEST:
                        dep = repl_submsg(cl.player_nid, player_deploy_ship(
                            spec_idx=0, owner_nid=cl.player_nid, carrier_idx=cl.carrier_idx))
                        log(f"  [server][DEPLOY] op2 native deploy -> {dep.hex()}")
                        send_msg(conn, dep)
                    send_msg(conn, repl_player_launch_time(cl.player_nid, secs))
                    log(f"  [server][WAVE] {cl.name!r} in tube ({picked!r}); launch in {secs:.1f}s "
                        f"(player+0x50 countdown sent)")
                    def _wave_fire(c=cl, sp=picked, gen=cl.life_gen):
                        try:
                            if gen != c.life_gen or not c.deployed:
                                return                   # s64: a rematch reset took the ship
                            fire_launch_tube(c.conn, c.ship_nid, sp, c.player_nid, c.spawn_pos,
                                             cfg=_ship_cfg(c), orient=_spawn_orient(c))
                            log(f"  [server][WAVE] {c.name!r} TUBE FIRED (wave)")
                        except Exception as e:
                            log(f"  [server][WAVE] fire {c.name!r} failed: {e}")
                    threading.Timer(secs, _wave_fire).start()
                else:
                    # Legacy: instant launch on pick (no countdown).
                    cl.deployed = True
                    cl.deploy_t = time.monotonic()
                    if MP_SHIPS:
                        _broadcast_others(cl, _remote_ship_msg(cl))
                        log(f"  [mp] broadcast remote ship rnid={cl.rship} ({cl.name!r}) to others")
                    if OP2_ON_REQUEST:
                        dep = repl_submsg(cl.player_nid, player_deploy_ship(
                            spec_idx=0, owner_nid=cl.player_nid, carrier_idx=cl.carrier_idx))
                        log(f"  [server][DEPLOY] op2 native deploy -> {dep.hex()}")
                        send_msg(conn, dep)
                    if SPAWN_ON_REQUEST:
                        time.sleep(0.3)
                        if LAUNCH_SEQ:
                            send_launch_sequence(conn, cl.ship_nid, picked, cl.player_nid,
                                                 cl.spawn_pos, cfg=_ship_cfg(cl),
                                                 orient=_spawn_orient(cl))
                        else:
                            ship = repl_create_ship(cl.ship_nid, spec_name=picked,
                                                    owner_nid=cl.player_nid,
                                                    ship_state=SHIP_STATE, pos=cl.spawn_pos,
                                                    cfg=_ship_cfg(cl), orient=_spawn_orient(cl))
                            log(f"  [server] spawning local Ship net_id={cl.ship_nid} "
                                f"({picked!r}) state={SHIP_STATE}: {ship.hex()}")
                            send_msg(conn, ship)
                # ★2026-06-02 s2: op3 = Player::HandleSubMsgClient case 3 ->
                # FUN_0042fcd0: if local (player+0x46) calls HumanUI vtable[0x40]
                # (=0x4512a0, the close-hangar/launch transition -> flip +0x7f to
                # FLYING + eject), unlinks pending-spawn node player+0x5c, resets
                # launch timer player+0x50. Wire = [2][1][3] (no payload). This is
                # the launch-out trigger gs_stub was missing ("Launching in 0" stall).
                if OP3_LAUNCH and not LAUNCH_SEQ:
                    # non-LAUNCH_SEQ single-create path; LAUNCH_SEQ sends op3 itself
                    # (correctly timed right after the LAUNCHING push).
                    time.sleep(0.4)
                    launch = repl_submsg(cl.player_nid, bytes([0x03]))
                    log(f"  [server] op3 LAUNCH (-> vtable[0x40] close-hangar/FLYING): {launch.hex()}")
                    send_msg(conn, launch)
    except Exception as e:
        log(f"[CONN] error: {e}")
    finally:
        cl.alive = False
        with _clients_lock:
            if cl in _clients:
                _clients.remove(cl)
            _used_slots.discard(cl.slot)   # free the slot for reuse
            empty = not any(not c.is_dummy for c in _clients)   # s66: dummies don't count
        with _kill_log_lock:
            _kill_log.forget(cl)           # s63: no kill credit to / from a player who left
        _note_leaver(cl)                   # s72: their counters still go in the match record
        if not empty:
            _broadcast_scoreboard()        # s63: drop the leaver's Tab row for everyone else
        # If this client was carrying a flag, hand it off: drop it where they were so
        # the state machine can return/re-grab it (else it'd stay "carried" by a ghost).
        for fr in _flags_rt.values():
            if fr.carrier is cl:
                fr.state, fr.carrier, fr.drop_t = "dropped", None, time.monotonic()
        if empty and SPAWN_FLAGS:
            _reset_flags()             # fresh match next time -> flags home, score 0
        if empty:
            _abandon_match_record()    # s72: close the match row (no winner, no Cred)
            _reset_carriers()          # s59: carriers + turrets back to full for the next match
            _lobby_reset_empty()       # s68: next arrival starts a fresh lobby
        if DESTROY_ON_DISCONNECT:
            # s42: drop the leaver's objects on the remaining clients (ship first,
            # then player — the ship references its owner).
            if cl.deployed:
                _broadcast_others(cl, repl_destroy(cl.rship))
            _broadcast_others(cl, repl_destroy(cl.rplayer))
            log(f"  [mp] leaver cleanup: destroyed rship={cl.rship} rplayer={cl.rplayer} on others")
        log(f"[mp] client slot={cl.slot} disconnected (remaining={len(_clients)})")
        conn.close()
        log(f"[CONN] {addr} done")

# ── s72: ADMIN CONTROL — live match control + monitoring API (gs_admin.py, docs/ADMIN_API.md) ──
# gs_admin serves a token-protected JSON API on 127.0.0.1:CONTROL_PORT (ubernet_stub's /api/v1
# proxies to it) whose handlers act on this module: match start/end/lobby, scores, player HP /
# stats / kick, target dummies, whitelisted config and an in-place restart. The port is published
# in the status file. MB_CONFIG_OVERRIDES (JSON) re-applies settings changed through the API when
# /restart re-executes this process.
CONTROL_PORT = int(os.environ.get("MB_CONTROL_PORT", str(GAMESERVER_PORT + 1000)))   # 0 = off
_control_port_live = None      # the port actually serving (None = off or failed to bind)

def _admin_boot():
    """main(): config overrides from a /restart, stale match rows, then the control API."""
    global _control_port_live
    try:
        import gs_admin
    except Exception as e:
        log(f"[admin] control API unavailable: {e}")
        return
    mod = sys.modules[__name__]
    for name, value in gs_admin.apply_boot_overrides(mod).items():
        log(f"[admin] config override {name} = {value!r}")
    try:
        n = STORE.abandon_open_matches(MATCH_REGION)
        if n:
            log(f"[stats] closed {n} match record(s) a previous run left open")
    except Exception as e:
        log(f"[stats] can't close stale match records: {e}")
    if CONTROL_PORT:
        try:
            gs_admin.start(mod, CONTROL_PORT)
            _control_port_live = CONTROL_PORT
            log(f"[*] admin control API on 127.0.0.1:{CONTROL_PORT} (token: MB_ADMIN_TOKEN or admin.token)")
        except Exception as e:
            log(f"[admin] control API failed to start on :{CONTROL_PORT}: {e}")

# ── s71: live status file (launcher server list + server manager) ───────────────────────────
# Every STATUS_PERIOD s this server writes {port, mode, level, phase, players, updated} to
# $MB_DATA_DIR/status/gs_<port>.json (atomic replace). ubernet_stub's GET /launcher/info serves
# the files to player launchers; a file older than ~10 s means the server is down.
# MB_STATUS_FILE overrides the path; "0" turns it off.
STATUS_FILE   = os.environ.get("MB_STATUS_FILE", os.path.join(_DATA_DIR, "status", f"gs_{GAMESERVER_PORT}.json"))
STATUS_PERIOD = 2.0
_PHASE_NAMES  = {PHASE_LOBBY: "Lobby", PHASE_MATCH: "Match", PHASE_POST: "Post-match"}

def _status_snapshot():
    with _clients_lock:
        humans = [c for c in _clients if not c.is_dummy]
    mode, level = _built
    return {"port": GAMESERVER_PORT, "mode": mode, "mode_name": _mode_name(mode),
            "level": _level_name(level), "phase": _PHASE_NAMES.get(_phase, str(_phase)),
            "players": [c.name for c in humans], "player_ids": [c.player_id for c in humans],
            "pid": os.getpid(), "control_port": _control_port_live, "updated": time.time()}

def _status_loop():
    last_err = None
    while True:
        try:
            os.makedirs(os.path.dirname(STATUS_FILE) or ".", exist_ok=True)
            tmp = STATUS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(_status_snapshot(), fh)
            os.replace(tmp, STATUS_FILE)
            last_err = None
        except Exception as e:
            if str(e) != last_err:
                log(f"[status] can't write {STATUS_FILE}: {e}")
                last_err = str(e)
        time.sleep(STATUS_PERIOD)

def main():
    restarted = os.environ.get("MB_GS_RESTARTED") == "1"    # s72: an admin /restart keeps the log
    with open(LOG, "a" if restarted else "w") as f:
        f.write(f"# gs_stub {'re' if restarted else ''}started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    _admin_boot()                  # s72: before anything reads the boot-only settings

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", GAMESERVER_PORT))
    s.listen(5)
    if STATUS_FILE not in ("", "0"):
        threading.Thread(target=_status_loop, daemon=True).start()
    log(f"[*] Game server stub listening on :{GAMESERVER_PORT}  "
        f"[GAME_MODE={GAME_MODE} {_mode_name(GAME_MODE)}, level {_level_name(INITIAL_LEVEL)}]")
    threading.Thread(target=_lobby_loop, daemon=True).start()
    log(f"[*] lobby: {LOBBY_SECS:g}s, starts when >{lobby_vote.READY_FRACTION:g} ready; vetoes "
        f"{'on' if LOBBY_VOTE else 'off'} (modes {', '.join(_mode_name(m) for m in _vote.modes)}; "
        f"levels {', '.join(lv['name'] for lv in LEVELS)}), rotate after a match "
        f"{'on' if ROTATE_ON_REMATCH else 'off'}")

    if TARGET_DUMMIES and MULTIPLAYER and MP_SHIPS and MP_INTERP_UPSAMPLE:
        _spawn_target_dummies()
        threading.Thread(target=_dummy_loop, daemon=True).start()

    if MP_INTERP_UPSAMPLE:
        threading.Thread(target=_interp_emitter, daemon=True).start()
        log(f"[*] interp upsampler @ {MP_UPSAMPLE_HZ}Hz, delay {int(INTERP_DELAY*1000)}ms")

    if SECONDARY_SIM and COMBAT_ENABLED:
        threading.Thread(target=_secondary_sim_loop, daemon=True).start()
        log(f"[*] secondary sim: torpedoes/rockets/missiles flown @ {SECONDARY_SIM_HZ:g}Hz, "
            f"ship hit pad +{SECONDARY_HIT_PAD:g}u, homing {MISSILE_TURN_HZ:g} ticks/s, "
            f"course updates {MISSILE_UPDATE_HZ:g}Hz, direct cap "
            f"{'none (retail)' if SECONDARY_DIRECT_CAP <= 0 else f'{SECONDARY_DIRECT_CAP:g}'}")

    if SPAWN_TURRETS and TURRET_OFFENSIVE:
        threading.Thread(target=_turret_ai_loop, daemon=True).start()
        if TURRET_PROJECTILES:
            threading.Thread(target=_turret_round_loop, daemon=True).start()
            log("[*] turret rounds: projectiles @ %gHz, lead %s, %s; hull radii for %d ships +%gu"
                % (TURRET_ROUND_HZ, "on" if TURRET_LEAD else "off",
                   ", ".join("%s %gu/s x%d every %gs reach %gu"
                             % ("mg" if k == TURRET_TYPE_HEAVY else "laser", w["speed"],
                                w["count"], w["period"], w["speed"] * w["life"])
                             for k, w in TURRET_WEAPONS.items()),
                   len(SHIP_HIT_RADII), TURRET_ROUND_HIT_PAD))
        log(f"[*] {_carrier_mesh_status}")
        log(f"[*] turret AI: {len(TURRETS)} turrets, range {TURRET_RANGE:.0f}, "
            f"{TURRET_DPS:.0f}/{TURRET_DPS_HANGAR:.0f} dps mg/laser, aim {TURRET_AIM_PERIOD}s")

    while True:
        try:
            conn, addr = s.accept()
            threading.Thread(target=handle, args=(conn, addr), daemon=True).start()
        except KeyboardInterrupt:
            log("[*] Shutting down.")
            break

if __name__ == "__main__":
    main()

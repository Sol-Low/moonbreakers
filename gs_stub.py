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
import socket, threading, struct, time, sys, os, json, glob

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gs_stub.log")

def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

def send_msg(conn, payload: bytes):
    """Send a length-prefixed message."""
    msg = bytes([len(payload)]) + payload
    log(f"  → send {len(msg)}b: {msg.hex()} {msg!r}")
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
    """Carrier create (obj_type=3). Carrier::Deserialize (retail vtable[5]=
    FUN_00405bc0) wire format, decoded 2026-05-30:
      [1B dirty][zz team_idx][7x4B floats = pos(3) + orient(4)]
      (the dirty&1 trailing field omitted since dirty=0)
    On create it calls FUN_00405650(this, world+0xf8[team_idx], &pos, &orient)
    -> reads world+0xf8[team_idx]. PROBE: if world+0xf8 is empty/null on the
    client (our static analysis says nothing populates it client-side), this
    derefs into nothing -> crash. The crash addr (logged by the game's own SEH
    handler) confirms slots absent AND lets us read the DEBUG world+0xf8 offset
    (retail->debug structs are ~+0x18 shifted)."""
    payload = bytes([0x00])          # dirty flags = 0
    payload += zigzag(team_idx)       # team/slot index into world+0xf8
    for f in pos:
        payload += struct.pack("<f", f)
    for f in orient:
        payload += struct.pack("<f", f)
    return vle(1) + vle(net_id) + vle(OBJ_CARRIER) + payload

# --- Per-ship wire-config table -------------------------------------------------
# The 10 config floats (ship+0x424..0x448) are authoritative from gs_stub. Only 3
# differ per ship and matter for feel: maxSpeed (0x424 throttle cap + launch fling),
# afterBurnerTankSize (0x42c AB fuel), afterBurnerRechargeRate (0x43c refill). The
# rest are safe constants (launch scalars + no-upgrade weapon mults = 1.0).
#   cfg = [maxSpeed, 1.0, abTank, 1.0, 1.0, 1.0, abRecharge, 1.0, 1.0, 1.0]
# DEFAULT_CFG = Mamba (fallback for unknown specs). SHIP_CFG keyed by json config.ID.
DEFAULT_CFG = [108.0, 1.0, 30.0, 1.0, 1.0, 1.0, 1.3, 1.0, 1.0, 1.0]
SPECS_DIR = "/home/sol/.local/share/Steam/steamapps/common/Moon Breakers/media/roids/specs/ships"

def _load_ship_cfg(specs_dir=SPECS_DIR):
    """Scan *_government.json for config.ID + config.controlSpec, read each control
    json for maxSpeed / afterBurnerTankSize / afterBurnerRechargeRate, and build the
    {config.ID: [10 cfg floats]} table. Any unreadable spec is skipped (falls back to
    DEFAULT_CFG at lookup time). Temporary baseline = the ships' own stock stats."""
    table = {}
    for gov in glob.glob(os.path.join(specs_dir, "*_government.json")):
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
            cfg = [
                float(c.get("maxSpeed", 108)), 1.0,
                float(c.get("afterBurnerTankSize", 30)), 1.0, 1.0, 1.0,
                float(c.get("afterBurnerRechargeRate", 1.3)), 1.0, 1.0, 1.0,
            ]
            table[ship_id] = cfg
        except Exception as e:
            print(f"[cfg] skip {os.path.basename(gov)}: {e}")
    print(f"[cfg] loaded per-ship stats for {len(table)} ships")
    return table

SHIP_CFG = _load_ship_cfg()

def repl_create_ship(net_id, spec_name="mamba", owner_nid=1, ship_state=0):
    """Ship create (obj_type=4) — spawn the local player's flyable ship.
    Client Ship::Deserialize (debug FUN_00533380) first-time read order:
      [VLE dirty][VLE spec_len][spec][VLE owner_nid+1][10x4B config floats]
      (if dirty&0x10) 3x4B pos ; (if dirty&0x40) 4x4B vel ; <bind: FUN_0052f840>
      (if dirty&0x1)  1B -> ship+0xf8 (launch-state enum)
    dirty=0 skips everything past the config floats (the OLD behavior: ship is born
    inert at state 0 -> "Launching in 0" forever). ship_state!=0 sets dirty bit 0x1
    and appends ONE trailing byte = ship+0xf8 (1=FLYING) so the ship launches.
    owner_nid+1 -> FUN_004e9540(owner_nid) -> Player; an owner == LOCAL player makes
    this the local/followed ship. spec_name is the json config.ID (e.g. LT_FTR_1_GOV)."""
    nb = spec_name.encode()
    dirty = 0x01 if ship_state else 0x00
    p = vle(1) + vle(net_id) + vle(OBJ_SHIP)
    p += bytes([dirty])              # dirty flags (0x01 -> trailing ship+0xf8 byte)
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
    #   0x428 launch velocity scalar                     -> 1.0  (fling vel = 0x424*0x428;
    #         with 0x424=108 keep this 1.0 so fling stays ~108, not 108*108=runaway)
    #   0x42c afterBurnerTankSize -> current AB fuel 0x3d8 at bind -> 30  (was 0 = no AB)
    #   0x430 launch-progress clamp max                  -> 1.0
    #   0x434 launch-progress rate                       -> 1.0
    #   0x438 gun mount multiplier (FUN_0056ffe0 +0x18)  -> 1.0
    #   0x43c afterBurnerRechargeRate                     -> 1.3  (AB fuel recharge: tick
    #         FUN_00531590 does fuel(0x3d8)+=dt*0x43c after cfg+0x94=5s delay. Was 0 = no
    #         recharge. winedbg confirms fuel=tank=30 at spawn, so AB has fuel; this just
    #         restores refill after use.)
    #   0x440 rocket mount mult, cfg-flag 0x80           -> 1.0
    #   0x444 rocket mount mult, cfg-flag 0x100          -> 1.0
    #   0x448 weapon mult (default/both)                 -> 1.0
    # Launch math (FUN_00531590 state 2): ship+0xfc = 550 / (0x424*0x428*K) + gametime,
    # tube velocity (FUN_00531350 state 3) = 0x424*0x428 forward. BOTH require 0x424,
    # 0x428 != 0 (zeros = NaN launch time + no tube motion = the "stuck in hangar" bug).
    # Per-ship values pulled from each ship's controlSpec json (SHIP_CFG); the rest are
    # safe constants (launch scalars + no-upgrade weapon mults = 1.0).
    cfg = SHIP_CFG.get(spec_name, DEFAULT_CFG)
    p += struct.pack("<10f", *cfg)
    if ship_state:
        p += bytes([ship_state & 0xFF])   # ship+0xf8 launch-state (dirty 0x1)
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

def parse_ship_state(data):
    """Parse a client->server ship-state stream msg [2][NID_SHIP=5][00][...] (86 bytes),
    reversed from Ship state reader FUN_00533c10. Returns a dict of the fields we need
    to spawn a shot at the ship. Byte layout (after the 3-byte header):
      off3  f32 A          off7  bool       off8  f32 B
      off12 quat? 4f (block A, set via FUN_00536580)   off28 f32=1.0
      off32 vec3 C (FUN_00536d90)   off44 vec3 D (FUN_00536d60, ~velocity)
      off56 quat E 4f (FUN_00536d30, orientation)   off72 2 bools
      off74 vec3 @ship+0x16c  (direct position field)
    vec C and the off74 vec are both large (position-like); off74 = ship+0x16c is the
    likely authoritative position. Returns None if too short."""
    if len(data) < 86 or data[:3] != bytes([0x02, NID_SHIP, 0x00]):
        return None
    f = lambda off: struct.unpack_from("<f", data, off)[0]
    vec = lambda off: (f(off), f(off + 4), f(off + 8))
    return {
        "vecC": vec(32),                       # large; pos candidate / state pos
        "vecD": vec(44),                       # medium; ~velocity
        "quat": (f(56), f(60), f(64), f(68)),  # unit orientation quat
        "pos":  vec(74),                       # ship+0x16c, primary position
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

def parse_shot_event(data):
    """Parse a client->server Ship SHOT-EVENT [2][NID_SHIP=5][02][...] (the ACTUAL
    weapon fire, incl. torpedo). Reversed from Ship::serverProcessMessage subtype 2
    = FUN_00535a90: [zz weaponIdx][zz targetNid, -1=none][3f pos][4f quat]. The fire
    message carries the muzzle position + orientation, so we can spawn a projectile
    right here. (op7 [2][1][07] is only the fire-REQUEST, spammed during cooldown.)"""
    if len(data) < 5 or data[:3] != bytes([0x02, NID_SHIP, 0x02]):
        return None
    off = 3
    widx, off = _read_zz(data, off)
    tgt, off = _read_zz(data, off)
    if len(data) < off + 28:
        return None
    pos = struct.unpack_from("<3f", data, off); off += 12
    quat = struct.unpack_from("<4f", data, off)
    return {"widx": widx, "target": tgt, "pos": pos, "quat": quat}

def quat_forward(q):
    """Forward (local +Z) world vector from quat. Stream order assumed (w,x,y,z) since
    the largest component (~0.918) is first. Convention is a guess -> tune via testing."""
    w, x, y, z = q
    fx = 2.0 * (x * z + w * y)
    fy = 2.0 * (y * z - w * x)
    fz = 1.0 - 2.0 * (x * x + y * y)
    return (fx, fy, fz)

def player_deploy_ship(spec_idx=0, pos=(0.0, 0.0, 0.0), owner_nid=1,
                       carrier_idx=0, flag=0):
    """Player sub-message opcode 2 = SHIP DEPLOY (launch from hangar).
    Decoded 2026-05-30 (retail Player::HandleSubMsgClient FUN_0042ffc0 case2 →
    FUN_00412a70). Sub-payload after the opcode byte:
      [VLE spec_idx][4B px][4B py][4B pz][zz owner_nid][zz carrier_idx][4B flag]
    Deploy fires only if player+0x46 (local, set by op0) && player+0x64 (carrier
    bind, set by localPlayerTeamAssigned — CONFIRMED fired). spec_idx→world+0x190
    ship-spec table; owner_nid→replicator lookup; carrier_idx→world+0xf8."""
    p = bytes([0x02])                 # opcode 2 = deploy
    p += vle(spec_idx)                # ship-spec index (world+0x190[spec_idx])
    for f in pos:
        p += struct.pack("<f", f)     # spawn transform vec3
    p += zigzag(owner_nid)            # owner player net_id
    p += zigzag(carrier_idx)          # carrier slot in world+0xf8
    p += struct.pack("<I", flag & 0xFFFFFFFF)
    return p

def repl_mco_state(net_id, state, idx=0, map_type=0, winner=-1,
                   team1=0, team2=0, timer=300.0):
    """Replicator type-2 sub-message → MCO::HandleSubMsgClient (0x42c2e0).
    Opcode 0 = world-state. Fields match serializer FUN_0042bfd0:
      [op=0][state→+0x11c][idx→+0x108][map→+0x114][zigzag winner→+0x130]
      [team1→+0x124][team2→+0x128][float32 timer→+0x120]
    On state change (old!=new): fires (RoidsWorld+0xf0)->vtable[0x2c](old,new)
    = client match transition (leave black screen). NOTE: +0xf0 may be null
    on client (ctor sets param_1[0x3c]=0); if so callback is skipped."""
    payload = bytes([0x00, state & 0xFF, idx & 0xFF, map_type & 0xFF])
    payload += zigzag(winner)
    payload += bytes([team1 & 0xFF, team2 & 0xFF])
    payload += struct.pack("<f", timer)
    return vle(2) + vle(net_id) + payload

# Object type IDs (createObject factory FUN_004363a0):
#   0=MCO  1=Player  2=Rock  3=Carrier  4=Ship  5=Shot  6=Turret  7=Flag  8=Skybox
OBJ_MCO, OBJ_PLAYER, OBJ_ROCK, OBJ_CARRIER = 0, 1, 2, 3
OBJ_SHIP, OBJ_SHOT, OBJ_TURRET, OBJ_FLAG, OBJ_SKYBOX = 4, 5, 6, 7, 8

# Replicator net_id assignments (direct index into objects vector, FUN_004ead90)
NID_MCO     = 0   # MasterControlObject (world state holder)
NID_PLAYER  = 1   # roids::Player
NID_SKYBOX  = 2   # Skybox (zero-state visual; black→stars test)
NID_CARRIER = 3   # Carrier (world+0xf8 probe)
NID_SHIP    = 5   # Ship (local player's flyable ship)
NID_CARRIER2 = 4  # second (pirate) Carrier, team_idx 1

# ★2026-06-03 s15: spawn the enemy PIRATE carrier (team 1). The carrier's faction
# comes from world+0xf8[team_idx]; the MCO state's team2 byte (+0x128) sets team-2's
# faction (government=0, pirates=1 per the adjacent faction strings @0x915810/1c).
PIRATE_CARRIER     = True
PIRATE_CARRIER_POS = (0.0, 0.0, 3000.0)  # offset from the gov carrier; tune to taste
TEAM1_FACTION      = 0   # government
TEAM2_FACTION      = 1   # pirates

# Experimental: replicate a Carrier after match entry to probe world+0xf8.
CARRIER_PROBE = True
# Experimental: assign local Player to the carrier (Player Deserialize bit 0x2).
CARRIER_ASSIGN = True
# Experimental: step through Lobby(2) before Match(3) so the HumanUI builds the
# lobby/ship-select UI (createLobby/showShipSelect) instead of being skipped.
LOBBY_FIRST = True
# Stay in the Lobby phase (don't transition to Match) so the ship-select menu
# stays on screen for the user to interact with.
SEND_MATCH = False
# Local player's display name (shown in the lobby roster + in-match).
# Should match the UberNet identity in ubernet_stub.py (UberName/DisplayName,
# currently "Player1"); the gs login ticket carries no identity ("gameticket123"),
# so the two are kept in sync manually.
PLAYER_NAME = "Player1"
# Ship spec key (= json config.ID = ShipSpec+0x80; winedbg 2026-06-02). Verbatim
# wire key looked up by FUN_004f0d10. NOT the path, NOT 'mamba'. Wrong => null spec
# => crash 0x52f8dc. With this correct, ship+cockpit+HUD render in the hangar.
SHIP_SPEC = "LT_FTR_1_GOV"
# ── LAUNCH FLOW (2026-06-02): drive the NATURAL ship-select instead of forcing ──
# Client launch chain (wdbg/LAUNCH_2026-06-02.md): op0 -> localPlayerTeamAssigned ->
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
LAUNCH_BACKSTOP_STATE = 1    # backstop: force FLYING after BACKSTOP_DELAY in case the
LAUNCH_BACKSTOP_DELAY = 10.0 # client doesn't self-advance. MUST be longer than the
                             # client's own tube launch (ship+0xfc) or it cuts the tube
                             # short and hands over control mid-tube at low speed.

def send_launch_sequence(conn, net_id, spec, owner_nid):
    """Authentic launch: create docked (state 2) -> LAUNCHING (3); client runs the tube
    motion + self-transitions to FLYING (1). Force-1 backstop after BACKSTOP_DELAY."""
    ship = repl_create_ship(net_id, spec_name=spec, owner_nid=owner_nid,
                            ship_state=LAUNCH_SEQ_CREATE)
    log(f"  [server][LAUNCH] create Ship nid={net_id} ({spec!r}) "
        f"state={LAUNCH_SEQ_CREATE}: {ship.hex()}")
    send_msg(conn, ship)
    for st in LAUNCH_SEQ_STATES:
        time.sleep(LAUNCH_SEQ_DELAY)
        upd = repl_update_ship_state(net_id, st)
        log(f"  [server][LAUNCH] update Ship nid={net_id} state={st}: {upd.hex()}")
        send_msg(conn, upd)
    # op3 close-hangar (Player::HandleSubMsgClient case 3 -> HumanUI vtable[0x40]):
    # fires the launch-out transition that clears the "Launching in 0" overlay. Sent
    # right after LAUNCHING so the hangar UI closes as the tube launch begins.
    if OP3_LAUNCH:
        launch = repl_submsg(owner_nid, bytes([0x03]))
        log(f"  [server][LAUNCH] op3 close-hangar (clear overlay): {launch.hex()}")
        send_msg(conn, launch)
    time.sleep(LAUNCH_BACKSTOP_DELAY)
    upd = repl_update_ship_state(net_id, LAUNCH_BACKSTOP_STATE)
    log(f"  [server][LAUNCH] backstop Ship nid={net_id} state={LAUNCH_BACKSTOP_STATE}: {upd.hex()}")
    send_msg(conn, upd)

def handle(conn, addr):
    log(f"[CONN] {addr}")
    conn.settimeout(300)  # was 30 — too short for slow menu/hangar navigation
    try:
        # Step 1: read login ticket
        msg = recv_msg(conn)
        if msg is None:
            log("[CONN] no login msg, closing")
            return
        log(f"  ← login msg {len(msg)}b: {msg.hex()} {msg!r}")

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
        sky_msg = repl_create_skybox(NID_SKYBOX, "/roids/specs/skyboxes/starcube3.json")
        log(f"  [repl] creating Skybox net_id={NID_SKYBOX}: {sky_msg.hex()}")
        send_msg(conn, sky_msg)

        # ---- CORRECTED ORDER 2026-05-30 (so the ship-select menu can populate) ----
        # The hangar ship-select screen is brought up by localPlayerTeamAssigned
        # (fired by op0). That screen needs the player's carrier/team (player+0x48)
        # ALREADY set, else it has nothing to populate (no menu). So: create the
        # carrier FIRST (populates world+0xf8[0]), create the Player WITH the carrier
        # assignment (Deserialize bit 0x2 -> player+0x48 = world+0xf8[0]), set Match
        # state, and fire op0 LAST.

        # Step 4: create Carrier (obj_type=3) BEFORE the player so world+0xf8[0]
        # exists for the player's carrier assignment. This also spawns the hangar.
        if CARRIER_PROBE:
            car_msg = repl_create_carrier(NID_CARRIER, team_idx=0)
            log(f"  [repl] creating Carrier net_id={NID_CARRIER}: {car_msg.hex()}")
            send_msg(conn, car_msg)
            time.sleep(0.3)

        # Step 4b: enemy PIRATE carrier (team 1) at an offset position. team_idx=1
        # indexes world+0xf8[1]; faction comes from the MCO team2 byte set below.
        if PIRATE_CARRIER:
            pcar = repl_create_carrier(NID_CARRIER2, team_idx=1, pos=PIRATE_CARRIER_POS)
            log(f"  [repl] creating PIRATE Carrier net_id={NID_CARRIER2} "
                f"team=1 pos={PIRATE_CARRIER_POS}: {pcar.hex()}")
            send_msg(conn, pcar)
            time.sleep(0.3)

        # Step 5: create Player (obj_type=1, net_id=1) WITH carrier assignment.
        # Deserialize reads [dirty][name (first-time)][bit2: zigzag carrier_idx ->
        # player+0x48 = world+0xf8[carrier_idx]]. dirty=0x02 selects the carrier
        # field; name_len=0. The on-carrier local setup is skipped here (player+0x46
        # not yet set) and runs later when op0 sets local.
        if CARRIER_ASSIGN:
            # [1][nid][objtype=1][dirty=0x02][name_len][name][zigzag carrier_idx=0]
            name = PLAYER_NAME.encode()
            player_msg = (vle(1) + vle(NID_PLAYER) + vle(OBJ_PLAYER)
                          + vle(0x02) + vle(len(name)) + name + zigzag(0))
            log(f"  [repl] creating Player+carrier net_id={NID_PLAYER} ({PLAYER_NAME!r}): {player_msg.hex()}")
        else:
            player_msg = repl_create(net_id=NID_PLAYER, obj_type=1)
            log(f"  [repl] creating Player net_id={NID_PLAYER}: {player_msg.hex()}")
        send_msg(conn, player_msg)
        time.sleep(0.3)

        # Step 6: mark Player net_id=1 as the LOCAL player (opcode 0) — BEFORE the
        # state transitions. This identifies the local player so HumanUI.mPlayer is
        # set; the lobby UI (lobby_ui.cpp) asserts mPlayer when it's created, so the
        # local player MUST be known before the Lobby/Match phase builds its UI.
        # player+0x48 (carrier) is already set from the Player+carrier create above.
        local_msg = repl_submsg(NID_PLAYER, bytes([0x00]))
        log(f"  [repl] Player net_id={NID_PLAYER} LOCAL-assign (opcode 0): {local_msg.hex()}")
        send_msg(conn, local_msg)
        time.sleep(0.3)

        # Step 7: MCO world-state. The HumanUI screen state machine expects the
        # phase progression Idle->Lobby->Match (each transition fires
        # (world+0xf0)->vtable[0x2c] to set up that phase's UI). Jumping straight
        # to Match skips the lobby/ship-select UI creation, so step through Lobby(2)
        # first, then Match(3). Watch logs for "Creating lobby"/"Creating hangar".
        if LOBBY_FIRST:
            lobby_msg = repl_mco_state(NID_MCO, state=2, map_type=0,
                                       team1=TEAM1_FACTION, team2=TEAM2_FACTION,
                                       timer=300.0)
            log(f"  [repl] MCO state=Lobby(2) teams={TEAM1_FACTION}/{TEAM2_FACTION}: {lobby_msg.hex()}")
            send_msg(conn, lobby_msg)
            time.sleep(0.6)
        # The lobby UI (with ship-select) lives in the LOBBY phase. Sending Match(3)
        # tears it down and snaps to the spectator view. STAY in Lobby so the menu
        # stays up and the user can pick a ship. Re-enable SEND_MATCH once deploy works.
        if SEND_MATCH:
            state_msg = repl_mco_state(NID_MCO, state=3, map_type=0,
                                       team1=TEAM1_FACTION, team2=TEAM2_FACTION,
                                       timer=300.0)
            log(f"  [repl] MCO state=Match(3) teams={TEAM1_FACTION}/{TEAM2_FACTION}: {state_msg.hex()}")
            send_msg(conn, state_msg)
            time.sleep(0.3)

        # Step 8 (optional): force ship deploy via op2. Disabled — let the in-game
        # ship-select UI / user drive the launch now that the menu should appear.
        if OP2_DEPLOY:
            time.sleep(1.0)
            dep = repl_submsg(NID_PLAYER, player_deploy_ship(
                spec_idx=0, owner_nid=NID_PLAYER, carrier_idx=0))
            log(f"  [repl][DEPLOY] Player op2 ship-deploy: {dep.hex()}")
            send_msg(conn, dep)

        # Step 9: receive loop — now RESPONDS to lobby/deploy messages.
        # Client->server Player sub-messages (Player::HandleSubMsgServer FUN_00432b20):
        #   [2][nid=1][op][...]: op4 = READY (player+0x45 = val), op1 = team/spectator,
        #   op0 = "requested ship type" (the actual ship spawn request).
        match_started = False
        ship_state = None       # last parsed [2][5][00] (pos/quat/vel) for shot spawn
        shot_nid = SHOT_NID_BASE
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
                            and data[1] == NID_SHIP and data[2] == 0x00)
            if not (is_heartbeat or is_shipstate):
                log(f"  ← msg {len(data)}b: {data.hex()} {data!r}")

            # Track the ship's live transform from its per-frame state stream so a
            # spawned shot can originate at the ship (not the world origin).
            if is_shipstate:
                st = parse_ship_state(data)
                if st:
                    ship_state = st

            # SECONDARY-FIRE experiment: client sends [2][1][07] (Player op7, no payload)
            # on FireSecondary. Server-authoritative; gs_stub normally ignores it -> no
            # missile. EXPERIMENT: echo op7 back to see if the client's op7 handler
            # (FUN_0047ca90) fires the secondary locally on receipt. If a projectile
            # appears -> trivial fix; if not -> the NetPersistentShot RepObj must be
            # server-created (full build). Toggle with SECONDARY_ECHO.
            if SECONDARY_ECHO and data[:3] == b"\x02\x01\x07":
                echo = repl_submsg(NID_PLAYER, bytes([0x07]))
                log(f"  [server][SEC] op7 secondary-fire -> echo back: {echo.hex()}")
                send_msg(conn, echo)
                continue

            # SECONDARY FIRE: the actual weapon shot-event [2][5][02] carries the muzzle
            # pos + orientation quat. Spawn a NetPersistentShot there with forward velocity
            # so a projectile renders. (specIdx -> shot-pool; 0..21 valid, iterate to match
            # the torpedo. target=-1: no lock, arena has no enemies.)
            if SECONDARY_SPAWN and data[:3] == b"\x02\x05\x02":
                ev = parse_shot_event(data)
                if ev is None:
                    log(f"  [server][SEC] shot-event parse failed: {data.hex()}")
                    continue
                pos, quat = ev["pos"], ev["quat"]
                shipvel = ship_state["vecD"] if ship_state else (0.0, 0.0, 0.0)
                if SHOT_VEL_MODE == "zero":
                    vel = (0.0, 0.0, 0.0)
                elif SHOT_VEL_MODE == "shipvel":
                    mag = (shipvel[0]**2 + shipvel[1]**2 + shipvel[2]**2) ** 0.5
                    if mag > 1.0:
                        vel = tuple(c / mag * SHOT_SPEED for c in shipvel)
                    else:                       # ~stationary -> fall back to orientation
                        vel = tuple(c * SHOT_SPEED for c in quat_forward(quat))
                else:                           # "quat"
                    vel = tuple(c * SHOT_SPEED for c in quat_forward(quat))
                shot = repl_create_shot(shot_nid, SHOT_SPEC_IDX, owner_nid=NID_PLAYER,
                                        shooter_nid=NID_SHIP, target_nid=-1,
                                        pos=pos, quat=quat, vel=vel, scalar=1.0)
                log(f"  [server][SEC] shot-event widx={ev['widx']} tgt={ev['target']} "
                    f"-> spawn nid={shot_nid} idx={SHOT_SPEC_IDX} mode={SHOT_VEL_MODE} "
                    f"pos={tuple(round(c,1) for c in pos)} vel={tuple(round(c,1) for c in vel)} "
                    f"shipvel={tuple(round(c,1) for c in shipvel)} "
                    f"fwd={tuple(round(c,2) for c in quat_forward(quat))}: {shot.hex()}")
                send_msg(conn, shot)
                shot_nid += 1
                continue

            # READY pressed: [2][1][4][1]. 1/1 ready = majority -> start the match.
            if data[:3] == b"\x02\x01\x04" and not match_started:
                match_started = True
                log("  [server] READY received -> starting match (MCO state=Match(3))")
                time.sleep(0.2)
                send_msg(conn, repl_mco_state(NID_MCO, state=3, map_type=0,
                                              team1=TEAM1_FACTION, team2=TEAM2_FACTION,
                                              timer=300.0))
                # Re-fire op0 (local + team-assigned) AFTER entering Match so
                # localPlayerTeamAssigned runs in the hangar context and brings up the
                # ship-SELECT UI. Then the user picks -> localPlayerSelectShip ->
                # client sends [2][1][0] -> we spawn the ship (handler below) -> launch.
                time.sleep(0.5)
                ta = repl_submsg(NID_PLAYER, bytes([0x00]))
                log(f"  [server] op0 team-assign: {ta.hex()}")
                send_msg(conn, ta)
                # ★2026-06-02 s2: op1 = Player::HandleSubMsgClient case 1 ->
                # HumanUI vtable[0x38] = HumanUI::localPlayerSelectShip()
                # (FUN_004510e0, logs that string) -> createHangar (FUN_00451e20)
                # = THE in-match ship-select hangar. gs_stub never sent op1 before,
                # so the hangar never appeared (carrier-in-void). Wire = [2][1][1].
                if OP1_SELECT_SHIP:
                    time.sleep(0.3)
                    sel = repl_submsg(NID_PLAYER, bytes([0x01]))
                    log(f"  [server] op1 SELECT-SHIP (-> localPlayerSelectShip/createHangar): {sel.hex()}")
                    send_msg(conn, sel)
                # NOTE: no forced ship here (OP2_AFTER_MATCH/SHIP_SPAWN off) — the
                # natural ship-select drives the deploy via the [2][1][0] handler.
                if OP2_AFTER_MATCH:
                    time.sleep(0.8)
                    dep = repl_submsg(NID_PLAYER, player_deploy_ship(
                        spec_idx=0, owner_nid=NID_PLAYER, carrier_idx=0))
                    log(f"  [server][DEPLOY] proactive op2 native deploy "
                        f"-> {dep.hex()}")
                    send_msg(conn, dep)
                if SHIP_SPAWN:
                    time.sleep(0.8)
                    ship = repl_create_ship(NID_SHIP, spec_name=SHIP_SPEC,
                                            owner_nid=NID_PLAYER,
                                            ship_state=SHIP_STATE)
                    log(f"  [server] spawning local Ship net_id={NID_SHIP} "
                        f"({SHIP_SPEC!r}) state={SHIP_STATE}: {ship.hex()}")
                    send_msg(conn, ship)

            # Ship spawn request: [2][1][0][shiptype...]. Player picked a ship in
            # the hangar -> respond with op2 NATIVE deploy (engine's own
            # FUN_00412a00 builds the ship incl. cockpit, unlike raw Ship create
            # which left ship+0x5c null). Preconditions met here: op0 set local
            # (player+0x46), team-assign set carrier bind (player+0x64).
            elif data[:3] == b"\x02\x01\x00":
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
                if OP2_ON_REQUEST:
                    dep = repl_submsg(NID_PLAYER, player_deploy_ship(
                        spec_idx=0, owner_nid=NID_PLAYER, carrier_idx=0))
                    log(f"  [server][DEPLOY] op2 native deploy -> {dep.hex()}")
                    send_msg(conn, dep)
                if SPAWN_ON_REQUEST:
                    time.sleep(0.3)
                    if LAUNCH_SEQ:
                        # Play the real launch chain 2->3->1 so the launch-UI
                        # lifecycle completes and the "Launching in 0" overlay clears.
                        send_launch_sequence(conn, NID_SHIP, picked, NID_PLAYER)
                    else:
                        ship = repl_create_ship(NID_SHIP, spec_name=picked,
                                                owner_nid=NID_PLAYER,
                                                ship_state=SHIP_STATE)
                        log(f"  [server] spawning local Ship net_id={NID_SHIP} "
                            f"({picked!r}) state={SHIP_STATE} on pick: {ship.hex()}")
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
                    launch = repl_submsg(NID_PLAYER, bytes([0x03]))
                    log(f"  [server] op3 LAUNCH (-> vtable[0x40] close-hangar/FLYING): {launch.hex()}")
                    send_msg(conn, launch)
    except Exception as e:
        log(f"[CONN] error: {e}")
    finally:
        conn.close()
        log(f"[CONN] {addr} done")

def main():
    with open(LOG, "w") as f:
        f.write(f"# gs_stub started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", 9090))
    s.listen(5)
    log("[*] Game server stub listening on :9090")

    while True:
        try:
            conn, addr = s.accept()
            threading.Thread(target=handle, args=(conn, addr), daemon=True).start()
        except KeyboardInterrupt:
            log("[*] Shutting down.")
            break

if __name__ == "__main__":
    main()

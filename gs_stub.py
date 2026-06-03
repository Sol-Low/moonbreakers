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
import socket, threading, struct, time, sys, os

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

def repl_create_ship(net_id, spec_name="mamba", owner_nid=1):
    """Ship create (obj_type=4) — spawn the local player's flyable ship.
    Ship::Deserialize (retail vtable[5]=FUN_0046c410) first-time format (decoded
    2026-05-30): [VLE dirty][VLE spec_len][spec_name][VLE owner_nid+1][10x4B transform].
    dirty=0 is the safe minimal: skips all dirty-gated blocks; the orientation then
    DEFAULTS to identity quaternion (0,0,0,1) and position (0,0,0) in the owner-bind
    FUN_0046b710. owner_nid+1 -> FUN_004e9540(owner_nid) -> Player; the bind copies
    ship+0xf8 = owner.player+0x46 (local flag), so an owner that is the LOCAL player
    makes this the local ship -> camera follows it. spec_name is the SHORT ship name
    ('mamba'); the game builds /roids/specs/ships/<name>_<faction>.json using the
    player's faction (player+0x48 carrier)."""
    nb = spec_name.encode()
    p = vle(1) + vle(net_id) + vle(OBJ_SHIP)
    p += bytes([0x00])               # dirty flags = 0 (minimal)
    p += vle(len(nb)) + nb            # spec name (short)
    p += vle(owner_nid + 1)          # owner = net_id + 1 (0 = none)
    p += b"\x00" * 40                # 10x4B transform block (rest state)
    return p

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
# Local player's display name (shown in the lobby roster).
PLAYER_NAME = "Pilot"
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
OP3_LAUNCH = False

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
            lobby_msg = repl_mco_state(NID_MCO, state=2, map_type=0, timer=300.0)
            log(f"  [repl] MCO state=Lobby(2): {lobby_msg.hex()}")
            send_msg(conn, lobby_msg)
            time.sleep(0.6)
        # The lobby UI (with ship-select) lives in the LOBBY phase. Sending Match(3)
        # tears it down and snaps to the spectator view. STAY in Lobby so the menu
        # stays up and the user can pick a ship. Re-enable SEND_MATCH once deploy works.
        if SEND_MATCH:
            state_msg = repl_mco_state(NID_MCO, state=3, map_type=0, timer=300.0)
            log(f"  [repl] MCO state=Match(3): {state_msg.hex()}")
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
            # Only log non-heartbeat messages (heartbeats are 9b type-0 spam).
            if not (len(data) == 9 and data[0] == 0):
                log(f"  ← msg {len(data)}b: {data.hex()} {data!r}")

            # READY pressed: [2][1][4][1]. 1/1 ready = majority -> start the match.
            if data[:3] == b"\x02\x01\x04" and not match_started:
                match_started = True
                log("  [server] READY received -> starting match (MCO state=Match(3))")
                time.sleep(0.2)
                send_msg(conn, repl_mco_state(NID_MCO, state=3, map_type=0, timer=300.0))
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
                                            owner_nid=NID_PLAYER)
                    log(f"  [server] spawning local Ship net_id={NID_SHIP} "
                        f"({SHIP_SPEC!r}): {ship.hex()}")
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
                    ship = repl_create_ship(NID_SHIP, spec_name=picked,
                                            owner_nid=NID_PLAYER)
                    log(f"  [server] spawning local Ship net_id={NID_SHIP} "
                        f"({picked!r}) on pick: {ship.hex()}")
                    send_msg(conn, ship)
                # ★2026-06-02 s2: op3 = Player::HandleSubMsgClient case 3 ->
                # FUN_0042fcd0: if local (player+0x46) calls HumanUI vtable[0x40]
                # (=0x4512a0, the close-hangar/launch transition -> flip +0x7f to
                # FLYING + eject), unlinks pending-spawn node player+0x5c, resets
                # launch timer player+0x50. Wire = [2][1][3] (no payload). This is
                # the launch-out trigger gs_stub was missing ("Launching in 0" stall).
                if OP3_LAUNCH:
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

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
NID_MCO    = 0   # MasterControlObject (world state holder)
NID_PLAYER = 1   # roids::Player
NID_SKYBOX = 2   # Skybox (zero-state visual; black→stars test)

def handle(conn, addr):
    log(f"[CONN] {addr}")
    conn.settimeout(30)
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

        # Step 4: create Player (obj_type=1, net_id=1).
        # Populates RoidsWorld+0x134 players vector.
        player_msg = repl_create(net_id=NID_PLAYER, obj_type=1)
        log(f"  [repl] creating Player net_id={NID_PLAYER}: {player_msg.hex()}")
        send_msg(conn, player_msg)

        # Step 5: MCO world-state = Match (3). RE-ENABLED for standalone-build
        # CLIENT mode (mb_server.exe is the real client connecting to us, NOT
        # the old retail server-patch PoC that forced its own state machine).
        # A client does NOT run the server state machine — it must be TOLD the
        # match state via this MCO sub-message so it activates the match scene/
        # camera (otherwise: black screen, world renders empty).
        # On state change the client fires (RoidsWorld+0xf0=HumanUI)->vtable[0x2c].
        # If standalone-build created HumanUI during match entry -> scene activates.
        # If +0xf0 is null -> crash (tells us HumanUI wasn't created on the client).
        state_msg = repl_mco_state(NID_MCO, state=3, map_type=0, timer=300.0)
        log(f"  [repl] MCO state=Match(3): {state_msg.hex()}")
        send_msg(conn, state_msg)

        # Step 6: mark Player net_id=1 as the LOCAL player (opcode 0).
        # Player::HandleSubMsgClient (FUN_0042ffc0) case 0:
        #   player+0x46 = 1 (local flag); then (world+0xf0=HumanUI)->vtable[0x30](player)
        #   = HumanUI::localPlayerTeamAssigned -> should attach camera / bring up HUD.
        # Wire: [2 VLE][net_id VLE][opcode byte 0]. No extra fields for case 0.
        # If HumanUI (world+0xf0) is null on the client -> null-deref crash (diagnostic).
        time.sleep(0.5)  # let client finish creating Player before sub-msg
        local_msg = repl_submsg(NID_PLAYER, bytes([0x00]))
        log(f"  [repl] Player net_id={NID_PLAYER} LOCAL-assign (opcode 0): {local_msg.hex()}")
        send_msg(conn, local_msg)

        # Step 6: log everything else until disconnect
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
            log(f"  ← msg {len(data)}b: {data.hex()} {data!r}")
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

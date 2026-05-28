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

def repl_create(net_id, obj_type, dirty_flags=0, name=b""):
    """Build a Replicator type-1 (create/update object) payload."""
    name_enc = vle(len(name)) + name
    return vle(1) + vle(net_id) + vle(obj_type) + vle(dirty_flags) + name_enc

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

        # Step 3: send Replicator create-Player (type=1, net_id=0)
        # This populates RoidsWorld+0x134 players vector → state 1→2 (Idle→Lobby)
        player_msg = repl_create(net_id=0, obj_type=1)
        log(f"  [repl] creating Player net_id=0: {player_msg.hex()}")
        send_msg(conn, player_msg)

        # Step 4: log everything else until disconnect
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

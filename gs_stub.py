#!/usr/bin/env python3
"""
Moon Breakers game server stub — port 9090 (TCP).

Protocol (observed):
  Client login:  [uint8 len][ticket bytes]
  Server reply:  [uint8 len][b"okay"]   → enters game (state 10)
                 [uint8 len][b"denied"] → kicked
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

        # Step 3: log everything else until disconnect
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

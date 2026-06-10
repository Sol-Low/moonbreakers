#!/usr/bin/env python3
"""Probe server on port 9090 — logs all TCP and UDP traffic."""
import socket, threading, select, sys

def handle_tcp(conn, addr):
    print(f'[TCP] connect {addr}', flush=True)
    conn.settimeout(10)
    try:
        while True:
            d = conn.recv(4096)
            if not d:
                break
            print(f'[TCP] {len(d)}b hex={d.hex()}', flush=True)
            print(f'[TCP] repr={d!r}', flush=True)
    except Exception as e:
        print(f'[TCP] close: {e}', flush=True)
    conn.close()

ts = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
ts.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
ts.bind(('0.0.0.0', 9090))
ts.listen(5)

us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
us.bind(('0.0.0.0', 9090))

print('[*] TCP+UDP listening on :9090', flush=True)

while True:
    r, _, _ = select.select([ts, us], [], [], 120)
    if not r:
        print('[*] 120s timeout, exiting', flush=True)
        break
    for sock in r:
        if sock is ts:
            conn, addr = ts.accept()
            threading.Thread(target=handle_tcp, args=(conn, addr), daemon=True).start()
        else:
            d, addr = us.recvfrom(4096)
            print(f'[UDP] {len(d)}b from {addr} hex={d.hex()}', flush=True)
            print(f'[UDP] repr={d!r}', flush=True)

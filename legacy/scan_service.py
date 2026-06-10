#!/usr/bin/env python3
"""
Scan /proc/PID/mem for UberNetServiceImpl (vtable=0x5ad374) in the
running mb.exe Wine process. Print service+0x48 (UserInfo JsonValue type word).

Usage:
  python3 scan_service.py <PID>
  python3 scan_service.py  # auto-find wine/mb process
"""

import sys
import os
import struct
import re

VTABLE = struct.pack('<I', 0x5ad374)  # UberNetServiceImpl vtable (retail)
SERVICE_SIZE = 0x160                   # operator_new size from factory

def find_wine_pid():
    """Find the wine process running mb.exe."""
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            cmdline = open(f'/proc/{pid}/cmdline', 'rb').read().replace(b'\x00', b' ').decode(errors='replace')
            if 'mb.exe' in cmdline:
                return int(pid)
        except:
            pass
    return None

def get_heap_ranges(pid):
    """Parse /proc/PID/maps for readable heap/anon ranges in 32-bit space (< 4GB)."""
    ranges = []
    try:
        with open(f'/proc/{pid}/maps') as f:
            for line in f:
                parts = line.split()
                if len(parts) < 5:
                    continue
                addr_range, perms = parts[0], parts[1]
                if 'r' not in perms:
                    continue
                start_s, end_s = addr_range.split('-')
                start, end = int(start_s, 16), int(end_s, 16)
                # Stay within 32-bit address space
                if start >= 0x100000000 or end > 0x100000000:
                    continue
                # Skip code segments (likely game .text is at 0x400000+)
                # Include heap/anon regions (no file backing = anon, or [heap])
                backing = parts[5] if len(parts) > 5 else ''
                if backing in ('', '[heap]') or not backing.startswith('/'):
                    ranges.append((start, end))
    except Exception as e:
        print(f"[!] maps error: {e}")
    return ranges

def scan_for_service(pid):
    ranges = get_heap_ranges(pid)
    print(f"[*] Scanning {len(ranges)} anon/heap regions in pid {pid}...")
    hits = []
    try:
        mem = open(f'/proc/{pid}/mem', 'rb')
        for start, end in ranges:
            size = end - start
            if size > 64 * 1024 * 1024:  # skip giant regions
                continue
            try:
                mem.seek(start)
                data = mem.read(size)
            except OSError:
                continue
            # Search for vtable pattern
            offset = 0
            while True:
                idx = data.find(VTABLE, offset)
                if idx == -1:
                    break
                addr = start + idx
                # Sanity: object must be aligned to 4 bytes
                if addr % 4 == 0:
                    hits.append((addr, data, idx))
                offset = idx + 4
        mem.close()
    except PermissionError:
        print(f"[!] Permission denied reading /proc/{pid}/mem — run as root or with ptrace caps")
        return

    print(f"[*] Found {len(hits)} vtable hit(s)")
    for addr, data, idx in hits:
        print(f"\n=== Candidate service @ 0x{addr:08x} ===")
        # Read fields at +0x48: JsonValue (type, flags, data_ptr) = 12 bytes
        offset_48 = idx + 0x48
        if offset_48 + 12 <= len(data):
            raw = data[offset_48:offset_48+12]
            type_word, flags, data_ptr = struct.unpack('<III', raw)
            print(f"  service+0x48 (UserInfo JsonValue):")
            print(f"    type  = {type_word}  (0=null, 5=object)")
            print(f"    flags = 0x{flags:08x}")
            print(f"    data_ptr = 0x{data_ptr:08x}")
            if type_word == 5:
                print(f"  *** type=5 OBJECT — checking map size ***")
                # data_ptr points to the JsonObject. At data_ptr+0x14 is the map size
                # (std::map: _M_header at +0x0..0x10, _M_node_count at +0x14)
                # Try to read from the scanned data if it's in same region
                # (object is in heap, likely same region)
                # This is a pointer; look it up in our scan
                print(f"  (data_ptr is in heap — cross-ref manually or re-run with extended scan)")
            elif type_word == 0:
                print(f"  *** type=0 NULL — NEVER ASSIGNED (MapStatus never ran or didn't write here)")
            else:
                print(f"  *** type={type_word} unexpected")
        else:
            print(f"  [!] +0x48 out of range for this region chunk")
        # Print all relevant service fields
        fields = [
            (0x04, 'provider_ptr'),
            (0x28, 'status'),
            (0x3c, 'UserInfo_req_pending'),
            (0xac, 'PurchasableItems_req_pending'),
            (0x10c, 'UserInventory_req_pending'),
            (0xd0, 'PlayerProfileImpl_ptr'),
        ]
        for off, name in fields:
            o = idx + off
            if o + 4 <= len(data):
                val = struct.unpack('<I', data[o:o+4])[0]
                print(f"  service+0x{off:02x} ({name}) = 0x{val:08x}")

        # Check PlayerProfileImpl+0x4c (Profile done flag) and +0x0c (req pending)
        d0_o = idx + 0xd0
        if d0_o + 4 <= len(data):
            profile_impl_ptr = struct.unpack('<I', data[d0_o:d0_o+4])[0]
            if profile_impl_ptr and profile_impl_ptr < 0x100000000:
                # Try to read directly from /proc/pid/mem
                try:
                    mem2 = open(f'/proc/{pid}/mem', 'rb')
                    mem2.seek(profile_impl_ptr)
                    pi_data = mem2.read(0x60)
                    mem2.close()
                    if len(pi_data) >= 0x4e:
                        pi_vtable = struct.unpack('<I', pi_data[0:4])[0]
                        pi_req_pending = struct.unpack('<I', pi_data[0xc:0x10])[0]
                        pi_done_flag = pi_data[0x4c]
                        pi_deref_flag = pi_data[0x4d]
                        print(f"  PlayerProfileImpl @ 0x{profile_impl_ptr:08x}:")
                        print(f"    vtable   = 0x{pi_vtable:08x}")
                        print(f"    +0x0c req_pending = 0x{pi_req_pending:08x}")
                        print(f"    +0x4c done_flag   = {pi_done_flag} (need !=0 for status=4)")
                        print(f"    +0x4d deref_flag  = {pi_deref_flag}")
                except Exception as e:
                    print(f"  PlayerProfileImpl: could not read @ 0x{profile_impl_ptr:08x}: {e}")

if __name__ == '__main__':
    if len(sys.argv) > 1:
        pid = int(sys.argv[1])
    else:
        pid = find_wine_pid()
        if not pid:
            print("[!] No wine/mb.exe process found. Launch game first.")
            sys.exit(1)
        print(f"[*] Auto-found wine pid={pid}")
    scan_for_service(pid)

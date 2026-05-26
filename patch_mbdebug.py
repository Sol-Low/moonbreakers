#!/usr/bin/env python3
"""
Patches mb_debug.exe to NOP out the call to _CrtSetCheckCount.

Wine backtraces show the RETURN address (instruction after the CALL),
not the CALL instruction itself. We scan backwards to find it.

Usage: python3 patch_mbdebug.py mb_debug.exe
"""

import struct
import sys
import shutil
from pathlib import Path

# Wine backtrace: "0x0087f30f in mb_debug (+0x47f30f)"
# This is the RETURN ADDRESS — the CALL is a few bytes before.
RETURN_ADDR_RVA = 0x47f30f

def rva_to_file_offset(data, rva):
    pe_offset = struct.unpack_from('<I', data, 0x3C)[0]
    num_sections = struct.unpack_from('<H', data, pe_offset + 6)[0]
    opt_header_size = struct.unpack_from('<H', data, pe_offset + 20)[0]
    sections_start = pe_offset + 24 + opt_header_size
    for i in range(num_sections):
        s = sections_start + i * 40
        name      = data[s:s+8].rstrip(b'\x00').decode(errors='replace')
        virt_addr = struct.unpack_from('<I', data, s + 12)[0]
        virt_size = struct.unpack_from('<I', data, s + 16)[0]
        raw_off   = struct.unpack_from('<I', data, s + 20)[0]
        if virt_addr <= rva < virt_addr + virt_size:
            off = raw_off + (rva - virt_addr)
            print(f"  RVA {hex(rva)} -> section '{name}', file offset {hex(off)}")
            return off
    return None

def find_call_before(data, ret_off):
    """Scan backwards from the return address to find the CALL instruction."""
    for delta in range(1, 24):
        off = ret_off - delta
        b0 = data[off]
        b1 = data[off+1] if off+1 < len(data) else 0
        if delta == 5 and b0 == 0xE8:
            print(f"  Found relative CALL (E8) at -{delta} (offset {hex(off)})")
            return off, 5
        if delta == 6 and b0 == 0xFF and b1 == 0x15:
            print(f"  Found indirect CALL [IAT] (FF 15) at -{delta} (offset {hex(off)})")
            return off, 6
        if delta == 2 and b0 == 0xFF and b1 == 0xD0:
            print(f"  Found CALL eax (FF D0) at -{delta} (offset {hex(off)})")
            return off, 2
    return None, 0

def patch(path):
    path = Path(path)
    backup = path.with_suffix('.exe.orig')
    if not backup.exists():
        shutil.copy2(path, backup)
        print(f"Backup -> {backup}")
    else:
        print(f"Backup already exists at {backup}")

    data = bytearray(path.read_bytes())
    ret_off = rva_to_file_offset(data, RETURN_ADDR_RVA)
    if ret_off is None:
        print("ERROR: RVA not found"); sys.exit(1)

    print(f"  Bytes at return addr: {data[ret_off:ret_off+8].hex(' ')}")
    print("  Scanning backwards for CALL...")

    call_off, call_size = find_call_before(data, ret_off)
    if call_off is None:
        print("ERROR: CALL not found. Raw bytes nearby:")
        for d in range(1, 20):
            print(f"    -{d:2d}: {data[ret_off-d:ret_off-d+8].hex(' ')}")
        sys.exit(1)

    print(f"  Before: {data[call_off:call_off+call_size].hex(' ')}")
    data[call_off:call_off+call_size] = b'\x90' * call_size
    print(f"  After:  {data[call_off:call_off+call_size].hex(' ')}")
    path.write_bytes(data)
    print(f"\nPatched {call_size} bytes at {hex(call_off)}. Try: wine mb_debug.exe standalone-server")

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} mb_debug.exe"); sys.exit(1)
    patch(sys.argv[1])

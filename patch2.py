from pathlib import Path

p = Path("mb_debug.exe")
data = bytearray(p.read_bytes())

call_off = 0x47e705
expected = bytes.fromhex("e806120000")
actual = bytes(data[call_off:call_off+5])

print(f"At 0x{call_off:x}: {actual.hex(' ')}")
if actual == expected:
    data[call_off:call_off+5] = b'\x90' * 5
    p.write_bytes(data)
    print("Patched!")
else:
    print(f"Unexpected bytes — expected {expected.hex(' ')}")

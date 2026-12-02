#!/usr/bin/env python3
# snesrom.py -- checks the SDK marks of a LoROM/HiROM image and writes its internal checksum.
# SPDX-License-Identifier: MIT
#   snesrom.py fix ROM            pad to a power of two (min 32 KB), write checksum/complement
#   snesrom.py check ROM          print the header, the "SD2SNES" mark and the SDK descriptor
import struct
import sys


def header_offset(rom: bytes) -> int:
    """$7FB0 (LoROM) or $FFB0 (HiROM): the one whose map byte and checksum pair look right."""
    best, score = 0x7FB0, -1
    for off in (0x7FB0, 0xFFB0):
        if off + 0x50 > len(rom):
            continue
        s = 0
        mapb = rom[off + 0x25]
        if (off == 0x7FB0 and mapb & 0x01 == 0) or (off == 0xFFB0 and mapb & 0x01 == 1):
            s += 2
        cc, ck = struct.unpack_from("<HH", rom, off + 0x2C)
        if cc ^ ck == 0xFFFF:
            s += 1
        if s > score:
            best, score = off, s
    return best


def sdk_descriptor(rom: bytes, hdr: int):
    """(mark ok, descriptor dict or None) -- the two requests of SPEC section 3."""
    mark = rom[hdr + 6:hdr + 13] == b"SD2SNES"
    d = rom[hdr - 16:hdr]
    if d[:4] != b"LKSD":
        return mark, None
    return mark, {"version": d[4], "flags": d[5], "reserved": d[6:8], "app_id": d[8:16]}


def fix(path: str):
    rom = bytearray(open(path, "rb").read())
    size = 0x8000
    while size < len(rom):
        size <<= 1
    rom += b"\xff" * (size - len(rom))
    hdr = header_offset(rom)
    struct.pack_into("<HH", rom, hdr + 0x2C, 0xFFFF, 0x0000)
    s = sum(rom) & 0xFFFF
    struct.pack_into("<HH", rom, hdr + 0x2C, s ^ 0xFFFF, s)
    open(path, "wb").write(rom)


def check(path: str) -> int:
    rom = open(path, "rb").read()
    hdr = header_offset(rom)
    title = rom[hdr + 0x10:hdr + 0x25].decode("ascii", "replace")
    mark, d = sdk_descriptor(rom, hdr)
    print(f"header ${hdr:04X} title {title!r} map ${rom[hdr + 0x25]:02X}")
    print(f"SD2SNES mark: {'yes' if mark else 'no'}")
    if d:
        a = d["app_id"]
        what = "not registered: developer mode only" if a == bytes(8) else \
            (f"'{a.decode()}'" if all(0x20 < c < 0x7F for c in a) else "")
        print(f"LKSD v{d['version']} flags ${d['flags']:02X} app_id {a.hex()}" + (f" ({what})" if what else ""))
        print(f"consent: the menu writes \"{a.hex()} Y {title.strip()}\" to /sd2snes/sdk/consent.txt on Allow")
    else:
        print("LKSD descriptor: none")
    ok = mark and d and d["version"] == 1 and d["flags"] & 1 and not (d["flags"] & 0xFE) and d["reserved"] == b"\0\0"
    print("SDK request:", "valid" if ok else "INVALID")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("fix", "check"):
        sys.exit(__doc__ or "usage: snesrom.py fix|check ROM")
    if sys.argv[1] == "fix":
        fix(sys.argv[2])
    else:
        sys.exit(check(sys.argv[2]))

# mem.py -- the memory the mock host reads and writes: a buffer or a usb2snes server
# SPDX-License-Identifier: MIT
from __future__ import annotations

import json


class BytesMem:
    """A plain window of memory (tests): `size` bytes from `base`."""

    def __init__(self, base: int, size: int = 0x10000):
        self.base, self.buf = base, bytearray(size)

    def _at(self, addr: int, n: int) -> int:
        i = addr - self.base
        if i < 0 or i + n > len(self.buf):
            raise IndexError(f"${addr:06X}+{n} outside ${self.base:06X}+{len(self.buf)}")
        return i

    def read(self, addr: int, n: int) -> bytes:
        i = self._at(addr, n)
        return bytes(self.buf[i:i + n])

    def write(self, addr: int, data: bytes) -> None:
        i = self._at(addr, len(data))
        self.buf[i:i + len(data)] = data


def usb2snes_address(addr: int) -> int:
    """A 65816 address of the mailbox -> the usb2snes address space: WRAM $7E0000-$7FFFFF is
    $F50000-$F6FFFF there; the cartridge's PSRAM ($E00000-$EFFFFF) is at its own address."""
    if 0x7E0000 <= addr <= 0x7FFFFF:
        return 0xF50000 + (addr - 0x7E0000)
    return addr


class Usb2SnesMem:
    """A usb2snes / QUsb2Snes / SNI (usb2snes protocol) server: GetAddress / PutAddress."""

    def __init__(self, url: str = "ws://localhost:23074", device: str | None = None, name: str = "lkmock"):
        from websockets.sync.client import connect   # pip install websockets
        self.ws = connect(url, max_size=None)
        self._send("Name", [name])
        devs = self._ask("DeviceList")
        if not devs:
            raise RuntimeError("usb2snes: no device")
        self.device = device or devs[0]
        self._send("Attach", [self.device])

    def _send(self, op: str, operands: list | None = None, space: str = "SNES"):
        self.ws.send(json.dumps({"Opcode": op, "Space": space, "Operands": operands or []}))

    def _ask(self, op: str, operands: list | None = None):
        self._send(op, operands)
        return json.loads(self.ws.recv())["Results"]

    def read(self, addr: int, n: int) -> bytes:
        self._send("GetAddress", [f"{usb2snes_address(addr):X}", f"{n:X}"])
        out = b""
        while len(out) < n:
            m = self.ws.recv()
            out += m if isinstance(m, (bytes, bytearray)) else b""
        return out[:n]

    def write(self, addr: int, data: bytes) -> None:
        self._send("PutAddress", [f"{usb2snes_address(addr):X}", f"{len(data):X}"])
        self.ws.send(bytes(data))

    def close(self):
        self.ws.close()

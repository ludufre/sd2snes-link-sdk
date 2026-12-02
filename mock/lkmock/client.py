# client.py -- the game's side of the mailbox in Python: the same steps as lib/ca65/sd2link.s
# (SPEC.md 6-7), for tests of a host and as a reference of the library's behaviour.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import struct

from . import proto as P


class GameClient:
    def __init__(self, mem, base: int):
        self.mem, self.base = mem, base
        self.geo: P.Geometry | None = None
        self.epoch = 0
        self.tag = 0
        self.hb = None
        self.hbage = 0

    def detect(self) -> bool:
        g = P.parse_header(self.mem.read(self.base, 0x20))
        if g is None:
            return False
        g.base = self.base
        self.geo = g
        return True

    def h(self, off: int, n: int = 1) -> bytes:
        return self.mem.read(self.base + off, n)

    def open(self) -> int | None:
        rsp_head = self.h(P.H_RSP_HEAD)[0]
        self.mem.write(self.base + P.H_RSP_TAIL, bytes([rsp_head]))
        e = (self.h(P.H_GAME_EPOCH)[0] + 1) & 0xFF or 1
        self.epoch = e
        self.mem.write(self.base + P.H_GAME_EPOCH, bytes([e]))
        return self.send(P.OP_HELLO, bytes([1, 0, 0, 0]), tag=0xFE)

    def newtag(self) -> int:
        self.tag = self.tag + 1 if self.tag + 1 < 0xFE else 1
        return self.tag

    def send(self, op: int, payload: bytes = b"", tag: int | None = None, raw_len: int | None = None) -> int | None:
        """The tag sent, or None when the ring is full / no session."""
        if not self.epoch:
            return None
        head = self.h(P.H_REQ_HEAD)[0]
        tail = self.h(P.H_REQ_TAIL)[0]
        if (head - tail) & 0xFF >= self.geo.nslots:
            return None
        t = self.newtag() if tag is None else tag
        s = P.Slot(op, t, self.epoch, 0, payload).encode()
        if raw_len is not None:                     # a broken game: a length the payload does not have
            s = s[:4] + struct.pack("<H", raw_len) + s[6:]
        self.mem.write(self.geo.req_slot(head), s)
        self.mem.write(self.base + P.H_REQ_HEAD, bytes([(head + 1) & 0xFF]))
        return t

    def recv(self) -> P.Slot | None:
        while True:
            tail = self.h(P.H_RSP_TAIL)[0]
            if tail == self.h(P.H_RSP_HEAD)[0]:
                return None
            s = P.Slot.decode(self.mem.read(self.geo.rsp_slot(tail), P.SLOT_SIZE))
            self.mem.write(self.base + P.H_RSP_TAIL, bytes([(tail + 1) & 0xFF]))
            if s.epoch == self.epoch:
                return s

    def recv_all(self) -> list[P.Slot]:
        out = []
        while (s := self.recv()) is not None:
            out.append(s)
        return out

    def poll(self) -> tuple[int, bool]:
        hb = self.h(P.H_HEARTBEAT)[0]
        if hb != self.hb:
            self.hb, self.hbage = hb, 0
        else:
            self.hbage += 1
        st = self.h(P.H_STATE)[0]
        return st, bool(st) and self.hbage < 180

    def bulk(self, off: int, n: int) -> bytes:
        return self.mem.read(self.base + self.geo.bulkoff + off, n)

    def put_bulk(self, off: int, data: bytes):
        self.mem.write(self.base + self.geo.bulkoff + off, data)

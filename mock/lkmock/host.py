# host.py -- the Link's side of the mailbox (SPEC.md sections 6-7, 10), written from the spec.
# SPDX-License-Identifier: MIT
#
# MailboxHost.poll() is one look of the Link at one video frame: read the game's eight bytes,
# start a session on a new epoch, take every request, answer, flush the responses the ring has
# room for, beat the heart. The services (what each op does) are in services.py.
from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from . import proto as P


class Mem(Protocol):
    def read(self, addr: int, n: int) -> bytes: ...
    def write(self, addr: int, data: bytes) -> None: ...


@dataclass
class HostConfig:
    version: str = "mock-1.0"
    online: bool = True
    paired: bool = True
    devmode: bool = True            # the mock is a developer-mode server (SPEC 12.5)
    ra: bool = False
    policy_off: bool = False        # host state POLICY_OFF (SPEC 12.7)
    user_off: bool = False          # "Games may use the Link" off
    busy: bool = False              # Link Play / link cable session
    max_inflight: int = 8
    latency_polls: int = 0          # polls a cloud op waits before its answer (0 = same poll)
    heartbeat_s: float = 1.0
    write_fw_header: bool = False   # emulator mode: the mock plays the firmware too (SPEC 14)
    rssi: int = -55
    account: str = "developer"      # the paired account this Link stands for (identity, KV, scores)
    nick: str = ""


@dataclass
class _Pending:
    due: int
    slot: P.Slot
    cloud: bool
    sid: int = 0                      # a FETCH_READ's stream (the depth of SPEC 8.8)


@dataclass
class Stats:
    requests: int = 0
    dropped_stale: int = 0
    bad: int = 0
    responses: int = 0
    peer_dropped: int = 0
    resyncs: int = 0


class MailboxHost:
    def __init__(self, mem: Mem, services, geo: P.Geometry, cfg: HostConfig | None = None,
                 clock: Callable[[], float] = time.monotonic, app_id: bytes = bytes(8)):
        self.mem, self.sv, self.cfg, self.clock = mem, services, cfg or HostConfig(), clock
        self.base = geo.base
        self.geo: P.Geometry | None = geo if self.cfg.write_fw_header else None
        self.fw_app_id = app_id
        self.polls = 0
        self.req_tail = self.rsp_head = 0
        self.host_epoch = 0
        self.heartbeat = 0
        self._hb_at = None
        self._written: bytes | None = None
        self._key = None
        self.out: list[_Pending] = []
        self.app_id = bytes(8)
        self.app = None
        self.stats = Stats()
        self.account, self.nick = self.cfg.account, self.cfg.nick
        self._peer_drops = 0
        self.cur: P.Slot | None = None              # the request a service is executing (deferred answers)
        if self.cfg.write_fw_header:
            self.mem.write(self.base, P.firmware_header(geo, app_id))
            self.mem.write(self.base + P.H_REQ_HEAD, bytes(0x60))

    # ------------------------------------------------------------ state
    def state(self) -> int:
        if self.cfg.policy_off or (self.app is not None and not self.app.enabled):
            return P.ST_POLICY_OFF
        if self.cfg.user_off:
            return P.ST_USER_OFF
        if self.cfg.busy:
            return P.ST_BUSY
        return P.ST_READY

    def flags(self) -> int:
        f = 0
        f |= P.HF_ONLINE if self.cfg.online else 0
        f |= P.HF_PAIRED if self.cfg.paired else 0
        f |= P.HF_REGISTERED if (self.app and self.app.registered) else 0
        f |= P.HF_DEVMODE if self.cfg.devmode else 0
        f |= P.HF_RA if self.cfg.ra else 0
        return f

    def services(self) -> int:
        st = self.state()
        if st in (P.ST_POLICY_OFF, P.ST_USER_OFF):
            return 0
        if st == P.ST_BUSY:
            return P.SV_CORE | P.SV_LED
        sv = P.SV_LOCAL
        if self.app and (self.app.registered or self.cfg.devmode) and self.cfg.online:
            sv |= self.app.services & ~P.SV_LOCAL
        return sv

    # ------------------------------------------------------------ the look of one frame
    def poll(self) -> None:
        self.polls += 1
        if self.geo is None:
            g = P.parse_header(self.mem.read(self.base, 0x20))
            if g is None:
                return                                   # no mailbox (yet): nothing to serve
            g.base = self.base
            self.geo = g
            self.app_id = self.mem.read(self.base + P.H_APPID, 8)
            self.app = self.sv.app(self.app_id)
            self._resume(g)
        elif self.app is None:
            self.app_id = self.mem.read(self.base + P.H_APPID, 8)
            self.app = self.sv.app(self.app_id)
        g = self.geo
        self._publish()
        gf = self.mem.read(self.base + P.H_REQ_HEAD, 8)
        req_head, rsp_tail, game_epoch = gf[0], gf[1], gf[2]
        if game_epoch and game_epoch != self.host_epoch:
            self._new_session(game_epoch)
        # requests
        pending = (req_head - self.req_tail) & 0xFF
        if pending > g.nslots:                           # the game broke the ring: resync, answer nothing
            self.stats.resyncs += 1
            self.req_tail = req_head
            self.mem.write(self.base + P.H_REQ_TAIL, bytes([self.req_tail]))
        elif pending:
            raws = [self.mem.read(g.req_slot(self.req_tail + i), P.SLOT_SIZE) for i in range(pending)]
            self.req_tail = req_head
            self.mem.write(self.base + P.H_REQ_TAIL, bytes([self.req_tail]))   # the slots are free
            for raw in raws:
                self._request(P.Slot.decode(raw))
        # work that goes on across looks (a FILE_FETCH writing the card), then the services' events
        tick = getattr(self.sv, "tick", None)
        if tick and self.host_epoch:
            tick(self)
        for ev in self.sv.events(self):
            self.event(ev.op, ev.payload)
        self._flush(rsp_tail)
        self._beat()

    def _resume(self, g: P.Geometry) -> None:
        """A Link that restarts while the game runs (SPEC 7.6): go on from the host bytes the one before it
        published, so no request it took runs again; a header the firmware just wrote reads as zeros."""
        h = self.mem.read(self.base + P.H_REQ_TAIL, 5)
        rsp_tail = self.mem.read(self.base + P.H_RSP_TAIL, 1)[0]
        if not (h[0] or h[1] or h[2]):
            return
        self.req_tail, self.rsp_head, self.host_epoch = h[0], h[1], h[2]
        self.heartbeat = h[4]
        if (self.rsp_head - rsp_tail) & 0xFF > g.nslots:
            self.rsp_head = rsp_tail                       # not a ring: nothing waits for the game
        self.resumed = True

    resumed = False

    def _publish(self) -> None:
        st, fl, sv = self.state(), self.flags(), self.services()
        if st != P.ST_READY:
            self.sv.sock_withdraw(self)
        if self._key is not None and (st, fl, sv) != self._key and self.host_epoch:
            self.event(P.EV_HOST_STATE, struct.pack("<BBH", st, fl, sv))   # SPEC 8.11
        self._key = (st, fl, sv)
        h = bytearray(0x20)
        h[P.H_REQ_TAIL - 0x40] = self.req_tail
        h[P.H_RSP_HEAD - 0x40] = self.rsp_head
        h[P.H_HOST_EPOCH - 0x40] = self.host_epoch
        h[P.H_STATE - 0x40] = st
        h[P.H_HEARTBEAT - 0x40] = self.heartbeat
        h[P.H_HFLAGS - 0x40] = fl
        struct.pack_into("<H", h, P.H_SERVICES - 0x40, sv)
        h[P.H_PROTO - 0x40] = P.PROTO
        h[P.H_MAXFLIGHT - 0x40] = self.cfg.max_inflight
        struct.pack_into("<H", h, P.H_MAXPAYLOAD - 0x40, P.MAX_PAYLOAD)
        b = bytes(h)
        if b != self._written:        # every field is the current one: rewriting the block is safe
            self.mem.write(self.base + 0x40, b)
            if self._written is None:
                self.mem.write(self.base + P.H_HOSTVER, self.cfg.version.encode()[:15].ljust(16, b"\0"))
            self._written = b

    def _beat(self) -> None:
        now = self.clock()
        if self._hb_at is None or now - self._hb_at >= self.cfg.heartbeat_s:
            self._hb_at = now
            self.heartbeat = (self.heartbeat + 1) & 0xFF
            self.mem.write(self.base + P.H_HEARTBEAT, bytes([self.heartbeat]))

    def _new_session(self, epoch: int) -> None:
        self.out = []                                      # nothing of the session before survives
        self.sv.end_session(self)
        self.host_epoch = epoch
        self.mem.write(self.base + P.H_HOST_EPOCH, bytes([epoch]))

    # ------------------------------------------------------------ one request
    def _request(self, s: P.Slot) -> None:
        self.stats.requests += 1
        if s.epoch != self.host_epoch:
            self.stats.dropped_stale += 1
            return
        if s.op == 0 or s.op >= 0x40 or s.declared_len > P.MAX_PAYLOAD:
            self.stats.bad += 1
            return self._answer(s, P.E_BADREQ if s.op and s.op < 0x40 else P.E_UNSUPPORTED)
        if s.op not in P.OP_SERVICE:
            return self._answer(s, P.E_UNSUPPORTED)
        st = self.state()
        if s.op == P.OP_HELLO:
            ver = self.cfg.version.encode()[:15].ljust(16, b"\0")
            return self._answer(s, P.OK, struct.pack("<BBBBHH", self._proto(s), st, self.flags(), self.cfg.max_inflight,
                                                     self.services(), P.MAX_PAYLOAD) + ver)
        if s.op == P.OP_STATUS:
            return self._answer(s, P.OK, struct.pack("<BBbBH", st, self.flags(), self.cfg.rssi, 0, self.services()))
        if st == P.ST_POLICY_OFF:
            return self._answer(s, P.E_DENIED, bytes([P.DENY_APP_OFF if (self.app and not self.app.enabled)
                                                      else P.DENY_POLICY]))
        if st == P.ST_USER_OFF:
            return self._answer(s, P.E_DENIED, bytes([P.DENY_USER]))
        if st == P.ST_BUSY and s.op not in P.BUSY_OPS:
            return self._answer(s, P.E_BUSY)
        need = P.OP_SERVICE[s.op]
        avail = self.services()
        if s.op in P.CARD_OPS and self._card_ok():
            avail |= need                                  # the card's own files: no internet needed
        if not avail & need:
            if not self.cfg.online and need not in (P.SV_CORE, P.SV_LED):
                return self._answer(s, P.E_OFFLINE)
            return self._answer(s, P.E_DENIED, bytes([P.DENY_UNREGISTERED]))
        if s.op in (P.OP_SOCK_OPEN, P.OP_SOCK_RECV) and s.tag == P.TAG_NONE:
            return self._answer(s, P.E_BADREQ)
        cloud = need not in (P.SV_CORE, P.SV_LED) and s.op not in P.CARD_OPS
        flight = sum(1 for p in self.out if p.cloud) + self.sv.sock_pending(self)
        if (cloud or s.op == P.OP_SOCK_RECV) and flight >= self.cfg.max_inflight:
            return self._answer(s, P.E_BUSY)
        sid = s.payload[0] if s.op == P.OP_FETCH_READ and s.payload else 0
        if sid and sum(1 for p in self.out if p.sid == sid and p.slot.op == P.OP_FETCH_READ | P.RSP) >= P.FETCH_DEPTH:
            return self._answer(s, P.E_BUSY)              # SPEC 8.8: reads of one stream in flight
        self.cur = s
        try:
            status, payload = self.sv.call(s.op, s.payload, self)
        except Exception:   # a service bug must never take the host down
            status, payload = P.E_INTERNAL, b""
        finally:
            self.cur = None
        if status is None:
            return                                         # answered later through reply() (FILE_FETCH)
        self._answer(s, status, payload, cloud=cloud, sid=sid)

    def _proto(self, s: P.Slot) -> int:
        minor = s.payload[1] if len(s.payload) > 1 else 0
        return P.PROTO if minor >= 2 else 1

    def _card_ok(self) -> bool:
        return bool(self.app)                  # the game's own folder: offline and unregistered too

    def reply(self, s: P.Slot, status: int, payload: bytes = b"") -> None:
        """The late answer of a request a service took on (SPEC 8.12 FILE_FETCH)."""
        self._answer(s, status, payload)

    def _answer(self, s: P.Slot, status: int, payload: bytes = b"", cloud: bool = False, sid: int = 0) -> None:
        if s.tag == P.TAG_NONE and status == P.OK:
            return                                         # fire-and-forget (SPEC 7.2)
        slot = P.Slot(s.op | P.RSP if s.op < 0x40 else s.op, s.tag, s.epoch, status, payload[:P.MAX_PAYLOAD])
        due = self.polls + (self.cfg.latency_polls if cloud else 0)
        self.out.append(_Pending(due, slot, cloud, sid))

    def event(self, op: int, payload: bytes) -> None:
        """An unsolicited event to the game of the current session (SPEC 8.10, 8.11)."""
        if not self.host_epoch:
            return
        if op == P.EV_FILE_PROGRESS:                       # only the newest one of a download waits
            self.out = [p for p in self.out if not (p.slot.op == op and p.slot.payload[:1] == payload[:1])]
        if op == P.EV_PEER_DATA and self.geo:
            used = len([p for p in self.out]) + ((self.rsp_head - self._rsp_tail_seen) & 0xFF)
            if used >= self.geo.nslots:
                self._peer_drops += 1
                self.stats.peer_dropped += 1
                return
        self.out.append(_Pending(self.polls, P.Slot(op, 0, self.host_epoch, 0, payload[:P.MAX_PAYLOAD]), False))

    _rsp_tail_seen = 0

    def _flush(self, rsp_tail: int) -> None:
        self._rsp_tail_seen = rsp_tail
        g = self.geo
        if self._peer_drops and len(self.out) < g.nslots:
            self.out.append(_Pending(self.polls, P.Slot(P.EV_PEER_DROPS, 0, self.host_epoch, 0,
                                                        struct.pack("<H", min(self._peer_drops, 0xFFFF))), False))
            self._peer_drops = 0
        wrote = False
        keep = []
        for p in self.out:
            if p.due > self.polls or (self.rsp_head - rsp_tail) & 0xFF >= g.nslots:
                keep.append(p)
                continue
            if p.slot.epoch != self.host_epoch:
                continue                                   # its session is gone
            self.mem.write(g.rsp_slot(self.rsp_head), p.slot.encode())
            self.rsp_head = (self.rsp_head + 1) & 0xFF
            self.stats.responses += 1
            wrote = True
        self.out = keep
        if wrote:
            self.mem.write(self.base + P.H_RSP_HEAD, bytes([self.rsp_head]))   # after the slots

    # ------------------------------------------------------------ bulk (SPEC 6.4)
    def bulk_ok(self, off: int, n: int) -> bool:
        return self.geo is not None and 0 <= off and n >= 0 and off + n <= self.geo.bulksize

    def bulk_read(self, off: int, n: int) -> bytes:
        return self.mem.read(self.base + self.geo.bulkoff + off, n) if n else b""

    def bulk_write(self, off: int, data: bytes) -> None:
        if data:
            self.mem.write(self.base + self.geo.bulkoff + off, data)

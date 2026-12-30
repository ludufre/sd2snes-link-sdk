# proto.py -- the sd2snes+ Link SDK v1 mailbox: constants and layouts (SPEC.md sections 6-10)
# SPDX-License-Identifier: MIT
from __future__ import annotations

import struct
from dataclasses import dataclass, field

# ---- IDREG (SPEC 4)
IDREG_ADDR = 0x002BC0
SDK_NONE, SDK_OPEN, SDK_DECLINED, SDK_NO_MAP, SDK_DENIED, SDK_NO_ASK, SDK_BUSY = range(7)

# ---- header (SPEC 6.1)
MAGIC = b"LKMB"
LAYOUT_VERSION = 1
H_MAGIC, H_VERSION, H_FWFLAGS, H_NSLOTS, H_SLOTPAGES = 0x00, 0x04, 0x05, 0x06, 0x07
H_REQOFF, H_RSPOFF, H_BULKOFF, H_BULKSIZE, H_APPID = 0x08, 0x0A, 0x0C, 0x0E, 0x10
H_REQ_HEAD, H_RSP_TAIL, H_GAME_EPOCH, H_GAME_FLAGS = 0x20, 0x21, 0x22, 0x23
H_REQ_TAIL, H_RSP_HEAD, H_HOST_EPOCH, H_STATE = 0x40, 0x41, 0x42, 0x43
H_HEARTBEAT, H_HFLAGS, H_SERVICES, H_PROTO = 0x44, 0x45, 0x46, 0x48
H_MAXFLIGHT, H_MAXPAYLOAD, H_HOSTVER = 0x49, 0x4A, 0x50
GAME_FIELDS = (0x20, 8)          # what the host reads every frame
HOST_FIELDS = (0x40, 0x20)       # what the host writes

# ---- slots (SPEC 6.3)
SLOT_SIZE = 256
SLOT_HDR = 8
MAX_PAYLOAD = 248

# ---- states and flags (SPEC 10)
ST_ABSENT, ST_READY, ST_POLICY_OFF, ST_BUSY, ST_USER_OFF = range(5)
HF_ONLINE, HF_PAIRED, HF_REGISTERED, HF_DEVMODE, HF_RA = 0x01, 0x02, 0x04, 0x08, 0x10

SV_CORE, SV_LED, SV_IDENTITY, SV_KV = 0x0001, 0x0002, 0x0004, 0x0008
SV_SCORE, SV_HTTP, SV_PRESENCE, SV_ROOMS = 0x0010, 0x0020, 0x0040, 0x0080
SV_SOCKET = 0x0400
SV_LOCAL = SV_CORE | SV_LED
SV_ALL = 0x00FF | SV_SOCKET
PROTO = 2

# ---- ops (SPEC 7, 8)
OP_HELLO, OP_STATUS, OP_TIME, OP_LED, OP_IDENTITY = 0x01, 0x02, 0x03, 0x04, 0x05
OP_KV_GET, OP_KV_PUT, OP_KV_DEL = 0x10, 0x11, 0x12
OP_SCORE_POST, OP_SCORE_TOP, OP_SCORE_ME = 0x18, 0x19, 0x1A
OP_FETCH_OPEN, OP_FETCH_READ, OP_FETCH_CLOSE = 0x20, 0x21, 0x22
FO_RESUME, FO_COND = 0x01, 0x02
FR_NOT_MODIFIED, FR_PROXY, FR_RANGES, FR_PARTIAL, FR_NO_LENGTH = 0x01, 0x02, 0x04, 0x08, 0x10
FD_EOF = 0x01
FETCH_READ_MAX = 32768            # one FETCH_READ / FILE_READ at most
FETCH_DEPTH = 4                   # FETCH_READs of one stream in flight (SPEC 8.8)
REMOTE_DNS, REMOTE_CONNECT, REMOTE_TLS, REMOTE_PRIVATE, REMOTE_REDIRECT = 1, 2, 3, 4, 5
REMOTE_HTTP = 6
OP_FILE_FETCH, OP_FILE_LIST, OP_FILE_READ, OP_FILE_DELETE, OP_FILE_SPACE = 0x24, 0x25, 0x26, 0x27, 0x29
FILE_NAME_MAX = 32
FILE_READ_MAX = 32768
OP_PRESENCE = 0x28
OP_ROOM_CREATE, OP_ROOM_JOIN, OP_ROOM_LEAVE, OP_PEER_SEND = 0x30, 0x31, 0x32, 0x33
OP_SOCK_OPEN, OP_SOCK_SEND, OP_SOCK_RECV, OP_SOCK_CLOSE = 0x34, 0x35, 0x36, 0x37
SOCK_MSG_MAX = 4096
SOCK_DEPTH = 4
SOCK_QUEUE = 8
SKO_LATEST = 0x01
SKS_TEXT, SKS_BULK = 0x01, 0x02
SKR_TEXT, SKR_CUT, SKR_CLOSED = 0x01, 0x02, 0x80
SKW_GAME, SKW_SERVER, SKW_LOST, SKW_PROTOCOL, SKW_WITHDRAWN = range(5)
RSP = 0x80
EV_HOST_STATE, EV_ROOM_STATE, EV_PEER_DATA, EV_PEER_DROPS = 0xC0, 0xC1, 0xC2, 0xC3
EV_FILE_PROGRESS = 0xC4

OP_SERVICE = {
    OP_HELLO: SV_CORE, OP_STATUS: SV_CORE, OP_TIME: SV_CORE, OP_LED: SV_LED, OP_IDENTITY: SV_IDENTITY,
    OP_KV_GET: SV_KV, OP_KV_PUT: SV_KV, OP_KV_DEL: SV_KV,
    OP_SCORE_POST: SV_SCORE, OP_SCORE_TOP: SV_SCORE, OP_SCORE_ME: SV_SCORE,
    OP_FETCH_OPEN: SV_HTTP, OP_FETCH_READ: SV_HTTP, OP_FETCH_CLOSE: SV_HTTP, OP_PRESENCE: SV_PRESENCE,
    OP_FILE_FETCH: SV_HTTP, OP_FILE_LIST: SV_HTTP, OP_FILE_READ: SV_HTTP, OP_FILE_DELETE: SV_HTTP,
    OP_FILE_SPACE: SV_HTTP,
    OP_ROOM_CREATE: SV_ROOMS, OP_ROOM_JOIN: SV_ROOMS, OP_ROOM_LEAVE: SV_ROOMS, OP_PEER_SEND: SV_ROOMS,
    OP_SOCK_OPEN: SV_SOCKET, OP_SOCK_SEND: SV_CORE, OP_SOCK_RECV: SV_CORE, OP_SOCK_CLOSE: SV_CORE,
}
# answered in every state (SPEC 10.1)
ALWAYS_OPS = (OP_HELLO, OP_STATUS)
BUSY_OPS = (OP_HELLO, OP_STATUS, OP_TIME, OP_LED)
# the card's own ops (SPEC 8.12): served without internet, so a game reads what it downloaded before
CARD_OPS = (OP_FILE_LIST, OP_FILE_READ, OP_FILE_DELETE, OP_FILE_SPACE)

# ---- status codes (SPEC 10.3)
OK, E_UNSUPPORTED, E_BADREQ, E_DENIED, E_OFFLINE, E_BUSY, E_RATE, E_QUOTA = range(8)
E_NOTFOUND, E_TOOBIG, E_TIMEOUT, E_REMOTE, E_DOMAIN, E_CONFLICT, E_RANGE, E_INTERNAL = range(8, 16)
DENY_UNREGISTERED, DENY_POLICY, DENY_USER, DENY_UNPAIRED, DENY_STATE, DENY_APP_OFF = range(1, 7)

TAG_NONE = 0


@dataclass
class Geometry:
    """Where the rings and the bulk area are (SPEC 6.1; the mock's emulator mode, SPEC 14)."""
    base: int
    nslots: int = 16
    reqoff: int = 0x0100
    rspoff: int = 0x1100
    bulkoff: int = 0x4000
    bulksize: int = 0xC000

    @classmethod
    def cartridge(cls) -> "Geometry":
        return cls(0xEF0000)

    @classmethod
    def emulator(cls) -> "Geometry":
        return cls(0x7F0000, nslots=8, reqoff=0x0100, rspoff=0x0900, bulkoff=0x4000, bulksize=0x4000)

    def req_slot(self, counter: int) -> int:
        return self.base + self.reqoff + (counter % self.nslots) * SLOT_SIZE

    def rsp_slot(self, counter: int) -> int:
        return self.base + self.rspoff + (counter % self.nslots) * SLOT_SIZE


def firmware_header(geo: Geometry, app_id: bytes = bytes(8), consent_stored: bool = False) -> bytes:
    """The 256 bytes the firmware writes at load (SPEC 6.1); host and game fields zero."""
    h = bytearray(256)
    h[0:4] = MAGIC
    h[H_VERSION] = LAYOUT_VERSION
    h[H_FWFLAGS] = 1 if consent_stored else 0
    h[H_NSLOTS] = geo.nslots
    h[H_SLOTPAGES] = 1
    struct.pack_into("<HHHH", h, H_REQOFF, geo.reqoff, geo.rspoff, geo.bulkoff, geo.bulksize & 0xFFFF)
    h[H_APPID:H_APPID + 8] = app_id[:8].ljust(8, b"\0")
    return bytes(h)


def parse_header(h: bytes) -> Geometry | None:
    """The geometry a valid header declares, or None (SPEC 6.1: magic and version 1)."""
    if len(h) < 0x20 or h[0:4] != MAGIC or h[H_VERSION] != LAYOUT_VERSION:
        return None
    n = h[H_NSLOTS]
    if n == 0 or n > 128 or n & (n - 1):
        return None
    reqoff, rspoff, bulkoff, bulksize = struct.unpack_from("<HHHH", h, H_REQOFF)
    return Geometry(0, n, reqoff, rspoff, bulkoff, bulksize or 0x10000)


@dataclass
class Slot:
    op: int
    tag: int = 0
    epoch: int = 0
    status: int = 0
    payload: bytes = b""
    declared_len: int = field(default=-1, repr=False)   # what the slot said (may be bogus)

    def encode(self) -> bytes:
        if len(self.payload) > MAX_PAYLOAD:
            raise ValueError("payload over 248 bytes")
        return struct.pack("<BBBBHH", self.op, self.tag, self.epoch, self.status, len(self.payload), 0) + self.payload

    @classmethod
    def decode(cls, raw: bytes) -> "Slot":
        op, tag, epoch, status, ln, _ = struct.unpack_from("<BBBBHH", raw, 0)
        return cls(op, tag, epoch, status, bytes(raw[SLOT_HDR:SLOT_HDR + min(ln, MAX_PAYLOAD)]), ln)

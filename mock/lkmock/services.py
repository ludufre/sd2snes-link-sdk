# services.py -- what each SDK v1 op does in the mock (SPEC.md section 8, limits of section 9)
# SPDX-License-Identifier: MIT
#
# One Services object plays the cloud (registry, KV, scores, identity, HTTP proxy) for any number
# of MailboxHost objects (consoles); a RoomHub pairs two of them. Everything is in memory, with an
# optional JSON file for the KV and the scores so a developer's data survives a restart. FILES
# (SPEC 8.12) live in a host directory that stands for the card's /sd2snes/sdk/ (`sdk_dir`), one
# folder per app_id; the mock has one card for all its consoles.
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import ipaddress
import json
import os
import random
import re
import shutil
import socket
import struct
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import proto as P
from .fetch import RemoteError, Site, check_url, real_open
from .sock import Sock, check_ws_url

KEY_RE = re.compile(rb"^[A-Za-z0-9._-]{1,32}$")
KV_VALUE_MAX = 4096
KV_INLINE_MAX = 240
KV_KEYS_MAX = 64
KV_BYTES_MAX = 64 * 1024
KV_WRITES_PER_HOUR = 120
SCORE_BOARDS = 16
SCORE_EXTRA_MAX = 32
SCORE_POST_GAP_S = 10.0
HTTP_BODY_OUT_MAX = 4096
FETCH_STREAMS = 2
FETCH_PER_MIN = 20
FETCH_MAX_BYTES = 8 * 1024 * 1024        # per download to memory; no daily limit (SPEC 9)
FETCH_IDLE_S = 30.0
FILE_MAX_BYTES = 256 * 1024 * 1024       # per file on the card: the registry's sanity limit `file_bytes`
FILE_POLL_BYTES = 64 * 1024              # what a FILE_FETCH moves per look, so the mailbox stays served
FILE_PROGRESS_EVERY = 64 * 1024          # FILE_PROGRESS at most every 64 KB
FILE_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,31}")
PART = ".part"
PRESENCE_MAX = 64
PRESENCE_GAP_S = 15.0
PEER_MAX = 200
LED_MAX_MS = 10000
CLOUD_PER_MIN = 60
CLOUD_BURST = 20


@dataclass
class App:
    app_id: bytes
    name: str = "(development)"
    registered: bool = False
    enabled: bool = True
    services: int = P.SV_ALL
    domains: list = field(default_factory=list)      # [{"host": "example.com", "wildcard": False}]
    boards: dict = field(default_factory=dict)        # board -> "high" | "low"
    crc_lock: list = field(default_factory=list)
    limits: dict = field(default_factory=dict)        # fetch_bytes (to memory), file_bytes (per card file)


@dataclass
class Event:
    op: int
    payload: bytes


class _Bucket:
    """A token bucket: `rate` per `per` seconds, `burst` at once."""

    def __init__(self, rate: float, per: float, burst: int):
        self.rate, self.per, self.burst = rate, per, burst
        self.tokens, self.at = float(burst), None

    def take(self, now: float) -> float:
        """0 = allowed; else seconds to wait."""
        if self.at is not None:
            self.tokens = min(self.burst, self.tokens + (now - self.at) * self.rate / self.per)
        self.at = now
        if self.tokens >= 1:
            self.tokens -= 1
            return 0.0
        return (1 - self.tokens) * self.per / self.rate


class RoomHub:
    """Rooms of kind "sdk" between hosts of one process (SPEC 8.10)."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.rooms: dict[str, dict] = {}
        self.lock = threading.Lock()

    def _code(self) -> str:
        while True:
            c = "".join(self.rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            if c not in self.rooms:
                return c

    def create(self, host, app_id: bytes) -> str:
        with self.lock:
            self.leave(host, locked=True)
            code = self._code()
            self.rooms[code] = {"app": app_id, "seats": [host]}
            return code

    def join(self, host, app_id: bytes, code: str) -> int:
        with self.lock:
            r = self.rooms.get(code)
            if r is None or len(r["seats"]) != 1:
                return P.E_NOTFOUND
            if r["app"] != app_id:
                return P.E_DENIED
            self.leave(host, locked=True)
            r["seats"].append(host)
            return P.OK

    def room_of(self, host):
        for code, r in self.rooms.items():
            if host in r["seats"]:
                return code, r
        return None, None

    def leave(self, host, locked: bool = False, reason: int = 1):
        def go():
            code, r = self.room_of(host)
            if r is None:
                return None
            others = [h for h in r["seats"] if h is not host]
            del self.rooms[code]
            return code, others
        res = go() if locked else self._locked(go)
        return res

    def _locked(self, fn):
        with self.lock:
            return fn()


class Services:
    def __init__(self, clock: Callable[[], float] = time.time, tz_offset_min: int = 0,
                 secret: bytes = b"mock-secret", store: str | None = None,
                 opener: Callable | None = None, hub: RoomHub | None = None, sdk_dir: str | None = None):
        self.clock, self.tz, self.secret, self.store = clock, tz_offset_min, secret, store
        self.opener = opener or real_open      # Site().open for content kept in memory
        self.proxy_hosts: set[str] = set()     # hosts this server fetches itself (mode "proxy")
        self.streams: dict[int, dict] = {}
        self.next_sid: dict[int, list] = {}   # the last stream id given, per console
        self.usage: dict[tuple, dict] = {}    # (app hex, owner, UTC day) -> {"bytes", "opens"}: the GameDB's figures
        self.net_chunk: int | None = None      # at most this many bytes per read (a slow network)
        self._sdk_dir = sdk_dir                # the card's /sd2snes/sdk/ (a temporary one when None)
        self.card_free_kb: int | None = None   # the card's free space as FILE_SPACE says it (None = the disk's)
        self.card_fileoff = True               # the firmware has NB_CAP3_FILEOFF (SPEC 8.12)
        self.socks: dict[int, dict] = {}
        self.sock_id = 0
        self.plain_hosts = {"localhost", "127.0.0.1"}
        self.sock_ttl = 600
        self.withdrawn: set = set()
        self.file_jobs: dict[bytes, dict] = {}  # app_id -> the FILE_FETCH running into its folder
        self.hub = hub or RoomHub()
        self.apps: dict[bytes, App] = {}
        self.dev_open = True               # developer mode: unknown app_ids get every service
        self.kv: dict[tuple, tuple[int, bytes]] = {}
        self.scores: dict[tuple, dict] = {}
        self.share_nick: set[tuple] = set()  # (player account, app_id)
        self.led_off = False
        self.presence_on = True
        self.led_log: list = []
        self.presence: dict = {}
        self.kv_writes: dict[tuple, list] = {}
        self.buckets: dict[tuple, _Bucket] = {}
        self.last_post: dict[tuple, float] = {}
        self.last_presence: dict[tuple, float] = {}
        self._pending_ev: dict[int, list[Event]] = {}
        self.lock = threading.RLock()
        self._load()

    # ------------------------------------------------------------ registry
    def register(self, app: App) -> App:
        self.apps[app.app_id] = app
        return app

    def app(self, app_id: bytes) -> App:
        a = self.apps.get(app_id)
        if a:
            return a
        return App(app_id, registered=False, services=P.SV_ALL if self.dev_open else P.SV_LOCAL)

    # ------------------------------------------------------------ identity
    def account(self, host) -> str:
        return getattr(host, "account", None) or f"device:{id(host):x}"

    def player_id(self, host) -> bytes:
        return hmac.new(self.secret, self.account(host).encode() + host.app_id, hashlib.sha256).digest()[:8]

    def nick(self, host) -> str:
        return getattr(host, "nick", "") or ""

    def name_for(self, account: str, app_id: bytes, pid: bytes, nick: str) -> str:
        if (account, app_id) in self.share_nick and nick:
            return nick[:15]
        return "Player-" + pid[:2].hex().upper()

    # ------------------------------------------------------------ persistence
    def _load(self):
        if not self.store or not os.path.exists(self.store):
            return
        d = json.load(open(self.store))
        for k, (ver, val) in d.get("kv", {}).items():
            app, scope, who, key = k.split("|", 3)
            self.kv[(bytes.fromhex(app), int(scope), who, key.encode())] = (ver, bytes.fromhex(val))
        for k, entries in d.get("scores", {}).items():
            app, board = k.split("|")
            self.scores[(bytes.fromhex(app), int(board))] = {a: tuple(v) for a, v in entries.items()}

    def _save(self):
        if not self.store:
            return
        d = {"kv": {f"{a.hex()}|{s}|{w}|{k.decode()}": [v, val.hex()] for (a, s, w, k), (v, val) in self.kv.items()},
             "scores": {f"{a.hex()}|{b}": {acc: list(v) for acc, v in e.items()} for (a, b), e in self.scores.items()}}
        tmp = self.store + ".tmp"
        json.dump(d, open(tmp, "w"), indent=1)
        os.replace(tmp, self.store)

    # ------------------------------------------------------------ the host's interface
    def events(self, host) -> list[Event]:
        with self.lock:
            return self._pending_ev.pop(id(host), [])

    def _post_event(self, host, op: int, payload: bytes):
        with self.lock:
            self._pending_ev.setdefault(id(host), []).append(Event(op, payload))

    def _sock(self, host, sid=None):
        k = self.socks.get(id(host))
        return k if k and (sid is None or k["s"].sid == sid) else None

    def sock_pending(self, host) -> int:
        k = self._sock(host)
        return len(k["s"].pending) + (1 if k["open"] else 0) if k else 0

    def sock_withdraw(self, host) -> None:
        k = self._sock(host)
        if k and k["s"].state != "ended":
            if k["open"]:
                host.reply(k["open"], P.E_DENIED, bytes([P.DENY_STATE]))
                k["open"] = None
            k["s"].close(1001, P.SKW_WITHDRAWN)

    def sock_check(self, host, url: bytes, plain_hosts):
        app = self.app(host.app_id)
        if app.registered and not app.services & P.SV_SOCKET:
            return P.E_DENIED, None
        dev = not app.registered and self.dev_open
        s = check_ws_url(url, lambda name: self.host_allowed(host, name) and self.domain_mode(host, name) == "direct",
                         plain_hosts if dev else ())
        if s is None:
            return P.E_DOMAIN, None
        b = self.buckets.setdefault(("fetch", host.app_id, self.account(host)), _Bucket(FETCH_PER_MIN, 60, FETCH_PER_MIN))
        return (P.E_RATE, None) if b.take(self.clock()) else (P.OK, s)

    def _sock_open(self, pl, host):
        if len(pl) < 3 or pl[0] & ~P.SKO_LATEST or pl[1] or not 1 <= pl[2] <= 235 or len(pl) < 3 + pl[2]:
            return P.E_BADREQ, b""
        k = self._sock(host)
        if k and k["s"].state != "ended":
            return P.E_BUSY, b""
        st, url = self.sock_check(host, pl[3:3 + pl[2]], self.plain_hosts)
        if st != P.OK:
            return st, bytes([P.DENY_UNREGISTERED]) if st == P.E_DENIED else struct.pack("<H", 60) if st == P.E_RATE else b""
        if k:
            self._sock_answers(host, k)
        self.sock_id = self.sock_id % 255 + 1
        s = Sock(self.sock_id, url, host.app_id, bool(pl[0] & P.SKO_LATEST), None)
        self.socks[id(host)] = {"s": s, "open": host.cur, "msgs": _Bucket(60, 1, 60), "tok": 16384.0, "at": self.clock()}
        return None, b""

    def _sock_send(self, pl, host):
        if len(pl) < 3 or pl[1] & ~(P.SKS_TEXT | P.SKS_BULK):
            return P.E_BADREQ, b""
        k = self._sock(host, pl[0])
        if not k or k["s"].state != "open" or k["open"]:
            return P.E_NOTFOUND, b""
        data = pl[2:]
        if pl[1] & P.SKS_BULK:
            if len(pl) < 6:
                return P.E_BADREQ, b""
            off, n = struct.unpack_from("<HH", pl, 2)
            if not 1 <= n <= P.SOCK_MSG_MAX or not host.bulk_ok(off, n):
                return P.E_RANGE, b""
            data = host.bulk_read(off, n)
        now = self.clock()
        k["tok"] = min(16384.0, k["tok"] + (now - k["at"]) * 16384)
        k["at"] = now
        if k["tok"] < len(data) or k["msgs"].take(now):
            return P.E_RATE, struct.pack("<H", 1)
        k["tok"] -= len(data)
        return (P.OK if k["s"].send(data, bool(pl[1] & P.SKS_TEXT)) else P.E_NOTFOUND), b""

    def _sock_recv(self, pl, host):
        if len(pl) < 6:
            return P.E_BADREQ, b""
        k = self._sock(host, pl[0])
        if not k or k["open"]:
            return P.E_NOTFOUND, b""
        off, most = struct.unpack_from("<HH", pl, 2)
        if not 1 <= most <= P.SOCK_MSG_MAX or not host.bulk_ok(off, most):
            return P.E_RANGE, b""
        if len(k["s"].pending) >= P.SOCK_DEPTH:
            return P.E_BUSY, b""
        k["s"].pending.append((host.cur, off, most))
        self._sock_answers(host, k)
        return None, b""

    def _sock_close(self, pl, host):
        if not pl:
            return P.E_BADREQ, b""
        k = self._sock(host, pl[0])
        if not k or k["open"]:
            return P.E_NOTFOUND, b""
        k["s"].close(1000, P.SKW_GAME)
        k["s"].q.clear()
        self._sock_answers(host, k)
        del self.socks[id(host)]
        return P.OK, b""

    def _sock_answers(self, host, k):
        for slot, payload in k["s"].answers(host.bulk_write):
            host.reply(slot, P.OK, payload)

    def _sock_tick(self, host):
        k = self._sock(host)
        if not k:
            return
        if k["open"]:
            if k["s"].result is None:
                return
            st, payload = k["s"].result
            host.reply(k["open"], st, payload)
            k["open"] = None
            if st != P.OK:
                del self.socks[id(host)]
                return
        self._sock_answers(host, k)

    def end_session(self, host):
        k = self.socks.pop(id(host), None)
        if k:
            k["s"].close(1001, P.SKW_WITHDRAWN)
        for sid in list(self._streams(host)):
            self._close_stream(host, sid)
        job = self.file_jobs.get(host.app_id)
        if job and job["host"] is host:
            self._file_job_end(job)                # cancelled: the .part stays, for a RESUME
        res = self.hub.leave(host)
        if res:
            code, others = res
            for o in others:
                self._room_state(o, 4, 1, 1, code, b"\0" * 8)

    def call(self, op: int, pl: bytes, host) -> tuple[int, bytes]:
        with self.lock:
            fn = self._ops.get(op)
            if fn is None:
                return P.E_UNSUPPORTED, b""
            if P.OP_SERVICE[op] not in (P.SV_CORE, P.SV_LED, P.SV_ROOMS, P.SV_HTTP, P.SV_SOCKET):   # FETCH has limits of its own
                key = (host.app_id, self.account(host))
                b = self.buckets.setdefault(key, _Bucket(CLOUD_PER_MIN, 60, CLOUD_BURST))
                wait = b.take(self.clock())
                if wait:
                    return P.E_RATE, struct.pack("<H", min(0xFFFF, int(wait) + 1))
            return fn(self, pl, host)

    # ------------------------------------------------------------ core and led
    def _time(self, pl, host):
        now = self.clock()
        t = _dt.datetime.fromtimestamp(int(now), _dt.timezone.utc) + _dt.timedelta(minutes=self.tz)
        wd = (t.weekday() + 1) % 7
        return P.OK, struct.pack("<IhHBBBBBBB", int(now) & 0xFFFFFFFF, self.tz, t.year, t.month, t.day,
                                 t.hour, t.minute, t.second, wd, 1)

    def _led(self, pl, host):
        if len(pl) < 6 or pl[0] > 3:
            return P.E_BADREQ, b""
        if self.led_off:
            return P.E_DENIED, bytes([P.DENY_USER])
        mode, r, g, b, ms = struct.unpack_from("<BBBBH", pl)
        self.led_log.append((mode, r, g, b, min(ms, LED_MAX_MS)))
        return P.OK, b""

    def _identity(self, pl, host):
        pid = self.player_id(host)
        acc = self.account(host)
        shared = (acc, host.app_id) in self.share_nick and self.nick(host)
        nick = self.nick(host).encode()[:32] if shared else b""
        flags = (1 if not acc.startswith("device:") else 0) | (2 if shared else 0)
        return P.OK, pid + bytes([flags, len(nick)]) + nick

    # ------------------------------------------------------------ kv
    def _kvkey(self, host, scope: int, key: bytes):
        return (host.app_id, scope, self.account(host) if scope == 0 else "", key)

    def _kv_get(self, pl, host):
        if len(pl) < 6:
            return P.E_BADREQ, b""
        scope, klen, boff, bmax = struct.unpack_from("<BBHH", pl)
        key = pl[6:6 + klen]
        if scope > 1 or len(key) != klen or not KEY_RE.match(key):
            return P.E_BADREQ, b""
        if bmax and not host.bulk_ok(boff, bmax):
            return P.E_RANGE, b""
        ent = self.kv.get(self._kvkey(host, scope, key))
        if ent is None:
            return P.E_NOTFOUND, b""
        ver, val = ent
        if bmax == 0:
            if len(val) > KV_INLINE_MAX:
                return P.E_TOOBIG, struct.pack("<HI", len(val), ver)
            return P.OK, struct.pack("<HIBB", len(val), ver, 0, 0) + val
        if len(val) > bmax:
            return P.E_TOOBIG, struct.pack("<HI", len(val), ver)
        host.bulk_write(boff, val)
        return P.OK, struct.pack("<HIBB", len(val), ver, 1, 0)

    def _kv_put(self, pl, host):
        if len(pl) < 10:
            return P.E_BADREQ, b""
        scope, klen, boff, vlen, ifver = struct.unpack_from("<BBHHI", pl)
        key = pl[10:10 + klen]
        if scope != 0 or len(key) != klen or not KEY_RE.match(key):
            return P.E_BADREQ, b""
        if vlen > KV_VALUE_MAX:
            return P.E_TOOBIG, b""
        if boff == 0xFFFF:
            val = pl[10 + klen:10 + klen + vlen]
            if len(val) != vlen:
                return P.E_BADREQ, b""
        else:
            if not host.bulk_ok(boff, vlen):
                return P.E_RANGE, b""
            val = host.bulk_read(boff, vlen)
        k = self._kvkey(host, 0, key)
        cur = self.kv.get(k)
        if ifver and (cur is None or cur[0] != ifver):
            return P.E_CONFLICT, struct.pack("<I", cur[0] if cur else 0)
        mine = [(kk, v) for kk, v in self.kv.items() if kk[:3] == k[:3]]
        if cur is None and len(mine) >= KV_KEYS_MAX:
            return P.E_QUOTA, b""
        if sum(len(v[1]) for kk, v in mine if kk != k) + len(val) > KV_BYTES_MAX:
            return P.E_QUOTA, b""
        now = self.clock()
        w = [t for t in self.kv_writes.get(k[:3], []) if now - t < 3600]
        if len(w) >= KV_WRITES_PER_HOUR:
            return P.E_RATE, struct.pack("<H", int(3600 - (now - w[0])) + 1)
        w.append(now)
        self.kv_writes[k[:3]] = w
        ver = (cur[0] if cur else 0) + 1
        self.kv[k] = (ver, bytes(val))
        self._save()
        return P.OK, struct.pack("<I", ver)

    def _kv_del(self, pl, host):
        if len(pl) < 2:
            return P.E_BADREQ, b""
        scope, klen = pl[0], pl[1]
        key = pl[2:2 + klen]
        if scope != 0 or len(key) != klen or not KEY_RE.match(key):
            return P.E_BADREQ, b""
        self.kv.pop(self._kvkey(host, 0, key), None)
        self._save()
        return P.OK, b""

    # ------------------------------------------------------------ scores
    def _board(self, host, board: int):
        app = self.app(host.app_id)
        return self.scores.setdefault((host.app_id, board), {}), app.boards.get(board, "high")

    @staticmethod
    def _ranked(entries: dict, order: str):
        return sorted(entries.items(), key=lambda kv: (-kv[1][0] if order == "high" else kv[1][0], kv[1][1]))

    def _score_post(self, pl, host):
        if len(pl) < 6:
            return P.E_BADREQ, b""
        board, xlen, score = struct.unpack_from("<BBI", pl)
        extra = pl[6:6 + xlen]
        if board >= SCORE_BOARDS or xlen > SCORE_EXTRA_MAX or len(extra) != xlen:
            return P.E_BADREQ, b""
        acc = self.account(host)
        now = self.clock()
        last = self.last_post.get((host.app_id, board, acc))
        if last is not None and now - last < SCORE_POST_GAP_S:
            return P.E_RATE, struct.pack("<H", int(SCORE_POST_GAP_S - (now - last)) + 1)
        self.last_post[(host.app_id, board, acc)] = now
        entries, order = self._board(host, board)
        cur = entries.get(acc)
        better = cur is None or (score > cur[0] if order == "high" else score < cur[0])
        if better:
            entries[acc] = (score, now, self.player_id(host).hex(), self.nick(host), extra.hex())
            self._save()
        rank = [a for a, _ in self._ranked(entries, order)].index(acc) + 1
        return P.OK, struct.pack("<IIB", rank, entries[acc][0], 1 if better else 0)

    def _score_top(self, pl, host):
        if len(pl) < 4:
            return P.E_BADREQ, b""
        board, count, first = struct.unpack_from("<BBH", pl)
        if board >= SCORE_BOARDS or not 1 <= count <= 10:
            return P.E_BADREQ, b""
        entries, order = self._board(host, board)
        out = b""
        rows = self._ranked(entries, order)[first:first + count]
        for i, (acc, (score, _t, pid, nick, _x)) in enumerate(rows):
            name = self.name_for(acc, host.app_id, bytes.fromhex(pid), nick).encode("ascii", "replace")[:15]
            out += struct.pack("<II", first + i + 1, score) + name.ljust(16, b"\0")
        return P.OK, bytes([len(rows)]) + out

    def _score_me(self, pl, host):
        if len(pl) < 1 or pl[0] >= SCORE_BOARDS:
            return P.E_BADREQ, b""
        entries, order = self._board(host, pl[0])
        acc = self.account(host)
        if acc not in entries:
            return P.OK, struct.pack("<II", 0, 0)
        rank = [a for a, _ in self._ranked(entries, order)].index(acc) + 1
        return P.OK, struct.pack("<II", rank, entries[acc][0])

    # ------------------------------------------------------------ fetch (SPEC 1A, 8.8)
    def host_allowed(self, host, name: str) -> bool:
        app = self.app(host.app_id)
        if not app.registered and self.dev_open and not app.domains:
            return True                     # developer mode: any https host
        name = name.lower()
        for d in app.domains:
            h = d["host"].lower()
            if name == h or (d.get("wildcard") and name.endswith("." + h)):
                return True
        return False

    def domain_mode(self, host, name: str) -> str:
        if name.lower() in self.proxy_hosts:
            return "proxy"
        for d in self.app(host.app_id).domains:
            h = d["host"].lower()
            if name.lower() == h or (d.get("wildcard") and name.lower().endswith("." + h)):
                return d.get("mode", "direct")
        return "direct"

    def count_usage(self, app_id: bytes, owner: str, nbytes: int, opens: int) -> None:
        """The GameDB's statistics (no limit is drawn from them): bytes read and opens per game, owner, UTC day."""
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        with self.lock:
            u = self.usage.setdefault((app_id.hex(), owner, day), {"bytes": 0, "opens": 0})
            u["bytes"] += nbytes
            u["opens"] += opens

    def _streams(self, host) -> dict:
        return self.streams.setdefault(id(host), {})

    def _finish(self, st):
        if st.get("up") is not None:
            try:
                st["up"].close()
            except Exception:
                pass
            st["up"] = None

    def _close_stream(self, host, sid):
        st = self._streams(host).pop(sid, None)
        if st:
            self._finish(st)

    def _end_stream(self, st, status: int, payload: bytes = b""):
        """EOF (status OK) or an error: the connection goes, the record stays and answers every read behind it
        the same way until a close, the session's end, 30 s or a new open that needs its place (SPEC 8.8)."""
        self._finish(st)
        st["end"] = (status, payload)

    def fetch_check(self, host, url: bytes, method: str):
        """The GameDB's check of an open (FETCH_OPEN and FILE_FETCH): (status, url text, mode) -- shared
        by the mailbox and the server. 20 opens a minute for both together; no daily limit (SPEC 9)."""
        s = check_url(url, lambda name: self.host_allowed(host, name))
        if s is None:
            return P.E_DOMAIN, None, None
        b = self.buckets.setdefault(("fetch", host.app_id, self.account(host)), _Bucket(FETCH_PER_MIN, 60, FETCH_PER_MIN))
        if b.take(self.clock()):
            return P.E_RATE, None, None
        return P.OK, s, self.domain_mode(host, urllib.parse.urlsplit(s).hostname or "")

    def _fetch_open(self, pl, host):
        if len(pl) < 13:
            return P.E_BADREQ, b""
        method, flags, start, boff, blen, ctype, elen, ulen = struct.unpack_from("<BBIHHBBB", pl)
        etag, url = pl[13:13 + elen], pl[13 + elen:13 + elen + ulen]
        if method > 1 or flags & ~3 or flags == 3 or elen > 64 or len(etag) != elen or not ulen or len(url) != ulen \
                or ctype not in self.CTYPES or (flags & P.FO_RESUME and not start and False):
            return P.E_BADREQ, b""
        body = None
        if method == 1:
            if blen > HTTP_BODY_OUT_MAX:
                return P.E_TOOBIG, b""
            if not host.bulk_ok(boff, blen):
                return P.E_RANGE, b""
            body = host.bulk_read(boff, blen)
        streams = self._streams(host)
        if sum(1 for x in streams.values() if "end" not in x) >= FETCH_STREAMS:
            return P.E_BUSY, b""
        st, s, mode = self.fetch_check(host, url, "POST" if method else "GET")
        if st:
            return st, struct.pack("<H", 60) if st == P.E_RATE else b""
        hdr = {"X-SD2SNES-App": host.app_id.hex()}
        if body is not None:
            hdr["Content-Type"] = self.CTYPES[ctype]
        if flags & P.FO_RESUME:
            hdr["Range"] = f"bytes={start}-"
            if etag:
                hdr["If-Range"] = etag.decode("ascii", "replace")
        if flags & P.FO_COND and etag:
            hdr["If-None-Match"] = etag.decode("ascii", "replace")
        try:
            up = self.opener("POST" if method else "GET", s, hdr, body, lambda n: self.host_allowed(host, n))
        except RemoteError as e:
            return P.E_REMOTE, struct.pack("<H", e.detail)
        except TimeoutError:
            return P.E_TIMEOUT, b""
        up.proxy = mode == "proxy"
        maxb = self.app(host.app_id).limits.get("fetch_bytes", FETCH_MAX_BYTES)
        if up.total is not None and up.total - up.start > maxb:
            up.close()
            return P.E_TOOBIG, b""
        fl = (P.FR_NOT_MODIFIED if up.status == 304 else 0) | (P.FR_PROXY if up.proxy else 0) | \
             (P.FR_RANGES if up.ranges else 0) | (P.FR_PARTIAL if up.partial else 0) | \
             (P.FR_NO_LENGTH if up.total is None and up.status != 304 else 0)
        sid = 0
        if up.status != 304:
            if len(streams) >= FETCH_STREAMS:              # an ended stream's place: its id is retired
                old = min((k for k, x in streams.items() if "end" in x), key=lambda k: streams[k]["at"])
                self._close_stream(host, old)
            ids = self.next_sid.setdefault(id(host), [0])
            while True:                                   # ids roll (1-255): a retired one is never reused at once
                ids[0] = ids[0] % 255 + 1
                if ids[0] not in streams:
                    break
            sid = ids[0]
            streams[sid] = {"up": up, "delivered": 0, "at": self.clock(), "max": maxb, "start": up.start}
        et = up.etag.encode("ascii", "replace")[:64]
        ct = up.ctype.encode("ascii", "replace")[:32]
        return P.OK, struct.pack("<BBHII", sid, fl, up.status, up.total or 0, up.start) + \
            bytes([len(et)]) + et + bytes([len(ct)]) + ct

    def _fetch_read(self, pl, host):
        if len(pl) < 6:
            return P.E_BADREQ, b""
        sid, _, boff, mx = struct.unpack_from("<BBHH", pl)
        st = self._streams(host).get(sid)
        if st is None:
            return P.E_NOTFOUND, b""
        if not 1 <= mx <= P.FETCH_READ_MAX or not host.bulk_ok(boff, mx):
            return P.E_RANGE, b""
        now = self.clock()
        if "end" in st:                                  # a read behind the last one: the same end again
            st["at"] = now
            status, payload = st["end"]
            if status == P.OK:
                return P.OK, struct.pack("<IHBBIH", st["start"] + st["delivered"], 0, P.FD_EOF, 0, st["delivered"], boff)
            return status, payload
        if now - st["at"] > FETCH_IDLE_S:
            self._end_stream(st, P.E_TIMEOUT)
            return P.E_TIMEOUT, b""
        st["at"] = now
        left = st["max"] - st["delivered"]          # the per-download budget (NO_LENGTH answers)
        up = st["up"]
        if left <= 0:
            self._end_stream(st, P.E_QUOTA)
            return P.E_QUOTA, b""
        n = min(mx, left, self.net_chunk or mx)
        try:
            data = up.read(n)
        except RemoteError as e:
            self._end_stream(st, P.E_REMOTE, struct.pack("<H", e.detail))
            return P.E_REMOTE, struct.pack("<H", e.detail)
        except TimeoutError:
            self._end_stream(st, P.E_TIMEOUT)
            return P.E_TIMEOUT, b""
        off = up.start + st["delivered"]
        host.bulk_write(boff, data)
        st["delivered"] += len(data)
        eof = (not data) or (up.total is not None and up.start + st["delivered"] >= up.total)
        if eof:
            self._end_stream(st, P.OK)
        return P.OK, struct.pack("<IHBBIH", off, len(data), P.FD_EOF if eof else 0, 0, st["delivered"], boff)

    def _fetch_close(self, pl, host):
        if len(pl) < 1:
            return P.E_BADREQ, b""
        self._close_stream(host, pl[0])
        return P.OK, b""

    CTYPES = {0: "application/octet-stream", 1: "application/json", 2: "text/plain",
              3: "application/x-www-form-urlencoded"}

    # ------------------------------------------------------------ files (SPEC 8.12)
    @property
    def sdk_dir(self) -> Path:
        if self._sdk_dir is None:
            self._sdk_dir = tempfile.mkdtemp(prefix="lkmock-card-")
        return Path(self._sdk_dir)

    def folder(self, app_id: bytes) -> Path:
        """The game's folder: /sd2snes/sdk/<app_id in 16 lowercase hex>/."""
        return self.sdk_dir / app_id.hex()

    @staticmethod
    def file_name(raw: bytes) -> str | None:
        """A valid name (1-32 of [A-Za-z0-9._-], not starting with '.', not ending in .part), or None."""
        try:
            n = raw.decode("ascii")
        except UnicodeDecodeError:
            return None
        if not FILE_NAME_RE.fullmatch(n) or n.lower().endswith(PART):
            return None
        return n

    @staticmethod
    def _find(folder: Path, name: str) -> Path | None:
        """The entry named `name` without regard to case (FAT), or None."""
        if not folder.is_dir():
            return None
        low = name.lower()
        for p in folder.iterdir():
            if p.name.lower() == low and p.is_file():
                return p
        return None

    def _entries(self, folder: Path) -> list[tuple[str, int]]:
        if not folder.is_dir():
            return []
        out = [(p.name, p.stat().st_size) for p in folder.iterdir()
               if p.is_file() and self.file_name(p.name.encode("ascii", "replace")) is not None]
        return sorted(out, key=lambda e: e[0].lower())

    def _free_bytes(self) -> int | None:
        if self.card_free_kb is not None:
            return None if self.card_free_kb == 0xFFFFFFFF else self.card_free_kb * 1024
        try:
            d = self.sdk_dir
            d.mkdir(parents=True, exist_ok=True)
            return shutil.disk_usage(d).free
        except OSError:
            return None

    def _ff_answer(self, http: int, size: int, flags: int, etag: str) -> bytes:
        et = etag.encode("ascii", "replace")[:64]
        return struct.pack("<HIBB", http, size & 0xFFFFFFFF, flags, len(et)) + et

    def _file_fetch(self, pl, host):
        if len(pl) < 5:
            return P.E_BADREQ, b""
        method, flags, nlen, elen, ulen = pl[:5]
        raw = pl[5:5 + nlen]
        etag = pl[5 + nlen:5 + nlen + elen]
        url = pl[5 + nlen + elen:5 + nlen + elen + ulen]
        if method != 0 or flags & ~3 or flags == 3 or elen > 64 or len(etag) != elen or not ulen \
                or len(url) != ulen or len(raw) != nlen:
            return P.E_BADREQ, b""
        name = self.file_name(raw)
        if name is None:
            return P.E_BADREQ, b""
        if not self.card_fileoff:
            return P.E_UNSUPPORTED, b""
        if host.app_id in self.file_jobs:
            return P.E_BUSY, b""                          # one FILE_FETCH at a time per game
        st, s, mode = self.fetch_check(host, url, "GET")
        if st:
            return st, struct.pack("<H", 60) if st == P.E_RATE else b""
        folder = self.folder(host.app_id)
        final = self._find(folder, name)
        target = final.name if final else name             # the name the card already has, any case
        part = self._find(folder, target + PART) or folder / (target + PART)
        start = part.stat().st_size if flags & P.FO_RESUME and part.exists() else 0
        hdr = {"X-SD2SNES-App": host.app_id.hex()}
        if start:
            hdr["Range"] = f"bytes={start}-"
            if etag:
                hdr["If-Range"] = etag.decode("ascii", "replace")
        if flags & P.FO_COND and etag:
            hdr["If-None-Match"] = etag.decode("ascii", "replace")
        try:
            up = self.opener("GET", s, hdr, None, lambda n: self.host_allowed(host, n))
        except RemoteError as e:
            return P.E_REMOTE, struct.pack("<H", e.detail)
        except TimeoutError:
            return P.E_TIMEOUT, b""
        up.proxy = mode == "proxy"
        fl = (P.FR_NOT_MODIFIED if up.status == 304 else 0) | (P.FR_PROXY if up.proxy else 0) | \
             (P.FR_PARTIAL if up.partial else 0)
        if up.status not in (200, 206):                    # 304, or an HTTP error: the file is left alone
            up.close()
            return P.OK, self._ff_answer(up.status, final.stat().st_size if final else 0, fl, up.etag)
        have = start if up.partial else 0
        if up.partial and up.start != start:
            up.close()
            return P.E_REMOTE, struct.pack("<H", P.REMOTE_CONNECT)
        limit = self.app(host.app_id).limits.get("file_bytes", FILE_MAX_BYTES)
        free = self._free_bytes()
        if up.total is not None and (up.total > limit or (free is not None and up.total - have > free)):
            up.close()
            return P.E_TOOBIG, b""
        folder.mkdir(parents=True, exist_ok=True)
        fh = open(part, "ab" if have else "wb")
        self.file_jobs[host.app_id] = {"host": host, "slot": host.cur, "up": up, "fh": fh, "part": part,
                                       "final": folder / target, "have": have, "total": up.total, "limit": limit,
                                       "flags": fl, "http": up.status, "etag": up.etag, "ev": have}
        return None, b""                                   # answered by tick(), piece by piece

    def _file_job_end(self, job, keep_part: bool = True):
        self.file_jobs.pop(job["host"].app_id, None)
        for c in (job["fh"].close, job["up"].close):
            try:
                c()
            except Exception:
                pass
        if not keep_part:
            job["part"].unlink(missing_ok=True)

    def tick(self, host):
        """One look's share of a running FILE_FETCH: at most FILE_POLL_BYTES, a FILE_PROGRESS event at most
        every 64 KB, and the answer at the end. Called by the host at every poll."""
        with self.lock:
            self._sock_tick(host)
            job = self.file_jobs.get(host.app_id)
            if job is None or job["host"] is not host:
                return
            slot, budget, eof = job["slot"], FILE_POLL_BYTES, False
            try:
                while budget > 0:
                    data = job["up"].read(min(budget, self.net_chunk or budget))
                    if not data:
                        eof = True
                        break
                    job["fh"].write(data)
                    job["have"] += len(data)
                    budget -= len(data)
                    if job["have"] > job["limit"]:
                        self._file_job_end(job, keep_part=False)
                        return host.reply(slot, P.E_TOOBIG)
                    if job["total"] is not None and job["have"] >= job["total"]:
                        eof = True
                        break
            except RemoteError as e:
                self._file_job_end(job)
                return host.reply(slot, P.E_REMOTE, struct.pack("<H", e.detail))
            except TimeoutError:
                self._file_job_end(job)
                return host.reply(slot, P.E_TIMEOUT)
            except OSError:
                self._file_job_end(job)
                return host.reply(slot, P.E_INTERNAL)
            if not eof and job["have"] - job["ev"] >= FILE_PROGRESS_EVERY:
                job["ev"] = job["have"]
                host.event(P.EV_FILE_PROGRESS, struct.pack("<B3xII", slot.tag, job["have"], job["total"] or 0))
            if eof:
                self._file_job_end(job)
                if job["total"] is not None and job["have"] < job["total"]:
                    return host.reply(slot, P.E_REMOTE, struct.pack("<H", P.REMOTE_CONNECT))   # cut short
                os.replace(job["part"], job["final"])
                host.reply(slot, P.OK, self._ff_answer(job["http"], job["have"], job["flags"], job["etag"]))

    def _file_list(self, pl, host):
        if len(pl) < 2:
            return P.E_BADREQ, b""
        first = struct.unpack_from("<H", pl)[0]
        ents = self._entries(self.folder(host.app_id))
        out, n = b"", 0
        for name, size in ents[first:]:
            e = bytes([len(name)]) + name.encode() + struct.pack("<I", min(size, 0xFFFFFFFF))
            if 3 + len(out) + len(e) > P.MAX_PAYLOAD:
                break
            out += e
            n += 1
        return P.OK, struct.pack("<BH", n, len(ents)) + out

    def _file_read(self, pl, host):
        if len(pl) < 9:
            return P.E_BADREQ, b""
        nlen, off, boff, mx = struct.unpack_from("<BIHH", pl)
        name = self.file_name(pl[9:9 + nlen]) if len(pl) >= 9 + nlen else None
        if name is None:
            return P.E_BADREQ, b""
        if not 1 <= mx <= P.FILE_READ_MAX or not host.bulk_ok(boff, mx):
            return P.E_RANGE, b""
        p = self._find(self.folder(host.app_id), name)
        if p is None:
            return P.E_NOTFOUND, b""
        size = p.stat().st_size
        if not self.card_fileoff and size > 65536:
            return P.E_UNSUPPORTED, b""
        with open(p, "rb") as f:
            f.seek(min(off, size))
            data = f.read(mx) if off < size else b""
        host.bulk_write(boff, data)
        eof = off + len(data) >= size
        return P.OK, struct.pack("<IHBBIH", off, len(data), P.FD_EOF if eof else 0, 0, size, boff)

    def _file_delete(self, pl, host):
        if len(pl) < 1:
            return P.E_BADREQ, b""
        name = self.file_name(pl[1:1 + pl[0]]) if len(pl) >= 1 + pl[0] else None
        if name is None:
            return P.E_BADREQ, b""
        job = self.file_jobs.get(host.app_id)
        if job and job["final"].name.lower() == name.lower():
            return P.E_BUSY, b""
        folder = self.folder(host.app_id)
        gone = 0
        for n in (name, name + PART):                      # the file and an unfinished download of it
            p = self._find(folder, n)
            if p is not None:
                p.unlink()
                gone += 1
        return (P.OK, b"") if gone else (P.E_NOTFOUND, b"")

    def _file_space(self, pl, host):
        folder = self.folder(host.app_id)
        used = sum(p.stat().st_size for p in folder.iterdir() if p.is_file()) if folder.is_dir() else 0
        free = self._free_bytes()
        kb = 0xFFFFFFFF if free is None else min(free // 1024, 0xFFFFFFFE)
        return P.OK, struct.pack("<IIH", kb, min(used, 0xFFFFFFFF), min(len(self._entries(folder)), 0xFFFF))

    # ------------------------------------------------------------ presence
    def _presence(self, pl, host):
        if len(pl) < 1 or pl[0] > PRESENCE_MAX or len(pl) < 1 + pl[0]:
            return P.E_BADREQ, b""
        if not self.presence_on:
            return P.E_DENIED, bytes([P.DENY_USER])
        self.presence[(host.app_id, self.account(host))] = pl[1:1 + pl[0]].decode("ascii", "replace")
        return P.OK, b""

    # ------------------------------------------------------------ rooms
    def _room_state(self, host, state, seat, reason, code, peer_pid):
        self._post_event(host, P.EV_ROOM_STATE, bytes([state, seat, reason]) + code.encode().ljust(6, b"\0")[:6]
                         + peer_pid)

    def _room_create(self, pl, host):
        code = self.hub.create(host, host.app_id)
        self._room_state(host, 1, 0, 0, code, b"\0" * 8)
        return P.OK, b""

    def _room_join(self, pl, host):
        if len(pl) < 6:
            return P.E_BADREQ, b""
        code = pl[:6].decode("ascii", "replace").upper()
        r = self.hub.join(host, host.app_id, code)
        if r != P.OK:
            return r, b""
        _, room = self.hub.room_of(host)
        a, b = room["seats"]
        self._room_state(a, 3, 0, 0, code, self.player_id(b))
        self._room_state(b, 3, 1, 0, code, self.player_id(a))
        return P.OK, b""

    def _room_leave(self, pl, host):
        self.end_session(host)
        return P.OK, b""

    def _peer_send(self, pl, host):
        if len(pl) < 2 or len(pl) > 1 + PEER_MAX:
            return P.E_BADREQ, b""
        code, room = self.hub.room_of(host)
        if room is None or len(room["seats"]) != 2:
            return P.E_NOTFOUND, b""
        for o in room["seats"]:
            if o is not host:
                o.event(P.EV_PEER_DATA, pl)
        return P.OK, b""

    _ops = {
        P.OP_TIME: _time, P.OP_LED: _led, P.OP_IDENTITY: _identity,
        P.OP_KV_GET: _kv_get, P.OP_KV_PUT: _kv_put, P.OP_KV_DEL: _kv_del,
        P.OP_SCORE_POST: _score_post, P.OP_SCORE_TOP: _score_top, P.OP_SCORE_ME: _score_me,
        P.OP_FETCH_OPEN: _fetch_open, P.OP_FETCH_READ: _fetch_read, P.OP_FETCH_CLOSE: _fetch_close,
        P.OP_FILE_FETCH: _file_fetch, P.OP_FILE_LIST: _file_list, P.OP_FILE_READ: _file_read,
        P.OP_FILE_DELETE: _file_delete, P.OP_FILE_SPACE: _file_space,
        P.OP_PRESENCE: _presence,
        P.OP_ROOM_CREATE: _room_create, P.OP_ROOM_JOIN: _room_join, P.OP_ROOM_LEAVE: _room_leave,
        P.OP_PEER_SEND: _peer_send,
        P.OP_SOCK_OPEN: _sock_open, P.OP_SOCK_SEND: _sock_send, P.OP_SOCK_RECV: _sock_recv,
        P.OP_SOCK_CLOSE: _sock_close,
    }

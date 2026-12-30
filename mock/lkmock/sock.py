# SPDX-License-Identifier: MIT
from __future__ import annotations

import struct
import threading
import urllib.parse
from collections import deque

from . import proto as P

OPEN_S = 10
PING_S = 30


def check_ws_url(url: bytes, allowed, plain_hosts=()) -> str | None:
    try:
        s = url.decode("ascii")
        u = urllib.parse.urlsplit(s)
        port, name = u.port, u.hostname
    except ValueError:
        return None
    if not s or len(s) > 235 or any(c <= " " or c == "\x7f" for c in s) or "#" in s or "@" in u.netloc or not name:
        return None
    if u.scheme == "ws":
        return s if name in plain_hosts else None
    if u.scheme != "wss" or port not in (None, 443) or "[" in u.netloc or name.replace(".", "").isdigit():
        return None
    return s if allowed(name) else None


class Sock:
    def __init__(self, sid: int, url: str, app_id: bytes, latest: bool, opened):
        self.sid, self.url, self.app_id, self.latest = sid, url, app_id, latest
        self.lock = threading.Condition()
        self.q: deque = deque()
        self.pending: deque = deque()
        self.state = "opening"
        self.dropped = self.bytes = 0
        self.code = self.why = 0
        self.ws = None
        self.opened = opened
        self.result = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            from websockets.exceptions import InvalidStatus
            from websockets.sync.client import connect
        except ImportError:
            self.result = (P.E_UNSUPPORTED, b"")
            return
        try:
            ws = connect(self.url, open_timeout=OPEN_S, compression=None, max_size=P.SOCK_MSG_MAX, proxy=None,
                         ping_interval=PING_S, ping_timeout=PING_S, user_agent_header="sd2snes-link-sdk/1",
                         additional_headers={"X-SD2SNES-App": self.app_id.hex()})
        except InvalidStatus as e:
            self.result = (P.E_REMOTE, struct.pack("<HH", P.REMOTE_HTTP, e.response.status_code))
            return
        except TimeoutError:
            self.result = (P.E_TIMEOUT, b"")
            return
        except Exception:
            self.result = (P.E_REMOTE, struct.pack("<H", P.REMOTE_CONNECT))
            return
        with self.lock:
            if self.state != "opening":
                ws.close(1001)
                return
            self.ws = ws
            self.state = "open"
            self.result = (P.OK, struct.pack("<BBH", self.sid, 0, P.SOCK_MSG_MAX))
        self._read(ws)

    def _read(self, ws):
        from websockets.exceptions import ConnectionClosed
        try:
            while True:
                m = ws.recv()
                text = isinstance(m, str)
                self._arrived(text, m.encode() if text else m)
        except ConnectionClosed as e:
            if e.rcvd and (e.rcvd_then_sent or not e.sent):
                self._end(e.rcvd.code, P.SKW_SERVER)
            elif e.sent and e.sent.code in (1002, 1003, 1007, 1009):
                self._end(e.sent.code, P.SKW_PROTOCOL)
            else:
                self._end(1006, P.SKW_LOST)
        except Exception:
            self._end(1006, P.SKW_LOST)

    def _arrived(self, text: bool, data: bytes):
        with self.lock:
            self.bytes += len(data)
            if self.latest:
                for i, (t, d) in enumerate(self.q):
                    if t == text and d[:1] == data[:1]:
                        del self.q[i]
                        self.dropped += 1
                        break
                if len(self.q) == P.SOCK_QUEUE:
                    self.q.popleft()
                    self.dropped += 1
            else:
                while len(self.q) == P.SOCK_QUEUE and self.state == "open":
                    self.lock.wait()
            self.q.append((text, data))

    def _end(self, code: int, why: int):
        with self.lock:
            if self.state != "ended":
                self.state, self.code, self.why = "ended", code, why
            self.lock.notify_all()

    def close(self, code: int, why: int):
        ws = self.ws
        self._end(code, why)
        if ws:
            threading.Thread(target=ws.close, args=(code,), daemon=True).start()

    def send(self, data, text: bool) -> bool:
        try:
            self.ws.send(data.decode("utf-8", "replace") if text else data)
        except Exception:
            return False
        self.bytes += len(data)
        return True

    def answers(self, bulk_write):
        out = []
        with self.lock:
            while self.pending and (self.q or self.state == "ended"):
                slot, off, most = self.pending.popleft()
                n = whole = flags = code = why = 0
                if self.q:
                    text, data = self.q.popleft()
                    whole, n = len(data), min(len(data), most)
                    flags = (P.SKR_TEXT if text else 0) | (P.SKR_CUT if n < whole else 0)
                    if n:
                        bulk_write(off, data[:n])
                else:
                    flags, code, why = P.SKR_CLOSED, self.code, self.why
                out.append((slot, struct.pack("<BBHHHHHB", self.sid, flags, n, whole, off, min(self.dropped, 0xFFFF), code, why)))
                self.dropped = 0
            self.lock.notify_all()
        return out

# server.py -- the developer-mode SDK server (SPEC.md 11.3, 12.5): the cloud's /v1/sdk/* routes over
# the mock's Services, for a real Link whose developer mode points at this machine.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import struct
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import proto as P
from .fetch import RemoteError
from .services import FETCH_MAX_BYTES, FILE_MAX_BYTES, Services

ERR = {P.E_BADREQ: (400, "bad_request"), P.E_DENIED: (403, "not_registered"), P.E_NOTFOUND: (404, "not_found"),
       P.E_CONFLICT: (409, "conflict"), P.E_TOOBIG: (413, "too_large"), P.E_RATE: (429, "rate"),
       P.E_QUOTA: (429, "quota"), P.E_DOMAIN: (403, "domain"), P.E_RANGE: (400, "bad_request"),
       P.E_TIMEOUT: (504, "timeout"), P.E_REMOTE: (502, "remote"), P.E_OFFLINE: (503, "sdk_disabled"),
       P.E_UNSUPPORTED: (404, "not_found"), P.E_INTERNAL: (500, "internal")}


class Caller:
    """One request's device as the Services see a console: app, account, and a private bulk area."""

    def __init__(self, app_id: bytes, account: str, nick: str = ""):
        self.app_id, self.account, self.nick = app_id, account, nick
        self.bulk = bytearray(0x10000)

    def bulk_ok(self, off, n):
        return 0 <= off and n >= 0 and off + n <= len(self.bulk)

    def bulk_read(self, off, n):
        return bytes(self.bulk[off:off + n])

    def bulk_write(self, off, data):
        self.bulk[off:off + len(data)] = data

    def event(self, op, payload):
        pass


def make_handler(sv: Services):
    tickets: dict = {}
    class H(BaseHTTPRequestHandler):
        server_version = "lkmock/1"

        def log_message(self, *a):
            pass

        def _json(self, code: int, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _err(self, status: int, payload: bytes = b""):
            code, name = ERR.get(status, (500, "internal"))
            body = {"error": name, "message": name}
            if status == P.E_RATE and len(payload) >= 2:
                body["retry_after"] = struct.unpack_from("<H", payload)[0]
            if status == P.E_CONFLICT and len(payload) >= 4:
                body["version"] = struct.unpack_from("<I", payload)[0]
            self._json(code, body)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 16384:
                raise ValueError("too large")
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _caller(self, app_hex: str) -> Caller | None:
            try:
                app = bytes.fromhex(app_hex)
            except ValueError:
                return None
            if len(app) != 8:
                return None
            tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            return Caller(app, f"dev:{tok}" if tok else "developer")

        def _route(self, method: str):
            u = urllib.parse.urlsplit(self.path)
            q = urllib.parse.parse_qs(u.query)
            path = u.path.removeprefix("/api/link-cloud")
            try:
                body = self._body() if method in ("POST", "PUT") else {}
            except ValueError:
                return self._json(400, {"error": "bad_request", "message": "body"})
            m = re.fullmatch(r"/v1/sdk/apps/([0-9a-f]{16})", path)
            if m and method == "GET":
                app = sv.app(bytes.fromhex(m.group(1)))
                return self._json(200, {"app_id": m.group(1), "name": app.name, "enabled": app.enabled,
                                        "registered": app.registered, "dev": not app.registered,
                                        "services": app.services, "domains": app.domains,
                                        "sockets": bool(app.services & P.SV_SOCKET),
                                        "boards": [{"id": k, "order": v} for k, v in app.boards.items()]})
            m = re.fullmatch(r"/v1/sdk/identity/([0-9a-f]{16})", path)
            if m and method == "GET":
                c = self._caller(m.group(1))
                st, pl = sv.call(P.OP_IDENTITY, b"", c)
                nick = pl[10:10 + pl[9]].decode() if st == P.OK and pl[9] else None
                return self._json(200, {"player_id": pl[:8].hex(), "paired": bool(pl[8] & 1), "nick": nick})
            m = re.fullmatch(r"/v1/sdk/kv/([0-9a-f]{16})/([01])/([A-Za-z0-9._-]{1,32})", path)
            if m:
                c = self._caller(m.group(1))
                scope, key = int(m.group(2)), m.group(3).encode()
                if method == "GET":
                    st, pl = sv.call(P.OP_KV_GET, struct.pack("<BBHH", scope, len(key), 0, 4096) + key, c)
                    if st != P.OK:
                        return self._err(st, pl)
                    ln, ver = struct.unpack_from("<HI", pl)
                    return self._json(200, {"version": ver, "value_b64": base64.b64encode(c.bulk[:ln]).decode()})
                if method == "PUT":
                    try:
                        val = base64.b64decode(body.get("value_b64", ""), validate=True)
                    except ValueError:
                        return self._json(400, {"error": "bad_request", "message": "value_b64"})
                    c.bulk_write(0, val)
                    st, pl = sv.call(P.OP_KV_PUT, struct.pack("<BBHHI", scope, len(key), 0, len(val),
                                                              int(body.get("if_version") or 0)) + key, c)
                    if st != P.OK:
                        return self._err(st, pl)
                    return self._json(200, {"version": struct.unpack("<I", pl)[0]})
                if method == "DELETE":
                    st, pl = sv.call(P.OP_KV_DEL, bytes([scope, len(key)]) + key, c)
                    return self._json(200, {"ok": True}) if st == P.OK else self._err(st, pl)
            m = re.fullmatch(r"/v1/sdk/scores/([0-9a-f]{16})/(\d{1,2})(/me)?", path)
            if m:
                c = self._caller(m.group(1))
                board = int(m.group(2))
                if method == "POST" and not m.group(3):
                    extra = base64.b64decode(body.get("extra_b64", "")) if body.get("extra_b64") else b""
                    st, pl = sv.call(P.OP_SCORE_POST, struct.pack("<BBI", board, len(extra),
                                                                  int(body.get("score", -1)) & 0xFFFFFFFF) + extra, c)
                    if st != P.OK:
                        return self._err(st, pl)
                    rank, best, imp = struct.unpack("<IIB", pl)
                    return self._json(200, {"rank": rank, "best": best, "improved": bool(imp)})
                if method == "GET" and m.group(3):
                    st, pl = sv.call(P.OP_SCORE_ME, bytes([board]), c)
                    if st != P.OK:
                        return self._err(st, pl)
                    rank, score = struct.unpack("<II", pl)
                    return self._json(200, {"rank": rank, "score": score})
                if method == "GET":
                    first, count = int(q.get("first", ["0"])[0]), int(q.get("count", ["10"])[0])
                    st, pl = sv.call(P.OP_SCORE_TOP, struct.pack("<BBH", board, count, first), c)
                    if st != P.OK:
                        return self._err(st, pl)
                    rows = [struct.unpack_from("<II16s", pl, 1 + 24 * i) for i in range(pl[0])]
                    return self._json(200, {"entries": [{"rank": r, "score": s, "name": n.rstrip(b"\0").decode()}
                                                        for r, s, n in rows]})
            if path == "/v1/sdk/presence" and method == "POST":
                c = self._caller(str(body.get("app_id", "")))
                text = str(body.get("text", "")).encode("ascii", "replace")[:64]
                st, pl = sv.call(P.OP_PRESENCE, bytes([len(text)]) + text, c) if c else (P.E_BADREQ, b"")
                return self._json(200, {"ok": True}) if st == P.OK else self._err(st, pl)
            if path == "/v1/sdk/fetch" and method == "POST":         # the check of an open (SPEC 1A)
                c = self._caller(str(body.get("app_id", "")))
                if c is None:
                    return self._json(400, {"error": "bad_request", "message": "app_id"})
                target = body.get("target", "memory")      # FETCH_OPEN = memory, FILE_FETCH = file (SPEC 8.12)
                if target not in ("memory", "file", "socket"):
                    return self._json(400, {"error": "bad_request", "message": "target"})
                if target != "memory" and body.get("method", "GET") != "GET":
                    return self._json(400, {"error": "bad_request", "message": "method"})
                if target == "socket":
                    old = body.get("renew")
                    host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
                    if old is not None:
                        t = tickets.get(str(old))
                        if t is None or (t[0], t[1], t[2]) != (c.app_id, c.account, str(body.get("url", ""))) or t[2] in sv.withdrawn:
                            return self._json(403, {"error": "not_registered", "message": "renew"})
                        return self._json(200, {"mode": "direct", "ticket": old, "ttl": sv.sock_ttl, "target": target})
                    st, url = sv.sock_check(c, str(body.get("url", "")).encode(), {host})
                    if st != P.OK:
                        return self._err(st, struct.pack("<H", 60) if st == P.E_RATE else b"")
                    ticket = hmac.new(sv.secret, f"{c.app_id.hex()}|{c.account}|{url}|socket".encode(), hashlib.sha256).hexdigest() * 8
                    tickets[ticket] = (c.app_id, c.account, url, "direct", 1 << 40)
                    sv.count_usage(c.app_id, c.account, 0, 1)
                    return self._json(200, {"mode": "direct", "ticket": ticket, "ttl": sv.sock_ttl, "target": target})
                st, url, mode = sv.fetch_check(c, str(body.get("url", "")).encode(), body.get("method", "GET"))
                if st != P.OK:
                    return self._err(st, struct.pack("<H", 60) if st == P.E_RATE else b"")
                app = sv.app(c.app_id)
                ticket = hmac.new(sv.secret, f"{c.app_id.hex()}|{c.account}|{url}".encode(), hashlib.sha256).hexdigest() * 8
                limit = app.limits.get("file_bytes", FILE_MAX_BYTES) if target == "file" \
                    else app.limits.get("fetch_bytes", FETCH_MAX_BYTES)
                tickets[ticket] = (c.app_id, c.account, url, mode, limit)
                sv.count_usage(c.app_id, c.account, 0, 1)
                return self._json(200, {"mode": mode, "ticket": ticket, "ttl": 600, "target": target,
                                        "max_bytes": limit})
            if path == "/v1/sdk/proxy" and method == "POST":         # the GameDB fetches it (mode proxy)
                t = tickets.get(str(body.get("ticket", "")))
                if t is None:
                    return self._json(403, {"error": "ticket", "message": "unknown ticket"})
                hdr = {}
                if body.get("start"):
                    hdr["Range"] = f"bytes={int(body['start'])}-"
                if body.get("if_range"):
                    hdr["If-Range"] = str(body["if_range"])
                if body.get("if_none_match"):
                    hdr["If-None-Match"] = str(body["if_none_match"])
                c = Caller(t[0], t[1])
                try:
                    up = sv.opener(body.get("method", "GET"), t[2], hdr,
                                   base64.b64decode(body["body_b64"]) if body.get("body_b64") else None,
                                   lambda n: sv.host_allowed(c, n))
                except RemoteError as e:
                    return self._json(502, {"error": "remote", "message": str(e), "detail": e.detail})
                data = b""
                while chunk := up.read(65536):
                    data += chunk
                data = data[:t[4]]
                sv.count_usage(t[0], t[1], len(data), 0)         # a proxy fetch is counted here (the GameDB's way)
                self.send_response(200)
                for k, v in (("X-SDK-Status", up.status), ("X-SDK-Total", "" if up.total is None else up.total),
                             ("X-SDK-Start", up.start), ("X-SDK-ETag", up.etag), ("X-SDK-Type", up.ctype),
                             ("X-SDK-Ranges", int(up.ranges)), ("Content-Length", len(data))):
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/v1/sdk/fetch/report" and method == "POST":   # what the game really read (SPEC 11.3)
                t = tickets.get(str(body.get("ticket", "")))
                tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
                if t is None or t[1] != (f"dev:{tok}" if tok else "developer"):
                    return self._json(403, {"error": "ticket", "message": "unknown ticket"})
                n = body.get("bytes")
                if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                    return self._json(400, {"error": "bad_request", "message": "bytes"})
                if t[3] == "direct":                              # a proxy fetch was counted by the proxy itself
                    sv.count_usage(t[0], t[1], min(n, t[4]), 0)
                return self._json(200, {"ok": True})
            return self._json(404, {"error": "not_found", "message": path})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_PUT(self):
            self._route("PUT")

        def do_DELETE(self):
            self._route("DELETE")
    return H


def serve(sv: Services, host: str = "127.0.0.1", port: int = 8790) -> ThreadingHTTPServer:
    """Starts the server in a thread and returns it (server.shutdown() stops it)."""
    httpd = ThreadingHTTPServer((host, port), make_handler(sv))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd

# fetch.py -- FETCH (SPEC.md 1A, 8.8): the upstream side of a stream, for the mock
# SPDX-License-Identifier: MIT
#
# An upstream is opened with the conditional/range headers a FETCH_OPEN asked for and is then read
# in pieces as the game asks (flow control is the game's). Site serves bytes from memory with the
# HTTP semantics that matter here (ETag, If-None-Match, Range, If-Range); real_open goes to the
# network, refusing private addresses and redirects to hosts that are not approved.
from __future__ import annotations

import hashlib
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from . import proto as P


class RemoteError(Exception):
    def __init__(self, detail: int, why: str = ""):
        super().__init__(why or f"remote {detail}")
        self.detail = detail


@dataclass
class Upstream:
    status: int
    total: int | None                 # the resource's length (None = not known)
    start: int = 0                    # offset of the first byte read() gives
    etag: str = ""
    ctype: str = ""
    ranges: bool = False
    partial: bool = False
    proxy: bool = False
    _read: Callable[[int], bytes] = field(default=lambda n: b"", repr=False)
    _close: Callable[[], None] = field(default=lambda: None, repr=False)

    def read(self, n: int) -> bytes:
        return self._read(n)

    def close(self):
        self._close()


class Site:
    """Resources in memory: url -> bytes (ETag = a hash of the bytes)."""

    def __init__(self):
        self.res: dict[str, tuple[bytes, str, str]] = {}
        self.log: list[tuple] = []
        self.fail_after: dict[str, int] = {}     # url -> bytes after which the connection breaks (once)

    def put(self, url: str, data: bytes, ctype: str = "application/octet-stream", etag: str | None = None):
        self.res[url] = (data, etag or '"' + hashlib.sha1(data).hexdigest()[:16] + '"', ctype)

    def open(self, method: str, url: str, headers: dict, body: bytes | None, allowed) -> Upstream:
        self.log.append((method, url, dict(headers), body))
        if url not in self.res:
            msg = b"not found"
            return Upstream(404, len(msg), _read=_reader(msg), ctype="text/plain")
        data, etag, ctype = self.res[url]
        if method == "POST":
            out = b"echo:" + (body or b"")
            return Upstream(200, len(out), _read=_reader(out), ctype="text/plain")
        if headers.get("If-None-Match") == etag:
            return Upstream(304, None, etag=etag, ctype=ctype)
        start = 0
        rng = headers.get("Range")
        if rng and rng.startswith("bytes=") and headers.get("If-Range", etag) == etag:
            start = min(int(rng[6:].rstrip("-")), len(data))
        body_out = data[start:]
        brk = self.fail_after.pop(url, None)
        return Upstream(206 if start else 200, len(data), start, etag, ctype, True, bool(start),
                        _read=_reader(body_out, brk))


def _reader(data: bytes, break_after: int | None = None):
    pos = [0]

    def read(n: int) -> bytes:
        if break_after is not None and pos[0] >= break_after:
            raise RemoteError(P.REMOTE_CONNECT, "connection reset")
        lim = len(data) if break_after is None else min(len(data), break_after)
        out = data[pos[0]:min(lim, pos[0] + n)]
        pos[0] += len(out)
        return out
    return read


def check_url(url: bytes, allowed: Callable[[str], bool]) -> str | None:
    """The URL as text if FETCH may open it (SPEC 8.8), else None."""
    try:
        s = url.decode("ascii")
    except UnicodeDecodeError:
        return None
    if not s or any(c <= " " for c in s):
        return None
    u = urllib.parse.urlsplit(s)
    try:
        port = u.port
    except ValueError:
        return None
    if u.scheme != "https" or u.username or u.password or port not in (None, 443) or not u.hostname:
        return None
    return s if allowed(u.hostname) else None


def _public(host: str):
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise RemoteError(P.REMOTE_DNS, "dns")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved \
                or ip in ipaddress.ip_network("100.64.0.0/10"):
            raise RemoteError(P.REMOTE_PRIVATE, "private address")


def real_open(method: str, url: str, headers: dict, body: bytes | None, allowed) -> Upstream:
    """A real HTTPS request (the Link's direct mode, done from the computer)."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    for _ in range(4):
        _public(urllib.parse.urlsplit(url).hostname or "")
        req = urllib.request.Request(url, data=body, method=method,
                                     headers={"User-Agent": "sd2snes-link-sdk/1", "Accept-Encoding": "identity", **headers})
        try:
            r = opener.open(req, timeout=10)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                nxt = urllib.parse.urljoin(url, e.headers["Location"])
                if check_url(nxt.encode(), allowed) is None:
                    raise RemoteError(P.REMOTE_REDIRECT, "redirect to a host that is not approved")
                url, method, body = nxt, ("GET" if e.code == 303 else method), (None if e.code == 303 else body)
                continue
            r = e
        except urllib.error.URLError as e:
            raise RemoteError(P.REMOTE_TLS if "SSL" in str(e) else P.REMOTE_CONNECT, str(e))
        h = r.headers
        cl = h.get("Content-Length")
        start = 0
        cr = h.get("Content-Range")                    # bytes a-b/total
        total = int(cl) if cl and cl.isdigit() else None
        if r.status == 206 and cr and "/" in cr:
            start = int(cr.split()[1].split("-")[0])
            t = cr.rsplit("/", 1)[1]
            total = int(t) if t.isdigit() else None
        return Upstream(r.status, total, start, h.get("ETag", ""), (h.get("Content-Type") or "")[:32],
                        h.get("Accept-Ranges", "") == "bytes", r.status == 206,
                        _read=lambda n: r.read(n), _close=r.close)
    raise RemoteError(P.REMOTE_REDIRECT, "too many redirects")

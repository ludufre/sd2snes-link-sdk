# test_fetch.py -- FETCH (SPEC.md 1A, 8.8) in the mock: open, read in pieces, cache, resume, limits
# SPDX-License-Identifier: MIT
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lkmock import proto as P  # noqa: E402
from lkmock import App, HostConfig, Services  # noqa: E402
from lkmock.fetch import Site  # noqa: E402
sys.path.insert(0, os.path.dirname(__file__))
from test_host import APP, Clock, call, opened  # noqa: E402

NEWS = "https://cdn.example.com/news.txt"
DLC = "https://cdn.example.com/dlc/level9.bin"
BIG = bytes((i * 31 + (i >> 8)) & 0xFF for i in range(300_000))


def open_req(url, method=0, flags=0, start=0, etag=b"", body=(0, 0), ctype=0):
    url = url.encode() if isinstance(url, str) else url
    return struct.pack("<BBIHHBBB", method, flags, start, body[0], body[1], ctype, len(etag), len(url)) + etag + url


def parse_open(pl):
    sid, fl, status, total, start = struct.unpack_from("<BBHII", pl)
    el = pl[12]
    etag = pl[13:13 + el]
    cl = pl[13 + el]
    return {"sid": sid, "flags": fl, "status": status, "total": total, "start": start, "etag": etag,
            "ctype": pl[14 + el:14 + el + cl]}


class Fetch(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.site.put(NEWS, b"Hello from the internet!\n", "text/plain")
        self.site.put(DLC, BIG)
        self.clock = Clock()
        self.sv = Services(clock=self.clock, opener=self.site.open)
        self.sv.dev_open = False
        self.sv.register(App(APP, name="Test", registered=True,
                             domains=[{"host": "example.com", "wildcard": True, "mode": "direct"}]))

    def rig(self, cfg=None, **kw):
        mem, host, game, sv, clock, _ = opened(sv=self.sv, clock=self.clock, cfg=cfg or HostConfig(devmode=False), **kw)
        return host, game

    def open(self, host, game, url, **kw):
        (r,) = call(host, game, P.OP_FETCH_OPEN, open_req(url, **kw))
        return r

    def read(self, host, game, sid, boff=0, mx=16384):
        (r,) = call(host, game, P.OP_FETCH_READ, struct.pack("<BBHH", sid, 0, boff, mx))
        return r

    def download(self, host, game, sid, piece=16384):
        out, base = b"", None
        while True:
            r = self.read(host, game, sid, 0, piece)
            self.assertEqual(r.status, P.OK, r)
            off, n, fl, _, so_far = struct.unpack_from("<IHBBI", r.payload)
            base = off if base is None else base
            self.assertEqual((off, so_far), (base + len(out), len(out) + n))   # offsets and progress
            out += game.bulk(0, n)
            if fl & P.FD_EOF:
                return out, so_far

    def test_small_text(self):
        host, game = self.rig()
        r = self.open(host, game, NEWS)
        o = parse_open(r.payload)
        self.assertEqual((r.status, o["status"], o["total"], o["ctype"]), (P.OK, 200, 25, b"text/plain"))
        self.assertTrue(o["sid"] and o["flags"] & P.FR_RANGES and o["etag"])
        data, n = self.download(host, game, o["sid"])
        self.assertEqual(data, b"Hello from the internet!\n")
        r = self.read(host, game, o["sid"], 0x100)                       # ended at EOF: 0 bytes, EOF again
        self.assertEqual((r.status, struct.unpack("<IHBBIH", r.payload)), (P.OK, (25, 0, P.FD_EOF, 0, 25, 0x100)))
        call(host, game, P.OP_FETCH_CLOSE, bytes([o["sid"]]))
        self.assertEqual(self.read(host, game, o["sid"]).status, P.E_NOTFOUND)   # closed
        self.assertEqual(self.site.log[-1][2]["X-SD2SNES-App"], APP.hex())

    def test_big_binary_in_pieces(self):
        host, game = self.rig()
        o = parse_open(self.open(host, game, DLC).payload)
        self.assertEqual(o["total"], len(BIG))
        data, n = self.download(host, game, o["sid"])
        self.assertEqual((data, n), (BIG, len(BIG)))

    def test_cache_not_modified(self):
        host, game = self.rig()
        o = parse_open(self.open(host, game, DLC).payload)
        call(host, game, P.OP_FETCH_CLOSE, bytes([o["sid"]]))
        r = self.open(host, game, DLC, flags=P.FO_COND, etag=o["etag"])
        o2 = parse_open(r.payload)
        self.assertEqual((o2["status"], o2["sid"], o2["flags"] & P.FR_NOT_MODIFIED), (304, 0, P.FR_NOT_MODIFIED))
        self.site.put(DLC, BIG[:100])                                    # changed: downloaded again
        o3 = parse_open(self.open(host, game, DLC, flags=P.FO_COND, etag=o["etag"]).payload)
        self.assertEqual((o3["status"], o3["total"]), (200, 100))

    def test_resume_after_a_break(self):
        host, game = self.rig()
        self.site.fail_after[DLC] = 100_000
        o = parse_open(self.open(host, game, DLC).payload)
        got = b""
        while True:
            r = self.read(host, game, o["sid"])
            if r.status != P.OK:
                break
            got += game.bulk(0, struct.unpack_from("<IH", r.payload)[1])
        self.assertEqual((r.status, struct.unpack("<H", r.payload)[0]), (P.E_REMOTE, P.REMOTE_CONNECT))
        self.assertEqual(len(got), 100_000)
        r = self.open(host, game, DLC, flags=P.FO_RESUME, start=len(got), etag=o["etag"])
        o2 = parse_open(r.payload)
        self.assertEqual((o2["status"], o2["start"], bool(o2["flags"] & P.FR_PARTIAL)), (206, 100_000, True))
        rest, _ = self.download(host, game, o2["sid"])
        self.assertEqual(got + rest, BIG)
        # the resource changed meanwhile: If-Range fails, the server sends all of it again
        self.site.put(DLC, b"new" * 10)
        o3 = parse_open(self.open(host, game, DLC, flags=P.FO_RESUME, start=50, etag=o["etag"]).payload)
        self.assertEqual((o3["status"], o3["start"], o3["flags"] & P.FR_PARTIAL), (200, 0, 0))

    def test_refused_urls(self):
        host, game = self.rig()
        for url in ("http://cdn.example.com/x", "https://evil.com/x", "https://u@cdn.example.com/x",
                    "https://cdn.example.com:8443/x", "https://example.com.evil.com/", "https://exämple.com/",
                    "https://cdn.example.com/a b"):
            self.assertEqual(self.open(host, game, url.encode()).status, P.E_DOMAIN, url)
        self.assertEqual(self.site.log, [])

    def test_unregistered_game(self):
        mem, host, game, sv, clock, _ = opened(sv=self.sv, cfg=HostConfig(devmode=False), app_id=bytes(8))
        (r,) = call(host, game, P.OP_FETCH_OPEN, open_req(NEWS))
        self.assertEqual((r.status, r.payload[0]), (P.E_DENIED, P.DENY_UNREGISTERED))

    def test_http_error_is_content(self):
        host, game = self.rig()
        o = parse_open(self.open(host, game, "https://cdn.example.com/missing").payload)
        self.assertEqual(o["status"], 404)
        data, _ = self.download(host, game, o["sid"])
        self.assertEqual(data, b"not found")

    def test_post(self):
        host, game = self.rig()
        game.put_bulk(0x8000, b'{"score":1}')
        r = self.open(host, game, NEWS, method=1, body=(0x8000, 11), ctype=1)
        data, _ = self.download(host, game, parse_open(r.payload)["sid"])
        self.assertEqual(data, b'echo:{"score":1}')
        self.assertEqual(self.site.log[-1][2]["Content-Type"], "application/json")

    def test_limits(self):
        host, game = self.rig()
        self.sv.apps[APP].limits = {"fetch_bytes": 100_000}
        self.assertEqual(self.open(host, game, DLC).status, P.E_TOOBIG)    # announced above the limit
        self.sv.apps[APP].limits = {}
        for _ in range(12):                                                # no daily limit (SPEC 9)
            o = parse_open(self.open(host, game, DLC).payload)
            self.assertEqual(self.download(host, game, o["sid"])[1], len(BIG))
        self.assertGreater(12 * len(BIG), 3_000_000)

    def test_two_streams_and_close(self):
        host, game = self.rig()
        a = parse_open(self.open(host, game, DLC).payload)["sid"]
        b = parse_open(self.open(host, game, NEWS).payload)["sid"]
        self.assertEqual(self.open(host, game, NEWS).status, P.E_BUSY)
        call(host, game, P.OP_FETCH_CLOSE, bytes([a]))
        self.assertEqual(call(host, game, P.OP_FETCH_CLOSE, bytes([a]))[0].status, P.OK)   # again: fine
        self.assertEqual(self.open(host, game, NEWS).status, P.OK)
        self.assertNotEqual(a, b)

    def test_idle_timeout_and_session_end(self):
        host, game = self.rig()
        sid = parse_open(self.open(host, game, DLC).payload)["sid"]
        self.clock.t += 31
        self.assertEqual(self.read(host, game, sid).status, P.E_TIMEOUT)
        sid = parse_open(self.open(host, game, DLC).payload)["sid"]
        game.open()                                                       # the console was reset
        host.poll()
        game.recv_all()
        self.assertEqual(self.read(host, game, sid).status, P.E_NOTFOUND)

    def test_bad_reads(self):
        host, game = self.rig()
        sid = parse_open(self.open(host, game, DLC).payload)["sid"]
        self.assertEqual(self.read(host, game, sid, 0xBFF0, 0x100).status, P.E_RANGE)
        self.assertEqual(self.read(host, game, sid, 0, 32769).status, P.E_RANGE)
        self.assertEqual(self.read(host, game, 77).status, P.E_NOTFOUND)

    def test_rate(self):
        host, game = self.rig()
        st = []
        for _ in range(22):
            r = self.open(host, game, NEWS)
            st.append(r.status)
            if r.status == P.OK:
                call(host, game, P.OP_FETCH_CLOSE, bytes([r.payload[0]]))
        self.assertEqual((st.count(P.OK), st.count(P.E_RATE)), (20, 2))

    def test_slow_network_short_reads(self):
        host, game = self.rig()
        self.sv.net_chunk = 1000
        o = parse_open(self.open(host, game, DLC).payload)
        r = self.read(host, game, o["sid"])
        self.assertEqual(struct.unpack_from("<IH", r.payload), (0, 1000))

    # ---------------------------------------------------------------- the fast path (SPEC 8.8)
    def test_pipelined_reads_in_order(self):
        """Three reads of 16 KB in flight on three ranges, answered in order, each saying its range (+12); the
        reads behind the last piece answer 0 bytes with EOF; a fifth read in flight is E_BUSY."""
        host, game = self.rig(cfg=HostConfig(devmode=False, latency_polls=2))
        o = parse_open(call(host, game, P.OP_FETCH_OPEN, open_req(DLC), polls=3)[0].payload)
        sid, out, want, answers, empty = o["sid"], bytearray(), {}, 0, 0
        for b in range(3):
            want[game.send(P.OP_FETCH_READ, struct.pack("<BBHH", sid, 0, b * 16384, 16384))] = b
        ended = False
        while want:
            host.poll()
            for r in game.recv_all():
                b = want.pop(r.tag)
                off, n, fl, _, so_far, boff = struct.unpack("<IHBBIH", r.payload)
                self.assertEqual((r.status, boff, off), (P.OK, b * 16384, len(out)))
                out += game.bulk(boff, n)
                answers += 1
                empty += n == 0
                ended |= bool(fl & P.FD_EOF)
                if not ended:
                    want[game.send(P.OP_FETCH_READ, struct.pack("<BBHH", sid, 0, boff, 16384))] = b
        self.assertEqual(bytes(out), BIG)
        self.assertEqual((answers, empty), (-(-len(BIG) // 16384) + 2, 2))
        o = parse_open(call(host, game, P.OP_FETCH_OPEN, open_req(DLC), polls=3)[0].payload)
        tags = [game.send(P.OP_FETCH_READ, struct.pack("<BBHH", o["sid"], 0, b * 8192, 8192)) for b in range(5)]
        host.poll()
        (busy,) = [r for r in game.recv_all() if r.tag == tags[4]]
        self.assertEqual(busy.status, P.E_BUSY)
        for _ in range(3):
            host.poll()
        got = {r.tag: r for r in game.recv_all()}
        self.assertEqual([struct.unpack_from("<I", got[t].payload)[0] for t in tags[:4]], [0, 8192, 16384, 24576])

    def test_pieces_of_32k(self):
        host, game = self.rig()
        o = parse_open(self.open(host, game, DLC).payload)
        data, n = self.download(host, game, o["sid"], piece=32768)
        self.assertEqual((data, n), (BIG, len(BIG)))

    def test_ended_stream_answers_its_end(self):
        """A break with reads behind it: each of them answers the same error; a close forgets the stream."""
        host, game = self.rig()
        self.site.fail_after[DLC] = 20_000
        sid = parse_open(self.open(host, game, DLC).payload)["sid"]
        tags = [game.send(P.OP_FETCH_READ, struct.pack("<BBHH", sid, 0, b * 12288, 12288)) for b in range(3)]
        host.poll()
        got = {r.tag: r for r in game.recv_all()}
        st = [(got[t].status, got[t].payload[:2]) for t in tags]
        self.assertEqual(st[0][0], P.OK)
        self.assertEqual(struct.unpack_from("<H", got[tags[1]].payload, 4)[0], 20_000 - 12288)
        self.assertEqual(st[2], (P.E_REMOTE, struct.pack("<H", P.REMOTE_CONNECT)))
        self.assertEqual(self.read(host, game, sid).status, P.E_REMOTE)
        call(host, game, P.OP_FETCH_CLOSE, bytes([sid]))
        self.assertEqual(self.read(host, game, sid).status, P.E_NOTFOUND)

    def test_stream_ids_roll(self):
        host, game = self.rig()
        a = parse_open(self.open(host, game, NEWS).payload)["sid"]
        self.download(host, game, a)
        b = parse_open(self.open(host, game, NEWS).payload)["sid"]     # a is ended: still answers EOF
        self.assertEqual(struct.unpack_from("<IHB", self.read(host, game, a).payload), (25, 0, P.FD_EOF))
        c = parse_open(self.open(host, game, NEWS).payload)["sid"]     # a's place taken: a is gone
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual(self.read(host, game, a).status, P.E_NOTFOUND)
        self.assertEqual(self.open(host, game, NEWS).status, P.E_BUSY)  # two live streams


class Checksum(unittest.TestCase):
    def test_pieces_sum_to_the_file(self):
        """tools/lksum.py's sum of a file = the sum the examples build piece by piece (take_piece): any sizes,
        any order, odd offsets byte-swapped, a last odd byte as a low byte."""
        import random
        from lkmock.lksum import add, lksum, piece_sum
        r = random.Random(7)
        self.assertEqual((lksum(b""), lksum(b"\x01"), lksum(b"\x01\x02"), lksum(b"\xff\xff\x01\x00")),
                         (0, 1, 0x0201, 1))
        for _ in range(200):
            data = bytes(r.choice((0, 0xFF, r.randrange(256))) for _ in range(r.randrange(1, 3000)))
            parts, off = [], 0
            while off < len(data):
                n = r.randrange(1, 600)
                parts.append((off, data[off:off + n]))
                off += n
            r.shuffle(parts)
            tot = 0
            for o, p in parts:
                tot = add(tot, piece_sum(p, o))
            self.assertEqual(tot, lksum(data))


if __name__ == "__main__":
    unittest.main()

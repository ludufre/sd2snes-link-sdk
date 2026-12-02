# test_files.py -- FILES (SPEC.md 8.12) in the mock: the game's own folder on the card
# SPDX-License-Identifier: MIT
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lkmock import proto as P  # noqa: E402
from lkmock import App, HostConfig, Services  # noqa: E402
from lkmock.fetch import Site, Upstream, _reader  # noqa: E402
from lkmock.server import serve  # noqa: E402
sys.path.insert(0, os.path.dirname(__file__))
from test_host import APP, Clock, call, opened  # noqa: E402
from test_fetch import open_req  # noqa: E402

DLC = "https://cdn.example.com/dlc/level9.bin"
NEWS = "https://cdn.example.com/news.txt"
BIG = bytes((i * 37 + (i >> 9)) & 0xFF for i in range(300_000))


def ff_req(name, url, flags=0, etag=b"", method=0):
    name = name.encode() if isinstance(name, str) else name
    url = url.encode() if isinstance(url, str) else url
    return bytes([method, flags, len(name), len(etag), len(url)]) + name + etag + url


def read_req(name, off=0, boff=0, mx=16384):
    name = name.encode() if isinstance(name, str) else name
    return struct.pack("<BIHH", len(name), off, boff, mx) + name


def name_req(name):
    name = name.encode() if isinstance(name, str) else name
    return bytes([len(name)]) + name


def parse_ff(pl):
    http, size, fl, el = struct.unpack_from("<HIBB", pl)
    return {"http": http, "size": size, "flags": fl, "etag": pl[8:8 + el]}


def parse_list(pl):
    n, total = struct.unpack_from("<BH", pl)
    at, out = 3, []
    for _ in range(n):
        ln = pl[at]
        out.append((pl[at + 1:at + 1 + ln].decode(), struct.unpack_from("<I", pl, at + 1 + ln)[0]))
        at += 5 + ln
    return total, out


class Files(unittest.TestCase):
    def setUp(self):
        self.card = Path(tempfile.mkdtemp(prefix="lkmock-test-card-"))
        self.addCleanup(shutil.rmtree, self.card, True)
        self.site = Site()
        self.site.put(DLC, BIG)
        self.site.put(NEWS, b"Hello from the internet!\n", "text/plain")
        self.clock = Clock()
        self.sv = Services(clock=self.clock, opener=self.site.open, sdk_dir=str(self.card))
        self.sv.dev_open = False
        self.sv.register(App(APP, name="Test", registered=True,
                             domains=[{"host": "example.com", "wildcard": True, "mode": "direct"}]))
        self.folder = self.card / APP.hex()
        self.addCleanup(lambda: [self.sv._file_job_end(j) for j in list(self.sv.file_jobs.values())])

    def rig(self, **kw):
        kw.setdefault("cfg", HostConfig(devmode=False))
        mem, host, game, sv, clock, _ = opened(sv=self.sv, clock=self.clock, **kw)
        return host, game

    def fetch(self, host, game, name, url=DLC, polls=100, **kw):
        """Sends a FILE_FETCH and polls until its answer: (answer, progress events, polls)."""
        t = game.send(P.OP_FILE_FETCH, ff_req(name, url, **kw))
        evs = []
        for i in range(polls):
            host.poll()
            for s in game.recv_all():
                if s.op == P.EV_FILE_PROGRESS:
                    evs.append(struct.unpack("<B3xII", s.payload))
                elif s.tag == t:
                    return s, evs, i + 1
        self.fail("no answer")

    def one(self, host, game, op, payload=b""):
        (r,) = call(host, game, op, payload)
        return r

    # ---------------------------------------------------------------- names
    def test_names(self):
        host, game = self.rig()
        for bad in ("../x", "a/b", ".hidden", "x" * 33, "", "a b", "a\\b", "..", "level9.bin.part", "X.PART",
                    "a\n", b"\xc3\xa9t\xc3\xa9", "a:b", "a*", "/abs"):
            self.assertEqual(self.fetch(host, game, bad)[0].status, P.E_BADREQ, bad)
            self.assertEqual(self.one(host, game, P.OP_FILE_READ, read_req(bad)).status, P.E_BADREQ, bad)
            self.assertEqual(self.one(host, game, P.OP_FILE_DELETE, name_req(bad)).status, P.E_BADREQ, bad)
        self.assertEqual(self.site.log, [])                       # nothing was even fetched
        self.assertFalse(any(self.card.rglob("*")))               # nothing was written anywhere
        for good in ("A", "x" * 32, "a-b_c.d", "level9.bin", "0", "data..bin"):
            self.assertIsNotNone(Services.file_name(good.encode()), good)

    def test_lengths_that_lie(self):
        host, game = self.rig()
        pl = ff_req("level9.bin", DLC)
        for broken in (pl[:4], bytes([0, 0, 40]) + pl[3:], pl[:-1], bytes([1]) + pl[1:], bytes([0, 3]) + pl[2:],
                       bytes([0, 0, 10, 65]) + pl[4:]):
            self.assertEqual(self.fetch(host, game, "x", url=DLC)[0].status, P.OK)   # a good one still works
            t = game.send(P.OP_FILE_FETCH, broken)
            host.poll()
            (r,) = [s for s in game.recv_all() if s.tag == t]
            self.assertEqual(r.status, P.E_BADREQ, broken)
            self.clock.t += 60                                    # stay under the opens per minute

    # ---------------------------------------------------------------- a download
    def test_download_in_pieces(self):
        host, game = self.rig()
        t = game.send(P.OP_FILE_FETCH, ff_req("level9.bin", DLC))
        host.poll()
        first = game.recv_all()
        self.assertFalse([s for s in first if s.tag == t])        # not done in one look
        ev = lambda ss: [struct.unpack("<B3xII", x.payload) for x in ss if x.op == P.EV_FILE_PROGRESS]  # noqa
        evs = ev(first)
        self.assertEqual(self.one(host, game, P.OP_TIME).status, P.OK)   # the mailbox is served meanwhile
        evs += ev(game.__dict__.pop("stash", []))
        r, busy_evs, _ = self.fetch(host, game, "other.bin", url=NEWS)   # one at a time
        self.assertEqual(r.status, P.E_BUSY)
        evs += busy_evs
        ans, n = None, 3                  # looks so far: the first, the TIME's, the refused FILE_FETCH's
        while ans is None:
            host.poll()
            n += 1
            for x in game.recv_all():
                if x.op == P.EV_FILE_PROGRESS:
                    evs.append(struct.unpack("<B3xII", x.payload))
                elif x.tag == t:
                    ans = x
        self.assertEqual(ans.status, P.OK, ans)
        o = parse_ff(ans.payload)
        self.assertEqual((o["http"], o["size"], o["flags"]), (200, len(BIG), 0))
        self.assertEqual(o["etag"], self.site.res[DLC][1].encode())
        self.assertEqual((self.folder / "level9.bin").read_bytes(), BIG)
        self.assertFalse((self.folder / "level9.bin.part").exists())
        self.assertEqual(n, -(-len(BIG) // 65536))                # 64 KB per look
        self.assertTrue(evs and all(e[0] == t and e[2] == len(BIG) for e in evs))
        steps = [b - a for a, b in zip([0] + [e[1] for e in evs], [e[1] for e in evs])]
        self.assertTrue(all(st >= 65536 for st in steps), steps)  # at most every 64 KB
        # it is listed, counted and read back
        total, ents = parse_list(self.one(host, game, P.OP_FILE_LIST, b"\0\0").payload)
        self.assertEqual((total, ents), (1, [("level9.bin", len(BIG))]))
        kb, used, files = struct.unpack("<IIH", self.one(host, game, P.OP_FILE_SPACE).payload)
        self.assertEqual((used, files), (len(BIG), 1))
        self.assertNotEqual(kb, 0xFFFFFFFF)
        got = b""
        while True:
            r = self.one(host, game, P.OP_FILE_READ, read_req("LEVEL9.BIN", len(got), 0x2000))   # any case
            off, ln, fl, _, size = struct.unpack_from("<IHBBI", r.payload)
            self.assertEqual((r.status, off, size), (P.OK, len(got), len(BIG)))
            got += game.bulk(0x2000, ln)
            if fl & P.FD_EOF:
                break
        self.assertEqual(got, BIG)
        self.assertEqual(self.site.log[0][2]["X-SD2SNES-App"], APP.hex())

    def test_resume_after_a_break(self):
        host, game = self.rig()
        self.site.fail_after[DLC] = 150_000
        r, evs, _ = self.fetch(host, game, "level9.bin")
        self.assertEqual((r.status, struct.unpack("<H", r.payload)[0]), (P.E_REMOTE, P.REMOTE_CONNECT))
        part = self.folder / "level9.bin.part"
        self.assertEqual(part.read_bytes(), BIG[:150_000])        # the .part stays for a RESUME
        self.assertFalse((self.folder / "level9.bin").exists())
        self.assertEqual(parse_list(self.one(host, game, P.OP_FILE_LIST, b"\0\0").payload), (0, []))
        etag = self.site.res[DLC][1].encode()
        r, evs, _ = self.fetch(host, game, "level9.bin", flags=P.FO_RESUME, etag=etag)
        o = parse_ff(r.payload)
        self.assertEqual((r.status, o["http"], o["size"], o["flags"] & P.FR_PARTIAL), (P.OK, 206, len(BIG), P.FR_PARTIAL))
        self.assertEqual(self.site.log[-1][2]["Range"], "bytes=150000-")
        self.assertEqual(self.site.log[-1][2]["If-Range"], etag.decode())
        self.assertEqual((self.folder / "level9.bin").read_bytes(), BIG)
        self.assertGreaterEqual(evs[0][1], 150_000 + 65536)       # progress counts the bytes already there

    def test_resume_when_the_resource_changed(self):
        host, game = self.rig()
        self.site.fail_after[DLC] = 70_000
        r, _, _ = self.fetch(host, game, "level9.bin")
        old_etag = self.site.res[DLC][1].encode()
        self.site.put(DLC, b"new" * 1000)                         # If-Range fails: 200 from the start
        r, _, _ = self.fetch(host, game, "level9.bin", flags=P.FO_RESUME, etag=old_etag)
        o = parse_ff(r.payload)
        self.assertEqual((o["http"], o["size"], o["flags"] & P.FR_PARTIAL), (200, 3000, 0))
        self.assertEqual((self.folder / "level9.bin").read_bytes(), b"new" * 1000)

    def test_resume_without_a_part_starts_over(self):
        host, game = self.rig()
        r, _, _ = self.fetch(host, game, "a.bin", url=NEWS, flags=P.FO_RESUME, etag=b'"x"')
        self.assertEqual(parse_ff(r.payload)["http"], 200)
        self.assertNotIn("Range", self.site.log[-1][2])

    def test_not_modified_and_http_errors(self):
        host, game = self.rig()
        r, _, _ = self.fetch(host, game, "news.txt", url=NEWS)
        etag = parse_ff(r.payload)["etag"]
        before = (self.folder / "news.txt").stat().st_mtime_ns
        r, evs, polls = self.fetch(host, game, "news.txt", url=NEWS, flags=P.FO_COND, etag=etag)
        o = parse_ff(r.payload)
        self.assertEqual((r.status, o["http"], o["flags"] & P.FR_NOT_MODIFIED, o["size"], polls),
                         (P.OK, 304, P.FR_NOT_MODIFIED, 25, 1))
        self.assertEqual((self.folder / "news.txt").stat().st_mtime_ns, before)
        r, _, _ = self.fetch(host, game, "missing.bin", url="https://cdn.example.com/nothing")
        self.assertEqual((r.status, parse_ff(r.payload)["http"], parse_ff(r.payload)["size"]), (P.OK, 404, 0))
        self.assertFalse(list(self.folder.glob("missing*")))      # an error page never becomes the file

    def test_replace_keeps_the_cards_name(self):
        host, game = self.rig()
        self.fetch(host, game, "Data.bin", url=NEWS)
        r, _, _ = self.fetch(host, game, "DATA.BIN")
        self.assertEqual(r.status, P.OK)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["Data.bin"])
        self.assertEqual((self.folder / "Data.bin").read_bytes(), BIG)

    # ---------------------------------------------------------------- delete, list, read
    def test_delete(self):
        host, game = self.rig()
        self.fetch(host, game, "news.txt", url=NEWS)
        self.assertEqual(self.one(host, game, P.OP_FILE_DELETE, name_req("NEWS.TXT")).status, P.OK)
        self.assertEqual(self.one(host, game, P.OP_FILE_DELETE, name_req("news.txt")).status, P.E_NOTFOUND)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.site.fail_after[DLC] = 10_000                        # an unfinished download is deleted too
        self.fetch(host, game, "level9.bin")
        self.assertTrue((self.folder / "level9.bin.part").exists())
        self.assertEqual(self.one(host, game, P.OP_FILE_DELETE, name_req("level9.bin")).status, P.OK)
        self.assertEqual(list(self.folder.iterdir()), [])
        # the file being downloaded cannot be deleted under the download
        game.send(P.OP_FILE_FETCH, ff_req("level9.bin", DLC))
        host.poll()
        self.assertEqual(self.one(host, game, P.OP_FILE_DELETE, name_req("Level9.bin")).status, P.E_BUSY)

    def test_list_paging(self):
        host, game = self.rig()
        self.folder.mkdir(parents=True)
        names = [f"{i:02d}" + "n" * 30 for i in range(40)]
        for i, n in enumerate(names):
            (self.folder / n).write_bytes(bytes(i))
        (self.folder / "zz.part").write_bytes(b"x")              # a host's own: never listed
        (self.folder / ".hidden").write_bytes(b"x")
        got, first, pages = [], 0, 0
        while True:
            r = self.one(host, game, P.OP_FILE_LIST, struct.pack("<H", first))
            self.assertLessEqual(len(r.payload), P.MAX_PAYLOAD)
            total, ents = parse_list(r.payload)
            self.assertEqual(total, 40)
            if not ents:
                break
            got += ents
            first += len(ents)
            pages += 1
        self.assertEqual(got, [(n, i) for i, n in enumerate(names)])
        self.assertEqual(pages, 7)                                # 6 entries of 37 bytes fit 248
        kb, used, files = struct.unpack("<IIH", self.one(host, game, P.OP_FILE_SPACE).payload)
        self.assertEqual((used, files), (sum(range(40)) + 2, 40))

    def test_read_edges(self):
        host, game = self.rig()
        self.fetch(host, game, "news.txt", url=NEWS)
        r = self.one(host, game, P.OP_FILE_READ, read_req("news.txt", 100))
        self.assertEqual(struct.unpack_from("<IHBBI", r.payload), (100, 0, P.FD_EOF, 0, 25))
        r = self.one(host, game, P.OP_FILE_READ, read_req("news.txt", 20, mx=5))
        self.assertEqual((struct.unpack_from("<IHBBI", r.payload), game.bulk(0, 5)), ((20, 5, P.FD_EOF, 0, 25), b"net!\n"))
        r = self.one(host, game, P.OP_FILE_READ, read_req("news.txt", 0, mx=4))
        self.assertEqual(struct.unpack_from("<IHBBI", r.payload)[2], 0)
        r = self.one(host, game, P.OP_FILE_READ, read_req("news.txt", 0, 0x4000, 32768))   # 32 KB, +12 = the offset
        self.assertEqual(struct.unpack_from("<IHBBIH", r.payload), (0, 25, P.FD_EOF, 0, 25, 0x4000))
        for boff, mx in ((0, 0), (0, 32769), (0xBFF0, 0x100)):
            self.assertEqual(self.one(host, game, P.OP_FILE_READ, read_req("news.txt", 0, boff, mx)).status, P.E_RANGE)
        self.assertEqual(self.one(host, game, P.OP_FILE_READ, read_req("nope.bin")).status, P.E_NOTFOUND)

    # ---------------------------------------------------------------- limits and states
    def test_limits(self):
        host, game = self.rig()
        self.sv.apps[APP].limits = {"file_bytes": 100_000}
        self.assertEqual(self.fetch(host, game, "level9.bin")[0].status, P.E_TOOBIG)
        self.sv.apps[APP].limits = {}
        self.sv.card_free_kb = 100                                # the card is nearly full
        self.assertEqual(self.fetch(host, game, "level9.bin")[0].status, P.E_TOOBIG)
        self.assertEqual(struct.unpack_from("<I", self.one(host, game, P.OP_FILE_SPACE).payload)[0], 100)
        self.sv.card_free_kb = 0xFFFFFFFF                         # not known: no check
        self.assertEqual(struct.unpack_from("<I", self.one(host, game, P.OP_FILE_SPACE).payload)[0], 0xFFFFFFFF)
        self.assertEqual(self.fetch(host, game, "level9.bin")[0].status, P.OK)

    def test_limit_without_a_length(self):
        def opener(method, url, headers, body, allowed):
            return Upstream(200, None, _read=_reader(bytes(200_000)))
        self.sv.opener = opener
        self.sv.apps[APP].limits = {"file_bytes": 150_000}
        host, game = self.rig()
        r, evs, polls = self.fetch(host, game, "stream.bin")
        self.assertEqual((r.status, polls), (P.E_TOOBIG, 3))
        self.assertEqual(list(self.folder.iterdir()), [])         # the .part is gone: it can never fit
        self.assertEqual(evs[0][2], 0)                            # total not known

    def test_opens_per_minute_shared_with_fetch_open(self):
        host, game = self.rig()
        st = []
        for i in range(12):
            r = self.one(host, game, P.OP_FETCH_OPEN, open_req(NEWS))
            st.append(r.status)
            call(host, game, P.OP_FETCH_CLOSE, bytes([r.payload[0]]))
        for i in range(10):
            st.append(self.fetch(host, game, f"f{i}", url=NEWS)[0].status)
        self.assertEqual((st.count(P.OK), st[-2:]), (20, [P.E_RATE, P.E_RATE]))

    def test_refused_url_and_unregistered(self):
        host, game = self.rig()
        self.assertEqual(self.fetch(host, game, "x.bin", url="https://evil.com/x")[0].status, P.E_DOMAIN)
        host, game = self.rig(app_id=bytes.fromhex("1111111111111111"))
        r = self.fetch(host, game, "x.bin")[0]
        self.assertEqual((r.status, r.payload[:1]), (P.E_DENIED, bytes([P.DENY_UNREGISTERED])))
        # the game's own folder needs no registration (the Link serves it with the mailbox open)
        self.assertEqual(self.one(host, game, P.OP_FILE_LIST, b"\0\0").status, P.OK)

    def test_offline_reads_what_is_on_the_card(self):
        host, game = self.rig()
        self.fetch(host, game, "news.txt", url=NEWS)
        host.cfg.online = False
        self.assertEqual(self.fetch(host, game, "x.bin")[0].status, P.E_OFFLINE)
        self.assertEqual(parse_list(self.one(host, game, P.OP_FILE_LIST, b"\0\0").payload)[0], 1)
        self.assertEqual(self.one(host, game, P.OP_FILE_READ, read_req("news.txt")).status, P.OK)
        self.assertEqual(self.one(host, game, P.OP_FILE_SPACE).status, P.OK)

    def test_busy_link_refuses_files(self):
        host, game = self.rig()
        host.cfg.busy = True
        host.poll()
        self.assertEqual(self.one(host, game, P.OP_FILE_LIST, b"\0\0").status, P.E_BUSY)

    def test_older_firmware(self):
        host, game = self.rig()
        self.fetch(host, game, "level9.bin")
        self.fetch(host, game, "news.txt", url=NEWS)
        self.sv.card_fileoff = False
        self.assertEqual(self.fetch(host, game, "x.bin", url=NEWS)[0].status, P.E_UNSUPPORTED)
        self.assertEqual(self.one(host, game, P.OP_FILE_READ, read_req("level9.bin")).status, P.E_UNSUPPORTED)
        self.assertEqual(self.one(host, game, P.OP_FILE_READ, read_req("news.txt")).status, P.OK)

    def test_session_end_cancels_and_resume_continues(self):
        host, game = self.rig()
        game.send(P.OP_FILE_FETCH, ff_req("level9.bin", DLC))
        host.poll()
        host.poll()
        game.open()                                               # the console was reset
        host.poll()
        game.recv_all()
        self.assertEqual(self.sv.file_jobs, {})
        self.assertEqual((self.folder / "level9.bin.part").stat().st_size, 2 * 65536)
        r, _, _ = self.fetch(host, game, "level9.bin", flags=P.FO_RESUME, etag=self.site.res[DLC][1].encode())
        self.assertEqual((r.status, parse_ff(r.payload)["http"]), (P.OK, 206))
        self.assertEqual((self.folder / "level9.bin").read_bytes(), BIG)

    def test_one_folder_per_game(self):
        other = bytes.fromhex("53444b4558414d50")
        self.sv.register(App(other, registered=True, domains=[{"host": "example.com", "wildcard": True}]))
        host, game = self.rig()
        self.fetch(host, game, "news.txt", url=NEWS)
        host2, game2 = self.rig(app_id=other)
        self.assertEqual(parse_list(self.one(host2, game2, P.OP_FILE_LIST, b"\0\0").payload), (0, []))
        self.assertEqual(self.one(host2, game2, P.OP_FILE_READ, read_req("news.txt")).status, P.E_NOTFOUND)
        self.fetch(host2, game2, "news.txt", url=NEWS)
        self.assertEqual(sorted(p.name for p in self.card.iterdir()), sorted([APP.hex(), "53444b4558414d50"]))

    def test_progress_events_do_not_pile_up(self):
        host, game = self.rig()
        host.event(P.EV_FILE_PROGRESS, struct.pack("<B3xII", 9, 65536, 0))
        host.event(P.EV_FILE_PROGRESS, struct.pack("<B3xII", 7, 65536, 0))
        host.event(P.EV_FILE_PROGRESS, struct.pack("<B3xII", 9, 131072, 0))   # not read yet: replaces the first
        self.assertEqual([struct.unpack("<B3xII", p.slot.payload)[:2] for p in host.out],
                         [(7, 65536), (9, 131072)])


class ServerTarget(unittest.TestCase):
    def test_fetch_check_target(self):
        sv = Services()
        httpd = serve(sv, "127.0.0.1", 0)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}/v1/sdk/fetch"

        def post(body):
            r = urllib.request.Request(base, data=json.dumps(body).encode(), method="POST",
                                       headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        app = "53444b4558414d50"
        code, j = post({"app_id": app, "url": "https://example.com/x"})
        self.assertEqual((code, j["target"], j["max_bytes"]), (200, "memory", 8 << 20))
        code, j = post({"app_id": app, "url": "https://example.com/x", "target": "file"})
        self.assertEqual((code, j["target"], j["max_bytes"]), (200, "file", 256 << 20))
        self.assertEqual(post({"app_id": app, "url": "https://example.com/x", "target": "disk"})[0], 400)
        self.assertEqual(post({"app_id": app, "url": "https://example.com/x", "target": "file",
                               "method": "POST"})[0], 400)


if __name__ == "__main__":
    unittest.main()

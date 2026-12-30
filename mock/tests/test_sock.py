# SPDX-License-Identifier: MIT
import json
import os
import struct
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from lkmock import App, HostConfig, Services  # noqa: E402
from lkmock import proto as P  # noqa: E402
from lkmock.server import serve  # noqa: E402
from lkmock.sock import check_ws_url  # noqa: E402
from test_host import APP, Clock, call, evs, opened  # noqa: E402

try:
    from websockets.sync.server import serve as ws_serve
except ImportError:
    ws_serve = None


class Remote:
    def __init__(self, handler=None, reject=None):
        self.got, self.conns, self.heads = [], [], []

        def run(ws):
            self.heads.append(ws.request.headers)
            self.conns.append(ws)
            try:
                if handler:
                    handler(ws)
                for m in ws:
                    self.got.append(m)
            except Exception:
                pass

        def gate(ws, req):
            return ws.respond(reject, "no") if reject else None

        self.srv = ws_serve(run, "127.0.0.1", 0, process_request=gate, compression=None)
        self.port = self.srv.socket.getsockname()[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"ws://127.0.0.1:{self.port}/ws"

    def close(self):
        self.srv.shutdown()


@unittest.skipIf(ws_serve is None, "websockets not installed")
class Sockets(unittest.TestCase):
    def rig(self, handler=None, reject=None, latest=0, **kw):
        self.remote = Remote(handler, reject)
        self.addCleanup(self.remote.close)
        self.mem, self.host, self.game, self.sv, self.clock, _ = opened(**kw)
        return self.wait(self.game.send(P.OP_SOCK_OPEN, bytes([latest, 0, len(self.remote.url)]) + self.remote.url.encode()))

    def wait(self, tag, secs=3):
        end = time.time() + secs
        while time.time() < end:
            self.host.poll()
            self.stash += self.game.recv_all()
            for s in self.stash:
                if s.tag == tag:
                    self.stash.remove(s)
                    return s
            time.sleep(0.005)
        self.fail("no answer")

    def setUp(self):
        self.stash = []

    def recv(self, off=0, most=4096):
        return self.game.send(P.OP_SOCK_RECV, struct.pack("<BBHH", self.sid, 0, off, most))

    def up(self, *a, **kw):
        r = self.rig(*a, **kw)
        self.assertEqual((r.status, len(r.payload)), (P.OK, 4))
        self.sid = r.payload[0]
        self.assertEqual(struct.unpack_from("<H", r.payload, 2)[0], 4096)

    def until(self, f, secs=3):
        end = time.time() + secs
        while time.time() < end and not f():
            self.host.poll()
            time.sleep(0.005)
        self.assertTrue(f())

    def test_both_ways(self):
        self.up(lambda ws: ws.send(b"\x01" + b"x" * 512))
        self.assertEqual(self.remote.heads[0]["X-SD2SNES-App"], APP.hex())
        self.assertNotIn("Origin", self.remote.heads[0])
        r = self.wait(self.recv(0x400, 1024))
        sid, fl, n, whole, off, drop, code, why = struct.unpack("<BBHHHHHB", r.payload)
        self.assertEqual((sid, fl, n, whole, off, drop), (self.sid, 0, 513, 513, 0x400, 0))
        self.assertEqual(self.host.bulk_read(0x400, 513), b"\x01" + b"x" * 512)
        self.game.send(P.OP_SOCK_SEND, bytes([self.sid, 0]) + b"abc", tag=0)
        self.host.bulk_write(0, b"z" * 4096)
        self.assertEqual(self.wait(self.game.send(P.OP_SOCK_SEND, struct.pack("<BBHH", self.sid, P.SKS_BULK, 0, 4096))).status, P.OK)
        self.game.send(P.OP_SOCK_SEND, bytes([self.sid, P.SKS_TEXT]) + b"oi", tag=0)
        self.until(lambda: len(self.remote.got) == 3)
        self.assertEqual(self.remote.got, [b"abc", b"z" * 4096, "oi"])
        self.assertEqual(self.stash, [])

    def test_order_cut_text_and_depth(self):
        self.up()
        tags = [self.recv(i * 16, 4) for i in range(4)]
        self.assertEqual(self.wait(self.recv()).status, P.E_BUSY)
        for m in (b"first", "txt", b""):
            self.remote.conns[0].send(m)
        a = [self.wait(t) for t in tags[:3]]
        self.assertEqual([struct.unpack_from("<BHH", x.payload, 1) for x in a], [(P.SKR_CUT, 4, 5), (P.SKR_TEXT, 3, 3), (0, 0, 0)])
        r = self.wait(self.game.send(P.OP_SOCK_CLOSE, bytes([self.sid])))
        self.assertEqual(r.status, P.OK)
        last = next(s for s in self.stash if s.tag == tags[3])
        self.assertEqual((last.payload[1], struct.unpack_from("<HB", last.payload, 10)), (P.SKR_CLOSED, (1000, P.SKW_GAME)))

    def test_latest_replaces_and_plain_keeps(self):
        def burst(ws):
            for i in range(30):
                ws.send(bytes([1, i]))
            ws.send(b"\x02z")
            ws.send(b"\x01!")
        self.up(burst, latest=P.SKO_LATEST)
        time.sleep(0.3)
        a, b = self.wait(self.recv()), None
        self.assertEqual(self.host.bulk_read(0, 2), b"\x02z")
        self.assertEqual(struct.unpack_from("<H", a.payload, 8)[0], 30)
        b = self.wait(self.recv())
        self.assertEqual((self.host.bulk_read(0, 2), struct.unpack_from("<H", b.payload, 8)[0]), (b"\x01!", 0))
        self.up(burst)
        for i in range(30):
            self.wait(self.recv())
            self.assertEqual(self.host.bulk_read(0, 2), bytes([1, i]))

    def test_the_ends(self):
        self.up(lambda ws: (ws.send(b"bye"), ws.close(4001)))
        time.sleep(0.2)
        self.assertEqual(self.wait(self.recv()).payload[1], 0)
        for _ in range(2):
            r = self.wait(self.recv(8))
            self.assertEqual((r.payload[1], struct.unpack_from("<HB", r.payload, 10)), (P.SKR_CLOSED, (4001, P.SKW_SERVER)))
        self.assertEqual(self.wait(self.game.send(P.OP_SOCK_SEND, bytes([self.sid, 0, 1]))).status, P.E_NOTFOUND)
        self.up(lambda ws: ws.send(b"x" * 4097))
        r = self.wait(self.recv())
        self.assertEqual(struct.unpack_from("<HB", r.payload, 10), (1009, P.SKW_PROTOCOL))
        self.up()
        self.remote.conns[0].socket.shutdown(2)
        r = self.wait(self.recv())
        self.assertEqual(struct.unpack_from("<HB", r.payload, 10), (1006, P.SKW_LOST))
        self.up()
        t = self.recv()
        self.host.poll()
        self.host.cfg.user_off = True
        r = self.wait(t)
        self.assertEqual(struct.unpack_from("<HB", r.payload, 10), (1001, P.SKW_WITHDRAWN))

    def test_refusals(self):
        r = self.rig(reject=403)
        self.assertEqual((r.status, struct.unpack("<HH", r.payload)), (P.E_REMOTE, (6, 403)))
        self.up()
        url = self.remote.url.encode()
        self.assertEqual(self.wait(self.game.send(P.OP_SOCK_OPEN, bytes([0, 0, len(url)]) + url)).status, P.E_BUSY)
        for bad in (b"", b"\x02\0\x01w", b"\0\0\x09wss", b"\0\0\0"):
            self.assertEqual(self.wait(self.game.send(P.OP_SOCK_OPEN, bad)).status, P.E_BADREQ)
        self.assertEqual(self.wait(self.recv(0, 0)).status, P.E_RANGE)
        self.assertEqual(self.wait(self.recv(0xBFFF, 2)).status, P.E_RANGE)
        self.game.send(P.OP_SOCK_RECV, struct.pack("<BBHH", self.sid, 0, 0, 1), tag=0)
        self.host.poll()
        self.assertEqual([s.status for s in self.game.recv_all()], [P.E_BADREQ])
        codes = [self.wait(self.game.send(P.OP_SOCK_SEND, bytes([self.sid, 0, 1]))).status for _ in range(61)]
        self.assertEqual(codes, [P.OK] * 60 + [P.E_RATE])

    def test_permission_and_domain(self):
        def ask(sv, url):
            _, host, game, *_ = opened(sv=sv)
            return call(host, game, P.OP_SOCK_OPEN, bytes([0, 0, len(url)]) + url)[0]
        sv = Services(clock=Clock())
        sv.apps[APP] = App(APP, registered=True, services=P.SV_ALL & ~P.SV_SOCKET, domains=[{"host": "a.example"}])
        self.assertEqual(ask(sv, b"wss://a.example/").status, P.E_DENIED)
        sv.apps[APP].services = P.SV_ALL
        for u in (b"wss://b.example/", b"ws://127.0.0.1:1/", b"https://a.example/", b"wss://a.example:8443/"):
            self.assertEqual(ask(sv, u).status, P.E_DOMAIN)

    def test_urls(self):
        ok = lambda u, h=(): check_ws_url(u, lambda n: True, h) is not None
        self.assertTrue(ok(b"wss://a.example/x?y=1") and ok(b"wss://a.example:443/") and ok(b"ws://pc:8000/", {"pc"}))
        for u in (b"ws://a.example/", b"wss://1.2.3.4/", b"wss://[::1]/", b"wss://u@a.example/", b"wss://a.example/#x", b"wss:///x", b"wss://a b/", b"\xff"):
            self.assertFalse(ok(u), u)

    def test_a_new_session_closes_it(self):
        self.up()
        self.recv()
        self.host.poll()
        self.game.open()
        self.host.poll()
        self.assertEqual([s.op for s in self.game.recv_all()], [P.OP_HELLO | P.RSP])
        self.until(lambda: self.remote.conns[0].close_code is not None)


class Hello(unittest.TestCase):
    def test_protocol_of_each_library(self):
        for minor, proto in ((0, 1), (1, 1), (2, 2), (9, 2)):
            _, host, game, *_ = opened()
            r = call(host, game, P.OP_HELLO, bytes([1, minor, 0, 0]))[0]
            self.assertEqual(r.payload[0], proto)


class DevServer(unittest.TestCase):
    def test_check_renew_report(self):
        sv = Services()
        httpd = serve(sv, "127.0.0.1", 0)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}/v1/sdk/"

        def post(path, body):
            q = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(q) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        ask = {"app_id": APP.hex(), "url": "ws://127.0.0.1:8000/ws", "target": "socket", "method": "GET"}
        code, a = post("fetch", ask)
        self.assertEqual((code, a["mode"], a["target"]), (200, "direct", "socket"))
        self.assertEqual(post("fetch", {**ask, "renew": a["ticket"]})[0], 200)
        self.assertEqual(post("fetch", {**ask, "renew": "nope"})[0], 403)
        sv.withdrawn.add(ask["url"])
        self.assertEqual(post("fetch", {**ask, "renew": a["ticket"]})[0], 403)
        self.assertEqual(post("fetch", {**ask, "url": "ws://10.1.1.1/"})[1]["error"], "domain")
        self.assertEqual(post("fetch", {**ask, "method": "POST"})[0], 400)
        self.assertEqual(post("fetch/report", {"ticket": a["ticket"], "bytes": 1234})[0], 200)
        with urllib.request.urlopen(base + "apps/" + APP.hex()) as r:
            self.assertIs(json.loads(r.read())["sockets"], True)


if __name__ == "__main__":
    unittest.main()

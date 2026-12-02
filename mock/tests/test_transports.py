# test_transports.py -- the usb2snes adapter against a fake usb2snes server, and the developer-mode
# HTTP server (SPEC.md 11.3, 12.5, 14)
# SPDX-License-Identifier: MIT
import base64
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lkmock import proto as P  # noqa: E402
from lkmock import GameClient, HostConfig, MailboxHost, Services  # noqa: E402
from lkmock.server import serve  # noqa: E402

try:
    from websockets.sync.server import serve as ws_serve
except ImportError:   # pragma: no cover
    ws_serve = None


class FakeUsb2Snes:
    """The usb2snes protocol's memory ops over a 16 MB address space ($F50000 = WRAM)."""

    def __init__(self):
        self.mem = bytearray(0x1000000)
        self.ops = []

    def handler(self, ws):
        pending = None
        for msg in ws:
            if isinstance(msg, (bytes, bytearray)):
                a, n = pending
                self.mem[a:a + n] = msg[:n]
                pending = None
                continue
            m = json.loads(msg)
            op, ops = m["Opcode"], m.get("Operands", [])
            self.ops.append(op)
            if op == "DeviceList":
                ws.send(json.dumps({"Results": ["FAKE"]}))
            elif op == "GetAddress":
                a, n = int(ops[0], 16), int(ops[1], 16)
                ws.send(bytes(self.mem[a:a + n]))
            elif op == "PutAddress":
                pending = (int(ops[0], 16), int(ops[1], 16))


class FakeMem:
    """The game's view of the same fake server's memory (WRAM bank $7F = $F60000 there)."""

    def __init__(self, srv):
        self.srv = srv

    def read(self, addr, n):
        a = 0xF50000 + addr - 0x7E0000
        return bytes(self.srv.mem[a:a + n])

    def write(self, addr, data):
        a = 0xF50000 + addr - 0x7E0000
        self.srv.mem[a:a + len(data)] = data


@unittest.skipIf(ws_serve is None, "websockets not installed")
class Usb2Snes(unittest.TestCase):
    def test_emulator_mailbox_through_usb2snes(self):
        from lkmock.mem import Usb2SnesMem
        fake = FakeUsb2Snes()
        srv = ws_serve(fake.handler, "127.0.0.1", 0)
        port = srv.socket.getsockname()[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            mem = Usb2SnesMem(f"ws://127.0.0.1:{port}")
            host = MailboxHost(mem, Services(), P.Geometry.emulator(), HostConfig(write_fw_header=True))
            game = GameClient(FakeMem(fake), 0x7F0000)
            mem.read(0x7F0000, 4)            # a round trip: the header's PutAddress has landed
            self.assertTrue(game.detect())
            game.open()
            host.poll()
            mem.read(0x7F0000, 4)
            self.assertEqual(game.recv().op, P.OP_HELLO | P.RSP)
            t = game.send(P.OP_TIME)
            host.poll()
            mem.read(0x7F0000, 4)
            r = game.recv()
            self.assertEqual((r.op, r.tag), (P.OP_TIME | P.RSP, t))
            self.assertIn("Attach", fake.ops)
            mem.close()
        finally:
            srv.shutdown()


class DevServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from lkmock.fetch import Site
        site = Site()
        site.put("https://example.com/x", b"news!", "text/plain")
        cls.sv = Services(opener=site.open)
        cls.httpd = serve(cls.sv, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/v1/sdk"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def req(self, method, path, body=None, token="t1"):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method,
                                   headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_kv_scores_identity_http(self):
        app = "00112233aabbccdd"
        self.assertEqual(self.req("GET", f"/kv/{app}/0/slot1")[0], 404)
        code, j = self.req("PUT", f"/kv/{app}/0/slot1", {"value_b64": base64.b64encode(b"\x01\x02").decode()})
        self.assertEqual((code, j["version"]), (200, 1))
        code, j = self.req("PUT", f"/kv/{app}/0/slot1", {"value_b64": "AA==", "if_version": 9})
        self.assertEqual((code, j["error"], j["version"]), (409, "conflict", 1))
        code, j = self.req("GET", f"/kv/{app}/0/slot1")
        self.assertEqual((code, base64.b64decode(j["value_b64"])), (200, b"\x01\x02"))
        self.assertEqual(self.req("GET", f"/kv/{app}/0/slot1", token="other")[0], 404)   # another player's
        code, j = self.req("POST", f"/scores/{app}/1", {"score": 77})
        self.assertEqual((code, j["rank"], j["improved"]), (200, 1, True))
        code, j = self.req("GET", f"/scores/{app}/1?count=5")
        self.assertEqual(j["entries"][0]["score"], 77)
        code, j = self.req("GET", f"/identity/{app}")
        self.assertEqual(len(j["player_id"]), 16)
        code, j = self.req("POST", "/fetch", {"app_id": app, "url": "https://example.com/x"})
        self.assertEqual((code, j["mode"]), (200, "direct"))
        self.assertEqual(self.req("POST", "/fetch", {"app_id": app, "url": "http://example.com/x"})[0], 403)
        r = urllib.request.Request(self.base + "/proxy", data=json.dumps({"ticket": j["ticket"]}).encode(),
                                   method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r) as resp:
            self.assertEqual((resp.headers["X-SDK-Status"], resp.read()), ("200", b"news!"))
        # the report of what the game read: counted for a direct fetch, the proxy counted its own bytes
        code, j = self.req("POST", "/fetch", {"app_id": app, "url": "https://example.com/x"})
        self.assertEqual(self.req("POST", "/fetch/report", {"ticket": j["ticket"], "bytes": 5})[0], 200)
        use = [v for k, v in self.sv.usage.items() if k[0] == app and k[1] == "dev:t1"][0]
        self.assertEqual(use, {"bytes": 5 + 5, "opens": 2})   # the proxy's 5 bytes, then the report's
        self.assertEqual(self.req("POST", "/fetch/report", {"ticket": j["ticket"], "bytes": -1})[0], 400)
        self.assertEqual(self.req("POST", "/fetch/report", {"ticket": j["ticket"], "bytes": "5"})[0], 400)
        self.assertEqual(self.req("POST", "/fetch/report", {"ticket": "nope", "bytes": 5})[0], 403)
        self.assertEqual(self.req("POST", "/fetch/report", {"ticket": j["ticket"], "bytes": 5}, token="other")[0], 403)
        big = self.req("POST", "/fetch/report", {"ticket": j["ticket"], "bytes": 1 << 40})
        self.assertEqual(big[0], 200)                     # counted up to the grant (8 MB)
        self.assertEqual(use["bytes"], 10 + (8 << 20))
        code, j = self.req("GET", f"/apps/{app}")
        self.assertEqual((code, j["dev"]), (200, True))
        self.assertEqual(self.req("GET", "/nothing")[0], 404)


if __name__ == "__main__":
    unittest.main()

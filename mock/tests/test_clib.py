# test_clib.py -- lib/c/sd2link.c compiled for the computer (-DLK_HOST), driven through ctypes,
# served by the mock host over the same bytes (SPEC.md 6-8).
# SPDX-License-Identifier: MIT
import ctypes
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
from lkmock import proto as P  # noqa: E402
from lkmock import HostConfig, MailboxHost, RoomHub, Services  # noqa: E402

CC = os.environ.get("CC", "cc")
WARN = ["-Wall", "-Wextra", "-Werror", "-pedantic"]


def build() -> ctypes.CDLL:
    out = Path(tempfile.mkdtemp(prefix="sd2link-c-")) / "libsd2link.so"
    src = ROOT / "lib" / "c" / "sd2link.c"
    subprocess.run([CC, "-std=c99", *WARN, "-O1", "-DLK_HOST", "-shared", "-fPIC", "-I", str(src.parent),
                    "-o", str(out), str(src)], check=True)
    return ctypes.CDLL(str(out))


class CMem:
    """The library's arrays as the mock's memory (the cartridge's $EF0000 window)."""

    def __init__(self, lib):
        self.mb = (ctypes.c_ubyte * 0x10000).in_dll(lib, "lk_host_mb")
        self.idreg = (ctypes.c_ubyte * 8).in_dll(lib, "lk_host_idreg")

    def read(self, addr, n):
        i = addr - 0xEF0000
        return bytes(self.mb[i:i + n])

    def write(self, addr, data):
        i = addr - 0xEF0000
        self.mb[i:i + len(data)] = list(data)


class CLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = build()
        L = cls.lib
        u8, u16, u32, p = ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_char_p
        for name, args in {"lk_detect": [], "lk_open": [], "lk_recv": [], "lk_time": [], "lk_status": [],
                           "lk_identity": [], "lk_led": [u8, u8, u8, u8, u16],
                           "lk_kv_get": [u8, p, u8, u16, u16], "lk_kv_put": [p, u8, p, u16, u16, u32],
                           "lk_kv_del": [p, u8], "lk_score_post": [u8, u32, p, u8], "lk_score_top": [u8, u8, u16],
                           "lk_score_me": [u8], "lk_presence": [p, u8],
                           "lk_fetch_open": [p, u8, u8, u32, p, u8], "lk_fetch_post": [p, u8, u16, u16, u8],
                           "lk_fetch_read": [u8, u16, u16], "lk_fetch_close": [u8],
                           "lk_file_fetch": [p, u8, p, u8, u8, p, u8], "lk_file_list": [u16],
                           "lk_file_read": [p, u8, u32, u16, u16], "lk_file_delete": [p, u8], "lk_file_space": [],
                           "lk_room_create": [], "lk_room_join": [p], "lk_room_leave": [],
                           "lk_peer_send": [u8, p, u8],
                           "lk_sock_open": [p, u8, u8], "lk_sock_send": [u8, p, u8],
                           "lk_sock_send_bulk": [u8, u16, u16], "lk_sock_recv": [u8, u16, u16], "lk_sock_close": [u8], "lk_poll": [ctypes.POINTER(u8)],
                           "lk_bulk_read": [u16, p, u16], "lk_bulk_write": [u16, p, u16]}.items():
            f = getattr(L, name)
            f.argtypes, f.restype = args, u8
        L.lk_bulk_read.restype = L.lk_bulk_write.restype = None
        L.lk_bulk_dma.argtypes, L.lk_bulk_dma.restype = [u16, u32, u16], None
        L.lk_bulk_vram.argtypes, L.lk_bulk_vram.restype = [u16, u16, u16], None
        L.lk_errstr.argtypes, L.lk_errstr.restype = [u8], ctypes.c_char_p

    def setUp(self):
        L = self.lib
        self.mem = CMem(L)
        self.mem.mb[:] = [0] * 0x10000
        self.mem.idreg[:] = list(bytes([0x53, 0xAC, 3, 0x10, 1, P.SDK_OPEN, 0xEF, 0]))
        geo = P.Geometry.cartridge()
        self.mem.write(0xEF0000, P.firmware_header(geo, b"APPAPPAP"))
        self.sv = Services()
        self.host = MailboxHost(self.mem, self.sv, P.Geometry(0xEF0000), HostConfig())
        self.rsp = (ctypes.c_ubyte * 256).in_dll(L, "lk_rsp")

    def rx(self):
        out = []
        while op := self.lib.lk_recv():
            r = bytes(self.rsp)
            ln = struct.unpack_from("<H", r, 4)[0]
            out.append(P.Slot(op, r[1], r[2], r[3], r[8:8 + ln]))
        return out

    def test_detect_paths(self):
        L = self.lib
        self.assertEqual(L.lk_detect(), P.SDK_OPEN)
        self.mem.idreg[5] = P.SDK_DECLINED
        self.assertEqual(L.lk_detect(), P.SDK_DECLINED)
        self.mem.idreg[2] = 2
        self.assertEqual(L.lk_detect(), P.SDK_NONE)
        self.mem.idreg[0] = 0x2B
        self.assertEqual(L.lk_detect(), 0xFF)
        self.assertEqual(L.lk_open(), 0)            # nothing detected: no session

    def test_session_time_kv_bulk(self):
        L = self.lib
        self.assertEqual(L.lk_detect(), P.SDK_OPEN)
        self.assertEqual(L.lk_open(), 1)
        self.host.poll()
        (hello,) = self.rx()
        self.assertEqual((hello.op, hello.tag, hello.payload[1]), (P.OP_HELLO | P.RSP, 0xFE, P.ST_READY))
        st = ctypes.c_uint8()
        self.assertEqual(L.lk_poll(ctypes.byref(st)), 1)
        self.assertEqual(st.value, P.ST_READY)
        t = L.lk_time()
        self.host.poll()
        (r,) = self.rx()
        self.assertEqual((r.op, r.tag, len(r.payload)), (P.OP_TIME | P.RSP, t, 15))
        # inline put / get
        L.lk_kv_put(b"boot", 4, b"\x05\x00", 2, 0xFFFF, 0)
        L.lk_kv_get(0, b"boot", 4, 0, 0)
        self.host.poll()
        put, get = self.rx()
        self.assertEqual((put.status, struct.unpack("<I", put.payload)[0]), (P.OK, 1))
        self.assertEqual((get.status, get.payload[8:]), (P.OK, b"\x05\x00"))
        # a 3 KB value through the bulk area
        big = bytes((i * 7) & 0xFF for i in range(3000))
        L.lk_bulk_write(0x100, big, len(big))
        L.lk_kv_put(b"blob", 4, None, len(big), 0x100, 0)
        self.host.poll()
        (put,) = self.rx()
        self.assertEqual(put.status, P.OK)
        L.lk_kv_get(0, b"blob", 4, 0x4000, 4096)
        self.host.poll()
        (get,) = self.rx()
        self.assertEqual((get.status, struct.unpack_from("<H", get.payload)[0]), (P.OK, 3000))
        buf = ctypes.create_string_buffer(3000)
        L.lk_bulk_read(0x4000, buf, 3000)
        self.assertEqual(buf.raw, big)

    def test_led_scores_identity(self):
        L = self.lib
        L.lk_detect()
        L.lk_open()
        self.host.poll()
        self.rx()
        self.assertEqual(L.lk_led(2, 0, 255, 0, 2000), 1)
        L.lk_score_post(3, 4242, b"L1", 2)
        L.lk_identity()
        self.host.poll()
        post, ident = self.rx()                     # the LED answered nothing (fire-and-forget)
        self.assertEqual(self.sv.led_log, [(2, 0, 255, 0, 2000)])
        self.assertEqual(struct.unpack("<IIB", post.payload), (1, 4242, 1))
        self.assertEqual(len(ident.payload), 10)
        L.lk_score_top(3, 5, 0)
        self.host.poll()
        (top,) = self.rx()
        self.assertEqual(top.payload[0], 1)
        self.assertEqual(struct.unpack_from("<II", top.payload, 1), (1, 4242))

    def test_ring_full_and_epoch(self):
        L = self.lib
        L.lk_detect()
        L.lk_open()
        sent = [L.lk_time() for _ in range(16)]
        self.assertEqual(sent[-1], 0)               # HELLO + 15: the 16th does not fit
        self.host.poll()
        self.assertEqual(len(self.rx()), 16)
        L.lk_time()
        L.lk_open()                                 # a new session: the TIME of before is dropped
        self.host.poll()
        got = self.rx()
        self.assertEqual([s.op for s in got], [P.OP_HELLO | P.RSP])

    def test_fetch_in_pieces_with_resume(self):
        from lkmock.fetch import Site
        L = self.lib
        site = Site()
        data = bytes((i * 7 + (i >> 8)) & 0xFF for i in range(70_000))
        url = b"https://example.com/dlc.bin"
        site.put(url.decode(), data)
        site.fail_after[url.decode()] = 40_000
        self.sv.opener = site.open
        L.lk_detect()
        L.lk_open()
        self.host.poll()
        self.rx()
        got = b""
        L.lk_fetch_open(url, len(url), 0, 0, None, 0)
        self.host.poll()
        (o,) = self.rx()
        sid, etag = o.payload[0], o.payload[13:13 + o.payload[12]]
        self.assertEqual(struct.unpack_from("<HI", o.payload, 2), (200, len(data)))
        while True:
            L.lk_fetch_read(sid, 0, 16384)
            self.host.poll()
            (r,) = self.rx()
            if r.status:
                break
            off, n, fl = struct.unpack_from("<IHB", r.payload)
            buf = ctypes.create_string_buffer(n)
            L.lk_bulk_read(0, buf, n)
            got += buf.raw
        self.assertEqual((r.status, L.lk_errstr(r.status)), (P.E_REMOTE, b"NETWORK ERROR"))
        L.lk_fetch_open(url, len(url), 0x01, len(got), etag, len(etag))      # RESUME, If-Range
        self.host.poll()
        (o,) = self.rx()
        sid = o.payload[0]
        self.assertEqual(struct.unpack_from("<HII", o.payload, 2), (206, len(data), len(got)))
        while True:
            L.lk_fetch_read(sid, 0x8000, 16384)
            self.host.poll()
            (r,) = self.rx()
            off, n, fl = struct.unpack_from("<IHB", r.payload)
            self.assertEqual(off, len(got))
            buf = ctypes.create_string_buffer(n)
            L.lk_bulk_read(0x8000, buf, n)
            got += buf.raw
            if fl & 1:
                break
        self.assertEqual(got, data)
        self.assertEqual(L.lk_errstr(P.E_DOMAIN), b"URL NOT ALLOWED")

    def test_files(self):
        import shutil
        import tempfile
        from lkmock.fetch import Site
        L = self.lib
        card = tempfile.mkdtemp(prefix="sd2link-c-card-")
        self.addCleanup(shutil.rmtree, card, True)
        site = Site()
        data = bytes((i * 13 + (i >> 7)) & 0xFF for i in range(150_000))
        url = b"https://example.com/dlc.bin"
        site.put(url.decode(), data)
        self.sv.opener = site.open
        self.sv._sdk_dir = card
        L.lk_detect()
        L.lk_open()
        self.host.poll()
        self.rx()
        tag = L.lk_file_fetch(b"dlc.bin", 7, url, len(url), 0, None, 0)
        self.assertTrue(tag)
        progress, ans = [], None
        for _ in range(10):
            self.host.poll()
            for r in self.rx():
                if r.op == P.EV_FILE_PROGRESS:
                    progress.append(struct.unpack("<B3xII", r.payload))
                elif r.tag == tag:
                    ans = r
            if ans:
                break
        self.assertEqual((ans.op, ans.status), (P.OP_FILE_FETCH | P.RSP, P.OK))
        self.assertEqual(struct.unpack_from("<HI", ans.payload), (200, len(data)))
        self.assertEqual([e[0] for e in progress], [tag, tag])
        L.lk_file_space()
        L.lk_file_list(0)
        self.host.poll()
        sp, ls = self.rx()
        self.assertEqual(struct.unpack("<IIH", sp.payload)[1:], (len(data), 1))
        self.assertEqual(ls.payload, bytes([1, 1, 0, 7]) + b"dlc.bin" + struct.pack("<I", len(data)))
        L.lk_file_read(b"DLC.BIN", 7, 140_000, 0x100, 16384)
        self.host.poll()
        (rd,) = self.rx()
        self.assertEqual(struct.unpack_from("<IHBBI", rd.payload), (140_000, 10_000, 1, 0, len(data)))
        buf = ctypes.create_string_buffer(10_000)
        L.lk_bulk_read(0x100, buf, 10_000)
        self.assertEqual(buf.raw, data[140_000:])
        self.assertEqual(L.lk_file_delete(b"dlc.bin", 7) != 0, True)
        self.host.poll()
        (dl,) = self.rx()
        self.assertEqual(dl.status, P.OK)
        # what does not fit a slot is not sent
        self.assertEqual(L.lk_file_fetch(b"x" * 32, 32, b"h" * 212, 212, 0, None, 0), 0)   # 5 + 32 + 212 > 248
        self.assertEqual(L.lk_file_read(b"x" * 33, 33, 0, 0, 1), 0)
        self.assertEqual(L.lk_fetch_open(b"h" * 236, 236, 0, 0, None, 0), 0)

    def test_rooms_between_two_c_games(self):
        # one library instance per process: the second console is the Python client
        from lkmock import GameClient, BytesMem
        L = self.lib
        hub = RoomHub()
        sv = Services(hub=hub)
        host_a = MailboxHost(self.mem, sv, P.Geometry(0xEF0000), HostConfig())
        mb = BytesMem(0xEF0000)
        mb.write(0xEF0000, P.firmware_header(P.Geometry.cartridge(), b"APPAPPAP"))
        host_b = MailboxHost(mb, sv, P.Geometry(0xEF0000), HostConfig(account="bob"))
        gb = GameClient(mb, 0xEF0000)
        gb.detect()
        L.lk_detect()
        L.lk_open()
        gb.open()
        host_a.poll()
        host_b.poll()
        self.rx()
        gb.recv_all()
        L.lk_room_create()
        host_a.poll()
        ev = [s for s in self.rx() if s.op == P.EV_ROOM_STATE]
        code = ev[0].payload[3:9]
        gb.send(P.OP_ROOM_JOIN, code)
        host_b.poll()
        host_a.poll()
        self.assertEqual([s.payload[0] for s in self.rx() if s.op == P.EV_ROOM_STATE], [3])
        self.assertEqual(L.lk_peer_send(7, b"hi there", 8), 1)
        host_a.poll()
        host_b.poll()
        data = [s for s in gb.recv_all() if s.op == P.EV_PEER_DATA]
        self.assertEqual(data[0].payload, b"\x07hi there")


    def test_bulk_dma_pipelined_reads(self):
        """Three reads in flight on three ranges (SPEC 8.8), each answer naming its range; the piece copied out
        with lk_bulk_dma (WRAM) and lk_bulk_vram (a computer build copies into arrays)."""
        L = self.lib
        data = bytes((i * 7 + (i >> 8)) & 0xFF for i in range(100_000))
        from lkmock.fetch import Site
        site = Site()
        site.put("https://example.com/d.bin", data)
        self.sv.opener = site.open
        self.assertEqual(L.lk_detect(), P.SDK_OPEN)
        L.lk_open()
        self.host.poll()
        while L.lk_recv():
            pass
        url = b"https://example.com/d.bin"
        L.lk_fetch_open(url, len(url), 0, 0, None, 0)
        self.host.poll()
        self.assertEqual(L.lk_recv(), P.OP_FETCH_OPEN | P.RSP)
        sid = self.rsp[8]
        wram = (ctypes.c_ubyte * 0x20000).in_dll(L, "lk_host_wram")
        vram = (ctypes.c_ubyte * 0x10000).in_dll(L, "lk_host_vram")
        for b in range(3):
            self.assertTrue(L.lk_fetch_read(sid, b * 16384, 16384))
        got, done = bytearray(), False
        while not done:
            self.host.poll()
            while (op := L.lk_recv()):
                self.assertEqual((op, self.rsp[3]), (P.OP_FETCH_READ | P.RSP, 0))
                off, n, fl, _, so_far, boff = struct.unpack_from("<IHBBIH", bytes(self.rsp[8:22]))
                self.assertEqual(off, len(got))
                L.lk_bulk_dma(boff, 0x7F0000 + len(got) % 0x8000, n)
                got += bytes(wram[0x10000 + len(got) % 0x8000:0x10000 + len(got) % 0x8000 + n])
                if fl & P.FD_EOF:
                    done = True
                elif not done:
                    L.lk_fetch_read(sid, boff, 16384)
        self.assertEqual(bytes(got), data)
        L.lk_bulk_vram(0x100, 0x1000, 64)
        self.assertEqual(bytes(vram[0x2000:0x2040]), bytes(self.mem.mb[0x4100:0x4140]))

    def test_socket_requests_are_the_spec_s_bytes(self):
        L = self.lib
        self.assertEqual(L.lk_detect(), P.SDK_OPEN)
        self.assertTrue(L.lk_open())
        for n, (fn, args, want) in enumerate((
                (L.lk_sock_open, (b"wss://a.example/", 16, 1), b"\x34\x01\0\x10wss://a.example/"),
                (L.lk_sock_send, (7, b"hey", 3), b"\x35\x07\0hey"),
                (L.lk_sock_send_bulk, (7, 0x1234, 4096), b"\x35\x07\x02\x34\x12\0\x10"),
                (L.lk_sock_recv, (7, 0x0400, 1024), b"\x36\x07\0\0\x04\0\x04"),
                (L.lk_sock_close, (7,), b"\x37\x07")), 1):
            self.assertTrue(fn(*args))
            s = P.Slot.decode(self.mem.read(0xEF0100 + n * 256, 256))
            self.assertEqual(bytes([s.op]) + s.payload, want)
            self.assertEqual(s.tag == 0, fn is L.lk_sock_send)
        self.assertEqual(L.lk_sock_send(7, b"x" * 247, 247), 0)


@unittest.skipIf(subprocess.run([CC, "--version"], capture_output=True).returncode, "no C compiler")
class C89(unittest.TestCase):
    def test_c89_target_build(self):
        """The cartridge build (no LK_HOST) is plain C89."""
        src = ROOT / "lib" / "c" / "sd2link.c"
        r = subprocess.run([CC, "-std=c89", *WARN, "-Wno-int-to-pointer-cast", "-fsyntax-only", "-I",
                            str(src.parent), str(src)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()

# test_host.py -- the mock host and services against the Python game client (SPEC.md 6-10)
# SPDX-License-Identifier: MIT
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lkmock import proto as P  # noqa: E402
from lkmock import App, BytesMem, GameClient, HostConfig, MailboxHost, RoomHub, Services  # noqa: E402

APP = bytes.fromhex("0102030405060708")


class Clock:
    def __init__(self, t=1767225600.0):   # 2026-01-01 00:00:00 UTC
        self.t = t

    def __call__(self):
        return self.t


def rig(cfg=None, sv=None, app_id=APP, geo=None, clock=None):
    clock = clock or Clock()
    geo = geo or P.Geometry.cartridge()
    mem = BytesMem(geo.base)
    mem.write(geo.base, P.firmware_header(geo, app_id))      # what the firmware writes at load
    sv = sv or Services(clock=clock)
    host = MailboxHost(mem, sv, P.Geometry(geo.base), cfg or HostConfig(), clock=clock)
    host.account = "alice"
    game = GameClient(mem, geo.base)
    assert game.detect()
    return mem, host, game, sv, clock


def opened(**kw):
    mem, host, game, sv, clock = rig(**kw)
    game.open()
    host.poll()
    hello = game.recv()
    return mem, host, game, sv, clock, hello


def call(host, game, op, payload=b"", tag=None, polls=1):
    t = game.send(op, payload, tag=tag)
    assert t is not None
    for _ in range(polls):
        host.poll()
    got = game.recv_all()
    game.__dict__.setdefault("stash", []).extend(s for s in got if s.tag != t)
    return [s for s in got if s.tag == t]


def evs(game):
    """Events and answers not taken by call(), then whatever arrived since."""
    out = game.__dict__.pop("stash", []) + game.recv_all()
    return out


class Session(unittest.TestCase):
    def test_no_header_no_writes(self):
        mem = BytesMem(0xEF0000)
        host = MailboxHost(mem, Services(), P.Geometry(0xEF0000))
        host.poll()
        self.assertEqual(bytes(mem.buf), bytes(0x10000))

    def test_hello(self):
        mem, host, game, sv, clock, hello = opened()
        self.assertEqual(hello.op, P.OP_HELLO | P.RSP)
        self.assertEqual(hello.tag, 0xFE)
        proto, st, fl, mf, svc, mp = struct.unpack_from("<BBBBHH", hello.payload)
        self.assertEqual((proto, st, mf, mp), (1, P.ST_READY, 8, 248))
        self.assertEqual(svc, P.SV_ALL)
        self.assertTrue(fl & P.HF_DEVMODE)
        self.assertEqual(hello.payload[8:16].rstrip(b"\0"), b"mock-1.0")
        self.assertEqual(mem.read(0xEF0000 + P.H_HOST_EPOCH, 1)[0], game.epoch)

    def test_header_ownership(self):
        mem, host, game, sv, clock, hello = opened()
        h = mem.read(0xEF0000, 256)
        self.assertEqual(h[0:4], b"LKMB")
        self.assertEqual(h[P.H_APPID:P.H_APPID + 8], APP)
        self.assertEqual(h[0x60:0x100], bytes(0xA0))           # reserved stays zero

    def test_time(self):
        mem, host, game, sv, clock, _ = opened(sv=Services(clock=Clock(1767225600 + 3723), tz_offset_min=-180))
        (r,) = call(host, game, P.OP_TIME)
        unix, tz, y, mo, d, hh, mm, ss, wd, fl = struct.unpack_from("<IhHBBBBBBB", r.payload)
        self.assertEqual((unix, tz), (1767225600 + 3723, -180))
        self.assertEqual((y, mo, d, hh, mm, ss, wd), (2025, 12, 31, 22, 2, 3, 3))   # local = UTC-3, Wednesday
        self.assertEqual(fl & 1, 1)

    def test_status(self):
        mem, host, game, sv, clock, _ = opened()
        (r,) = call(host, game, P.OP_STATUS)
        st, fl, rssi, _, svc = struct.unpack_from("<BBbBH", r.payload)
        self.assertEqual((st, rssi, svc), (P.ST_READY, -55, P.SV_ALL))

    def test_unknown_and_bad(self):
        mem, host, game, sv, clock, _ = opened()
        (r,) = call(host, game, 0x3F)
        self.assertEqual(r.status, P.E_UNSUPPORTED)
        t = game.send(P.OP_TIME, b"", raw_len=300)
        host.poll()
        (r,) = [s for s in game.recv_all() if s.tag == t]
        self.assertEqual(r.status, P.E_BADREQ)

    def test_fire_and_forget(self):
        mem, host, game, sv, clock, _ = opened()
        self.assertEqual(call(host, game, P.OP_LED, struct.pack("<BBBBH", 2, 0, 255, 0, 2000), tag=0), [])
        self.assertEqual(sv.led_log, [(2, 0, 255, 0, 2000)])
        sv.led_off = True
        (r,) = call(host, game, P.OP_LED, struct.pack("<BBBBH", 1, 1, 2, 3, 0), tag=0)
        self.assertEqual((r.status, r.payload[0]), (P.E_DENIED, P.DENY_USER))

    def test_link_restart_resumes(self):
        """SPEC 7.6: a new host on a running game goes on from the counters the one before published; the requests
        it already took are not run again, its answers in flight are lost, the session goes on."""
        mem, host, game, sv, clock, _ = opened(cfg=HostConfig(latency_polls=5))
        call(host, game, P.OP_TIME)
        lost = game.send(P.OP_KV_GET, struct.pack("<BBHH", 0, 1, 0, 0) + b"k")   # a cloud op: answered 5 looks later
        host.poll()                                       # taken; the Link goes away before it answers
        before = sv.led_log[:]
        tail, head, ep = mem.read(0xEF0000 + P.H_REQ_TAIL, 3)
        host2 = MailboxHost(mem, sv, P.Geometry(0xEF0000), HostConfig(), clock=clock)
        host2.poll()
        self.assertTrue(host2.resumed)
        self.assertEqual((host2.req_tail, host2.rsp_head, host2.host_epoch), (tail, head, ep))
        self.assertEqual(host2.stats.requests, 0)          # nothing ran twice
        for _ in range(6):
            host2.poll()
        self.assertNotIn(lost, [r.tag for r in game.recv_all()])
        (r,) = call(host2, game, P.OP_TIME)
        self.assertEqual(r.status, P.OK)
        self.assertEqual(sv.led_log, before)
        # a freshly loaded game (the firmware zeroed the header): from 0
        mem2, h3, game3, *_ = rig()
        h3.poll()
        self.assertFalse(h3.resumed)


    def test_request_ring_full(self):
        mem, host, game, sv, clock, _ = opened()
        tags = [game.send(P.OP_TIME) for _ in range(17)]
        self.assertTrue(all(tags[:16]))
        self.assertIsNone(tags[16])                 # 16 pending: full
        host.poll()
        got = game.recv_all()
        self.assertEqual(sorted(s.tag for s in got), sorted(tags[:16]))
        self.assertIsNotNone(game.send(P.OP_TIME))

    def test_response_ring_full_waits(self):
        mem, host, game, sv, clock, _ = opened()
        tags = [game.send(P.OP_TIME) for _ in range(16)]
        host.poll()
        tags += [game.send(P.OP_TIME) for _ in range(8)]
        host.poll()                                 # 24 answers, room for 16
        first = game.recv_all()
        self.assertEqual(len(first), 16)
        host.poll()
        rest = game.recv_all()
        self.assertEqual(len(rest), 8)
        self.assertEqual(sorted(s.tag for s in first + rest), sorted(tags))

    def test_new_epoch_drops_old(self):
        mem, host, game, sv, clock, _ = opened(cfg=HostConfig(latency_polls=3))
        game.send(P.OP_KV_GET, struct.pack("<BBHH", 0, 3, 0, 0) + b"abc")
        host.poll()                                 # in flight
        stale = game.send(P.OP_TIME)                # written, then the console resets
        game.open()                                 # new epoch before the host saw `stale`
        for _ in range(5):
            host.poll()
        got = game.recv_all()
        self.assertEqual([s.op for s in got], [P.OP_HELLO | P.RSP])
        self.assertNotIn(stale, [s.tag for s in got])
        self.assertGreaterEqual(host.stats.dropped_stale, 1)

    def test_out_of_order(self):
        mem, host, game, sv, clock, _ = opened(cfg=HostConfig(latency_polls=2))
        tk = game.send(P.OP_KV_GET, struct.pack("<BBHH", 0, 3, 0, 0) + b"abc")
        tt = game.send(P.OP_TIME)
        host.poll()
        self.assertEqual([s.tag for s in game.recv_all()], [tt])   # the local answer first
        host.poll()
        host.poll()
        self.assertEqual([(s.tag, s.status) for s in game.recv_all()], [(tk, P.E_NOTFOUND)])

    def test_max_inflight(self):
        mem, host, game, sv, clock, _ = opened(cfg=HostConfig(latency_polls=5, max_inflight=2))
        for _ in range(3):
            game.send(P.OP_KV_GET, struct.pack("<BBHH", 0, 3, 0, 0) + b"abc")
        host.poll()
        busy = [s for s in game.recv_all() if s.status == P.E_BUSY]
        self.assertEqual(len(busy), 1)

    def test_heartbeat(self):
        mem, host, game, sv, clock, _ = opened()
        hb0 = mem.read(0xEF0000 + P.H_HEARTBEAT, 1)[0]
        host.poll()
        self.assertEqual(mem.read(0xEF0000 + P.H_HEARTBEAT, 1)[0], hb0)
        clock.t += 1.0
        host.poll()
        self.assertEqual(mem.read(0xEF0000 + P.H_HEARTBEAT, 1)[0], (hb0 + 1) & 0xFF)

    def test_broken_ring_resyncs(self):
        mem, host, game, sv, clock, _ = opened()
        mem.write(0xEF0000 + P.H_REQ_HEAD, bytes([(host.req_tail + 100) & 0xFF]))
        host.poll()
        self.assertEqual(host.stats.resyncs, 1)
        self.assertEqual(mem.read(0xEF0000 + P.H_REQ_TAIL, 1)[0], mem.read(0xEF0000 + P.H_REQ_HEAD, 1)[0])


class States(unittest.TestCase):
    def test_policy_off_event(self):
        mem, host, game, sv, clock, _ = opened()
        host.cfg.policy_off = True
        host.poll()
        ev = game.recv_all()
        self.assertEqual(ev[0].op, P.EV_HOST_STATE)
        self.assertEqual(ev[0].payload[0], P.ST_POLICY_OFF)
        (r,) = call(host, game, P.OP_TIME)
        self.assertEqual((r.status, r.payload[0]), (P.E_DENIED, P.DENY_POLICY))
        (r,) = call(host, game, P.OP_STATUS)
        self.assertEqual(r.status, P.OK)

    def test_app_disabled(self):
        sv = Services()
        sv.register(App(APP, registered=True, enabled=False))
        mem, host, game, sv, clock, hello = opened(sv=sv)
        self.assertEqual(hello.payload[1], P.ST_POLICY_OFF)
        (r,) = call(host, game, P.OP_TIME)
        self.assertEqual((r.status, r.payload[0]), (P.E_DENIED, P.DENY_APP_OFF))

    def test_unregistered_only_local(self):
        sv = Services()
        sv.dev_open = False
        mem, host, game, sv, clock, hello = opened(sv=sv, cfg=HostConfig(devmode=False))
        self.assertEqual(struct.unpack_from("<H", hello.payload, 4)[0], P.SV_CORE | P.SV_LED)
        self.assertFalse(hello.payload[2] & P.HF_REGISTERED)
        (r,) = call(host, game, P.OP_KV_GET, struct.pack("<BBHH", 0, 1, 0, 0) + b"k")
        self.assertEqual((r.status, r.payload[0]), (P.E_DENIED, P.DENY_UNREGISTERED))
        (r,) = call(host, game, P.OP_TIME)
        self.assertEqual(r.status, P.OK)

    def test_registered_without_devmode(self):
        sv = Services()
        sv.dev_open = False
        sv.register(App(APP, name="Test", registered=True, services=P.SV_LOCAL | P.SV_KV))
        mem, host, game, sv, clock, hello = opened(sv=sv, cfg=HostConfig(devmode=False))
        self.assertEqual(struct.unpack_from("<H", hello.payload, 4)[0], P.SV_LOCAL | P.SV_KV)
        (r,) = call(host, game, P.OP_KV_GET, struct.pack("<BBHH", 0, 1, 0, 0) + b"k")
        self.assertEqual(r.status, P.E_NOTFOUND)
        (r,) = call(host, game, P.OP_SCORE_ME, b"\0")
        self.assertEqual(r.status, P.E_DENIED)

    def test_busy(self):
        mem, host, game, sv, clock, hello = opened(cfg=HostConfig(busy=True))
        self.assertEqual(hello.payload[1], P.ST_BUSY)
        (r,) = call(host, game, P.OP_TIME)
        self.assertEqual(r.status, P.OK)
        (r,) = call(host, game, P.OP_KV_GET, struct.pack("<BBHH", 0, 1, 0, 0) + b"k")
        self.assertEqual(r.status, P.E_BUSY)

    def test_offline(self):
        mem, host, game, sv, clock, hello = opened(cfg=HostConfig(online=False))
        (r,) = call(host, game, P.OP_KV_GET, struct.pack("<BBHH", 0, 1, 0, 0) + b"k")
        self.assertEqual(r.status, P.E_OFFLINE)

    def test_user_off(self):
        mem, host, game, sv, clock, hello = opened(cfg=HostConfig(user_off=True))
        self.assertEqual(hello.payload[1], P.ST_USER_OFF)
        (r,) = call(host, game, P.OP_TIME)
        self.assertEqual((r.status, r.payload[0]), (P.E_DENIED, P.DENY_USER))


def kv_get(scope, key, boff=0, bmax=0):
    return struct.pack("<BBHH", scope, len(key), boff, bmax) + key


def kv_put(key, val=b"", boff=0xFFFF, vlen=None, ifver=0):
    return struct.pack("<BBHHI", 0, len(key), boff, len(val) if vlen is None else vlen, ifver) + key + \
        (val if boff == 0xFFFF else b"")


class KV(unittest.TestCase):
    def test_inline_roundtrip_and_versions(self):
        mem, host, game, sv, clock, _ = opened()
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"boot"))
        self.assertEqual(r.status, P.E_NOTFOUND)
        (r,) = call(host, game, P.OP_KV_PUT, kv_put(b"boot", b"\x01\x00"))
        self.assertEqual((r.status, struct.unpack("<I", r.payload)[0]), (P.OK, 1))
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"boot"))
        ln, ver, where = struct.unpack_from("<HIB", r.payload)
        self.assertEqual((r.status, ln, ver, where, r.payload[8:]), (P.OK, 2, 1, 0, b"\x01\x00"))
        (r,) = call(host, game, P.OP_KV_PUT, kv_put(b"boot", b"\x02\x00", ifver=7))
        self.assertEqual((r.status, struct.unpack("<I", r.payload)[0]), (P.E_CONFLICT, 1))
        (r,) = call(host, game, P.OP_KV_PUT, kv_put(b"boot", b"\x02\x00", ifver=1))
        self.assertEqual(struct.unpack("<I", r.payload)[0], 2)
        (r,) = call(host, game, P.OP_KV_DEL, b"\0\x04boot")
        self.assertEqual(r.status, P.OK)
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"boot"))
        self.assertEqual(r.status, P.E_NOTFOUND)

    def test_bulk(self):
        mem, host, game, sv, clock, _ = opened()
        big = bytes(range(256)) * 12                # 3072 bytes
        game.put_bulk(0x100, big)
        (r,) = call(host, game, P.OP_KV_PUT, kv_put(b"level.1", boff=0x100, vlen=len(big)))
        self.assertEqual(r.status, P.OK)
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"level.1"))
        self.assertEqual(r.status, P.E_TOOBIG)               # 3 KB does not fit inline
        self.assertEqual(struct.unpack_from("<HI", r.payload), (len(big), 1))
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"level.1", 0x2000, 1000))
        self.assertEqual(r.status, P.E_TOOBIG)               # nor in 1000 bytes
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"level.1", 0x2000, 4096))
        self.assertEqual((r.status, r.payload[6]), (P.OK, 1))
        self.assertEqual(game.bulk(0x2000, len(big)), big)

    def test_ranges_and_keys(self):
        mem, host, game, sv, clock, _ = opened()
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"k", 0xBFF0, 0x20))
        self.assertEqual(r.status, P.E_RANGE)                # past the 48 KB area
        (r,) = call(host, game, P.OP_KV_PUT, kv_put(b"k", boff=0xC000, vlen=1))
        self.assertEqual(r.status, P.E_RANGE)
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"bad key"))
        self.assertEqual(r.status, P.E_BADREQ)
        (r,) = call(host, game, P.OP_KV_PUT, b"\x01\x01\xff\xff\x00\x00\0\0\0\0k")
        self.assertEqual(r.status, P.E_BADREQ)               # the game scope is read-only

    def test_app_scope_read_only_and_shared(self):
        mem, host, game, sv, clock, _ = opened()
        sv.kv[(APP, 1, "", b"motd")] = (3, b"hello")
        (r,) = call(host, game, P.OP_KV_GET, kv_get(1, b"motd"))
        self.assertEqual((r.status, r.payload[8:]), (P.OK, b"hello"))

    def test_players_are_separate(self):
        sv = Services(clock=Clock())
        _, h1, g1, *_ = opened(sv=sv)
        _, h2, g2, *_ = opened(sv=sv)
        h2.account = "bob"
        call(h1, g1, P.OP_KV_PUT, kv_put(b"k", b"A"))
        (r,) = call(h2, g2, P.OP_KV_GET, kv_get(0, b"k"))
        self.assertEqual(r.status, P.E_NOTFOUND)

    def test_quota_keys(self):
        mem, host, game, sv, clock, _ = opened()
        for i in range(64):
            sv.kv[(APP, 0, "alice", b"k%d" % i)] = (1, b"x")
        (r,) = call(host, game, P.OP_KV_PUT, kv_put(b"one-more", b"x"))
        self.assertEqual(r.status, P.E_QUOTA)

    def test_rate(self):
        mem, host, game, sv, clock, _ = opened()
        st = []
        for _ in range(25):
            st += [r.status for r in call(host, game, P.OP_KV_GET, kv_get(0, b"k"))]
        self.assertEqual(st.count(P.E_NOTFOUND), 20)         # the burst
        self.assertEqual(st.count(P.E_RATE), 5)
        clock.t += 60
        (r,) = call(host, game, P.OP_KV_GET, kv_get(0, b"k"))
        self.assertEqual(r.status, P.E_NOTFOUND)


class Scores(unittest.TestCase):
    def test_board(self):
        clock = Clock()
        sv = Services(clock=clock)
        hosts = []
        for name in ("alice", "bob", "carol"):
            _, h, g, *_ = opened(sv=sv, clock=clock)
            h.account = name
            hosts.append((h, g))
        sv.share_nick.add(("bob", APP))
        hosts[1][0].nick = "BOBBY"
        for (h, g), score in zip(hosts, (500, 900, 700)):
            (r,) = call(h, g, P.OP_SCORE_POST, struct.pack("<BBI", 2, 0, score))
            self.assertEqual(r.status, P.OK)
        h, g = hosts[0]
        (r,) = call(h, g, P.OP_SCORE_TOP, struct.pack("<BBH", 2, 10, 0))
        n = r.payload[0]
        rows = [struct.unpack_from("<II16s", r.payload, 1 + 24 * i) for i in range(n)]
        self.assertEqual([(rk, sc) for rk, sc, _ in rows], [(1, 900), (2, 700), (3, 500)])
        self.assertEqual(rows[0][2].rstrip(b"\0"), b"BOBBY")
        self.assertTrue(rows[1][2].startswith(b"Player-"))
        (r,) = call(h, g, P.OP_SCORE_POST, struct.pack("<BBI", 2, 0, 800))
        self.assertEqual(r.status, P.E_RATE)                 # 10 s between posts
        clock.t += 11
        (r,) = call(h, g, P.OP_SCORE_POST, struct.pack("<BBI", 2, 0, 800))
        self.assertEqual(struct.unpack("<IIB", r.payload), (2, 800, 1))
        clock.t += 11
        (r,) = call(h, g, P.OP_SCORE_POST, struct.pack("<BBI", 2, 0, 100))
        self.assertEqual(struct.unpack("<IIB", r.payload), (2, 800, 0))
        (r,) = call(h, g, P.OP_SCORE_ME, b"\x02")
        self.assertEqual(struct.unpack("<II", r.payload), (2, 800))


class Identity(unittest.TestCase):
    def test_per_game_pseudonym(self):
        sv = Services()
        _, h1, g1, *_ = opened(sv=sv)
        _, h2, g2, *_ = opened(sv=sv, app_id=bytes(range(8, 16)))
        (a,) = call(h1, g1, P.OP_IDENTITY)
        (b,) = call(h2, g2, P.OP_IDENTITY)
        self.assertNotEqual(a.payload[:8], b.payload[:8])     # two games, two ids
        self.assertEqual(a.payload[9], 0)                     # no nickname without permission
        h1.nick = "ALICE"
        sv.share_nick.add(("alice", APP))
        (a2,) = call(h1, g1, P.OP_IDENTITY)
        self.assertEqual(a2.payload[:8], a.payload[:8])       # stable
        self.assertEqual(a2.payload[10:10 + a2.payload[9]], b"ALICE")


class Rooms(unittest.TestCase):
    def test_pair_and_exchange(self):
        sv = Services(hub=RoomHub())
        _, ha, ga, *_ = opened(sv=sv)
        _, hb, gb, *_ = opened(sv=sv)
        hb.account = "bob"
        (r,) = call(ha, ga, P.OP_ROOM_CREATE)
        self.assertEqual(r.status, P.OK)
        ha.poll()
        (ev,) = evs(ga)
        self.assertEqual((ev.op, ev.payload[0]), (P.EV_ROOM_STATE, 1))
        code = ev.payload[3:9]
        (r,) = call(hb, gb, P.OP_ROOM_JOIN, code)
        self.assertEqual(r.status, P.OK)
        hb.poll()
        ha.poll()
        (eb,) = evs(gb)
        (ea,) = evs(ga)
        self.assertEqual((ea.payload[0], ea.payload[1], eb.payload[0], eb.payload[1]), (3, 0, 3, 1))
        self.assertEqual(eb.payload[9:17], sv.player_id(ha))
        ga.send(P.OP_PEER_SEND, b"\x01ping", tag=0)
        ha.poll()
        hb.poll()
        (d,) = evs(gb)
        self.assertEqual((d.op, d.payload), (P.EV_PEER_DATA, b"\x01ping"))
        call(ha, ga, P.OP_ROOM_LEAVE)
        hb.poll()
        (c,) = evs(gb)
        self.assertEqual((c.op, c.payload[0], c.payload[2]), (P.EV_ROOM_STATE, 4, 1))

    def test_other_game_refused(self):
        sv = Services(hub=RoomHub())
        _, ha, ga, *_ = opened(sv=sv)
        _, hb, gb, *_ = opened(sv=sv, app_id=bytes(8))
        call(ha, ga, P.OP_ROOM_CREATE)
        ha.poll()
        code = evs(ga)[0].payload[3:9]
        (r,) = call(hb, gb, P.OP_ROOM_JOIN, code)
        self.assertEqual(r.status, P.E_DENIED)

    def test_peer_drops_when_full(self):
        sv = Services(hub=RoomHub())
        _, ha, ga, *_ = opened(sv=sv)
        _, hb, gb, *_ = opened(sv=sv)
        call(ha, ga, P.OP_ROOM_CREATE)
        ha.poll()
        code = evs(ga)[0].payload[3:9]
        call(hb, gb, P.OP_ROOM_JOIN, code)
        hb.poll()
        ha.poll()
        evs(ga)
        evs(gb)
        for i in range(30):                         # b never reads: its ring fills
            ga.send(P.OP_PEER_SEND, bytes([0, i]), tag=0)
            ha.poll()
        hb.poll()
        got = evs(gb)
        self.assertEqual(len(got), 16)
        self.assertGreater(hb.stats.peer_dropped, 0)
        hb.poll()
        tail = evs(gb)
        self.assertEqual(tail[-1].op, P.EV_PEER_DROPS)
        self.assertEqual(struct.unpack("<H", tail[-1].payload)[0], hb.stats.peer_dropped)


class Emulator(unittest.TestCase):
    def test_mock_writes_the_header(self):
        geo = P.Geometry.emulator()
        mem = BytesMem(geo.base, 0x8000)
        host = MailboxHost(mem, Services(), geo, HostConfig(write_fw_header=True))
        game = GameClient(mem, geo.base)
        self.assertTrue(game.detect())
        self.assertEqual((game.geo.nslots, game.geo.bulksize), (8, 0x4000))
        game.open()
        host.poll()
        self.assertEqual(game.recv().op, P.OP_HELLO | P.RSP)


if __name__ == "__main__":
    unittest.main()

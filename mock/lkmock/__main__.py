# python3 -m lkmock -- run the mock
# SPDX-License-Identifier: MIT
#   usb2snes  serve a game's mailbox through a usb2snes server (QUsb2Snes, SNI) attached to an emulator
#             (--emu: the WRAM mailbox of an LK_EMU build, the mock writing its header) or to a cartridge
#   server    the developer-mode SDK server (SPEC 12.5) for a real Link
from __future__ import annotations

import argparse
import time

from . import proto as P
from .host import HostConfig, MailboxHost
from .mem import Usb2SnesMem
from .server import serve
from .services import Services


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lkmock")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("usb2snes")
    u.add_argument("--url", default="ws://localhost:23074")
    u.add_argument("--device")
    u.add_argument("--cart", action="store_true", help="the cartridge's $EF0000 mailbox, not the emulator mode's")
    u.add_argument("--store", help="JSON file that keeps the KV store and the scores")
    u.add_argument("--app-id", default="0" * 16, help="emulator mode: the app_id the mock writes in the header "
                   "(the ROM's LKSD descriptor, 16 hex digits)")
    u.add_argument("--card", help="a folder standing for the card's /sd2snes/sdk/ (FILES; default: a temporary one)")
    u.add_argument("--tz", type=int, default=0, help="UTC offset in minutes for TIME")
    u.add_argument("--hz", type=float, default=60.0, help="polls per second")
    s = sub.add_parser("server")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--store")
    s.add_argument("--site", help="a folder whose files the server holds as https://<site-host>/<file>, fetched in proxy mode")
    s.add_argument("--site-host", default="sdk-test.example")
    a = ap.parse_args(argv)
    if a.cmd == "server":
        sv = Services(store=a.store)
        if a.site:
            import os
            from .fetch import Site, real_open
            site = Site()
            for f in sorted(os.listdir(a.site)):
                p = os.path.join(a.site, f)
                if os.path.isfile(p):
                    site.put(f"https://{a.site_host}/{f}", open(p, "rb").read(),
                             "text/plain" if f.endswith(".txt") else "application/octet-stream")
            host = a.site_host.lower()
            sv.opener = lambda m, u, h, b, ok: (site.open if (u.split("/")[2].lower() == host) else real_open)(m, u, h, b, ok)
            sv.proxy_hosts.add(host)
            print(f"lkmock: {len(site.res)} file(s) at https://{a.site_host}/ (proxy mode)", flush=True)
        httpd = serve(sv, a.host, a.port)
        print(f"lkmock server on http://{a.host}:{a.port}/v1/sdk/ (developer mode)", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            httpd.shutdown()
        return
    mem = Usb2SnesMem(a.url, a.device)
    geo = P.Geometry.cartridge() if a.cart else P.Geometry.emulator()
    host = MailboxHost(mem, Services(store=a.store, tz_offset_min=a.tz, sdk_dir=a.card), geo,
                       HostConfig(write_fw_header=not a.cart), app_id=bytes.fromhex(a.app_id))
    print(f"lkmock: serving {'$EF0000' if a.cart else '$7F0000 (emulator mode)'} on {mem.device}; "
          f"the games' files in {host.sv.sdk_dir}", flush=True)
    period = 1.0 / a.hz
    try:
        while True:
            t = time.monotonic()
            host.poll()
            time.sleep(max(0.0, period - (time.monotonic() - t)))
    except KeyboardInterrupt:
        mem.close()


if __name__ == "__main__":
    main()

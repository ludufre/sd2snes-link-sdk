#!/usr/bin/env python3
# lksum.py -- the examples' checksum of files (mock/lkmock/lksum.py): what examples/fetch and
# examples/dlc show as "SUM $xxxx" for a download of the file.  usage: tools/lksum.py FILE...
# SPDX-License-Identifier: MIT
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mock"))
from lkmock.lksum import lksum  # noqa: E402

if __name__ == "__main__":
    for f in sys.argv[1:]:
        d = Path(f).read_bytes()
        print(f"${lksum(d):04X}  {len(d)} bytes  {f}")

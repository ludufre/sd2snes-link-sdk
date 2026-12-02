#!/bin/sh
# build.sh -- the asar library's self-test ROMs: build/selftest.sfc and build/selftest-emu.sfc
set -e
here=$(cd "$(dirname "$0")" && pwd)
ASAR="${ASAR:-asar}"
"$ASAR" --version 2>/dev/null | grep -qi 'asar' || { echo "build.sh: ASAR=<the SNES assembler asar 1.8+>" >&2; exit 2; }
mkdir -p "$here/build"
python3 "$here/../../tools/gen_defs.py" --check
cd "$here"
for v in hw emu; do
  d=""; n=selftest
  [ $v = emu ] && { d="-DLK_EMU=1"; n=selftest-emu; }
  rm -f "build/$n.sfc"
  "$ASAR" $d --fix-checksum=off -werror selftest.asm "build/$n.sfc"
  python3 ../../tools/snesrom.py fix "build/$n.sfc"
done
python3 ../../tools/snesrom.py check build/selftest.sfc

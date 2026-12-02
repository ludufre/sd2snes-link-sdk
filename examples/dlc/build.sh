#!/bin/sh
# build.sh -- the DLC example: build/dlc.sfc (cartridge) and build/dlc-emu.sfc (emulator mode).
# The text routines (common.inc, macros.inc) are the fetch example's.
set -e
here=$(cd "$(dirname "$0")" && pwd)
lib="$here/../../lib/ca65"
shared="$here/../fetch"
out="${OUT:-$here/build}"
mkdir -p "$out"
python3 "$here/../../tools/mkfont.py" "$out/font.bin"
for v in hw emu; do
  def=""; name=dlc
  [ $v = emu ] && { def="-D LK_EMU=1"; name=dlc-emu; }
  ca65 --cpu 65816 $def -I "$lib" -o "$out/sd2link-$v.o" "$lib/sd2link.s"
  ca65 --cpu 65816 $def -I "$lib" -I "$shared" -I "$out" --bin-include-dir "$out" -o "$out/dlc-$v.o" "$here/dlc.s"
  ld65 -C "$here/dlc.cfg" -m "$out/$name.map" -o "$out/$name.sfc" "$out/dlc-$v.o" "$out/sd2link-$v.o"
  python3 "$here/../../tools/snesrom.py" fix "$out/$name.sfc"
done
python3 "$here/../../tools/snesrom.py" check "$out/dlc.sfc"

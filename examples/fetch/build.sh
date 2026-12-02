#!/bin/sh
# build.sh -- the fetch example: build/fetch.sfc (cartridge) and build/fetch-emu.sfc (emulator mode)
set -e
here=$(cd "$(dirname "$0")" && pwd)
lib="$here/../../lib/ca65"
out="${OUT:-$here/build}"
mkdir -p "$out"
python3 "$here/../../tools/mkfont.py" "$out/font.bin"
for v in hw emu; do
  def=""; name=fetch
  [ $v = emu ] && { def="-D LK_EMU=1"; name=fetch-emu; }
  ca65 --cpu 65816 $def -I "$lib" -o "$out/sd2link-$v.o" "$lib/sd2link.s"
  ca65 --cpu 65816 $def -I "$lib" -I "$here" -I "$out" --bin-include-dir "$out" -o "$out/fetch-$v.o" "$here/fetch.s"
  ld65 -C "$here/fetch.cfg" -m "$out/$name.map" -o "$out/$name.sfc" "$out/fetch-$v.o" "$out/sd2link-$v.o"
  python3 "$here/../../tools/snesrom.py" fix "$out/$name.sfc"
done
python3 "$here/../../tools/snesrom.py" check "$out/fetch.sfc"

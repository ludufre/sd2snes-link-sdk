#!/bin/sh
# build.sh -- assembles the example with ca65/ld65: hello.sfc (cartridge) and hello-emu.sfc
# (emulator mode: the mailbox in WRAM $7F0000, served by the mock through usb2snes).
set -e
here=$(cd "$(dirname "$0")" && pwd)
lib="$here/../../lib/ca65"
out="${OUT:-$here/build}"
mkdir -p "$out"
python3 "$here/../../tools/mkfont.py" "$out/font.bin"
for v in hw emu; do
  def=""; name=hello
  [ $v = emu ] && { def="-D LK_EMU=1"; name=hello-emu; }
  ca65 --cpu 65816 $def -I "$lib" -o "$out/sd2link-$v.o" "$lib/sd2link.s"
  ca65 --cpu 65816 $def -I "$lib" -I "$out" --bin-include-dir "$out" -o "$out/hello-$v.o" "$here/hello.s"
  ld65 -C "$here/hello.cfg" -m "$out/$name.map" -o "$out/$name.sfc" "$out/hello-$v.o" "$out/sd2link-$v.o"
  python3 "$here/../../tools/snesrom.py" fix "$out/$name.sfc"
done
python3 "$here/../../tools/snesrom.py" check "$out/hello.sfc"

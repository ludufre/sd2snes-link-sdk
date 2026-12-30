# sd2snes+ Link SDK (v1, draft 4)

Lets a SNES homebrew fetch content from the internet (news, a high-score table, DLC) through the sd2snes+ Link, into its own
memory or straight into its own folder on the SD card, with the project's back end checking the game, the user's
consent and the approved domains.
The protocol is in [SPEC.md](SPEC.md) (section 1A is the main flow). License: MIT.

The sd2snes+ Link of this version serves the session (HELLO, STATUS), the downloads (FETCH) and the game's folder on
the card (FILES). Version 1.2 of the Link, **in beta**, adds protocol 2: a Bluetooth keyboard, messages between friends
and, from 1.2b4, [sockets](#sockets-spec-section-815), for a game with a server of its own. It needs firmware 3.2, also
in beta. The other extension services of SPEC section 8 (time, LED, identity, key/value store, scores, presence,
rooms) are specified, but only the mock serves them, when it plays the Link through usb2snes; a real Link answers them
`E_UNSUPPORTED` ("NOT SUPPORTED"), also in developer mode.

| Path | What |
|---|---|
| `lib/ca65/` | the library for ca65 (`sd2link.s`, `sd2link.inc`) |
| `lib/asar/` | the same for asar 1.8+ (`sd2link.asm`; `build.sh` makes a self-test ROM) |
| `lib/c/` | the same in C89 for pvsneslib or any 65816 C compiler (`sd2link.h`, `sd2link.c`) |
| `examples/fetch/` | downloads a text, then a file the fast way (3 reads of 16 KB in flight, each piece copied out by DMA), shows progress, a checksum and the frames it took |
| `examples/dlc/` | downloads a file straight to the card (FILE_FETCH, with progress), lists it, reads it back the fast way with a checksum, deletes it on A |
| `examples/hello/` | status, time and a value kept in the cloud: the extension services, simulator only (a real Link answers them `E_UNSUPPORTED`) |
| `mock/` | `lkmock`: the Link and the cloud in Python, for an emulator (usb2snes) or a real Link in developer mode |
| `tools/` | font, ROM header check/checksum, constants generator, `lksum.py` (the examples' checksum of a file) |

## Fetching a URL (ca65)

```asm
        jsl lk_detect           ; once: C=1 when the mailbox is open
        bcc offline
        jsl lk_open             ; a session
        ; ... once the HELLO answered:
        lda #<(url_end-url)     ; the URL the game carries
        sta lk_len
        ldx #.loword(url)
        stx lk_ptr
        lda #^url
        sta lk_ptr+2
        stz lk_vlen             ; no etag
        lda #0                  ; GET, no flags (lk_arg+0..9 = 0)
        jsl lk_fetch_open
        ; every frame:
@rx:    jsl lk_recv             ; C=1, A = op of an answer in lk_rsp
        bcc @done
        cmp #LK_OP_FETCH_OPEN | LK_RSP      ; lk_rsp+3 status, +8 stream, +10 HTTP status, +12 total
        ...
        lda lk_rsp+LKS_PAYLOAD          ; the stream
        ldx #0                          ; land at the start of the bulk area
        ldy #16384                      ; at most 16 KB
        jsl lk_fetch_read
        ...
        cmp #LK_OP_FETCH_READ | LK_RSP  ; +8 offset, +12 length, +14 EOF flag; bytes at LK_BULK
        ; copy the piece wherever the game wants, then read again until EOF
```

### The fast way: reads in flight and DMA (SPEC sections 6.5 and 8.8)

One read at a time waits a round trip per piece (the Link's next look, the network, the write, the game's next frame):
~50 KB/s. Keep **2-4 reads of the stream in flight** on different ranges of the bulk area (they are answered in order;
each answer says its range at `+20`, `LK_RSP_PAYLOAD[12]` in C) and copy each piece out with **one DMA**:

| C | ca65 / asar (JSL; X, Y 16-bit) |
|---|---|
| `lk_bulk_dma(bulk_off, wram_addr, len)` | X = bulk offset, Y = length, `lk_arg+0..2` = a WRAM address ($7E0000-$7FFFFF) |
| `lk_bulk_vram(bulk_off, vram_word_addr, len)` | X = bulk offset, Y = length (even), `lk_arg+0..1` = a VRAM word address; VMAIN = $80; vblank or forced blank |

Both use DMA channel 7 (`LK_DMA_CH` to change it) and stop the CPU 8 master clocks a byte: 16 KB in ~0.37 of a frame.
In emulator mode (`LK_EMU`) the bulk area is WRAM, and `lk_bulk_dma` copies with MVN (a DMA cannot go from WRAM to
WRAM).

```asm
        ; after the open: three reads of 16 KB on $0000, $4000, $8000 of the bulk area
        ; on each answer of the stream:
        ldx lk_rsp+LKS_PAYLOAD+12       ; the range this piece is in
        ldy lk_rsp+LKS_PAYLOAD+4        ; its length
        jsl lk_bulk_dma                 ; to the WRAM address at lk_arg+0..2
        ; unless the answer had LK_FD_EOF: the same range again
        lda stream
        ldx lk_rsp+LKS_PAYLOAD+12
        ldy #16384
        jsl lk_fetch_read
```

After EOF (or an error) the reads still in flight answer the same way (0 bytes with EOF, or the same error): count the
answers. `examples/fetch` does all this and sums every piece with a word checksum that costs ~1.2 frames per 16 KB in
SlowROM (`tools/lksum.py FILE` prints the same sum for a file); with a host that answers at once the game takes the file at
~520 KB/s, so on the hardware the Link's side (~300 KB/s on a direct fetch) is the limit.

In C:

```c
if (lk_detect() == LK_SDK_OPEN) lk_open();
lk_fetch_open(url, sizeof url - 1, 0, 0, 0, 0);
/* each frame */
while ((op = lk_recv())) {
  if (op == (LK_OP_FETCH_OPEN | LK_RSP) && !lk_rsp[3]) lk_fetch_read(LK_RSP_PAYLOAD[0], 0, 16384);
  else if (op == (LK_OP_FETCH_READ | LK_RSP) && !lk_rsp[3]) { /* lk_bulk_read(0, dst, len); read again unless EOF */ }
  else if (lk_rsp[3]) show(lk_errstr(lk_rsp[3]));
}
```

## Sockets (SPEC section 8.15)

One WebSocket to a server of the game, for a game whose server pushes data all the time (an online world, a lobby). Only
with bit `LK_SV_SOCKET` in the services (`B+$46`): the Link has it from 1.2b4, in beta. A registered game also needs the
permission of an admin. The URL is `wss://` on an approved domain; in developer mode also `ws://` to the
computer of the SDK server, any port.

| C | ca65 / asar (JSL; C = 1 sent, A = tag) |
|---|---|
| `lk_sock_open(url, ulen, flags)` | url `lk_ptr`/`lk_len`, A = flags (`LK_SKO_LATEST`) |
| `lk_sock_send(sock, data, len)` | A = socket, data `lk_ptr`/`lk_len` (1-246): one binary message, only a failure is answered |
| `lk_sock_send_bulk(sock, bulk_off, len)` | A = socket, X = bulk offset, Y = length (1-4096) |
| `lk_sock_recv(sock, bulk_off, max)` | A = socket, X = bulk offset, Y = max (1-4096; up to 4 may be pending) |
| `lk_sock_close(sock)` | A = socket |

```c
lk_sock_open("wss://play.example.com/ws", 25, LK_SKO_LATEST);
/* each frame */
while ((op = lk_recv())) {
  p = LK_RSP_PAYLOAD;
  if (op == (LK_OP_SOCK_OPEN | LK_RSP) && !lk_rsp[3]) {
    sock = p[0];
    lk_sock_recv(sock, 0x0000, 1024);
    lk_sock_recv(sock, 0x0400, 1024);
  } else if (op == (LK_OP_SOCK_RECV | LK_RSP)) {
    if (lk_rsp[3] || (p[1] & LK_SKR_CLOSED)) lost();            /* wait 2 s, then 4, 8 ... 30, and open again */
    else {
      off = p[6] | (p[7] << 8);
      lk_bulk_dma(off, 0x7E2000, p[2] | (p[3] << 8));
      lk_sock_recv(sock, off, 1024);
    }
  }
}
if (changed) lk_sock_send(sock, state, sizeof state);
```

`python3 -m lkmock` needs `pip install websockets` for it.

## DLC on the card (SPEC section 8.12)

The game's files live in `/sd2snes/sdk/<app_id>/` and nowhere else; names are 1-32 of `[A-Za-z0-9._-]`. The Link
writes the download itself (64 KB per look, so the game keeps running and gets `LK_EV_FILE_PROGRESS` events); the game
reads the file back in pieces whenever it wants, also offline (the fast way too: several reads in flight, DMA).

| C | ca65 / asar (JSL; C = 1 sent, A = tag) |
|---|---|
| `lk_file_fetch(name, nlen, url, ulen, flags, etag, elen)` | url `lk_ptr`/`lk_len`, A = flags, etag `lk_vptr`/`lk_vlen`, name pointer `lk_arg+0..2`, length `lk_arg+3` |
| `lk_file_list(first)` | X = first |
| `lk_file_read(name, nlen, offset, bulk_off, max)` | name `lk_ptr`/`lk_len`, offset `lk_arg+0..3`, X = bulk offset, Y = max (1-32768; several may be in flight) |
| `lk_file_delete(name, nlen)` | name `lk_ptr`/`lk_len` |
| `lk_file_space()` | no arguments |

```c
lk_file_fetch("level9.bin", 10, url, sizeof url - 1, 0, 0, 0);
/* each frame */
while ((op = lk_recv())) {
  if (op == LK_EV_FILE_PROGRESS) show_progress(LK_RSP_PAYLOAD + 4);        /* u32 bytes, u32 total at +8 */
  else if (op == (LK_OP_FILE_FETCH | LK_RSP)) { if (lk_rsp[3]) show(lk_errstr(lk_rsp[3])); else /* on the card */; }
}
```

```asm
        lda #<(url_end-url)     ; the URL, as for lk_fetch_open
        sta lk_len
        ldx #.loword(url)
        stx lk_ptr
        lda #^url
        sta lk_ptr+2
        stz lk_vlen             ; no etag
        ldx #.loword(name)      ; the file's name
        stx lk_arg
        lda #^name
        sta lk_arg+2
        lda #<(name_end-name)
        sta lk_arg+3
        lda #0                  ; flags: LK_FO_RESUME continues an unfinished download
        jsl lk_file_fetch       ; then LK_EV_FILE_PROGRESS events, then LK_OP_FILE_FETCH | LK_RSP
```

The examples' ROMs carry the app_id `53444b4558414d50` (`SDKEXAMP`). The ROM asks for the SDK with `"SD2SNES"` at `$xxB6` and the 16-byte `LKSD` descriptor at `$xxA0` (SPEC section 3; see
`examples/fetch/fetch.s`). `tools/snesrom.py check game.sfc` verifies both.

## Build and test

```sh
examples/fetch/build.sh; examples/hello/build.sh; examples/dlc/build.sh   # ca65/ld65
ASAR=/path/to/asar lib/asar/build.sh                   # asar 1.8+
cd mock && python3 -m unittest tests.test_host tests.test_fetch tests.test_files tests.test_clib tests.test_transports tests.test_sock
python3 -m lkmock usb2snes --url ws://localhost:23074 --app-id 53444b4558414d50 --card /tmp/card
                                                       # an emulator through QUsb2Snes/SNI (LK_EMU builds)
python3 -m lkmock server --port 8790                   # the developer-mode server for a real Link
```

Emulator builds (`-D LK_EMU=1`) keep the mailbox in WRAM `$7F0000`, which the mock serves through usb2snes.

# sd2snes+ Link SDK specification, v1

Status: draft 4. It adds protocol 2: the keyboard (section 8.13), messages between friends (section 8.14) and sockets
(section 8.15).

**Availability.** Protocol 2 is part of version 1.2 of the Link, with version 3.2 of the firmware. Both are in **beta**:
until they are released, only players on the beta channels have it.

| Link | Protocol | What it serves of protocol 2 |
|---|---|---|
| up to 1.1.0 (stable) | 1 | nothing |
| 1.2b1 to 1.2b3 (beta) | 2 | keyboard, messages |
| 1.2b4 and later (beta) | 2 | keyboard, messages, sockets |

A game finds out at run time, by the service bits (`B+$46`, section 11.4), and never by a version number.

This document describes how a SNES game (homebrew or a patched commercial game) talks to the **sd2snes+ Link**, the
network dongle of the sd2snes / FXPAK PRO "sd2snes+" firmware, through the cartridge. It is written so that the game
library in `lib/`, the mock in `mock/`, the cartridge firmware, the Link firmware and the cloud can each be implemented
from it alone.

Conventions: all multi-byte values are **little-endian**. "Byte", "u8", "u16", "u32" are unsigned unless written "i8",
"i16". Offsets are hexadecimal with `$` (65816 style) or `0x` (C style); both mean the same. "Game" = the program
running on the SNES. "Firmware" = the cartridge's MCU firmware. "Host" or "Link" = the dongle's firmware, the only
party that talks to the network. "Cloud" = the project's server (GameDB).

---

## 1. Overview

```
 SNES CPU  ──(reads/writes bank $EF)──►  cartridge PSRAM $EF0000-$EFFFFF  ◄──(USB VGET/VPUT)──  Link  ──► cloud / approved domains
            game library (lib/)           "the mailbox", opened by the firmware                  sdk module
```

1. The game asks for the SDK in its ROM header (section 3).
2. At load, the firmware checks the request, asks the user for consent (section 12.2) and only then opens the 64 KB
   window `$EF:0000-$EF:FFFF` to the game and writes the mailbox header (sections 5 and 6).
3. The firmware tells the game what happened in the **identification block** (IDREG v3, section 4) and tells the Link in
   the network block (NETBLK, section 11.2).
4. The Link polls the mailbox once per video frame while the game runs, executes requests (locally, through the
   cloud, or directly against domains approved for that game) and writes responses back (sections 7 and 8).

No FPGA change is needed: the window is the register `$2BB2` that the Link Play map already has on these cores.

---

## 1A. Fetching content from the internet

The main use of v1: a homebrew asks for a URL that it carries and gets the content, either a few KB of JSON or text
(news, a message of the day, a high-score table) or hundreds of KB to a few MB of DLC (levels, graphics, music). The
project's back end (the Link and the GameDB) does the checks.

```
game: lk_fetch_open("https://cdn.example.com/dlc/level9.bin")          -> mailbox -> Link
Link: is the mailbox open?            (the firmware did it only with the user's consent, 12.2)
      is the SDK on?                  (host state READY, section 10.1; the user's Link setting)
Link -> GameDB  POST /v1/sdk/fetch {app_id, crc, url}
GameDB: game registered and enabled? URL on an approved domain of that game? opens per minute left?
        -> {mode: direct|proxy, ticket, max_bytes}          (or 403 domain / not_registered, 429 rate)
Link: direct: HTTPS to the domain itself (TLS checked, private addresses refused)
      proxy:  the same request through POST /v1/sdk/proxy (the GameDB fetches it)
game: lk_fetch_read(stream, buffer A/B/C, 16 KB) x 3 ... each answer carries offset, length, EOF, its buffer
      the game copies every piece out (lk_bulk_dma: WRAM or VRAM) and asks for the next on the same buffer
Link -> GameDB  POST /v1/sdk/fetch/report {ticket, bytes}   (what was really read, for the registry's figures)
```

**Who fetches the URL, and why** (decided per approved domain, in the registry):

| Case | Fetched by | Why |
|---|---|---|
| Domain approved as `direct` (the default for a domain the developer controls, HTTPS with a public CA) | **the Link**, straight to the domain | no traffic through the project's server; the fastest path for DLC of MB; the Link still applies the allowlist the GameDB returned, resolves the name once, refuses private/loopback/link-local/CGNAT addresses and connects to the address it checked (no DNS rebinding, section 13; re-checked and pinned again after each redirect), and validates TLS with its CA bundle against the URL's name |
| Domain approved as `proxy` | **the GameDB** (`/v1/sdk/proxy`), the Link relays the bytes | for hosts the Link cannot reach safely or reliably (a certificate chain outside the Link's bundle, plain HTTP of an old server, an API that must not see the console's IP), for content the project wants to cache or log, or when the operator turns `direct` off for everyone |
| Anything else | nobody: `E_DOMAIN` | the Link never contacts a host the GameDB did not approve for that app_id |

The GameDB decides on **every open** (`/v1/sdk/fetch`): the Link keeps no list of its own that could go stale, a
domain or a game can be withdrawn at once, and the opens per minute are counted in one place (there is no daily
limit, section 9). The Link caches the answer only for the stream it opened.

**Flow control is the game's**: the Link delivers bytes only into a buffer the game names, only as an answer to
the game's `FETCH_READ`, so a game never receives more than it asked for and never has to keep up with the network.
Between two reads the Link holds the connection (TCP back-pressure on a direct fetch; the proxy's stream likewise).

**Bigger than the mailbox**: a response of any size up to the per-fetch limit is read in pieces of at most 32 KB
through the 48 KB bulk area. Up to 4 reads of a stream may be in flight, each on its own range, answered in order: with
three reads of 16 KB (a triple buffer) the Link always has the next piece to fetch while the game copies the last one
out, so the download runs at the Link's speed (section 6.5) instead of one round trip per piece.

**Destination**: the game's own memory, where the game decides where each piece goes (WRAM, VRAM, or its battery SRAM,
which is autosaved to the card and backed up to the cloud); or, for DLC that should stay, a file in the game's own
folder on the card written by the Link itself (FILE_FETCH, section 8.12), which the game reads back in pieces whenever
it wants, also offline.

**Cache**: the game keeps the `ETag` the open answered (and the content) and next time opens with it as
`If-None-Match`; an unchanged resource answers `304` with no body (flag `NOT_MODIFIED`), so a DLC is not downloaded
again. **Resume**: after a broken connection (a read answers `E_REMOTE`/`E_TIMEOUT`), the game re-opens with
`RESUME` from the offset it already has and the `ETag` as `If-Range`; a server that honours it answers `206` and the
data continues there, one that does not answers `200` from offset 0 (flag `PARTIAL` clear: the game starts over).

**Without the pieces**: no sd2snes+ / old firmware / no consent → the library's `lk_detect` fails and the game
plays offline. No Link / an old Link → host state 0, the open times out on the game's side (the library gives up
after the game's own timeout). No internet → `E_OFFLINE`. SDK not available, or off in the user's settings → host state
`POLICY_OFF` / `USER_OFF`, every fetch `E_DENIED`. Game not registered, domain not approved → `E_DENIED(1)` /
`E_DOMAIN`. Too many opens → `E_RATE`. Every error has a short readable text in the library (`lk_errstr` in C,
`lk_errtext` in ca65 and asar).

The other services of section 8 (time, LED, identity, KV, scores, presence, rooms) are extensions, specified and
served by the mock only. The sd2snes+ Link of this version does not implement them: it answers every one of them
`E_UNSUPPORTED`, also in developer mode, and the GameDB has none of their routes (sections 8.0 and 11.3). What the Link
serves is HELLO, STATUS, the FETCH ops (section 8.8), the FILES ops (section 8.12) and the `HOST_STATE` /
`FILE_PROGRESS` events.

## 2. Requirements on the game

- A SNES game on a core with **Link Play map 1** (the "identity" map): the cores `base`, `dsp`, `st0011`, `st0018`,
  `bootleg`, and on the Mk.II also `basex`, `bsx`, `dspx`. In practice: a LoROM or HiROM game without a coprocessor, or
  with DSP-n / ST-0010 / ST-0011 / ST-0018. The GSU core (map 2) and the cores without a map (SA-1, CX4, S-DD1,
  SPC7110, OBC1, …) are not part of v1.
- The game **must not read its ROM through banks `$E0-$EF`** while the SDK is open: the window replaces all sixteen
  banks (the `$2BB2` bits open `$E0-$EF` as a whole, see section 5.3). What those banks hold otherwise (`address.v`,
  `SRAM_SNES_ADDR`, with the ROM mask a power of two, `memory.c`): in **LoROM** the ROM offsets `$300000-$37FFFF`
  (`$E0-$EF:8000-$FFFF`), in **HiROM** `$200000-$2FFFFF`. So a LoROM game of up to 3 MB and a HiROM game of up to 2 MB
  have no ROM there (for them `$E0-$EF` only mirror ROM they reach in their usual banks). A LoROM or HiROM game of up to
  4 MB finds the same bytes in banks `$60-$6F` (LoROM `$60-$6F:8000-$FFFF`, HiROM `$60-$6F:0000-$FFFF`) and may use the
  SDK only if it reads that part of its ROM there, never through `$E0-$EF`.
- ExHiROM is not part of this version: in ExHiROM, banks `$E0-$EF` hold the ROM offsets `$200000-$2FFFFF`, whose
  lower halves (`$xx:0000-$7FFF`) the game can reach nowhere else, so the window always conflicts with its ROM.
- The game must not be a Satellaview (BS-X) game with a memory pack, nor a Sufami Turbo game (both map their own
  memory into `$E0-$EF`).
- The game should keep the mailbox state (section 6) only in the mailbox itself and in WRAM. Never use the battery SRAM as a
  mailbox: on the sd2snes it is periodically saved to the card and, with the Link, uploaded to the cloud.

---

## 3. Opting in through the ROM header

A game asks for the SDK with **two** marks, both next to its internal header. In the CPU view they are at
`$00:FFxx` for LoROM and HiROM alike; in the ROM file (without a copier header) at `$7Fxx` for LoROM and `$FFxx` for
HiROM (`xx` below):

| Where | Size | Content | Meaning |
|---|---|---|---|
| `$xxB6-$xxBC` | 7 | `"SD2SNES"` (ASCII, no NUL) | the identification-block request (firmware 3.0) |
| `$xxA0-$xxAF` | 16 | the **SDK descriptor** below | the SDK request |

The SDK descriptor (16 bytes, immediately below the extended header):

| Offset | Size | Field |
|---|---|---|
| +0 | 4 | magic `"LKSD"` |
| +4 | 1 | descriptor version = `1` |
| +5 | 1 | request flags: bit 0 = **mailbox** (must be 1); bits 1-7 reserved, 0 |
| +6 | 2 | reserved, 0 |
| +8 | 8 | **app_id**: the identifier the cloud registry gave the game (section 12.1); all zero = not registered (development) |

A descriptor with a wrong magic is ignored (status `NONE`); one with the magic but another version, bit 0 clear or a
reserved bit set is refused (status `DENIED`, section 4). Either way the mailbox stays closed.

**Both marks must be in the ROM file itself.** The firmware reads the `"SD2SNES"` mark from the file's header and the
descriptor from the file when it decides whether to ask the user (section 12.2), before any IPS/BPS patch is applied at the
load: a patch applied by the menu is not seen there. A patch that adds both marks leaves a game with no identification
block (the mark is missing in the file, so `lk_detect` finds no sd2snes+); a patch that adds only the descriptor to a
file that has the mark gives status `NO_ASK` (5), because the user is never asked. A romhack or a translation that
wants the SDK is distributed (or kept on the card) as a ROM with the patch already applied: the sd2snes+ menu makes one
from a patch with **Y** on the patch in the patch list › **Create patched ROM**.

Why there: the `$xxB6` mark is the existing, already-shipped detection; the 16 bytes below the extended header belong
to the game and are free in practically every homebrew layout. One extra 16-byte read at load, no scan.

---

## 4. Detection through the identification block (IDREG v3)

The identification block is 8 bytes at `$2BC0-$2BC7` (banks `$00-$3F` and `$80-$BF`), written by the firmware at every
game load, readable by a game that carries the `"SD2SNES"` mark. Elsewhere (other cartridge, emulator, old firmware)
these addresses are open bus: `$2B` or `$00`, never the magic below.

| Offset | Field | Since |
|---|---|---|
| +0 | `$53` (`'S'`) | v1 |
| +1 | `$AC` (complement of +0) | v1 |
| +2 | version: **3** with this spec (2 = an older firmware, without SDK fields) | v1 |
| +3 | caps: `$01` hook, `$02` MSU-1, `$04` Link seen this boot, `$08` read-only path, **`$10` SDK mailbox open** | v2 / v3 |
| +4 | board: low nibble 0 = Mk.II, 1 = Mk.III, 2 = Mk.III STM32 | v2 |
| +5 | **SDK status** (v3; 0 with v2), see the table below | v3 |
| +6 | **mailbox bank** (v3): `$EF` when the mailbox is open, else 0 | v3 |
| +7 | reserved, 0 | |

SDK status (+5):

| Value | Name | Meaning for the game |
|---|---|---|
| 0 | `NONE` | no SDK descriptor, or a firmware older than v3 |
| 1 | `OPEN` | the mailbox is open at bank +6; caps bit `$10` is set |
| 2 | `DECLINED` | the user answered "Don't allow" at this load |
| 3 | `NO_MAP` | this core cannot open the mailbox (section 2) |
| 4 | `DENIED` | the stored answer for this game is "Don't allow" (`N`), or the descriptor has the magic but asks for something this firmware refuses (section 3) |
| 5 | `NO_ASK` | consent was needed but could not be asked (USB boot, autoboot, a menu that cannot ask): the game runs without network |
| 6 | `BUSY` | the game was loaded in Link Play mode; the SDK is not available in that mode |

Rules for the game (implemented by `lk_detect` in the library):
1. Read `$2BC0`/`$2BC1`; anything but `$53,$AC` = no sd2snes+ (or no mark) → no SDK.
2. Version `< 3` → no SDK (status 0).
3. Status `!= 1` or caps bit `$10` clear → no SDK; the status tells why (show it to the player if useful).
4. Otherwise the mailbox base is `{+6}:0000` (always `$EF` in v1, but read it).

Version rule (as for the rest of the block): fields are added, never moved; a reader gates a field on +2.

---

## 5. How the firmware opens the window

### 5.1 The register

`$2BB2` (BRAM cell `$1B2`) on map-1 cores is a 6-bit latch: bit 0 BRAM write, bit 1 BRAM read, bit 2 `$E0-$EF` write,
bit 3 `$E0-$EF` read, bit 4 `$F0-$FF` write, bit 5 `$F0-$FF` read (`verilog/sd2snes_base/main.v`, the `map_*_unlock`
registers; `address.v`, `IS_PATCH`). With bits 3-2 set, an access to `$E0-$EF:0000-FFFF` goes to PSRAM at the same
24-bit address (`SRAM_SNES_ADDR = SNES_ADDR`) and is writable (`IS_WRITABLE |= IS_PATCH`).

### 5.2 What the firmware writes: `$2BB2 = $0E`

`$0E` = `$E0-$EF` read + write + BRAM read (bit 1, the identification block's own path). **Never bit 0**, never bits
5-4:

- The game can write `$2BB2` only when bit 0 (BRAM write) is set or while the in-game hook runs (`main.v`: the latch
  takes `SNES_DATA` when `snescmd_unlock | feat_cmd_unlock | map_snescmd_wr_unlock`). With bit 0 clear the game cannot
  change the register, so it can never open `$F0-$FF` (configuration, NETBLK, the menu's request queue, the Link
  Play block, other firmware blocks) nor write the BRAM (the hook's code, `MCU_CMD`).
- The FPGA closes nothing by itself; the firmware writes `$2BB2 = 0` at every load of a map-1 core
  (`linkplay_core`), so a previous game's window never leaks into the next one, and then `$0E` for an SDK game.
- `FEAT_CMD_UNLOCK` is never used for the SDK (it would open the BRAM for writing and switch the hook off).

This is the RTL of `sd2snes_base`; the other map-1 cores share the same `main.v`/`address.v` structure (the
firmware's `lp_core_now` lists them).

### 5.3 Consequences

- **Bank `$EF` is free in every map-1 game.** Checked against the firmware's PSRAM map (`memmap.h`, `link_abi.h`):
  `$E0-$EE` hold the game's save RAM (`$E00000`), the file manager's buffers, the ROM-index search tables, `CLOUDIDX`,
  `RALOOK` and the Link Play keep areas, all either the menu's (rebuilt on return) or zeroed at every game load; no
  region, in the menu or in a game, is at `$EF0000-$EFFFFF`. The only user of `$EF` in the whole firmware is the
  Atari 2600 core of the Mk.III (its own write window), which is not an SDK core. The ROM image ends below `$800000`.
- **The game also sees `$E0-$EE`** (the register has no finer granularity). It may read and write them; nothing
  there is trusted by the firmware or the Link while a game runs, and the firmware rebuilds or zeroes what the menu
  needs when the game ends. The library never touches them.
- **Speed.** On the map-1 cores the window is the ROM path itself (`ROM_HIT = IS_ROM | IS_WRITABLE`, same PSRAM
  arbitration and data path as ROM reads and SRAM writes): the 65816 accesses it at the speed of its bank, i.e.
  **FastROM (3.58 MHz) when `MEMSEL` (`$420D` bit 0) is set**, SlowROM (2.68 MHz) otherwise, the same as a FastROM
  game's ROM and a LoROM game's SRAM at `$F0-$FF`. (On the GSU core, map 2, the window is SlowROM only; not in v1.)
- **The in-game hook stays** (menu, savestates, cheats): `$2BB2` bit 1 is read-only and leaves the hook alone.
  Savestates do not include the mailbox (it is not save RAM); after loading a savestate the game must re-open its
  session (section 7.4).

### 5.4 At load (order)

1. `linkplay_core`: map decided, `$2BB2 = 0`.
2. Descriptor valid (section 3), `"SD2SNES"` mark present, core on map 1, not in Link Play mode → consent (section 12.2).
3. Consent given → `$2BB2 |= $0E`; the firmware writes the mailbox header (`$EF0000-$EF00FF`, section 6.1) with the console
   still in reset; the rest of the bank is left as it is (the counters, not the contents, decide what is valid).
4. IDREG v3 published (status, bank). NETBLK game flags 2 published with the `GAME_START` (section 11.2).
5. RetroAchievements: a game with the mailbox open runs with RetroAchievements off (section 12.6).

---

## 6. The mailbox

Base `B` = `{IDREG+6}:0000` = `$EF0000` (65816 address and USB/PSRAM address are the same on map 1). Size 64 KB.

### 6.1 Header (`B+$0000-$00FF`)

| Offset | Size | Field | Writer |
|---|---|---|---|
| `$00` | 4 | magic `"LKMB"` | firmware |
| `$04` | 1 | layout version = 1 | firmware |
| `$05` | 1 | firmware flags: bit 0 = consent stored ("always"); others 0 | firmware |
| `$06` | 1 | `N`, slots per ring (16) | firmware |
| `$07` | 1 | slot size in 256-byte pages (1) | firmware |
| `$08` | 2 | request ring offset from `B` (`$0100`) | firmware |
| `$0A` | 2 | response ring offset from `B` (`$1100`) | firmware |
| `$0C` | 2 | bulk area offset from `B` (`$4000`) | firmware |
| `$0E` | 2 | bulk area size in bytes (`$C000`) | firmware |
| `$10` | 8 | app_id, copied from the descriptor | firmware |
| `$18` | 8 | reserved, 0 | firmware |
| `$20` | 1 | **`req_head`**: requests written, mod 256 | game |
| `$21` | 1 | **`rsp_tail`**: responses consumed, mod 256 | game |
| `$22` | 1 | **`game_epoch`**: session number, 1-255 (0 = no session yet) | game |
| `$23` | 1 | game flags, 0 (reserved) | game |
| `$24` | 28 | reserved, 0 | game |
| `$40` | 1 | **`req_tail`**: requests consumed, mod 256 | host |
| `$41` | 1 | **`rsp_head`**: responses written, mod 256 | host |
| `$42` | 1 | `host_epoch`: the last `game_epoch` the host accepted | host |
| `$43` | 1 | **host state** (section 10.1) | host |
| `$44` | 1 | heartbeat: +1 at least once per second while the host serves | host |
| `$45` | 1 | host flags (section 10.2) | host |
| `$46` | 2 | services available now (section 8.0) | host |
| `$48` | 1 | protocol version: 1 or 2 (sections 8.13 to 8.15); see section 11.4 | host |
| `$49` | 1 | max requests in flight (8) | host |
| `$4A` | 2 | max payload per slot (248) | host |
| `$4C` | 4 | reserved, 0 | host |
| `$50` | 16 | host version text, ASCII, NUL-terminated | host |
| `$60` | 160 | reserved, 0 | none |

The firmware zeroes `$00-$FF` and writes its fields once per load, with the console in reset; it never writes the
mailbox again during the game. A game must treat the header as valid only with the magic and version 1, and must
read the ring/bulk geometry from it (an emulator mock may use another geometry, section 14).

### 6.2 Ownership and atomicity

- **One writer per byte.** Every byte has exactly one writer (table above; ring slots: section 6.3). The other side only
  reads. The host never trusts a value written by the game (it validates every count, offset and length).
- **All counters are single bytes**, read and written with 8-bit accesses: a byte access is atomic on both sides, so
  there are no torn reads. The 65816 must use 8-bit accumulator (`sep #$20`) for counter accesses.
- **Data before counter.** A side writes the slot(s) completely and only then advances its counter. The 65816 bus and
  the MCU's USB server both execute accesses in program order.
- **Ring arithmetic**: counts are mod 256 and `N` divides 256. Pending = `(head - tail) & $FF`. The writer may write
  only while pending `< N`; slot index = `counter mod N`.

### 6.3 Rings and slots

Two rings of `N` = 16 slots of 256 bytes: requests (game → host) at `B+$0100`, responses and events (host → game) at
`B+$1100`. The game writes request slots and reads response slots; the host the opposite. Each slot:

| Offset | Size | Field |
|---|---|---|
| +0 | 1 | op (section 7.1); 0 is never a valid op |
| +1 | 1 | tag: chosen by the game, echoed in the response; 0 = fire-and-forget (section 7.2) |
| +2 | 1 | epoch: the game's `game_epoch` at send; echoed |
| +3 | 1 | status: 0 in a request; the result code in a response (section 10.3) |
| +4 | 2 | payload length, 0..248 |
| +6 | 2 | reserved, 0 |
| +8 | 248 | payload |

`B+$2100-$3FFF` is reserved (future: streaming, events of a later version).

### 6.4 The bulk area

`B+$4000-$FFFF` (48 KB) belongs to the game. Requests that move more than a slot (HTTP bodies, KV values) name a
range of it (`offset` from the start of the bulk area, `length`). The host:
- reads a range given as input (a POST body, a KV value) only while that request is pending;
- writes a range given as output only while that request is pending, never past the length given, and finishes
  writing before it publishes the response;
- refuses a range that is not inside the bulk area with `E_RANGE`.

The game must not touch a range while its request is pending. The library offers no allocator: the game decides.

### 6.5 Throughput and latency

The host reads `B+$20-$27` once per video frame (one 8-byte read; ~0.6 ms of the USB link) and only reads slots when
`req_head` moved. Request → host ≈ 0-17 ms; a local answer (TIME, LED) is back in the next frame; a cloud answer adds
the network round trip (typically 50-300 ms). A look's new slots are read in one transfer per contiguous run, and its
answers go out with `rsp_head` in one gathered write (head last).

**Bulk.** The cartridge takes writes from the Link at ~400 KB/s while a game runs (measured: a 3 MB file in 7.2 s) and a
direct HTTPS download reaches the Link at ~1 MB/s (Wi-Fi + TLS; the Link's 64 KB TCP window keeps receiving while it
writes the cartridge). One read with nothing else in flight costs a round trip: the request waits for the next look,
the network piece, the write into the bulk range (~40 ms for 16 KB), the answer for the next look, and the game's own
copy: ~50 KB/s measured with one read of 16 KB at a time and a byte loop on the game's side. **The fast path**:
- keep **2-4 reads in flight** per stream on different ranges (section 8.8): the Link runs them back to back, so the frame
  waits and the game's copy overlap the transfer of the next piece;
- copy each piece out with **DMA** (`lk_bulk_dma`, 8 master clocks a byte: 16 KB in ~0.37 of a frame; to VRAM with
  `lk_bulk_vram`), not with a CPU loop (a byte loop in SlowROM is ~16 frames per 16 KB);
- ask for the next piece on the range as soon as it is copied.

Ceiling on the hardware: the cartridge's write rate (~400 KB/s) plus the Link's per-piece work (network read, ~3 ms of
commands), ~300-340 KB/s for a direct fetch; a proxy fetch is bounded by the GameDB's bandwidth too. The game's own
ceiling with the example (DMA + a 16-bit word checksum, SlowROM) is ~520 KB/s. FILE_READ (section 8.12) adds the card's read
(a GET from the SD card) to each piece.

---

## 7. Protocol

### 7.1 Ops

Requests use ops `$01-$3F`. A response uses the request's op with bit 7 set (`op | $80`, so `$81-$BF`). Events
(unsolicited, host → game) use `$C0-$FF`. The full table is in section 8; constants are in `lib/ca65/sd2link.inc` (the asar and C ones are
generated from it by `tools/gen_defs.py`).

### 7.2 Tags and responses

- Every request with tag ≠ 0 gets exactly one response with the same tag, op `| $80` and epoch, unless the session
  is abandoned (new epoch) first.
- Tag 0 = **fire-and-forget**: the host answers only when the request fails (status ≠ 0). Used for `PEER_SEND`,
  `LED`, `PRESENCE` in a game loop.
- Responses may come **out of order** (a TIME is answered before an HTTP request sent earlier). Match by tag.
- The host keeps at most "max in flight" (`B+$49`) requests with a pending cloud operation; more are answered
  `E_BUSY` at once. Local requests are never queued behind cloud ones.

### 7.3 Request processing by the host

1. Read `req_head`; copy the slots from `req_tail` to `req_head` and publish `req_tail` (the slots are free once the
   host copied them; a host may copy them all, in one transfer per contiguous run, and publish `req_tail` once).
2. Drop a request silently if its epoch is not the current `game_epoch`; otherwise validate it (op known,
   length ≤ 248, ranges).
3. Execute.
4. When the response ring has room, write the response slot and then `rsp_head`. Responses wait in the host while
   the ring is full; `PEER_DATA` events are dropped instead (and counted, section 8.9).

### 7.4 Sessions and epochs

- A session starts when the game writes a new `game_epoch` (1-255, never 0) and sends `HELLO`. The library's
  `lk_open` does: read `rsp_head`, write `rsp_tail = rsp_head` (drop old responses), `game_epoch += 1` (skipping 0),
  send `HELLO`. **It never moves `req_head` backwards** (the host owns `req_tail`; moving the head back would race
  with it): requests still in the ring with an older epoch are consumed by the host and dropped without an answer,
  and the library ignores any response whose epoch is not the current one.
- When the host sees `game_epoch` change it ends the previous session's state (leaves a room, cancels pending cloud
  requests without sending their responses), sets `host_epoch = game_epoch`, and answers `HELLO`.
- Re-open after a console reset, a savestate load, or whenever the heartbeat stopped and came back.

### 7.5 Liveness

The host increments the heartbeat (`B+$44`) at least once per second while it serves the mailbox. The game considers
the host **absent** while the state is 0, and **stale** when the heartbeat did not move for 3 s (`lk_poll` counts
frames). A stale host may come back (Wi-Fi drop, Link reboot): re-open the session then.

### 7.6 A host that restarts during a game

The Link may restart while a game runs (a crash, an update, a power glitch of the dongle). Its first look then finds the
host bytes that the Link before it published. A host that attaches to a mailbox whose `req_tail`, `rsp_head` or
`host_epoch` (`B+$40-$42`) is not zero goes on from them and moves the heartbeat on from `B+$44`:
- `req_tail` = the requests already taken (they are never run again);
- `rsp_head` = the answers already written (when it is more than `N` ahead of `rsp_tail`, it is not a ring and the
  host takes `rsp_tail`);
- `host_epoch` = the session it serves (no new session unless `game_epoch` differs).

The firmware zeroes `$00-$FF` at every load, so a game that just loaded starts from zero as before. What the old host
had in flight is lost: those requests get no answer and their streams are gone (a later read of one is `E_NOTFOUND`);
the game notices with its own timeout (or the heartbeat that stopped, section 7.5) and opens again (a download
continues with `RESUME`, section 1A).

---

## 8. Services v1

### 8.0 Service bits (`B+$46`) and registration

| Bit | Service | Ops | Needs registration (section 12.1) | Needs internet | In the sd2snes+ Link of this version |
|---|---|---|---|---|---|
| 0 | core | HELLO, STATUS, TIME | no | no (TIME: the Link's clock) | HELLO and STATUS; TIME: no (`E_UNSUPPORTED`) |
| 1 | led | LED | no | no | no (`E_UNSUPPORTED`; the bit is never set) |
| 2 | identity | IDENTITY | yes | yes | no (`E_UNSUPPORTED`) |
| 3 | kv | KV_GET, KV_PUT, KV_DEL | yes | yes | no (`E_UNSUPPORTED`) |
| 4 | score | SCORE_POST, SCORE_TOP, SCORE_ME | yes | yes | no (`E_UNSUPPORTED`) |
| 5 | http | FETCH_OPEN, FETCH_READ, FETCH_CLOSE (section 8.8, the main service); FILE_* (section 8.12) | yes (+ approved domains) | yes (FILE_LIST/READ/DELETE/SPACE: no, section 8.12) | **yes** |
| 6 | presence | PRESENCE | yes | yes | no (`E_UNSUPPORTED`) |
| 7 | rooms | ROOM_CREATE, ROOM_JOIN, ROOM_LEAVE, PEER_SEND | yes | yes | no (`E_UNSUPPORTED`) |
| 8 | keyb | KEYB (section 8.13) | no | no | yes, from protocol 2 |
| 9 | msg | MSG_SEND, MSG_FRIENDS, MSG_OPEN (section 8.14) | yes (+ messages allowed, + a paired account) | yes | yes, from protocol 2 |
| 10 | socket | SOCK_OPEN, SOCK_SEND, SOCK_RECV, SOCK_CLOSE (section 8.15) | yes (+ sockets allowed, + approved domains) | yes | yes, from Link 1.2b4 (protocol 2) |

**Extensions.** TIME (section 8.3), LED (8.4), IDENTITY (8.5), KV (8.6), scores (8.7), PRESENCE (8.9) and rooms
(8.10) are specified for a later version and served only by the mock (`mock/`) when it plays the Link through a
usb2snes server. The sd2snes+ Link of this version answers each of them `E_UNSUPPORTED` (`E_DENIED` while the SDK is
not available, `POLICY_OFF` / `USER_OFF`, which is checked first), also in developer mode (its server is never asked),
and the GameDB has none of their routes (section 11.3). A game that uses one must treat `E_UNSUPPORTED` as "not
available" (`examples/hello` uses TIME and KV: it runs against the mock only).

A request for a service whose bit is clear is answered `E_DENIED` (reason in the payload, section 10.3) or `E_OFFLINE`.
An unregistered game (app_id 0, or unknown/disabled in the registry) gets only `core`, except in developer mode
(section 12.5); its own folder on the card (FILE_LIST/READ/DELETE/SPACE) still works (section 8.12).

### 8.1 `$01 HELLO` (core)
Request: `+0 u8 lib_major (1)`, `+1 u8 lib_minor`, `+2 u16 lib_flags (0)`.
Response: `+0 u8 protocol (what both sides speak, section 11.4)`, `+1 u8 host state`, `+2 u8 host flags`, `+3 u8 max in flight`, `+4 u16 services`,
`+6 u16 max payload`, `+8 char[16] host version` (NUL-terminated). Always answered, whatever the state.

### 8.2 `$02 STATUS` (core)
Response: `+0 u8 state`, `+1 u8 host flags`, `+2 i8 Wi-Fi RSSI (dBm, 0 = unknown)`, `+3 u8 reserved`,
`+4 u16 services`. Always answered.

### 8.3 `$03 TIME` (core, extension)
Response: `+0 u32 Unix time UTC`, `+4 i16 UTC offset in minutes (the Link's time zone, DST included)`,
`+6 u16 year`, `+8 u8 month 1-12`, `+9 u8 day 1-31`, `+10 u8 hour`, `+11 u8 minute`, `+12 u8 second`,
`+13 u8 weekday 0 = Sunday`, `+14 u8 flags: bit 0 = synchronized (NTP), bit 1 = DST in effect`. The broken-down
fields are local time, so a game needs no calendar code. `E_OFFLINE` when the clock was never set.

### 8.4 `$04 LED` (led, extension)
Request: `+0 u8 mode` (0 = back to normal, 1 = solid, 2 = blink, 3 = pulse), `+1 u8 r`, `+2 u8 g`, `+3 u8 b`,
`+4 u16 duration in ms` (0 = until mode 0 or the end of the session; at most 10 000; longer is clamped). The Link
returns to its own LED meaning at the end of the session. `E_DENIED` (reason 3, user setting) when the user switched
the LED off. Rate: 10 per second.

### 8.5 `$05 IDENTITY` (identity, extension)
Response: `+0 u8[8] player_id`, `+8 u8 flags` (bit 0 = a paired account, bit 1 = nickname shared), `+9 u8 nick
length (0-32)`, `+10 nick` (UTF-8). `player_id` is **pseudonymous and per game**: `HMAC-SHA256(server secret,
account id ‖ app_id)` truncated to 8 bytes (a Link not paired to an account: the device id instead, flag bit 0 clear).
Two games never see the same id for the same player; the id never reveals the account. The nickname is sent only
when the player allowed it for this game (section 12.4); otherwise length 0.

### 8.6 KV (kv, extension)

A per-game key/value store in the cloud. Scopes: `0` = this player's (read/write), `1` = the game's own (read-only from the console; written by the developer
in the registry). Keys: 1-32 bytes of `[A-Za-z0-9._-]`. Values: 0-4096 bytes. Every write bumps a `u32` version
(starting at 1).

- `$10 KV_GET` request: `+0 u8 scope`, `+1 u8 key length`, `+2 u16 bulk offset`, `+4 u16 bulk max (0 = inline)`,
  `+6 key`. Response: `+0 u16 value length`, `+2 u32 version`, `+6 u8 where (0 inline, 1 bulk)`, `+7 0`,
  `+8 value` when inline (at most 240 bytes: a longer value with bulk max 0 is `E_TOOBIG`, with the length and
  version filled so the game can ask again with a buffer). `E_NOTFOUND` for a missing key.
- `$11 KV_PUT` request: `+0 u8 scope (0)`, `+1 u8 key length`, `+2 u16 bulk offset ($FFFF = inline)`,
  `+4 u16 value length`, `+6 u32 if-version (0 = unconditional; otherwise the write happens only if the stored
  version is this one, else `E_CONFLICT`)`, `+10 key`, then the value when inline (at most 238 - key length bytes).
  Response: `+0 u32 new version`.
- `$12 KV_DEL` request: `+0 u8 scope (0)`, `+1 u8 key length`, `+2 key`. Response: empty. Idempotent.

Quotas (defaults, the registry may change them per game): 64 keys and 64 KB per player per game; 120 writes per hour
per player per game.

### 8.7 Scores (score, extension)

Leaderboards: up to 16 boards per game (0-15), each declared in the registry with its order (higher-is-better or
lower-is-better). A player has one entry per board: their best.

- `$18 SCORE_POST`: `+0 u8 board`, `+1 u8 extra length (0-32)`, `+2 u32 score`, `+6 extra` (opaque bytes kept with
  the entry, e.g. a level or a replay id). Response: `+0 u32 rank (1-based)`, `+4 u32 best score`, `+8 u8 improved
  (1 = this post became the best)`. Rate: one post per board per 10 s per console.
- `$19 SCORE_TOP`: `+0 u8 board`, `+1 u8 count (1-10)`, `+2 u16 first rank - 1` (0 = from the top). Response:
  `+0 u8 n`, then `n` entries of 24 bytes: `u32 rank`, `u32 score`, `char[16] name` (ASCII, NUL-padded: the nickname
  of a player who shares it with this game, else `"Player-XXXX"` from their player_id).
- `$1A SCORE_ME`: `+0 u8 board`. Response: `+0 u32 rank (0 = no entry)`, `+4 u32 score`.

### 8.8 FETCH (http)

Content from a URL, read in pieces; the main service (section 1A). A **stream** is one HTTP exchange: opened, read in
pieces, closed. At most 2 streams open per session.

`$20 FETCH_OPEN` request:

| Offset | Size | Field |
|---|---|---|
| +0 | 1 | method: 0 GET, 1 POST |
| +1 | 1 | flags: bit 0 `RESUME` (send `Range: bytes=<start>-`, and `If-Range: <etag>` when an etag is given), bit 1 `COND` (send `If-None-Match: <etag>`); not both |
| +2 | 4 | start offset for `RESUME` (else 0) |
| +6 | 2 | POST body: bulk offset |
| +8 | 2 | POST body: length (0-4096) |
| +10 | 1 | POST content type: 0 octet-stream, 1 json, 2 text/plain, 3 form |
| +11 | 1 | etag length (0-64) |
| +12 | 1 | url length (1-235) |
| +13 | n | the etag, then the url |

Response (status 0): the stream is open and its first bytes are waiting.

| Offset | Size | Field |
|---|---|---|
| +0 | 1 | stream id (1-255; 0 with `NOT_MODIFIED`: nothing to read) |
| +1 | 1 | flags: bit 0 `NOT_MODIFIED` (304, no body), bit 1 `PROXY` (the GameDB fetched it), bit 2 `RANGES` (the server accepts ranges), bit 3 `PARTIAL` (206: the data starts at the asked offset), bit 4 `NO_LENGTH` (the total is not known) |
| +2 | 2 | HTTP status (200, 206, 304, 404...) |
| +4 | 4 | total length of the resource (bytes; 0 with `NO_LENGTH`) |
| +8 | 4 | offset of the first byte `FETCH_READ` delivers (0, or the resume offset with `PARTIAL`) |
| +12 | 1 | etag length (0-64), then the etag |
| | 1 | content type length (0-32), then the content type (ASCII, e.g. `application/json`) |

An HTTP error status is **not** an error of the request: status 0 with `HTTP status` 404/500 and the error body
readable like any other. Errors of the open: `E_DOMAIN` (URL not approved for this game: scheme other than https,
another host, a port, user info, non-ASCII), `E_DENIED` (+reason), `E_RATE`, `E_OFFLINE`, `E_BUSY`
(2 streams open already), `E_TOOBIG` (the announced length is above the game's per-fetch limit), `E_REMOTE`
(+`u16` detail: 1 DNS, 2 connect, 3 TLS, 4 refused private address, 5 bad redirect), `E_TIMEOUT` (10 s to the
headers).

`$21 FETCH_READ` request: `+0 u8 stream`, `+1 u8 0`, `+2 u16 bulk offset`, `+4 u16 max bytes (1-32768)`.
Response: `+0 u32 offset of these bytes in the resource`, `+4 u16 bytes written to the bulk range`,
`+6 u8 flags (bit 0 EOF: nothing after these)`, `+7 0`, `+8 u32 bytes delivered so far in this stream`, `+12 u16 the
bulk offset this read named` (so the game copies the piece out without bookkeeping). A read may deliver fewer bytes
than asked (what arrived); 0 bytes without EOF means "nothing yet, ask again".

**Reads in flight.** Up to **4 reads of one stream** may be pending at once (`LK_FETCH_DEPTH`), each on its own bulk
range (ranges must not overlap: the host writes each one only while its read is pending, section 6.4); they are served and
answered **in the order sent**, each with the stream's next bytes. A fifth is `E_BUSY` at once. With the cartridge's
48 KB, three reads of 16 KB are a triple buffer (two of 24 KB a double one); all requests of a session in flight count
against "max in flight" (`B+$49`, 8).

**The end of a stream.** At EOF, or at an error of a read, the host closes the connection and reports the bytes; the
stream then stays **ended**: every read of it that was pending behind that one, or sent later, answers the same way
(EOF: status 0, 0 bytes, EOF set, the offset at the end; an error: the same status and detail) until the game closes it
(`FETCH_CLOSE`), the session ends, 30 s pass, or a new open needs its place (an ended stream does not count against the
2 open streams). Stream ids are not reused at once (they go 1, 2, 3 … 255, 1 …), so a read of a stream whose place was
taken is `E_NOTFOUND`, never the new stream's bytes. Errors: `E_NOTFOUND` (no such stream), `E_RANGE` (bulk range, max
0 or over 32768), `E_BUSY` (5 reads in flight), `E_REMOTE`/`E_TIMEOUT` (the connection broke or 30 s without data;
resume with `RESUME`), `E_QUOTA` (the byte budget of this download ran out: 8 MB or the registry's `fetch_bytes`, for a
resource whose length was not announced).

`$22 FETCH_CLOSE` request: `+0 u8 stream`. Response: empty (also for a stream that is already closed). Streams
idle for 30 s and every stream of an ended session are closed by the host.

Headers the Link sends: `User-Agent: sd2snes-link-sdk/1`, `X-SD2SNES-App: <app_id hex>`, `Accept-Encoding:
identity`, the conditional/range headers above, `Content-Type` for a POST; no cookies, nothing about the user.
Redirects (at most 3) are followed only to approved domains. A direct fetch does not follow a redirect to a domain
marked `proxy` (`E_REMOTE`, detail 5): the Link does not switch a running request to the proxy, so the game should
use the final URL.

### 8.9 `$28 PRESENCE` (presence, extension)
`+0 u8 length (0-64)`, `+1 text` (ASCII). Sets the "now playing" detail shown on the player's Discord presence,
only if the player turned presence on for their Link (existing opt-in); length 0 clears it. Otherwise `E_DENIED`
(reason 3). Rate: one per 15 s (more frequent updates replace the pending one).

### 8.10 Rooms (rooms, extension)

Two consoles exchanging data. The service reuses the Link Play rooms and transport (signaling by the cloud, UDP straight between the Links, the relay when the
NATs cannot be punched), with room kind `"sdk"`. Both consoles must run a game with the same app_id (any build).

- `$30 ROOM_CREATE`: no payload. Response: empty (accepted); then `ROOM_STATE` events.
- `$31 ROOM_JOIN`: `+0 char[6] room code` (upper-case letters and digits). Response: empty; then events.
- `$32 ROOM_LEAVE`: no payload. Response: empty.
- `$33 PEER_SEND`: `+0 u8 channel`, `+1 data` (1-200 bytes). Usually tag 0. **Unreliable datagrams**: may be lost,
  never duplicated, order kept per channel by the host (late ones dropped). Rate: 60 datagrams and 12 KB per second.
- Event `$C1 ROOM_STATE`: `+0 u8 state` (1 waiting: the code is valid; 2 matched: connecting; 3 connected;
  4 closed), `+1 u8 seat (0 creator, 1 joiner)`, `+2 u8 reason (when closed: 0 left, 1 peer left, 2 expired,
  3 failed to connect, 4 not available, 5 kind not allowed)`, `+3 char[6] code`, `+9 u8[8] peer player_id`.
- Event `$C2 PEER_DATA`: `+0 u8 channel`, `+1 data`. Dropped (not queued) when the response ring is full; the host
  then sends, as soon as there is room, one event `$C3 PEER_DROPS`: `+0 u16 datagrams dropped since the last one`.

One room per Link at a time; a Link Play or Game Boy link-cable room is a different session (`E_BUSY`).

### 8.11 `$C0 HOST_STATE` event
Sent when the state, the flags or the services change: `+0 u8 state`, `+1 u8 host flags`, `+2 u16 services`.

### 8.12 FILES (http)

Every game has one folder, **`/sd2snes/sdk/<app_id in 16 lowercase hex>/`**, and sees nothing else of the card. A
**name** is 1-32 characters of `[A-Za-z0-9._-]`, not starting with `.` and not ending in `.part` (the Link's name for a
download in progress); no path, no `..`; names compare without case (FAT), and a file keeps the case it was created
with. Anything else is `E_BADREQ`. There is no size cap but the card's free space and the game's sanity limit in the
registry (`file_bytes`, default 256 MB per file). The user sees and deletes the files in the menu's browser (the
folder is an ordinary folder: Y > Delete), in the Web Manager, and in the Link's page (section 12.3: "Games online", per game:
its files, their size, "Delete files").

`$24 FILE_FETCH`: a URL straight into a file. Request: `+0 u8 0` (GET), `+1 u8 flags` (bit 0 `RESUME`: continue the
file's unfinished download, `<name>.part`, from its size with `Range` and `If-Range: <etag>`, or from 0
without a `.part`; bit 1 `COND`: `If-None-Match: <etag>`; not both), `+2 u8 name length`, `+3 u8 etag length (0-64)`, `+4 u8
url length`, `+5` name, etag, url (5 + the three lengths ≤ 248). The URL is checked as a FETCH_OPEN's (section 8.8) and counts
in the same 20 opens a minute. While it runs the host sends events `$C4 FILE_PROGRESS` (`+0 u8 the request's tag`,
`+1` 3 bytes 0, `+4 u32 bytes in the file`, `+8 u32 total or 0`) at most every 64 KB (one still waiting in the Link for
room in the ring is replaced by a newer one), and finally the response: `+0 u16 HTTP status`, `+2 u32 the file's size`, `+6 u8 flags`
(`NOT_MODIFIED`, `PROXY`, `PARTIAL` as in section 8.8), `+7 u8 etag length`, `+8 etag`. Only a 200 or 206 writes the card: with
304 or an HTTP error the file is left as it was and the size is the one it has (0 when there is none). A file is
written under `<name>.part` and renamed when complete (replacing the old one); an error leaves the `.part` (resume it
with `RESUME`), and so does the end of the session, which cancels the download without an answer. Errors: as an open's
(section 8.8), `E_BUSY` (one FILE_FETCH at a time per game), `E_TOOBIG` (the announced length is above the registry's
`file_bytes` or the card's free space; without an announced length, when the file passes `file_bytes`: its `.part` is
deleted), `E_REMOTE`/`E_TIMEOUT` during the download.

`$25 FILE_LIST`: `+0 u16 index of the first entry`. Response: `+0 u8 n`, `+1 u16 total files`, then `n` entries
`{u8 name length, name, u32 size}` as many as fit, in name order without case (the next page starts at the index + n).
Unfinished downloads (`.part`) are not listed.

`$26 FILE_READ`: `+0 u8 name length`, `+1 u32 offset`, `+5 u16 bulk offset`, `+7 u16 max (1-32768)`, `+9 name`.
Response: `+0 u32 offset`, `+4 u16 bytes written to the bulk range`, `+6 u8 flags (bit 0 EOF)`, `+7 0`, `+8 u32 file
size`, `+12 u16 the bulk offset it named`. An offset at or past the end answers 0 bytes with EOF. Several reads may be
pending on different ranges (each names its offset in the file), answered in order: the fast path of section 6.5 works the
same way. Errors: `E_NOTFOUND`, `E_RANGE` (bulk range, or max 0 or over 32768).

`$27 FILE_DELETE`: `+0 u8 name length`, `+1 name`. Response empty; also deletes an unfinished download of that name;
`E_NOTFOUND` when there was neither, `E_BUSY` while a FILE_FETCH writes that name.

`$29 FILE_SPACE`: response: `+0 u32 free space of the card in KB (0xFFFFFFFF = not known now)`, `+4 u32 bytes in
this game's folder (unfinished downloads included)`, `+8 u16 files (as FILE_LIST counts them)`.

**Offline.** FILE_LIST, FILE_READ, FILE_DELETE and FILE_SPACE use only the card: the Link serves them with the
mailbox open, registered or not, also while it has no internet (`ONLINE` clear, so the `http` bit of `B+$46` is
clear), so a game plays the DLC it downloaded before. FILE_FETCH needs the internet (`E_OFFLINE`).

**Writing the card while a game runs.** The cart firmware serves file commands in a game (the
Satellaview, the save backup and the RetroAchievements hash already do), but each command holds the cart's USB, and
without the offset extension below, a file GET always starts at byte 0 and a PUT always rewrites the whole file: a download straight
to the card would hold the USB for the whole download, the mailbox would go silent (no progress, no other answer),
and an MSU-1 track would pause for all of it. So:
- Firmware with `NB_CAP3_FILEOFF` (this SDK's firmware): a file GET and PUT take an offset (flag `0x20` in
  command byte 6, the offset big-endian in command bytes 248..251, the name at 256; a PUT at an offset writes there
  without truncating, at the file's size it appends; an offset past the end is an error). With `NB_CAP3_FILELEN` a GET
  with the flag also takes a non-zero size in bytes 252..255 as a maximum: the cart sends the smaller of it and the rest
  of the file, so a FILE_READ of 16 KB from a big file crosses the USB as 16 KB (without the bit the cart sends the
  whole rest and the Link drains it; the answer's size says which). The Link writes in pieces of 64 KB, serving the
  mailbox between pieces: the game keeps running, gets `FILE_PROGRESS`, and an MSU-1 track pauses ~0.2 s per piece.
- Older firmware: FILE_FETCH is refused (`E_UNSUPPORTED`); FILE_READ of a file larger than 64 KB too.
- The Link refuses FILES during a Link Play session (the SDK is closed in that mode anyway) and while the user's
  card transfers run. A game's folder is never a save, so nothing the game has open can be overwritten.
- Recommended for the game: download in a "downloading" screen with the progress, and keep audio on SPC, not MSU-1.

### 8.13 Keyboard (keyb, protocol 2)

A Bluetooth keyboard paired with the Link. No registration and no internet.

- `$38 KEYB` request: `+0 u8 action (0 close, 1 open, 2 look)`, `+1 u8 flags (bit 0: the repeats too)`. Response:
  `+0 u8 state (bit 0 paired, bit 1 switched on by the user, bit 2 connected, bit 3 open for this session)`, `+1 u8
  layout (0 US, 1 ABNT2, 2 US International)`, `+2 u8 modifiers held (the HID byte)`, `+3 u8 locks (bit 0 Caps, bit 1
  Num)`. Open starts the events, until close or the end of the session.
- Event `$C5 KEY`: `+0 u8 n (1-41)`, `+1 u8 0`, then `n` entries of 6 bytes, in order: `u8 HID usage of page 7 (0 = a
  character alone)`, `u8 flags (bit 0 down, bit 1 repeat)`, `u8 modifiers after it`, `u8 0`, `u16 character in the
  user's layout (Unicode; $08, $09, $0D, $1B, $7F for Backspace, Tab, Enter, Esc, Delete; 0 = none, and with every
  release)`.
- Event `$C6 KEYB_STATE`: the response of KEYB again, when it changes with the keyboard open.

### 8.14 Messages between friends (msg, protocol 2)

Short texts between accounts that are friends already. Needs a game whose registry entry allows messages, a paired account
and internet. The cloud refuses anyone else and never says why.

- `$39 MSG_SEND` request: `+0 u32 friend id`, `+4 text` (UTF-8, no NUL, 1-48 characters). Response: `+0 u32 message id`.
  Errors: `E_DENIED(7)` (not a friend), `E_RATE`, `E_QUOTA` (too many wait for that friend), `E_BADREQ`.
- `$3A MSG_FRIENDS` request: `+0 u8 page`. Response: `+0 u16 entries of the whole list (8 a page)`, `+2 u8 page`,
  `+3 u8 n`, then `n` entries of 30 bytes: `u32 id`, `u8 presence (0 offline, 1 online, 2 busy, 3 playing, 4 in a
  match)`, `char[25] nickname (NUL-terminated)`. A page may hold fewer than 8 (requests not answered yet are left out).
- `$3B MSG_OPEN` request: `+0 u8 (1 = the messages that arrive go to this game, 0 = no more)`. Response: empty.
- Event `$C7 MSG`: `+0 u32 message id`, `+4 u32 sender id`, `+8 char[25] nickname (NUL-terminated)`, `+33 text`
  (UTF-8, NUL-terminated). A message is delivered once.

### 8.15 Sockets (socket, protocol 2)

> In beta: from Link 1.2b4. Links 1.2b1 to 1.2b3 answer protocol 2 without sockets: they leave service bit 10 clear and
> answer these ops `E_UNSUPPORTED`. Decide by the bit, never by the protocol number.

One persistent connection to a server of the game: a **WebSocket** (RFC 6455) over TLS that the Link opens and keeps,
and whose messages it carries both ways. It is for a game whose server pushes data many times a second (an online world, a
lobby, a live event), which FETCH cannot do (20 opens a minute, one direction per open).

The Link does not understand the messages. The game's flow control is the one of FETCH: **the Link writes a message only
into a buffer the game named**, as the answer to a receive, so nothing the game did not ask for ever lands in the mailbox.

#### `$34 SOCK_OPEN`

| Offset | Size | Field |
|---|---|---|
| +0 | 1 | flags: bit 0 `LATEST` (see "The queue"); the others 0 |
| +1 | 1 | reserved, 0 |
| +2 | 1 | url length (1-235) |
| +3 | n | the url: `wss://host/path?query` |

Response, once the server accepted the connection (at most 10 s): `+0 u8 socket id (1-255)`, `+1 u8 0`, `+2 u16 longest
message either way (4096)`.

- One socket per session: a second open while one is open or opening is `E_BUSY`. A socket that ended does not count.
  Ids go 1, 2, 3 ... 255, 1 ..., so a late request never reaches another socket.
- The URL follows the rules of a FETCH (section 8.8: approved domain, port 443, no user info, a name and never an IP
  address) with `wss` in the place of `https`. A domain approved as `proxy` is `E_DOMAIN`: a socket is always direct.
  Redirects are not followed.
- The upgrade carries `Host`, `User-Agent: sd2snes-link-sdk/1`, `X-SD2SNES-App: <app_id hex>` and the WebSocket's own
  headers: no `Origin`, no cookies, no token, nothing about the user, no extension (no compression) and no subprotocol.
  The game identifies its player to its own server inside the messages.
- Errors: as an open's (section 8.8), and `E_REMOTE` with `+0 u16 detail 6`, `+2 u16 HTTP status` when the server
  answered anything but `101`.
- It counts in the 20 opens a minute of section 9.

#### `$35 SOCK_SEND`

| Offset | Size | Field |
|---|---|---|
| +0 | 1 | socket id |
| +1 | 1 | flags: bit 0 `TEXT` (a text message; clear = binary), bit 1 `BULK`; the others 0 |
| +2 | n | without `BULK`: the message, 1-246 bytes |
| +2 | 2 | with `BULK`: its bulk offset, |
| +4 | 2 | ... and its length (1-4096) |

One request is one message. Response: empty, when the Link took the message (not when the server got it). In a game loop
send with tag 0 (section 7.2): only a failure is answered. With `BULK` use a tag: the range is the host's until the answer.

Messages leave in the order sent, or not at all: `E_BUSY` when the connection still holds earlier ones (that message is
gone; send the newer state at the next frame), `E_RATE` above 60 messages or 16 KB a second, `E_NOTFOUND` when there is no such
socket or it ended, `E_RANGE`, `E_BADREQ`.

#### `$36 SOCK_RECV`

Request: `+0 u8 socket id`, `+1 u8 0`, `+2 u16 bulk offset`, `+4 u16 max bytes (1-4096)`. The tag must not be 0 (`E_BADREQ`).
The request **stays pending until a message arrives**, with no timeout, and takes exactly one message. Response:

| Offset | Size | Field |
|---|---|---|
| +0 | 1 | socket id |
| +1 | 1 | flags: bit 0 `TEXT`, bit 1 `CUT` (longer than max: the rest was dropped), bit 7 `CLOSED` (no message: the socket ended) |
| +2 | 2 | bytes written to the bulk range (0 is a valid empty message) |
| +4 | 2 | the message's whole length |
| +6 | 2 | the bulk offset this receive named |
| +8 | 2 | messages replaced or dropped since the last answer (only with `LATEST`), at most 65535 |
| +10 | 2 | with `CLOSED`: the WebSocket close code: 1000 with why 0; the server's own with why 1 (1005 when it gave none); 1006 with why 2; 1002 or 1009 (too long) with why 3; 1001 with why 4 |
| +12 | 1 | with `CLOSED`: why: 0 the game closed it, 1 the server closed, 2 the connection was lost, 3 the server broke the protocol or sent a message over 4096 bytes, 4 withdrawn (section 12.1, the SDK's state left `READY`) |

- Up to **4 receives** may be pending, each on its own range, answered in the order sent. They count against "max in
  flight" (`B+$49`). A fifth is `E_BUSY`. Two are enough for most games: one being filled, one being read.
- The message goes to the cartridge before its response slot and `rsp_head`, so a message announced is always whole.
- Errors: `E_NOTFOUND`, `E_RANGE` (also max 0 or over 4096), `E_BUSY`, `E_BADREQ`.

#### The queue

Messages that arrive with no receive pending wait in the Link: at most 8 messages. What happens then is the game's choice at
the open:

- **Without `LATEST`** nothing is lost: with the queue full the Link stops reading the connection (TCP back-pressure)
  until the game receives. For chat, turns, transactions.
- **With `LATEST`** a new message replaces the waiting one that has the same kind (text or binary) and the **same first
  byte**, and goes to the end of the queue; with the queue full of different ones the oldest is dropped. For a server that
  sends whole snapshots: a game that lost a few frames gets the newest state of each type at once, never a backlog of old ones. A
  protocol that uses it puts the type in the first byte, and repeats what must not be lost until the game confirms it.

#### The end of a socket

`$37 SOCK_CLOSE` request: `+0 u8 socket id`. Response: empty, also for a socket that ended already. The Link sends the
close frame (code 1000); receives still pending are answered with `CLOSED` first (code 1000, why 0).

When the other side ends it, the messages already waiting are delivered first; then every receive, pending or new, answers
`CLOSED` until the game closes it, opens another or the session ends. There is no event for it: a game that keeps a
receive pending always knows. The Link closes the socket at the end of the session (section 7.4), when the game ends, and
when the host state leaves `READY`.

**The Link never reconnects by itself**: the server's session is the game's business. The game opens again, waiting 2 s at
first and doubling to 30 s.

**Keeping it alive.** The Link answers the server's pings, and pings after 30 s without a byte from it; 30 s more without
any and the connection is lost. A paused console (the in-game menu, a savestate being written) sends nothing: the
Link holds the socket, but a server that expects the game to speak must bear the silence or treat it as an absence. After a
loaded savestate the game opens a new session (section 5.3), which closes the old socket.

#### A game loop

```
start:       lk_open, then with the socket bit set in B+$46: SOCK_OPEN(LATEST, "wss://play.example.com/ws")
opened:      SOCK_RECV(id, bulk $0000, 1024)   SOCK_RECV(id, bulk $0400, 1024)
every frame: lk_poll; for each answer of SOCK_RECV:
                 CLOSED -> the "connection lost" screen, wait, SOCK_OPEN again
                 else   -> DMA the message from its bulk offset to WRAM, then SOCK_RECV on the same offset
             when the player's state changed, or twice a second: SOCK_SEND(tag 0, id, the state)
```

Request to server is 0-17 ms (the next look, section 6.5) plus the network. A message that finds a receive pending is
written at the next look.

---

## 9. Limits (v1 defaults)

| What | Limit |
|---|---|
| Slots per ring / slot payload | 16 / 248 bytes |
| Requests in flight with a cloud operation | 8 |
| Bulk area | 48 KB |
| KV key / value (extension, section 8.0) | 32 B / 4096 B; 64 keys, 64 KB per player per game; 120 writes/h |
| Score boards / extra / top entries (extension) | 16 / 32 B / 10 per request; 1 post per board per 10 s |
| FETCH | 2 streams open; 20 opens/min per console per game (with FILE_FETCH); a read ≤ 32 KB, 4 reads of a stream in flight; POST body ≤ 4 KB; ≤ 8 MB per download; no daily limit; 10 s to the headers, 30 s idle; 3 redirects |
| FILES | one FILE_FETCH at a time; names 1-32 `[A-Za-z0-9._-]`; per-file sanity limit `file_bytes` (default 256 MB); otherwise the card's free space |
| Presence (extension) | 64 chars, 1 per 15 s |
| Sockets (protocol 2) | 1 per session; a message ≤ 4096 B (246 B inline); 4 receives pending; 8 messages waiting; sends 60/s and 16 KB/s; opens in the FETCH limit; 10 s to open |
| PEER_SEND (extension) | 200 B, 60/s, 12 KB/s |
| LED (extension) | 10 per second, 10 s per pattern |
| All other cloud ops together (extensions) | 60 per minute per console per game (burst 20); FETCH has its own limits above |

The cloud enforces its limits with `E_RATE` (+`u16 retry_after seconds`) and `E_QUOTA`; the Link enforces the local
ones the same way before using the network.

---

## 10. States, flags and errors

### 10.1 Host state (`B+$43`)

| Value | Name | Meaning | What is served |
|---|---|---|---|
| 0 | `ABSENT` | no host wrote the mailbox yet (no Link, an old Link, Link still starting) | nothing |
| 1 | `READY` | serving | the services in `B+$46` (in this version: core without TIME, and http; section 8.0) |
| 2 | `POLICY_OFF` | the SDK is not available to this game | HELLO, STATUS |
| 3 | `BUSY` | another exclusive session runs on the Link (Link Play, link cable) | HELLO, STATUS (the rest: `E_BUSY`; TIME and LED would be served here, but they are extensions the Link of this version does not have, section 8.0) |
| 4 | `USER_OFF` | the user switched "Games may use the Link" off in the Link's settings | HELLO, STATUS |

### 10.2 Host flags (`B+$45`)
bit 0 `ONLINE` (internet reachable), bit 1 `PAIRED` (cloud account), bit 2 `REGISTERED` (the app_id is known and
enabled), bit 3 `DEVMODE` (section 12.5), bit 4 `RA` (reserved: always clear, because RetroAchievements is off for the game, section 12.6).

### 10.3 Status codes (response slot +3)

| Code | Name | Payload |
|---|---|---|
| `$00` | `OK` | per op |
| `$01` | `E_UNSUPPORTED` | none (unknown op: a newer library on an older Link) |
| `$02` | `E_BADREQ` | none (bad length, field out of range, epoch mismatch) |
| `$03` | `E_DENIED` | `+0 u8 reason`: 1 not registered, 2 the SDK is not available, 3 user setting, 4 needs a paired account, 5 not in this state, 6 app disabled, 7 not a friend (section 8.14) |
| `$04` | `E_OFFLINE` | none |
| `$05` | `E_BUSY` | none (too many in flight, another session) |
| `$06` | `E_RATE` | `+0 u16 retry after (s)` |
| `$07` | `E_QUOTA` | none |
| `$08` | `E_NOTFOUND` | none |
| `$09` | `E_TOOBIG` | op-specific (KV_GET: length and version) |
| `$0A` | `E_TIMEOUT` | none |
| `$0B` | `E_REMOTE` | `+0 u16 detail` |
| `$0C` | `E_DOMAIN` | none |
| `$0D` | `E_CONFLICT` | `+0 u32 current version` |
| `$0E` | `E_RANGE` | none (bulk range outside the bulk area) |
| `$0F` | `E_INTERNAL` | none |

---

## 11. Compatibility and the other parties

### 11.1 Behaviour matrix

| Situation | What the game sees | What happens |
|---|---|---|
| Not an sd2snes+ / emulator / firmware older than 3.0 | IDREG open bus | `lk_detect` fails: play offline |
| sd2snes+ firmware without SDK (IDREG v2) | version 2 | offline |
| SDK firmware, user declined / no way to ask / stored "never" | status 2 / 5 / 4 | offline, the window stays closed (`$E0-$EF` is ROM/open bus as usual) |
| SDK firmware, no Link plugged | status 1, mailbox, host state 0 forever | `lk_open` times out; the game may retry later |
| Link without the SDK module (older Link) | status 1, host state 0 | same as no Link |
| Link with the module, SDK not available to this game | host state 2 | only HELLO/STATUS |
| Link busy with Link Play / link cable | host state 3 | HELLO and STATUS only; the rest `E_BUSY` |
| Unregistered game (app_id 0 or unknown) | state 1, `REGISTERED` clear, services = core | network ops `E_DENIED(1)`; its folder on the card works |
| Developer mode on that Link | state 1, `DEVMODE` set | every service, against the developer's server (section 12.5) |
| No internet | state 1, `ONLINE` clear | cloud ops `E_OFFLINE` |
| Game loaded in Link Play mode | IDREG status 6 | no mailbox |

### 11.2 Firmware ↔ Link (NETBLK)

- `NB_H_CAPS3` (+28) bit `$04` `NB_CAP3_SDK`: this firmware knows the SDK (opens mailboxes).
- `NB_H_GFLAGS2` (+29, was reserved 0): `$01` `NB_GF2_SDK` = the mailbox is open for this game; `$02`
  `NB_GF2_SDK_ASKED` = the game carries a valid descriptor (open or not). Written with the other game flags before the
  `GAME_START` event.
- The Link reads the app_id from the mailbox header (`B+$10`), not from the ROM.

### 11.3 Link ↔ cloud (device routes, `Authorization: Bearer <device token>`)

| Route | Purpose |
|---|---|
| `GET /v1/sdk/apps/<app_id>?crc=<crc32>` | the registry entry: `{app_id, name, enabled, registered, services, domains[{host, wildcard, mode}], limits{}}`; `404` unknown; cached by the Link for 10 min (the services bitmap of HELLO) |
| `GET /v1/sdk/identity/<app_id>` | `{player_id, paired, nick?}` (extension: mock only, not in the GameDB) |
| `GET /v1/sdk/kv/<app_id>/<scope>/<key>` · `PUT` · `DELETE` | KV (`PUT` body `{value_b64, if_version}`; extension: mock only) |
| `POST /v1/sdk/scores/<app_id>/<board>` · `GET …?first=&count=` · `GET …/me` | leaderboards (extension: mock only) |
| `POST /v1/sdk/fetch` | the check of an open: `{app_id, crc, url, method, target: "memory"\|"file"}` (`file` = a FILE_FETCH, GET only) → `{mode: "direct"\|"proxy", ticket, max_bytes, ttl, target}` (`max_bytes`: `fetch_bytes` for memory, `file_bytes` for a file); `403 domain\|not_registered\|app_disabled`, `429 rate` |
| `POST /v1/sdk/proxy` | a proxy fetch: `{ticket, method, start?, if_none_match?, if_range?, ctype?, body_b64?}` → the upstream status and body streamed as they come (`X-SDK-Status`, `X-SDK-Total`, `X-SDK-ETag`, `X-SDK-Type`, `X-SDK-Ranges`) |
| `POST /v1/sdk/fetch/report` | `{ticket, bytes}`: what the game really read (figures for the registry; no daily limit, section 9) |
| `POST /v1/sdk/fetch` with `target: "socket"` | (protocol 2) the check of a SOCK_OPEN: the `wss` url, `method: "GET"` → `{mode: "direct", ticket, ttl, target}`; the same refusals, and `403 not_registered` when the entry does not allow sockets. Asked again with `renew: <ticket>` every `ttl` seconds while the socket is open: a `403` closes it (why 4), no answer or any other status keeps it and is retried every 60 s. At the end, `POST /v1/sdk/fetch/report` with the bytes of both directions |
| `POST /v1/sdk/presence` | `{app_id, text}` (only with the device's presence opt-in; extension: mock only) |
| rooms | the Link Play routes with `kind: "sdk"` and `game: {app_id, rom_crc32}` (extension: not in this version) |

Errors: `{error, message, retry_after?}` with `400 bad_request`, `403 not_registered|app_disabled|domain`,
`404 not_found`, `409 conflict`, `413 too_large`, `429 rate|quota`, `503 sdk_disabled`. The Link maps them to the status codes of section 10.3.

### 11.4 Versioning

- The header layout version (`B+$04`), the protocol version (`B+$48`) and IDREG version change only by **adding**
  fields in reserved space. A reader checks the version before using a field.
- A new op on an old Link: `E_UNSUPPORTED`. A new field in a request: appended at the end of the payload; older
  hosts ignore extra bytes. A new field in a response: appended; older libraries ignore it.
- A host must accept requests with a payload longer than the fields it knows.
- **Protocol versions.** 1: the base. 2: keyb, msg and socket. `B+$48` is the highest the host speaks. HELLO answers the
  highest both sides speak: 1 to a library with `lib_minor` 0 or 1, 2 with 2 or more. Nothing of an older
  protocol moves, and a host sends a new event only to a session that asked for it, so any library works with any host. A game
  decides by the service bit, never by the version alone.

---

## 12. Permissions

### 12.1 Registry (cloud)

A game gets an **app_id** (8 random bytes, shown as 16 hex digits) by being registered in the GameDB (v1: by an admin;
later by the developer, reviewed). The entry holds: name, contact, `enabled`, allowed services, approved domains
(each `{host, wildcard, mode}`, approved by an admin), score boards, quota overrides, and optionally the CRC32 list of
release builds (`crc_lock`: when not empty, a ROM whose CRC is not in it is treated as unregistered outside developer
mode), and whether the game may use messages (section 8.14) and sockets (section 8.15), both off until an admin allows them. **Registration**: a minimal entry (name, CRC32s, contact) that a developer makes in the GameDB without
approval gives the app_id and access to the **public list** of approved domains; a domain outside it is asked for per
game and needs an admin's approval. An unregistered game gets `core` only (and its own folder on the card, section 8.12).

### 12.2 Consent (firmware, at load)

Asked in the menu at the game's first load, before the window opens, re-using the "experimental core"
question (`EXP_ASK`, kind `EXP_KIND_SDK`, only from a menu that says `MENU_CAP_FEAT_SDKASK`): "*<title>* wants to use the
internet through the sd2snes+ Link." Answers: **Allow** / **Don't allow**, both remembered in
`/sd2snes/sdk/consent.txt` (`<app_id> Y|N <title>`, one line per game, at most 64 lines); B goes back to the menu
without an answer. Without a menu able to ask (older menu, USB boot, autoboot) the stored answer decides, and no stored
answer means closed (IDREG status 5). The question is never asked in Link Play mode.

### 12.3 Revocation
The Link's page ("Games online") lists `consent.txt` with each game's folder: "Revoke" removes the line (the menu asks
again at the next load), "Delete files" empties the folder. Both only in the menu (the Link's card-transfer rule).

### 12.4 Identity and privacy
- The game never receives: the account's name or e-mail, the Link's IP or Wi-Fi data, the device token, files of the
  card, data of other games. Only the pseudonymous `player_id` (per game) and, with the player's separate permission
  for that game, the nickname.
- (Extension, section 8.5.) The nickname permission is per game, off by default, granted in the player's account page
  of the GameDB ("Games that used your Link"), not in the console.
- Score names show the nickname only for players who granted it to that game.

### 12.5 Developer mode
A developer-mode switch in the Link's web page (owner of the device only), with the URL of an SDK server on the
LAN (`http://<lan host>:<port>`). With it on, the Link sends every SDK cloud request of every game to that server
instead of the GameDB (same API, section 11.3, no token), ignores the registry (all services allowed, app_id 0 accepted,
direct HTTP to any https domain the server lists in its `/v1/sdk/apps` answer; a socket to those domains with `wss`, and with plain `ws`, any port, to the host of the SDK server's own URL, so a game server on the developer's computer needs no certificate), and sets `DEVMODE` (`B+$45` bit 3) so
the game can show it. The mock in `mock/` is such a server. The firmware's consent still applies.

### 12.6 RetroAchievements
A game with the mailbox open runs with RetroAchievements off (not only out of hardcore), as a game in Link Play mode
does: the firmware publishes `NB_GF_RA_OFF` and forces no hook, and the Link does not follow it.

### 12.7 When the SDK is not available
A game must be ready for the SDK not to answer its requests, at `lk_open` or in the middle of a session (a session in
progress gets the `HOST_STATE` event, section 8.11):
- Host state `POLICY_OFF`: the SDK is not available. HELLO and STATUS are served; every other op answers `E_DENIED(2)`.
- Host state `POLICY_OFF` with `E_DENIED(6)` on network ops: the game's registry entry is not enabled (section 12.1).
- Host state `USER_OFF`: the user turned off the Link setting "Games may use the Link" (default on). HELLO and STATUS
  are served; every other op answers `E_DENIED(3)`.

In the three cases the game goes on offline, and may look at the host state again later.

---

## 13. Security notes

- The game cannot reach anything outside `$E0-$EF` and its own BRAM read path; `$2BB2` stays out of its reach (section 5.2).
- The Link never opens a connection the registry did not approve and never forwards arbitrary sockets: the socket service
  (section 8.15) is a WebSocket over TLS to an approved domain, never raw TCP or UDP, and needs a permission of its own.
- A socket's domain is resolved, checked and pinned as a FETCH's (below), and its grant is renewed while it is open, so a
  game or a domain withdrawn loses an open socket too. Outside developer mode there is no plain `ws`.
- The game's server sees the player's IP address, as it does with a direct FETCH.
- No DNS rebinding: the Link resolves a URL's name once, refuses it when any address is private, loopback,
  link-local, CGNAT, multicast or reserved, and connects to the address it checked, never to a second resolution; TLS
  SNI, the certificate's name check and the HTTP `Host` header stay the URL's own name. Every redirect is resolved,
  checked and pinned again.
- All sizes are bounded and validated by the host; a hostile game can at worst waste its own quotas.
- The cloud authenticates the Link (device token) and scopes everything by `(app_id, player)`; the game never sees a
  token.
- Being registered is no guarantee of service: a game always handles `POLICY_OFF` and `E_DENIED` (section 12.7) and
  stays playable offline.

---

## 14. Developing without hardware

- **Emulator mode** (`LK_EMU` in the library: `-D LK_EMU=1` / `!LK_EMU = 1` / `-DLK_EMU`): the game skips the IDREG
  check and uses a mailbox in WRAM (`$7F:0000`, 32 KB: header, 2×8 slots, 16 KB bulk) whose header the mock writes,
  with the app_id of the ROM's descriptor (`lkmock usb2snes --app-id`). The mock reaches it through
  any usb2snes server (QUsb2Snes, SNI) attached to an emulator (address space `WRAM` = `$F50000 + offset`).
- **Developer mode** on a real Link (section 12.5) with the mock as the server.

---

## 15. Design notes

- **The Link fetches, the GameDB decides.** By default the Link connects straight to an approved domain, so DLC of
  several MB does not pass through the project's server. The GameDB still checks every open and returns a ticket, so
  a domain or a game can be withdrawn at once and the opens are counted in one place. An admin can set a domain to
  `proxy`.
- **The game's folder works offline and without registration.** FILE_LIST, FILE_READ, FILE_DELETE and FILE_SPACE use
  only the card and are served with the mailbox open (which already required the user's consent), with or without
  internet and with or without a GameDB registration, so a game keeps playing the DLC it downloaded before. Only
  FILE_FETCH needs the `http` service (internet and a registered game, or developer mode).
- **A minimal registration for every network service.** Name and CRC32s, without approval, give a game the public list
  of approved domains; a domain outside that list needs approval for that game. An unregistered game gets no network
  service.
- **RetroAchievements off.** With the mailbox open the game's behaviour can depend on data from the network, so
  RetroAchievements is off for that game, as in Link Play mode, and not only hardcore.
- **No daily limit.** A download to memory is limited to 8 MB, a file to the registry's `file_bytes`, and opens to 20
  a minute (FETCH_OPEN and FILE_FETCH together). The bytes a game reads are reported to the GameDB as figures, not
  counted against a quota.
- **A WebSocket, not a raw socket.** Messages keep their borders (one message, one receive, no reassembly on the
  65816), TLS and the domain rules are the same as FETCH's, and a browser version of the game can share the server.
- **Receives named by the game, not events.** An event slot holds 248 bytes and arrives whether the game is ready or not. A
  receive puts up to 4 KB where the game wants it, one DMA away from WRAM, and the end of the socket needs no event.
- **`LATEST` by the first byte.** The one thing the Link looks at. Without it a game that lost frames would read old
  snapshots one by one and stay behind; with a queue of one it would lose a message of another type.
- **Scope of this version.** POST bodies up to 4 KB; the proxy caches briefly (ETag / Cache-Control, at most 10 minutes); one
  pseudonymous id per game, the nickname only with permission; developer mode per Link with a LAN server; a Link
  without a paired account may use the SDK, with quotas per device. Multiplayer, Game Boy games and games on cores
  without the Link Play map (section 2) are not part of this version.

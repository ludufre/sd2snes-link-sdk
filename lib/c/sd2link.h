/* sd2link.h -- sd2snes+ Link SDK v1: the game library in C (pvsneslib / any 65816 C compiler)
 * SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Luan Freitas (@ludufre).
 *
 * The same protocol as lib/ca65/sd2link.s, in plain C89 over byte accesses: no compiler-specific
 * code, so it builds with pvsneslib's 816-tcc and on a computer (tests: -DLK_HOST, where the
 * mailbox and the identification block are arrays a test fills).
 *
 *   if(lk_detect() == LK_SDK_OPEN) lk_open();
 *   every frame:  lk_poll(&state);  while((op = lk_recv())) { ... lk_rsp ... }
 *   requests:     tag = lk_time();  tag = lk_kv_get(0, "boot", 4, 0, 0);  ...  (0 = not sent)
 *
 * lk_req / lk_rsp are whole slots (SPEC 6.3): [0] op, [1] tag, [2] epoch, [3] status,
 * [4..5] length (little-endian), [8..] payload. LK_RSP_LEN() reads the length. */
#ifndef SD2LINK_H
#define SD2LINK_H

#include "sd2link_defs.h"

#ifdef LK_HOST
#include <stdint.h>
typedef uint8_t lk_u8;
typedef uint16_t lk_u16;
typedef uint32_t lk_u32;
#else
typedef unsigned char lk_u8;
typedef unsigned short lk_u16;
typedef unsigned long lk_u32;
#endif

extern lk_u8 lk_req[256];
extern lk_u8 lk_rsp[256];
#define LK_RSP_LEN() ((lk_u16)(lk_rsp[4] | (lk_rsp[5] << 8)))
#define LK_RSP_PAYLOAD (lk_rsp + 8)

lk_u8 lk_detect(void);          /* LK_SDK_*; LK_SDK_OPEN = the mailbox is there */
lk_u8 lk_open(void);            /* 1 = HELLO sent (tag LK_TAG_HELLO) */
lk_u8 lk_poll(lk_u8 *state);    /* once per frame: 1 = the host is alive; *state = LK_ST_* */
lk_u8 lk_send(void);            /* lk_req as built: its tag (or LK_TAG_NONE sent), 0xFF = not sent */
lk_u8 lk_recv(void);            /* the op of the next response / event into lk_rsp, 0 = none */
lk_u8 lk_newtag(void);

/* each returns the tag it used, 0 = not sent (no session, ring full) */
lk_u8 lk_time(void);
lk_u8 lk_status(void);
lk_u8 lk_identity(void);
lk_u8 lk_led(lk_u8 mode, lk_u8 r, lk_u8 g, lk_u8 b, lk_u16 ms);                 /* fire-and-forget: 1 sent */
lk_u8 lk_kv_get(lk_u8 scope, const char *key, lk_u8 klen, lk_u16 bulk_off, lk_u16 bulk_max);
lk_u8 lk_kv_put(const char *key, lk_u8 klen, const void *val, lk_u16 vlen, lk_u16 bulk_off, lk_u32 if_version);
lk_u8 lk_kv_del(const char *key, lk_u8 klen);
lk_u8 lk_score_post(lk_u8 board, lk_u32 score, const void *extra, lk_u8 xlen);
lk_u8 lk_score_top(lk_u8 board, lk_u8 count, lk_u16 first);
lk_u8 lk_score_me(lk_u8 board);
/* FETCH (SPEC 1A, 8.8): content from a URL, read in pieces.  flags = LK_FO_RESUME (from `start`,
   etag = If-Range) or LK_FO_COND (etag = If-None-Match); etag may be 0 (elen 0).  The open's answer
   gives the stream (LK_RSP_PAYLOAD[0]); each read's answer the offset (u32), the length (u16), EOF,
   the progress (u32) and the bulk offset it named (u16 at [12]), the bytes there (lk_bulk_dma).  Up to
   LK_FETCH_DEPTH reads of a stream may be in flight on different ranges (max 1-32768 each), answered
   in order. */
lk_u8 lk_fetch_open(const char *url, lk_u8 ulen, lk_u8 flags, lk_u32 start, const char *etag, lk_u8 elen);
lk_u8 lk_fetch_post(const char *url, lk_u8 ulen, lk_u16 body_off, lk_u16 body_len, lk_u8 ctype);
lk_u8 lk_fetch_read(lk_u8 stream, lk_u16 bulk_off, lk_u16 max);
lk_u8 lk_fetch_close(lk_u8 stream);
/* FILES (SPEC 8.12): the game's own folder on the SD card, /sd2snes/sdk/<app_id>/.  A name is 1-32
   characters of [A-Za-z0-9._-], not starting with '.'.  lk_file_fetch downloads a URL straight into a
   file (flags LK_FO_RESUME: continue its unfinished download, etag = If-Range; LK_FO_COND: etag =
   If-None-Match); LK_EV_FILE_PROGRESS events (payload [0] = this tag, u32 at [4] = bytes in the file,
   u32 at [8] = total) come while it runs, then the answer: u16 HTTP status, u32 size, flags, etag.
   lk_file_read puts up to `max` bytes (1-32768) of the file from `offset` at bulk_off of the bulk area;
   the answer: u32 offset, u16 bytes, flags (LK_FD_EOF), u32 file size, u16 bulk offset.  lk_file_list answers u8 n,
   u16 total, then n x {u8 name length, name, u32 size}; lk_file_space u32 free KB of the card
   (0xFFFFFFFF = not known), u32 bytes in the folder, u16 files. */
lk_u8 lk_file_fetch(const char *name, lk_u8 nlen, const char *url, lk_u8 ulen, lk_u8 flags,
                    const char *etag, lk_u8 elen);
lk_u8 lk_file_list(lk_u16 first);
lk_u8 lk_file_read(const char *name, lk_u8 nlen, lk_u32 offset, lk_u16 bulk_off, lk_u16 max);
lk_u8 lk_file_delete(const char *name, lk_u8 nlen);
lk_u8 lk_file_space(void);
lk_u8 lk_sock_open(const char *url, lk_u8 ulen, lk_u8 flags);
lk_u8 lk_sock_send(lk_u8 sock, const void *data, lk_u8 len);
lk_u8 lk_sock_send_bulk(lk_u8 sock, lk_u16 bulk_off, lk_u16 len);
lk_u8 lk_sock_recv(lk_u8 sock, lk_u16 bulk_off, lk_u16 max);
lk_u8 lk_sock_close(lk_u8 sock);
const char *lk_errstr(lk_u8 status);   /* a short readable text for a status code */
lk_u8 lk_presence(const char *text, lk_u8 len);                                    /* fire-and-forget */
lk_u8 lk_room_create(void);
lk_u8 lk_room_join(const char *code6);
lk_u8 lk_room_leave(void);
lk_u8 lk_peer_send(lk_u8 channel, const void *data, lk_u8 len);                    /* fire-and-forget */

/* the bulk area (SPEC 6.4): read and write it between a request and its answer */
void lk_bulk_read(lk_u16 off, void *dst, lk_u16 n);
void lk_bulk_write(lk_u16 off, const void *src, lk_u16 n);
/* ... and copy a piece of it with one DMA (channel LK_DMA_CH, 7 unless defined): to WRAM (dst a WRAM
   address, $7E0000-$7FFFFF) or to VRAM (vaddr a word address; VMAIN = $80; in vblank or forced
   blank).  8 master clocks a byte: 16 KB in ~0.37 of a frame.  In emulator mode (LK_EMU) the bulk
   area is WRAM and lk_bulk_dma copies with the CPU (no DMA from WRAM to WRAM). */
void lk_bulk_dma(lk_u16 off, lk_u32 dst, lk_u16 n);
void lk_bulk_vram(lk_u16 off, lk_u16 vaddr, lk_u16 n);
#ifdef LK_HOST
extern lk_u8 lk_host_wram[0x20000];   /* $7E0000-$7FFFFF of a computer build */
extern lk_u8 lk_host_vram[0x10000];
#endif

#endif

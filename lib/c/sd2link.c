/* sd2link.c -- sd2snes+ Link SDK v1: the game library in C (see sd2link.h, SPEC.md 6-8)
 * SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Luan Freitas (@ludufre). */
#include "sd2link.h"

#ifdef LK_HOST
/* a computer: the test owns these */
lk_u8 lk_host_idreg[8];
lk_u8 lk_host_mb[0x10000];
lk_u8 lk_host_wram[0x20000];
lk_u8 lk_host_vram[0x10000];
#define IDREG(i) (lk_host_idreg[(i)])
#define MB(i) (lk_host_mb[(lk_u16)(i)])
#elif defined(LK_EMU)
#define IDREG(i) (((volatile lk_u8 *)0x002BC0UL)[(i)])
#define MB(i) (((volatile lk_u8 *)0x7F0000UL)[(lk_u16)(i)])
#else
#define IDREG(i) (((volatile lk_u8 *)0x002BC0UL)[(i)])
#define MB(i) (((volatile lk_u8 *)0xEF0000UL)[(lk_u16)(i)])
#endif

lk_u8 lk_req[256];
lk_u8 lk_rsp[256];

static lk_u8 st_ok, st_epoch, st_tag, st_hb, st_nslots, st_nmask;
static lk_u16 st_hbage, st_reqoff, st_rspoff, st_bulkoff;

static lk_u16 mb16(lk_u16 off) { return (lk_u16)(MB(off) | (MB(off + 1) << 8)); }

lk_u8 lk_detect(void) {
  lk_u8 n;
  st_ok = 0;
  st_epoch = 0;
#if !defined(LK_EMU)
  if(IDREG(0) != LK_IDREG_MAGIC || IDREG(1) != (lk_u8)~LK_IDREG_MAGIC) return LK_SDK_NOT_SD2SNES;
  if(IDREG(2) < 3) return LK_SDK_NONE;
  if(IDREG(5) != LK_SDK_OPEN) return IDREG(5);
  if(!(IDREG(3) & LK_IDREG_CAP_SDK)) return LK_SDK_DENIED;
#ifdef LK_HOST
  if(IDREG(6) != 0xEF) return LK_SDK_DENIED;
#endif
#endif
  if(MB(0) != 'L' || MB(1) != 'K' || MB(2) != 'M' || MB(3) != 'B' || MB(LKMB_VERSION) != 1) return LK_SDK_DENIED;
  n = MB(LKMB_NSLOTS);
  if(n == 0 || n > 128 || (n & (n - 1))) return LK_SDK_DENIED;
  st_nslots = n;
  st_nmask = (lk_u8)(n - 1);
  st_ok = 1;
  return LK_SDK_OPEN;
}

static lk_u8 send_slot(void) {
  lk_u8 head;
  lk_u16 len, at, i, cnt;
  if(!st_ok || !st_epoch) return 0;
  head = MB(LKMB_REQ_HEAD);
  if((lk_u8)(head - MB(LKMB_REQ_TAIL)) >= st_nslots) return 0;
  len = (lk_u16)(lk_req[LKS_LEN] | (lk_req[LKS_LEN + 1] << 8));
  if(len > LK_MAX_PAYLOAD) return 0;
  lk_req[LKS_EPOCH] = st_epoch;
  lk_req[LKS_STATUS] = 0;
  lk_req[6] = 0;
  lk_req[7] = 0;
  at = (lk_u16)(st_reqoff + ((lk_u16)(head & st_nmask) << 8));
  cnt = (lk_u16)(LKS_PAYLOAD + len);
  for(i = 0; i < cnt; i++) MB(at + i) = lk_req[i];
  MB(LKMB_REQ_HEAD) = (lk_u8)(head + 1);        /* the slot is whole: publish it */
  return 1;
}

lk_u8 lk_open(void) {
  lk_u8 e;
  if(!st_ok) return 0;
  st_reqoff = mb16(LKMB_REQOFF);
  st_rspoff = mb16(LKMB_RSPOFF);
  st_bulkoff = mb16(LKMB_BULKOFF);
  st_hbage = 0;
  MB(LKMB_RSP_TAIL) = MB(LKMB_RSP_HEAD);
  e = (lk_u8)(MB(LKMB_GAME_EPOCH) + 1);
  if(!e) e = 1;
  st_epoch = e;
  MB(LKMB_GAME_EPOCH) = e;
  st_hb = MB(LKMB_HEARTBEAT);
  lk_req[LKS_OP] = LK_OP_HELLO;
  lk_req[LKS_TAG] = LK_TAG_HELLO;
  lk_req[LKS_LEN] = 4;
  lk_req[LKS_LEN + 1] = 0;
  lk_req[LKS_PAYLOAD + 0] = LK_LIB_MAJOR;
  lk_req[LKS_PAYLOAD + 1] = LK_LIB_MINOR;
  lk_req[LKS_PAYLOAD + 2] = 0;
  lk_req[LKS_PAYLOAD + 3] = 0;
  return send_slot();
}

lk_u8 lk_poll(lk_u8 *state) {
  lk_u8 hb, s;
  if(!st_ok) { if(state) *state = 0; return 0; }
  hb = MB(LKMB_HEARTBEAT);
  if(hb != st_hb) { st_hb = hb; st_hbage = 0; }
  else if(st_hbage != 0xFFFF) st_hbage++;
  s = MB(LKMB_STATE);
  if(state) *state = s;
  return (lk_u8)(s != 0 && st_hbage < LK_STALE_FRAMES);
}

lk_u8 lk_send(void) {
  return send_slot() ? lk_req[LKS_TAG] : 0xFF;
}

lk_u8 lk_recv(void) {
  lk_u8 tail;
  lk_u16 at, len, i;
  if(!st_ok || !st_epoch) return 0;
  for(;;) {
    tail = MB(LKMB_RSP_TAIL);
    if(tail == MB(LKMB_RSP_HEAD)) return 0;
    at = (lk_u16)(st_rspoff + ((lk_u16)(tail & st_nmask) << 8));
    len = (lk_u16)(MB(at + LKS_LEN) | (MB(at + LKS_LEN + 1) << 8));
    if(len > LK_MAX_PAYLOAD) len = LK_MAX_PAYLOAD;   /* never copy past lk_rsp */
    for(i = 0; i < (lk_u16)(LKS_PAYLOAD + len); i++) lk_rsp[i] = MB(at + i);
    lk_rsp[LKS_LEN] = (lk_u8)len;
    lk_rsp[LKS_LEN + 1] = (lk_u8)(len >> 8);
    MB(LKMB_RSP_TAIL) = (lk_u8)(tail + 1);           /* the slot is ours now */
    if(lk_rsp[LKS_EPOCH] == st_epoch) return lk_rsp[LKS_OP];
  }
}

lk_u8 lk_newtag(void) {
  st_tag = (lk_u8)(st_tag + 1);
  if(st_tag >= 0xFE || !st_tag) st_tag = 1;
  return st_tag;
}

/* ---- builders */
static lk_u16 at;   /* where the next payload byte goes */

static void begin(lk_u8 op, lk_u8 fire_and_forget) {
  lk_req[LKS_OP] = op;
  lk_req[LKS_TAG] = fire_and_forget ? LK_TAG_NONE : lk_newtag();
  at = LKS_PAYLOAD;
}
static void put8(lk_u8 v) { if(at < 256) lk_req[at++] = v; }
static void put16(lk_u16 v) { put8((lk_u8)v); put8((lk_u8)(v >> 8)); }
static void put32(lk_u32 v) { put16((lk_u16)v); put16((lk_u16)(v >> 16)); }
static void putn(const void *p, lk_u16 n) {
  const lk_u8 *s = (const lk_u8 *)p;
  while(n--) put8(*s++);
}
static lk_u8 finish(void) {
  lk_u16 len = (lk_u16)(at - LKS_PAYLOAD);
  lk_req[LKS_LEN] = (lk_u8)len;
  lk_req[LKS_LEN + 1] = (lk_u8)(len >> 8);
  if(!send_slot()) return 0;
  return lk_req[LKS_TAG] ? lk_req[LKS_TAG] : 1;
}

lk_u8 lk_time(void) { begin(LK_OP_TIME, 0); return finish(); }
lk_u8 lk_status(void) { begin(LK_OP_STATUS, 0); return finish(); }
lk_u8 lk_identity(void) { begin(LK_OP_IDENTITY, 0); return finish(); }

lk_u8 lk_led(lk_u8 mode, lk_u8 r, lk_u8 g, lk_u8 b, lk_u16 ms) {
  begin(LK_OP_LED, 1);
  put8(mode); put8(r); put8(g); put8(b); put16(ms);
  return finish();
}

lk_u8 lk_kv_get(lk_u8 scope, const char *key, lk_u8 klen, lk_u16 bulk_off, lk_u16 bulk_max) {
  begin(LK_OP_KV_GET, 0);
  put8(scope); put8(klen); put16(bulk_off); put16(bulk_max); putn(key, klen);
  return finish();
}

lk_u8 lk_kv_put(const char *key, lk_u8 klen, const void *val, lk_u16 vlen, lk_u16 bulk_off, lk_u32 if_version) {
  begin(LK_OP_KV_PUT, 0);
  put8(0); put8(klen); put16(bulk_off); put16(vlen); put32(if_version); putn(key, klen);
  if(bulk_off == 0xFFFF) {
    if(LKS_PAYLOAD + 10 + klen + vlen > 256) return 0;   /* does not fit inline: use the bulk area */
    putn(val, vlen);
  }
  return finish();
}

lk_u8 lk_kv_del(const char *key, lk_u8 klen) {
  begin(LK_OP_KV_DEL, 0);
  put8(0); put8(klen); putn(key, klen);
  return finish();
}

lk_u8 lk_score_post(lk_u8 board, lk_u32 score, const void *extra, lk_u8 xlen) {
  begin(LK_OP_SCORE_POST, 0);
  put8(board); put8(xlen); put32(score); putn(extra, xlen);
  return finish();
}

lk_u8 lk_score_top(lk_u8 board, lk_u8 count, lk_u16 first) {
  begin(LK_OP_SCORE_TOP, 0);
  put8(board); put8(count); put16(first);
  return finish();
}

lk_u8 lk_score_me(lk_u8 board) { begin(LK_OP_SCORE_ME, 0); put8(board); return finish(); }

/* ---- FILES (SPEC 8.12) */
lk_u8 lk_file_fetch(const char *name, lk_u8 nlen, const char *url, lk_u8 ulen, lk_u8 flags,
                    const char *etag, lk_u8 elen) {
  if(elen > 64) elen = 0;
  if(5 + (lk_u16)nlen + elen + ulen > LK_MAX_PAYLOAD) return 0;   /* does not fit a slot */
  begin(LK_OP_FILE_FETCH, 0);
  put8(LK_FM_GET); put8(flags); put8(nlen); put8(elen); put8(ulen);
  putn(name, nlen); putn(etag, elen); putn(url, ulen);
  return finish();
}

lk_u8 lk_file_list(lk_u16 first) { begin(LK_OP_FILE_LIST, 0); put16(first); return finish(); }

lk_u8 lk_file_read(const char *name, lk_u8 nlen, lk_u32 offset, lk_u16 bulk_off, lk_u16 max) {
  if(nlen > LK_FILE_NAME_MAX) return 0;
  begin(LK_OP_FILE_READ, 0);
  put8(nlen); put32(offset); put16(bulk_off); put16(max); putn(name, nlen);
  return finish();
}

lk_u8 lk_file_delete(const char *name, lk_u8 nlen) {
  if(nlen > LK_FILE_NAME_MAX) return 0;
  begin(LK_OP_FILE_DELETE, 0);
  put8(nlen); putn(name, nlen);
  return finish();
}

lk_u8 lk_file_space(void) { begin(LK_OP_FILE_SPACE, 0); return finish(); }

static lk_u8 fetch_open(lk_u8 method, const char *url, lk_u8 ulen, lk_u8 flags, lk_u32 start,
                        const char *etag, lk_u8 elen, lk_u16 boff, lk_u16 blen, lk_u8 ctype) {
  if(elen > 64) elen = 0;
  if(13 + (lk_u16)elen + ulen > LK_MAX_PAYLOAD) return 0;          /* does not fit a slot */
  begin(LK_OP_FETCH_OPEN, 0);
  put8(method); put8(flags); put32(start); put16(boff); put16(blen); put8(ctype); put8(elen); put8(ulen);
  putn(etag, elen); putn(url, ulen);
  return finish();
}

lk_u8 lk_fetch_open(const char *url, lk_u8 ulen, lk_u8 flags, lk_u32 start, const char *etag, lk_u8 elen) {
  return fetch_open(LK_FM_GET, url, ulen, flags, start, etag, elen, 0, 0, 0);
}

lk_u8 lk_fetch_post(const char *url, lk_u8 ulen, lk_u16 body_off, lk_u16 body_len, lk_u8 ctype) {
  return fetch_open(LK_FM_POST, url, ulen, 0, 0, 0, 0, body_off, body_len, ctype);
}

lk_u8 lk_fetch_read(lk_u8 stream, lk_u16 bulk_off, lk_u16 max) {
  begin(LK_OP_FETCH_READ, 0);
  put8(stream); put8(0); put16(bulk_off); put16(max);
  return finish();
}

lk_u8 lk_fetch_close(lk_u8 stream) { begin(LK_OP_FETCH_CLOSE, 0); put8(stream); return finish(); }

const char *lk_errstr(lk_u8 status) {
  static const char *const t[16] = {
    "OK", "NOT SUPPORTED", "BAD REQUEST", "NOT ALLOWED", "NO INTERNET", "BUSY", "TOO MANY, WAIT",
    "QUOTA USED UP", "NOT FOUND", "TOO BIG", "TIMED OUT", "NETWORK ERROR", "URL NOT ALLOWED",
    "CHANGED MEANWHILE", "BAD BUFFER", "INTERNAL ERROR" };
  return t[status < 16 ? status : 15];
}

lk_u8 lk_presence(const char *text, lk_u8 len) {
  begin(LK_OP_PRESENCE, 1);
  put8(len); putn(text, len);
  return finish();
}

lk_u8 lk_room_create(void) { begin(LK_OP_ROOM_CREATE, 0); return finish(); }
lk_u8 lk_room_join(const char *code6) { begin(LK_OP_ROOM_JOIN, 0); putn(code6, 6); return finish(); }
lk_u8 lk_room_leave(void) { begin(LK_OP_ROOM_LEAVE, 0); return finish(); }

lk_u8 lk_peer_send(lk_u8 channel, const void *data, lk_u8 len) {
  begin(LK_OP_PEER_SEND, 1);
  put8(channel); putn(data, len);
  return finish();
}

lk_u8 lk_sock_open(const char *url, lk_u8 ulen, lk_u8 flags) {
  if(3 + (lk_u16)ulen > LK_MAX_PAYLOAD) return 0;
  begin(LK_OP_SOCK_OPEN, 0);
  put8(flags); put8(0); put8(ulen); putn(url, ulen);
  return finish();
}

lk_u8 lk_sock_send(lk_u8 sock, const void *data, lk_u8 len) {
  if(2 + (lk_u16)len > LK_MAX_PAYLOAD) return 0;
  begin(LK_OP_SOCK_SEND, 1);
  put8(sock); put8(0); putn(data, len);
  return finish();
}

lk_u8 lk_sock_send_bulk(lk_u8 sock, lk_u16 bulk_off, lk_u16 len) {
  begin(LK_OP_SOCK_SEND, 0);
  put8(sock); put8(LK_SKS_BULK); put16(bulk_off); put16(len);
  return finish();
}

lk_u8 lk_sock_recv(lk_u8 sock, lk_u16 bulk_off, lk_u16 max) {
  begin(LK_OP_SOCK_RECV, 0);
  put8(sock); put8(0); put16(bulk_off); put16(max);
  return finish();
}

lk_u8 lk_sock_close(lk_u8 sock) { begin(LK_OP_SOCK_CLOSE, 0); put8(sock); return finish(); }

void lk_bulk_read(lk_u16 off, void *dst, lk_u16 n) {
  lk_u8 *d = (lk_u8 *)dst;
  lk_u16 i;
  for(i = 0; i < n; i++) d[i] = MB(st_bulkoff + off + i);
}

void lk_bulk_write(lk_u16 off, const void *src, lk_u16 n) {
  const lk_u8 *s = (const lk_u8 *)src;
  lk_u16 i;
  for(i = 0; i < n; i++) MB(st_bulkoff + off + i) = s[i];
}

#ifndef LK_DMA_CH
#define LK_DMA_CH 7
#endif
#define LK_REG(a) (*(volatile lk_u8 *)(a))
#define LK_DMAREG(r) LK_REG(0x4300UL + LK_DMA_CH * 0x10 + (r))

#if !defined(LK_HOST)
static void dma_go(lk_u16 off, lk_u16 n) {
  lk_u16 src = (lk_u16)(st_bulkoff + off);
  LK_DMAREG(2) = (lk_u8)src;
  LK_DMAREG(3) = (lk_u8)(src >> 8);
#ifdef LK_EMU
  LK_DMAREG(4) = 0x7F;
#else
  LK_DMAREG(4) = 0xEF;
#endif
  LK_DMAREG(5) = (lk_u8)n;
  LK_DMAREG(6) = (lk_u8)(n >> 8);
  LK_REG(0x420BUL) = (lk_u8)(1 << LK_DMA_CH);
}
#endif

void lk_bulk_dma(lk_u16 off, lk_u32 dst, lk_u16 n) {
  if(!n) return;
#if defined(LK_HOST)
  {
    lk_u16 i;
    for(i = 0; i < n; i++) lk_host_wram[(dst - 0x7E0000UL + i) & 0x1FFFF] = MB(st_bulkoff + off + i);
  }
#elif defined(LK_EMU)
  {
    volatile lk_u8 *d = (volatile lk_u8 *)dst;
    lk_u16 i;
    for(i = 0; i < n; i++) d[i] = MB(st_bulkoff + off + i);
  }
#else
  LK_REG(0x2181UL) = (lk_u8)dst;
  LK_REG(0x2182UL) = (lk_u8)(dst >> 8);
  LK_REG(0x2183UL) = (lk_u8)((dst >> 16) & 1);
  LK_DMAREG(0) = 0x00;   /* A to B, one register */
  LK_DMAREG(1) = 0x80;   /* WMDATA */
  dma_go(off, n);
#endif
}

void lk_bulk_vram(lk_u16 off, lk_u16 vaddr, lk_u16 n) {
  if(!n) return;
#if defined(LK_HOST)
  {
    lk_u16 i;
    for(i = 0; i < n; i++) lk_host_vram[((lk_u32)vaddr * 2 + i) & 0xFFFF] = MB(st_bulkoff + off + i);
  }
#else
  LK_REG(0x2115UL) = 0x80;
  LK_REG(0x2116UL) = (lk_u8)vaddr;
  LK_REG(0x2117UL) = (lk_u8)(vaddr >> 8);
  LK_DMAREG(0) = 0x01;   /* A to B, two registers */
  LK_DMAREG(1) = 0x18;   /* VMDATA */
  dma_go(off, n);
#endif
}

; sd2link.s -- sd2snes+ Link SDK v1: the game library (ca65)
; SPDX-License-Identifier: MIT
; Copyright (c) 2026 Luan Freitas (@ludufre).
;
; Written from SPEC.md only. Every routine is called with JSL and returns with RTL; it keeps the
; caller's P (widths), DBR and D, and any register it does not return a value in may change.
; Results: the carry (set = done / something there) and A, zero-extended to 16 bits so an 8-bit
; or 16-bit caller reads the same value. Inputs that fit in 8 bits are taken from the low byte.
;
; RAM: the segment LKRAM (lk_ram_size bytes) must sit in the first 8 KB of WRAM ($0000-$1FFF):
; it is addressed as direct page while a routine runs.
;
; Requests are staged in lk_req (a whole slot: +0 op, +1 tag, +4 u16 length, +8 payload) and
; copied by lk_send; lk_recv copies the next response of the current session to lk_rsp.

.p816
.smart -
.macpack longbranch
.include "sd2link.inc"

.export lk_detect, lk_open, lk_poll, lk_send, lk_recv, lk_newtag
.export lk_time, lk_status, lk_identity, lk_led
.export lk_kv_get, lk_kv_put, lk_kv_del
.export lk_score_post, lk_score_top, lk_score_me
.export lk_fetch_open, lk_fetch_read, lk_fetch_close, lk_presence, lk_errtext
.export lk_file_fetch, lk_file_list, lk_file_read, lk_file_delete, lk_file_space
.export lk_room_create, lk_room_join, lk_room_leave, lk_peer_send
.export lk_sock_open, lk_sock_send, lk_sock_send_bulk, lk_sock_recv, lk_sock_close
.export lk_bulk_dma, lk_bulk_vram
.export lk_ptr, lk_vptr, lk_len, lk_vlen, lk_arg, lk_req, lk_rsp, lk_ok, lk_sdkstat, lk_epoch
.export lk_ram_size

.ifndef LK_CODE_SEG
.define LK_CODE_SEG "CODE"
.endif

; ------------------------------------------------------------------ RAM
.segment "LKRAM"
lk_vars:
lk_ptr:     .res 3      ; DP+0: far pointer to the bytes of a string argument (key, url, text, code)
lk_mbp:     .res 3      ; DP+3: far pointer to the slot being copied (internal)
lk_vptr:    .res 3      ; DP+6: far pointer to a value (lk_kv_put inline)
lk_len:     .res 1      ; length of the bytes at lk_ptr
lk_vlen:    .res 2      ; length of the value at lk_vptr / in the bulk area
lk_arg:     .res 16     ; numeric arguments of some requests (see each routine)
lk_ok:      .res 1      ; 1 = lk_detect found an open mailbox
lk_sdkstat: .res 1      ; the SDK status lk_detect read (LK_SDK_*)
lk_epoch:   .res 1      ; the session's epoch (0 = no session)
lk_tag:     .res 1      ; the last tag lk_newtag gave
lk_hb:      .res 1      ; the last heartbeat seen
lk_hbage:   .res 2      ; frames since it moved
lk_nslots:  .res 1
lk_nmask:   .res 1
lk_reqoff:  .res 2
lk_rspoff:  .res 2
lk_cnt:     .res 2      ; internal
lk_pos:     .res 1      ; internal: the ring counter being used
lk_req:     .res 256    ; the request being built (a whole slot)
lk_rsp:     .res 256    ; the last response received (a whole slot)
lk_ram_end:
lk_ram_size = lk_ram_end - lk_vars

LKD_PTR  = 0
LKD_MBP  = 3
LKD_VPTR = 6
LKD_ARG  = 12                   ; lk_arg: lk_file_fetch's name pointer is read through it
.assert lk_arg - lk_vars = LKD_ARG, error, "LKD_ARG must be lk_arg's direct-page offset"

.segment LK_CODE_SEG

; enter: save P/DBR/D, A8 I16, DBR = $7E, D = lk_vars; A (the input) kept
.macro LK_ENTER
        php
        phb
        phd
        rep #$30
        .a16
        .i16
        pha
        pea lk_vars
        pld
        sep #$20
        .a8
        lda #$7E
        pha
        plb
        rep #$20
        .a16
        pla
        sep #$20
        .a8
.endmacro

; leave with A (8-bit, zero-extended) and the carry
.macro LK_LEAVE_SEC
        rep #$20
        .a16
        and #$00FF
        pld
        plb
        plp
        sec
        rtl
        .a8
.endmacro

.macro LK_LEAVE_CLC
        rep #$20
        .a16
        and #$00FF
        pld
        plb
        plp
        clc
        rtl
        .a8
.endmacro

; ------------------------------------------------------------------ lk_detect
; Out: C = 1 and A = LK_SDK_OPEN when the mailbox is open and valid; else C = 0 and A = the
; status (LK_SDK_*, or LK_SDK_NOT_SD2SNES). Call once after power-on / reset.
.proc lk_detect
        LK_ENTER
        stz lk_ok
        stz lk_epoch
.if ::LK_EMU
        lda #LK_SDK_OPEN
        sta lk_sdkstat
.else
        lda #LK_SDK_NOT_SD2SNES
        sta lk_sdkstat
        lda f:LK_IDREG+0
        cmp #LK_IDREG_MAGIC
        jne fail
        lda f:LK_IDREG+1
        cmp #<(~LK_IDREG_MAGIC)
        jne fail
        stz lk_sdkstat                  ; an sd2snes+: LK_SDK_NONE until said otherwise
        lda f:LK_IDREG+2
        cmp #3
        jcc fail                        ; IDREG v1/v2: no SDK fields
        lda f:LK_IDREG+5
        sta lk_sdkstat
        cmp #LK_SDK_OPEN
        jne fail
        lda f:LK_IDREG+3
        and #LK_IDREG_CAP_SDK
        jeq fail
        lda f:LK_IDREG+6
        cmp #^LK_MB
        jne fail
.endif
        lda f:LK_MB+LKMB_MAGIC+0
        cmp #'L'
        jne bad
        lda f:LK_MB+LKMB_MAGIC+1
        cmp #'K'
        jne bad
        lda f:LK_MB+LKMB_MAGIC+2
        cmp #'M'
        jne bad
        lda f:LK_MB+LKMB_MAGIC+3
        cmp #'B'
        jne bad
        lda f:LK_MB+LKMB_VERSION
        cmp #1
        jne bad
        lda f:LK_MB+LKMB_NSLOTS         ; a power of two, 1..128
        jeq bad
        jmi bad
        sta lk_nslots
        dec a
        and lk_nslots
        jne bad
        lda lk_nslots
        dec a
        sta lk_nmask
        lda #1
        sta lk_ok
        lda #LK_SDK_OPEN
        LK_LEAVE_SEC
bad:    lda #LK_SDK_DENIED              ; the window answered something that is not a mailbox
        sta lk_sdkstat
fail:   lda lk_sdkstat
        LK_LEAVE_CLC
.endproc

; ------------------------------------------------------------------ lk_open
; Starts a session (SPEC 7.4): drops old responses, a new epoch, and a HELLO with tag LK_TAG_HELLO.
; Out: C = 1 sent (the HELLO's answer comes through lk_recv), C = 0 no mailbox / ring full.
.proc lk_open
        LK_ENTER
        lda lk_ok
        beq no
        rep #$20
        .a16
        lda f:LK_MB+LKMB_REQOFF
        sta lk_reqoff
        lda f:LK_MB+LKMB_RSPOFF
        sta lk_rspoff
        stz lk_hbage
        sep #$20
        .a8
        lda f:LK_MB+LKMB_RSP_HEAD
        sta f:LK_MB+LKMB_RSP_TAIL       ; what was there belongs to a session before
        lda f:LK_MB+LKMB_GAME_EPOCH     ; the mailbox's own: it outlives a console reset
        inc a
        bne :+
        inc a
:       sta lk_epoch
        sta f:LK_MB+LKMB_GAME_EPOCH
        lda f:LK_MB+LKMB_HEARTBEAT
        sta lk_hb
        lda #LK_OP_HELLO
        sta lk_req+LKS_OP
        lda #LK_TAG_HELLO
        sta lk_req+LKS_TAG
        lda #LK_LIB_MAJOR
        sta lk_req+LKS_PAYLOAD+0
        lda #LK_LIB_MINOR
        sta lk_req+LKS_PAYLOAD+1
        stz lk_req+LKS_PAYLOAD+2
        stz lk_req+LKS_PAYLOAD+3
        rep #$20
        .a16
        lda #4
        sta lk_req+LKS_LEN
        sep #$20
        .a8
        jsr send_i
        bcc no
        lda #LK_TAG_HELLO
        LK_LEAVE_SEC
no:     lda #0
        LK_LEAVE_CLC
.endproc

; ------------------------------------------------------------------ lk_poll
; Once per frame. Out: A = the host state (LK_ST_*); C = 1 when the host is there and its
; heartbeat moved in the last LK_STALE_FRAMES calls.
.proc lk_poll
        LK_ENTER
        lda lk_ok
        beq dead0
        lda f:LK_MB+LKMB_HEARTBEAT
        cmp lk_hb
        beq same
        sta lk_hb
        stz lk_hbage
        stz lk_hbage+1
        bra check
same:   rep #$20
        .a16
        lda lk_hbage
        inc a
        beq :+                          ; saturate at $FFFF
        sta lk_hbage
:       sep #$20
        .a8
check:  lda f:LK_MB+LKMB_STATE
        beq dead
        rep #$20
        .a16
        lda lk_hbage
        cmp #LK_STALE_FRAMES
        sep #$20
        .a8
        bcs stale
        lda f:LK_MB+LKMB_STATE
        LK_LEAVE_SEC
stale:  lda f:LK_MB+LKMB_STATE
dead:   LK_LEAVE_CLC
dead0:  lda #0
        LK_LEAVE_CLC
.endproc

; ------------------------------------------------------------------ lk_newtag
; Out: A = a fresh tag, 1..$FD.
.proc lk_newtag
        LK_ENTER
        jsr newtag_i
        LK_LEAVE_SEC
.endproc

newtag_i:
        .a8
        lda lk_tag
        inc a
        cmp #$FE
        bcc :+
        lda #1
:       sta lk_tag
        rts

; ------------------------------------------------------------------ lk_send
; Sends lk_req as it is (op at +0, tag at +1, length at +4, payload at +8); the library fills the
; epoch. Out: C = 1 sent; C = 0 no session, length > 248, or the ring is full (try next frame).
.proc lk_send
        LK_ENTER
        jsr send_i
        bcc no
        lda lk_req+LKS_TAG
        LK_LEAVE_SEC
no:     lda #0
        LK_LEAVE_CLC
.endproc

; internal: A8 I16, DBR $7E, D = lk_vars. C = 1 sent.
send_i:
        .a8
        .i16
        lda lk_ok
        beq @no
        lda lk_epoch
        beq @no
        lda f:LK_MB+LKMB_REQ_HEAD
        sta lk_pos
        sec
        sbc f:LK_MB+LKMB_REQ_TAIL
        cmp lk_nslots
        bcs @no                         ; pending >= N: full
        lda lk_epoch
        sta lk_req+LKS_EPOCH
        stz lk_req+LKS_STATUS
        stz lk_req+6
        stz lk_req+7
        lda lk_pos
        and lk_nmask
        xba
        lda #0                          ; A16 = index << 8
        rep #$20
        .a16
        clc
        adc lk_reqoff
        sta LKD_MBP
        lda lk_req+LKS_LEN
        cmp #LK_MAX_PAYLOAD+1
        bcs @no16
        clc
        adc #LKS_PAYLOAD+1
        and #$FFFE
        sta lk_cnt
        sep #$20
        .a8
        lda #^LK_MB
        sta LKD_MBP+2
        rep #$20
        .a16
        ldy #0
@copy:  lda lk_req,y
        sta [LKD_MBP],y
        iny
        iny
        cpy lk_cnt
        bcc @copy
        sep #$20
        .a8
        lda lk_pos                      ; the slot is whole: publish it
        inc a
        sta f:LK_MB+LKMB_REQ_HEAD
        sec
        rts
@no16:  sep #$20
        .a8
@no:    clc
        rts

; ------------------------------------------------------------------ lk_recv
; Out: C = 1 and A = the op of the next response / event of this session, copied to lk_rsp
; (+1 tag, +3 status, +4 length, +8 payload); C = 0 nothing waiting. Old sessions' are skipped.
.proc lk_recv
        LK_ENTER
        lda lk_ok
        beq none
        lda lk_epoch
        beq none
again:  lda f:LK_MB+LKMB_RSP_TAIL
        cmp f:LK_MB+LKMB_RSP_HEAD
        beq none
        sta lk_pos
        and lk_nmask
        xba
        lda #0
        rep #$20
        .a16
        clc
        adc lk_rspoff
        sta LKD_MBP
        sep #$20
        .a8
        lda #^LK_MB
        sta LKD_MBP+2
        rep #$20
        .a16
        ldy #LKS_LEN
        lda [LKD_MBP],y
        cmp #LK_MAX_PAYLOAD+1
        bcc :+
        lda #LK_MAX_PAYLOAD             ; a host may not say more; never copy past lk_rsp
:       pha
        clc
        adc #LKS_PAYLOAD+1
        and #$FFFE
        sta lk_cnt
        ldy #0
@copy:  lda [LKD_MBP],y
        sta lk_rsp,y
        iny
        iny
        cpy lk_cnt
        bcc @copy
        pla
        sta lk_rsp+LKS_LEN
        sep #$20
        .a8
        lda lk_pos
        inc a
        sta f:LK_MB+LKMB_RSP_TAIL       ; the slot is ours now: free it
        lda lk_rsp+LKS_EPOCH
        cmp lk_epoch
        bne again                       ; a session before this one: drop it
        lda lk_rsp+LKS_OP
        LK_LEAVE_SEC
none:   lda #0
        LK_LEAVE_CLC
.endproc

; ------------------------------------------------------------------ request helpers
; Each builds lk_req and sends it with a fresh tag (A = the tag, C = 1) or fails (C = 0).

; internal: A = op. Starts lk_req: op, new tag, length 0.
begin_i:
        .a8
        sta lk_req+LKS_OP
        jsr newtag_i
        sta lk_req+LKS_TAG
        stz lk_req+LKS_LEN
        stz lk_req+LKS_LEN+1
        rts

; internal: copies lk_len bytes from [lk_ptr] to lk_req+X; X ends past them.
cpptr_i:
        .a8
        .i16
        lda lk_len
        sta lk_cnt
        stz lk_cnt+1
        ldy #0
@l:     cpy lk_cnt
        bcs @d
        lda [LKD_PTR],y
        sta lk_req,x
        inx
        iny
        bra @l
@d:     rts

; internal: length = X - 8, send, return.
finish_i:
        .a8
        .i16
        rep #$20
        .a16
        txa
        sec
        sbc #LKS_PAYLOAD
        sta lk_req+LKS_LEN
        sep #$20
        .a8
        jmp send_i

.macro LK_FINISH
        ldx #LKS_PAYLOAD
.endmacro

.macro LK_DONE
        jsr finish_i
        bcc :+
        lda lk_req+LKS_TAG
        LK_LEAVE_SEC
:       lda #0
        LK_LEAVE_CLC
.endmacro

; lk_time / lk_status / lk_identity: no arguments.
.proc lk_time
        LK_ENTER
        lda #LK_OP_TIME
        jsr begin_i
        LK_FINISH
        LK_DONE
.endproc

.proc lk_status
        LK_ENTER
        lda #LK_OP_STATUS
        jsr begin_i
        LK_FINISH
        LK_DONE
.endproc

.proc lk_identity
        LK_ENTER
        lda #LK_OP_IDENTITY
        jsr begin_i
        LK_FINISH
        LK_DONE
.endproc

; lk_led: A = mode (0 normal, 1 solid, 2 blink, 3 pulse), X = duration in ms,
; lk_arg+0/+1/+2 = red, green, blue. Sent fire-and-forget (tag 0): only a failure answers.
.proc lk_led
        LK_ENTER
        pha
        rep #$10
        phx
        lda #LK_OP_LED
        jsr begin_i
        stz lk_req+LKS_TAG
        plx
        stx lk_req+LKS_PAYLOAD+4
        pla
        sta lk_req+LKS_PAYLOAD+0
        lda lk_arg+0
        sta lk_req+LKS_PAYLOAD+1
        lda lk_arg+1
        sta lk_req+LKS_PAYLOAD+2
        lda lk_arg+2
        sta lk_req+LKS_PAYLOAD+3
        ldx #LKS_PAYLOAD+6
        jsr finish_i
        bcc :+
        lda #0
        LK_LEAVE_SEC
:       lda #0
        LK_LEAVE_CLC
.endproc

; lk_kv_get: A = scope (0 player, 1 game), key at lk_ptr/lk_len, X = bulk offset, Y = bulk max
; (0 = answer inline, up to 240 bytes).
.proc lk_kv_get
        LK_ENTER
        pha
        rep #$10
        phx
        phy
        lda #LK_OP_KV_GET
        jsr begin_i
        ply
        sty lk_req+LKS_PAYLOAD+4
        plx
        stx lk_req+LKS_PAYLOAD+2
        pla
        sta lk_req+LKS_PAYLOAD+0
        lda lk_len
        sta lk_req+LKS_PAYLOAD+1
        ldx #LKS_PAYLOAD+6
        jsr cpptr_i
        LK_DONE
.endproc

; lk_kv_put: key at lk_ptr/lk_len, value length in lk_vlen; X = bulk offset of the value, or
; $FFFF = inline (the value is copied from lk_vptr; at most 238 - key length bytes);
; lk_arg+0..3 = if-version (0 = unconditional). Player scope.
.proc lk_kv_put
        LK_ENTER
        rep #$10
        phx
        lda #LK_OP_KV_PUT
        jsr begin_i
        plx
        stx lk_req+LKS_PAYLOAD+2
        stz lk_req+LKS_PAYLOAD+0
        lda lk_len
        sta lk_req+LKS_PAYLOAD+1
        rep #$20
        .a16
        lda lk_vlen
        sta lk_req+LKS_PAYLOAD+4
        lda lk_arg+0
        sta lk_req+LKS_PAYLOAD+6
        lda lk_arg+2
        sta lk_req+LKS_PAYLOAD+8
        sep #$20
        .a8
        ldx #LKS_PAYLOAD+10
        jsr cpptr_i
        rep #$20
        .a16
        lda lk_req+LKS_PAYLOAD+2
        cmp #$FFFF
        sep #$20
        .a8
        bne done
        ldy #0                          ; inline: the value follows the key
@v:     cpy lk_vlen
        bcs done
        cpx #LKS_PAYLOAD+LK_MAX_PAYLOAD
        bcs done                        ; too long: send_i refuses it by its length
        lda [LKD_VPTR],y
        sta lk_req,x
        inx
        iny
        bra @v
done:   LK_DONE
.endproc

; lk_kv_del: A = scope (0), key at lk_ptr/lk_len.
.proc lk_kv_del
        LK_ENTER
        pha
        lda #LK_OP_KV_DEL
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+0
        lda lk_len
        sta lk_req+LKS_PAYLOAD+1
        rep #$10
        ldx #LKS_PAYLOAD+2
        jsr cpptr_i
        LK_DONE
.endproc

; lk_score_post: A = board, lk_arg+0..3 = score (u32), extra bytes at lk_ptr/lk_len (0-32).
.proc lk_score_post
        LK_ENTER
        pha
        lda #LK_OP_SCORE_POST
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+0
        lda lk_len
        sta lk_req+LKS_PAYLOAD+1
        rep #$20
        .a16
        lda lk_arg+0
        sta lk_req+LKS_PAYLOAD+2
        lda lk_arg+2
        sta lk_req+LKS_PAYLOAD+4
        sep #$20
        .a8
        rep #$10
        ldx #LKS_PAYLOAD+6
        jsr cpptr_i
        LK_DONE
.endproc

; lk_score_top: A = board, X = count (1-10), Y = first rank - 1.
.proc lk_score_top
        LK_ENTER
        pha
        rep #$10
        phx
        phy
        lda #LK_OP_SCORE_TOP
        jsr begin_i
        ply
        sty lk_req+LKS_PAYLOAD+2
        plx
        txa
        sta lk_req+LKS_PAYLOAD+1
        pla
        sta lk_req+LKS_PAYLOAD+0
        ldx #LKS_PAYLOAD+4
        LK_DONE
.endproc

; lk_score_me: A = board.
.proc lk_score_me
        LK_ENTER
        pha
        lda #LK_OP_SCORE_ME
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+0
        rep #$10
        ldx #LKS_PAYLOAD+1
        LK_DONE
.endproc

; ---- FETCH (SPEC 1A, 8.8): content from a URL, read in pieces
; lk_fetch_open: url at lk_ptr/lk_len; A = open flags (LK_FO_RESUME / LK_FO_COND); the etag (0-64
; bytes, for RESUME's If-Range or COND's If-None-Match) at lk_vptr, its length in lk_vlen (0 = none);
; lk_arg+0..3 = the resume offset; lk_arg+9 = method (LK_FM_GET / LK_FM_POST) and for a POST
; lk_arg+4..5 = body bulk offset, +6..7 = body length, +8 = content type.
; The answer (op LK_OP_FETCH_OPEN | LK_RSP): +8 stream id, +9 flags, +10 HTTP status, +12 total,
; +16 first offset, +20 etag length + etag, then content type length + type.
.proc lk_fetch_open
        LK_ENTER
        pha
        lda #LK_OP_FETCH_OPEN
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+1
        lda lk_arg+9
        sta lk_req+LKS_PAYLOAD+0
        rep #$20
        .a16
        lda lk_arg+0
        sta lk_req+LKS_PAYLOAD+2
        lda lk_arg+2
        sta lk_req+LKS_PAYLOAD+4
        lda lk_arg+4
        sta lk_req+LKS_PAYLOAD+6
        lda lk_arg+6
        sta lk_req+LKS_PAYLOAD+8
        sep #$20
        .a8
        lda lk_arg+8
        sta lk_req+LKS_PAYLOAD+10
        lda lk_vlen
        cmp #65
        bcc :+
        lda #0                          ; an etag over 64 bytes: none
:       sta lk_req+LKS_PAYLOAD+11
        lda lk_len
        sta lk_req+LKS_PAYLOAD+12
        clc
        adc lk_req+LKS_PAYLOAD+11
        bcs nofit
        cmp #LK_MAX_PAYLOAD-13+1        ; 13 + etag + url must fit the slot
        bcs nofit
        ldx #LKS_PAYLOAD+13
        ldy #0                          ; the etag
@e:     tya
        cmp lk_req+LKS_PAYLOAD+11
        bcs @u
        lda [LKD_VPTR],y
        sta lk_req,x
        inx
        iny
        bra @e
@u:     jsr cpptr_i                     ; the url
        LK_DONE
nofit:  lda #0
        LK_LEAVE_CLC
.endproc

; lk_fetch_read: A = stream, X = bulk offset, Y = max bytes (1-32768). The answer (op
; LK_OP_FETCH_READ | LK_RSP): +8 offset (u32), +12 bytes written (u16), +14 flags (LK_FD_EOF),
; +16 bytes so far (u32), +20 the bulk offset this read named (u16); the bytes are at LK_BULK + it.
; Up to LK_FETCH_DEPTH reads of one stream may be in flight, each on its own range: they are
; answered in the order sent (a double or triple buffer keeps the Link busy while the game copies).
.proc lk_fetch_read
        LK_ENTER
        pha
        rep #$10
        phx
        phy
        lda #LK_OP_FETCH_READ
        jsr begin_i
        ply
        sty lk_req+LKS_PAYLOAD+4
        plx
        stx lk_req+LKS_PAYLOAD+2
        pla
        sta lk_req+LKS_PAYLOAD+0
        stz lk_req+LKS_PAYLOAD+1
        ldx #LKS_PAYLOAD+6
        LK_DONE
.endproc

; lk_fetch_close: A = stream.
.proc lk_fetch_close
        LK_ENTER
        pha
        lda #LK_OP_FETCH_CLOSE
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+0
        rep #$10
        ldx #LKS_PAYLOAD+1
        LK_DONE
.endproc

; ---- FILES (SPEC 8.12): the game's own folder on the SD card, /sd2snes/sdk/<app_id>/. A name is
; 1-32 characters of [A-Za-z0-9._-], not starting with '.' (the host answers E_BADREQ otherwise).

; lk_file_fetch: a URL straight into a file, with the conventions of lk_fetch_open: the url at
; lk_ptr/lk_len, A = flags (LK_FO_RESUME: continue the file's unfinished download; LK_FO_COND:
; If-None-Match), the etag at lk_vptr/lk_vlen (0 = none); the file's name: a far pointer at
; lk_arg+0..2 and its length at lk_arg+3. C = 0 also when 5 + name + etag + url is over 248 bytes.
; While it runs, events LK_EV_FILE_PROGRESS: +8 this request's tag, +12 bytes in the file (u32),
; +16 the total (u32, 0 = not known). The answer (op LK_OP_FILE_FETCH | LK_RSP): +8 HTTP status,
; +10 the file's size (u32), +14 flags (LK_FR_NOT_MODIFIED / _PROXY / _PARTIAL), +15 etag length, +16 etag.
.proc lk_file_fetch
        LK_ENTER
        pha
        lda #LK_OP_FILE_FETCH
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+1
        stz lk_req+LKS_PAYLOAD+0        ; GET
        lda lk_arg+3
        sta lk_req+LKS_PAYLOAD+2
        lda lk_vlen
        cmp #65
        bcc :+
        lda #0                          ; an etag over 64 bytes: none
:       sta lk_req+LKS_PAYLOAD+3
        lda lk_len
        sta lk_req+LKS_PAYLOAD+4
        rep #$20                        ; 5 + name + etag + url must fit the slot
        .a16
        lda lk_req+LKS_PAYLOAD+2
        and #$00FF
        sta lk_cnt
        lda lk_req+LKS_PAYLOAD+3
        and #$00FF
        clc
        adc lk_cnt
        sta lk_cnt
        lda lk_req+LKS_PAYLOAD+4
        and #$00FF
        clc
        adc lk_cnt
        cmp #LK_MAX_PAYLOAD-5+1
        sep #$20
        .a8
        bcs nofit
        ldx #LKS_PAYLOAD+5
        ldy #0                          ; the name
@n:     tya
        cmp lk_req+LKS_PAYLOAD+2
        bcs @e0
        lda [LKD_ARG],y
        sta lk_req,x
        inx
        iny
        bra @n
@e0:    ldy #0                          ; the etag
@e:     tya
        cmp lk_req+LKS_PAYLOAD+3
        bcs @u
        lda [LKD_VPTR],y
        sta lk_req,x
        inx
        iny
        bra @e
@u:     jsr cpptr_i                     ; the url
        LK_DONE
nofit:  lda #0
        LK_LEAVE_CLC
.endproc

; lk_file_list: X = the index of the first entry (0 = from the start). The answer: +8 n, +9 total
; files (u16), then n entries {u8 name length, name, u32 size} from +11.
.proc lk_file_list
        LK_ENTER
        rep #$10
        phx
        lda #LK_OP_FILE_LIST
        jsr begin_i
        plx
        stx lk_req+LKS_PAYLOAD+0
        ldx #LKS_PAYLOAD+2
        LK_DONE
.endproc

; lk_file_read: the name at lk_ptr/lk_len, lk_arg+0..3 = the offset in the file (u32), X = bulk
; offset, Y = max bytes (1-32768). The answer: +8 offset (u32), +12 bytes written (u16), +14 flags
; (LK_FD_EOF), +16 the file's size (u32), +20 the bulk offset (u16); the bytes are at LK_BULK + it.
.proc lk_file_read
        LK_ENTER
        rep #$10
        phx
        phy
        lda #LK_OP_FILE_READ
        jsr begin_i
        ply
        sty lk_req+LKS_PAYLOAD+7
        plx
        stx lk_req+LKS_PAYLOAD+5
        lda lk_len
        cmp #LK_FILE_NAME_MAX+1
        bcs no
        sta lk_req+LKS_PAYLOAD+0
        rep #$20
        .a16
        lda lk_arg+0
        sta lk_req+LKS_PAYLOAD+1
        lda lk_arg+2
        sta lk_req+LKS_PAYLOAD+3
        sep #$20
        .a8
        ldx #LKS_PAYLOAD+9
        jsr cpptr_i
        LK_DONE
no:     lda #0
        LK_LEAVE_CLC
.endproc

; lk_file_delete: the name at lk_ptr/lk_len (also drops an unfinished download of it). The answer
; is empty; status LK_E_NOTFOUND when there was no such file.
.proc lk_file_delete
        LK_ENTER
        lda #LK_OP_FILE_DELETE
        jsr begin_i
        lda lk_len
        cmp #LK_FILE_NAME_MAX+1
        bcs no
        sta lk_req+LKS_PAYLOAD+0
        rep #$10
        ldx #LKS_PAYLOAD+1
        jsr cpptr_i
        LK_DONE
no:     lda #0
        LK_LEAVE_CLC
.endproc

; lk_file_space: no arguments. The answer: +8 the card's free space in KB (u32, $FFFFFFFF = not
; known now), +12 bytes in this game's folder (u32), +16 files (u16).
.proc lk_file_space
        LK_ENTER
        lda #LK_OP_FILE_SPACE
        jsr begin_i
        rep #$10
        LK_FINISH
        LK_DONE
.endproc

; lk_presence: text at lk_ptr/lk_len (0-64; 0 clears). Fire-and-forget.
.proc lk_presence
        LK_ENTER
        lda #LK_OP_PRESENCE
        jsr begin_i
        stz lk_req+LKS_TAG
        lda lk_len
        sta lk_req+LKS_PAYLOAD+0
        rep #$10
        ldx #LKS_PAYLOAD+1
        jsr cpptr_i
        jsr finish_i
        lda #0
        bcc :+
        LK_LEAVE_SEC
:       LK_LEAVE_CLC
.endproc

.proc lk_room_create
        LK_ENTER
        lda #LK_OP_ROOM_CREATE
        jsr begin_i
        rep #$10
        LK_FINISH
        LK_DONE
.endproc

; lk_room_join: the 6-character code at lk_ptr.
.proc lk_room_join
        LK_ENTER
        lda #LK_OP_ROOM_JOIN
        jsr begin_i
        lda #6
        sta lk_len
        rep #$10
        ldx #LKS_PAYLOAD
        jsr cpptr_i
        LK_DONE
.endproc

.proc lk_room_leave
        LK_ENTER
        lda #LK_OP_ROOM_LEAVE
        jsr begin_i
        rep #$10
        LK_FINISH
        LK_DONE
.endproc

; lk_peer_send: A = channel, data at lk_ptr/lk_len (1-200). Fire-and-forget.
.proc lk_peer_send
        LK_ENTER
        pha
        lda #LK_OP_PEER_SEND
        jsr begin_i
        stz lk_req+LKS_TAG
        pla
        sta lk_req+LKS_PAYLOAD+0
        rep #$10
        ldx #LKS_PAYLOAD+1
        jsr cpptr_i
        jsr finish_i
        lda #0
        bcc :+
        LK_LEAVE_SEC
:       LK_LEAVE_CLC
.endproc

.proc lk_sock_open
        LK_ENTER
        pha
        lda #LK_OP_SOCK_OPEN
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+0
        stz lk_req+LKS_PAYLOAD+1
        lda lk_len
        sta lk_req+LKS_PAYLOAD+2
        rep #$10
        ldx #LKS_PAYLOAD+3
        jsr cpptr_i
        LK_DONE
.endproc

.proc lk_sock_send
        LK_ENTER
        pha
        lda #LK_OP_SOCK_SEND
        jsr begin_i
        stz lk_req+LKS_TAG
        pla
        sta lk_req+LKS_PAYLOAD+0
        stz lk_req+LKS_PAYLOAD+1
        rep #$10
        ldx #LKS_PAYLOAD+2
        jsr cpptr_i
        jsr finish_i
        lda #0
        bcc :+
        LK_LEAVE_SEC
:       LK_LEAVE_CLC
.endproc

.proc lk_sock_send_bulk
        LK_ENTER
        pha
        rep #$10
        phx
        phy
        lda #LK_OP_SOCK_SEND
        jsr begin_i
        ply
        sty lk_req+LKS_PAYLOAD+4
        plx
        stx lk_req+LKS_PAYLOAD+2
        pla
        sta lk_req+LKS_PAYLOAD+0
        lda #LK_SKS_BULK
        sta lk_req+LKS_PAYLOAD+1
        ldx #LKS_PAYLOAD+6
        LK_DONE
.endproc

.proc lk_sock_recv
        LK_ENTER
        pha
        rep #$10
        phx
        phy
        lda #LK_OP_SOCK_RECV
        jsr begin_i
        ply
        sty lk_req+LKS_PAYLOAD+4
        plx
        stx lk_req+LKS_PAYLOAD+2
        pla
        sta lk_req+LKS_PAYLOAD+0
        stz lk_req+LKS_PAYLOAD+1
        ldx #LKS_PAYLOAD+6
        LK_DONE
.endproc

.proc lk_sock_close
        LK_ENTER
        pha
        lda #LK_OP_SOCK_CLOSE
        jsr begin_i
        pla
        sta lk_req+LKS_PAYLOAD+0
        rep #$10
        ldx #LKS_PAYLOAD+1
        LK_DONE
.endproc

; ------------------------------------------------------------------ the bulk area by DMA (SPEC 6.4)
; lk_bulk_dma: copies a piece of the bulk area to WRAM with one DMA. X = bulk offset, Y = length
; (1-65535; 0 copies nothing), both 16-bit; lk_arg+0..2 = the destination, a WRAM address
; ($7E0000-$7FFFFF). lk_bulk_vram: the same to VRAM, lk_arg+0..1 = the VRAM word address, Y even;
; it sets VMAIN ($2115) to $80; call it in vblank or forced blank. Both use DMA channel LK_DMA_CH
; (7 unless the game defines another, -D LK_DMA_CH=n) and stop the CPU while it runs: 8 master
; clocks a byte, a 16 KB piece in ~0.37 of a frame (vs. several frames for a CPU loop). The
; range must be one the game owns (no request pending on it). In emulator mode the bulk area is
; WRAM, which a DMA cannot copy to WRAM: lk_bulk_dma uses MVN there (7 cycles a byte).
.ifndef LK_DMA_CH
LK_DMA_CH = 7
.endif
LKDMA = $004300 + LK_DMA_CH * $10

.proc lk_bulk_dma
        LK_ENTER
        cpy #0
        beq done
.if ::LK_EMU
        rep #$30
        .a16
        txa
        clc
        adc #.loword(LK_BULK)
        tax                             ; the source
        dey
        phy                             ; length - 1
        ldy lk_arg                      ; the destination
        lda lk_arg+2
        and #$00FF
        cmp #$007F
        beq hi
        pla
        mvn #^LK_BULK, #$7E
        bra moved
hi:     pla
        mvn #^LK_BULK, #$7F
moved:  sep #$20
        .a8
.else
        lda lk_arg+0
        sta f:$002181                   ; WMADD
        lda lk_arg+1
        sta f:$002182
        lda lk_arg+2
        and #$01
        sta f:$002183
        lda #$00                        ; A to B, one register, the source increments
        sta f:LKDMA+0
        lda #$80                        ; WMDATA ($2180)
        sta f:LKDMA+1
        jsr dma_go
.endif
done:   lda #0
        LK_LEAVE_SEC
.endproc

.proc lk_bulk_vram
        LK_ENTER
        cpy #0
        beq done
        lda #$80
        sta f:$002115                   ; VMAIN: +1 word after the high byte
        rep #$20
        .a16
        lda lk_arg
        sta f:$002116                   ; VMADD
        sep #$20
        .a8
        lda #$01                        ; A to B, two registers ($2118/$2119)
        sta f:LKDMA+0
        lda #$18
        sta f:LKDMA+1
        jsr dma_go
done:   lda #0
        LK_LEAVE_SEC
.endproc

; internal: A8 I16; X = bulk offset, Y = length; the channel's A and B are set
dma_go:
        .a8
        rep #$20
        .a16
        txa
        clc
        adc #.loword(LK_BULK)
        sta f:LKDMA+2
        tya
        sta f:LKDMA+5
        sep #$20
        .a8
        lda #^LK_BULK
        sta f:LKDMA+4
        lda #1 << LK_DMA_CH
        sta f:$00420B
        rts

; ------------------------------------------------------------------ readable errors
; lk_errtext: A = a status (LK_OK..LK_E_INTERNAL). Out: lk_ptr = a far pointer to a NUL-terminated
; upper-case text (at most 17 characters) saying it to a player.
.proc lk_errtext
        LK_ENTER
        cmp #16
        bcc :+
        lda #15
:       rep #$20
        .a16
        and #$000F
        asl a
        tax
        lda f:errtab,x
        sta lk_ptr
        sep #$20
        .a8
        lda #^errtab
        sta lk_ptr+2
        lda #0
        LK_LEAVE_SEC
.endproc

errtab: .word e0, e1, e2, e3, e4, e5, e6, e7, e8, e9, e10, e11, e12, e13, e14, e15
e0:  .byte "OK", 0
e1:  .byte "NOT SUPPORTED", 0
e2:  .byte "BAD REQUEST", 0
e3:  .byte "NOT ALLOWED", 0
e4:  .byte "NO INTERNET", 0
e5:  .byte "BUSY", 0
e6:  .byte "TOO MANY, WAIT", 0
e7:  .byte "QUOTA USED UP", 0
e8:  .byte "NOT FOUND", 0
e9:  .byte "TOO BIG", 0
e10: .byte "TIMED OUT", 0
e11: .byte "NETWORK ERROR", 0
e12: .byte "URL NOT ALLOWED", 0
e13: .byte "CHANGED MEANWHILE", 0
e14: .byte "BAD BUFFER", 0
e15: .byte "INTERNAL ERROR", 0

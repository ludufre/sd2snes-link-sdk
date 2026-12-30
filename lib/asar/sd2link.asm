; sd2link.asm -- sd2snes+ Link SDK v1: the game library (asar 1.8+)
; SPDX-License-Identifier: MIT
; Copyright (c) 2026 Luan Freitas (@ludufre).
;
; The same routines as lib/ca65/sd2link.s (see there and SPEC.md): JSL in, RTL out, the caller's
; P / DBR / D kept, results in the carry and in A (zero-extended to 16 bits).
;
; Before `incsrc sd2link.asm`, define:
;   !LK_RAM = $1000        ; 560 bytes of WRAM inside $0000-$1FFF (used as direct page)
;   !LK_EMU = 0            ; 1 = emulator mode: the mailbox in WRAM $7F0000, no IDREG (SPEC 14)
; The routines go wherever the assembler is when the file is included (one bank).

if not(defined("LK_EMU"))
    !LK_EMU = 0
endif
if not(defined("LK_RAM"))
    error "define !LK_RAM (560 bytes of WRAM in $0000-$1FFF) before including sd2link.asm"
endif

incsrc "sd2link_defs.asm"

; ---- RAM (offsets from !LK_RAM; the first three pointers are direct-page cells)
!lk_ptr     = !LK_RAM+0         ; far pointer to a string argument
!lk_mbp     = !LK_RAM+3         ; internal: far pointer to the slot being copied
!lk_vptr    = !LK_RAM+6         ; far pointer to a value (lk_kv_put inline)
!lk_len     = !LK_RAM+9
!lk_vlen    = !LK_RAM+10        ; 2 bytes
!lk_arg     = !LK_RAM+12        ; 16 bytes
!lk_ok      = !LK_RAM+28
!lk_sdkstat = !LK_RAM+29
!lk_epoch   = !LK_RAM+30
!lk_tag     = !LK_RAM+31
!lk_hb      = !LK_RAM+32
!lk_hbage   = !LK_RAM+33        ; 2
!lk_nslots  = !LK_RAM+35
!lk_nmask   = !LK_RAM+36
!lk_reqoff  = !LK_RAM+37        ; 2
!lk_rspoff  = !LK_RAM+39        ; 2
!lk_cnt     = !LK_RAM+41        ; 2
!lk_pos     = !LK_RAM+43
!lk_req     = !LK_RAM+48        ; 256: the request being built
!lk_rsp     = !LK_RAM+304       ; 256: the last response
!LK_RAM_SIZE = 560
!DP_PTR  = $00
!DP_MBP  = $03
!DP_VPTR = $06
!DP_ARG  = $0C                  ; lk_arg: lk_file_fetch's name pointer is read through it

macro lk_enter()
    php
    phb
    phd
    rep #$30
    pha
    pea.w !LK_RAM
    pld
    sep #$20
    lda.b #$7E
    pha
    plb
    rep #$20
    pla
    sep #$20
endmacro

macro lk_leave_sec()
    rep #$20
    and.w #$00FF
    pld
    plb
    plp
    sec
    rtl
endmacro

macro lk_leave_clc()
    rep #$20
    and.w #$00FF
    pld
    plb
    plp
    clc
    rtl
endmacro

; ------------------------------------------------------------------ lk_detect
lk_detect:
    %lk_enter()
    stz.w !lk_ok
    stz.w !lk_epoch
if !LK_EMU
    lda.b #!LK_SDK_OPEN
    sta.w !lk_sdkstat
else
    lda.b #!LK_SDK_NOT_SD2SNES
    sta.w !lk_sdkstat
    lda.l !LK_IDREG+0
    cmp.b #!LK_IDREG_MAGIC
    beq +
    jmp .fail
+   lda.l !LK_IDREG+1
    cmp.b #!LK_IDREG_MAGIC^$FF
    beq +
    jmp .fail
+   stz.w !lk_sdkstat
    lda.l !LK_IDREG+2
    cmp.b #3
    bcs +
    jmp .fail
+   lda.l !LK_IDREG+5
    sta.w !lk_sdkstat
    cmp.b #!LK_SDK_OPEN
    beq +
    jmp .fail
+   lda.l !LK_IDREG+3
    and.b #!LK_IDREG_CAP_SDK
    bne +
    jmp .fail
+   lda.l !LK_IDREG+6
    cmp.b #!LK_MB>>16
    beq +
    jmp .fail
+
endif
    lda.l !LK_MB+!LKMB_MAGIC+0
    cmp.b #'L'
    bne .bad
    lda.l !LK_MB+!LKMB_MAGIC+1
    cmp.b #'K'
    bne .bad
    lda.l !LK_MB+!LKMB_MAGIC+2
    cmp.b #'M'
    bne .bad
    lda.l !LK_MB+!LKMB_MAGIC+3
    cmp.b #'B'
    bne .bad
    lda.l !LK_MB+!LKMB_VERSION
    cmp.b #1
    bne .bad
    lda.l !LK_MB+!LKMB_NSLOTS
    beq .bad
    bmi .bad
    sta.w !lk_nslots
    dec
    and.w !lk_nslots
    bne .bad
    lda.w !lk_nslots
    dec
    sta.w !lk_nmask
    lda.b #1
    sta.w !lk_ok
    lda.b #!LK_SDK_OPEN
    %lk_leave_sec()
.bad
    lda.b #!LK_SDK_DENIED
    sta.w !lk_sdkstat
.fail
    lda.w !lk_sdkstat
    %lk_leave_clc()

; ------------------------------------------------------------------ lk_open
lk_open:
    %lk_enter()
    lda.w !lk_ok
    beq .no
    rep #$20
    lda.l !LK_MB+!LKMB_REQOFF
    sta.w !lk_reqoff
    lda.l !LK_MB+!LKMB_RSPOFF
    sta.w !lk_rspoff
    stz.w !lk_hbage
    sep #$20
    lda.l !LK_MB+!LKMB_RSP_HEAD
    sta.l !LK_MB+!LKMB_RSP_TAIL
    lda.l !LK_MB+!LKMB_GAME_EPOCH
    inc
    bne +
    inc
+   sta.w !lk_epoch
    sta.l !LK_MB+!LKMB_GAME_EPOCH
    lda.l !LK_MB+!LKMB_HEARTBEAT
    sta.w !lk_hb
    lda.b #!LK_OP_HELLO
    sta.w !lk_req+!LKS_OP
    lda.b #!LK_TAG_HELLO
    sta.w !lk_req+!LKS_TAG
    lda.b #!LK_LIB_MAJOR
    sta.w !lk_req+!LKS_PAYLOAD+0
    lda.b #!LK_LIB_MINOR
    sta.w !lk_req+!LKS_PAYLOAD+1
    stz.w !lk_req+!LKS_PAYLOAD+2
    stz.w !lk_req+!LKS_PAYLOAD+3
    rep #$20
    lda.w #4
    sta.w !lk_req+!LKS_LEN
    sep #$20
    jsr lk_send_i
    bcc .no
    lda.b #!LK_TAG_HELLO
    %lk_leave_sec()
.no
    lda.b #0
    %lk_leave_clc()

; ------------------------------------------------------------------ lk_poll
lk_poll:
    %lk_enter()
    lda.w !lk_ok
    beq .dead0
    lda.l !LK_MB+!LKMB_HEARTBEAT
    cmp.w !lk_hb
    beq .same
    sta.w !lk_hb
    stz.w !lk_hbage
    stz.w !lk_hbage+1
    bra .check
.same
    rep #$20
    lda.w !lk_hbage
    inc
    beq +
    sta.w !lk_hbage
+   sep #$20
.check
    lda.l !LK_MB+!LKMB_STATE
    beq .dead
    rep #$20
    lda.w !lk_hbage
    cmp.w #!LK_STALE_FRAMES
    sep #$20
    bcs .stale
    lda.l !LK_MB+!LKMB_STATE
    %lk_leave_sec()
.stale
    lda.l !LK_MB+!LKMB_STATE
.dead
    %lk_leave_clc()
.dead0
    lda.b #0
    %lk_leave_clc()

; ------------------------------------------------------------------ lk_newtag
lk_newtag:
    %lk_enter()
    jsr lk_newtag_i
    %lk_leave_sec()

lk_newtag_i:
    lda.w !lk_tag
    inc
    cmp.b #$FE
    bcc +
    lda.b #1
+   sta.w !lk_tag
    rts

; ------------------------------------------------------------------ lk_send
lk_send:
    %lk_enter()
    jsr lk_send_i
    bcc .no
    lda.w !lk_req+!LKS_TAG
    %lk_leave_sec()
.no
    lda.b #0
    %lk_leave_clc()

; internal: A8 I16, DBR $7E, D = !LK_RAM. C = 1 sent.
lk_send_i:
    lda.w !lk_ok
    beq .no
    lda.w !lk_epoch
    beq .no
    lda.l !LK_MB+!LKMB_REQ_HEAD
    sta.w !lk_pos
    sec
    sbc.l !LK_MB+!LKMB_REQ_TAIL
    cmp.w !lk_nslots
    bcs .no
    lda.w !lk_epoch
    sta.w !lk_req+!LKS_EPOCH
    stz.w !lk_req+!LKS_STATUS
    stz.w !lk_req+6
    stz.w !lk_req+7
    lda.w !lk_pos
    and.w !lk_nmask
    xba
    lda.b #0
    rep #$20
    clc
    adc.w !lk_reqoff
    sta.b !DP_MBP
    lda.w !lk_req+!LKS_LEN
    cmp.w #!LK_MAX_PAYLOAD+1
    bcs .no16
    clc
    adc.w #!LKS_PAYLOAD+1
    and.w #$FFFE
    sta.w !lk_cnt
    sep #$20
    lda.b #!LK_MB>>16
    sta.b !DP_MBP+2
    rep #$20
    ldy.w #0
-   lda.w !lk_req,y
    sta [!DP_MBP],y
    iny
    iny
    cpy.w !lk_cnt
    bcc -
    sep #$20
    lda.w !lk_pos
    inc
    sta.l !LK_MB+!LKMB_REQ_HEAD
    sec
    rts
.no16
    sep #$20
.no
    clc
    rts

; ------------------------------------------------------------------ lk_recv
lk_recv:
    %lk_enter()
    lda.w !lk_ok
    bne +
    jmp .none
+   lda.w !lk_epoch
    bne .again
    jmp .none
.again
    lda.l !LK_MB+!LKMB_RSP_TAIL
    cmp.l !LK_MB+!LKMB_RSP_HEAD
    bne +
    jmp .none
+   sta.w !lk_pos
    and.w !lk_nmask
    xba
    lda.b #0
    rep #$20
    clc
    adc.w !lk_rspoff
    sta.b !DP_MBP
    sep #$20
    lda.b #!LK_MB>>16
    sta.b !DP_MBP+2
    rep #$20
    ldy.w #!LKS_LEN
    lda [!DP_MBP],y
    cmp.w #!LK_MAX_PAYLOAD+1
    bcc +
    lda.w #!LK_MAX_PAYLOAD
+   pha
    clc
    adc.w #!LKS_PAYLOAD+1
    and.w #$FFFE
    sta.w !lk_cnt
    ldy.w #0
-   lda [!DP_MBP],y
    sta.w !lk_rsp,y
    iny
    iny
    cpy.w !lk_cnt
    bcc -
    pla
    sta.w !lk_rsp+!LKS_LEN
    sep #$20
    lda.w !lk_pos
    inc
    sta.l !LK_MB+!LKMB_RSP_TAIL
    lda.w !lk_rsp+!LKS_EPOCH
    cmp.w !lk_epoch
    bne .again
    lda.w !lk_rsp+!LKS_OP
    %lk_leave_sec()
.none
    lda.b #0
    %lk_leave_clc()

; ------------------------------------------------------------------ request helpers
lk_begin_i:                     ; A = op
    sta.w !lk_req+!LKS_OP
    jsr lk_newtag_i
    sta.w !lk_req+!LKS_TAG
    stz.w !lk_req+!LKS_LEN
    stz.w !lk_req+!LKS_LEN+1
    rts

lk_cpptr_i:                     ; lk_len bytes [lk_ptr] -> lk_req+X
    lda.w !lk_len
    sta.w !lk_cnt
    stz.w !lk_cnt+1
    ldy.w #0
-   cpy.w !lk_cnt
    bcs +
    lda [!DP_PTR],y
    sta.w !lk_req,x
    inx
    iny
    bra -
+   rts

lk_finish_i:                    ; length = X - 8, send
    rep #$20
    txa
    sec
    sbc.w #!LKS_PAYLOAD
    sta.w !lk_req+!LKS_LEN
    sep #$20
    jmp lk_send_i

macro lk_done()
    jsr lk_finish_i
    bcc ?no
    lda.w !lk_req+!LKS_TAG
    %lk_leave_sec()
?no:
    lda.b #0
    %lk_leave_clc()
endmacro

lk_time:
    %lk_enter()
    lda.b #!LK_OP_TIME
    jsr lk_begin_i
    ldx.w #!LKS_PAYLOAD
    %lk_done()

lk_status:
    %lk_enter()
    lda.b #!LK_OP_STATUS
    jsr lk_begin_i
    ldx.w #!LKS_PAYLOAD
    %lk_done()

lk_identity:
    %lk_enter()
    lda.b #!LK_OP_IDENTITY
    jsr lk_begin_i
    ldx.w #!LKS_PAYLOAD
    %lk_done()

; A = mode, X = duration in ms, !lk_arg+0..2 = r, g, b. Fire-and-forget.
lk_led:
    %lk_enter()
    pha
    phx
    lda.b #!LK_OP_LED
    jsr lk_begin_i
    stz.w !lk_req+!LKS_TAG
    plx
    stx.w !lk_req+!LKS_PAYLOAD+4
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    lda.w !lk_arg+0
    sta.w !lk_req+!LKS_PAYLOAD+1
    lda.w !lk_arg+1
    sta.w !lk_req+!LKS_PAYLOAD+2
    lda.w !lk_arg+2
    sta.w !lk_req+!LKS_PAYLOAD+3
    ldx.w #!LKS_PAYLOAD+6
    jsr lk_finish_i
    lda.b #0
    bcc +
    %lk_leave_sec()
+   %lk_leave_clc()

; A = scope, key at lk_ptr/lk_len, X = bulk offset, Y = bulk max (0 = inline)
lk_kv_get:
    %lk_enter()
    pha
    phx
    phy
    lda.b #!LK_OP_KV_GET
    jsr lk_begin_i
    ply
    sty.w !lk_req+!LKS_PAYLOAD+4
    plx
    stx.w !lk_req+!LKS_PAYLOAD+2
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+1
    ldx.w #!LKS_PAYLOAD+6
    jsr lk_cpptr_i
    %lk_done()

; key at lk_ptr/lk_len, value length lk_vlen, X = bulk offset or $FFFF (inline from lk_vptr),
; !lk_arg+0..3 = if-version
lk_kv_put:
    %lk_enter()
    phx
    lda.b #!LK_OP_KV_PUT
    jsr lk_begin_i
    plx
    stx.w !lk_req+!LKS_PAYLOAD+2
    stz.w !lk_req+!LKS_PAYLOAD+0
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+1
    rep #$20
    lda.w !lk_vlen
    sta.w !lk_req+!LKS_PAYLOAD+4
    lda.w !lk_arg+0
    sta.w !lk_req+!LKS_PAYLOAD+6
    lda.w !lk_arg+2
    sta.w !lk_req+!LKS_PAYLOAD+8
    sep #$20
    ldx.w #!LKS_PAYLOAD+10
    jsr lk_cpptr_i
    rep #$20
    lda.w !lk_req+!LKS_PAYLOAD+2
    cmp.w #$FFFF
    sep #$20
    bne .done
    ldy.w #0
-   cpy.w !lk_vlen
    bcs .done
    cpx.w #!LKS_PAYLOAD+!LK_MAX_PAYLOAD
    bcs .done
    lda [!DP_VPTR],y
    sta.w !lk_req,x
    inx
    iny
    bra -
.done
    %lk_done()

; A = scope (0), key at lk_ptr/lk_len
lk_kv_del:
    %lk_enter()
    pha
    lda.b #!LK_OP_KV_DEL
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+1
    ldx.w #!LKS_PAYLOAD+2
    jsr lk_cpptr_i
    %lk_done()

; A = board, !lk_arg+0..3 = score, extra at lk_ptr/lk_len
lk_score_post:
    %lk_enter()
    pha
    lda.b #!LK_OP_SCORE_POST
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+1
    rep #$20
    lda.w !lk_arg+0
    sta.w !lk_req+!LKS_PAYLOAD+2
    lda.w !lk_arg+2
    sta.w !lk_req+!LKS_PAYLOAD+4
    sep #$20
    ldx.w #!LKS_PAYLOAD+6
    jsr lk_cpptr_i
    %lk_done()

; A = board, X = count, Y = first rank - 1
lk_score_top:
    %lk_enter()
    pha
    phx
    phy
    lda.b #!LK_OP_SCORE_TOP
    jsr lk_begin_i
    ply
    sty.w !lk_req+!LKS_PAYLOAD+2
    plx
    txa
    sta.w !lk_req+!LKS_PAYLOAD+1
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+4
    %lk_done()

; A = board
lk_score_me:
    %lk_enter()
    pha
    lda.b #!LK_OP_SCORE_ME
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+1
    %lk_done()

; ---- FETCH (SPEC 1A, 8.8). lk_fetch_open: url at lk_ptr/lk_len, A = flags, etag at lk_vptr/lk_vlen,
; !lk_arg+0..3 = resume offset, +4..5 body offset, +6..7 body length, +8 content type, +9 method
lk_fetch_open:
    %lk_enter()
    pha
    lda.b #!LK_OP_FETCH_OPEN
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+1
    lda.w !lk_arg+9
    sta.w !lk_req+!LKS_PAYLOAD+0
    rep #$20
    lda.w !lk_arg+0
    sta.w !lk_req+!LKS_PAYLOAD+2
    lda.w !lk_arg+2
    sta.w !lk_req+!LKS_PAYLOAD+4
    lda.w !lk_arg+4
    sta.w !lk_req+!LKS_PAYLOAD+6
    lda.w !lk_arg+6
    sta.w !lk_req+!LKS_PAYLOAD+8
    sep #$20
    lda.w !lk_arg+8
    sta.w !lk_req+!LKS_PAYLOAD+10
    lda.w !lk_vlen
    cmp.b #65
    bcc +
    lda.b #0
+   sta.w !lk_req+!LKS_PAYLOAD+11
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+12
    clc
    adc.w !lk_req+!LKS_PAYLOAD+11
    bcs .nofit
    cmp.b #!LK_MAX_PAYLOAD-13+1     ; 13 + etag + url must fit the slot
    bcs .nofit
    ldx.w #!LKS_PAYLOAD+13
    ldy.w #0
-   tya
    cmp.w !lk_req+!LKS_PAYLOAD+11
    bcs +
    lda [!DP_VPTR],y
    sta.w !lk_req,x
    inx
    iny
    bra -
+   jsr lk_cpptr_i
    %lk_done()
.nofit
    lda.b #0
    %lk_leave_clc()

; A = stream, X = bulk offset, Y = max bytes (1-32768); up to !LK_FETCH_DEPTH of a stream in flight
lk_fetch_read:
    %lk_enter()
    pha
    phx
    phy
    lda.b #!LK_OP_FETCH_READ
    jsr lk_begin_i
    ply
    sty.w !lk_req+!LKS_PAYLOAD+4
    plx
    stx.w !lk_req+!LKS_PAYLOAD+2
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    stz.w !lk_req+!LKS_PAYLOAD+1
    ldx.w #!LKS_PAYLOAD+6
    %lk_done()

; A = stream
lk_fetch_close:
    %lk_enter()
    pha
    lda.b #!LK_OP_FETCH_CLOSE
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+1
    %lk_done()

lk_sock_open:
    %lk_enter()
    pha
    lda.b #!LK_OP_SOCK_OPEN
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    stz.w !lk_req+!LKS_PAYLOAD+1
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+2
    ldx.w #!LKS_PAYLOAD+3
    jsr lk_cpptr_i
    %lk_done()

lk_sock_send:
    %lk_enter()
    pha
    lda.b #!LK_OP_SOCK_SEND
    jsr lk_begin_i
    stz.w !lk_req+!LKS_TAG
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    stz.w !lk_req+!LKS_PAYLOAD+1
    ldx.w #!LKS_PAYLOAD+2
    jsr lk_cpptr_i
    %lk_done()

lk_sock_send_bulk:
    %lk_enter()
    pha
    phx
    phy
    lda.b #!LK_OP_SOCK_SEND
    jsr lk_begin_i
    ply
    sty.w !lk_req+!LKS_PAYLOAD+4
    plx
    stx.w !lk_req+!LKS_PAYLOAD+2
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    lda.b #!LK_SKS_BULK
    sta.w !lk_req+!LKS_PAYLOAD+1
    ldx.w #!LKS_PAYLOAD+6
    %lk_done()

lk_sock_recv:
    %lk_enter()
    pha
    phx
    phy
    lda.b #!LK_OP_SOCK_RECV
    jsr lk_begin_i
    ply
    sty.w !lk_req+!LKS_PAYLOAD+4
    plx
    stx.w !lk_req+!LKS_PAYLOAD+2
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    stz.w !lk_req+!LKS_PAYLOAD+1
    ldx.w #!LKS_PAYLOAD+6
    %lk_done()

lk_sock_close:
    %lk_enter()
    pha
    lda.b #!LK_OP_SOCK_CLOSE
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+1
    %lk_done()

; ---- FILES (SPEC 8.12): the game's own folder on the card. Same arguments and answers as
; lib/ca65/sd2link.s: lk_file_fetch = url at lk_ptr/lk_len, A = flags, etag at lk_vptr/lk_vlen, the
; name's far pointer at !lk_arg+0..2 and its length at !lk_arg+3.
lk_file_fetch:
    %lk_enter()
    pha
    lda.b #!LK_OP_FILE_FETCH
    jsr lk_begin_i
    pla
    sta.w !lk_req+!LKS_PAYLOAD+1
    stz.w !lk_req+!LKS_PAYLOAD+0
    lda.w !lk_arg+3
    sta.w !lk_req+!LKS_PAYLOAD+2
    lda.w !lk_vlen
    cmp.b #65
    bcc +
    lda.b #0
+   sta.w !lk_req+!LKS_PAYLOAD+3
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+4
    rep #$20                        ; 5 + name + etag + url must fit the slot
    lda.w !lk_req+!LKS_PAYLOAD+2
    and.w #$00FF
    sta.w !lk_cnt
    lda.w !lk_req+!LKS_PAYLOAD+3
    and.w #$00FF
    clc
    adc.w !lk_cnt
    sta.w !lk_cnt
    lda.w !lk_req+!LKS_PAYLOAD+4
    and.w #$00FF
    clc
    adc.w !lk_cnt
    cmp.w #!LK_MAX_PAYLOAD-5+1
    sep #$20
    bcs .nofit
    ldx.w #!LKS_PAYLOAD+5
    ldy.w #0                        ; the name
-   tya
    cmp.w !lk_req+!LKS_PAYLOAD+2
    bcs +
    lda [!DP_ARG],y
    sta.w !lk_req,x
    inx
    iny
    bra -
+   ldy.w #0                        ; the etag
-   tya
    cmp.w !lk_req+!LKS_PAYLOAD+3
    bcs +
    lda [!DP_VPTR],y
    sta.w !lk_req,x
    inx
    iny
    bra -
+   jsr lk_cpptr_i                  ; the url
    %lk_done()
.nofit
    lda.b #0
    %lk_leave_clc()

; X = the first entry's index
lk_file_list:
    %lk_enter()
    phx
    lda.b #!LK_OP_FILE_LIST
    jsr lk_begin_i
    plx
    stx.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+2
    %lk_done()

; name at lk_ptr/lk_len, !lk_arg+0..3 = offset, X = bulk offset, Y = max bytes (1-32768)
lk_file_read:
    %lk_enter()
    phx
    phy
    lda.b #!LK_OP_FILE_READ
    jsr lk_begin_i
    ply
    sty.w !lk_req+!LKS_PAYLOAD+7
    plx
    stx.w !lk_req+!LKS_PAYLOAD+5
    lda.w !lk_len
    cmp.b #!LK_FILE_NAME_MAX+1
    bcs .no
    sta.w !lk_req+!LKS_PAYLOAD+0
    rep #$20
    lda.w !lk_arg+0
    sta.w !lk_req+!LKS_PAYLOAD+1
    lda.w !lk_arg+2
    sta.w !lk_req+!LKS_PAYLOAD+3
    sep #$20
    ldx.w #!LKS_PAYLOAD+9
    jsr lk_cpptr_i
    %lk_done()
.no
    lda.b #0
    %lk_leave_clc()

; name at lk_ptr/lk_len
lk_file_delete:
    %lk_enter()
    lda.b #!LK_OP_FILE_DELETE
    jsr lk_begin_i
    lda.w !lk_len
    cmp.b #!LK_FILE_NAME_MAX+1
    bcs .no
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+1
    jsr lk_cpptr_i
    %lk_done()
.no
    lda.b #0
    %lk_leave_clc()

lk_file_space:
    %lk_enter()
    lda.b #!LK_OP_FILE_SPACE
    jsr lk_begin_i
    ldx.w #!LKS_PAYLOAD
    %lk_done()

; text at lk_ptr/lk_len. Fire-and-forget.
lk_presence:
    %lk_enter()
    lda.b #!LK_OP_PRESENCE
    jsr lk_begin_i
    stz.w !lk_req+!LKS_TAG
    lda.w !lk_len
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+1
    jsr lk_cpptr_i
    jsr lk_finish_i
    lda.b #0
    bcc +
    %lk_leave_sec()
+   %lk_leave_clc()

lk_room_create:
    %lk_enter()
    lda.b #!LK_OP_ROOM_CREATE
    jsr lk_begin_i
    ldx.w #!LKS_PAYLOAD
    %lk_done()

; the 6-character code at lk_ptr
lk_room_join:
    %lk_enter()
    lda.b #!LK_OP_ROOM_JOIN
    jsr lk_begin_i
    lda.b #6
    sta.w !lk_len
    ldx.w #!LKS_PAYLOAD
    jsr lk_cpptr_i
    %lk_done()

lk_room_leave:
    %lk_enter()
    lda.b #!LK_OP_ROOM_LEAVE
    jsr lk_begin_i
    ldx.w #!LKS_PAYLOAD
    %lk_done()

; A = channel, data at lk_ptr/lk_len. Fire-and-forget.
lk_peer_send:
    %lk_enter()
    pha
    lda.b #!LK_OP_PEER_SEND
    jsr lk_begin_i
    stz.w !lk_req+!LKS_TAG
    pla
    sta.w !lk_req+!LKS_PAYLOAD+0
    ldx.w #!LKS_PAYLOAD+1
    jsr lk_cpptr_i
    jsr lk_finish_i
    lda.b #0
    bcc +
    %lk_leave_sec()
+   %lk_leave_clc()

; ---- the bulk area by DMA (SPEC 6.4), as lib/ca65/sd2link.s: X = bulk offset, Y = length (16-bit;
; 0 copies nothing); lk_bulk_dma: !lk_arg+0..2 = a WRAM address ($7E0000-$7FFFFF); lk_bulk_vram:
; !lk_arg+0..1 = a VRAM word address (VMAIN = $80; vblank or forced blank). DMA channel !LK_DMA_CH (7
; unless defined before the include). Emulator mode: lk_bulk_dma uses MVN (no DMA from WRAM to WRAM).
if not(defined("LK_DMA_CH"))
    !LK_DMA_CH = 7
endif
!LKDMA = $004300+(!LK_DMA_CH*$10)

lk_bulk_dma:
    %lk_enter()
    cpy.w #0
    beq .done
if !LK_EMU
    rep #$30
    txa
    clc
    adc.w #!LK_BULK&$FFFF
    tax
    dey
    phy
    ldy.w !lk_arg
    lda.w !lk_arg+2
    and.w #$00FF
    cmp.w #$007F
    beq .hi
    pla
    mvn $7E,!LK_BULK>>16            ; asar: destination bank, then source bank
    bra .moved
.hi
    pla
    mvn $7F,!LK_BULK>>16
.moved
    sep #$20
else
    lda.w !lk_arg+0
    sta.l $002181
    lda.w !lk_arg+1
    sta.l $002182
    lda.w !lk_arg+2
    and.b #$01
    sta.l $002183
    lda.b #$00
    sta.l !LKDMA+0
    lda.b #$80
    sta.l !LKDMA+1
    jsr lk_dma_go_i
endif
.done
    lda.b #0
    %lk_leave_sec()

lk_bulk_vram:
    %lk_enter()
    cpy.w #0
    beq .done
    lda.b #$80
    sta.l $002115
    rep #$20
    lda.w !lk_arg
    sta.l $002116
    sep #$20
    lda.b #$01
    sta.l !LKDMA+0
    lda.b #$18
    sta.l !LKDMA+1
    jsr lk_dma_go_i
.done
    lda.b #0
    %lk_leave_sec()

lk_dma_go_i:
    rep #$20
    txa
    clc
    adc.w #!LK_BULK&$FFFF
    sta.l !LKDMA+2
    tya
    sta.l !LKDMA+5
    sep #$20
    lda.b #!LK_BULK>>16
    sta.l !LKDMA+4
    lda.b #1<<!LK_DMA_CH
    sta.l $00420B
    rts

; ------------------------------------------------------------------ readable errors
; lk_errtext: A = a status (LK_OK..LK_E_INTERNAL; anything above is LK_E_INTERNAL). Out: C = 1 and
; lk_ptr = a far pointer to a NUL-terminated upper-case text (at most 17 characters) saying it to a
; player. The same table as lib/ca65 lk_errtext and lib/c lk_errstr.
lk_errtext:
    %lk_enter()
    cmp.b #16
    bcc +
    lda.b #15
+   rep #$20
    and.w #$000F
    asl a
    tax
    lda.l lk_errtab,x
    sta.w !lk_ptr
    sep #$20
    lda.b #lk_errtab>>16
    sta.w !lk_ptr+2
    lda.b #0
    %lk_leave_sec()

lk_errtab:
    dw lk_errt0, lk_errt1, lk_errt2, lk_errt3, lk_errt4, lk_errt5, lk_errt6, lk_errt7
    dw lk_errt8, lk_errt9, lk_errt10, lk_errt11, lk_errt12, lk_errt13, lk_errt14, lk_errt15
lk_errt0:  db "OK", 0
lk_errt1:  db "NOT SUPPORTED", 0
lk_errt2:  db "BAD REQUEST", 0
lk_errt3:  db "NOT ALLOWED", 0
lk_errt4:  db "NO INTERNET", 0
lk_errt5:  db "BUSY", 0
lk_errt6:  db "TOO MANY, WAIT", 0
lk_errt7:  db "QUOTA USED UP", 0
lk_errt8:  db "NOT FOUND", 0
lk_errt9:  db "TOO BIG", 0
lk_errt10: db "TIMED OUT", 0
lk_errt11: db "NETWORK ERROR", 0
lk_errt12: db "URL NOT ALLOWED", 0
lk_errt13: db "CHANGED MEANWHILE", 0
lk_errt14: db "BAD BUFFER", 0
lk_errt15: db "INTERNAL ERROR", 0

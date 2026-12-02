; selftest.asm -- the asar library's self-test ROM: the flow of examples/hello without the screen
; SPDX-License-Identifier: MIT
; asar selftest.asm out.sfc   (add -DLK_EMU=1 for the emulator mode)
; Results in WRAM $0F00, the layout of examples/hello (magic "ASRT"); +50 the news fetch (status of the
; open, of the read, length, first 8 bytes); +64 lk_errtext of LK_E_DOMAIN, +80 lk_errtext of $40 (above
; the table: LK_E_INTERNAL's text), 16 bytes each, NUL-terminated.

lorom
!LK_RAM = $1000
org $00C000              ; the library: anywhere in one bank
incsrc "sd2link.asm"

!EX = $0F00
!ex_detect = !EX+4
!ex_hello = !EX+5
!ex_hstate = !EX+6
!ex_ntime = !EX+7
!ex_time = !EX+8
!ex_boots = !EX+24
!ex_kvget = !EX+26
!ex_kvput = !EX+27
!ex_putver = !EX+28
!ex_lasterr = !EX+32
!ex_phase = !EX+33
!ex_hostver = !EX+34
!frame = $0200
!nmi_flag = $0202
!next_det = $0204
!next_time = $0206
!kvbuf = $0208

org $008000
reset:
    sei
    clc
    xce
    rep #$38
    ldx.w #$1FFF
    txs
    lda.w #$0000
    tcd
    sep #$20
    pha
    plb
    lda.b #$80
    sta.w $2100
    ldx.w #0
-   stz.w !EX,x
    inx
    cpx.w #96
    bcc -
    lda.b #'A'
    sta.w !EX+0
    lda.b #'S'
    sta.w !EX+1
    lda.b #'R'
    sta.w !EX+2
    lda.b #'T'
    sta.w !EX+3
    lda.b #!LK_E_DOMAIN             ; lk_errtext: the texts a game shows (no mailbox needed)
    ldx.w #64
    jsr copy_errtext
    lda.b #$40
    ldx.w #80
    jsr copy_errtext
    rep #$20
    stz.w !frame
    stz.w !next_det
    stz.w !next_time
    sep #$20
    lda.b #$81
    sta.w $4200
    cli
main:
    stz.w !nmi_flag
-   lda.w !nmi_flag
    beq -
    rep #$20
    inc.w !frame
    sep #$20
    lda.w !ex_phase
    beq .detect
    jmp running
.detect
    rep #$20
    lda.w !frame
    cmp.w !next_det
    sep #$20
    bcc main
    rep #$20
    lda.w !frame
    clc
    adc.w #60
    sta.w !next_det
    sep #$20
    jsl lk_detect
    sta.w !ex_detect
    bcc main
    jsl lk_open
    bcc main
    lda.b #1
    sta.w !ex_phase
    bra main

running:
.rx
    jsl lk_recv
    bcc .time
    cmp.b #!LK_OP_HELLO|!LK_RSP
    bne +
    jsr on_hello
    bra .rx
+   cmp.b #!LK_OP_TIME|!LK_RSP
    bne +
    jsr on_time
    bra .rx
+   cmp.b #!LK_OP_KV_GET|!LK_RSP
    bne +
    jsr on_kvget
    bra .rx
+   cmp.b #!LK_OP_KV_PUT|!LK_RSP
    bne +
    jsr on_kvput
    bra .rx
+   cmp.b #!LK_OP_FETCH_OPEN|!LK_RSP
    bne +
    jsr on_fopen
    bra .rx
+   cmp.b #!LK_OP_FETCH_READ|!LK_RSP
    bne +
    jsr on_fread
    bra .rx
+   lda.w !lk_rsp+!LKS_STATUS
    beq .rx
    sta.w !ex_lasterr
    bra .rx
.time
    lda.w !ex_phase
    cmp.b #2
    bne .done
    rep #$20
    lda.w !frame
    cmp.w !next_time
    sep #$20
    bcc .done
    rep #$20
    lda.w !frame
    clc
    adc.w #60
    sta.w !next_time
    sep #$20
    jsl lk_time
.done
    jmp main

on_hello:
    lda.w !lk_rsp+!LKS_STATUS
    beq +
    sta.w !ex_lasterr
    rts
+   lda.b #1
    sta.w !ex_hello
    lda.w !lk_rsp+!LKS_PAYLOAD+1
    sta.w !ex_hstate
    ldx.w #0
-   lda.w !lk_rsp+!LKS_PAYLOAD+8,x
    sta.w !ex_hostver,x
    inx
    cpx.w #16
    bcc -
    lda.b #2
    sta.w !ex_phase
    jsl lk_time
    jsr set_key
    lda.b #0
    ldx.w #0
    ldy.w #0
    jsl lk_kv_get
    rts

on_time:
    lda.w !lk_rsp+!LKS_STATUS
    beq +
    sta.w !ex_lasterr
    rts
+   inc.w !ex_ntime
    ldx.w #0
-   lda.w !lk_rsp+!LKS_PAYLOAD,x
    sta.w !ex_time,x
    inx
    cpx.w #16
    bcc -
    rts

on_kvget:
    lda.w !lk_rsp+!LKS_STATUS
    sta.w !ex_kvget
    rep #$20
    stz.w !ex_boots
    sep #$20
    cmp.b #!LK_OK
    beq .have
    cmp.b #!LK_E_NOTFOUND
    beq .put
    sta.w !ex_lasterr
    rts
.have
    rep #$20
    lda.w !lk_rsp+!LKS_PAYLOAD
    cmp.w #2
    bne +
    lda.w !lk_rsp+!LKS_PAYLOAD+8
    sta.w !ex_boots
+   sep #$20
.put
    rep #$20
    inc.w !ex_boots
    lda.w !ex_boots
    sta.w !kvbuf
    lda.w #!kvbuf
    sta.w !lk_vptr
    lda.w #2
    sta.w !lk_vlen
    stz.w !lk_arg+0
    stz.w !lk_arg+2
    sep #$20
    lda.b #$7E
    sta.w !lk_vptr+2
    jsr set_key
    ldx.w #$FFFF
    jsl lk_kv_put
    rts

on_kvput:
    lda.w !lk_rsp+!LKS_STATUS
    sta.w !ex_kvput
    beq +
    sta.w !ex_lasterr
    rts
+   rep #$20
    lda.w !lk_rsp+!LKS_PAYLOAD
    sta.w !ex_putver
    lda.w !lk_rsp+!LKS_PAYLOAD+2
    sta.w !ex_putver+2
    lda.w #url
    sta.w !lk_ptr
    stz.w !lk_vlen
    stz.w !lk_arg+0
    stz.w !lk_arg+2
    stz.w !lk_arg+4
    stz.w !lk_arg+6
    stz.w !lk_arg+8
    sep #$20
    lda.b #url>>16
    sta.w !lk_ptr+2
    lda.b #url_end-url
    sta.w !lk_len
    lda.b #0
    jsl lk_fetch_open
    rts

on_fopen:                       ; the stream: read up to 1 KB of it
    lda.w !lk_rsp+!LKS_STATUS
    sta.w !EX+50
    bne +
    lda.w !lk_rsp+!LKS_PAYLOAD+0
    ldx.w #0
    ldy.w #1024
    jsl lk_fetch_read
+   rts

on_fread:                       ; its length and first 8 bytes
    lda.w !lk_rsp+!LKS_STATUS
    sta.w !EX+51
    rep #$20
    lda.w !lk_rsp+!LKS_PAYLOAD+4
    sta.w !EX+52
    sep #$20
    ldx.w #0
-   lda.l !LK_BULK,x
    sta.w !EX+54,x
    inx
    cpx.w #8
    bcc -
    rts

url:
    db "https://example.com/sdk/news.txt"
url_end:

; copy_errtext: A = a status, X = an offset in !EX: lk_errtext's text there (15 characters at most + NUL)
copy_errtext:
    phx
    jsl lk_errtext
    rep #$20
    lda.w !lk_ptr                   ; the far pointer, to direct page $00-$02 for [dp],y
    sta.b $00
    sep #$20
    lda.w !lk_ptr+2
    sta.b $02
    plx
    ldy.w #0
-   lda [$00],y
    sta.w !EX,x
    beq +
    inx
    iny
    cpy.w #15
    bcc -
+   rts

set_key:
    rep #$20
    lda.w #key
    sta.w !lk_ptr
    sep #$20
    lda.b #key>>16
    sta.w !lk_ptr+2
    lda.b #4
    sta.w !lk_len
    rts

key:
    db "boot"

nmi:
    rep #$30
    pha
    phb
    sep #$20
    lda.b #$00
    pha
    plb
    lda.w $4210
    lda.b #1
    sta.w !nmi_flag
    rep #$30
    plb
    pla
    rti

; ---- the SDK descriptor and the header (SPEC 3)
org $00FFA0
    db "LKSD", 1, $01, 0, 0
    db "SDKEXAMP"                   ; app_id 53444b4558414d50: the examples' (SPEC 12.1)
org $00FFB0
    db "00", "LKAS"
    db "SD2SNES"
    db 0, 0, 0
    db "LINK SDK ASAR TEST   "
    db $20, $00, $05, $00, $01, $33, $00
    dw $FFFF, $0000
org $00FFE0
    dw 0, 0, 0, 0, 0, nmi, 0, 0
    dw 0, 0, 0, 0, 0, 0, reset, 0

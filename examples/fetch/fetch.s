; fetch.s -- sd2snes+ Link SDK v1 example: content from the internet (ca65)
; SPDX-License-Identifier: MIT
;
; Downloads a short text and shows it, then a binary file of any size with its progress, a checksum
; and the frames it took: the game's side of SPEC 1A / 8.8. The binary goes the fast way: three
; reads of 16 KB in flight on three ranges of the bulk area (two of 8 KB in emulator mode), each
; answer copied out with one DMA (lk_bulk_dma) and summed while the Link fills the others, then
; asked again on the same range. Results also in WRAM $7E0F00.

.p816
.smart -
.macpack longbranch
.include "sd2link.inc"

.import lk_detect, lk_open, lk_poll, lk_recv, lk_fetch_open, lk_fetch_read, lk_fetch_close, lk_errtext
.import lk_bulk_dma
.import lk_ptr, lk_len, lk_vlen, lk_arg, lk_rsp

PAL_WHITE  = $0000
PAL_YELLOW = $0400
PAL_GREEN  = $0800
PAL_RED    = $0C00
.if LK_EMU
PIECE      = 8192               ; bytes asked per read (the emulator mode's bulk area is 16 KB)
DEPTH      = 2                  ; reads in flight
.else
PIECE      = 16384              ; bytes asked per read
DEPTH      = 3                  ; reads in flight: the 48 KB of the bulk area
.endif

ST_DETECT  = 0                  ; the steps
ST_HELLO   = 1
ST_NEWS    = 2                  ; the text: open sent / reading
ST_DLC     = 3                  ; the binary
ST_DONE    = 4

.segment "ZEROPAGE"
sptr:       .res 3
cur:        .res 2
attr:       .res 2
tmp:        .res 2
bp:         .res 3              ; far pointer into the bulk area
psum:       .res 2              ; take_piece: a piece's checksum
wcnt:       .res 2              ; take_piece: its words

.segment "BSS"
tilemap:    .res 2048
frame:      .res 2
nmi_flag:   .res 1
next_det:   .res 2
stream:     .res 1
col:        .res 1
nmi_count:  .res 2              ; frames (the NMI counts them)
t0:         .res 2              ; nmi_count when the binary's open answered
inflight:   .res 1              ; the binary's reads in flight
ended:      .res 1              ; its end (EOF) was answered

.segment "EXRES"
ex_magic:   .res 4              ; +0 "FTCH"
ex_detect:  .res 1              ; +4
ex_hello:   .res 1              ; +5
ex_nstat:   .res 1              ; +6 the news open's status
ex_nhttp:   .res 2              ; +7 its HTTP status
ex_nlen:    .res 2              ; +9 the text's length
ex_ntext:   .res 32             ; +11 its first bytes
ex_dstat:   .res 1              ; +43 the DLC open's status
ex_dhttp:   .res 2              ; +44
ex_dtotal:  .res 4              ; +46 the total the open announced
ex_dgot:    .res 4              ; +50 bytes received
ex_dsum:    .res 2              ; +54 checksum: ones' complement sum of 16-bit words (tools/lksum.py)
ex_ddone:   .res 1              ; +56 1 = EOF reached
ex_lasterr: .res 1              ; +57
ex_step:    .res 1              ; +58
ex_reads:   .res 2              ; +59 reads answered
ex_dframes: .res 2              ; +61 frames from the binary's open answer to its last piece

.segment "SDKDESC"
        .byte "LKSD", 1, $01, 0, 0
        .byte "SDKEXAMP"                    ; app_id 53444b4558414d50: the examples' (SPEC 12.1)
.segment "HEADER"
        .byte "00", "LKFE"
        .byte "SD2SNES"
        .byte 0, 0, 0
        .byte "LINK SDK FETCH       "
        .byte $20, $00, $05, $00, $01, $33, $00
        .word $FFFF, $0000
.segment "VECTORS"
        .word 0, 0, 0, 0, 0, nmi, 0, 0
        .word 0, 0, 0, 0, 0, 0, reset, 0

.segment "CODE"
.include "macros.inc"

reset:
        sei
        clc
        xce
        rep #$38
        .a16
        .i16
        ldx #$1FFF
        txs
        lda #$0000
        tcd
        sep #$20
        .a8
        pha
        plb
        jsr init_ppu
        ldx #0
:       stz ex_magic,x
        inx
        cpx #64
        bcc :-
        lda #'F'
        sta ex_magic+0
        lda #'T'
        sta ex_magic+1
        lda #'C'
        sta ex_magic+2
        lda #'H'
        sta ex_magic+3
        rep #$20
        .a16
        stz frame
        stz nmi_count
        stz next_det
        sep #$20
        .a8
        stz nmi_flag
        AT 1, 2, PAL_YELLOW
        PRINT s_title
        AT 3, 2, PAL_WHITE
        PRINT s_detect
        lda #$81
        sta $4200
        cli

main:
        jsr wait_nmi
        rep #$20
        .a16
        inc frame
        sep #$20
        .a8
        lda ex_step
        jne running
        rep #$20
        .a16
        lda frame
        cmp next_det
        sep #$20
        .a8
        bcc main
        rep #$20
        .a16
        lda frame
        clc
        adc #60
        sta next_det
        sep #$20
        .a8
        jsl lk_detect
        sta ex_detect
        php
        AT 3, 10, PAL_WHITE
        lda ex_detect
        jsr print_hex8
        plp
        bcc main
        jsl lk_open
        bcc main
        lda #ST_HELLO
        sta ex_step
        bra main

running:
        jsl lk_poll
@rx:    jsl lk_recv
        bcc main
        cmp #LK_OP_HELLO | LK_RSP
        bne :+
        jsr on_hello
        bra @rx
:       cmp #LK_OP_FETCH_OPEN | LK_RSP
        bne :+
        jsr on_open
        bra @rx
:       cmp #LK_OP_FETCH_READ | LK_RSP
        bne @rx
        jsr on_read
        bra @rx

; ---- the session is open: ask for the text
on_hello:
        lda #1
        sta ex_hello
        AT 3, 13, PAL_GREEN
        PRINT s_ready
        lda #ST_NEWS
        sta ex_step
        lda #<(s_news_end - s_news)
        ldx #.loword(s_news)
        jmp open_url

; open_url: X = the url's address (bank of the code), A = its length; a plain GET
open_url:
        .a8
        sta lk_len
        stx lk_ptr
        lda #^s_news
        sta lk_ptr+2
        stz lk_vlen                     ; no etag
        stz lk_vlen+1
        ldx #0
:       stz lk_arg,x                    ; GET, offset 0
        inx
        cpx #10
        bcc :-
        lda #0                          ; no flags
        jsl lk_fetch_open
        rts

; ---- the answer of an open: the stream, or why not
on_open:
        ldx lk_rsp+LKS_PAYLOAD+2        ; HTTP status (X16)
        lda ex_step
        cmp #ST_NEWS
        bne @dlc
        lda lk_rsp+LKS_STATUS
        sta ex_nstat
        stx ex_nhttp
        bra @chk
@dlc:   lda lk_rsp+LKS_STATUS
        sta ex_dstat
        stx ex_dhttp
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD+4
        sta ex_dtotal
        lda lk_rsp+LKS_PAYLOAD+6
        sta ex_dtotal+2
        sep #$20
        .a8
@chk:   lda lk_rsp+LKS_STATUS
        jne fail
        lda lk_rsp+LKS_PAYLOAD+0
        sta stream
        jeq next_step                   ; 304: nothing to read
        lda ex_step
        cmp #ST_DLC
        jne read_more
        ; the binary: DEPTH reads at once, on ranges 0, PIECE, 2 * PIECE of the bulk area
        rep #$20
        .a16
        lda nmi_count
        sta t0
        sep #$20
        .a8
        stz ended
        stz inflight
        ldx #0
@more:  phx
        jsr read_at
        rep #$20
        .a16
        pla
        clc
        adc #PIECE
        tax
        sep #$20
        .a8
        cpx #DEPTH * PIECE
        bcc @more
        rts

read_more:
        .a8
        ldx #0                          ; the text: one piece at the start of the bulk area
; read_at: X = the bulk offset of the next piece
read_at:
        .a8
        lda stream
        rep #$10
        ldy #PIECE
        jsl lk_fetch_read
        bcc :+                          ; the ring is full: cannot happen with these few requests
        inc inflight
:       rts

; ---- the answer of a read: the bytes are at LK_BULK
on_read:
        lda lk_rsp+LKS_STATUS
        jne fail
        rep #$20
        .a16
        inc ex_reads
        sep #$20
        .a8
        lda ex_step
        cmp #ST_NEWS
        jne @dlc
        ; the text: keep its first bytes and show it
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD+4
        sta ex_nlen
        sta tmp
        lda #.loword(LK_BULK)
        sta bp
        sep #$20
        .a8
        lda #^LK_BULK
        sta bp+2
        ldy #0
:       cpy #32
        bcs :+
        cpy tmp
        bcs :+
        lda [bp],y
        sta ex_ntext,y
        iny
        bra :-
:       AT 5, 2, PAL_WHITE
        PRINT s_news_lbl
        rep #$20
        .a16
        lda ex_nhttp
        jsr print_dec16
        sep #$20
        .a8
        AT 6, 2, PAL_YELLOW
        stz col
        ldy #0
@t:     cpy tmp
        bcs @tdone
        lda [bp],y
        cmp #10
        beq @nl
        cmp #32
        bcc @skip
        jsr putc
        inc col
        lda col
        cmp #28
        bcc @skip
@nl:    stz col
        rep #$20
        .a16
        lda cur
        and #$FFE0
        clc
        adc #32+2
        sta cur
        cmp #12*32
        sep #$20
        .a8
        bcs @tdone                      ; six lines at most
@skip:  iny
        bra @t
@tdone: lda lk_rsp+LKS_PAYLOAD+6
        and #LK_FD_EOF
        jeq read_more
        ; ---- the text is done: the binary
        lda #ST_DLC
        sta ex_step
        AT 13, 2, PAL_WHITE
        PRINT s_dlc_lbl
        lda #<(s_dlc_end - s_dlc)
        ldx #.loword(s_dlc)
        jmp open_url

@dlc:   ; a piece: copy it out (DMA) and sum it, then the same range again until the end
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD+4
        clc
        adc ex_dgot
        sta ex_dgot
        lda ex_dgot+2
        adc #0
        sta ex_dgot+2
        sep #$20
        .a8
        jsr take_piece
        rep #$20
        .a16
        ldx #ex_dsum
        jsr add_sum
        sep #$20
        .a8
        dec inflight
        lda lk_rsp+LKS_PAYLOAD+6
        and #LK_FD_EOF
        beq :+
        sta ended
:       lda ended
        bne :+
        ldx lk_rsp+LKS_PAYLOAD+12       ; the range it came in: free again
        jsr read_at
:       AT 14, 2, PAL_WHITE
        lda #'$'
        jsr putc
        lda ex_dgot+2
        jsr print_hex8
        lda ex_dgot+1
        jsr print_hex8
        lda ex_dgot+0
        jsr print_hex8
        PRINT s_of
        lda ex_dtotal+2
        jsr print_hex8
        lda ex_dtotal+1
        jsr print_hex8
        lda ex_dtotal+0
        jsr print_hex8
        lda ended
        beq @wait
        lda inflight
        beq @fin                        ; the reads behind the end answered too (0 bytes, EOF)
@wait:  rts
@fin:   rep #$20
        .a16
        lda nmi_count
        sec
        sbc t0
        sta ex_dframes
        sep #$20
        .a8
        lda #1
        sta ex_ddone
        AT 15, 2, PAL_GREEN
        PRINT s_done
        lda ex_dsum+1
        jsr print_hex8
        lda ex_dsum
        jsr print_hex8
        AT 16, 2, PAL_GREEN
        PRINT s_frames
        rep #$20
        .a16
        lda ex_dframes
        jsr print_dec16
        sep #$20
        .a8
next_step:
        .a8
        lda #ST_DONE
        sta ex_step
        rts

; ---- an error: its code and its text, readable
fail:
        .a8
        sta ex_lasterr
        AT 20, 2, PAL_RED
        PRINT s_err
        lda ex_lasterr
        jsr print_hex8
        lda #' '
        jsr putc
        lda ex_lasterr
        jsl lk_errtext
        rep #$20
        .a16
        lda lk_ptr
        sta sptr
        sep #$20
        .a8
        lda lk_ptr+2
        sta sptr+2
        jsr print_str
        lda #ST_DONE
        sta ex_step
        rts

.include "common.inc"

.segment "RODATA"
s_title:    .byte "SD2SNES+ LINK SDK - FETCH", 0
s_detect:   .byte "DETECT:", 0
s_ready:    .byte "READY", 0
s_news_lbl: .byte "NEWS  HTTP ", 0
.if LK_EMU
s_dlc_lbl:  .byte "DLC (2 X 8 KB IN FLIGHT)", 0
.else
s_dlc_lbl:  .byte "DLC (3 X 16 KB IN FLIGHT)", 0
.endif
s_frames:   .byte "FRAMES ", 0
s_of:       .byte " OF $", 0
s_done:     .byte "DONE, SUM $", 0
s_err:      .byte "ERROR $", 0
s_news:     .byte "https://example.com/sdk/news.txt"
s_news_end:
s_dlc:      .byte "https://example.com/sdk/level9.bin"
s_dlc_end:
palette:    .word $2800, $7FFF, $3DEF, $0000
            .word $2800, $03FF, $3DEF, $0000
            .word $2800, $03E0, $3DEF, $0000
            .word $2800, $001F, $3DEF, $0000
font:       .incbin "font.bin"
font_end:

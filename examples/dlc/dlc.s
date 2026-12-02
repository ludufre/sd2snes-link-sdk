; dlc.s -- sd2snes+ Link SDK v1 example: downloadable content straight to the card (ca65)
; SPDX-License-Identifier: MIT
;
; Downloads a "DLC" file into the game's own folder on the SD card with FILE_FETCH (SPEC 8.12),
; showing the progress the Link reports; then asks for the card's space and the folder's list,
; reads the file back with a checksum (three reads of 16 KB in flight, each piece copied out with
; one DMA: the fetch example's take_piece), and deletes it when A is pressed.
; Results also in WRAM $7E0F00.

.p816
.smart -
.macpack longbranch
.include "sd2link.inc"

.import lk_detect, lk_open, lk_poll, lk_recv, lk_errtext
.import lk_file_fetch, lk_file_space, lk_file_list, lk_file_read, lk_file_delete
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
LIST_ROWS  = 4                  ; entries shown

ST_DETECT  = 0                  ; the steps
ST_HELLO   = 1
ST_FETCH   = 2                  ; FILE_FETCH sent: progress events, then its answer
ST_SPACE   = 3
ST_LIST    = 4
ST_READ    = 5                  ; reading the file back
ST_WAIT_A  = 6                  ; A deletes it
ST_DELETE  = 7
ST_DONE    = 8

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
ff_tag:     .res 1              ; the FILE_FETCH's tag: its FILE_PROGRESS events carry it
row:        .res 2
cnt:        .res 2
nmi_count:  .res 2              ; frames (the NMI counts them)
t0:         .res 2              ; nmi_count when the read-back started
inflight:   .res 1              ; read-back reads in flight
nextoff:    .res 4              ; the file offset of the next read

.segment "EXRES"
ex_magic:   .res 4              ; +0 "DLCX"
ex_detect:  .res 1              ; +4
ex_hello:   .res 1              ; +5
ex_fstat:   .res 1              ; +6 FILE_FETCH's status
ex_fhttp:   .res 2              ; +7 its HTTP status
ex_fsize:   .res 4              ; +9 the file's size it answered
ex_nprog:   .res 2              ; +13 FILE_PROGRESS events seen
ex_lastprog:.res 4              ; +15 bytes in the file at the last one
ex_sstat:   .res 1              ; +19 FILE_SPACE's status
ex_freekb:  .res 4              ; +20 the card's free space in KB
ex_used:    .res 4              ; +24 bytes in the game's folder
ex_files:   .res 2              ; +28 files in it
ex_lstat:   .res 1              ; +30 FILE_LIST's status
ex_ltotal:  .res 2              ; +31 files listed in total
ex_lnlen:   .res 1              ; +33 the first entry: its name's length
ex_lname:   .res 16             ; +34 its first 16 characters
ex_lsize:   .res 4              ; +50 its size
ex_rstat:   .res 1              ; +54 the last FILE_READ's status
ex_rgot:    .res 4              ; +55 bytes read back
ex_rsum:    .res 2              ; +59 their checksum (tools/lksum.py: ones' complement sum of words)
ex_reads:   .res 2              ; +61 reads answered
ex_rdone:   .res 1              ; +63 1 = EOF reached
ex_dstat:   .res 1              ; +64 FILE_DELETE's status ($FF = not asked)
ex_lasterr: .res 1              ; +65
ex_step:    .res 1              ; +66
ex_rframes: .res 2              ; +67 frames the read-back took
EX_SIZE = 80

.segment "SDKDESC"
        .byte "LKSD", 1, $01, 0, 0
        .byte "SDKEXAMP"                    ; app_id 53444b4558414d50: the examples' (SPEC 12.1)
.segment "HEADER"
        .byte "00", "LKDL"
        .byte "SD2SNES"
        .byte 0, 0, 0
        .byte "LINK SDK DLC         "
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
        cpx #EX_SIZE
        bcc :-
        lda #'D'
        sta ex_magic+0
        lda #'L'
        sta ex_magic+1
        lda #'C'
        sta ex_magic+2
        lda #'X'
        sta ex_magic+3
        lda #$FF
        sta ex_dstat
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
        lda #$81                        ; NMI and the joypad's auto-read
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
        lda ex_step
        cmp #ST_WAIT_A
        bne @rx
        jsr check_a
@rx:    jsl lk_recv
        jcc main
        ldx #0
@find:  cmp handlers,x                  ; the op -> its handler
        beq @call
        inx
        inx
        inx
        cpx #handlers_end - handlers
        bcc @find
        bra @rx                         ; something this example does not ask for
@call:  jsr (handlers+1,x)
        bra @rx

handlers:
        .byte LK_OP_HELLO | LK_RSP
        .word on_hello
        .byte LK_EV_FILE_PROGRESS
        .word on_progress
        .byte LK_OP_FILE_FETCH | LK_RSP
        .word on_fetched
        .byte LK_OP_FILE_SPACE | LK_RSP
        .word on_space
        .byte LK_OP_FILE_LIST | LK_RSP
        .word on_list
        .byte LK_OP_FILE_READ | LK_RSP
        .word on_read
        .byte LK_OP_FILE_DELETE | LK_RSP
        .word on_deleted
handlers_end:

; set_name: lk_ptr/lk_len = the file's name
set_name:
        .a8
        lda #<(s_name_end - s_name)
        sta lk_len
        ldx #.loword(s_name)
        stx lk_ptr
        lda #^s_name
        sta lk_ptr+2
        rts

; ---- the session is open: the URL straight into the file
on_hello:
        .a8
        lda #1
        sta ex_hello
        AT 3, 13, PAL_GREEN
        PRINT s_ready
        AT 5, 2, PAL_WHITE
        PRINT s_dl_lbl
        lda #ST_FETCH
        sta ex_step
        lda #<(s_url_end - s_url)       ; the url, as for lk_fetch_open
        sta lk_len
        ldx #.loword(s_url)
        stx lk_ptr
        lda #^s_url
        sta lk_ptr+2
        stz lk_vlen                     ; no etag
        stz lk_vlen+1
        ldx #.loword(s_name)            ; the file's name: lk_arg+0..2 pointer, +3 length
        stx lk_arg+0
        lda #^s_name
        sta lk_arg+2
        lda #<(s_name_end - s_name)
        sta lk_arg+3
        lda #0                          ; no flags: a fresh download
        jsl lk_file_fetch
        sta ff_tag
        rts

; ---- FILE_PROGRESS: +8 the tag, +12 bytes in the file, +16 the total
on_progress:
        .a8
        lda lk_rsp+LKS_PAYLOAD+0
        cmp ff_tag
        bne @no
        rep #$20
        .a16
        inc ex_nprog
        lda lk_rsp+LKS_PAYLOAD+4
        sta ex_lastprog
        lda lk_rsp+LKS_PAYLOAD+6
        sta ex_lastprog+2
        sep #$20
        .a8
        AT 6, 2, PAL_WHITE
        ldx #ex_lastprog
        jsr print_hex24
        PRINT s_of
        ldx #lk_rsp+LKS_PAYLOAD+8
        jsr print_hex24
@no:    rts

; ---- FILE_FETCH's answer: +8 HTTP status, +10 the file's size
on_fetched:
        .a8
        lda lk_rsp+LKS_STATUS
        sta ex_fstat
        jne fail
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD+0
        sta ex_fhttp
        lda lk_rsp+LKS_PAYLOAD+2
        sta ex_fsize
        lda lk_rsp+LKS_PAYLOAD+4
        sta ex_fsize+2
        sep #$20
        .a8
        AT 6, 2, PAL_WHITE              ; the last progress line, now the final size
        ldx #ex_fsize
        jsr print_hex24
        PRINT s_of
        ldx #ex_fsize
        jsr print_hex24
        AT 7, 2, PAL_GREEN
        PRINT s_http
        rep #$20
        .a16
        lda ex_fhttp
        jsr print_dec16
        lda ex_fhttp
        cmp #200
        beq @ok
        cmp #206
        beq @ok
        cmp #304
        beq @ok
        sep #$20
        .a8
        PRINT s_nofile                  ; an HTTP error: the card was left alone
        lda #ST_DONE
        sta ex_step
        rts
@ok:    sep #$20
        .a8
        PRINT s_saved
        lda #ST_SPACE
        sta ex_step
        jsl lk_file_space
        rts

; ---- FILE_SPACE: +8 free KB, +12 bytes in the folder, +16 files
on_space:
        .a8
        lda lk_rsp+LKS_STATUS
        sta ex_sstat
        jne fail
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD+0
        sta ex_freekb
        lda lk_rsp+LKS_PAYLOAD+2
        sta ex_freekb+2
        lda lk_rsp+LKS_PAYLOAD+4
        sta ex_used
        lda lk_rsp+LKS_PAYLOAD+6
        sta ex_used+2
        lda lk_rsp+LKS_PAYLOAD+8
        sta ex_files
        sep #$20
        .a8
        AT 9, 2, PAL_WHITE
        PRINT s_free
        ldx #ex_freekb
        jsr print_hex32
        PRINT s_kb
        AT 10, 2, PAL_WHITE
        PRINT s_folder
        ldx #ex_used
        jsr print_hex24
        PRINT s_bytes
        rep #$20
        .a16
        lda ex_files
        jsr print_dec16
        sep #$20
        .a8
        PRINT s_files
        lda #ST_LIST
        sta ex_step
        ldx #0                          ; from the first entry
        jsl lk_file_list
        rts

; ---- FILE_LIST: +8 n, +9 total, from +11 {u8 name length, name, u32 size}
on_list:
        .a8
        lda lk_rsp+LKS_STATUS
        sta ex_lstat
        jne fail
        ldx lk_rsp+LKS_PAYLOAD+1
        stx ex_ltotal
        AT 11, 2, PAL_WHITE
        PRINT s_list
        rep #$20
        .a16
        lda ex_ltotal
        jsr print_dec16
        lda lk_rsp+LKS_PAYLOAD+0
        and #$00FF
        cmp #LIST_ROWS+1
        bcc :+
        lda #LIST_ROWS
:       sta cnt
        stz row
        sep #$20
        .a8
        ldy #3                          ; the first entry, from the payload's start
@ent:   rep #$20
        .a16
        lda row
        cmp cnt
        bcs @done
        asl a
        asl a
        asl a
        asl a
        asl a
        clc
        adc #12*32+4
        sta cur
        lda #PAL_YELLOW
        sta attr
        lda lk_rsp+LKS_PAYLOAD,y        ; the name's length
        and #$00FF
        sta tmp
        sep #$20
        .a8
        iny
        ldx #0
@ch:    cpx tmp
        bcs @sz
        lda lk_rsp+LKS_PAYLOAD,y
        jsr putc
        lda row
        bne :+                          ; the first entry is also kept in EXRES
        cpx #16
        bcs :+
        lda lk_rsp+LKS_PAYLOAD,y
        sta ex_lname,x
:       iny
        inx
        bra @ch
@sz:    lda row
        bne :+
        lda tmp
        sta ex_lnlen
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD,y
        sta ex_lsize
        lda lk_rsp+LKS_PAYLOAD+2,y
        sta ex_lsize+2
        sep #$20
        .a8
:       lda #' '
        jsr putc
        rep #$20
        .a16
        tya
        clc
        adc #lk_rsp+LKS_PAYLOAD
        tax                             ; X = the size's address
        sep #$20
        .a8
        phy
        jsr print_hex24
        ply
        iny
        iny
        iny
        iny
        rep #$20
        .a16
        inc row
        sep #$20
        .a8
        jmp @ent
@done:  sep #$20
        .a8
        lda #ST_READ
        sta ex_step
        jmp read_more

; ---- reading the file back: DEPTH reads at once on ranges 0, PIECE, ... of the bulk area; each
; answer is copied out (DMA) and summed, and its range asked for the next piece of the file
read_more:
        .a8
        rep #$20
        .a16
        stz nextoff
        stz nextoff+2
        lda nmi_count
        sta t0
        sep #$20
        .a8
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
        jsr past_end
        bcs @go
        cpx #DEPTH * PIECE
        bcc @more
@go:    rts

; past_end: C = 1 when nextoff >= the file's size (nothing more to ask)
past_end:
        .a8
        rep #$20
        .a16
        lda nextoff+2
        cmp ex_fsize+2
        bne :+
        lda nextoff
        cmp ex_fsize
:       sep #$20
        .a8
        rts

; read_at: X = the bulk offset; reads PIECE bytes of the file at nextoff there
read_at:
        .a8
        phx
        jsr set_name
        rep #$20
        .a16
        lda nextoff                     ; the offset in the file
        sta lk_arg+0
        lda nextoff+2
        sta lk_arg+2
        sep #$20
        .a8
        plx
        ldy #PIECE
        jsl lk_file_read
        bcc :+
        inc inflight
        rep #$20
        .a16
        lda nextoff
        clc
        adc #PIECE
        sta nextoff
        lda nextoff+2
        adc #0
        sta nextoff+2
        sep #$20
        .a8
:       rts

; ---- FILE_READ: +8 offset, +12 bytes, +14 flags, +16 the file's size, +20 the bulk offset
on_read:
        .a8
        lda lk_rsp+LKS_STATUS
        sta ex_rstat
        jne fail
        rep #$20
        .a16
        inc ex_reads
        lda lk_rsp+LKS_PAYLOAD+4
        clc
        adc ex_rgot
        sta ex_rgot
        lda ex_rgot+2
        adc #0
        sta ex_rgot+2
        sep #$20
        .a8
        jsr take_piece
        rep #$20
        .a16
        ldx #ex_rsum
        jsr add_sum
        sep #$20
        .a8
        dec inflight
        jsr past_end
        bcs :+
        ldx lk_rsp+LKS_PAYLOAD+12       ; its range, free again: the next piece there
        jsr read_at
:       AT 15, 2, PAL_WHITE
        PRINT s_read
        ldx #ex_rgot
        jsr print_hex24
        PRINT s_sum
        lda ex_rsum+1
        jsr print_hex8
        lda ex_rsum
        jsr print_hex8
        lda inflight
        beq :+
        rts
:       rep #$20
        .a16
        lda nmi_count
        sec
        sbc t0
        sta ex_rframes
        sep #$20
        .a8
        AT 16, 2, PAL_WHITE
        PRINT s_frames
        rep #$20
        .a16
        lda ex_rframes
        jsr print_dec16
        sep #$20
        .a8
        lda #1
        sta ex_rdone
        lda #ST_WAIT_A
        sta ex_step
        AT 17, 2, PAL_GREEN
        PRINT s_press
        rts

; ---- A pressed: delete the file
check_a:
        .a8
:       lda $4212                       ; the auto-read is done
        and #$01
        bne :-
        lda $4218
        and #$80                        ; A
        beq @no
        lda #ST_DELETE
        sta ex_step
        jsr set_name
        jsl lk_file_delete
        AT 17, 2, PAL_WHITE
        PRINT s_deleting
@no:    rts

on_deleted:
        .a8
        lda lk_rsp+LKS_STATUS
        sta ex_dstat
        jne fail
        AT 17, 2, PAL_GREEN
        PRINT s_deleted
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

; print_hex24 / print_hex32: "$" and the low 3 / 4 bytes of the u32 at X (bank $00)
print_hex32:
        .a8
        lda #'$'
        jsr putc
        lda a:3,x
        jsr print_hex8
        bra hex24
print_hex24:
        .a8
        lda #'$'
        jsr putc
hex24:  lda a:2,x
        jsr print_hex8
        lda a:1,x
        jsr print_hex8
        lda a:0,x
        jmp print_hex8

.include "common.inc"

.segment "RODATA"
s_title:    .byte "SD2SNES+ LINK SDK - DLC", 0
s_detect:   .byte "DETECT:", 0
s_ready:    .byte "READY", 0
s_dl_lbl:   .byte "DOWNLOADING TO THE CARD", 0
s_of:       .byte " OF ", 0
s_http:     .byte "HTTP ", 0
s_saved:    .byte ", SAVED", 0
s_nofile:   .byte ", NO FILE", 0
s_free:     .byte "CARD FREE ", 0
s_kb:       .byte " KB", 0
s_folder:   .byte "FOLDER ", 0
s_bytes:    .byte " B, ", 0
s_files:    .byte " FILE(S)", 0
s_list:     .byte "FILES LISTED: ", 0
s_read:     .byte "READ BACK ", 0
s_sum:      .byte " SUM $", 0
s_frames:   .byte "FRAMES ", 0
s_press:    .byte "PRESS A TO DELETE THE FILE", 0
s_deleting: .byte "DELETING...               ", 0
s_deleted:  .byte "DELETED                   ", 0
s_err:      .byte "ERROR $", 0
s_url:      .byte "https://example.com/sdk/level9.bin"
s_url_end:
s_name:     .byte "level9.bin"
s_name_end:
palette:    .word $2800, $7FFF, $3DEF, $0000
            .word $2800, $03FF, $3DEF, $0000
            .word $2800, $03E0, $3DEF, $0000
            .word $2800, $001F, $3DEF, $0000
font:       .incbin "font.bin"
font_end:

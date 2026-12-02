; hello.s -- sd2snes+ Link SDK v1 example: status, time and a value kept in the cloud (ca65)
; SPDX-License-Identifier: MIT
;
; Detects the mailbox, opens a session, shows the host's state, asks the time once a second and
; counts the boots of this ROM in the per-game key/value store ("boots"). A blinks the Link's LED.
; The results also go to WRAM $7E0F00 (EXRES) so a test bench can read them.
;
; SIMULATOR ONLY: the time, the LED and the key/value store are extension services (SPEC 8.0), which
; the sd2snes+ Link does not implement in this version: a real Link answers them E_UNSUPPORTED
; ("NOT SUPPORTED"). Run this example against the mock (mock/, lkmock) in an emulator.
; On real hardware use examples/fetch and examples/dlc.

.p816
.smart -
.macpack longbranch
.include "sd2link.inc"

.import lk_detect, lk_open, lk_poll, lk_recv, lk_time, lk_kv_get, lk_kv_put, lk_led
.import lk_ptr, lk_len, lk_vptr, lk_vlen, lk_arg, lk_rsp

PAL_WHITE  = $0000
PAL_YELLOW = $0400
PAL_GREEN  = $0800
PAL_RED    = $0C00

; ------------------------------------------------------------------ RAM
.segment "ZEROPAGE"
sptr:       .res 3          ; string pointer
cur:        .res 2          ; tilemap index of the cursor
attr:       .res 2          ; palette bits of what is printed
tmp:        .res 2

.segment "BSS"
tilemap:    .res 2048       ; BG1 32x32, sent to VRAM every NMI
frame:      .res 2
nmi_flag:   .res 1
phase:      .res 1          ; 0 detecting, 1 waiting for HELLO, 2 running
next_det:   .res 2
next_time:  .res 2
pad_old:    .res 2
boots:      .res 2
kvbuf:      .res 2

.segment "EXRES"            ; $0F00: what a test bench reads
ex_magic:   .res 4          ; "HELO"
ex_detect:  .res 1          ; lk_detect's status
ex_hello:   .res 1          ; 1 = HELLO answered
ex_hstate:  .res 1          ; host state in the HELLO
ex_ntime:   .res 1          ; TIME answers received
ex_time:    .res 16         ; the last TIME payload
ex_boots:   .res 2          ; the counter after the put
ex_kvget:   .res 1          ; KV_GET status
ex_kvput:   .res 1          ; KV_PUT status
ex_putver:  .res 4          ; version KV_PUT answered
ex_lasterr: .res 1
ex_phase:   .res 1
ex_hostver: .res 16

; ------------------------------------------------------------------ header (LoROM, $00:FFA0)
.segment "SDKDESC"          ; $FFA0: the SDK descriptor (SPEC 3)
        .byte "LKSD", 1, $01, 0, 0
        .byte "SDKEXAMP"                      ; app_id 53444b4558414d50: the examples' (SPEC 12.1)
.segment "HEADER"           ; $FFB0
        .byte "00", "LKHE"                     ; maker, game code
        .byte "SD2SNES"                        ; $FFB6: the identification-block mark
        .byte 0, 0, 0                          ; expansion RAM, special version, subtype
        .byte "LINK SDK HELLO       "          ; 21 bytes
        .byte $20                              ; LoROM, SlowROM
        .byte $00                              ; ROM only
        .byte $05                              ; 32 KB
        .byte $00                              ; no SRAM
        .byte $01                              ; North America
        .byte $33                              ; extended header present
        .byte $00                              ; version
        .word $FFFF, $0000                     ; checksum complement, checksum (snesrom.py)
.segment "VECTORS"          ; $FFE0
        .word 0, 0, 0, 0, 0, nmi, 0, 0         ; native: -, -, COP, BRK, ABORT, NMI, -, IRQ
        .word 0, 0, 0, 0, 0, 0, reset, 0       ; emulation

; ------------------------------------------------------------------ code
.segment "CODE"

.macro AT row, col, pal
        rep #$20
        .a16
        lda #(row) * 32 + (col)
        sta cur
        lda #pal
        sta attr
        sep #$20
        .a8
.endmacro

.macro PRINT label
        rep #$20
        .a16
        lda #.loword(label)
        sta sptr
        sep #$20
        .a8
        lda #^label
        sta sptr+2
        jsr print_str
.endmacro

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
        lda #$00
        pha
        plb
        jsr init_ppu
        ldx #0
:       stz ex_magic,x
        inx
        cpx #64
        bcc :-
        lda #'H'
        sta ex_magic+0
        lda #'E'
        sta ex_magic+1
        lda #'L'
        sta ex_magic+2
        lda #'O'
        sta ex_magic+3
        stz phase
        stz nmi_flag
        rep #$20
        .a16
        stz frame
        stz next_det
        stz next_time
        stz pad_old
        sep #$20
        .a8
        AT 1, 2, PAL_YELLOW
        PRINT s_title
        AT 3, 2, PAL_WHITE
        PRINT s_detect
        lda #$81                ; NMI on, auto joypad
        sta $4200
        cli

main:
        jsr wait_nmi
        rep #$20
        .a16
        inc frame
        sep #$20
        .a8
        lda phase
        sta ex_phase
        jne running
        ; ---- phase 0: look for the mailbox every second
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
        AT 3, 13, PAL_GREEN
        PRINT s_open
        jsl lk_open
        bcc main
        lda #1
        sta phase
        AT 5, 2, PAL_WHITE
        PRINT s_host
        jmp main

running:
        jsl lk_poll             ; A = state, C = alive
        php
        pha
        AT 5, 8, PAL_WHITE
        pla
        plp
        bcs :+
        lda #$FF                ; stale / absent: show FF
:       jsr print_hex8
        ; ---- every response waiting
@rx:    jsl lk_recv
        bcs :+
        jmp @pad
:       cmp #LK_OP_HELLO | LK_RSP
        bne :+
        jsr on_hello
        bra @rx
:       cmp #LK_OP_TIME | LK_RSP
        bne :+
        jsr on_time
        bra @rx
:       cmp #LK_OP_KV_GET | LK_RSP
        bne :+
        jsr on_kvget
        bra @rx
:       cmp #LK_OP_KV_PUT | LK_RSP
        bne :+
        jsr on_kvput
        bra @rx
:       lda lk_rsp+LKS_STATUS   ; anything else: show its status
        beq @rx
        jsr show_err
        bra @rx
@pad:   ; ---- the time, once a second
        lda phase
        cmp #2
        bne @btn
        rep #$20
        .a16
        lda frame
        cmp next_time
        sep #$20
        .a8
        bcc @btn
        rep #$20
        .a16
        lda frame
        clc
        adc #60
        sta next_time
        sep #$20
        .a8
        jsl lk_time
@btn:   ; ---- A: blink the LED green for two seconds
        rep #$20
        .a16
        lda $4218
        tax
        eor pad_old
        and $4218
        stx pad_old
        and #$0080
        sep #$20
        .a8
        beq @done
        stz lk_arg+0
        lda #$FF
        sta lk_arg+1
        stz lk_arg+2
        lda #2
        rep #$10
        ldx #2000
        jsl lk_led
@done:  jmp main

on_hello:
        lda lk_rsp+LKS_STATUS
        jne show_err
        lda #1
        sta ex_hello
        lda lk_rsp+LKS_PAYLOAD+1
        sta ex_hstate
        ldx #0
:       lda lk_rsp+LKS_PAYLOAD+8,x
        sta ex_hostver,x
        inx
        cpx #16
        bcc :-
        stz ex_hostver+15
        AT 6, 2, PAL_WHITE
        PRINT s_link
        rep #$20
        .a16
        lda #.loword(ex_hostver)
        sta sptr
        sep #$20
        .a8
        stz sptr+2
        jsr print_str
        AT 7, 2, PAL_WHITE
        PRINT s_services
        lda lk_rsp+LKS_PAYLOAD+5
        jsr print_hex8
        lda lk_rsp+LKS_PAYLOAD+4
        jsr print_hex8
        lda #2
        sta phase
        jsl lk_time
        ; the boot counter: get it, and the answer puts it back + 1
        jsr set_key
        lda #0                  ; player scope
        rep #$10
        ldx #0
        ldy #0                  ; inline
        jsl lk_kv_get
        rts

show_err:
        sta ex_lasterr
        AT 12, 2, PAL_RED
        PRINT s_err
        lda lk_rsp+LKS_OP
        jsr print_hex8
        lda #' '
        jsr putc
        lda lk_rsp+LKS_STATUS
        jsr print_hex8
        rts

on_time:
        lda lk_rsp+LKS_STATUS
        bne show_err
        inc ex_ntime
        ldx #0
:       lda lk_rsp+LKS_PAYLOAD,x
        sta ex_time,x
        inx
        cpx #16
        bcc :-
        AT 9, 2, PAL_WHITE
        PRINT s_time
        rep #$20
        .a16
        lda ex_time+6           ; year
        jsr print_dec16
        sep #$20
        .a8
        lda #'-'
        jsr putc
        lda ex_time+8
        jsr print_dec2
        lda #'-'
        jsr putc
        lda ex_time+9
        jsr print_dec2
        lda #' '
        jsr putc
        lda ex_time+10
        jsr print_dec2
        lda #':'
        jsr putc
        lda ex_time+11
        jsr print_dec2
        lda #':'
        jsr putc
        lda ex_time+12
        jsr print_dec2
        rts

on_kvget:
        lda lk_rsp+LKS_STATUS
        sta ex_kvget
        rep #$20
        .a16
        stz boots
        sep #$20
        .a8
        cmp #LK_OK
        beq @have
        cmp #LK_E_NOTFOUND
        beq @put
        jmp show_err
@have:  rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD      ; value length
        cmp #2
        bne @put16
        lda lk_rsp+LKS_PAYLOAD+8
        sta boots
@put16: sep #$20
        .a8
@put:   rep #$20
        .a16
        inc boots
        lda boots
        sta kvbuf
        sta ex_boots
        lda #.loword(kvbuf)
        sta lk_vptr
        lda #2
        sta lk_vlen
        stz lk_arg+0
        stz lk_arg+2
        sep #$20
        .a8
        lda #$7E
        sta lk_vptr+2
        jsr set_key
        rep #$10
        ldx #$FFFF              ; inline
        jsl lk_kv_put
        AT 10, 2, PAL_WHITE
        PRINT s_boots
        rep #$20
        .a16
        lda boots
        jsr print_dec16
        sep #$20
        .a8
        rts

on_kvput:
        lda lk_rsp+LKS_STATUS
        sta ex_kvput
        beq :+
        jmp show_err
:       rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD
        sta ex_putver
        lda lk_rsp+LKS_PAYLOAD+2
        sta ex_putver+2
        sep #$20
        .a8
        AT 10, 14, PAL_GREEN
        PRINT s_saved
        rep #$20
        .a16
        lda ex_putver
        jsr print_dec16
        sep #$20
        .a8
        rts

set_key:
        rep #$20
        .a16
        lda #.loword(s_key)
        sta lk_ptr
        sep #$20
        .a8
        lda #^s_key
        sta lk_ptr+2
        lda #4
        sta lk_len
        rts

; ------------------------------------------------------------------ text
; print_str: the NUL-terminated string at [sptr] at cur, with attr
print_str:
        .a8
        ldy #0
:       lda [sptr],y
        beq :+
        jsr putc
        iny
        bra :-
:       rts

; putc: A8 = an ASCII character
putc:
        .a8
        phx
        cmp #'a'
        bcc :+
        sbc #$20                ; lower case is drawn as upper case
:       sec
        sbc #32
        cmp #64
        bcc :+
        lda #'?' - 32
:       rep #$20
        .a16
        and #$00FF
        ora attr
        pha
        lda cur
        asl a
        tax
        pla
        sta tilemap,x
        inc cur
        sep #$20
        .a8
        plx
        rts

print_hex8:
        .a8
        pha
        lsr a
        lsr a
        lsr a
        lsr a
        jsr hexdig
        pla
        and #$0F
hexdig: cmp #10
        bcc :+
        adc #6                  ; carry set: +7
:       adc #'0'
        jmp putc

; print_dec2: A8 0-99, two digits
print_dec2:
        .a8
        ldx #0
:       cmp #10
        bcc :+
        sbc #10
        inx
        bra :-
:       pha
        txa
        clc
        adc #'0'
        jsr putc
        pla
        clc
        adc #'0'
        jmp putc

; print_dec16: A16 unsigned, no leading zeros (the hardware divider)
print_dec16:
        .a16
        ldx #0
@div:   sta $4204
        sep #$20
        .a8
        lda #10
        sta $4206
        nop
        nop
        nop
        nop
        nop
        nop
        nop
        nop
        lda $4216               ; remainder
        pha
        inx
        rep #$20
        .a16
        lda $4214               ; quotient
        bne @div
        sep #$20
        .a8
@out:   pla
        clc
        adc #'0'
        jsr putc
        dex
        bne @out
        rep #$20
        .a16
        rts

; ------------------------------------------------------------------ PPU
init_ppu:
        .a8
        lda #$80
        sta $2100               ; forced blank
        stz $4200
        ldx #$2101
:       stz $00,x               ; $2101-$2133 cleared (D = 0: $00,x = $2101..)
        inx
        cpx #$2134
        bcc :-
        stz $2105               ; mode 0
        lda #$04
        sta $2107               ; BG1 map at VRAM word $0400
        lda #$01
        sta $210B               ; BG1 tiles at word $1000
        sta $212C               ; BG1 on the main screen
        lda #$FF
        sta $210E               ; BG1 V scroll -1: the first line shows
        stz $210E
        ; the font, DMA channel 0
        lda #$80
        sta $2115
        ldx #$1000
        stx $2116
        lda #$01
        sta $4300
        lda #$18
        sta $4301
        ldx #.loword(font)
        stx $4302
        lda #^font
        sta $4304
        ldx #font_end - font
        stx $4305
        lda #$01
        sta $420B
        ; palettes: 0 dark blue / white, 1 yellow, 2 green, 3 red
        stz $2121
        ldx #0
:       lda palette,x
        sta $2122
        inx
        cpx #32
        bcc :-
        ; tilemap: spaces
        rep #$20
        .a16
        ldx #0
        lda #0
:       sta tilemap,x
        inx
        inx
        cpx #2048
        bcc :-
        sep #$20
        .a8
        rts

wait_nmi:
        .a8
        stz nmi_flag
:       lda nmi_flag
        beq :-
        rts

nmi:
        rep #$30
        .a16
        .i16
        pha
        phx
        phy
        phb
        phd
        lda #$0000
        tcd
        sep #$20
        .a8
        lda #$00
        pha
        plb
        lda $4210
        lda #$80
        sta $2115
        ldx #$0400
        stx $2116
        lda #$01
        sta $4300
        lda #$18
        sta $4301
        ldx #.loword(tilemap)
        stx $4302
        stz $4304
        ldx #2048
        stx $4305
        lda #$01
        sta $420B
        lda #$0F
        sta $2100
        lda #1
        sta nmi_flag
        rep #$30
        .a16
        pld
        plb
        ply
        plx
        pla
        rti

.segment "RODATA"
s_title:    .byte "SD2SNES+ LINK SDK - HELLO", 0
s_detect:   .byte "DETECT:", 0
s_open:     .byte "OPEN", 0
s_host:     .byte "HOST:", 0
s_link:     .byte "LINK ", 0
s_services: .byte "SERVICES $", 0
s_time:     .byte "TIME ", 0
s_boots:    .byte "BOOTS ", 0
s_saved:    .byte "SAVED V", 0
s_err:      .byte "ERROR OP/ST ", 0
s_key:      .byte "boot", 0
palette:    .word $2800, $7FFF, $3DEF, $0000
            .word $2800, $03FF, $3DEF, $0000
            .word $2800, $03E0, $3DEF, $0000
            .word $2800, $001F, $3DEF, $0000
font:       .incbin "font.bin"
font_end:

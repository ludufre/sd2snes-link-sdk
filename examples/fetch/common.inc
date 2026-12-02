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
        inc nmi_count                   ; frames, for the speed shown
        pld
        plb
        ply
        plx
        pla
        rti


; ------------------------------------------------------------------ a piece of a download
; take_piece: the answer in lk_rsp is a FETCH_READ's or a FILE_READ's (+0 u32 offset in the
; resource, +4 u16 bytes, +12 u16 the bulk offset they are at). Copies the bytes to WRAM $7E8000
; with one DMA (lk_bulk_dma) and returns in psum their checksum: the ones' complement sum of
; 16-bit little-endian words (RFC 1071, a last odd byte as a low byte), byte-swapped when the piece
; starts at an odd offset, so the sum of the pieces is the sum of the whole file whatever their
; sizes (tools/lksum.py computes it on the computer). Cost per 16 KB, SlowROM: the DMA ~0.37 of a
; frame + the sum ~1.2 frames (32 words per unrolled block, 6 cycles a word).
COPY = $7E8000
take_piece:
        .a8
        stz psum
        stz psum+1
        rep #$20
        .a16
        lda lk_rsp+LKS_PAYLOAD+4
        sta tmp
        bne :+
        sep #$20
        rts
        .a16
:       lda #.loword(COPY)
        sta lk_arg+0
        sep #$20
        .a8
        lda #^COPY
        sta lk_arg+2
        ldx lk_rsp+LKS_PAYLOAD+12
        ldy tmp
        jsl lk_bulk_dma
        phb
        lda #^COPY
        pha
        plb                             ; DBR = $7E: the copy
        rep #$20
        .a16
        lda tmp
        lsr a
        sta wcnt                        ; words
        lsr a
        lsr a
        lsr a
        lsr a
        lsr a
        tay                             ; blocks of 32 words
        ldx #0
        cpy #0
        beq @rest
@blk:   lda psum
        clc
        .repeat 32, i
        adc .loword(COPY) + i * 2,x
        .endrepeat
        adc #0                          ; the carries go around (end-around carry)
        adc #0                          ; C = 0 now
        sta psum
        txa
        adc #64
        tax
        dey
        bne @blk
@rest:  lda wcnt
        and #31
        tay
        beq @odd
        lda psum
        clc
@w:     adc .loword(COPY),x
        inx
        inx
        dey
        bne @w
        adc #0
        adc #0
        sta psum
@odd:   lda tmp
        lsr a
        bcc @swap
        lda .loword(COPY),x
        and #$00FF                      ; the last byte, as a word's low byte
        clc
        adc psum
        adc #0
        sta psum
@swap:  lda lk_rsp+LKS_PAYLOAD+0
        lsr a
        bcc @done
        lda psum
        xba                             ; an odd offset: the resource's words are this piece's swapped
        sta psum
@done:  plb
        sep #$20
        .a8
        rts

; add_sum: A16 = a piece's psum added to the 16-bit total at X (bank $00), end-around carry
add_sum:
        .a16
        lda psum
        clc
        adc a:0,x
        adc #0
        sta a:0,x
        rts

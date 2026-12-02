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

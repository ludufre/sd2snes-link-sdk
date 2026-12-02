# lksum.py -- the examples' checksum of a download: the ones' complement sum of 16-bit little-endian
# words (RFC 1071 without the final complement), a last odd byte counted as a word's low byte.
# SPDX-License-Identifier: MIT
#
# Why this one: a 65816 adds a word per ADC and lets the carry go around (end-around carry), so a
# piece of 16 KB costs ~1.2 frames instead of the ~16 of a byte loop; and the sum of pieces does not
# depend on their sizes or their order (a piece at an odd offset is summed and byte-swapped), so the
# game may sum each piece as it arrives. take_piece in examples/fetch/common.inc is the game's side.
from __future__ import annotations


def fold(s: int) -> int:
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return s


def lksum(data: bytes) -> int:
    """The checksum of a whole file."""
    if len(data) & 1:
        data = data + b"\0"
    return fold(sum(int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)))


def piece_sum(piece: bytes, offset: int) -> int:
    """What take_piece returns for a piece at `offset` of the resource (the 65816's algorithm)."""
    s = lksum(piece)
    return ((s & 0xFF) << 8 | s >> 8) if offset & 1 else s


def add(total: int, s: int) -> int:
    """add_sum: two sums with the end-around carry."""
    return fold(total + s)

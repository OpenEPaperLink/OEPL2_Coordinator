"""Group5 1-bpp encoder: a Python port of g5enc.inl (OpenEPaperLink ESP32_AP-Flasher/src/g5).
The tag decodes it with g5dec.c. Lossless; the bit values pass through unchanged.

Written by Larry Bank. Copyright (c) 2024 BitBank Software, Inc. (the original C encoder).
Use of this software is governed by the Business Source License included in the file ./LICENSE. As of the Change Date
specified in that file, in accordance with the Business Source License, use of this software will be governed by the
Apache License, Version 2.0, included in the file ./APL.txt."""

_VTABLE = (3, 7, 3, 6, 3, 3, 1, 1, 2, 3, 2, 6, 2, 7)  # code, length for V(-3) .. V(3)


class _Bits:
    def __init__(self):
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, code, length):
        self.acc = (self.acc << length) | (code & ((1 << length) - 1))
        self.n += length
        while self.n >= 8:
            self.n -= 8
            self.out.append((self.acc >> self.n) & 0xFF)
        self.acc &= (1 << self.n) - 1

    def flush(self):
        # the C encoder writes whole bytes, then one more byte holding the remaining (possibly zero) bits
        self.out.append((self.acc << (8 - self.n)) & 0xFF if self.n else 0)
        self.acc = self.n = 0


def _flips(row, width):
    """Positions where the colour changes, starting with a run of 1 bits ('white'), padded with width."""
    out = []
    x = 0
    colour = 1
    while x < width:
        start = x
        while x < width and ((row[x >> 3] >> (7 - (x & 7))) & 1) == colour:
            x += 1
        out.append(x)
        colour ^= 1
        if start == x and x == width:
            break
    if not out or out[-1] != width:
        out.append(width)
    return out + [width] * 4


def encode(data, width, height):
    """data: height rows of ceil(width/8) bytes. Returns the G5 stream."""
    pitch = (width + 7) // 8
    hlen = width.bit_length()
    bb = _Bits()
    ref = [width] * (width + 8)
    for y in range(height):
        cur = _flips(data[y * pitch:(y + 1) * pitch], width)
        cur += [width] * 4
        a0 = 0
        ic = ir = 0
        while a0 < width:
            b2 = ref[ir + 1]
            a1 = cur[ic]
            if b2 < a1:  # pass mode
                a0 = b2
                ir += 2
                bb.put(1, 4)
                continue
            dx = ref[ir] - a1
            if dx > 3 or dx < -3:  # horizontal mode
                bb.put(1, 3)
                run1 = cur[ic] - a0
                run2 = cur[ic + 1] - cur[ic]
                if run1 < 8:
                    if run2 < 8:
                        bb.put(0, 2); bb.put(run1, 3); bb.put(run2, 3)
                    else:
                        bb.put(1, 2); bb.put(run1, 3); bb.put(run2, hlen)
                else:
                    if run2 < 8:
                        bb.put(2, 2); bb.put(run1, hlen); bb.put(run2, 3)
                    else:
                        bb.put(3, 2); bb.put(run1, hlen); bb.put(run2, hlen)
                a0 = cur[ic + 1]
                if a0 != width:
                    ic += 2
                    while ref[ir] != width and ref[ir] <= a0:
                        ir += 2
            else:  # vertical mode
                i = (dx + 3) * 2
                bb.put(_VTABLE[i], _VTABLE[i + 1])
                a0 = a1
                if a0 != width:
                    if ir != 0:
                        ir -= 2
                    ir += 1
                    ic += 1
                    while ref[ir] <= a0 and ref[ir] != width:
                        ir += 2
        ref = cur
    bb.flush()
    return bytes(bb.out)

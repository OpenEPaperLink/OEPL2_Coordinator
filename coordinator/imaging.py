# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Image -> OEPL raw 2bpp buffer (black plane, red plane), same layout and rotation as the OEPL AP
(ESP32_AP-Flasher makeimage.cpp / colorquant.h): rows of width/8 bytes, MSB first, bit 1 = ink.

render() is the single path from a picture to what the tag shows: geometry (fit, zoom, position, rotation),
tone (brightness, contrast, saturation), then dithering to the tag's palette (dither.py). The upload dialog's
live preview and the queued image both come from it, so the preview is exactly what the tag will show.

Palette index -> planes: bit 0 of the index is the first (black) plane, bit 1 the second (accent) plane. So BWR and
BWY are 0 white, 1 black, 2 accent; a 4-colour panel's index 3 sets both planes (its firmware must agree)."""
import os
import sys

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

import dither as dith
try:  # optional, under its own license (third_party/g5/README.md): without it, images go as zlib or raw
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "third_party", "g5"))
    import g5
except ImportError:
    g5 = None
import zlib

from proto import DATATYPE_G5, DATATYPE_ZLIB, HW_TYPES

DATATYPE_RAW_2BPP = 0x21
DEFAULT_PALETTE = [(255, 255, 255), (0, 0, 0), (255, 0, 0)]
FITS = ("cover", "contain", "stretch")
DEFAULTS = {"fit": "cover", "scale": 1.0, "offset_x": 0.0, "offset_y": 0.0, "rotate": 0, "brightness": 0,
            "contrast": 0, "saturation": 0, "dither": "fs", "accents": True}


def dims(hw):
    """(width, height, rotation) from a dims tuple, or from the OEPL hw type table."""
    if isinstance(hw, tuple):
        return hw
    _, w, h, rot = HW_TYPES[hw]
    return w, h, rot


# Buffer rotation (identify TLV 04, OEPL "rotatebuffer"): quarter turns from the picture the user sees into the
# tag's buffer. Odd turns swap the buffer's width and height.
def buf_size(w, h, rot):
    """(buffer width, buffer height) for a w x h picture."""
    return (h, w) if rot % 2 else (w, h)


def buf_to_image(w, h, rot):
    """f(x, y) -> the picture pixel that buffer pixel (x, y) shows."""
    if rot not in (0, 1, 2, 3):
        raise ValueError("buffer rotation %r: 0..3" % rot)
    return {0: lambda x, y: (x, y),
            1: lambda x, y: (w - 1 - y, x),
            2: lambda x, y: (w - 1 - x, h - 1 - y),
            3: lambda x, y: (y, h - 1 - x)}[rot]


def options(raw=None):
    """Validate/normalise render options from a dict of strings or values (form fields or JSON)."""
    raw = raw or {}
    o = dict(DEFAULTS)

    def num(k, lo, hi, cast=float):
        if k in raw and raw[k] not in (None, ""):
            try:
                o[k] = max(lo, min(hi, cast(raw[k])))
            except (TypeError, ValueError):
                raise ValueError("%s must be a number" % k) from None

    fit = raw.get("fit", o["fit"])
    o["fit"] = {"fill": "cover", "fit": "contain"}.get(fit, fit)
    if o["fit"] not in FITS:
        raise ValueError("fit must be one of %s" % ", ".join(FITS))
    num("scale", 0.1, 8.0)
    num("offset_x", -1.0, 1.0)
    num("offset_y", -1.0, 1.0)
    num("brightness", -100, 100)
    num("contrast", -100, 100)
    num("saturation", -100, 100)
    num("rotate", 0, 270, int)
    if o["rotate"] % 90:
        raise ValueError("rotate is 0, 90, 180 or 270")
    d = raw.get("dither", o["dither"])
    o["dither"] = {"1": "fs", "0": "none", True: "fs", False: "none", "floyd-steinberg": "fs", "bayer": "ordered"}.get(d, d)
    if o["dither"] not in dith.METHODS:
        raise ValueError("dither must be one of %s" % ", ".join(dith.METHODS))
    a = raw.get("accents", True)
    o["accents"] = a not in (False, "0", "false", 0)
    return o


def _flatten(img):
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P", "PA"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    return img.convert("RGB")


def compose(img, size, o):
    """Geometry: rotate, scale to fit/cover/stretch times the zoom, place by offset (-1 left/top .. 1 right/bottom)."""
    w, h = size
    img = _flatten(img)
    if o["rotate"]:
        img = img.rotate(-o["rotate"], expand=True)
    sw, sh = img.size
    if o["fit"] == "stretch":
        nw, nh = w * o["scale"], h * o["scale"]
    else:
        f = (max if o["fit"] == "cover" else min)(w / sw, h / sh) * o["scale"]
        nw, nh = sw * f, sh * f
    nw, nh = max(1, round(nw)), max(1, round(nh))
    x0 = round((w - nw) * (o["offset_x"] + 1) / 2)
    y0 = round((h - nh) * (o["offset_y"] + 1) / 2)
    # crop to the visible part first (cheap for big photos), then resample
    sx, sy = sw / nw, sh / nh
    cl, ct = max(0, -x0), max(0, -y0)
    cr, cb = min(nw, w - x0), min(nh, h - y0)
    canvas = Image.new("RGB", (w, h), (255, 255, 255))
    if cr <= cl or cb <= ct:
        return canvas
    box = (cl * sx, ct * sy, cr * sx, cb * sy)
    part = img.resize((cr - cl, cb - ct), Image.LANCZOS, box=box)
    canvas.paste(part, (x0 + cl, y0 + ct))
    return canvas


def adjust(img, o):
    if o["brightness"]:
        img = ImageEnhance.Brightness(img).enhance(1 + o["brightness"] / 100)
    if o["contrast"]:
        img = ImageEnhance.Contrast(img).enhance(1 + o["contrast"] / 100)
    if o["saturation"]:
        img = ImageEnhance.Color(img).enhance(1 + o["saturation"] / 100)
    return img


def render(img, hw, palette=None, opts=None):
    """Picture -> quantised display image (mode P, palette indices in the tag's colour order) at the tag's size."""
    o = options(opts)
    w, h, _ = dims(hw)
    pal = [tuple(c) for c in (palette or DEFAULT_PALETTE)]
    rgb = adjust(compose(img, (w, h), o), o)
    idx = dith.dither(rgb, pal, o["dither"], o["accents"])
    q = Image.frombytes("P", (w, h), idx)
    flat = [c for p in pal for c in p]
    q.putpalette(flat + [0] * (768 - len(flat)))
    return q


def prepare(img, hw, fit="cover", rotate=0, dither=True, palette=None):
    """Older entry point (kept for scripts): fit + rotate + Floyd-Steinberg or no dithering."""
    return render(img, hw, palette, {"fit": fit, "rotate": rotate, "dither": "fs" if dither else "none"})


def to_buffer(q, hw):
    """Quantised display image -> raw 2bpp bytes for the tag."""
    w, h, rot = dims(hw)
    px = q.load()
    bufw, bufh = buf_size(w, h, rot)
    at = buf_to_image(w, h, rot)
    get = lambda x, y: px[at(x, y)]
    row = (bufw + 7) // 8
    black, red = bytearray(row * bufh), bytearray(row * bufh)
    for y in range(bufh):
        for x in range(bufw):
            c = get(x, y)
            if c & 1:
                black[y * row + x // 8] |= 0x80 >> (x % 8)
            if c & 2:
                red[y * row + x // 8] |= 0x80 >> (x % 8)
    return bytes(black + red)


def from_buffer(buf, hw, palette=None):
    """The inverse of to_buffer (tests, debugging): raw 2bpp bytes -> RGB image as the tag would show it."""
    w, h, rot = dims(hw)
    pal = [tuple(c) for c in (palette or DEFAULT_PALETTE)]
    bufw, bufh = buf_size(w, h, rot)
    at = buf_to_image(w, h, rot)
    row = (bufw + 7) // 8
    plane = row * bufh
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(bufh):
        for x in range(bufw):
            o, bit = y * row + x // 8, 0x80 >> (x % 8)
            c = (1 if buf[o] & bit else 0) | (2 if buf[plane + o] & bit else 0)
            c = c if c < len(pal) else 1
            px[at(x, y)] = pal[c]
    return im


def preview(q):
    return q.convert("RGB")


def test_card(hw, text="OEPL2", palette=None):
    """A simple test image: frame, diagonal, black/accent text, so orientation problems are obvious."""
    w, h, _ = dims(hw)
    pal = [tuple(c) for c in (palette or DEFAULT_PALETTE)]
    accent = pal[2] if len(pal) > 2 else (0, 0, 0)
    name = {(255, 0, 0): "red", (255, 255, 0): "yellow", (0, 0, 0): "black"}.get(accent, "colour")
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, w - 1, h - 1], outline="black", width=3)
    d.rectangle([0, 0, w // 4, h // 6], fill=accent)
    if len(pal) > 3:  # a 4th colour: a block top right
        d.rectangle([w - w // 4, 0, w - 1, h // 6], fill=pal[3])
    d.line([0, h - 1, w - 1, 0], fill="black", width=2)
    try:
        f = ImageFont.truetype("DejaVuSans-Bold.ttf", max(14, h // 5))
    except OSError:
        f = ImageFont.load_default()
    d.text((w // 10, h // 3), text, fill="black", font=f)
    d.text((w // 10, h // 3 + h // 4), "top-left = " + name, fill=accent, font=ImageFont.load_default())
    return im


def max_line_flips(buf, bufw):
    """Most colour changes in one line of a buffer of bufw-pixel lines (MSB first, starting from white)."""
    bpl = (bufw + 7) // 8  # rows are padded to whole bytes (to_buffer, g5.encode)
    most = 0
    for o in range(0, len(buf) - bpl + 1, bpl):
        v = int.from_bytes(buf[o:o + bpl], "big")
        most = max(most, bin(v ^ (v >> 1)).count("1"))
    return most


def payload(buf, hw, allow_g5=True, zlib_wbits=None, g5_max_flips=None):
    """Raw 2bpp buffer -> (data, datatype) for the tag: the smallest of raw, G5 and (with zlib_wbits) zlib.
    G5 framing as the OEPL AP: 6-byte header (size, w, h, bpp=2), then both planes as one 2*height image.
    zlib: rawLen(4 LE), then an RFC 1950 stream of the buffer with a window of at most 2^zlib_wbits bytes."""
    w, h, rot = dims(hw)
    bufw = buf_size(w, h, rot)[0]
    lines = len(buf) // ((bufw + 7) // 8)  # rows padded to whole bytes
    best = (buf, DATATYPE_RAW_2BPP)
    allow_g5 = allow_g5 and g5 is not None
    if allow_g5 and g5_max_flips is not None and max_line_flips(buf, bufw) > g5_max_flips:
        allow_g5 = False  # a line the tag's decoder can't hold: raw (or zlib) instead
    if allow_g5:
        enc = g5.encode(buf, bufw, lines)
        hdr = bytes([6]) + (lines // 2).to_bytes(2, "little") + bufw.to_bytes(2, "little") + bytes([2]) if rot % 2 else \
              bytes([6]) + bufw.to_bytes(2, "little") + (lines // 2).to_bytes(2, "little") + bytes([2])
        if len(hdr) + len(enc) < len(best[0]):
            best = (hdr + enc, DATATYPE_G5)
    if zlib_wbits:
        z = zlib.compressobj(9, zlib.DEFLATED, max(9, min(15, zlib_wbits)), 9)
        enc = len(buf).to_bytes(4, "little") + z.compress(bytes(buf)) + z.flush()
        if len(enc) < len(best[0]):
            best = (enc, DATATYPE_ZLIB)
    return best

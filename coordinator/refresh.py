# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Display refresh modes (OEPL2_Protocol spec/09-refresh-modes.md): which of a tag's modes to ask for, and the option TLVs that
carry the choice in IMAGE and REDRAW.

A tag describes its modes in identify TLV 0F; the choice here looks only at those descriptions (caps, inks, time,
temperature range), never at a chip or a mode number, so a new tag or mode needs no change here. Mode 0, the panel's
normal full refresh, is always there and always clears.

Choices (per tag, overridable per upload):
  auto     the shortest mode that renders the image's inks right, at the tag's temperature. Never experimental (caps
           bit6), unbalanced (bit7) or shadow-leaving (bit8) modes, since mode 0 always fits; weaker-colour modes
           (bit4) only for images with just white and black
  best     mode 0
  fastest  the shortest mode that renders the inks right, unbalanced and shadow-leaving ones included
  preview  the shortest mode of all, then the quickest clearing mode that renders the inks right (tags that take
           several modes in one go: flags bit1)
  mode:N   mode N by hand (expert)
The tag itself enforces its burn-in limit (maxRow): when it is reached it runs mode 0 instead, and CHECKIN TLV 09 says so.
"""
import struct

# identify TLV 0F flags
RF_REDRAW_OPTS, RF_SEQUENCE = 0x01, 0x02
# caps per mode
CAP_CLEARS, CAP_FLASHES, CAP_DIFFERENTIAL, CAP_RECT, CAP_WEAK, CAP_KEEPS_OTHER, CAP_EXPERIMENTAL, CAP_UNBALANCED, \
    CAP_SHADOWS = (1 << i for i in range(9))
CAP_NAMES = {CAP_CLEARS: "clears ghosting", CAP_FLASHES: "flashes visibly", CAP_DIFFERENTIAL: "only changed pixels",
             CAP_RECT: "rectangle", CAP_WEAK: "weaker colours", CAP_KEEPS_OTHER: "other inks stay as they are",
             CAP_EXPERIMENTAL: "experimental", CAP_UNBALANCED: "wears the display, use sparingly",
             CAP_SHADOWS: "leaves shadows of the picture before"}
# option TLVs in IMAGE / REDRAW
OPT_MODES, OPT_RECT, OPT_CLEAR_LIMIT = 0x01, 0x02, 0x03
MAX_SEQUENCE = 4
CHOICES = ("auto", "best", "fastest", "preview")
CHOICE_LABELS = {"auto": "automatic", "best": "best quality", "fastest": "fastest", "preview": "quick preview, then full"}


def parse_modes(v):
    """Identify TLV 0F -> {"flags", "modes": [...]}, or None when malformed."""
    if len(v) < 2 or v[1] < 9:
        return None
    flags, n = v[0], v[1]
    modes = []
    for o in range(2, len(v) - n + 1, n):
        mid, caps, inks, t, max_row, tmin, tmax = struct.unpack("<BHBHBbb", v[o:o + 9])
        modes.append({"id": mid, "caps": caps, "cap_names": [s for b, s in CAP_NAMES.items() if caps & b],
                      "inks": inks, "time_s": t / 10, "max_row": max_row, "t_min": tmin, "t_max": tmax})
    if not any(m["id"] == 0 for m in modes):  # mode 0 is always there, even if a tag leaves it out
        every = 0
        for m in modes:
            every |= m["inks"]
        modes.insert(0, {"id": 0, "caps": CAP_CLEARS, "cap_names": [CAP_NAMES[CAP_CLEARS]], "inks": every or 0xFF,
                         "time_s": 0, "max_row": 0, "t_min": -128, "t_max": 127})
    return {"flags": flags, "redraw_opts": bool(flags & RF_REDRAW_OPTS), "sequence": bool(flags & RF_SEQUENCE),
            "modes": modes}


def parse_done(v):
    """CHECKIN TLV 09 -> {"mode", "time_s", "since_clear"}: what really ran."""
    if len(v) < 4:
        return None
    mode, t, since = struct.unpack("<BHB", v[:4])
    return {"mode": mode, "time_s": t / 10, "since_clear": since}


def inks_used(buf, size):
    """Bit i set = palette index i occurs in a raw 2bpp buffer (black plane, then accent plane; imaging.to_buffer).
    size = (width, height, rotation) as imaging.dims gives it."""
    w, h, rot = size
    bufw, bufh = (h, w) if rot % 2 else (w, h)  # imaging.buf_size
    row = (bufw + 7) // 8
    plane = row * bufh
    b = int.from_bytes(buf[:plane], "big")
    a = int.from_bytes(buf[plane:2 * plane], "big")
    rowmask = ((1 << bufw) - 1) << (row * 8 - bufw)  # padding bits at a row's end are no pixels
    m = int.from_bytes(rowmask.to_bytes(row, "big") * bufh, "big")
    out = 0
    for i, v in enumerate((m & ~b & ~a, b & ~a, a & ~b, a & b)):
        if v:
            out |= 1 << i
    return out


def _fits(m, inks, temp, screen_inks, all_inks):
    need = inks
    if m["caps"] & CAP_KEEPS_OTHER:  # pixels in an ink it can't drive keep what the screen shows now
        need |= screen_inks if screen_inks is not None else all_inks  # unknown: assume every colour is on it
    if need & ~m["inks"]:
        return False
    return temp is None or m["t_min"] <= temp <= m["t_max"]


def _shortest(modes):
    return min(modes, key=lambda m: (m["time_s"] or 1e9, m["id"]))


def choose(rf, choice, inks, temp=None, screen_inks=None):
    """The mode ids to ask for (1..4, in order), or [0] for the normal refresh."""
    if not rf:
        return [0]
    modes = rf["modes"]
    if choice.startswith("mode:"):
        mid = int(choice[5:])
        if not any(m["id"] == mid for m in modes):
            raise ValueError("the tag has no refresh mode %d" % mid)
        return [mid]
    if choice == "best":
        return [0]
    usable = [m for m in modes if m["id"] != 0 and not m["caps"] & CAP_EXPERIMENTAL]
    if choice == "preview":
        if not rf["sequence"] or not usable:
            return [0]
        quick = [m for m in usable if temp is None or m["t_min"] <= temp <= m["t_max"]]
        if not quick:
            return [0]
        first, last = _shortest(quick)["id"], _clearing(rf, inks, temp, screen_inks)
        return [first, last] if first != last else [last]
    full = next(m for m in modes if m["id"] == 0)
    fit = [m for m in usable if _fits(m, inks, temp, screen_inks, full["inks"])]
    if choice == "auto":
        fit = [m for m in fit if not m["caps"] & (CAP_UNBALANCED | CAP_SHADOWS) and
               (not m["caps"] & CAP_WEAK or not inks & ~0b11)]
    elif choice != "fastest":
        raise ValueError("unknown refresh choice %r (known: %s, mode:<id>)" % (choice, ", ".join(CHOICES)))
    best = _shortest(fit) if fit else None
    if best is None or (full["time_s"] and best["time_s"] >= full["time_s"]):
        return [0]
    return [best["id"]]


def _clearing(rf, inks, temp, screen_inks):
    """The quickest mode that clears ghosting and renders these inks right; 0 if none beats mode 0."""
    full = next(m for m in rf["modes"] if m["id"] == 0)
    fit = [m for m in rf["modes"] if m["id"] != 0 and m["caps"] & CAP_CLEARS and
           not m["caps"] & (CAP_EXPERIMENTAL | CAP_UNBALANCED | CAP_SHADOWS) and
           (not m["caps"] & CAP_WEAK or not inks & ~0b11) and _fits(m, inks, temp, screen_inks, full["inks"])]
    best = _shortest(fit) if fit else None
    return best["id"] if best and (not full["time_s"] or best["time_s"] < full["time_s"]) else 0


def clearing_mode(rf, temp=None, screen_inks=None):
    """The quickest mode that clears ghosting and renders what is on the screen (for a cleaning REDRAW)."""
    if not rf:
        return 0
    full = next(m for m in rf["modes"] if m["id"] == 0)
    shown = screen_inks if screen_inks is not None else full["inks"]  # unknown: every colour the panel has
    return _clearing(rf, shown, temp, shown)


def options(modes, clear_limit=0):
    """Option TLVs for IMAGE / REDRAW; empty when the tag would do the same without them."""
    out = b""
    if modes and modes != [0]:
        out += bytes([OPT_MODES, len(modes)] + modes[:MAX_SEQUENCE])
    if clear_limit:
        out += bytes([OPT_CLEAR_LIMIT, 1, clear_limit])
    return out


def describe(rf, ids):
    names = {m["id"]: m for m in (rf or {}).get("modes", [])}
    parts = []
    for i in ids:
        m = names.get(i)
        parts.append("mode %d" % i + (" (%.1f s)" % m["time_s"] if m and m["time_s"] else ""))
    return " then ".join(parts)

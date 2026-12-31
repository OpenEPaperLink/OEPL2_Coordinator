# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Segmented displays (identify TLV 17 SEGMENTS, command 19 SEGMENTS).

A segmented tag describes its display: how many 7-segment digits it has, in which groups (a large and a small price
row, two small digits, ...), each group's decimal point and leading "1", and its icons by name. The coordinator
renders text into segment patterns and sends them in one command: `id(4) digits(n) icons(2)`, a digit's bit0..6 being
segments a..g (a top, b upper right, c lower right, d bottom, e lower left, f upper left, g middle) and icon bit i the
i-th icon name. A set bit is black. Icon "bg" makes the background black; with `inverted` the coordinator sets it and
sends every other segment inverted, so the content shows white on black.
"""
import struct

CMD_SEGMENTS = 19
KINDS = {0: "large", 1: "small", 2: "smallest"}

# 7-segment patterns, bit0..6 = a..g (a top, b upper right, c lower right, d bottom, e lower left, f upper left,
# g middle). The tag's segdisp.c segChar() has its own few shapes for its own screens.
DIGITS = [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F]
# Upper and lower case each get their own shape where 7 segments can tell them apart (H h, U u, O o, C c, N n, I i,
# A a, E e, L l, T t ...); where they can't, both cases share the readable one (B = b, D = d, R = r, S = s, Y = y).
FONT = {
    "A": 0x77, "a": 0x5F, "B": 0x7C, "b": 0x7C, "C": 0x39, "c": 0x58, "D": 0x5E, "d": 0x5E, "E": 0x79, "e": 0x7B,
    "F": 0x71, "f": 0x71, "G": 0x3D, "g": 0x6F, "H": 0x76, "h": 0x74, "I": 0x30, "i": 0x10, "J": 0x1E, "j": 0x0E,
    "K": 0x75, "k": 0x75, "L": 0x38, "l": 0x30, "M": 0x15, "m": 0x15, "N": 0x37, "n": 0x54, "O": 0x3F, "o": 0x5C,
    "P": 0x73, "p": 0x73, "Q": 0x67, "q": 0x67, "R": 0x50, "r": 0x50, "S": 0x6D, "s": 0x6D, "T": 0x78, "t": 0x78,
    "U": 0x3E, "u": 0x1C, "V": 0x3E, "v": 0x1C, "W": 0x2A, "w": 0x2A, "X": 0x76, "x": 0x76, "Y": 0x6E, "y": 0x6E,
    "Z": 0x5B, "z": 0x5B,
}
OTHER = {" ": 0, "-": 0x40, "_": 0x08, "=": 0x48, "°": 0x63, "'": 0x20, '"': 0x22, "[": 0x39, "]": 0x0F,
         "(": 0x39, ")": 0x0F, "?": 0x53, "/": 0x52, "|": 0x30}
# letters that read badly on 7 segments (they look like other glyphs or a digit): accepted, flagged in the UI
POOR = set("KkMmVvWwXxZz")


def char_segments(ch):
    if ch.isdigit() and ch.isascii():
        return DIGITS[int(ch)]
    if ch in FONT:
        return FONT[ch]
    if ch in OTHER:
        return OTHER[ch]
    raise ValueError("%r can't be shown on 7 segments (digits, letters, space and - _ = ° ' \" [ ] ( ) ? / |)" % ch)


def parse_desc(v):
    """Identify TLV 17 -> layout dict, or None when it is malformed."""
    v = bytes(v)
    if len(v) < 4 or v[0] != 1:
        return None
    nd, ni, ng = v[1], v[2], v[3]
    o = 4
    if len(v) < o + 6 * ng or ni > 16:
        return None
    raw = [v[o + 6 * i:o + 6 * i + 6] for i in range(ng)]
    names = v[o + 6 * ng:].decode("ascii", "replace").split(",") if len(v) > o + 6 * ng else []
    names = (names + ["icon%d" % i for i in range(len(names), ni)])[:ni]
    def icon(i):
        return names[i] if i < ni else None
    groups = []
    for first, count, kind, dot, dot_after, one in raw:
        if first + count > nd:
            return None
        groups.append({"first": first, "count": count, "kind": KINDS.get(kind, "group%d" % kind),
                       "dot": icon(dot), "dot_after": dot_after if dot < ni else None, "one": icon(one)})
    return {"digits": nd, "icons": names, "groups": groups}


def _group_text(g, text):
    """Text for one group -> (patterns for its digits, icon names it sets). Without a decimal point right-aligned,
    like a price; with one ('.' or ',') aligned on the group's decimal point. A leading '1' that does not fit uses the
    group's "1" in front."""
    text = str(text if text is not None else "")
    chars, dot = [], None
    for ch in text:
        if ch in ".,":
            if dot is not None or not g["dot"]:
                raise ValueError("the %s row has %s decimal point" % (g["kind"], "one" if dot is not None else "no"))
            dot = len(chars)
        else:
            chars.append(ch)
    icons = []
    before, after = (chars, []) if dot is None else (chars[:dot], chars[dot:])
    room = g["count"] if dot is None else g["dot_after"] + 1
    if len(before) == room + 1 and before[0] == "1" and g["one"]:
        before = before[1:]
        icons.append(g["one"])
    if len(before) > room or len(after) > g["count"] - room:
        raise ValueError("%r does not fit the %s row (%d digits%s)" % (
            text, g["kind"], g["count"], ", the point after digit %d" % room if dot is not None else ""))
    if dot is not None:
        icons.append(g["dot"])
    cells = [" "] * (room - len(before)) + before + after
    cells += [" "] * (g["count"] - len(cells))
    return [char_segments(c) for c in cells], icons


def render(layout, groups=None, icons=None, inverted=False):
    """-> (digit patterns, icon mask). groups: text per group, a list in the layout's order or a dict by kind
    (large, small, smallest); icons: names to show."""
    digits = [0] * layout["digits"]
    names = layout["icons"]
    want = []
    if isinstance(groups, dict):
        unknown = set(groups) - {g["kind"] for g in layout["groups"]}
        if unknown:
            raise ValueError("unknown row %r (this tag has %s)" % (sorted(unknown)[0],
                                                                    ", ".join(g["kind"] for g in layout["groups"])))
        groups = [groups.get(g["kind"], "") for g in layout["groups"]]
    groups = list(groups or [])
    if len(groups) > len(layout["groups"]):
        raise ValueError("this tag has %d rows" % len(layout["groups"]))
    for g, text in zip(layout["groups"], groups):
        pats, ic = _group_text(g, text)
        digits[g["first"]:g["first"] + g["count"]] = pats
        want += ic
    for n in icons or []:
        if n not in names:
            raise ValueError("unknown icon %r (this tag has %s)" % (n, ", ".join(names)))
        want.append(n)
    mask = 0
    for n in set(want):
        mask |= 1 << names.index(n)
    if inverted:
        digits = [d ^ 0x7F for d in digits]
        mask ^= (1 << len(names)) - 1
        if "bg" in names:
            mask |= 1 << names.index("bg")
    return digits, mask


def encode(content_id, digits, mask):
    return bytes([CMD_SEGMENTS]) + struct.pack("<I", content_id) + bytes(digits) + struct.pack("<H", mask)


def normalise(layout, args):
    """Command arguments (API) -> the arguments as kept (args) and the rendered (digits, mask)."""
    if not isinstance(args, dict):
        raise ValueError("segments: {groups, icons, inverted}")
    groups = args.get("groups")
    if groups is not None and not isinstance(groups, (list, dict)):
        raise ValueError("groups: a list of texts (one per row) or {row: text}")
    icons = args.get("icons") or []
    if not isinstance(icons, list) or not all(isinstance(i, str) for i in icons):
        raise ValueError("icons: a list of icon names")
    inverted = bool(args.get("inverted"))
    digits, mask = render(layout, groups, icons, inverted)
    if isinstance(groups, dict):
        groups = [groups.get(g["kind"], "") for g in layout["groups"]]
    keep = {"groups": [str(g if g is not None else "") for g in (groups or [])], "icons": sorted(set(icons)),
            "inverted": inverted}
    return keep, digits, mask


def label(args):
    rows = " | ".join(g for g in args["groups"] if g.strip()) or "blank"
    return "segments: %s%s%s" % (rows, " + " + ", ".join(args["icons"]) if args["icons"] else "",
                                 " (inverted)" if args["inverted"] else "")

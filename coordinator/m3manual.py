# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Setting up an M3 of a type nobody knows (OEPL2_Protocol spec/14, draft): the pure part of m3setup's manual flow.

The tag can only use display drivers its firmware has; what the wizard finds are the settings: driver and its init
variant, resolution, orientation, offsets, colours. They go into the infopage's display block (0x50), which the
universal firmware reads in place of the stock fields, together with a made-up stock part (id bytes from the label,
the same controller, colours, resolution and capabilities) and, optionally, the label block (0x60).
"""
import m3types

# e-paper panel resolutions seen in the wild (landscape); the user's size in mm narrows them down
RESOLUTIONS = [(152, 152), (200, 200), (250, 122), (296, 128), (296, 152), (296, 160), (264, 176), (300, 200),
               (360, 184), (384, 168), (400, 300), (416, 240), (480, 280), (522, 152), (600, 448), (640, 384),
               (648, 480), (680, 480), (792, 272), (800, 480), (880, 528), (960, 640), (960, 672), (960, 680),
               (1200, 825), (1304, 984), (1360, 480), (1448, 1072), (1600, 1200)]
# the universal firmware's display drivers (tagtype_db.cpp), with the controller byte that selects the init variant
FAMILIES = [
    {"key": "ssd_a", "name": "SSD16xx", "controller": 0x12, "driver": "unissd"},
    {"key": "ssd_b", "name": "SSD16xx (other init)", "controller": 0x19, "driver": "unissd"},
    {"key": "uc8179", "name": "UC8179", "controller": 0x10, "driver": "uc8179"},
    {"key": "uc8159", "name": "UC8159", "controller": 0x11, "driver": "uc8159"},
    {"key": "uc8151", "name": "UC8151", "controller": 0x0D, "driver": "uc8151"},
    {"key": "uc_var43", "name": "UC variant (as the 4.3\")", "controller": 0x0E, "driver": "uc_var43"},
    {"key": "uc8159_var", "name": "UC8159 variant (600x448)", "controller": 0x17, "driver": "uc8159_var"},
    {"key": "bwry", "name": "BWRY (four colours)", "controller": 0x17, "driver": "bwry"},
    {"key": "ssd_dual", "name": "two SSD16xx controllers", "controller": 0x19, "driver": "dualssd"},
    {"key": "uc_dual_bwry", "name": "two UC controllers, BWRY (5.8\" strip)", "controller": 0x1B, "driver": "dualucbwry"},
]
FAMILY = {f["key"]: f for f in FAMILIES}


def resolution_candidates(width=None, height=None, mm_w=None, mm_h=None):
    """[(w, h)]: the resolution given, else the known ones with the screen's aspect (3 %) and 90-200 dpi."""
    if width and height:
        return [(int(width), int(height))]
    if not (mm_w and mm_h):
        return list(RESOLUTIONS)
    a, b = max(mm_w, mm_h), min(mm_w, mm_h)
    out = []
    for w, h in RESOLUTIONS:
        if abs((w / h) - (a / b)) / (a / b) > 0.03:
            continue
        dpi = w / (a / 25.4)
        if 90 <= dpi <= 200:
            out.append((abs(dpi - 125), (w, h)))  # most M3 panels are near 125 dpi
    return [r for _, r in sorted(out)]


SSD_DRIVERS = {"unissd", "dualssd"}  # BUSY active high; the UC drivers' BUSY is active low


def busy_kind(busy):
    """PROBE's BUSY reading -> "ssd", "uc", "none" (the line floats: no panel answers) or None (not measured)."""
    if not busy:
        return None
    if busy["pullup"] and not busy["pulldown"]:  # it follows the pulls: nothing drives it
        return "none"
    return "ssd" if busy["settled"] == 0 else "uc"


def family_order(colours, w, h, controller=None, kind=None):
    """Drivers to try, likeliest first: those with the stock infopage's controller byte (if any), then those of the
    kind PROBE measured (SSD or UC), then the others, each group in the usual order."""
    keys = _family_order(colours, w, h)
    rank = lambda k: (controller is not None and FAMILY[k]["controller"] != controller,  # noqa: E731
                      kind in ("ssd", "uc") and (FAMILY[k]["driver"] in SSD_DRIVERS) != (kind == "ssd"))
    return sorted(keys, key=rank)


def _family_order(colours, w, h):
    if colours == "BWRY":
        # the dual-UC driver works at 792x272 only (the firmware refuses it at any other size)
        keys = ["uc_dual_bwry", "bwry", "uc8159_var"] if (w, h) == (792, 272) else ["bwry", "uc8159_var"]
    elif (w, h) == (600, 448):
        keys = ["uc8159_var", "uc8159"]
    elif w * h >= 640 * 384:
        keys = ["uc8179", "uc8159", "ssd_b", "ssd_a", "ssd_dual", "uc8151", "uc_var43"]
    else:
        keys = ["ssd_a", "ssd_b", "uc8151", "uc_var43", "uc8179", "uc8159", "ssd_dual"]
    return keys


def stock_part(uicr_id, controller, colours, w, h, buttons=False, led=False):
    """The 32 bytes a stock infopage has, made up from what we know (the rest as on most stock tags)."""
    b = bytearray(32)
    b[0:4] = uicr_id
    b[4:9] = bytes([0x00, 0x00, 0x00, 0x04, 0x00])  # date unknown; 04 00 as on every stock tag
    b[0x09] = controller
    b[0x0A] = m3types.COLOURS[colours] if colours != "BWRY" else 3
    b[0x0B:0x0D] = w.to_bytes(2, "little")
    b[0x0D:0x0F] = h.to_bytes(2, "little")
    b[0x0F], b[0x10], b[0x11] = 0x38, 0x00, 0x07
    b[0x12] = 0x81 if buttons else 0x01
    b[0x13] = (0x9D if buttons else 0x9C) if led else 0x80
    b[0x16] = 0xFE  # no Solum type this firmware knows: the display block describes the display
    b[0x17:0x20] = b"\xff" * 9
    return bytes(b)


def mac_suffix(label12):
    """The 16-bit suffix the firmware turns into the label's last 4 digits (boardGetOwnMac, with its check nibble)."""
    uicr_id = bytes.fromhex(label12[0:8])[::-1]
    for s in [int(label12[8:12], 16) & 0xFFF0] + list(range(0x10000)):
        if m3types.fw_mac(uicr_id, s) == label12:
            return s
    return 0xFFFF


def infopage(uicr_id, cfg, label=None, stock=None):
    """128 bytes for INFO_STAGE: stock part (the tag's own, if it has one: the commit then leaves it as it is), the
    display block at 0x50, the label block at 0x60 (or erased)."""
    f = FAMILY[cfg["family"]]
    ip = bytearray(b"\xff" * 128)
    ip[0:32] = stock or stock_part(uicr_id, f["controller"], cfg["colours"], cfg["w"], cfg["h"], cfg.get("buttons"),
                                   cfg.get("led"))
    ip[0x50:0x60] = m3types.display_block(f["controller"], f["driver"], cfg["colours"], cfg["w"], cfg["h"],
                                          direction_right=cfg.get("dir", False), mirror_v=cfg.get("mv", False),
                                          mirror_h=cfg.get("mh", False), turns=cfg.get("turns", 0),
                                          xoff=cfg.get("xoff", 0), yoff=cfg.get("yoff", 0),
                                          mac_suffix=cfg.get("suffix", 0xFFFF))
    if label and (label.get("model") or label.get("type_name")):
        ip[0x60:0x80] = m3types.label_block(label.get("model") or "", label.get("type_name") or "")
    return bytes(ip)


def orient(cfg, corner1, mirrored):
    """The tag's own card: where corner 1 showed and whether text was mirrored -> new geometry (None: right)."""
    c = dict(cfg)
    if corner1 == "tl" and not mirrored:
        return None
    if corner1 == "tr" and mirrored:
        c["mh"] = not c.get("mh")
    elif corner1 == "bl" and mirrored:
        c["mv"] = not c.get("mv")
    elif corner1 == "br" and not mirrored:
        c["mh"], c["mv"] = not c.get("mh"), not c.get("mv")
    else:  # a quarter turn: the lines go the other way
        c["dir"] = not c.get("dir")
    return c


def image_turns(cfg, corner1):
    """A picture from the coordinator: where its corner 1 showed -> new quarter turns (None: right)."""
    step = {"tl": 0, "tr": 1, "br": 2, "bl": 3}[corner1]
    if not step:
        return None
    c = dict(cfg)
    c["turns"] = (cfg.get("turns", 0) - step) % 4
    return c

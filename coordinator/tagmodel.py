# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Tag records: MAC validation and moves, and the public (API/UI) view of a tag: battery, signal, status.

Signal bars use the round trip: the weaker of the AP's reading of the tag (rssi) and the tag's reading of the AP
(tag_rssi), as the tags themselves choose their AP by it.
  >= -65 dBm: good (green, 3-4 bars: 4 from -55)   -65 .. -78: fair (yellow, 2 bars)   < -78: poor (amber, 1 bar)
"""
import re
import time

import proto

SIGNAL_GOOD, SIGNAL_FAIR, SIGNAL_EXCELLENT = -65, -78, -55
BATT_LEGACY_FULL = 2600  # older tags clip their reading here
OFFLINE_MISSED = 3       # a paired tag is offline after this many missed check-ins (+ OFFLINE_GRACE seconds)
OFFLINE_GRACE = 30
LATE_FACTOR, LATE_GRACE = 1.5, 15  # "late" (needs attention): no check-in this long after the expected one
REFRESH_TIMEOUT = 180    # "refreshing" without a report: give up showing it after this long
TEMP_KEYS = ("temp",)


def normalize_mac(text):
    """'00:00:02:1C-0a 0b 0c 11' -> '0000021c0a0b0c11'. Raises ValueError."""
    s = re.sub(r"[\s:.\-]", "", str(text or "")).lower()
    if not re.fullmatch(r"[0-9a-f]{16}", s):
        raise ValueError("a MAC is 16 hex digits (8 bytes)")
    return s


def validate_new_mac(text, current, in_use=()):
    """A MAC a tag may be given: 16 hex digits, not all 0 / all F, not the current one, not used by another tag/AP."""
    m = normalize_mac(text)
    if m == "0" * 16 or m == "f" * 16:
        raise ValueError("all-zero and all-FF MACs are not allowed")
    if m == current:
        raise ValueError("this is the tag's current MAC")
    if m in set(in_use):
        raise ValueError("this MAC is already in use")
    return m


def move_record(tags, old, new):
    """Move a tag record (key, name, image, settings, queue) from MAC old to new. Returns the record."""
    if new in tags:
        raise ValueError("a tag with MAC %s already exists" % new)
    t = tags.pop(old)
    t["mac"] = new
    t.setdefault("previous_macs", []).append(old)
    t.pop("mac_change", None)
    tags[new] = t
    return t


def battery_view(t):
    """How to show the battery, from the caps the tag reports (CHECKIN TLV 04):
    0x01 -> a voltage; 0x02 -> only OK/low (flag 0x08); no TLV 04 (older fw) -> the voltage as before (>= 2.6 V clips)."""
    mv, caps = t.get("battery_mv"), t.get("caps")
    low = bool(t.get("battery_low")) or (t.get("power_state") or 0) >= proto.POWER_NO_OTA  # CHECKIN TLV 08
    if caps is not None and caps & proto.CAP_BATT_LOWONLY and not caps & proto.CAP_BATT_VOLTAGE:
        return {"kind": "level", "mv": None, "low": low, "text": "low" if low else "OK"}
    if not mv:
        return {"kind": "unknown", "mv": None, "low": low, "text": "–"}
    if caps is not None and caps & proto.CAP_BATT_VOLTAGE:
        return {"kind": "voltage", "mv": mv, "low": low, "text": "%.2f V" % (mv / 1000)}
    text = "≥ 2.6 V" if mv >= BATT_LEGACY_FULL else "%.2f V" % (mv / 1000)
    return {"kind": "legacy", "mv": mv, "low": low or mv < 2450, "text": text}


def signal_view(t):
    up, down = t.get("rssi"), t.get("tag_rssi")
    vals = [v for v in (up, down) if v is not None]
    if not vals:
        return {"rssi_up": up, "rssi_down": down, "worst": None, "bars": 0, "level": None}
    w = min(vals)
    if w >= SIGNAL_GOOD:
        bars, level = (4 if w >= SIGNAL_EXCELLENT else 3), "good"
    elif w >= SIGNAL_FAIR:
        bars, level = 2, "fair"
    else:
        bars, level = 1, "poor"
    return {"rssi_up": up, "rssi_down": down, "worst": w, "bars": bars, "level": level}


def is_offline(t, effective_interval, now=None):
    if t.get("state") != "paired":
        return False
    ls = t.get("last_seen")
    if not ls:
        return True
    return (now or time.time()) - ls > OFFLINE_MISSED * expected_interval(t, effective_interval) + OFFLINE_GRACE


def expected_interval(t, effective_interval):
    """The interval the tag actually runs with: what it last reported (TLV 02), else what we would send."""
    return t.get("reported_interval") or effective_interval


def late_by(t, effective_interval, now=None):
    """Seconds past the expected check-in (with some slack), or 0. A late tag needs attention before it is offline."""
    if t.get("state") != "paired" or not t.get("last_seen"):
        return 0
    iv = expected_interval(t, effective_interval)
    over = (now or time.time()) - t["last_seen"] - (iv * LATE_FACTOR + LATE_GRACE)
    return over if over > 0 else 0


def status(t, effective_interval, progress=None, now=None):
    """One word for the UI: unpaired, pairing, offline, late, transferring, refreshing, fault, online."""
    now = now or time.time()
    st = t.get("state")
    if st == "pending":
        return "unpaired"
    if st == "accepting":
        return "pairing"
    rf = t.get("refreshing")
    if rf and now - rf.get("since", 0) < REFRESH_TIMEOUT:
        return "refreshing"
    if progress and not progress.get("complete"):
        return "transferring"
    if is_offline(t, effective_interval, now):
        return "offline"
    if t.get("epd_state"):
        return "fault"
    if late_by(t, effective_interval, now):
        return "late"
    return "online"


# OEPL hardware types (the JOIN_REQ hwType; OEPL's oepl-definitions.h), for a tag that hasn't identified yet
OEPL_TYPES = {
    0x05: "M2 7.4\" BWR", 0x06: "Opticon 2.2\" BWRY", 0x07: "Opticon 2.9\" BWRY", 0x08: "Opticon 4.2\" BWR",
    0x09: "Opticon 7.5\" BWR", 0x11: "M2 2.9\" BWR (UC8151)", 0x12: "M2 4.2\" BWR (UC)", 0x20: "M2 1.6\" BWR",
    0x21: "M2 2.9\" BW low temperature", 0x23: "M2 2.9\" BWR", 0x24: "M2 4.2\" BWR", 0x25: "M2 1.6\" BW",
    0x26: "M2 7.5\" BW", 0x27: "M2 2.9\" BW",
    0x28: "M3 1.6\" BWRY", 0x29: "M3 2.4\" BWRY", 0x2A: "M3 3.0\" BWRY", 0x2B: "M3 2.9\" BWRY", 0x2C: "M3 4.3\" BWRY",
    0x2D: "M3 12.2\" BWR", 0x2E: "M3 9.7\" BWR", 0x2F: "M3 4.3\" BWR", 0x30: "M3 1.6\" BWR", 0x31: "M3 2.2\" BWR",
    0x32: "M3 2.6\" BWR", 0x33: "M3 2.9\" BWR", 0x34: "M3 4.2\" BWR", 0x35: "M3 6.0\" BWR", 0x36: "M3 7.5\" BWR",
    0x37: "M3 11.6\" BWR", 0x38: "M3 1.6\" BWY", 0x39: "M3 2.2\" BWY", 0x3A: "M3 2.6\" BWY", 0x3B: "M3 2.9\" BWY",
    0x3C: "M3 4.2\" BWY", 0x3D: "M3 6.0\" BWY", 0x3E: "M3 7.5\" BWY", 0x3F: "M3 11.6\" BWY", 0x40: "M3 2.9\" BW",
    0x41: "M3 5.85\" BWR", 0x42: "M3 5.85\" BW", 0x43: "M3 1.3\" peghook BWR", 0x44: "M3 5.85\" BW Lite", 0x94: "M3 5.85\" BWRY",
}


def model_view(t):
    """The model code and type name the tag keeps (identify TLV 15), or the model code its JOIN_REQ carried."""
    import m3types
    m = (t.get("info") or {}).get("model") or {}
    code = m.get("model") or (t.get("join_info") or {}).get("model")
    if not code and not m.get("type_name"):
        return None
    d = m3types.decode_model(code) if code else {}
    return {"model": code, "type_name": m.get("type_name") or None, "text": d.get("text"), "guesses": d.get("guesses")}


# Names for builds whose tags the hardware-type table doesn't know (OEPL2 names a tag by the firmware it announces,
# identify TLV 0B, not by a hardware type)
BUILD_NAMES = {"OEPL_UNI": "Universal SiLabs firmware"}


def hw_name(t):
    """What the tag is, for the Hardware column: a known hardware type's name; else its build's (BUILD_NAMES, or the
    build name itself); else "unknown"."""
    if t.get("setup"):
        return "M3 in setup mode"
    hw = proto.HW_TYPES.get(t.get("hw"))
    if hw:
        return hw[0]
    build = (t.get("info") or {}).get("build")
    if build:
        return BUILD_NAMES.get(build, build)
    return "unknown"


def board_name(t):
    """The build a tag identified with; before that, what its JOIN_REQ hwType says."""
    i = t.get("info") or {}
    if i.get("build"):
        return i["build"]
    mv = model_view(t)
    if mv and (mv.get("type_name") or mv.get("text")):
        return mv.get("type_name") or mv["text"]
    hw = t.get("hw")
    if hw in proto.HW_TYPES:
        return proto.HW_TYPES[hw][0]
    if hw in OEPL_TYPES:
        return OEPL_TYPES[hw]
    return "type %02x" % hw if hw is not None else "unknown"


def type_name(t):
    """'2.9" 296×128 BWR' style description of the tag type."""
    i = t.get("info") or {}
    j = t.get("join_info") or {}  # what the JOIN_REQ said, until the tag identifies
    if i.get("segments"):
        return "segmented, %d digits" % i["segments"]["digits"]
    if t.get("hw") == proto.HW_SEG_UK and not i.get("width"):
        return "segmented"
    w, h = i.get("width") or j.get("width"), i.get("height") or j.get("height")
    hw = proto.HW_TYPES.get(t.get("hw"))
    if not w and hw:
        w, h = hw[1], hw[2]
    colors = i.get("colors") or ([(255, 255, 255), (0, 0, 0), (255, 0, 0)] if hw else [])
    if not colors and j.get("colors"):
        n = j["colors"]
        return ("%d×%d" % (w, h) if w else "?") + (" BW" if n == 2 else " BWRY" if n == 4 else " BW+1" if n == 3 else "")
    names = {(255, 0, 0): "R", (255, 255, 0): "Y"}
    accents = [tuple(c) for c in colors if tuple(c) not in ((255, 255, 255), (0, 0, 0))]
    pal = ("BW" + "".join(names.get(c, "+") for c in accents)) if colors else ""
    size = "%d×%d" % (w, h) if w else "?"
    return (size + " " + pal).strip()

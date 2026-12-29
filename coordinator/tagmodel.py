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


def board_name(t):
    i = t.get("info") or {}
    if i.get("build"):
        return i["build"]
    return proto.HW_TYPES.get(t.get("hw"), ("unknown",))[0]


def type_name(t):
    """'2.9" 296×128 BWR' style description of the tag type."""
    i = t.get("info") or {}
    w, h = i.get("width"), i.get("height")
    hw = proto.HW_TYPES.get(t.get("hw"))
    if not w and hw:
        w, h = hw[1], hw[2]
    colors = i.get("colors") or ([(255, 255, 255), (0, 0, 0), (255, 0, 0)] if hw else [])
    names = {(255, 0, 0): "R", (255, 255, 0): "Y"}
    accents = [tuple(c) for c in colors if tuple(c) not in ((255, 255, 255), (0, 0, 0))]
    pal = ("BW" + "".join(names.get(c, "+") for c in accents)) if colors else ""
    size = "%d×%d" % (w, h) if w else "?"
    return (size + " " + pal).strip()

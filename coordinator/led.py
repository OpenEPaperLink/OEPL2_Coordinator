# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""LED patterns (command 12, identify TLV 11, CHECKIN TLV 0A): encoding, checks, and what the UI shows.

A pattern is up to maxFlashes flashes, each `{r, g, b, on_ms, pause_ms}`: levels 0..15 per colour (as the eye sees them;
the tag applies the gamma), on for 1..maxOn ms, then a pause. The flashes run in order and start again; the pause after
the last one is the pause between repeats. The tag sleeps in between.

Command bytes: `0C time(2) flash*n`, flash = `r<<4|g  b<<4|on  pause`.
- time: bits 0-14 = how long it repeats, in 10 s (7FFF = until stopped); bit 15 = a button press or a phone ends it.
- pause: bit 7 clear = n * 10 ms (0..1.27 s); bit 7 set = (n & 7F) * 250 ms (up to 31.75 s).
- n = 0 or time = 0: the LED off.
"""
import math
import time
import struct

CMD_LED = 12
COLOURS = ("red", "green", "blue")  # identify TLV 11 colours: bit 0 red, 1 green, 2 blue
STATES = {0: "off", 1: "running", 2: "ended by a button or a phone", 3: "off: low battery or no network"}
FOREVER = 0x7FFF
MAX_ON_MS = 15
MAX_PAUSE_MS = 0x7F * 250  # 31.75 s


CR2450_MAH = 620  # nominal capacity (Panasonic), for "percent of a battery"
HOURS_PER_YEAR = 8766


def parse_info(v):
    """Identify TLV 11: colours maxOn maxFlashes [wake lit red green blue] -> dict, or None.
    The optional energy model (measured by the tag's maker): wake in 10 nC per flash or dark pause, lit = current while
    a flash lasts besides the LEDs, red/green/blue = LED current at level 15, all three in 50 uA."""
    if len(v) < 3:
        return None
    out = {"mask": v[0], "colours": [c for i, c in enumerate(COLOURS) if v[0] & (1 << i)],
           "max_on": min(v[1], MAX_ON_MS), "max_flashes": v[2]}
    if len(v) >= 8:
        out["energy"] = {"wake_nC": v[3] * 10, "lit_uA": v[4] * 50, "red_uA": v[5] * 50, "green_uA": v[6] * 50,
                         "blue_uA": v[7] * 50}
    return out


def parse_power(v):
    """Identify TLV 12: sleep(0.1 uA) checkin(2, 0.1 uC) -> dict, or None."""
    if len(v) < 3:
        return None
    return {"sleep_uA": v[0] / 10, "checkin_uC": struct.unpack("<H", v[1:3])[0] / 10}


def flash_uC(e, f):
    """The charge one flash (or dark pause) adds: the wake-up, plus the current while it is lit. Levels go in squared
    (the tag's gamma), so level 15 is the full LED current."""
    q = e["wake_nC"] / 1000
    if f["on_ms"] and (f["r"] or f["g"] or f["b"]):
        ma = (e["lit_uA"] + e["red_uA"] * f["r"] ** 2 / 225 + e["green_uA"] * f["g"] ** 2 / 225 +
              e["blue_uA"] * f["b"] ** 2 / 225) / 1000
        q += ma * f["on_ms"]  # mA x ms = uC
    return q


def cost(info, flashes):
    """{avg_uA, mah_per_year, percent_cr2450} a running pattern adds, or None without the tag's energy model."""
    e = info.get("energy")
    cycle_s = sum(f["on_ms"] + f["pause_ms"] for f in flashes) / 1000
    if not e or not flashes or not cycle_s:
        return None
    ua = sum(flash_uC(e, f) for f in flashes) / cycle_s
    mah = ua * HOURS_PER_YEAR / 1000
    return {"avg_uA": round(ua, 2), "mah_per_year": round(mah, 1), "percent_cr2450": round(100 * mah / CR2450_MAH, 1)}


def baseline(power, interval_s):
    """{avg_uA, mah_per_year} of the tag itself at this check-in interval, or None."""
    if not power or not interval_s:
        return None
    ua = power["sleep_uA"] + power["checkin_uC"] / interval_s
    return {"avg_uA": round(ua, 2), "mah_per_year": round(ua * HOURS_PER_YEAR / 1000, 1)}


PICTURE_DAYS = 14  # the pictures a tag got in this many days make its pictures per day


def estimate(power, energy, interval_s, pictures, paired_at, refresh_mode, capacity_mah, now=None):
    """Battery-life estimate from what the tag says it uses (identify TLV 12, TLV 1A; spec/07 "Energy estimates")
    and what it got lately: {avg_uA, parts: {checkins_uA, pictures_uA}, pictures_per_day, picture_mC,
    refresh_known, mah_per_year, capacity_mah, months} or None without TLV 12. LED patterns are not in it (they
    run for a while, not always: the LED dialog has their cost)."""
    base = baseline(power, interval_s)
    if not base:
        return None
    now = now or time.time()
    recent = [p for p in pictures or [] if now - p[0] < PICTURE_DAYS * 86400]
    # over the days the tag was here, at least one (a tag paired this morning has not had a day yet)
    days = max(1.0, min(PICTURE_DAYS, (now - (paired_at or now)) / 86400))
    per_day = len(recent) / days
    out = {"avg_uA": base["avg_uA"], "parts": {"checkins_uA": base["avg_uA"], "pictures_uA": None},
           "pictures_per_day": round(per_day, 1), "picture_mC": None, "refresh_known": False, "energy": energy}
    if energy:
        kb = sum(p[1] for p in recent) / len(recent) / 1024 if recent else 0
        uc, out["refresh_known"] = picture_uC(energy, kb, refresh_mode)
        pic_ua = per_day * uc / 86400
        out["picture_mC"] = round(uc / 1000, 2)
        out["parts"]["pictures_uA"] = round(pic_ua, 2)
        out["avg_uA"] = round(base["avg_uA"] + pic_ua, 2)
    out["mah_per_year"] = round(out["avg_uA"] * HOURS_PER_YEAR / 1000, 1)
    out["capacity_mah"] = capacity_mah
    out["months"] = round(capacity_mah * 1000 / out["avg_uA"] / 24 / 30.44, 1) if capacity_mah and out["avg_uA"] else None
    return out


def picture_uC(energy, kb, refresh_mode):
    """(µC one picture costs: receiving kb KB and the refresh, whether the refresh's cost is known)."""
    uc = energy["image_uC"] + energy["per_kb_uC"] * kb
    ref = energy["refresh_mC"].get(str(refresh_mode if refresh_mode is not None else 0))
    if ref is None and len(energy["refresh_mC"]) == 1:  # one mode known: that one
        ref = next(iter(energy["refresh_mC"].values()))
    if ref is not None:
        uc += ref * 1000
    return uc, ref is not None


PLAN_PER_DAY = 12  # the battery calculator: how long the cells last with this many pictures a day


def plan(power, energy, intervals, pictures, refresh_mode, capacity_mah, per_day=PLAN_PER_DAY, now=None):
    """The battery calculator: for each check-in interval, how long the cells last with per_day pictures a day
    (their size: the average of the recent ones). {per_day, picture_mC, refresh_known, capacity_mah, rows:
    [{interval, avg_uA, months}]} or None without the tag's power figures (TLV 12)."""
    if not power or not intervals:
        return None
    now = now or time.time()
    recent = [p for p in pictures or [] if now - p[0] < PICTURE_DAYS * 86400]
    kb = sum(p[1] for p in recent) / len(recent) / 1024 if recent else 0
    uc, known = picture_uC(energy, kb, refresh_mode) if energy else (0, False)
    rows = []
    for iv in intervals:
        ua = baseline(power, iv)["avg_uA"] + per_day * uc / 86400
        rows.append({"interval": iv, "avg_uA": round(ua, 2),
                     "months": round(capacity_mah * 1000 / ua / 24 / 30.44, 1) if capacity_mah and ua else None})
    return {"per_day": per_day, "picture_mC": round(uc / 1000, 2) if energy else None, "refresh_known": known,
            "pictures_counted": bool(energy), "capacity_mah": capacity_mah, "rows": rows}


def pause_byte(ms):
    """The pause encoding, rounded to the nearest step it can hold."""
    ms = max(0, int(round(ms)))
    if ms <= 1270:
        return int(round(ms / 10))
    return 0x80 | min(0x7F, int(round(ms / 250)))


def pause_ms(b):
    return (b & 0x7F) * 250 if b & 0x80 else b * 10


def _level(v, name):
    if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 15:
        raise ValueError("%s must be a level 0..15" % name)
    return v


def normalise(info, flashes):
    """Checked and rounded flashes, as the tag will run them. Raises ValueError with a reason."""
    if not isinstance(flashes, list):
        raise ValueError("flashes must be a list")
    if len(flashes) > info["max_flashes"]:
        raise ValueError("this tag takes at most %d flashes" % info["max_flashes"])
    out = []
    for i, f in enumerate(flashes):
        if not isinstance(f, dict):
            raise ValueError("flash %d: an object {r, g, b, on_ms, pause_ms}" % (i + 1))
        lv = {c[0]: _level(f.get(c[0], 0), c) for c in COLOURS}
        for j, c in enumerate(COLOURS):
            if lv[c[0]] and not info["mask"] & (1 << j):
                raise ValueError("flash %d: this tag's LED has no %s" % (i + 1, c))
        dark = not any(lv.values())  # all levels 0: only a pause (lets a pattern pause longer than 31.75 s)
        on = 0 if dark else f.get("on_ms", 5)
        if not isinstance(on, (int, float)) or not (dark or 1 <= on <= info["max_on"]):
            raise ValueError("flash %d: on_ms is 1..%d" % (i + 1, info["max_on"]))
        p = f.get("pause_ms", 1000)
        if not isinstance(p, (int, float)) or not 0 <= p <= MAX_PAUSE_MS:
            raise ValueError("flash %d: pause_ms is 0..%d" % (i + 1, MAX_PAUSE_MS))
        out.append(dict(lv, on_ms=int(round(on)), pause_ms=pause_ms(pause_byte(p))))
    if out and not any(f["on_ms"] for f in out):
        raise ValueError("a pattern with only pauses: add a colour")
    if out and sum(f["on_ms"] + f["pause_ms"] for f in out) < 100:
        raise ValueError("a cycle shorter than 0.1 s: give the last flash a pause")
    return out


def encode(flashes, seconds=None, until_press=True):
    """Command bytes for normalised flashes; [] = off. seconds None = until stopped."""
    if not flashes:
        return bytes([CMD_LED, 0, 0])
    t = FOREVER if seconds is None else max(1, min(FOREVER - 1, int(math.ceil(seconds / 10))))
    out = bytearray([CMD_LED]) + struct.pack("<H", t | (0x8000 if until_press else 0))
    for f in flashes:
        out += bytes([f["r"] << 4 | f["g"], f["b"] << 4 | f["on_ms"], pause_byte(f["pause_ms"])])
    return bytes(out)


def on_per_hour_ms(flashes):
    """LED-on time per hour, for the battery hint (no current figures: those differ per tag)."""
    cycle = sum(f["on_ms"] + f["pause_ms"] for f in flashes)
    return 0 if not cycle else sum(f["on_ms"] for f in flashes) * 3600000 / cycle


def label(flashes, seconds):
    if not flashes:
        return "LED off"
    how = "until stopped" if seconds is None else (
        "%d s" % seconds if seconds < 120 else "%d min" % round(seconds / 60) if seconds < 7200
        else "%d h" % round(seconds / 3600))
    return "LED pattern, %d flash%s, %s" % (len(flashes), "" if len(flashes) == 1 else "es", how)

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Channel measurement (OEPL2_Protocol spec/12 "Channel measurement"): parse EV_SCAN, derive what the UI shows, and
recommend a channel for an AP."""
import struct

import proto

ALL_CHANNELS = list(range(11, 27))
HIST_LEVELS = [-95, -85, -75, -65, -55, -45, -35]  # hist[0] is below -95, hist[i] from HIST_LEVELS[i-1] up
GROUPS = (("zigbee", "Zigbee-like 802.15.4"), ("thread", "Thread-like 802.15.4"), ("oepl2", "other OEPL2"))
F_OWN, F_LAST, F_STOPPED = 0x01, 0x02, 0x04
CLOSE = 0.03  # busy shares within 3 points count as equal: then prefer distance from the other APs


def parse(p):
    """EV_SCAN payload (40 bytes) -> dict, or None when too short."""
    if len(p) < 39:
        return None
    ch, flags, listen, samples, busy, avg, mx = struct.unpack_from("<BBHHHbb", p)
    hist = list(p[10:18])
    out = {"channel": ch, "own": bool(flags & F_OWN), "last": bool(flags & F_LAST), "stopped": bool(flags & F_STOPPED),
           "listen_ms": listen, "samples": samples, "busy": busy, "avg_dbm": avg, "max_dbm": mx,
           "hist": [round(h / 255, 3) for h in hist]}
    for i, (key, _) in enumerate(GROUPS):
        frames, air, gmax = struct.unpack_from("<HIb", p, 18 + 7 * i)
        out[key] = {"frames": frames, "airtime_us": air, "max_dbm": None if gmax == -128 else gmax}
    return derive(out)


def derive(r):
    """Shares (0..1) for the graph: the busy share split into the three kinds of 802.15.4 traffic and the rest."""
    busy = r["busy"] / r["samples"] if r["samples"] else 0.0
    secs = r["listen_ms"] / 1000 if r["listen_ms"] else 0.0
    parts = {}
    for key, _ in GROUPS:
        parts[key] = min(1.0, r[key]["airtime_us"] / (r["listen_ms"] * 1000)) if r["listen_ms"] else 0.0
    frames = sum(r[k]["frames"] for k, _ in GROUPS)
    r["busy_share"] = round(busy, 4)
    r["share"] = {k: round(min(v, busy), 4) for k, v in parts.items()}
    r["share"]["other"] = round(max(0.0, busy - sum(r["share"].values())), 4)  # Wi-Fi, Bluetooth, ... (estimate)
    r["frames_per_s"] = round(frames / secs, 2) if secs else 0.0
    return r


def recommend(results, ap_channels, mac):
    """The channel to use for AP mac: {"channel", "why", "ranked": [...]}, or None without results for any choosable
    channel. ap_channels: {ap mac: channel} of all APs (this one included)."""
    others = [c for m, c in ap_channels.items() if m != mac]
    cands = [c for c in proto.CHANNELS if c in results]
    if not cands:
        return None
    free = [c for c in cands if c not in others]
    if not free:  # more than four APs: share the least used channel
        least = min(others.count(c) for c in cands)
        free = [c for c in cands if others.count(c) == least]

    def dist(c):
        return min([abs(c - o) for o in others] or [99])
    free.sort(key=lambda c: (results[c]["busy_share"], results[c]["frames_per_s"]))
    best = free[0]
    close = [c for c in free if results[c]["busy_share"] - results[best]["busy_share"] <= CLOSE]
    if len(close) > 1:
        best = max(close, key=lambda c: (dist(c), -results[c]["frames_per_s"]))
    r = results[best]
    why = "%d%% busy, %.1f foreign frames per second" % (round(100 * r["busy_share"]), r["frames_per_s"])
    if len(close) > 1:
        why += "; about as quiet as %s" % ", ".join(str(c) for c in close if c != best)
        if others:
            why += ", and farther from the other APs"
    return {"channel": best, "why": why, "ranked": free}

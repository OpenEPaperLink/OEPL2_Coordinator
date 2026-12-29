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
HISTORY_S = 24 * 3600   # results kept per AP and channel
HISTORY_MAX = 48
UNUSABLE_BUSY = 0.8     # busy at least this share in (nearly) every measurement, mostly without 802.15.4 frames:
UNUSABLE_OTHER = 0.7    # a constant signal (an interferer, a harmonic of a clock): the channel is marked unusable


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


def remember(hist, results, now):
    """Add a scan's results to an AP's history {channel: [{t, busy, fps, other}]}, dropping what is too old."""
    for c, r in results.items():
        h = hist.setdefault(str(c), [])
        h.append({"t": round(now), "busy": r["busy_share"], "fps": r["frames_per_s"], "other": r["share"]["other"]})
        del h[:-HISTORY_MAX]
    for c in list(hist):
        hist[c] = [e for e in hist[c] if now - e["t"] <= HISTORY_S]
        if not hist[c]:
            del hist[c]
    return hist


def _p90(vals):
    v = sorted(vals)
    return v[min(len(v) - 1, int(0.9 * len(v)))]


def summarize(hist):
    """Per channel over the kept results: {channel: {n, since, busy (90th percentile), worst, fps (90th),
    unusable}}. Traffic comes and goes over minutes, so a high value says more than the last one."""
    out = {}
    for c, h in hist.items():
        busy = [e["busy"] for e in h]
        constant = sum(1 for e in h if e["busy"] >= UNUSABLE_BUSY and e["other"] >= UNUSABLE_OTHER)
        out[int(c)] = {"n": len(h), "since": min(e["t"] for e in h), "busy": round(_p90(busy), 4),
                       "worst": round(max(busy), 4), "fps": round(_p90([e["fps"] for e in h]), 2),
                       "unusable": len(h) >= 2 and constant >= 0.9 * len(h)}
    return out


def recommend(results, ap_channels, mac, summary=None):
    """The channel to use for AP mac: {"channel", "why", "ranked": [...], "unusable": [...]}, or None without results
    for any choosable channel. ap_channels: {ap mac: channel} of all APs (this one included). With a summary
    (summarize()) the ranking uses the 90th percentile of the kept results instead of this one scan."""
    others = [c for m, c in ap_channels.items() if m != mac]
    if summary:  # rank by what the history says; results is then only used for "is it measured"
        results = {c: {"busy_share": s["busy"], "frames_per_s": s["fps"], "n": s["n"]} for c, s in summary.items()
                   if not s["unusable"]}
    unusable = sorted(c for c, s in (summary or {}).items() if s["unusable"] and c in proto.CHANNELS)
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
    cur = ap_channels.get(mac)
    if cur in close:
        best = cur  # about as quiet as the best: staying costs the tags nothing, a move costs them a search
    elif len(close) > 1:
        best = max(close, key=lambda c: (dist(c), -results[c]["frames_per_s"]))
    r = results[best]
    why = "%d%% busy, %.1f foreign frames per second" % (round(100 * r["busy_share"]), r["frames_per_s"])
    if r.get("n", 1) > 1:
        why += " over %d measurements, counting the busier moments" % r["n"]
    if len(close) > 1:
        why += "; about as quiet as %s" % ", ".join(str(c) for c in close if c != best)
        if best == cur:
            why += ", so it stays"
        elif others:
            why += ", and farther from the other APs"
    if unusable:
        why += "; not usable here: %s (busy nearly all the time)" % ", ".join(map(str, unusable))
    return {"channel": best, "why": why, "ranked": free, "unusable": unusable}

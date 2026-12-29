# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Debug bundle: one zip with what a bug report needs, keys removed (GET /api/debug-bundle, /api/tags/{mac}/debug-bundle).

Contents: README.txt, versions.json (coordinator, protocol, every AP with firmware, channel and counters), tag.json (the
tag as the web UI sees it: identify packet, last check-in, queue, refresh modes, battery), events.json (the activity
log, check-in details included) and log.txt (recent coordinator log lines, kept in memory by LogRing).

Nothing secret goes in: the views never carry keys, and as a second line of defence every value under a secret-looking
name is dropped and every run of 32 or more hex digits (a 16-byte key or longer) is replaced. MACs (16 hex digits) stay.
"""
import collections
import io
import json
import logging
import re
import time
import zipfile

import version

LOG_LINES = 20000
SECRET_NAMES = {"key", "kt", "kp", "ka", "psk", "token", "password", "hash", "secret", "pair_code", "session_key"}
HEX_SECRET = re.compile(r"\b[0-9a-fA-F]{32,}\b")


class LogRing(logging.Handler):
    """The last LOG_LINES log lines, whatever stdout is redirected to."""

    def __init__(self, n=LOG_LINES):
        super().__init__()
        self.lines = collections.deque(maxlen=n)
        self.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))

    def emit(self, record):
        try:
            self.lines.append(self.format(record))
        except Exception:  # noqa: BLE001 - logging must never fail
            pass


RING = None


def install(level=logging.INFO):
    """Keep recent log lines for bundles (web.py calls this once)."""
    global RING
    if RING is None:
        RING = LogRing()
        RING.setLevel(level)
        logging.getLogger().addHandler(RING)
    return RING


def redact(v):
    if isinstance(v, dict):
        return {k: redact(x) for k, x in v.items() if str(k).lower() not in SECRET_NAMES}
    if isinstance(v, (list, tuple)):
        return [redact(x) for x in v]
    if isinstance(v, str):
        return HEX_SECRET.sub("<redacted>", v)
    return v


README = """OEPL2 coordinator debug bundle
==============================
Made {when} by coordinator {ver} (API {api}, protocol {proto}){scope}.

versions.json  coordinator, protocol, and every AP: firmware, chip, channel, counters (link_bad, deferred, ...)
tag.json       the tag as the web UI sees it: identify packet, last check-in, queue, refresh modes, battery
events.json    the activity log{evscope}, check-in details included
log.txt        recent coordinator log lines{logscope}

Keys are removed. MACs are kept: they are needed to read the logs, and tags send them over the air anyway.
For a tag firmware bug please also attach the tag's serial log (see the issue template).
"""


def _about(line, mac):
    """A log line ("date time logger message") about this tag, or about no tag (APs, the coordinator itself)?
    Coordinator lines start their message with the tag's MAC or "-"; aplink lines are about APs."""
    parts = line.split(" ", 4)
    if len(parts) < 4:
        return False
    if parts[2] == "aplink":
        return True
    first = parts[3]
    return first == "-" or first == mac


def build(c, mac=None, now=None):
    """The bundle as zip bytes; mac=None: the whole system (no tag.json)."""
    now = now or time.time()
    with c.lock:
        aps = [c.ap_view(m, l) for m, l in c.links.items()]
        tag = c.tag_view(c.tag(mac)) if mac else None
        events = [e for e in c.events if not mac or e.get("mac") == mac]
        if not mac:
            events = events[-2000:]
        tags = None if mac else [{k: v.get(k) for k in ("mac", "board", "fw_hex", "status", "ap_name", "rssi",
                                                         "battery_mv", "last_seen", "last_reset_reason")}
                                 for v in (c.tag_view(t) for t in c.state["tags"].values())]
    lines = list(RING.lines) if RING else []
    if mac:  # this tag's lines and the system ones (APs, coordinator), not other tags'
        lines = [ln for ln in lines if _about(ln, mac)]
    else:
        lines = lines[-5000:]
    versions = {"coordinator": version.VERSION, "api": version.API_VERSION, "protocol": version.PROTOCOL,
                "made": time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(now)), "aps": aps}
    if tags is not None:
        versions["tags"] = tags
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README.format(
            when=versions["made"], ver=version.VERSION, api=version.API_VERSION, proto=version.PROTOCOL,
            scope=" for tag %s" % mac if mac else " for the whole system",
            evscope=" of this tag" if mac else " (last 2000 entries)",
            logscope=" about this tag, the APs and the coordinator" if mac else " (last 5000)"))
        z.writestr("versions.json", json.dumps(redact(versions), indent=1, default=str))
        if tag is not None:
            z.writestr("tag.json", json.dumps(redact(tag), indent=1, default=str))
        z.writestr("events.json", json.dumps(redact(events), indent=1, default=str))
        z.writestr("log.txt", "\n".join(redact(lines)) + "\n")
    return buf.getvalue()


def filename(mac=None, now=None):
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    return "oepl2-debug-%s-%s.zip" % (mac or "system", stamp)

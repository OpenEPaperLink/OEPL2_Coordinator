# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The side channel of an AP behind TCP (OEPL2_AP_Firmware docs/side-channel.md): plain text lines on port 6639 of
the same host, next to the sealed link on 6638. The coordinator tells the AP's own screen what it knows (name,
channel, tags); the other end says what it knows itself (WiFi, address, its radio). Nothing here carries keys or
commands: a side channel only shows things.

For every AP reached over socket://host:port the coordinator tries host:6639; an end that greets with
"OEPL2-SIDE 1" gets the state every 10 s. Others (a bridge without a screen) are tried again after 5 minutes.
"""
import logging
import socket
import threading
import time

import tagmodel
import version

log = logging.getLogger("sidechan")
PORT = 6639
SEND_EVERY = 10
RETRY_NOT_THERE = 300
RETRY_KNOWN = 15
MAX_TAGS = 12


def _clean(s, n=60):
    return " ".join(str(s or "").split())[:n]


def parse_line(info, line):
    """One line from the other end into info (dict): "key value"."""
    k, _, v = line.strip().partition(" ")
    if not k or k == ".":
        return
    v = v.strip()
    if k == "device":  # "device <name> <marker> <mac>"
        p = v.split()
        info.update(name=p[0] if p else "", marker=p[1] if len(p) > 1 else "", mac=p[2] if len(p) > 2 else "")
    elif k == "c6":  # "c6 <state> <version> <percent>"
        p = v.split()
        info["radio"] = {"state": p[0] if p else "", "version": p[1] if len(p) > 1 else "",
                         "percent": int(p[2]) if len(p) > 2 and p[2].isdigit() else 0}
    elif k == "link":  # "link <0|1> <peer>"
        p = v.split()
        info["link"] = {"connected": bool(p and p[0] == "1"), "peer": p[1] if len(p) > 1 else ""}
    elif k in ("rssi", "uptime"):
        try:
            info[k] = int(v)
        except ValueError:
            pass
    elif k in ("wifi", "ip", "hotspot"):
        info[k] = v
    # other keys: from a newer firmware, ignored


def state_lines(coord, mac):
    """What the coordinator tells the AP's screen, as lines (ends with "show")."""
    with coord.lock:
        link = coord.links.get(mac)
        cfg = coord.ap_cfg.get(mac, {})
        name = coord.ap_name(mac)
        channel = coord.state.get("ap_channels", {}).get(mac)
        now = time.time()
        tags = []
        for t in coord.state["tags"].values():
            if t.get("ap") != mac or t.get("state") != "paired":
                continue
            st = tagmodel.status(t, coord.effective_interval(t), coord.progress.get(t["mac"]), now)
            tags.append((st, t.get("alias") or "", t["mac"], t.get("rssi") or 0))
    if cfg.get("paused"):
        status = "paused"
    elif not cfg.get("rf_enabled", True):
        status = "radio off"
    elif link and link.up:
        status = "online"
    else:
        status = "no session"
    online = sum(1 for t in tags if t[0] not in ("offline",))
    order = {"offline": 0, "late": 1}  # the ones to look at first
    tags.sort(key=lambda t: (order.get(t[0], 2), t[1] or t[2]))
    out = ["name %s" % _clean(name, 40), "status %s" % status, "channel %s" % (channel or ""),
           "coordinator OEPL2 %s" % version.VERSION, "tags %d %d" % (len(tags), online)]
    for st, alias, m, rssi in tags[:MAX_TAGS]:
        out.append("tag %s %s %d %s" % (m, st, rssi, _clean(alias, 40)))
    out.append("show")
    return out


class SideChannels:
    def __init__(self, coord):
        self.coord = coord
        self.info = {}      # mac -> what the other end said, plus "connected", "since"
        self.threads = {}   # mac -> (host, stop event)
        self.lock = threading.Lock()

    def start(self):
        threading.Thread(target=self._supervise, daemon=True).start()

    def view(self, mac):
        with self.lock:
            i = self.info.get(mac)
            return dict(i) if i else None

    def _hosts(self):
        out = {}
        for mac, cfg in list(self.coord.ap_cfg.items()):
            t = str(cfg.get("target") or "")
            if t.startswith("socket://") or t.startswith("tcp://"):
                host = t.split("://", 1)[1].rsplit(":", 1)[0].strip("[]")
                if host:
                    out[mac] = host
        return out

    def _supervise(self):
        while True:
            try:
                want = self._hosts()
                with self.lock:
                    for mac, (host, stop) in list(self.threads.items()):
                        if want.get(mac) != host:
                            stop.set()
                            del self.threads[mac]
                            self.info.pop(mac, None)
                    for mac, host in want.items():
                        if mac not in self.threads:
                            stop = threading.Event()
                            self.threads[mac] = (host, stop)
                            threading.Thread(target=self._run, args=(mac, host, stop), daemon=True).start()
            except Exception:  # noqa: BLE001
                log.exception("side channel supervisor")
            time.sleep(15)

    def _run(self, mac, host, stop):
        while not stop.is_set():
            wait = RETRY_NOT_THERE
            try:
                wait = self._session(mac, host, stop)
            except Exception as e:  # noqa: BLE001 - connection refused, reset, timeout
                log.debug("side channel %s: %s", host, e)
                with self.lock:
                    known = bool((self.info.get(mac) or {}).get("since"))
                wait = RETRY_KNOWN if known else RETRY_NOT_THERE  # one that greeted before: it is restarting
            with self.lock:
                if mac in self.info:
                    self.info[mac]["connected"] = False
            stop.wait(wait)

    def _session(self, mac, host, stop):
        s = socket.create_connection((host, PORT), timeout=5)
        try:
            s.settimeout(5)
            f = s.makefile("rb")
            if not f.readline(200).decode("utf-8", "replace").startswith("OEPL2-SIDE"):
                return RETRY_NOT_THERE
            log.info("side channel to AP %s (%s:%d)", mac, host, PORT)
            with self.lock:
                self.info[mac] = {"connected": True, "since": time.time(), "host": host}
            s.settimeout(1)
            last_send = 0
            buf = b""
            while not stop.is_set():
                if time.time() - last_send >= SEND_EVERY:
                    s.sendall(("\n".join(state_lines(self.coord, mac)) + "\n").encode("utf-8"))
                    last_send = time.time()
                try:
                    chunk = s.recv(2048)
                except socket.timeout:
                    continue
                if not chunk:
                    return RETRY_KNOWN  # closed (the other end restarted): try again soon
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    with self.lock:
                        parse_line(self.info.setdefault(mac, {}), line.decode("utf-8", "replace"))
                        self.info[mac]["seen"] = time.time()
                buf = buf[-4096:]
            return 0
        finally:
            s.close()

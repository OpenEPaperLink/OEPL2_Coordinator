# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Moving an OEPL1 access point (an ESP32-S3 with an ESP32-C6 radio) to OEPL2, from its IP address.

The OEPL1 firmware updates itself from a URL (POST /update_ota with url, md5, size). The coordinator serves the OEPL2
S3 firmware ("bridge" files in the AP firmware library, apfirmware.py) under a one-time token and lets the AP fetch
it. The new firmware keeps the AP's WiFi settings (the OEPL1 NVS keys), writes the OEPL2 AP firmware to the C6 on
its first start, and passes the C6's link through to TCP port 6638. The coordinator then claims the C6 over that
link (OEPL2_Protocol spec/12 "Provisioning") like any AP behind TCP.

Only the OEPL1 boards whose S3 firmware exists are offered (SUPPORTED). Going back needs the OEPL1 firmware flashed
by hand (over USB, or as a file on the new firmware's web page): the web UI says so before it starts.
"""
import hashlib
import http.client
import json
import logging
import secrets
import socket
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("oepl1ap")

# OEPL1 build (its /sysinfo "env") -> the S3 firmware's board name (the OEPL2-BRIDGE marker)
SUPPORTED = {"ESP32_S3_16_8_YELLOW_AP": "yellow"}
LINK_PORT, SIDE_PORT = 6638, 6639
HTTP_TIMEOUT = 6


def http_json(url, timeout=HTTP_TIMEOUT):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read(256 * 1024).decode("utf-8", "replace"))


def http_post(url, fields, timeout=HTTP_TIMEOUT):
    data = urllib.parse.urlencode(fields).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST"), timeout=timeout) as r:
        return r.status, r.read(4096).decode("utf-8", "replace")


def http_upload(host, path, name, blob, progress=None, timeout=60):
    """POST blob as the multipart field "f" (as a browser's file upload); progress(bytes sent). (status, text)."""
    boundary = "----oepl2" + secrets.token_hex(8)
    head = ('--%s\r\nContent-Disposition: form-data; name="f"; filename="%s"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n' % (boundary, name)).encode()
    tail = ("\r\n--%s--\r\n" % boundary).encode()
    c = http.client.HTTPConnection(host, 80, timeout=timeout)
    try:
        c.putrequest("POST", path)
        c.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
        c.putheader("Content-Length", str(len(head) + len(blob) + len(tail)))
        c.endheaders()
        c.send(head)
        for i in range(0, len(blob), 8192):
            c.send(blob[i:i + 8192])
            if progress:
                progress(min(len(blob), i + 8192))
        c.send(tail)
        r = c.getresponse()
        return r.status, r.read(4096).decode("utf-8", "replace")
    finally:
        c.close()


def clean_ip(ip):
    ip = str(ip or "").strip()
    for p in ("http://", "https://"):
        if ip.startswith(p):
            ip = ip[len(p):]
    ip = ip.split("/")[0].strip()
    if not ip or len(ip) > 64 or any(c in ip for c in " @?#"):
        raise ValueError("give the AP's IP address (or host name)")
    return ip


def local_ip_towards(ip):
    """This machine's address as the AP sees it (the interface the route to it uses)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 80))
        return s.getsockname()[0]
    finally:
        s.close()


def probe(ip):
    """What answers at ip: {"kind": "oepl1" | "bridge" | "none", ...}."""
    ip = clean_ip(ip)
    try:
        info = http_json("http://%s/sysinfo" % ip)
    except Exception as e:  # noqa: BLE001 - nothing there, or not an AP
        return {"kind": "none", "ip": ip, "error": str(e)}
    if isinstance(info.get("oepl2"), dict):
        s = info["oepl2"]
        return {"kind": "bridge", "ip": ip, "device": s.get("device"), "marker": s.get("marker"),
                "version": s.get("version"), "board": s.get("board"), "wifi": s.get("wifi"), "c6": s.get("c6"),
                "link": s.get("link"), "target": "socket://%s:%d" % (ip, LINK_PORT)}
    if "env" in info and "buildversion" in info:
        env = str(info.get("env"))
        board = SUPPORTED.get(env)
        reason = None
        if not board:
            reason = "no OEPL2 firmware for this OEPL1 board (%s) yet" % env
        elif not info.get("hasC6"):
            reason = "this AP has no ESP32-C6 radio"
        return {"kind": "oepl1", "ip": ip, "env": env, "version": info.get("buildversion"), "board": board,
                "supported": reason is None, "reason": reason, "alias": info.get("alias") or "",
                "radio": info.get("ap_typename"), "radio_fw": info.get("ap_version"), "radio_mac": info.get("radio_mac"),
                "channel": info.get("channel"), "flash": info.get("flashsize"), "psram": info.get("psramsize")}
    return {"kind": "none", "ip": ip, "error": "it answers, but not as an OEPL1 or OEPL2 AP"}


class Migrator:
    """The moves in progress and done (by IP), and the one-time downloads they serve."""

    def __init__(self, coord):
        self.coord = coord
        self.jobs = {}
        self.downloads = {}  # token -> {"blob", "sent", "done", "ip"}
        self.lock = threading.Lock()
        self.web_port = 8470
        self.public_url = ""  # http://host:port as the network sees this coordinator ("" = worked out per AP)

    def view(self):
        with self.lock:
            return [dict(j) for j in self.jobs.values()]

    def firmware_for(self, board):
        """The newest S3 firmware for a board in the library: (entry, blob), or raises ValueError."""
        best = None
        for e in self.coord.fwlib.list():
            if e.get("kind") == "bridge" and e.get("link") == board:
                if not best or int(e["version"], 16) > int(best["version"], 16):
                    best = e
        if not best:
            raise ValueError("no OEPL2 S3 firmware for the %s board in the AP firmware library: add it there (upload, "
                             "or a release source that has it)" % board)
        return best, self.coord.fwlib.read(best)

    def start(self, ip, name=""):
        p = probe(ip)
        if p["kind"] != "oepl1":
            raise ValueError("%s is not an OEPL1 AP (%s)" % (p["ip"], p.get("error") or p["kind"]))
        if not p["supported"]:
            raise ValueError(p["reason"])
        e, blob = self.firmware_for(p["board"])
        with self.lock:
            cur = self.jobs.get(p["ip"])
            if cur and cur["state"] not in ("done", "failed"):
                raise ValueError("a move of %s is already running" % p["ip"])
            job = self.jobs[p["ip"]] = {"ip": p["ip"], "name": (name or p["alias"] or "").strip()[:40],
                                        "state": "starting", "step": "Checking the AP", "percent": 0,
                                        "started": time.time(), "firmware": "%s %s" % (e["file"], e["version"]),
                                        "error": None, "mac": None, "env": p["env"]}
        threading.Thread(target=self._run, args=(job, blob), daemon=True).start()
        return dict(job)

    # ---- updates of the S3 firmware itself, later (the AP card offers a newer one from the library)
    @staticmethod
    def _marker_parts(marker):
        p = str(marker or "").split("/")
        return (p[2], p[3].lower()) if len(p) == 4 and p[0] == "OEPL2-BRIDGE" else (None, None)

    def bridge_offer(self, mac):
        """The newest S3 firmware in the library for this AP's board if newer than the one it runs, or None."""
        i = self.coord.side.view(mac)
        board, ver = self._marker_parts((i or {}).get("marker"))
        if not board:
            return None
        best = None
        for e in self.coord.fwlib.list():
            if e.get("kind") == "bridge" and e.get("link") == board and int(e["version"], 16) > int(ver, 16):
                if not best or int(e["version"], 16) > int(best["version"], 16):
                    best = e
        return {"id": best["id"], "version": best["version"], "file": best["file"]} if best else None

    def bridge_job(self, mac):
        i = self.coord.side.view(mac)
        with self.lock:
            j = self.jobs.get((i or {}).get("host"))
            return dict(j) if j and j.get("kind") == "s3" else None

    def bridge_update(self, mac):
        i = self.coord.side.view(mac)
        board, ver = self._marker_parts((i or {}).get("marker"))
        if not board or not i.get("host"):
            raise ValueError("this AP has no OEPL2 S3 firmware that the coordinator can reach (side channel)")
        e, blob = self.firmware_for(board)
        host = i["host"]
        with self.lock:
            cur = self.jobs.get(host)
            if cur and cur["state"] not in ("done", "failed"):
                raise ValueError("an update of %s is already running" % host)
            job = self.jobs[host] = {"ip": host, "kind": "s3", "name": self.coord.ap_name(mac), "state": "sending",
                                     "step": "The coordinator sends the firmware", "percent": 0, "started": time.time(),
                                     "firmware": "%s %s" % (e["file"], e["version"]), "from": ver, "error": None,
                                     "mac": mac}
        threading.Thread(target=self._run_update, args=(job, blob, e["version"].lower()), daemon=True).start()
        return dict(job)

    def _run_update(self, job, blob, new_ver):
        """The S3 runs OEPL2 already: push the file to its upload (as its web page's Install does); it checks the
        image, restarts into it, and keeps it once it runs (else it goes back by itself)."""
        ip = job["ip"]
        try:
            self._set(job, step="The coordinator sends the firmware")
            st, text = http_upload(ip, "/api/update", "oepl2-bridge-%s.bin" % new_ver, blob,
                                   lambda n: self._set(job, percent=int(n * 100 / len(blob))))
            if st != 200:
                raise ValueError("the AP refused the update: HTTP %d %s" % (st, text[:80]))
            self._set(job, state="restarting", step="The AP restarts with it", percent=100)
            t0 = time.time()
            while time.time() - t0 < 120:
                time.sleep(4)
                try:
                    p = probe(ip)
                except Exception:  # noqa: BLE001
                    continue
                if p["kind"] == "bridge" and str(p.get("version") or "").lower() == new_ver:
                    self._set(job, state="done", step="Done")
                    self.coord.event(None, "AP %s: S3 firmware %s" % (job["name"], new_ver), kind="ap")
                    return
            raise ValueError("the AP did not come back with %s" % new_ver)
        except Exception as e:  # noqa: BLE001
            self._fail(job, str(e))

    # ---- the one-time download (web route /migrate/<token>.bin)
    def download(self, token):
        with self.lock:
            return self.downloads.get(token)

    # ---- the move
    def _set(self, job, **kw):
        with self.lock:
            job.update(kw)
        self.coord.bus.publish("ap", {"migration": job["ip"]})

    def _fail(self, job, msg):
        self._set(job, state="failed", error=msg, failed_at=job.get("state"), step="Stopped")
        self.coord.event(None, "OEPL1 AP %s: the move to OEPL2 stopped: %s" % (job["ip"], msg), kind="ap",
                         level="warn")

    def _run(self, job, blob):
        ip = job["ip"]
        try:
            self._move(job, blob)
        except Exception as e:  # noqa: BLE001 - report it in the job
            log.exception("move of %s", ip)
            self._fail(job, str(e))
        finally:
            with self.lock:
                for t in [t for t, d in self.downloads.items() if d["ip"] == ip]:
                    del self.downloads[t]

    def download_url(self, ip, token):
        """Where the AP at ip downloads its firmware: the public URL when one is set (a container's own address is
        not reachable from the network), else the address the route to the AP leaves from."""
        base = self.public_url or "http://%s:%d" % (local_ip_towards(ip), self.web_port)
        return "%s/migrate/%s.bin" % (base, token)

    def _move(self, job, blob):
        ip = job["ip"]
        self.coord.event(None, "OEPL1 AP %s: moving to OEPL2 (%s)" % (ip, job["firmware"]), kind="ap", level="warn")
        token = secrets.token_urlsafe(18)
        d = {"blob": blob, "sent": 0, "done": False, "ip": socket.gethostbyname(ip)}  # only the AP may fetch it
        with self.lock:
            self.downloads[token] = d
        url = self.download_url(ip, token)
        md5 = hashlib.md5(blob).hexdigest()

        # 1. the AP downloads and installs the S3 firmware
        self._set(job, state="downloading", step="The AP downloads the OEPL2 firmware", percent=0)
        st, text = http_post("http://%s/update_ota" % ip, {"url": url, "md5": md5, "size": str(len(blob))})
        if st != 200:
            raise ValueError("the AP refused the update: HTTP %d %s" % (st, text[:80]))
        t0 = time.time()
        while not d["done"]:
            if time.time() - t0 > 180:
                raise ValueError("the AP did not download the firmware (from %s)" % url.split("/migrate/")[0])
            self._set(job, percent=int(d["sent"] * 100 / len(blob)))
            time.sleep(1)
        self._set(job, percent=100, state="installing", step="The AP writes the firmware")
        time.sleep(8)  # it checks the MD5 and marks the new firmware, then waits for a restart

        # 2. restart; the OEPL2 firmware answers at /sysinfo with "oepl2"
        self._set(job, state="restarting", step="The AP restarts with OEPL2")
        try:
            http_post("http://%s/reboot" % ip, {})
        except Exception:  # noqa: BLE001 - it may drop the connection as it goes
            pass
        time.sleep(10)
        t0, last = time.time(), None
        while True:
            if time.time() - t0 > 180:
                raise ValueError("the AP did not come back (%s)" % (last.get("kind") if last else "no answer"))
            try:
                last = probe(ip)
            except Exception:  # noqa: BLE001
                last = None
            if last and last["kind"] == "bridge":
                break
            if last and last["kind"] == "oepl1" and time.time() - t0 > 30:
                raise ValueError("the AP restarted with OEPL1: it did not take the new firmware")
            time.sleep(3)
        self.coord.event(None, "OEPL1 AP %s now runs %s" % (ip, last.get("marker")), kind="ap")

        # 3. it writes the OEPL2 AP firmware to its C6 radio
        self._set(job, state="radio", step="The AP writes OEPL2 to its radio", percent=0)
        t0 = time.time()
        while True:
            if time.time() - t0 > 300:
                raise ValueError("the radio did not start OEPL2")
            try:
                s = http_json("http://%s/api/status" % ip)
            except Exception:  # noqa: BLE001
                time.sleep(3)
                continue
            c = s.get("c6") or {}
            self._set(job, percent=int(c.get("flash_percent") or 0) if c.get("state") == "flashing" else job["percent"])
            if c.get("state") == "running" and c.get("version"):
                break
            if c.get("state") == "failed":
                raise ValueError("writing the radio failed: %s" % (c.get("flash_msg") or "?"))
            time.sleep(2)

        # 4. claim the radio over TCP (it has no link key: claimable for 10 minutes after it started)
        self._set(job, state="claiming", step="The coordinator claims the radio", percent=100)
        target = "socket://%s:%d" % (ip, LINK_PORT)
        err = None
        for _ in range(4):
            try:
                r = self.coord.add_ap_manual(target, "", job["name"], claim=True)
                self._set(job, state="done", step="Done", mac=r.get("mac"))
                self.coord.event(None, "OEPL1 AP %s moved to OEPL2: AP %s" % (ip, r.get("mac")), kind="ap")
                return
            except ValueError as e:
                err = str(e)
                if "already used" in err:
                    self._set(job, state="done", step="Done (already added)")
                    return
                time.sleep(8)
        raise ValueError("claiming the radio failed: %s" % err)

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""AP firmware files: find them (local builds, downloads, uploads), fetch them from release pages, flash them.

An AP image is recognised by its ESP image header (magic E9, chip id) and the marker the firmware carries,
"OEPL2-AP/<chip>/<link>/<version>" (the AP firmware's ap.h). Two kinds:
  app   the application only: for an update over the coordinator link (apota.c), or flashed at 0x20000
  full  bootloader + partition table + otadata + app in one file from offset 0: for a fresh device over USB
A local build directory (ap/build-<chip>) yields both: its app, and a full image composed from flasher_args.json.

Sources (Settings): URLs of release pages, checked on request.
  https://github.com/<owner>/<repo>[/releases]   GitHub releases (API): assets whose name ends in .bin
  .../manifest.json                              {"files": [{"url": ..., "sha256": ...}, ...]}
  any other URL ending in .bin                    that one file
Downloads are kept in <data>/firmware/ap/ and only if they parse as OEPL2 AP firmware.
"""
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

CHIP_IDS = {0x000D: "c6", 0x0010: "h2"}
S3_CHIP_ID = 0x0009
# The S3 firmware of an S3+C6 AP (the AP firmware repository's platforms/s3bridge): WiFi, the TCP bridge to the C6's
# link, its LCD. Not radio firmware: it is only used to move an OEPL1 AP to OEPL2 (oepl1ap.py).
BRIDGE_MARKER = re.compile(rb"OEPL2-BRIDGE/(s3)/([a-z0-9-]{2,24})/([0-9a-f]{4})\0")
ESP_CHIPS = {"c6": "esp32c6", "h2": "esp32h2"}
MARKER = re.compile(rb"OEPL2-AP/([a-z0-9]{2,6})/([a-z0-9-]{2,40})/([0-9a-f]{4})\0")
APP_OFFSET = 0x20000
MAX_FILE = 4 * 1024 * 1024
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
UA = "oepl2-coordinator"


EFR_MAGIC = b"OEPL2EFR"
EFR_CHIPS = {21: "mg21", 24: "mg24"}           # header chip -> marker chip name
EFR_LOAD = {21: 0x00006000, 24: 0x08008000}    # where the application is linked


def parse_efr(blob):
    """An EFR32 update image: a 64-byte header "<8sHHII32s12x" (magic, header size, chip, load address, application
    size, SHA-256 of the application), then the application with its OEPL2-AP marker. The whole file goes to the AP
    over the link; the AP checks the header again. (-full.gbl / -factory.hex files are for recovery: not handled.)"""
    if len(blob) < 64:
        raise ValueError("too short for an EFR32 image")
    magic, hsize, chip, load, size, sha = struct.unpack_from("<8sHHII32s", blob)
    if hsize != 64:
        raise ValueError("EFR32 image header size %d, expected 64" % hsize)
    name = EFR_CHIPS.get(chip)
    if not name:
        raise ValueError("EFR32 image for chip %d: unknown" % chip)
    if load != EFR_LOAD[chip]:
        raise ValueError("EFR32 image loads at %08x, %s apps load at %08x" % (load, name, EFR_LOAD[chip]))
    if size % 4 or size == 0 or len(blob) < 64 + size:
        raise ValueError("EFR32 image: application size %d does not fit the file (%d bytes)" % (size, len(blob)))
    app = blob[64:64 + size]
    if hashlib.sha256(app).digest() != sha:
        raise ValueError("EFR32 image: the application's SHA-256 does not match its header (damaged file)")
    m = MARKER.search(app)
    if not m:
        raise ValueError("no OEPL2 AP marker in the EFR32 image")
    mchip, link, ver = (x.decode() for x in m.groups())
    if mchip != name:
        raise ValueError("marker says %s, image header says %s" % (mchip, name))
    return {"kind": "app", "chip": name, "link": link, "version": ver, "app": blob[:64 + size]}


def parse(blob):
    """Bytes -> {"kind", "chip", "link", "version", "app"(bytes)} or raises ValueError. "app" is what goes to the AP
    over the link: the ESP32 application, or the whole EFR32 update image. Kind "bridge": the S3 firmware of an
    S3+C6 AP (chip "s3", "link" = its board), installed by oepl1ap.py, never sent over a link."""
    if blob[:8] == EFR_MAGIC:
        return parse_efr(blob)
    if len(blob) < 64 or blob[0] != 0xE9:
        raise ValueError("not an ESP32 or EFR32 AP image")
    if struct.unpack("<H", blob[12:14])[0] == S3_CHIP_ID:
        m = BRIDGE_MARKER.search(blob)
        if not m:
            raise ValueError("an ESP32-S3 image without an OEPL2-BRIDGE marker: not the OEPL2 S3 firmware")
        chip, board, ver = (x.decode() for x in m.groups())
        return {"kind": "bridge", "chip": chip, "link": board, "version": ver, "app": blob}
    kind, app = "app", blob
    if len(blob) > APP_OFFSET + 64 and blob[0x8000:0x8002] == b"\xaa\x50" and blob[APP_OFFSET] == 0xE9:
        kind, app = "full", blob[APP_OFFSET:].rstrip(b"\xff")
    chip = CHIP_IDS.get(struct.unpack("<H", app[12:14])[0])
    if not chip:
        raise ValueError("not an ESP32-C6 or -H2 image (chip id %04x)" % struct.unpack("<H", app[12:14])[0])
    m = MARKER.search(app)
    if not m:
        raise ValueError("no OEPL2 AP marker: not OEPL2 AP firmware (0303 or later)")
    mchip, link, ver = (x.decode() for x in m.groups())
    if mchip != chip:
        raise ValueError("marker says %s, image header says %s" % (mchip, chip))
    return {"kind": kind, "chip": chip, "link": link, "version": ver, "app": app}


def _entry(path, blob, source):
    d = parse(blob)
    sha = hashlib.sha256(blob).hexdigest()
    return {"id": sha[:16], "sha256": sha, "file": os.path.basename(path), "path": path, "source": source,
            "kind": d["kind"], "chip": d["chip"], "link": d["link"], "version": d["version"], "size": len(blob),
            "app_size": len(d["app"]), "mtime": os.path.getmtime(path) if os.path.exists(path) else None}


def http_get(url, accept=None, limit=MAX_FILE):
    """Fetch a URL: https only (or localhost, for tests), at most limit bytes."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("only https sources (or localhost)")
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Accept": accept} if accept else {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("%s is larger than %d bytes" % (url, limit))
    return data


def github_releases(src, limit=10):
    """A https://github.com/<owner>/<repo>[/...] source -> its latest releases (GitHub API), or None for other URLs."""
    u = urllib.parse.urlparse(src)
    if u.hostname != "github.com":
        return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        raise ValueError("a GitHub source is https://github.com/<owner>/<repo>")
    api = "https://api.github.com/repos/%s/%s/releases?per_page=%d" % (parts[0], parts[1], limit)
    return [r for r in json.loads(http_get(api, "application/vnd.github+json", 4 * 1024 * 1024)) if not r.get("draft")]


def compose_full(build_dir):
    """A full image (from 0) out of an ESP-IDF build directory's flasher_args.json."""
    with open(os.path.join(build_dir, "flasher_args.json")) as f:
        fa = json.load(f)
    parts = sorted((int(o, 16), os.path.join(build_dir, p)) for o, p in fa["flash_files"].items())
    end = max(o + os.path.getsize(p) for o, p in parts)
    img = bytearray(b"\xff" * end)
    for o, p in parts:
        with open(p, "rb") as f:
            d = f.read()
        img[o:o + len(d)] = d
    return bytes(img)


class Library:
    def __init__(self, datadir):
        self.dir = os.path.join(datadir, "firmware", "ap")
        os.makedirs(self.dir, exist_ok=True)
        self.build_dirs = [os.path.join(REPO, "ap", "build-c6"), os.path.join(REPO, "ap", "build-h2")]
        self.last_fetch = None

    def list(self):
        out = []
        for name in sorted(os.listdir(self.dir)):
            p = os.path.join(self.dir, name)
            if not name.endswith(".bin") or not os.path.isfile(p):
                continue
            try:
                with open(p, "rb") as f:
                    out.append(_entry(p, f.read(), "download" if not name.startswith("upload-") else "upload"))
            except (OSError, ValueError):
                continue
        for bd in self.build_dirs:  # local builds: the app, and the full image composed from the parts
            app = os.path.join(bd, "oepl2_ap.bin")
            if not os.path.exists(app):
                continue
            try:
                with open(app, "rb") as f:
                    out.append(_entry(app, f.read(), "local build"))
                full = compose_full(bd)
                e = _entry(app, full, "local build")
                e.update(file=os.path.basename(bd) + " (full)", path=bd + "#full")
                out.append(e)
            except (OSError, ValueError, KeyError):
                continue
        out.sort(key=lambda e: (e["chip"], e["link"], e["version"], e["kind"]), reverse=True)
        return out

    def get(self, fid):
        for e in self.list():
            if e["id"] == fid:
                return e, self.read(e)
        raise KeyError(fid)

    def read(self, e):
        if e["path"].endswith("#full"):
            return compose_full(e["path"][:-5])
        with open(e["path"], "rb") as f:
            return f.read()

    def app_of(self, e, blob):
        return parse(blob)["app"]

    def add_upload(self, name, blob):
        parse(blob)  # refuse anything that is not OEPL2 AP firmware
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(name or "firmware.bin"))[:80]
        if not safe.endswith(".bin"):
            safe += ".bin"
        p = os.path.join(self.dir, "upload-" + safe)
        with open(p, "wb") as f:
            f.write(blob)
        return _entry(p, blob, "upload")

    def remove(self, fid):
        for e in self.list():
            if e["id"] == fid and e["source"] in ("download", "upload"):
                os.remove(e["path"])
                return True
        raise KeyError(fid)

    # ---- release pages
    def _get(self, url, accept=None, limit=MAX_FILE):
        return http_get(url, accept, limit)

    def _candidates(self, src):
        """(name, url, sha256 or None) of the .bin files a source offers."""
        u = urllib.parse.urlparse(src)
        rel = github_releases(src)
        if rel is not None:
            for r in rel:
                for a in r.get("assets") or []:
                    if a.get("name", "").endswith(".bin") and ("-ap-" in a["name"] or "-bridge-" in a["name"]):
                        yield a["name"], a["browser_download_url"], None
            return
        if u.path.endswith(".json"):
            man = json.loads(self._get(src, "application/json", 1024 * 1024))
            for f in man.get("files") or []:
                if f.get("kind", "ap") not in ("ap", "bridge") or not f["url"].endswith(".bin"):
                    continue  # tag firmware (tagfirmware.py), and recovery files (.gbl, .hex) the coordinator doesn't use
                url = urllib.parse.urljoin(src, f["url"])
                yield os.path.basename(urllib.parse.urlparse(url).path), url, f.get("sha256")
            return
        if u.path.endswith(".bin"):
            yield os.path.basename(u.path), src, None
            return
        raise ValueError("unknown source type: give a GitHub repository, a manifest .json or a .bin URL")

    def fetch(self, sources):
        """Download what the sources offer and is not here yet. Returns a report per source."""
        have = {e["sha256"] for e in self.list()}
        names = set(os.listdir(self.dir))
        report = []
        for src in sources:
            r = {"source": src, "new": [], "errors": []}
            try:
                for name, url, sha in self._candidates(src):
                    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80]
                    if safe in names:
                        continue
                    try:
                        blob = self._get(url, "application/octet-stream")
                        if sha and hashlib.sha256(blob).hexdigest() != sha.lower():
                            raise ValueError("SHA-256 does not match the manifest")
                        parse(blob)
                        if hashlib.sha256(blob).hexdigest() in have:
                            continue
                        with open(os.path.join(self.dir, safe), "wb") as f:
                            f.write(blob)
                        names.add(safe)
                        r["new"].append(safe)
                    except Exception as e:  # noqa: BLE001
                        r["errors"].append("%s: %s" % (name, e))
            except Exception as e:  # noqa: BLE001
                r["errors"].append(str(e))
            report.append(r)
        self.last_fetch = {"t": time.time(), "report": report}
        return report


# ---- USB flashing (esptool, in this venv) ---------------------------------------------------------------------------
def _esptool(args, timeout=180, progress=None):
    cmd = [sys.executable, "-m", "esptool"] + args
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                         encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONUTF8="1"))  # (Windows: not cp1252)
    out = []
    t0 = time.time()
    buf = ""
    while True:
        ch = p.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            if buf.strip():
                out.append(buf.strip())
                if progress:
                    progress(buf.strip())
            buf = ""
        else:
            buf += ch
        if time.time() - t0 > timeout:
            p.kill()
            raise TimeoutError("esptool took longer than %d s" % timeout)
    rc = p.wait()
    return rc, out


def detect(port):
    """Ask the ROM bootloader which chip this is (resets the device into download mode and back)."""
    import aplink  # (the port name: a by-id path or usb:<serial>)
    rc, out = _esptool(["--port", aplink.resolve_port(port), "--before", "default-reset", "--after", "hard-reset", "chip-id"], timeout=40)
    text = "\n".join(out)
    m = re.search(r"Chip (?:type|is):?\s*(ESP32-[A-Z0-9]+)", text)
    if rc != 0 or not m:
        raise RuntimeError("could not identify the chip: %s" % (out[-1] if out else "no output"))
    name = m.group(1)
    chip = "c6" if name.startswith("ESP32-C6") else "h2" if name.startswith("ESP32-H2") else None  # e.g. ESP32-H2FH4
    mac = re.search(r"MAC:\s*([0-9a-f:]{17})", text)
    return {"chip": chip, "name": name, "mac": mac.group(1) if mac else None}


def flash_full(port, chip, blob, progress=None):
    """Write a full image from offset 0 (erases what lies under it, NVS included: the AP needs provisioning)."""
    import aplink
    fd, path = tempfile.mkstemp(prefix="oepl2-ap-", suffix=".bin")
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
    try:
        def prog(line):
            m = re.search(r"\(\s*(\d+)\s*%\)|(\d+)\s*%", line)
            if progress and m:
                progress(int(m.group(1) or m.group(2)), line)
        rc, out = _esptool(["--chip", ESP_CHIPS[chip], "--port", aplink.resolve_port(port), "-b", "460800", "--before", "default-reset",
                            "--after", "hard-reset", "write-flash", "--flash-mode", "dio", "--flash-size", "4MB",
                            "0x0", path], timeout=240, progress=prog)
    finally:
        os.remove(path)
    if rc != 0:
        raise RuntimeError("esptool failed: %s" % (out[-1] if out else "?"))
    return out[-3:]

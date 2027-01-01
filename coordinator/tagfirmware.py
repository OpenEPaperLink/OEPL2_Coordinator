# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Tag firmware library: files in <data>/firmware/tag/, from uploads and release sources (OEPL2_Protocol
spec/10-firmware-update.md "Where firmware comes from").

A file is any OEPL2 tag image that passes proto.parse_fw for one of the chips; its build and version come from its
OEPL2-FW marker. Release sources are the same list as for AP firmware (Settings, "Firmware sources"):
  https://github.com/<owner>/<repo>   its releases' assets (oepl2-<chip>-<build>-<version>.bin, and manifest.json)
  .../manifest.json                   files with "kind": "tag"
A release offers one file per board build; only the builds the network needs (`wanted`) are downloaded.

A tag's own URL (identify TLV 09) is a source for that tag's build only, and only once the user has allowed its
domain: fetching tells that server the user's address.

`requires` from a manifest (protocol, coordinator, ap: minimum versions) is kept with the file; check() says why a
file can't be sent yet. Nothing installs by itself.
"""
import hashlib
import json
import os
import re
import time
import urllib.parse

import proto
import version
from apfirmware import github_releases, http_get

MAX_FILE = 512 * 1024
NAME = re.compile(r"^oepl2-([a-z0-9]+)-([A-Za-z0-9_]+)-([0-9A-Fa-f]{4})\.bin$")


def detect(blob, name=""):
    """Bytes -> {"chip", "build", "version"}; raises ValueError for anything that isn't OEPL2 tag firmware."""
    m = NAME.match(os.path.basename(name))
    # a file named for a chip is checked for that chip, known or not (unknown: the generic checks, proto.parse_fw);
    # an unnamed upload is tried against the chips this coordinator knows
    chips = [m.group(1)] if m else list(proto.FW_CHIPS)
    errors = []
    for chip in chips:
        try:
            return dict(proto.parse_fw(blob, chip), chip=chip)
        except ValueError as e:
            errors.append("%s: %s" % (chip, e))
    raise ValueError("not OEPL2 tag firmware (%s)" % "; ".join(errors))


def _vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v)))


def check(entry, ap_versions):
    """Why a library file can't be used now (its manifest's `requires`), or None. ap_versions: the connected APs'."""
    req = entry.get("requires") or {}
    if req.get("protocol") and int(req["protocol"]) > version.PROTOCOL:
        return "needs protocol %s (this coordinator speaks %d)" % (req["protocol"], version.PROTOCOL)
    if req.get("coordinator") and _vtuple(req["coordinator"]) > _vtuple(version.VERSION):
        return "needs coordinator %s or newer (this is %s)" % (req["coordinator"], version.VERSION)
    if req.get("ap"):
        need = int(str(req["ap"]), 16)
        old = [v for v in ap_versions if v is not None and v < need]
        if old:
            return "update the access points first (needs AP firmware %s)" % str(req["ap"]).upper()
    return None


class Library:
    def __init__(self, datadir):
        self.dir = os.path.join(datadir, "firmware", "tag")
        os.makedirs(self.dir, exist_ok=True)
        self.index_path = os.path.join(self.dir, "index.json")
        self.last_fetch = None
        self._cache = {}  # file name -> (mtime, size, entry), so list() parses each file once

    # ---- the index: what we know about a file beyond its bytes (where it came from, its manifest's requires)
    def _index(self):
        try:
            with open(self.index_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_index(self, idx):
        tmp = self.index_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(idx, f, indent=1)
        os.replace(tmp, self.index_path)

    def list(self):
        idx = self._index()
        out = []
        for name in sorted(os.listdir(self.dir)):
            p = os.path.join(self.dir, name)
            if not name.endswith(".bin") or not os.path.isfile(p):
                continue
            st = os.stat(p)
            c = self._cache.get(name)
            if not c or c[0] != st.st_mtime or c[1] != st.st_size:
                with open(p, "rb") as f:
                    blob = f.read()
                try:
                    info = detect(blob, name)
                except ValueError as e:
                    info = {"error": str(e)}
                c = (st.st_mtime, st.st_size, dict(info, sha256=hashlib.sha256(blob).hexdigest()))
                self._cache[name] = c
            e = dict(c[2], name=name, path=p, size=st.st_size, id=c[2]["sha256"][:12])
            e.update({k: v for k, v in (idx.get(c[2]["sha256"]) or {}).items() if k in ("source", "requires", "added")})
            out.append(e)
        return out

    def get(self, fid):
        for e in self.list():
            if e["id"] == fid or e["name"] == fid:
                return e
        raise KeyError(fid)

    def read(self, fid):
        with open(self.get(fid)["path"], "rb") as f:
            return f.read()

    def newest(self, build, chip=None, repo_only=False):
        """The newest valid file for a build (and chip), or None. repo_only: only files from release sources."""
        best = None
        for e in self.list():
            if e.get("error") or e["build"] != build or (chip and e["chip"] != chip):
                continue
            if repo_only and e.get("source", "upload") in ("upload", None):
                continue
            if not best or e["version"] > best["version"]:
                best = e
        return best

    def add(self, blob, name=None, source="upload", requires=None):
        """Store a file (checked). Returns its entry."""
        if len(blob) > MAX_FILE:
            raise ValueError("larger than %d bytes" % MAX_FILE)
        info = detect(blob, name or "")
        sha = hashlib.sha256(blob).hexdigest()
        for e in self.list():
            if e.get("sha256") == sha:
                return e
        fname = "oepl2-%s-%s-%04X.bin" % (info["chip"], info["build"], info["version"])
        if os.path.exists(os.path.join(self.dir, fname)):
            fname = fname[:-4] + "-" + sha[:8] + ".bin"
        with open(os.path.join(self.dir, fname), "wb") as f:
            f.write(blob)
        idx = self._index()
        idx[sha] = {"source": source, "requires": requires or None, "added": time.time()}
        self._save_index(idx)
        return self.get(fname)

    def remove(self, fid):
        e = self.get(fid)
        os.remove(e["path"])
        idx = self._index()
        if idx.pop(e.get("sha256"), None) is not None:
            self._save_index(idx)
        return True

    # ---- release sources
    def _candidates(self, src):
        """(name, url, sha256 or None, requires or None, build or None) of the tag files a source offers."""
        rel = github_releases(src)
        if rel is not None:
            for r in rel:
                assets = {a.get("name"): a for a in r.get("assets") or []}
                if "manifest.json" in assets:  # the manifest has requires and checksums
                    yield from self._manifest(assets["manifest.json"]["browser_download_url"])
                    continue
                for n, a in assets.items():
                    m = NAME.match(n or "")
                    if m and "-ap-" not in n:
                        yield n, a["browser_download_url"], None, None, m.group(2)
            return
        u = urllib.parse.urlparse(src)
        if u.path.endswith(".json"):
            yield from self._manifest(src)
            return
        if u.path.endswith(".bin"):
            m = NAME.match(os.path.basename(u.path))
            yield os.path.basename(u.path), src, None, None, m.group(2) if m else None
            return
        raise ValueError("unknown source type: give a GitHub repository, a manifest .json or a .bin URL")

    def _manifest(self, url):
        man = json.loads(http_get(url, "application/json", 1024 * 1024))
        for f in man.get("files") or []:
            if f.get("kind") != "tag":
                continue
            u = urllib.parse.urljoin(url, f["url"])
            yield os.path.basename(urllib.parse.urlparse(u).path), u, f.get("sha256"), f.get("requires"), f.get("build")

    def fetch(self, sources, wanted=None):
        """Download the files the sources offer for the wanted builds (None: all) that aren't here yet.
        sources: [url] or [(url, builds or None)] (a tag's own URL is limited to its build). Returns a report."""
        have = {e.get("sha256") for e in self.list()}
        names = set(os.listdir(self.dir))
        report = []
        for src in sources:
            src, only = src if isinstance(src, tuple) else (src, None)
            r = {"source": src, "new": [], "errors": []}
            try:
                for name, url, sha, req, build in self._candidates(src):
                    if build and wanted is not None and build not in wanted:
                        continue
                    if build and only is not None and build not in only:
                        continue
                    if name in names or (sha and sha.lower() in have):
                        continue
                    try:
                        blob = http_get(url, "application/octet-stream", MAX_FILE)
                        if sha and hashlib.sha256(blob).hexdigest() != sha.lower():
                            raise ValueError("SHA-256 does not match the manifest")
                        info = detect(blob, name)
                        if (wanted is not None and info["build"] not in wanted) or (only is not None and
                                                                                   info["build"] not in only):
                            continue
                        e = self.add(blob, name, source=src, requires=req)
                        have.add(e["sha256"])
                        names.add(e["name"])
                        r["new"].append(e["name"])
                    except Exception as ex:  # noqa: BLE001  one bad file doesn't stop the rest
                        r["errors"].append("%s: %s" % (name, ex))
            except Exception as ex:  # noqa: BLE001
                r["errors"].append(str(ex))
            report.append(r)
        self.last_fetch = {"at": time.time(), "report": report}
        return report


def same_source(a, b):
    """Two source URLs for the same place (case and a trailing slash or /releases don't matter)."""
    n = lambda u: re.sub(r"(/releases)?/*$", "", (u or "").strip().lower())  # noqa: E731
    return n(a) == n(b)


def domain(url):
    return (urllib.parse.urlparse(url or "").hostname or "").lower()

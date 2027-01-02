# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Backups (Settings, Backup): everything needed to bring a coordinator back, or move it to another computer, in
one file encrypted with a password the user chooses.

In it: state.json (the tags and their keys, settings), aps.json (the access points and their link keys),
users.json (users, password hashes, API keys; not the sign-in sessions) and the pictures the tags show or have queued. Not in it: the firmware
libraries (the release sources fetch them again) and the log.

File format (.oepl2backup): MAGIC (8 bytes) | header length (2, little endian) | header (JSON: format, kdf and its
parameters, salt, nonce, created, coordinator version, network id) | AES-256-GCM of a zip, with the header as
associated data. The key: scrypt(password, salt, n=2^15, r=8, p=1, 32 bytes). A wrong password or a changed byte
fails the GCM tag.

Restoring replaces those files, keeps the ones it replaces in data/pre-restore-<time>/, and restarts the
coordinator (in place; on Windows it exits and the service starts it again).
"""
import io
import json
import logging
import os
import secrets
import shutil
import struct
import sys
import threading
import time
import zipfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import version

log = logging.getLogger("backup")

MAGIC = b"OEPL2BAK"
FORMAT = 1
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
MIN_PASSWORD = 8
FILES = ("state.json", "aps.json", "users.json")
MAX_BACKUP = 200 * 1024 * 1024


def _key(password, salt, kdf):
    import hashlib
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=kdf["n"], r=kdf["r"], p=kdf["p"], dklen=32,
                          maxmem=256 * 1024 * 1024)


def _image_ids(obj, out):
    """Every image id the state refers to (tags' pictures, queued images and firmware)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "image_id" and isinstance(v, int):
                out.add(v)
            else:
                _image_ids(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _image_ids(v, out)
    return out


def export(coord, auth, password):
    """The backup file (bytes)."""
    if len(password or "") < MIN_PASSWORD:
        raise ValueError("the password needs %d characters or more" % MIN_PASSWORD)
    buf = io.BytesIO()
    with coord.lock, auth.lock:
        coord._save()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in FILES:
                p = os.path.join(coord.datadir, name)
                if not os.path.exists(p):
                    continue
                if name == "users.json":  # without the sign-in sessions: after a restore, everyone signs in again
                    with open(p) as f:
                        u = json.load(f)
                    u["sessions"] = {}
                    z.writestr(name, json.dumps(u, indent=1))
                else:
                    z.write(p, name)
            ids = _image_ids(coord.state.get("tags", {}), set())
            n = 0
            for iid in sorted(ids):
                for ext in (".png", ".bin"):
                    p = os.path.join(coord.imgdir, "%d%s" % (iid, ext))
                    if os.path.exists(p):
                        z.write(p, "images/%d%s" % (iid, ext))
                        n += 1
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = json.dumps({"format": FORMAT, "kdf": dict(SCRYPT, name="scrypt"), "salt": salt.hex(), "nonce": nonce.hex(),
                         "created": time.time(), "coordinator": version.VERSION,
                         "network": coord.state.get("net_id"), "tags": len(coord.state.get("tags", {})),
                         "images": n}, separators=(",", ":")).encode()
    ct = AESGCM(_key(password, salt, SCRYPT)).encrypt(nonce, buf.getvalue(), header)
    return MAGIC + struct.pack("<H", len(header)) + header + ct


def filename(coord):
    return "oepl2-backup-%s.oepl2backup" % time.strftime("%Y%m%d-%H%M")


def open_backup(blob, password):
    """-> (header, {name: bytes}) of a backup, checked; ValueError for anything wrong (the password included)."""
    if len(blob) > MAX_BACKUP:
        raise ValueError("larger than a backup can be")
    if blob[:8] != MAGIC or len(blob) < 10:
        raise ValueError("not an OEPL2 coordinator backup")
    (hl,) = struct.unpack_from("<H", blob, 8)
    hdr_raw = blob[10:10 + hl]
    try:
        hdr = json.loads(hdr_raw)
    except ValueError:
        raise ValueError("a damaged backup (its header)")
    if hdr.get("format") != FORMAT:
        raise ValueError("a backup in a newer format (%s): update this coordinator first" % hdr.get("format"))
    kdf = hdr.get("kdf") or {}
    if kdf.get("name") != "scrypt" or kdf.get("n", 0) > 2 ** 20:
        raise ValueError("a backup with unknown key parameters")
    try:
        data = AESGCM(_key(password or "", bytes.fromhex(hdr["salt"]), kdf)).decrypt(
            bytes.fromhex(hdr["nonce"]), blob[10 + hl:], hdr_raw)
    except InvalidTag:
        raise ValueError("wrong password, or the file was changed")
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if n in FILES or (n.startswith("images/") and n.count("/") == 1 and n[7:].replace(".", "", 1).isalnum()):
                files[n] = z.read(n)
    if "state.json" not in files:
        raise ValueError("the backup has no state.json")
    try:
        state = json.loads(files["state.json"])
        for n in ("aps.json", "users.json"):
            if n in files:
                json.loads(files[n])
    except ValueError:
        raise ValueError("a damaged backup (its JSON)")
    if not isinstance(state, dict) or "net_id" not in state:
        raise ValueError("the backup's state.json is not a coordinator's")
    return hdr, files


def summary(hdr, files):
    st = json.loads(files["state.json"])
    aps = json.loads(files["aps.json"]) if "aps.json" in files else {}
    users = json.loads(files["users.json"]) if "users.json" in files else {}
    return {"created": hdr.get("created"), "coordinator": hdr.get("coordinator"), "network": st.get("net_id"),
            "tags": len(st.get("tags", {})), "aps": len(aps), "users": len((users or {}).get("users", {})),
            "images": sum(1 for n in files if n.startswith("images/"))}


def restore_later(coord, auth, files, delay=1.5):
    """Write the backup's files and restart, after delay seconds (so the web answer gets out first)."""
    def run():
        time.sleep(delay)
        with coord.lock, auth.lock:
            coord._stop = True  # (nothing saves state any more: the files below stay as written)
            d = coord.datadir
            keep = os.path.join(d, "pre-restore-%s" % time.strftime("%Y%m%d-%H%M%S"))
            os.makedirs(keep, exist_ok=True)
            for name in FILES:
                if os.path.exists(os.path.join(d, name)):
                    shutil.copy2(os.path.join(d, name), os.path.join(keep, name))
            for name, b in files.items():
                p = os.path.join(d, *name.split("/"))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                tmp = p + ".tmp"
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
                    f.write(b)
                os.replace(tmp, p)
            for name in FILES:  # a file the backup doesn't have: gone (the previous one is in keep)
                if name not in files and os.path.exists(os.path.join(d, name)):
                    os.remove(os.path.join(d, name))
            log.warning("backup restored (previous files in %s): restarting", keep)
            restart()
    threading.Thread(target=run, name="restore", daemon=True).start()


def restart():
    """Start the coordinator again with the same arguments. On Windows the service starts it again when it exits."""
    logging.shutdown()
    if os.name == "nt":
        os._exit(75)
    os.execv(sys.executable, [sys.executable] + sys.argv)

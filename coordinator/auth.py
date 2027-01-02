# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Users, sessions and API keys for the web UI and API (data/users.json, mode 0600).

- Passwords: hashlib.scrypt (n=2^14, r=8, p=1, 32 bytes) with a random 16-byte salt per user.
- Sessions: random 32-byte tokens in an HttpOnly, SameSite=Strict cookie. Only the SHA-256 of a token is stored,
  with a sliding expiry (7 days idle, 30 days at most).
- API keys: "oepl2_" + 32 random bytes (base64url), shown once; only the SHA-256 is stored. Accepted as
  "Authorization: Bearer <key>". A key acts for the user who made it; deleting the user deletes their keys.
- CSRF: requests authenticated by the cookie that change something must carry "X-Requested-With" (browsers only
  send custom headers same-origin without CORS, which this server never allows), and, when the browser sends an
  Origin header, it must match the Host. Requests with a bearer key are not exposed to CSRF.

The file is re-read when it changes on disk, so `users.py` (the command-line tool) works while the server runs.
"""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from urllib.parse import urlparse

from store import read_json, write_json

SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
SESSION_IDLE = 7 * 86400
SESSION_MAX = 30 * 86400
TOUCH_EVERY = 600          # persist a session's sliding expiry at most this often
KEY_PREFIX = "oepl2_"
NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,32}$")
MIN_PASSWORD = 8
COOKIE = "oepl2_session"
CSRF_HEADER = "X-Requested-With"

# ---- what an API key may do. A key without "rights" (made before they existed, or "Full access") may do all a
# user may. A key with rights may only call the routes below that need one of its rights; anything not listed
# (users, API keys, passwords) needs full access.
RIGHTS = [  # (id, group, label)
    ("tags.view", "Tags", "See tags, their status, queue and pictures"),
    ("tags.images", "Tags", "Send images, segments, LED patterns and NFC content (and cancel queued ones)"),
    ("tags.manage", "Tags", "Tag settings and commands: name, interval, refresh, firmware, unpair, forget"),
    ("tags.pair", "Tags", "Pairing: the pairing window, pairing codes, the setup wizard"),
    ("aps.view", "Access points", "See access points, their statistics and firmware"),
    ("aps.manage", "Access points", "Add, change, update and remove access points; OEPL1 access points and tags"),
    ("activity.view", "Activity", "See the activity log"),
    ("settings.view", "Settings", "See the settings and the firmware libraries"),
    ("settings.manage", "Settings", "Change settings, firmware sources and libraries; debug bundles"),
]
RIGHT_IDS = [r[0] for r in RIGHTS]
PRESETS = [  # (id, label, rights or None = full)
    ("full", "Full access (everything its user may do)", None),
    ("tags_images", "See tags and send images", ["tags.view", "tags.images"]),
    ("read", "Read only: see everything", ["tags.view", "aps.view", "activity.view", "settings.view"]),
]
_M = "[0-9a-fA-F:]+"
_RULES = [  # (methods, path regex, right); the first that matches decides
    ("GET", r"/api/(version|auth/status)", ""),  # anyone signed in
    ("POST", r"/api/auth/logout", ""),
    ("GET", r"/api/tags(/%s(/queue|/debug-bundle)?)?" % _M, "tags.view"),
    ("GET", r"/api/images/\d+\.png", "tags.view"),
    ("GET", r"/api/pairing", "tags.view"),
    ("POST", r"/api/tags/%s/(image|preview|segments|segments/preview|led|nfc|nfc/preview)" % _M, "tags.images"),
    ("POST", r"/api/uploads", "tags.images"),
    ("DELETE", r"/api/tags/%s/queue/[^/]+" % _M, "tags.images"),
    ("PATCH", r"/api/tags/%s" % _M, "tags.manage"),
    ("POST", r"/api/tags/%s/(settings|command|firmware)" % _M, "tags.manage"),
    ("POST", r"/api/tags/%s/code" % _M, "tags.pair"),
    ("POST", r"/api/pairing", "tags.pair"),
    ("GET", r"/api/setup", "tags.pair"),
    ("POST", r"/api/setup/.*", "tags.pair"),
    ("GET", r"/api/(aps(/.*)?|usb)", "aps.view"),
    ("POST|PUT|PATCH|DELETE", r"/api/(aps(/.*)?|usb/flash)", "aps.manage"),
    ("GET", r"/api/oepl1", "aps.view"),
    ("POST|PUT|PATCH|DELETE", r"/api/oepl1(/.*)?", "aps.manage"),
    ("GET", r"/api/activity", "activity.view"),
    ("GET", r"/api/(settings|firmware/tag)", "settings.view"),
    ("PUT|POST", r"/api/(settings|quiet)", "settings.manage"),
    ("POST|PUT|DELETE", r"/api/firmware(/.*)?", "settings.manage"),
    ("GET", r"/api/debug-bundle", "settings.manage"),
]
_RULES = [(set(m.split("|")), re.compile(p + "$"), r) for m, p, r in _RULES]
# the live event stream and /api/state carry everything the UI shows: what a limited key gets of it
STREAM_RIGHTS = {"tag": "tags.view", "tag_new": "tags.view", "tag_removed": "tags.view", "pairing": "tags.view",
                 "ap": "aps.view", "ap_removed": "aps.view", "oepl1": "aps.view", "oepl1_enabled": "aps.view",
                 "activity": "activity.view", "summary": "tags.view", "settings": "settings.view",
                 "oepl1_compat": "settings.view"}
SNAPSHOT_RIGHTS = {"tags": "tags.view", "pairing": "tags.view", "summary": "tags.view", "aps": "aps.view",
                   "oepl1": "aps.view", "oepl1_enabled": "aps.view", "events": "activity.view",
                   "quiet": "settings.view", "oepl1_compat": "settings.view"}


def right_for(method, path):
    """The right a route needs: "" (anyone signed in), a right id, or None (full access only)."""
    for ms, rx, r in _RULES:
        if method in ms and rx.match(path):
            return r
    return None


def allowed(rights, method, path):
    """May a key with these rights (None: full access) call this route? /api/events and /api/state are allowed to
    any key with a right: what they carry is cut to its rights (STREAM_RIGHTS, SNAPSHOT_RIGHTS)."""
    if rights is None:
        return True
    if method == "GET" and path in ("/api/events", "/api/state"):
        return bool(rights)
    need = right_for(method, path)
    return need == "" or (need is not None and need in rights)


def clean_rights(rights):
    """None (full access) or a sorted list of known right ids."""
    if rights is None:
        return None
    bad = [r for r in rights if r not in RIGHT_IDS]
    if bad:
        raise ValueError("unknown right(s): %s" % ", ".join(bad))
    return sorted(set(rights), key=RIGHT_IDS.index)


def hash_password(password, salt=None, params=None):
    salt = salt or os.urandom(16)
    p = params or SCRYPT
    h = hashlib.scrypt(password.encode(), salt=salt, n=p["n"], r=p["r"], p=p["p"], dklen=32, maxmem=64 * 1024 * 1024)
    return {"salt": salt.hex(), "hash": h.hex(), "n": p["n"], "r": p["r"], "p": p["p"]}


def check_password(password, rec):
    h = hash_password(password, bytes.fromhex(rec["salt"]), {"n": rec["n"], "r": rec["r"], "p": rec["p"]})
    return hmac.compare_digest(h["hash"], rec["hash"])


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def csrf_ok(method, headers, via):
    """May this request change state? via: 'bearer' or 'cookie'. headers: a case-insensitive mapping."""
    if via == "bearer" or method in ("GET", "HEAD", "OPTIONS"):
        return True
    if not headers.get(CSRF_HEADER):
        return False
    origin = headers.get("Origin")
    if origin and origin != "null":
        host = headers.get("Host", "")
        return urlparse(origin).netloc.lower() == host.lower()
    return origin != "null"


def validate_name(name):
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise ValueError("user names are 1-32 characters: letters, digits, _ . @ -")
    return name


def validate_password(pw):
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        raise ValueError("passwords need at least %d characters" % MIN_PASSWORD)
    if len(pw) > 256:
        raise ValueError("password too long")
    return pw


class Throttle:
    """Login attempts per client address: after 5 failures within 10 minutes, wait a minute."""

    def __init__(self, limit=5, window=600, lockout=60, clock=time.time):
        self.limit, self.window, self.lockout, self.clock = limit, window, lockout, clock
        self.fails = {}

    def blocked(self, who):
        f = self.fails.get(who)
        if not f:
            return 0
        now = self.clock()
        f[:] = [t for t in f if now - t < self.window]
        if len(f) >= self.limit:
            wait = self.lockout - (now - f[-1])
            return max(0, int(wait + 0.999))
        return 0

    def failed(self, who):
        self.fails.setdefault(who, []).append(self.clock())
        if len(self.fails) > 10000:  # don't grow without bound
            self.fails.clear()

    def ok(self, who):
        self.fails.pop(who, None)


class Auth:
    def __init__(self, datadir, clock=time.time):
        self.path = os.path.join(datadir, "users.json")
        self.clock = clock
        self.lock = threading.RLock()
        self._mtime = None
        self.data = {}
        self._load()
        self.throttle = Throttle(clock=clock)
        self._dummy = hash_password("not a password")

    # ---- storage
    def _load(self):
        d = read_json(self.path, {}) or {}
        d.setdefault("users", {})
        d.setdefault("keys", {})
        d.setdefault("sessions", {})
        self.data = d
        self._mtime = os.stat(self.path).st_mtime_ns if os.path.exists(self.path) else None

    def _fresh(self):
        m = os.stat(self.path).st_mtime_ns if os.path.exists(self.path) else None
        if m != self._mtime:
            self._load()

    def _save(self):
        write_json(self.path, self.data)
        self._mtime = os.stat(self.path).st_mtime_ns

    # ---- users
    def needs_setup(self):
        with self.lock:
            self._fresh()
            return not self.data["users"]

    def users(self):
        with self.lock:
            self._fresh()
            now = self.clock()
            out = []
            for name, u in sorted(self.data["users"].items()):
                out.append({"name": name, "created": u.get("created"), "created_by": u.get("created_by"),
                            "password_changed": u.get("password_changed"), "last_login": u.get("last_login"),
                            "sessions": sum(1 for s in self.data["sessions"].values()
                                            if s["user"] == name and s["expires"] > now),
                            "keys": sum(1 for k in self.data["keys"].values() if k["user"] == name)})
            return out

    def add_user(self, name, password, by=None, first_only=False):
        """first_only: only while there are no users (checked under the lock: two first-run setups can't both win)."""
        name = validate_name(name)
        validate_password(password)
        with self.lock:
            self._fresh()
            if first_only and self.data["users"]:
                raise PermissionError("there are users already: log in")
            if name.lower() in (n.lower() for n in self.data["users"]):
                raise ValueError("user %s already exists" % name)
            now = self.clock()
            self.data["users"][name] = dict(hash_password(password), created=now, created_by=by, password_changed=now)
            self._save()
        return name

    def remove_user(self, name):
        with self.lock:
            self._fresh()
            if name not in self.data["users"]:
                raise KeyError(name)
            if len(self.data["users"]) == 1:
                raise ValueError("the last user can't be removed")
            del self.data["users"][name]
            self.data["sessions"] = {h: s for h, s in self.data["sessions"].items() if s["user"] != name}
            self.data["keys"] = {i: k for i, k in self.data["keys"].items() if k["user"] != name}
            self._save()

    def set_password(self, name, new, old=None, keep_session=None):
        """Change a password (old is checked when given). Ends the user's other sessions."""
        validate_password(new)
        with self.lock:
            self._fresh()
            u = self.data["users"].get(name)
            if u is None:
                raise KeyError(name)
            if old is not None and not check_password(old, u):
                raise ValueError("the current password is wrong")
            u.update(hash_password(new))
            u["password_changed"] = self.clock()
            keep = _sha(keep_session) if keep_session else None
            self.data["sessions"] = {h: s for h, s in self.data["sessions"].items() if s["user"] != name or h == keep}
            self._save()

    def verify(self, name, password):
        with self.lock:
            self._fresh()
            u = self.data["users"].get(name)
        if u is None:
            check_password(password, self._dummy)  # same time as a real check
            return False
        return check_password(password, u)

    # ---- sessions
    def login(self, name, password):
        """-> session token, or None for a wrong name/password."""
        if not self.verify(name, password):
            return None
        return self.create_session(name)

    def create_session(self, name):
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self.lock:
            self._fresh()
            self._expire(now)
            self.data["sessions"][_sha(token)] = {"user": name, "created": now, "last": now,
                                                  "expires": min(now + SESSION_IDLE, now + SESSION_MAX)}
            if name in self.data["users"]:
                self.data["users"][name]["last_login"] = now
            self._save()
        return token

    def _expire(self, now):
        self.data["sessions"] = {h: s for h, s in self.data["sessions"].items() if s["expires"] > now}

    def session_user(self, token):
        if not token:
            return None
        now = self.clock()
        with self.lock:
            self._fresh()
            s = self.data["sessions"].get(_sha(token))
            if not s or s["expires"] <= now or s["user"] not in self.data["users"]:
                return None
            if now - s["last"] > TOUCH_EVERY:
                s["last"] = now
                s["expires"] = min(now + SESSION_IDLE, s["created"] + SESSION_MAX)
                self._save()
            return s["user"]

    def logout(self, token):
        with self.lock:
            self._fresh()
            if self.data["sessions"].pop(_sha(token or ""), None):
                self._save()

    # ---- API keys
    def create_key(self, user, label="", rights=None):
        rights = clean_rights(rights)
        with self.lock:
            self._fresh()
            if user not in self.data["users"]:
                raise KeyError(user)
            key = KEY_PREFIX + secrets.token_urlsafe(32)
            kid = secrets.token_hex(4)
            info = {"user": user, "label": (label or "").strip()[:60], "hash": _sha(key), "prefix": key[:10],
                    "created": self.clock(), "last_used": None, "rights": rights}
            self.data["keys"][kid] = info
            self._save()
        return key, dict(self._key_public(kid, info))

    @staticmethod
    def _key_public(kid, k):
        return {"id": kid, "user": k["user"], "label": k["label"], "prefix": k["prefix"], "created": k["created"],
                "last_used": k["last_used"], "rights": k.get("rights")}

    def keys(self):
        with self.lock:
            self._fresh()
            return sorted((self._key_public(i, k) for i, k in self.data["keys"].items()), key=lambda k: k["created"])

    def revoke_key(self, kid):
        with self.lock:
            self._fresh()
            if self.data["keys"].pop(kid, None) is None:
                raise KeyError(kid)
            self._save()

    def key_user(self, key):
        r = self.key_info(key)
        return r[0] if r else None

    def key_info(self, key):
        """(user, rights or None for full access) for a valid key, else None."""
        if not key or not key.startswith(KEY_PREFIX):
            return None
        h = _sha(key)
        now = self.clock()
        with self.lock:
            self._fresh()
            for kid, k in self.data["keys"].items():
                if hmac.compare_digest(k["hash"], h):
                    if k["user"] not in self.data["users"]:
                        return None
                    if not k["last_used"] or now - k["last_used"] > TOUCH_EVERY:
                        k["last_used"] = now
                        self._save()
                    return k["user"], k.get("rights")
        return None

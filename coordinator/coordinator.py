# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""OEPL2 coordinator engine, protocol v2: owns tag keys and state, drives any number of APs (the OEPL2_Protocol repository, spec/).
APs answer the tags themselves from what is pushed here; this side reacts to their events.

Related modules: cmdqueue (per-tag command queue), tagmodel (MAC rules, public tag view), pairing (the pairing
window), events (event bus for the web side's server-sent events), store (state files)."""
import collections
import hashlib
import logging
import os
import struct
import re
import threading
import time

import apfirmware
import aplink
import chanscan
import cmdqueue
import events as eventbus
import imaging
import ndef
import oepl1
import oepl1ap
import proto
import led
import m3setup
import refresh
import segments
import sidechan
import tagfirmware
import tagmodel
from pairing import PairingWindow
from store import read_json, write_json

log = logging.getLogger("coord")

DEFAULT_FW_SOURCES = ["https://github.com/OpenEPaperLink/OEPL2_AP_Firmware",
                      "https://github.com/OpenEPaperLink/Tag_FW_ZBS243",
                      "https://github.com/OpenEPaperLink/Tag_FW_88MZ100",
                      "https://github.com/OpenEPaperLink/Tag_FW_nRF52811"]
DEFAULT_INTERVAL = 30
MAX_INTERVAL = 1800  # the tags cap at 30 minutes too
INTERVAL_CHOICES = (10, 30, 60, 120, 300, 600, 900, 1800)  # the check-in choices in the UI (and the battery calculator)
QUIET_DEFAULT = {"enabled": True, "from": "23:00", "to": "07:00", "interval": 1800}
ACCEPT_TIMEOUT = 600
REDRAW_ICONS = {"no-signal": 1, "battery": 2}  # CMD_REDRAW (tag fw 0017): icons drawn over the stored image
WRONG_CODE_JOINS = 6  # tags without a reject counter: this many JOIN_REQs answered with the accept = wrong code
EVENTS_MAX = 1000
IGNORED_JOIN_KEEP = 3600   # remember tags that asked to join while pairing was closed (for a hint in the UI)
IGNORED_JOIN_RECENT = 600
MAC_CHANGE_GRACE = 5       # the old MAC checking in this long after the SET_MAC was sent = the change failed
DATA_KINDS = ("image", "firmware", "nfc")  # queue items whose data the tag fetches block by block
CHUNK = 1024
PUSH_AHEAD = 2             # chunks sent with M_IMG_INFO (AP fw 0303+): the rest the AP asks for (E_BLOCK_NEED)
KEY_FILL = 0.75            # an AP gets keys up to this share of its tag table at connect; the rest on demand
STATS_PERIOD = 60


# "unpair, then forget": with forget_after "sent" the record goes after this many check-in intervals (at least
# FORGET_WAIT_MIN s) even without the tag's confirmation
ROAM_WEAK_DBM = -85      # a tag checking in weaker than this via its AP ...
ROAM_BETTER_DB = 15      # ... while another AP heard it this much stronger ...
ROAM_RECENT_S = 900      # ... in the last 15 minutes is moved there (USE_AP)
ROAM_EVERY_S = 6 * 3600  # at most this often per tag
FORGET_WAIT_INTERVALS = 3
FORGET_WAIT_MIN = 120
FORGET_CONFIRM_MAX = 24 * 3600  # with "confirmed": forgotten anyway after a day without the tag's confirmation

class Coordinator:
    def __init__(self, datadir, channel=None, bus=None):
        self.datadir = datadir
        self.imgdir = os.path.join(datadir, "images")
        os.makedirs(self.imgdir, exist_ok=True)
        self.statefile = os.path.join(datadir, "state.json")
        self.apsfile = os.path.join(datadir, "aps.json")
        self.lock = threading.RLock()
        self._release_wait = {}  # AP mac -> {done: Event, status}: release_ap() waiting for E_RELEASED
        self.bus = bus or eventbus.EventBus()
        self.events = collections.deque(maxlen=EVENTS_MAX)
        self._evid = 0
        self.state = {"channel": 20, "next_image_id": 1, "tags": {}, "ap_sessions": {}, "net_id": os.urandom(8).hex()}
        self.state.update(read_json(self.statefile, {}))
        self.state.setdefault("ap_sessions", {})
        self.state.setdefault("ap_channels", {})
        self.state.setdefault("net_id", os.urandom(8).hex())
        for t in self.state["tags"].values():
            cmdqueue.migrate(t)
        if channel:
            self.state["channel"] = channel
        self.net_id = bytes.fromhex(self.state["net_id"])
        self.links = {}       # ap mac hex (display order) -> APLink
        self.ap_cfg = {}
        self._bad_aps = {}  # mac -> the target of an aps.json entry that couldn't be used (said once)
        self.accepts = {}     # tag mac -> {"kp", "kt", "until", "joins"}
        self.progress = {}    # tag mac -> {"image_id", "blocks", "done", "started", "seen", ...}
        self.pairing = PairingWindow()
        self._pairing_was_open = False
        self.ignored_joins = {}  # mac -> {"last", "count", "rssi", "ap"}: asked to join while pairing was closed
        self.last_transfer = None
        self.ap_keys = {}     # ap mac -> set of tag MACs whose key that AP holds (as far as we know)
        self.ap_stats = {}    # ap mac -> cumulative E_STATS counters, plus the last report
        self.ap_ota = {}      # ap mac -> {"state", "sent", "total", "file", "error", "message", "started"}
        self._imgcache = collections.OrderedDict()  # image id -> bytes (a few, for chunk requests)
        self._last_stats = 0
        self.fwlib = apfirmware.Library(datadir)
        self.tagfw = tagfirmware.Library(datadir)
        self.scans = {}             # ap mac -> the last channel measurement (chanscan.py)
        self._scan_on_ready = set()  # newly added APs: measure the channels at their first connection
        self.scan_round_s = 60       # between a new AP's measurement rounds
        self._started = time.time()
        self.oepl1 = oepl1.Bridge(self)
        self.setup = m3setup.SetupWizard(self)
        self.migrator = oepl1ap.Migrator(self)    # OEPL1 APs (S3+C6) moved to OEPL2 from their IP address
        self.side = sidechan.SideChannels(self)   # the screens of APs behind TCP (started by web.py)
        if not self.state.get("oepl1_enabled"):
            self.state["oepl1"] = {}  # hidden: nothing kept
        self.usb_busy = {}    # port -> {"state", "percent", "line", "error", "chip", "mac"}: flashing over USB
        self.usb_done = {}    # port -> the last flash's final state
        self.state.setdefault("fw_sources", list(DEFAULT_FW_SOURCES))  # new installs: the official releases
        self.state.setdefault("fw_domains", [])   # domains of tags' own firmware URLs (TLV 09) the user allowed
        self.state.setdefault("fw_auto_check", True)  # check the sources once a day (nothing installs by itself)
        self.state.setdefault("fw_blobs", {})  # sha256 -> image id: one id for identical firmware (shared cache)
        self.state.setdefault("oepl1_compat", True)  # OEPL1 compatibility (Settings): off hides every OEPL1 option
        self._save()
        self._stop = False
        self._load_aps()
        threading.Thread(target=self._housekeeping, daemon=True).start()

    # ---- persistence and activity
    def _save(self):
        write_json(self.statefile, self.state)

    def event(self, mac, text, kind="info", level="info", details=None):
        """An entry in the activity log (and the event stream). mac: full tag MAC or None."""
        with self.lock:
            self._evid += 1
            t = self.tag(mac) if mac else None
            e = {"id": self._evid, "t": time.time(), "mac": mac, "name": (t or {}).get("alias") or None,
                 "kind": kind, "level": level, "text": text}
            if details:
                e["details"] = details
            self.events.append(e)
        self.bus.publish("activity", e)
        if kind != "checkin":
            log.info("%s %s", mac or "-", text)

    def tag(self, mac):
        return self.state["tags"].get(mac)

    def ap_name(self, mac):
        c = self.ap_cfg.get(mac) or {}
        return c.get("alias") or c.get("name") or (mac[-4:] if mac else "?")

    # ---- APs
    def _pick_channel(self, mac):
        """Every AP gets its own channel (a tag then talks to one AP at a time). Prefer the network's channel (--channel,
        default 20), then the free channel farthest from the used ones; with more than 4 APs, reuse the least used."""
        used = [c for m, c in self.state["ap_channels"].items() if m != mac]
        free = [c for c in proto.CHANNELS if c not in used]
        if free:
            pref = self.state.get("channel") or 20
            if pref in free:
                return pref
            return max(free, key=lambda c: min([abs(c - u) for u in used] or [99]))
        return min(proto.CHANNELS, key=lambda c: used.count(c))

    def _ap_channel(self, mac):
        ch = self.state["ap_channels"].get(mac)
        if ch is None:
            ch = self.state["ap_channels"][mac] = self._pick_channel(mac)
            self._save()
        return ch

    def _read_aps(self):
        aps = read_json(self.apsfile, {})
        return aps if isinstance(aps, dict) else {}

    def _write_aps(self, aps):
        write_json(self.apsfile, aps)

    def _load_aps(self):
        aps = self._read_aps()
        for mac, cfg in aps.items():
            if not cfg.get("target"):
                continue
            if cfg["target"].startswith("serial:") and any(aplink.same_port(cfg["target"][7:], p) for p in self.usb_busy):
                continue  # being flashed over USB: its link stays down until that is done
            link = self.links.get(mac)
            if link and link.target != cfg["target"]:  # moved to another path: reconnect there
                self.links.pop(mac).stop()
                link = None
            self.ap_cfg[mac] = cfg
            if link:
                link.paused = bool(cfg.get("paused"))
                continue
            try:  # an entry that can't work (a bad path or key) is skipped, said once, and not tried every 5 s
                aplink.parse_target(cfg["target"])
                link = aplink.APLink(cfg["target"], bytes.fromhex(cfg["psk"]), self.net_id, self._session_alloc,
                                     self._on_ready, self._on_event, self._on_down, channel=self._ap_channel(mac),
                                     txpower=int(cfg.get("tx_power", aplink.TX_POWER_DEFAULT)))
            except (KeyError, ValueError, TypeError) as e:
                if self._bad_aps.get(mac) != cfg["target"]:
                    self._bad_aps[mac] = cfg["target"]
                    self.event(None, "AP %s: its entry in aps.json can't be used (%s: %s)" % (
                        mac, type(e).__name__, e), kind="ap", level="warn")
                continue
            self._bad_aps.pop(mac, None)
            link.paused = bool(cfg.get("paused"))
            self.links[mac] = link
            link.start()
            self.event(None, "AP %s (%s) on %s, channel %d%s" % (
                mac, self.ap_name(mac), aplink.describe_target(cfg["target"]).get("path", cfg["target"]),
                self._ap_channel(mac), "" if cfg.get("rf_enabled", True) else ", RF off"), kind="ap")

    def _session_alloc(self, ap_mac_ota):
        with self.lock:
            key = ap_mac_ota[::-1].hex()
            n = self.state["ap_sessions"].get(key, 0) + 1
            if n > 0xFFFF:
                raise RuntimeError("AP %s ran out of sessions: re-pair the tags (new keys)" % key)
            self.state["ap_sessions"][key] = n
            self._save()
            return n

    def _up_links(self):
        return [l for l in self.links.values() if l.up]

    def _send_all(self, msg_type, payload, links=None):
        for l in links if links is not None else self._up_links():
            l.send(msg_type, payload)

    def _push_cmd(self, t, links=None):
        cmd, seq, oneshot = cmdqueue.cmd_bytes(t)
        iv = self.effective_interval(t)
        t["pushed_interval"] = iv
        msg = proto.mac_bytes(t["mac"]) + struct.pack("<HHBB", seq, iv, oneshot, len(cmd)) + cmd
        self._send_all(aplink.M_CMD_SET, msg, links)

    def _image_meta(self, iid):
        """(size, type, flags) of an image id from any tag's queue, or None."""
        for t in self.state["tags"].values():
            for it in t.get("queue") or []:
                if it["kind"] in DATA_KINDS and it.get("image_id") == iid:
                    return it["size"], it["type"], it["flags"]
        return None

    def _image_data(self, iid):
        d = self._imgcache.get(iid)
        if d is None:
            with open(os.path.join(self.imgdir, "%d.bin" % iid), "rb") as f:
                d = f.read()
            self._imgcache[iid] = d
            while len(self._imgcache) > 8:
                self._imgcache.popitem(last=False)
        else:
            self._imgcache.move_to_end(iid)
        return d

    def _send_chunks(self, link, iid, first, count, meta=None):
        meta = meta or self._image_meta(iid)
        if not meta:
            return 0
        data = self._image_data(iid)
        n = 0
        for c in range(first, min(first + count, (len(data) + CHUNK - 1) // CHUNK)):
            off = c * CHUNK
            link.send(aplink.M_IMG_PUT, struct.pack("<IIBBI", iid, len(data), meta[1], meta[2], off) + data[off:off + CHUNK])
            n += 1
        return n

    def _offer_image(self, link, iid, meta):
        """Make an image available at an AP: fw 0303+ gets the descriptor and the first chunks (it fetches the rest
        as the tag asks); older APs get it whole."""
        if (link.fw or 0) >= aplink.AP_FW_ON_DEMAND:
            link.send(aplink.M_IMG_INFO, struct.pack("<IIBB", iid, meta[0], meta[1], meta[2]))
            self._send_chunks(link, iid, 0, PUSH_AHEAD, meta)
        else:
            self._send_chunks(link, iid, 0, 1 << 16, meta)

    def _push_image(self, t, links=None):
        h = cmdqueue.head(t)
        if not h or h["kind"] not in DATA_KINDS or h.get("seq") is None:
            return
        try:
            self._image_data(h["image_id"])
        except OSError as e:
            self.event(t["mac"], "image %d is missing on disk (%s): dropped from the queue" % (h["image_id"], e),
                       kind="queue", level="warn")
            cmdqueue.remove(t, h["id"])
            self._advance(t)
            return
        for l in links if links is not None else self._up_links():
            self._offer_image(l, h["image_id"], (h["size"], h["type"], h["flags"]))

    def _release_image(self, iid):
        """The APs may drop an image once no tag still has it queued (identical firmware shares one id)."""
        if self._image_meta(iid) is None:
            self._send_all(aplink.M_IMG_DEL, struct.pack("<I", iid))

    def _image_links(self, t):
        cur = self.links.get(t.get("ap"))
        return [cur] if cur and cur.up else None

    def _advance(self, t):
        """The queue head changed (or may have): activate it and tell the APs."""
        h = cmdqueue.head(t)
        newly = h is not None and h.get("seq") is None
        cmdqueue.activate(t)
        if newly and h["kind"] in DATA_KINDS:
            self.progress.pop(t["mac"], None)
            self._push_image(t, self._image_links(t))
        if t["state"] == "paired":
            self._push_cmd(t)

    def _push_tag(self, t, links=None, key=None, mac=None, ctr=None):
        for l in links if links is not None else self._up_links():
            ka = proto.ap_key(key or bytes.fromhex(t["key"]), l.mac)
            c = max(t.get("last_ctr", 0), 0) if ctr is None else ctr
            if l.send(aplink.M_TAG_SET, proto.mac_bytes(mac or t["mac"]) + ka + struct.pack("<I", c)):
                self.ap_keys.setdefault(l.mac[::-1].hex(), set()).add(mac or t["mac"])

    def _key_rank(self, t, ap):
        """Which tags an AP should hold keys for first: its own tags, then tags it has heard, then the recent."""
        own = t.get("ap") == ap
        heard = ap in (t.get("rssi_by_ap") or {})
        return (0 if own else 1 if heard else 2, -(t.get("last_seen") or 0))

    def _join_frame(self, t, link, kp, kt, key_id=proto.KEYID_PAIR):
        body = kt + self.net_id + bytes([self.state["channel"]]) + struct.pack("<H", t.get("interval", DEFAULT_INTERVAL)) + b"\x00"
        return proto.seal(kp, key_id, 0, link.mac, proto.mac_bytes(t["mac"]), proto.JOIN_ACCEPT, 1, body)

    def _send_rf(self, mac, link):
        on = (self.ap_cfg.get(mac) or {}).get("rf_enabled", True)
        link.send(aplink.M_RF_ENABLE, b"\x01" if on else b"\x00")

    def _send_join_open(self, links=None):  # AP fw 0302+: answer/forward JOIN_REQs of unknown tags only while open
        for l in links if links is not None else self._up_links():
            l.send(aplink.M_JOIN_OPEN, b"\x01" if self.pairing.is_open() else b"\x00")

    def _on_ready(self, link):
        with self.lock:
            mac = link.mac[::-1].hex()
            self._send_rf(mac, link)  # first: a disabled AP must not answer anything with what follows
            self._send_join_open([link])
            self.oepl1.on_ready(link)
            if mac in self._scan_on_ready and (link.fw or 0) >= aplink.AP_FW_SCAN:
                self._scan_on_ready.discard(mac)
                self.start_scan(mac, auto=True)  # a new AP has no tags yet: measure everything, then choose
            self.event(None, "AP %s (%s) connected (session %d)" % (mac, self.ap_name(mac),
                                                                    self.state["ap_sessions"].get(mac, 0)), kind="ap")
            self.ap_keys[mac] = set()
            paired = [t for t in self.state["tags"].values() if t["state"] == "paired" and t.get("key")]
            room = int(link.max_tags * KEY_FILL) if link.max_tags else len(paired)
            paired.sort(key=lambda t: self._key_rank(t, mac))
            for i, t in enumerate(paired):
                if i >= room and not t.get("queue") and t.get("ap") != mac:
                    continue  # this AP's table is limited: the key comes on demand when the tag shows up here
                self._push_tag(t, [link])
                mc = t.get("mac_change")
                if mc:
                    self._push_tag(t, [link], mac=mc["to"], ctr=0)
                if t.get("ap") == mac:
                    self._push_image(t, [link])
                self._push_cmd(t, [link])
            if len(paired) > room:
                self.event(None, "AP %s holds %d tags: %d keys pushed now, the rest on demand" % (
                    self.ap_name(mac), link.max_tags, room), kind="ap")
            if link.on_trial:
                self.event(None, "AP %s runs new firmware on trial: this session confirms it" % self.ap_name(mac), kind="ap")
            st = self.ap_ota.get(mac)
            if st and st["state"] == "done" and st.get("done_fw") and st["done_fw"] != "%04x" % (link.fw or 0):
                st.update(state="rolled back", error="the AP went back to %04x: the new firmware %s did not confirm "
                          "itself (no coordinator session in time)" % (link.fw or 0, st["done_fw"]))
                self.event(None, "AP %s ROLLED BACK to firmware %04x (%s did not reach the coordinator in time)" % (
                    self.ap_name(mac), link.fw or 0, st["done_fw"]), kind="ap", level="warn")
            for am, a in list(self.accepts.items()):  # codes entered: this AP answers their JOIN_REQs too
                t = self.state["tags"].get(am)
                if t:
                    self._push_tag(t, [link], key=a["kt"])
                    link.send(aplink.M_JOIN_SET, proto.mac_bytes(t["mac"]) + b"\x01" + self._join_frame(t, link, a["kp"], a["kt"]))

    def _on_down(self, link):
        mac = link.mac[::-1].hex() if link.mac else None
        self.event(None, "AP %s disconnected: %s" % (mac or link.target, link.last_error), kind="ap", level="warn")

    # ---- AP events
    def _on_event(self, link, et, p):
        with self.lock:
            try:
                self._handle_event(link, et, p)
            except Exception:  # noqa: BLE001
                log.exception("event %02x", et)

    def _seen(self, t, link, rssi, lqi):
        ap = link.mac[::-1].hex()
        t["last_seen"], t["rssi"], t["lqi"] = time.time(), rssi, lqi
        t.setdefault("rssi_by_ap", {})[ap] = rssi
        t.setdefault("heard_at", {})[ap] = time.time()
        if t.get("ap") == ap:
            self._roam_check(t, ap, rssi)

    def _roam_check(self, t, own, own_rssi):
        """A tag that stayed on a much weaker AP (after an outage, its daily scan is far off): move it with USE_AP,
        which costs the tag no channel scan. Another AP must have heard it ROAM_BETTER_DB stronger lately; at most once
        per ROAM_EVERY_S per tag (or again after the tag booted: its scan at boot can miss a busy AP), and only with
        nothing queued for it."""
        now = time.time()
        recent = now - t.get("roam_at", 0) < ROAM_EVERY_S and (t.get("last_boot") or 0) <= t.get("roam_at", 0)
        if t["state"] != "paired" or own_rssi > ROAM_WEAK_DBM or t.get("queue") or recent:
            return
        best = None
        for ap, r in (t.get("rssi_by_ap") or {}).items():
            link = self.links.get(ap)
            if ap == own or not link or not link.up or r < own_rssi + ROAM_BETTER_DB:
                continue
            if now - (t.get("heard_at") or {}).get(ap, 0) > ROAM_RECENT_S or not (self.ap_cfg.get(ap) or {}).get("rf_enabled", True):
                continue
            if best is None or r > best[1]:
                best = (ap, r)
        if not best:
            return
        ap, r = best
        link = self.links[ap]
        ch = self._ap_channel(ap)
        t["roam_at"] = now
        item = {"kind": "command", "name": "use_ap", "label": "move to AP %s (heard %d dB stronger)" % (self.ap_name(ap), r - own_rssi),
                "args": {"ap": ap}, "bytes": (bytes([proto.CMD_USE_AP]) + link.mac + bytes([ch])).hex()}
        item = self._enqueue(t, item)
        self.event(t["mac"], "on AP %s at %d dBm while AP %s hears it at %d dBm: moving it (USE_AP, no scan)" % (
            self.ap_name(own), own_rssi, self.ap_name(ap), r), kind="tag")

    def _mac_change_source(self, new):
        for m, t in self.state["tags"].items():
            if (t.get("mac_change") or {}).get("to") == new:
                return m
        return None

    def _move_mac(self, old, new):
        """The tag now uses the MAC it was given: move its record, drop the old MAC at the APs."""
        t = tagmodel.move_record(self.state["tags"], old, new)
        t["last_ctr"] = -1  # the new MAC was registered with a fresh counter
        for d in (self.progress, self.accepts):
            if old in d:
                d[new] = d.pop(old)
        self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(old))
        self.event(new, "MAC changed: %s -> %s (record moved)" % (old, new), kind="tag")
        self.bus.publish("tag_removed", {"mac": old, "moved_to": new})
        self._save()
        return t

    def _handle_event(self, link, et, p):
        ap = link.mac[::-1].hex()
        if et == aplink.E_LOG:
            self.event(None, "AP %s: %s" % (self.ap_name(ap), p.decode(errors="replace")), kind="ap")
            return
        if et in (oepl1.E_OEPL1, oepl1.E_OEPL1_NEED, oepl1.E_OEPL1_XFER):  # the OEPL1 bridge (oepl1.py)
            self.oepl1.on_event(link, et, p)
            return
        if et == aplink.E_BLOCK_NEED:  # AP fw 0303+: chunks of an image it is serving
            iid, first, count = struct.unpack("<IHB", p[:7])
            try:
                if not self._send_chunks(link, iid, first, count):
                    self.event(None, "AP %s asked for chunks of image %d, which no tag has queued" % (
                        self.ap_name(ap), iid), kind="ap", level="warn")
            except OSError as e:
                self.event(None, "image %d: %s" % (iid, e), kind="image", level="warn")
            return
        if et == aplink.E_TAG_EVICTED:
            m = proto.mac_str(p[:8])
            self.ap_keys.get(ap, set()).discard(m)
            self.event(m, "AP %s dropped this tag's key (its table is full); it gets it back on demand" %
                       self.ap_name(ap), kind="ap")
            return
        if et == aplink.E_STATS:
            self._ap_stats(ap, aplink.parse_stats(p))
            return
        if et == aplink.E_TXPOWER:
            if p:
                link.tx_applied = struct.unpack("b", p[:1])[0]
            return
        if et == aplink.E_RELEASED:  # release_ap() waits for it
            w = self._release_wait.get(ap)
            if w:
                w["status"] = p[0] if p else 1
                w["done"].set()
            return
        if et == aplink.E_SCAN:
            self._scan_result(ap, p)
            return
        mac = proto.mac_str(p[:8])
        t = self.tag(mac)
        if t is None and et in (aplink.E_CHECKIN, aplink.E_ASSOC, aplink.E_JOIN):
            old = self._mac_change_source(mac)
            if old:
                t = self._move_mac(old, mac)
        rssi, lqi = struct.unpack("bB", p[8:10]) if len(p) >= 10 and et != aplink.E_AUTHFAIL else (None, None)
        if et == aplink.E_JOIN:
            self._on_join(t, mac, link, rssi, lqi, proto.parse_join_req(p[10:]) if len(p) >= 20 else {})
            return
        if t is None:
            return
        if et == aplink.E_CHECKIN:
            ctr, rssi, lqi, sent_seq = struct.unpack("<IbBH", p[8:16])
            # a check-in carries only what is new: the rest is filled in from what this tag reported before
            ci = proto.parse_checkin(p[16:], t)
            if ci.get("probe"):
                log.info("checkin %s probe %s", mac, ci["probe"])
            if ctr <= t.get("last_ctr", -1):
                return  # already handled (e.g. reported twice)
            t["last_ctr"] = ctr
            self._seen(t, link, rssi, lqi)
            if t.get("ap") != ap and t.get("ap"):
                self.event(mac, "now on AP %s (was %s)" % (self.ap_name(ap), self.ap_name(t["ap"])), kind="tag")
            t["ap"] = ap
            self._checkin(t, ci, sent_seq, link, ctr, rssi, lqi)
        elif et == aplink.E_BLOCK:
            image_id, block, sent, retries, noack = struct.unpack("<IHBBB", p[8:17])
            pr = self.progress.get(mac)
            if pr and pr["image_id"] == image_id:
                pr["done"] = max(pr["done"], block)
                pr["retries"] = pr.get("retries", 0) + retries
                pr["requests"] = pr.get("requests", 0) + 1
                pr["sent"] = pr.get("sent", 0) + sent
                pr["noack"] = pr.get("noack", 0) + noack
                seen = pr.setdefault("seen", [])
                if block not in seen:
                    seen.append(block)
                if not pr.get("complete") and len(seen) >= pr["blocks"] and block == pr["blocks"] - 1:
                    pr["complete"] = True
                    h = cmdqueue.head(t)
                    kind = h["kind"] if h else "image"
                    t["refreshing"] = {"image_id": image_id, "since": time.time(), "kind": kind}
                    self.event(mac, "%s %d transferred (%.1f s, %d requests): %s" % (
                        {"firmware": "firmware", "nfc": "NFC content"}.get(kind, "image"), image_id,
                        time.time() - pr["started"], pr["requests"],
                        {"firmware": "applying", "nfc": "writing it to the NFC chip"}.get(kind, "refreshing the display")),
                        kind="image")
                    if kind == "nfc":
                        t.pop("refreshing", None)
        elif et == aplink.E_IMG_MISSING:
            iid = struct.unpack("<I", p[8:12])[0] if len(p) >= 12 else None
            meta = self._image_meta(iid) if iid else None
            if meta:
                self.event(mac, "AP %s lacks image %d, offering it" % (self.ap_name(ap), iid), kind="image")
                self._offer_image(link, iid, meta)
            else:
                self._push_image(t, [link])
        elif et == aplink.E_DISCOVER:
            answered = p[10]
            self._seen(t, link, rssi, lqi)
            if not answered and t["state"] == "paired" and t.get("key"):
                # answered = 0 when the AP has no key for the tag OR when its AP_HERE could not be sent (CCA busy,
                # radio refused): the event does not tell which. Keys we pushed this session are most likely there
                if mac in self.ap_keys.get(ap, set()):
                    self.event(mac, "AP %s did not answer this tag's DISCOVER although it should hold its key (its "
                               "answer could not be sent?): sending the key again" % self.ap_name(ap), kind="ap")
                else:
                    self.event(mac, "AP %s did not know this tag: giving it the key" % self.ap_name(ap), kind="ap")
                self._push_tag(t, [link])
                self._push_cmd(t, [link])
        elif et == aplink.E_HEARD:
            t.setdefault("rssi_by_ap", {})[ap] = rssi  # bleed-over from another channel: informational only
            t.setdefault("heard_at", {})[ap] = time.time()  # (weaker than on its own channel: _roam_check is conservative)
        elif et == aplink.E_ASSOC:
            n = struct.unpack("<H", p[8:10])[0]
            info = proto.parse_ident(p[10:10 + n])
            old_bt = ((t.get("info") or {}).get("battery_types") or {}).get("current")
            t["info"] = info
            if "fw" in info:
                t["fw"] = info["fw"]
            if t.get("ap") and t["ap"] != ap:
                self.event(mac, "now on AP %s (was %s)" % (self.ap_name(ap), self.ap_name(t["ap"])), kind="tag")
            t["ap"] = ap
            self.event(mac, "identified: %s, %sx%s, %s, fw %04x" % (
                info.get("build", "?"), info.get("width", "?"), info.get("height", "?"),
                "/".join(info.get("formats", [])), info.get("fw", 0)), kind="tag", details={"identify": info})
            if t.get("setup"):
                self.setup.on_identify(t)  # the manual flow: the test picture, now that the tag's size is known
            self._name_on_identify(t, info)
            self._battery_on_identify(t, old_bt)
            lp = t.get("label_pending")  # given while pairing: written once the tag says it can keep it
            if lp and t["state"] == "paired":
                t.pop("label_pending", None)
                if proto.supports(t, "label") and not info.get("model"):
                    try:
                        self.set_label(mac, lp["model"], lp.get("type_name", ""))
                    except ValueError as e:
                        self.event(mac, "label info from pairing not written: %s" % e, kind="tag", level="warn")
                elif not info.get("model"):
                    self.event(mac, "label info from pairing not written: this tag can't keep it", kind="tag", level="warn")
            self._save()
        elif et == aplink.E_AUTHFAIL:
            mtype, ctr, reason = struct.unpack("<BIB", p[8:14])
            if reason == 1 and t["state"] == "paired" and t.get("key"):
                # key on demand: the AP did not answer; with the key there now, the tag's retry gets through
                self.event(mac, "AP %s asked for this tag's key (frame type %02x): sent" % (self.ap_name(ap), mtype),
                           kind="ap", details={"type": mtype, "ctr": "%08x" % ctr, "reason": reason})
                self._push_tag(t, [link])
                self._push_cmd(t, [link])
                h = cmdqueue.head(t)
                if h and h["kind"] in DATA_KINDS and h.get("seq") is not None:
                    self._push_image(t, [link])
                return
            self.event(mac, "AP %s refused a frame (type %02x, %s)" % (
                self.ap_name(ap), mtype, {1: "no key", 2: "old counter", 3: "bad MIC"}.get(reason, reason)),
                kind="ap", level="warn", details={"type": mtype, "ctr": "%08x" % ctr, "reason": reason})

    def _on_join(self, t, mac, link, rssi, lqi, info):
        ap = link.mac[::-1].hex()
        if (info.get("flags") or 0) & proto.JOIN_FLAG_SETUP:  # setup mode (m3setup.py): never a normal new tag
            if t is None or t.get("setup"):
                self.setup.on_join(t, mac, link, rssi, lqi, info)
            return
        if t is None and self.oepl1.expecting(mac):  # an OEPL1 tag we migrated, now on OEPL2: list it
            old = self.oepl1.joined(mac)
            t = self.state["tags"][mac] = {"mac": mac, "alias": "", "state": "pending", "key": None,
                                           "first_seen": time.time(), "interval": DEFAULT_INTERVAL, "image_id": 0,
                                           "queue": [], "cmd_seq": 0,
                                           "note": "Migrated from OEPL1 (%s): enter the code it shows to pair it." %
                                                   (old.get("hw_name") or "?")}
            self.event(mac, "new tag wants to join: migrated from OEPL1", kind="join", details={"join": info, "ap": ap})
            self.bus.publish("tag_new", {"mac": mac})
        elif t is None:
            if not self.pairing.is_open():
                # pairing is closed: new tags are not listed (the AP still answers JOIN_WAIT; see docs/WEB.md)
                ij = self.ignored_joins.setdefault(mac, {"count": 0, "first": time.time()})
                ij.update(last=time.time(), rssi=rssi, ap=ap, hw=info.get("hw"))
                ij["count"] += 1
                return
            t = self.state["tags"][mac] = {"mac": mac, "alias": "", "state": "pending", "key": None,
                                           "first_seen": time.time(), "interval": DEFAULT_INTERVAL, "image_id": 0,
                                           "queue": [], "cmd_seq": 0}
            self._join_info(t, info)
            self.ignored_joins.pop(mac, None)
            jt = dict(t, hw=info.get("hw"))
            self.event(mac, "new tag wants to join (hw %02x: %s, %s)" % (info.get("hw", 0xFF), tagmodel.board_name(jt),
                                                                       tagmodel.type_name(jt)),
                       kind="join", details={"join": info, "ap": ap, "rssi": rssi})
            self.bus.publish("tag_new", {"mac": mac})
        elif t["state"] == "paired":
            t["state"], t["key"] = "pending", None
            self.event(mac, "known tag asks to join again: it lost its key", kind="join", level="warn")
        self._join_info(t, info)
        note = self.setup.note_for(mac)  # it just left setup mode (m3setup.py): new, or listed from before
        if note and t["state"] == "pending":
            t["note"] = note
        t.update({k: info[k] for k in ("hw", "fw") if k in info})
        self._seen(t, link, rssi, lqi)
        a = self.accepts.get(mac)
        if a is None:
            if info.get("rejects") is not None:
                t["join_rejects"] = info["rejects"]  # baseline for the next code entry
        elif t["state"] == "accepting":
            a["joins"] += 1
            rej = info.get("rejects")
            base = t.get("join_rejects")
            if rej is not None and base is None:
                t["join_rejects"] = rej  # this JOIN_REQ predates the accept it is about to get
            elif rej is not None and rej != base:
                t["join_rejects"] = rej  # the new baseline: else the next code entered fails on this same count
                self._wrong_code(t, "the tag could not verify the code")
            elif rej is None and a["joins"] >= WRONG_CODE_JOINS:
                # older tag fw: it keeps asking although every AP has been answering with the accept
                self._wrong_code(t, "the tag keeps asking to join after %d accepts" % a["joins"])

    @staticmethod
    def _join_info(t, info):
        """Size, colours and model code from the JOIN_REQ: names the tag type before it identifies (tagmodel)."""
        if info.get("width") or info.get("colors") or info.get("model"):
            t["join_info"] = {k: info.get(k) for k in ("width", "height", "colors", "model")}

    def _checkin_details(self, t, ci, sent_seq, link, ctr, rssi, lqi):
        ap = link.mac[::-1].hex()
        d = {"ap": ap, "ap_name": self.ap_name(ap), "counter": "%08x" % ctr,
             "battery_mv": ci["battery_mv"], "temp": ci["temp"], "rssi_up": rssi, "lqi_up": lqi,
             "rssi_down": ci["tag_rssi"], "lqi_down": ci["tag_lqi"],
             "image_id": ci["image_id"], "fw": "%04x" % ci["fw"], "flags": "%02x" % ci["flags"],
             "flag_names": proto.flag_names(ci["flags"]), "ack_seq": ci["ack_seq"], "cmd_seq_sent": sent_seq,
             "carried": ci["carried"]}  # the fields this check-in actually had (the rest: from before)
        if ci.get("loaded_mv") is not None:
            d["loaded_mv"] = ci["loaded_mv"]
            d["power_state"] = proto.POWER_STATES.get(ci["power_state"], "state %d" % ci["power_state"])
        for k in ("interval", "caps", "wake_reason", "wake_button", "reset_reason", "render_done", "probe"):
            if k == "reset_reason" and not ci["flags"] & proto.CI_BOOT:
                continue  # only meaningful on a boot check-in
            if ci.get(k) is not None:
                d[k] = ci[k]
        if ci.get("caps") is not None:
            d["cap_names"] = proto.cap_names(ci["caps"])
        if ci["epd_fault"]:
            d["epd_fault"] = ci["epd_fault"]
        return d

    def _led_acked(self, t, h):
        """The tag has this pattern now: its time runs from here (the tag starts it when the command arrives)."""
        p = t.get("led")
        if not p or p.get("item") != h["id"]:
            return  # an older pattern, replaced by a newer one still queued
        now = time.time()
        p["pending"] = False
        p["started"] = now
        secs = h["args"]["seconds"]
        p["until"] = now + secs if secs is not None and p["flashes"] else None

    def _led_state(self, t, code, now):
        """CHECKIN TLV 0A: the pattern's state. Off, ended by a press or stopped by the tag: no longer re-sent.
        While a new pattern is still on its way (not acknowledged), a state belongs to the one before: ignored for it."""
        old = (t.get("led_state") or {}).get("code")
        t["led_state"] = {"code": code, "text": led.STATES.get(code, "state %d" % code), "at": now}
        p = t.get("led")
        if p and not p.get("pending"):
            p["active"] = code == 1 and bool(p["flashes"])
        if code != old:
            self.event(t["mac"], "LED: %s" % t["led_state"]["text"], kind="tag",
                       level="warn" if code == 3 else "info")

    def _led_after_boot(self, t, now):
        """The tag keeps a pattern in RAM only: after a reboot, send it again if it should still run."""
        if (t.get("info") or {}).get("led"):  # a boot means off; the tag sends no TLV 0A for it
            t["led_state"] = {"code": 0, "text": "off (the tag rebooted)", "at": now}
        p = t.get("led")
        if not p or not p.get("active") or p.get("pending") or not (t.get("info") or {}).get("led"):
            return  # nothing running; or the pattern is still queued and goes out anyway
        left = None if p["until"] is None else p["until"] - now
        if left is not None and left < 10:
            p["active"] = False
            return
        if any(it["name"] == "led" for it in t.get("queue") or []):
            return
        item = {"kind": "command", "name": "led", "label": led.label(p["flashes"], left) + " (again, after a reboot)",
                "args": {"flashes": p["flashes"], "seconds": left, "until_press": p["until_press"]},
                "bytes": led.encode(p["flashes"], left, p["until_press"]).hex()}
        item = self._enqueue(t, item)
        p["pending"], p["item"] = True, item["id"]
        self.event(t["mac"], "LED pattern sent again after the reboot", kind="queue")

    @staticmethod
    def _segments_view(t, q):
        """Layout, the content on screen and the newest queued content, each with its digit patterns and icon bits
        (for the web UI's picture of the display)."""
        lay = t["info"]["segments"]
        def shown(c):
            if not c:
                return None
            try:
                _, digits, mask = segments.normalise(lay, c)
            except ValueError:
                return dict(c, digits=None, mask=None)
            return dict(c, digits=digits, mask=mask)
        pend = [it.get("args") for it in q if it["name"] == "segments"]
        return {"layout": lay, "content": shown(t.get("segments")), "pending": shown(pend[-1] if pend else None)}

    def _segments_after_boot(self, t):
        """A segmented tag keeps its content in RAM only (no flash): after a reboot the panel still shows it, but the
        tag no longer knows it. Send it again, unless newer content is queued anyway."""
        c = t.get("segments")
        lay = (t.get("info") or {}).get("segments")
        if not c or not lay or t["state"] != "paired":
            return
        if any(it["name"] == "segments" for it in t.get("queue") or []):
            return
        try:
            keep, digits, mask = segments.normalise(lay, c)
        except ValueError as e:  # the tag describes itself differently now
            self.event(t["mac"], "segments not sent again after the reboot: %s" % e, kind="queue", level="warn")
            return
        cid = self._new_image_id()
        self._enqueue(t, {"kind": "command", "name": "segments", "label": segments.label(keep) + " (again, after a reboot)",
                          "args": keep, "content_id": cid, "bytes": segments.encode(cid, digits, mask).hex()})
        self.event(t["mac"], "segments sent again after the reboot", kind="queue")

    def _refresh_done(self, t, rd, now):
        """CHECKIN TLV 09: the refresh that really ran."""
        t["refresh_last"] = dict(rd, at=now)
        if rd["since_clear"] == 0:
            t["last_clear_at"] = now
        self.event(t["mac"], "refresh: mode %d, %.1f s, %d since the last clearing refresh" % (
            rd["mode"], rd["time_s"], rd["since_clear"]), kind="tag")

    def _clean_due(self, now):
        """Per-tag schedule: a clearing REDRAW when the last clearing refresh is older than clean_every_h."""
        for t in self.state["tags"].values():
            h = t.get("clean_every_h")
            last = t.get("refresh_last")
            if not h or t["state"] != "paired" or not last or last["since_clear"] == 0:
                continue
            if now - t.get("last_clear_at", t.get("paired_at") or now) < h * 3600:
                continue
            if any(it["name"] == "clean" for it in t.get("queue") or []):
                continue
            try:
                self.command(t["mac"], "clean")
            except ValueError:
                continue
            t["last_clear_at"] = now  # asked: the next try is a full period away even if this one is lost

    def set_refresh(self, mac, choice=None, clear_after=None, clean_every_h=None):
        """Per-tag refresh settings: the default choice, a lower burn-in limit (0 = the tag's own), a cleaning period."""
        with self.lock:
            t = self._paired(mac)
            rf = (t.get("info") or {}).get("refresh")
            if choice is not None:
                if not isinstance(choice, str) or not (choice in refresh.CHOICES or re.fullmatch(r"mode:\d+", choice)):
                    raise ValueError("refresh: %s or mode:<id>" % ", ".join(refresh.CHOICES))
                if choice not in refresh.CHOICES and rf:
                    refresh.choose(rf, choice, 0)  # validates mode:<id> against the tag's modes
                t["refresh"] = choice
            if clear_after is not None:
                n = int(clear_after)
                if not 0 <= n <= 255:
                    raise ValueError("clear_after is 0 (the tag's own limit) .. 255")
                t["clear_after"] = n
            if clean_every_h is not None:
                n = float(clean_every_h)
                if n < 0:
                    raise ValueError("clean_every_h must be 0 (off) or more")
                t["clean_every_h"] = n
            self._save()

    def set_battery(self, mac, btype=None, capacity=None, set_capacity=False):
        """The battery type (queued as BATTERY: the tag keeps it and reports it in identify TLV 19, spec/06), and the
        capacity for the battery-life estimate (the coordinator's only; 0 or None: the tag's own figure, if any)."""
        with self.lock:
            t = self._paired(mac)
            if btype is not None:
                bt = (t.get("info") or {}).get("battery_types")
                if not bt:
                    raise ValueError("this tag does not take a battery type (no identify TLV 19: older firmware)")
                btype = int(btype)
                names = {e["type"]: e["name"] for e in bt["types"]}
                if btype not in names:
                    raise ValueError("this tag takes battery types %s" % ", ".join(
                        "%d (%s)" % (k, v) for k, v in sorted(names.items())))
                t["queue"] = [i for i in t.get("queue") or [] if not (i.get("name") == "battery" and i.get("seq") is None)]
                if btype != bt["current"] or any(i.get("name") == "battery" for i in t.get("queue") or []):
                    self._enqueue(t, {"kind": "command", "name": "battery", "args": {"type": btype},
                                      "label": "battery type: %s" % names[btype],
                                      "bytes": bytes([proto.CMD_BATTERY, btype]).hex()})
            if set_capacity:
                n = int(capacity or 0)
                if not 0 <= n <= 100000:
                    raise ValueError("battery_capacity_mah: 0 (the tag's own figure) .. 100000")
                if n:
                    t["battery_capacity_mah"] = n
                else:
                    t.pop("battery_capacity_mah", None)
            self._save()

    def _picture_shown(self, t, size):
        """For the battery-life estimate: when a picture (or a segmented tag's content) went on screen, and its
        bytes on air; the last led.PICTURE_DAYS days."""
        now = time.time()
        pics = [p for p in t.get("pictures") or [] if now - p[0] < led.PICTURE_DAYS * 86400][-499:]
        t["pictures"] = pics + [[round(now), size]]

    def _battery_type_view(self, t):
        bt = (t.get("info") or {}).get("battery_types")
        if not bt:
            return None
        q = [i for i in t.get("queue") or [] if i.get("name") == "battery"]
        cur = next((e for e in bt["types"] if e["type"] == bt["current"]), None)
        return {"current": bt["current"], "name": cur["name"] if cur else "type %d" % bt["current"],
                "types": [dict(e, text=proto.BATTERY_TYPE_TEXT.get(e["type"], "")) for e in bt["types"]],
                "pending": q[-1]["args"]["type"] if q else None,
                "capacity_mah": t.get("battery_capacity_mah"), "tag_capacity_mah": cur["capacity_mah"] if cur else None}

    def _battery_capacity(self, t):
        """mAh for the estimate: the user's figure, else the tag's for its battery type, else None."""
        if t.get("battery_capacity_mah"):
            return t["battery_capacity_mah"]
        bt = (t.get("info") or {}).get("battery_types")
        cur = bt and next((e for e in bt["types"] if e["type"] == bt["current"]), None)
        return cur["capacity_mah"] if cur else None

    def _battery_on_identify(self, t, old):
        """The tag's battery type is the setting (it keeps it across pairing, spec/06): say when it changed."""
        bt = (t.get("info") or {}).get("battery_types")
        if bt and old is not None and bt["current"] != old:
            name = next((e["name"] for e in bt["types"] if e["type"] == bt["current"]), "type %d" % bt["current"])
            self.event(t["mac"], "battery type now %s" % name, kind="tag")
        elif bt and old is None and bt["current"]:
            name = next((e["name"] for e in bt["types"] if e["type"] == bt["current"]), "type %d" % bt["current"])
            self.event(t["mac"], "battery type %s (the tag's own setting)" % name, kind="tag")

    def _power(self, t, loaded_mv, state):
        """CHECKIN TLV 08: the supply with the radio on, and what the tag makes of it."""
        old = t.get("power_state")
        t["battery_loaded_mv"], t["power_state"] = loaded_mv, state
        if state == old:
            return
        text = proto.POWER_STATES.get(state, "power state %d" % state)
        if state == proto.POWER_EMPTY:
            self.event(t["mac"], "BATTERY EMPTY (%d mV with the radio on): the tag switched itself off; it measures "
                                 "once a day and comes back by itself on a fresh battery" % loaded_mv,
                       kind="tag", level="error")
        elif state == proto.POWER_NO_OTA:
            self.event(t["mac"], "battery %s (%d mV with the radio on)" % (text, loaded_mv), kind="tag", level="warn")
        elif old is not None:
            self.event(t["mac"], "battery back to normal (%d mV with the radio on)" % loaded_mv, kind="tag")

    def _checkin(self, t, ci, sent_seq, link, ctr, rssi, lqi):
        mac = t["mac"]
        now = time.time()
        if self.oepl1._match(mac):  # back on OEPL2 with its old key (OEPL1 had been put on it), or a migration
            self.oepl1.joined(mac, paired=True)
        det = self._checkin_details(t, ci, sent_seq, link, ctr, rssi, lqi)
        caps = ci["caps"] if ci.get("caps") is not None else t.get("caps")  # sent after boot (or a change) only
        batt = tagmodel.battery_view(dict(t, battery_mv=ci["battery_mv"], caps=caps,
                                          battery_low=bool(ci["flags"] & proto.CI_LOW_BATT)))
        bits = ["battery " + batt["text"], "%s/%s dBm" % (rssi, ci["tag_rssi"]), "image %d" % ci["image_id"]]
        if ci["flags"] & proto.CI_BOOT:
            bits.insert(0, "BOOT" + (" (%s)" % ci["reset_reason"] if ci.get("reset_reason") else ""))
        if ci.get("wake_reason") and ci["wake_reason"] != "timer":
            bits.append("woken by " + ci["wake_reason"])
        self.event(mac, "check-in via %s: %s" % (self.ap_name(link.mac[::-1].hex()), ", ".join(bits)),
                   kind="checkin", details=det)
        if t["state"] != "paired":
            a = self.accepts.pop(mac, None)
            if a:
                t["key"] = a["kt"].hex()
            if not t.get("key"):
                return
            t["state"] = "paired"
            t.pop("note", None)
            t["paired_at"] = now
            self._send_all(aplink.M_JOIN_SET, proto.mac_bytes(mac) + b"\x02")  # no more join answers for it
            self.event(mac, "PAIRED via AP %s" % self.ap_name(link.mac[::-1].hex()), kind="pair")
            self._push_tag(t)
            self._name_on_identify(t, t.get("info") or {})  # (its identify usually comes just before this check-in)
        if t.get("fw") and ci["fw"] != t["fw"]:
            self.event(mac, "firmware changed: %04x -> %04x" % (t["fw"], ci["fw"]), kind="tag")
        t.update({k: ci[k] for k in ("battery_mv", "temp", "tag_rssi", "tag_lqi", "fw")})
        t["last_ack_seq"] = ci["ack_seq"]
        t["battery_low"] = bool(ci["flags"] & proto.CI_LOW_BATT)
        if ci.get("measured"):
            t["battery_at"] = now
        if ci.get("loaded_mv") is not None:
            self._power(t, ci["loaded_mv"], ci["power_state"])
        if ci.get("refresh"):
            self._refresh_done(t, ci["refresh"], now)
        if ci.get("led_state") is not None:
            self._led_state(t, ci["led_state"], now)
        if ci["flags"] & proto.CI_BOOT:
            self._led_after_boot(t, now)
            self._segments_after_boot(t)
        t["last_checkin"] = det
        if ci.get("caps") is not None:
            t["caps"] = ci["caps"]
        elif ci["flags"] & proto.CI_BOOT:
            t.pop("caps", None)  # rebooted into firmware without TLV 04
        if ci.get("interval") is not None:
            t["reported_interval"] = ci["interval"]
        if ci.get("wake_reason"):
            t["last_wake_reason"] = ci["wake_reason"]
        if ci.get("wake_button"):
            t["last_button"] = {"n": ci["wake_button"], "at": now}
        if ci["flags"] & proto.CI_BOOT:
            t["last_boot"] = now
            t["last_reset_reason"] = ci.get("reset_reason")
            self.event(mac, "tag (re)booted%s" % (": " + ci["reset_reason"] if ci.get("reset_reason") else ""),
                       kind="tag", level="warn" if ci.get("reset_reason") == "low-battery guard" else "info")
        epd = "off" if ci["flags"] & proto.CI_EPD_OFF else "fault" if ci["flags"] & proto.CI_EPD_FAULT else None
        if epd != t.get("epd_state"):
            if epd == "off":
                self.event(mac, "DISPLAY GIVEN UP after repeated failures (%s): the tag no longer drives it; a new "
                                "image gives it one more try" % (", ".join(ci["epd_fault"]) or "?"), kind="tag", level="error")
            elif epd == "fault":
                self.event(mac, "display fault: %s" % (", ".join(ci["epd_fault"]) or "?"), kind="tag", level="warn")
            elif t.get("epd_state"):
                self.event(mac, "display working again", kind="tag")
            t["epd_state"] = epd
        if epd:
            t["note"] = ("Display fault (%s). The panel may not be in deep sleep and could be drawing extra current." %
                         (", ".join(ci["epd_fault"]) or "?")) + (" The tag has stopped driving it." if epd == "off" else "")
        elif t.get("note", "").startswith("Display fault"):
            t.pop("note", None)
        if ci["flags"] & proto.CI_XFER_FAIL:
            self.event(mac, "tag reports a failed image transfer", kind="image", level="warn")
            t.pop("refreshing", None)
        if ci["flags"] & proto.CI_BOOT and t.get("fw_applying"):
            self._fw_applied(t, ci["fw"])
        rf = t.get("refreshing")
        if rf and (ci["image_id"] == rf["image_id"] or ci.get("render_done") == rf["image_id"] or
                   (rf.get("kind") == "firmware" and ci["flags"] & proto.CI_BOOT)):
            t.pop("refreshing", None)
        if ci.get("render_done") is not None:
            t["render_done"] = ci["render_done"]
        if ci.get("nfc_result"):
            r = ci["nfc_result"]
            t["nfc_result"] = dict(r, t=now)
            self.event(mac, "NFC: %s (%d bytes)" % (r["text"], r["bytes"]), kind="nfc",
                       level="info" if r["ok"] else "warn")
        mc = t.get("mac_change")
        if mc and mc.get("sent") and now - mc["sent"] > MAC_CHANGE_GRACE:
            self.event(mac, "the tag still uses its old MAC: the change to %s did not happen" % mc["to"],
                       kind="tag", level="warn")
            self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(mc["to"]))
            t.pop("mac_change", None)
        self._queue_progress(t, ci, sent_seq)
        if ci["image_id"] and ci["image_id"] != t.get("image_id"):
            t["image_id"] = ci["image_id"]
        elif ci.get("image_reported") and not ci["image_id"] and t.get("image_id"):
            t["image_id"] = 0  # the tag says it has no image stored (e.g. after UNPAIR and pairing again): none shown
        if t.get("setup"):
            self.setup.on_checkin(t, ci)  # may forget the session
            return
        if ci.get("setup"):
            self._label_result(t, ci["setup"])
        self._save()

    def _queue_progress(self, t, ci, sent_seq):
        mac = t["mac"]
        h = cmdqueue.head(t)
        if not h or h.get("seq") is None:
            return
        if cmdqueue.confirmed(h, ci, sent_seq):
            cmdqueue.remove(t, h["id"])
            if h["kind"] == "command":
                self._command_done(t, h)
                if h["name"] == "led" and ci.get("led_state") is not None:
                    # the state in the check-in that acknowledges a pattern is that pattern's (the tag acts on
                    # the command first): e.g. 3, refused on a low battery. Ignored above while it was pending.
                    self._led_state(t, ci["led_state"], time.time())
            elif h["kind"] == "firmware":
                pr = self.progress.pop(mac, None)
                extra = " (%.1f s, %d requests)" % (time.time() - pr["started"], pr.get("requests", 0)) if pr else ""
                if ci["flags"] & proto.CI_OTA_REJECT:
                    self.event(mac, "tag refused firmware %04x%s" % (h["fw"]["version"], extra), kind="image", level="warn")
                elif ci["fw"] == h["fw"]["version"] and not ci["flags"] & proto.CI_OTA_APPLY:
                    self.event(mac, "now running firmware %04x" % ci["fw"], kind="image")
                else:
                    self.event(mac, "firmware %04x received%s, applying" % (h["fw"]["version"], extra), kind="image")
                    t["refreshing"] = {"image_id": h["image_id"], "since": time.time(), "kind": "firmware"}
                    # kept until the tag boots (not cleared by the refreshing timeout): did the update take?
                    t["fw_applying"] = {"version": h["fw"]["version"], "build": h["fw"]["build"], "since": time.time(),
                                        "retried": t.get("fw_retry") == h["fw"]["version"]}
                self._release_image(h["image_id"])
            elif h["kind"] == "nfc":
                self.progress.pop(mac, None)
                t.pop("refreshing", None)
                if ci.get("nfc_result"):
                    t["nfc"] = dict(h.get("nfc") or {}, written=time.time(), ok=ci["nfc_result"]["ok"])
                self.event(mac, "NFC content delivered: %s" % h.get("label", "nfc"), kind="queue")
                self._release_image(h["image_id"])
            else:
                t["image_id"] = h["image_id"]
                t.pop("refreshing", None)
                pr = self.progress.pop(mac, None)
                extra = ""
                if pr:
                    extra = " (%.1f s, %d requests, %d parts sent, %d ACK retries, %d unacked)" % (
                        time.time() - pr["started"], pr.get("requests", 0), pr.get("sent", 0), pr.get("retries", 0),
                        pr.get("noack", 0))
                    self.last_transfer = dict(pr, seconds=time.time() - pr["started"], image_id=h["image_id"])
                self.event(mac, "image %d on screen%s" % (h["image_id"], extra), kind="image")
                self._release_image(h["image_id"])
                self._picture_shown(t, int(h.get("size") or 0))
            if t["state"] == "paired":
                self._advance(t)
        elif h["kind"] in DATA_KINDS:
            if sent_seq == h["seq"] and mac not in self.progress:
                self.progress[mac] = {"image_id": h["image_id"], "blocks": (h["size"] + 1023) // 1024, "done": 0,
                                      "started": time.time()}
            elif h["kind"] == "image" and ci["ack_seq"] == h["seq"] and not t.get("refreshing"):
                # the tag has the image and acknowledged it before drawing: it is refreshing now
                t["refreshing"] = {"image_id": h["image_id"], "since": time.time(), "kind": "image"}

    def _fw_applied(self, t, running):
        """The first boot after a tag started applying firmware: it took, or the tag is still on the old version (the
        update was not applied: say so, and send it once more if the library has it)."""
        a = t.pop("fw_applying")
        if running == a["version"]:
            t.pop("fw_retry", None)
            return
        self.event(t["mac"], "firmware %04x was not applied: the tag still runs %04x" % (a["version"], running),
                   kind="image", level="warn")
        if a.get("retried"):
            return
        u = self.tag_fw_update(t)
        if u and not u["blocked"] and int(u["version"], 16) == a["version"] and \
                not any(q["kind"] == "firmware" for q in t.get("queue") or []):
            try:
                self.set_firmware_file(t["mac"], u["id"])
            except ValueError as e:
                self.event(t["mac"], "firmware %04x not sent again: %s" % (a["version"], e), kind="image")
                return
            t["fw_retry"] = a["version"]
            self.event(t["mac"], "firmware %04x sent again" % a["version"], kind="queue")

    def _command_done(self, t, h):
        mac = t["mac"]
        self.event(mac, "%s delivered" % h.get("label", h["name"]), kind="queue")
        if h["name"] == "led":
            self._led_acked(t, h)
        if h["name"] == "segments":  # what the panel shows: sent again after a reboot (the tag keeps it in RAM)
            t["segments"] = dict(h["args"], content_id=h.get("content_id"), shown_at=time.time())
        if h["name"] == "storage":
            self.event(mac, "storage mode confirmed: the tag forgets its key, blanks its screen and sleeps until its "
                            "power is removed; forgetting it here", kind="tag")
            self._forget(t)
            return
        if h["name"] == "unpair":
            t["state"], t["key"] = "pending", None
            t.pop("segments", None)
            dropped = len(t.get("queue") or [])
            t["queue"] = []
            self.progress.pop(mac, None)
            t.pop("refreshing", None)
            mc = t.pop("mac_change", None)
            self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(mac))
            if mc:
                self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(mc["to"]))
            if dropped:
                self.event(mac, "unpaired: %d queued item(s) dropped" % dropped, kind="queue")
            if t.pop("forget_pending", None):
                self.event(mac, "the tag confirmed the unpair: forgetting it", kind="tag")
                self._forget(t)
        elif h["name"] == "set_mac":
            mc = t.get("mac_change")
            if mc:
                mc["sent"] = time.time()
                self.event(mac, "the tag reboots with MAC %s; its record moves when it checks in with it" % mc["to"],
                           kind="tag")
        elif h["name"] == "rf_wake":
            t["rf_wake_requested"] = bool((h.get("args") or {}).get("on"))
        elif h["name"] == "segments":  # new content on a segmented display: a refresh, no bytes of a picture
            self._picture_shown(t, 0)
        elif h["name"] == "battery":  # the tag's identify shows the type it took (spec/06): ask for it now
            self._enqueue(t, {"kind": "command", "name": "identify", "label": "identify (the new battery type)",
                              "bytes": bytes([proto.CMD_IDENTIFY]).hex(), "oneshot": "identify" in cmdqueue.ONESHOT})

    # ---- quiet hours: a longer check-in interval at night (or any window), capped at MAX_INTERVAL
    def quiet_active(self, when=None):
        q = self.state.get("quiet") or QUIET_DEFAULT
        if not q.get("enabled"):
            return False
        lt = time.localtime(when or time.time())
        now = lt.tm_hour * 60 + lt.tm_min
        f = [int(x) for x in q["from"].split(":")]
        u = [int(x) for x in q["to"].split(":")]
        a, b = f[0] * 60 + f[1], u[0] * 60 + u[1]
        return a <= now < b if a <= b else (now >= a or now < b)

    def effective_interval(self, t):
        iv = t.get("interval", DEFAULT_INTERVAL)
        if self.quiet_active():
            iv = max(iv, (self.state.get("quiet") or QUIET_DEFAULT)["interval"])
        return max(5, min(MAX_INTERVAL, int(iv)))

    def set_quiet(self, enabled, start, end, interval):
        with self.lock:
            for v in (start, end):
                h, m = [int(x) for x in v.split(":")]
                if not (0 <= h < 24 and 0 <= m < 60):
                    raise ValueError("times are HH:MM")
            self.state["quiet"] = {"enabled": bool(enabled), "from": start, "to": end,
                                   "interval": max(5, min(MAX_INTERVAL, int(interval)))}
            self._save()
            self.event(None, "quiet hours %s: %s-%s at %d s" % ("on" if enabled else "off", start, end,
                                                                 self.state["quiet"]["interval"]), kind="settings")
            self._refresh_intervals()

    def _refresh_intervals(self):
        for t in self.state["tags"].values():
            if t["state"] == "paired" and t.get("pushed_interval") != self.effective_interval(t):
                self._push_cmd(t)

    def _housekeeping(self):
        while not self._stop:
            time.sleep(5)
            with self.lock:
                try:
                    self._tick()
                except Exception:  # noqa: BLE001  (one bad entry must not stop housekeeping for good)
                    log.exception("housekeeping")

    def _tick(self):
        self._load_aps()
        self._refresh_intervals()  # the quiet window opens or closes
        now = time.time()
        self._fw_auto_check(now)
        self._scan_watch(now)
        self.setup.tick(now)
        for mac, a in list(self.accepts.items()):
            if now > a["until"]:
                del self.accepts[mac]
                t = self.tag(mac)
                if t and t["state"] == "accepting":
                    t["state"] = "pending"
                    t["note"] = "code not confirmed by the tag (wrong code, or tag out of range)"
                    self._send_all(aplink.M_JOIN_SET, proto.mac_bytes(mac) + b"\x00")
                    self.event(mac, "pairing timed out", kind="pair", level="warn")
                    self._save()
        is_open = self.pairing.is_open()
        if self._pairing_was_open and not is_open:
            self._send_join_open()
            self.event(None, "pairing window closed: new tags are ignored again", kind="pair")
            self.bus.publish("pairing", self.pairing.view())
        self._pairing_was_open = is_open
        for mac, ij in list(self.ignored_joins.items()):
            if now - ij["last"] > IGNORED_JOIN_KEEP:
                del self.ignored_joins[mac]
        for t in list(self.state["tags"].values()):
            fp = t.get("forget_pending")
            if fp and fp.get("until") and now > fp["until"]:
                self.event(t["mac"], "no unpair confirmation from the tag in time: forgetting it anyway (it may still "
                                     "have its key: unpair it by hand if it comes back)", kind="tag", level="warn")
                self._forget(t)
                continue
            rf = t.get("refreshing")
            if rf and now - rf.get("since", 0) > tagmodel.REFRESH_TIMEOUT:
                t.pop("refreshing", None)
        self._clean_due(now)
        if now - self._last_stats >= STATS_PERIOD:
            self._last_stats = now
            for l in self._up_links():
                if (l.fw or 0) >= aplink.AP_FW_ON_DEMAND:
                    l.send(aplink.M_STATS)
        for mac, st in self.ap_ota.items():  # an update is done when the AP is back (on the new image)
            l = self.links.get(mac)
            if st["state"] == "rebooting" and l and l.up and l.ready_count > st.get("ready_before", 0):
                st["state"], st["done_fw"] = "done", "%04x" % (l.fw or 0)
                self.event(None, "AP %s is back on firmware %04x" % (self.ap_name(mac), l.fw or 0), kind="ap")
            elif st["state"] == "rebooting" and now - st["started"] > 300:
                st["state"], st["error"] = "failed", "the AP did not come back within 5 minutes"

    # ---- pairing window
    def set_pairing(self, open_, seconds=None):
        with self.lock:
            if open_:
                self.pairing.open(seconds)
                self._pairing_was_open = True
                self._send_join_open()
                self.event(None, "pairing window open for %d s: new tags may join" % self.pairing.remaining(), kind="pair")
            else:
                was = self.pairing.is_open()
                self.pairing.close()
                self._pairing_was_open = False
                self._send_join_open()
                if was:
                    self.event(None, "pairing window closed", kind="pair")
            v = self.pairing.view()
        self.bus.publish("pairing", v)
        return v

    # ---- views (API / UI)
    def tag_view(self, t, now=None):
        now = now or time.time()
        eff = self.effective_interval(t)
        pr = self.progress.get(t["mac"])
        i = t.get("info") or {}
        caps = t.get("caps")
        q = t.get("queue") or []
        img = next((it for it in q if it["kind"] == "image"), None)
        fw_item = next((it for it in q if it["kind"] == "firmware"), None)
        ap = t.get("ap")
        hw = proto.HW_TYPES.get(t.get("hw")) if not t.get("setup") else ("M3 in setup mode", None, None)
        d = {
            "mac": t["mac"], "alias": t.get("alias", ""), "name": t.get("alias") or t["mac"], "state": t["state"],
            "status": tagmodel.status(t, eff, pr, now), "hw": t.get("hw"),
            "hw_name": tagmodel.hw_name(t), "board": hw[0] if t.get("setup") else tagmodel.board_name(t),
            "type": tagmodel.type_name(t), "setup": (t["setup"].get("phase") if t.get("setup") else None),
            "model": tagmodel.model_view(t),
            "name_on_tag": (t.get("info") or {}).get("name") if proto.supports(t, "name") else None,
            "width": i.get("width") or (hw[1] if hw else None), "height": i.get("height") or (hw[2] if hw else None),
            "colors": i.get("colors"), "fw": t.get("fw"), "fw_hex": "%04x" % t["fw"] if t.get("fw") else None,
            "interval": t.get("interval", DEFAULT_INTERVAL), "effective_interval": eff,
            "reported_interval": t.get("reported_interval"), "image_id": t.get("image_id") or 0,
            "pending_image": {"id": img["image_id"], "active": img.get("seq") is not None} if img else None,
            "pending_firmware": {"version": fw_item["fw"]["version"], "build": fw_item["fw"]["build"]} if fw_item else None,
            "queue": [cmdqueue.public(it) for it in q],
            "progress": ({k: pr.get(k) for k in ("image_id", "blocks", "done", "requests", "retries", "started",
                                                 "complete")} if pr else None),
            "refreshing": t.get("refreshing"),
            "first_seen": t.get("first_seen"), "last_seen": t.get("last_seen"), "paired_at": t.get("paired_at"),
            "ap": ap, "ap_name": self.ap_name(ap) if ap else None,
            "channel": self.state["ap_channels"].get(ap) if ap else None,
            "rssi": t.get("rssi"), "lqi": t.get("lqi"), "tag_rssi": t.get("tag_rssi"), "tag_lqi": t.get("tag_lqi"),
            "rssi_by_ap": t.get("rssi_by_ap", {}), "signal": tagmodel.signal_view(t),
            "battery": tagmodel.battery_view(t), "battery_mv": t.get("battery_mv"), "temp": t.get("temp"),
            "battery_loaded_mv": t.get("battery_loaded_mv"), "battery_at": t.get("battery_at"),
            "power_state": ({"code": t["power_state"], "text": proto.POWER_STATES.get(t["power_state"], "state %d" % t["power_state"])}
                            if t.get("power_state") is not None else None),
            "caps": caps, "cap_names": proto.cap_names(caps) if caps is not None else None,
            "wake": t.get("last_wake_reason"), "last_wake_reason": t.get("last_wake_reason"),
            "wake_button": (t.get("last_checkin") or {}).get("wake_button"),  # this check-in's button, if one woke it
            "last_button": t.get("last_button"), "buttons": i.get("buttons"),
            "led": ({"info": i["led"], "state": t.get("led_state"),
                     "pattern": dict(t["led"], on_per_hour_ms=round(led.on_per_hour_ms(t["led"]["flashes"])),
                                     cost=led.cost(i["led"], t["led"]["flashes"]))
                     if t.get("led") else None} if i.get("led") else None),
            "power": dict(i["power"], baseline=led.baseline(i["power"], eff)) if i.get("power") else None,
            "battery_type": self._battery_type_view(t),
            "energy": led.estimate(i.get("power"), i.get("energy"), eff, t.get("pictures"), t.get("paired_at"),
                                   (t.get("refresh_last") or {}).get("mode"), self._battery_capacity(t)),
            "energy_plan": led.plan(i.get("power"), i.get("energy"), INTERVAL_CHOICES, t.get("pictures"),
                                    (t.get("refresh_last") or {}).get("mode"), self._battery_capacity(t)),
            "fw_update": self.tag_fw_update(t), "fw_update_repo": self.tag_fw_update(t, True), "ota_url": i.get("ota_url"),
            "last_reset_reason": t.get("last_reset_reason"), "last_boot": t.get("last_boot"),
            "rf_wake": {"supported": bool(caps and caps & proto.CAP_RF_WAKE),
                        "enabled": bool(caps and caps & proto.CAP_RF_WAKE_ON)},
            "nfc": bool(caps and caps & proto.CAP_NFC) if caps is not None else None,
            "nfc_info": dict(i.get("nfc") or {}, writable=bool(caps and caps & proto.CAP_NFC) and proto.supports(t, "nfc_write"),
                             last=t.get("nfc"), result=t.get("nfc_result")) if caps and caps & proto.CAP_NFC else None,
            "supports": dict({f: proto.supports(t, f) for f in ("redraw", "nfc_write", "measure", "storage", "boot_update", "diag", "label", "name", "segments")},
                             clean=bool((i.get("refresh") or {}).get("redraw_opts"))),
            "refresh": ({"modes": i["refresh"]["modes"], "sequence": i["refresh"]["sequence"],
                         "redraw_opts": i["refresh"]["redraw_opts"], "choice": t.get("refresh") or "auto",
                         "clear_after": t.get("clear_after") or 0, "clean_every_h": t.get("clean_every_h") or 0,
                         "last": t.get("refresh_last"), "last_clear_at": t.get("last_clear_at")}
                        if i.get("refresh") else None),
            "late_s": round(tagmodel.late_by(t, eff, now)) or None,
            "expected_interval": tagmodel.expected_interval(t, eff),
            "epd_state": t.get("epd_state"), "note": t.get("note"),
            "mac_change": t.get("mac_change"), "previous_macs": t.get("previous_macs", []),
            "forget_pending": t.get("forget_pending"),
            "info": i, "last_checkin": t.get("last_checkin"),
            "segments": self._segments_view(t, q) if i.get("segments") else None,
        }
        return d

    def ap_view(self, mac, link):
        cfg = self.ap_cfg.get(mac, {})
        tgt = aplink.describe_target(link.target)
        return {"mac": mac, "name": self.ap_name(mac), "alias": cfg.get("alias", ""), "provisioned_name": cfg.get("name", ""),
                "target": link.target, "path": tgt.get("path", link.target), "link": tgt.get("kind"),
                "up": link.up, "rtt_ms": link.rtt_ms, "error": None if link.up else link.last_error, "chip": link.chip,
                "fw": "%04x" % link.fw if link.fw else None, "channel": self.state["ap_channels"].get(mac),
                "rf_enabled": cfg.get("rf_enabled", True), "paused": bool(cfg.get("paused")),
                "tx_power": int(cfg.get("tx_power", aplink.TX_POWER_DEFAULT)), "tx_power_applied": link.tx_applied,
                "tx_power_runtime": (link.fw or 0) >= aplink.AP_FW_TXPOWER,
                "scan_capable": (link.fw or 0) >= aplink.AP_FW_SCAN,
                "channel_auto": not (self.state.get("ap_channel_fixed") or {}).get(mac),
                "fw_num": link.fw, "max_tags": link.max_tags, "chunk_cache_kb": link.chunks,
                # the AP's statistics (about once a minute) are newer than its AP_READY at session start
                "free_heap": ((self.ap_stats.get(mac) or {}).get("last") or {}).get("free_heap") or link.free_heap,
                "on_trial": link.on_trial, "keys": len(self.ap_keys.get(mac, ())),
                "ota_capable": (link.fw or 0) >= aplink.AP_FW_ON_DEMAND, "ota": self.ap_ota.get(mac),
                "fw_update_repo": self.ap_fw_update(mac, link),
                "stats": self.ap_stats.get(mac),
                "bridge": self.side.view(mac),  # the AP's own screen and WiFi (side channel), if it has one
                "bridge_update": self.migrator.bridge_offer(mac), "bridge_job": self.migrator.bridge_job(mac),
                "clients": sum(1 for t in self.state["tags"].values() if t.get("ap") == mac and t["state"] == "paired"),
                "tags": sum(1 for t in self.state["tags"].values() if t.get("ap") == mac and t["state"] == "paired")}

    def summary(self, tags, aps, now=None):
        alerts = []
        for a in aps:
            if a.get("paused"):
                alerts.append({"level": "info", "ap": a["mac"], "text": "AP %s: link paused by hand" % a["name"]})
            elif not a["up"]:
                alerts.append({"level": "error", "ap": a["mac"], "text": "AP %s is not connected" % a["name"]})
            elif not a["rf_enabled"]:
                alerts.append({"level": "info", "ap": a["mac"], "text": "AP %s has its radio switched off" % a["name"]})
        for t in tags:
            if t["state"] != "paired":
                continue
            empty = (t["power_state"] or {}).get("code") == proto.POWER_EMPTY
            if t["status"] == "offline" and empty:
                alerts.append({"level": "error", "mac": t["mac"],
                               "text": "%s: battery empty, the tag switched itself off" % t["name"]})
            elif t["status"] == "offline":
                alerts.append({"level": "warn", "mac": t["mac"], "text": "%s is offline" % t["name"]})
            elif t["status"] == "late":
                alerts.append({"level": "warn", "mac": t["mac"], "kind": "late",
                               "text": "%s needs attention: check-in overdue by %d s (interval %d s)" % (
                                   t["name"], t["late_s"] or 0, t["expected_interval"])})
            if t["epd_state"]:
                alerts.append({"level": "error", "mac": t["mac"], "text": "%s: display fault" % t["name"]})
            if t["battery"]["low"] and not empty:
                alerts.append({"level": "warn", "mac": t["mac"], "text": "%s: battery low" % t["name"]})
        paired = [t for t in tags if t["state"] == "paired"]
        now = now or time.time()
        return {"aps_total": len(aps), "aps_online": sum(1 for a in aps if a["up"]),
                "aps_rf_off": sum(1 for a in aps if not a["rf_enabled"]),
                "tags_total": len(paired), "tags_online": sum(1 for t in paired if t["status"] != "offline"),
                "tags_late": sum(1 for t in paired if t["status"] == "late"),
                "tags_unpaired": sum(1 for t in tags if t["state"] != "paired"),
                "tags_waiting_outside": sum(1 for ij in self.ignored_joins.values() if now - ij["last"] < IGNORED_JOIN_RECENT),
                "queued_items": sum(len(t["queue"]) for t in tags),
                "alerts": alerts}

    def snapshot(self, events=200):
        with self.lock:
            now = time.time()
            tags = [self.tag_view(t, now) for t in self.state["tags"].values()]
            tags.sort(key=lambda d: d.get("first_seen") or 0)
            aps = [self.ap_view(m, l) for m, l in self.links.items()]
            return {"coordinator": self.state["net_id"], "channel": self.state["channel"], "tags": tags, "aps": aps,
                    "oepl1": self.oepl1.view(), "oepl1_enabled": self.oepl1.enabled,
                    "oepl1_compat": self.oepl1_compat,
                    "quiet": dict(self.state.get("quiet") or QUIET_DEFAULT, active=self.quiet_active()),
                    "pairing": self.pairing.view(), "summary": self.summary(tags, aps, now),
                    "events": list(self.events)[-events:] if events else [], "now": now}

    # ---- OEPL1 compatibility (Settings): off = no OEPL1 tag answers, no OEPL1 AP search, no OEPL1 options in the UI
    @property
    def oepl1_compat(self):
        return bool(self.state.get("oepl1_compat", True))

    def set_oepl1_compat(self, on):
        on = bool(on)
        with self.lock:
            if on == self.oepl1_compat:
                return on
            self.state["oepl1_compat"] = on
            self._save()
            if not on and self.oepl1.enabled:
                self.oepl1.set_enabled(False)  # the APs go back to only listening to OEPL1 tags
        self.event(None, "OEPL1 compatibility %s" % ("on" if on else "off: OEPL1 tags and access points are not offered "
                                                     "anything, and OEPL1 access points are not looked for"), kind="oepl1")
        return on

    # ---- pairing
    def _wrong_code(self, t, why):
        """A pairing attempt failed: back to 'pending' with a warning; the APs drop the accept and the new key."""
        mac = t["mac"]
        self.accepts.pop(mac, None)
        t["state"] = "pending"
        t["note"] = "Wrong code: %s. Check the code on the tag's screen and enter it again." % why
        for l in self._up_links():
            l.send(aplink.M_JOIN_SET, proto.mac_bytes(mac) + b"\x00")
            l.send(aplink.M_TAG_DEL, proto.mac_bytes(mac))
        self.event(mac, "wrong pairing code (%s)" % why, kind="pair", level="warn")
        self._save()

    def enter_code(self, mac, code, model=None, type_name=None):
        """Pair with the code the tag shows. model (the label's model code), optional: written to tags that can
        keep it (feature LABEL) once they have identified."""
        with self.lock:
            t = self.tag(mac)
            if t is None:
                raise KeyError(mac)
            if model:
                import m3types
                d = m3types.decode_model(model)
                if d.get("error"):
                    raise ValueError(d["error"])
                t["label_pending"] = {"model": d["model"], "type_name": (type_name or "").strip()}
            links = self._up_links()
            if not links:
                raise ValueError("no access point is connected")
            kp = proto.pairing_key(code, proto.mac_bytes(mac))
            kt = proto.new_key()
            self.accepts[mac] = {"kp": kp, "kt": kt, "until": time.time() + ACCEPT_TIMEOUT, "joins": 0}
            t["last_ctr"] = -1  # before pushing: the new key comes with counter 0 (a re-paired tag restarts low)
            for l in links:
                l.send(aplink.M_TAG_DEL, proto.mac_bytes(mac))  # forget the old key and its counter (a re-paired tag restarts low)
                self._push_tag(t, [l], key=kt)
                l.send(aplink.M_JOIN_SET, proto.mac_bytes(mac) + b"\x01" + self._join_frame(t, l, kp, kt))
            t["state"] = "accepting"
            t["last_ctr"] = -1
            t.pop("note", None)
            self.event(mac, "code entered, waiting for the tag", kind="pair")
            self._save()

    # ---- images, firmware, commands: all through the queue
    def _paired(self, mac):
        t = self.tag(mac)
        if t is None:
            raise KeyError(mac)
        if t["state"] != "paired":
            raise ValueError("tag is not paired")
        return t

    @staticmethod
    def _no_flash(t, what):
        """A segmented tag without external flash (identify: SEGMENTS, no EEPROM size) shows segments only. Firmware
        it takes when it says how large an image may be (identify TLV 18 FW_MAX: staged in its internal flash)."""
        i = t.get("info") or {}
        if what == "firmware updates" and i.get("fw_max"):
            return
        if i.get("segments") and not i.get("eeprom"):
            raise ValueError("this is a segmented tag without flash: it takes no %s, only segments" % what)

    def _new_image_id(self):
        iid = self.state["next_image_id"]
        self.state["next_image_id"] = iid + 1
        return iid

    def _enqueue(self, t, item, replace=False):
        item, old = cmdqueue.add(t, item, replace=replace)
        if old is not None and old.get("seq") is not None:  # superseded the active item
            if old["kind"] in DATA_KINDS:
                self._release_image(old["image_id"])
            self.progress.pop(t["mac"], None)
            t.pop("refreshing", None)
        self._advance(t)
        return item

    def _refresh_plan(self, t, choice, inks):
        """(mode ids, option bytes) for a refresh of an image with these inks; ([0], b"") for tags without modes."""
        rf = (t.get("info") or {}).get("refresh")
        if not rf:
            return [0], b""
        shown = (t.get("inks_by_image") or {}).get(str(t.get("image_id")))
        try:
            ids = refresh.choose(rf, choice or t.get("refresh") or "auto", inks, t.get("temp"), shown)
        except ValueError:
            if choice:  # asked for with this image: say so
                raise
            # the saved choice no longer fits the tag (a mode it doesn't report any more): the default
            self.event(t["mac"], "refresh setting %r doesn't fit the tag's modes: auto used" % t.get("refresh"),
                       kind="tag", level="warn")
            ids = refresh.choose(rf, "auto", inks, t.get("temp"), shown)
        return ids, refresh.options(ids, t.get("clear_after") or 0)

    def set_image(self, mac, raw, preview_png, encrypt=False, compress=True, no_draw=False, refresh_choice=None):
        with self.lock:
            t = self._paired(mac)
            self._no_flash(t, "pictures")
            info = t.get("info") or {}
            inks = refresh.inks_used(raw, self.tag_dims(t))
            modes, opts = self._refresh_plan(t, refresh_choice, inks)
            zw = info.get("zlib_wbits") if compress and "zlib" in info.get("formats", []) else None
            g5max = info.get("g5_max_flips")
            if g5max is None and proto.fw_chip(info.get("ota_type")) == "zbs243":
                g5max = proto.G5_MAX_FLIPS_ZBS_OLD
            data, dtype = imaging.payload(raw, self.tag_dims(t), allow_g5=compress and "g5" in info.get("formats", ["g5"]),
                                          zlib_wbits=zw, g5_max_flips=g5max)
            kind = {proto.DATATYPE_G5: "G5", proto.DATATYPE_ZLIB: "zlib"}.get(dtype, "raw")
            flags = (0 if encrypt else proto.IMG_FLAG_AUTH_ONLY) | (0x02 if no_draw else 0)
            iid = self._new_image_id()
            with open(os.path.join(self.imgdir, "%d.bin" % iid), "wb") as f:
                f.write(data)
            with open(os.path.join(self.imgdir, "%d.png" % iid), "wb") as f:
                f.write(preview_png)
            item = {"kind": "image", "name": "image", "label": "image %d" % iid, "image_id": iid,
                    "size": len(data), "type": dtype, "flags": flags}
            if opts:
                item["opts"], item["modes"] = opts.hex(), modes
            self._enqueue(t, item, replace=True)
            ib = t.setdefault("inks_by_image", {})  # what each recent image shows: for modes that keep other inks
            ib[str(iid)] = inks
            for k in sorted(ib, key=int)[:-4]:
                del ib[k]
            self.event(mac, "image %d queued: %s, %d bytes%s, %s%s" % (
                iid, kind, len(data), " (raw %d)" % len(raw) if kind != "raw" else "",
                "authenticated" if flags & proto.IMG_FLAG_AUTH_ONLY else "encrypted",
                ", refresh " + refresh.describe(info.get("refresh"), modes) if opts else ""), kind="queue")
            self._save()
            return iid

    def set_firmware(self, mac, blob, force=False):
        """Queue an OTA firmware update. The image must be OEPL2 tag firmware for the tag's own build unless forced."""
        with self.lock:
            t = self._paired(mac)
            self._no_flash(t, "firmware updates")
            info = t.get("info") or {}
            chip = proto.fw_chip(info.get("ota_type"))
            if chip not in proto.FW_CHIPS and not info.get("fw_max"):
                raise ValueError("this tag's chip (%s) is new to this coordinator and the tag doesn't say how large an "
                                 "image it takes (identify TLV 18 FW_MAX): no firmware can be sent to it" % chip)
            fw = proto.parse_fw(blob, chip, info.get("fw_max"))  # (forced or not: a bigger image doesn't fit the tag)
            mine = (t.get("info") or {}).get("build")
            if not force and mine and fw["build"] != mine:
                raise ValueError("this image is for %s, the tag is %s (force to override)" % (fw["build"], mine))
            if ((t.get("info") or {}).get("bootloader") or {}).get("state") == 3:
                raise ValueError("the tag's bootloader update did not finish: it has no bootloader to install firmware "
                                 "with. Update the bootloader first (the tag's Bootloader action)")
            if t.get("power_state") in (proto.POWER_NO_OTA, proto.POWER_EMPTY):
                raise ValueError("the tag reports its battery as %s; it would refuse the update"
                                 % proto.POWER_STATES[t["power_state"]])
            if not force and t.get("fw") == fw["version"]:
                raise ValueError("the tag already runs firmware %04x (force to send it anyway)" % fw["version"])
            # identical firmware for several tags shares one image id, so an AP caches its chunks once
            sha = hashlib.sha256(blob).hexdigest()
            iid = self.state["fw_blobs"].get(sha)
            if not iid or not os.path.exists(os.path.join(self.imgdir, "%d.bin" % iid)):
                iid = self._new_image_id()
                with open(os.path.join(self.imgdir, "%d.bin" % iid), "wb") as f:
                    f.write(blob)
                self.state["fw_blobs"][sha] = iid
            flags = proto.IMG_FLAG_AUTH_ONLY | (proto.IMG_FLAG_FORCE if force else 0)
            self._enqueue(t, {"kind": "firmware", "name": "firmware", "label": "firmware %04x" % fw["version"],
                              "image_id": iid, "size": len(blob), "type": proto.DATATYPE_FW, "flags": flags, "fw": fw,
                              "fw_before": t.get("fw")},
                          replace=True)
            self.event(mac, "firmware %s %04x queued (%d bytes)%s" % (fw["build"], fw["version"], len(blob),
                                                                    ", forced" if force else ""), kind="queue")
            self._save()
            return fw

    def set_nfc(self, mac, records):
        """Queue NFC content (NDEF records, see ndef.py) for a tag that reports an NFC chip (fw 0012+)."""
        with self.lock:
            t = self._paired(mac)
            self._no_flash(t, "NFC content")
            if not (t.get("caps") or 0) & proto.CAP_NFC:
                raise ValueError("this tag does not report an NFC chip")
            nfc = (t.get("info") or {}).get("nfc") or {}
            if not proto.supports(t, "nfc_write"):
                raise ValueError("this tag does not report NFC writing (ZBS243: firmware 0012 or later)")
            area, msg = ndef.build(records, nfc.get("ndef_bytes", 864))
            iid = self._new_image_id()
            with open(os.path.join(self.imgdir, "%d.bin" % iid), "wb") as f:
                f.write(area)
            desc = ndef.describe(records)
            self._enqueue(t, {"kind": "nfc", "name": "nfc", "label": "NFC: " + desc, "image_id": iid,
                              "size": len(area), "type": proto.DATATYPE_NFC, "flags": proto.IMG_FLAG_AUTH_ONLY,
                              "nfc": {"records": records, "bytes": len(area), "summary": desc}}, replace=True)
            self.event(mac, "NFC content queued: %s (%d bytes)" % (desc, len(area)), kind="queue")
            self._save()
            return {"bytes": len(area), "capacity": nfc.get("ndef_bytes", 864), "summary": desc}

    def _ap_stats(self, ap, d):
        if not d:
            return
        acc = self.ap_stats.setdefault(ap, {k: 0 for k in aplink.STATS_FIELDS})
        for k in aplink.STATS_FIELDS + ("link_bad",):
            if k in d:
                acc[k] = acc.get(k, 0) + d[k]
        acc["last"] = dict(d, t=time.time())

    # ---- AP firmware (apfirmware.py lists the files)
    def ap_update(self, mac, blob, label=""):
        """Update an AP's firmware over its link, in the background. Progress in self.ap_ota[mac]."""
        link = self.links.get(mac)
        if not link or not link.up:
            raise ValueError("the AP is not connected")
        if (link.fw or 0) < aplink.AP_FW_ON_DEMAND:
            raise ValueError("this AP's firmware (%04x) cannot be updated over the link: flash 0303 or later over "
                             "USB once" % (link.fw or 0))
        cur = self.ap_ota.get(mac)
        if cur and cur["state"] == "running":
            raise ValueError("an update of this AP is already running")
        st = self.ap_ota[mac] = {"state": "running", "sent": 0, "total": len(blob), "file": label, "error": None,
                                 "message": None, "started": time.time(), "from_fw": "%04x" % (link.fw or 0)}
        self.event(None, "AP %s: firmware update started (%s, %d bytes)" % (self.ap_name(mac), label, len(blob)), kind="ap")

        def prog(sent, total):
            st["sent"] = sent

        def run():
            try:
                st["message"] = link.upload_firmware(blob, prog)
                st["state"], st["ready_before"] = "rebooting", link.ready_count
                self.event(None, "AP %s: firmware accepted: %s" % (self.ap_name(mac), st["message"]), kind="ap")
            except Exception as e:  # noqa: BLE001
                st["state"], st["error"] = "failed", str(e)
                self.event(None, "AP %s: firmware update failed: %s" % (self.ap_name(mac), e), kind="ap", level="warn")
            # (the web UI hears of it from the snapshot publisher, as a whole AP record)
        threading.Thread(target=run, daemon=True).start()
        return st

    def ap_fw_update(self, mac, link):
        """The newest app image from a release source that fits this AP and is newer than what it runs, or None.
        The library list is read again only when its folder changed."""
        try:
            m = os.stat(self.fwlib.dir).st_mtime
        except OSError:
            return None
        if getattr(self, "_aplib_cache", (None,))[0] != m:
            self._aplib_cache = (m, [e for e in self.fwlib.list() if e["source"] == "download" and e["kind"] == "app"])
        best = None
        for e in self._aplib_cache[1]:
            try:
                v = int(str(e["version"]), 16)
            except ValueError:
                continue
            if v > (link.fw or 0) and self.ap_compat(mac, e)[0] and (not best or v > best[0]):
                best = (v, e)
        return {"id": best[1]["id"], "version": best[1]["version"], "file": best[1]["file"]} if best else None

    def ap_compat(self, mac, e):
        """Can firmware library entry e go onto AP mac over its link? (None, reason) or (True, None)."""
        link = self.links.get(mac)
        if not link:
            return None, "unknown AP"
        if e.get("kind") == "bridge":
            return None, "the S3 firmware of an S3+C6 AP (for moving an OEPL1 AP to OEPL2), not radio firmware"
        chip = {"ESP32-C6": "c6", "ESP32-H2": "h2", "EFR32MG21": "mg21", "EFR32MG24": "mg24"}.get(link.chip)
        if chip and e["chip"] != chip:
            return None, "for %s, this AP is %s" % (e["chip"], chip)
        cur = (link.marker or "").split("/")
        over_usb = link.target.startswith("serial:")
        if len(cur) == 4 and not over_usb and e["link"] != cur[2]:
            return None, "links over %s, this AP is reached over %s" % (e["link"], cur[2])
        return True, None

    def ap_firmware(self):
        files = self.fwlib.list()
        aps = {}
        for mac, link in self.links.items():
            aps[mac] = {"marker": link.marker, "fw": "%04x" % link.fw if link.fw else None,
                        "compatible": [e["id"] for e in files if self.ap_compat(mac, e)[0]]}
        return {"files": files, "aps": aps, "sources": self.state.get("fw_sources", []),
                "last_fetch": self.fwlib.last_fetch}

    def set_fw_sources(self, sources):
        clean = []
        for u in sources or []:
            u = str(u).strip()
            if not u:
                continue
            if not (u.startswith("https://") or u.startswith("http://localhost") or u.startswith("http://127.0.0.1")):
                raise ValueError("%s: sources must be https URLs" % u)
            clean.append(u[:300])
        with self.lock:
            self.state["fw_sources"] = clean[:10]
            self._save()
        return clean

    def fetch_firmware(self):
        """Check the release sources: AP firmware, and tag firmware for the builds in use (paired tags, OEPL1 tags
        that could move), plus the tags' own URLs whose domain the user allowed (each for its own builds only)."""
        srcs = list(self.state.get("fw_sources", []))
        with self.lock:
            wanted, own = self._fw_wanted()
            allowed = set(self.state.get("fw_domains", []))
            # a tag's URL that is a source already is fetched with the sources; others need their domain allowed
            own = [(u, b) for u, b in own.items() if tagfirmware.domain(u) in allowed
                   and not any(tagfirmware.same_source(u, s) for s in srcs)]
        self.state["fw_last_check"] = time.time()
        rep = self.fwlib.fetch(srcs)
        trep = (self.tagfw.fetch(srcs, wanted) if wanted else []) + (self.tagfw.fetch(own) if own else [])
        for r in trep:
            r["kind"] = "tag"
        rep = rep + trep
        n = sum(len(r["new"]) for r in rep)
        self.event(None, "firmware sources checked: %d new file(s)%s" % (
            n, "".join("; %s: %s" % (r["source"], ", ".join(r["errors"])) for r in rep if r["errors"])), kind="settings")
        return rep

    def _fw_wanted(self):
        """(builds the network uses, {tag URL: its builds}) for the tag firmware check."""
        wanted, own = set(), {}
        for t in self.state["tags"].values():
            i = t.get("info") or {}
            if t["state"] == "paired" and i.get("build"):
                wanted.add(i["build"])
                if i.get("ota_url", "").startswith("https://"):
                    own.setdefault(i["ota_url"], set()).add(i["build"])
        for r in (self.state.get("oepl1") or {}).values():
            if "hw" in r:
                b, _ = oepl1.target(r["hw"])
                if b:
                    wanted.add(oepl1.marker_build(b))
        return wanted, own

    def _fw_auto_check(self, now):
        if not self.state.get("fw_auto_check", True) or getattr(self, "_fw_checking", False):
            return
        if now - self._started < 600:
            return  # not in the first 10 minutes after start (nor ever in a test run)
        if now - (self.state.get("fw_last_check") or 0) < 86400:
            return
        self.state["fw_last_check"] = now
        self._fw_checking = True

        def run():
            try:
                self.fetch_firmware()
            except Exception:  # noqa: BLE001
                log.exception("firmware check")
            finally:
                self._fw_checking = False
        threading.Thread(target=run, daemon=True).start()

    def ap_versions(self):
        return [l.fw for l in self._up_links()]

    def tag_fw_update(self, t, repo_only=False):
        """The newest library file for this tag's build if it is newer than what the tag runs, with why it can't be
        sent yet (None: it can). repo_only: from release sources only (what the UI offers outside expert mode)."""
        i = t.get("info") or {}
        if t["state"] != "paired" or not i.get("build") or (i.get("segments") and not i.get("eeprom") and not i.get("fw_max")):
            return None  # (a segmented tag without flash and FW_MAX has nowhere to receive firmware)
        if proto.fw_chip(i.get("ota_type")) not in proto.FW_CHIPS and not i.get("fw_max"):
            return None  # a chip new to this coordinator: only with the tag's own limit (FW_MAX)
        e = self.tagfw.newest(i["build"], proto.fw_chip(i.get("ota_type")), repo_only)
        if not e or (t.get("fw") is not None and e["version"] <= t["fw"]) or (i.get("fw_max") and e["size"] > i["fw_max"]):
            return None
        return {"id": e["id"], "version": "%04X" % e["version"], "name": e["name"],
                "blocked": tagfirmware.check(e, self.ap_versions())}

    def tag_fw_library(self):
        with self.lock:
            files = [{k: v for k, v in e.items() if k != "path"} for e in self.tagfw.list()]
            ok_ = set(self.state.get("fw_domains", []))
            ap_v = self.ap_versions()
            urls = {}
            for t in self.state["tags"].values():
                u = (t.get("info") or {}).get("ota_url")
                if t["state"] == "paired" and u:
                    urls.setdefault(u, []).append(t["mac"])
        for f in files:
            f["version_hex"] = "%04X" % f["version"] if "version" in f else None
            f["blocked"] = None if f.get("error") else tagfirmware.check(f, ap_v)
        srcs = self.state.get("fw_sources", [])
        return {"files": files, "sources": srcs,
                "tag_urls": [{"url": u, "domain": tagfirmware.domain(u), "allowed": tagfirmware.domain(u) in ok_,
                              "tags": len(m), "in_sources": any(tagfirmware.same_source(u, s) for s in srcs)}
                             for u, m in sorted(urls.items())],
                "domains": sorted(ok_), "auto_check": self.state.get("fw_auto_check", True),
                "last_check": self.state.get("fw_last_check"),
                "last_fetch": self.tagfw.last_fetch}

    def set_fw_domain(self, dom, allowed):
        dom = str(dom or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", dom):
            raise ValueError("not a domain name")
        with self.lock:
            d = set(self.state.get("fw_domains", []))
            (d.add if allowed else d.discard)(dom)
            self.state["fw_domains"] = sorted(d)
            self._save()
        self.event(None, "firmware from %s %s" % (dom, "allowed" if allowed else "no longer allowed"), kind="settings")
        return self.state["fw_domains"]

    def set_fw_auto_check(self, on):
        with self.lock:
            self.state["fw_auto_check"] = bool(on)
            self._save()
        return self.state["fw_auto_check"]

    def set_firmware_file(self, mac, fid, force=False):
        """Send a library file to a tag (its manifest's requirements are checked unless forced)."""
        e = self.tagfw.get(fid)
        if e.get("error"):
            raise ValueError(e["error"])
        why = tagfirmware.check(e, self.ap_versions())
        if why and not force:
            raise ValueError(why)
        return self.set_firmware(mac, self.tagfw.read(fid), force)

    def remove_all_firmware(self):
        """Delete every downloaded and uploaded firmware file (AP and tag). Kept: local builds, and the tag files an OEPL1
        migration in flight still needs. Returns (removed, kept)."""
        with self.lock:
            need = {oepl1.marker_build((r.get("migration") or {}).get("build") or "")
                    for r in self.state.get("oepl1", {}).values()
                    if (r.get("migration") or {}).get("state") in ("offered", "transferring")}
        removed = kept = 0
        for e in self.fwlib.list():
            if e["source"] in ("download", "upload"):
                try:
                    os.remove(e["path"])
                    removed += 1
                except OSError:
                    pass
        self._aplib_cache = (None, [])
        for e in self.tagfw.list():
            if e.get("build") and e["build"] in need:
                kept += 1
                continue
            try:
                self.tagfw.remove(e["id"])
                removed += 1
            except (KeyError, OSError):
                pass
        self.event(None, "firmware library emptied: %d files removed%s" % (
            removed, ", %d kept for OEPL1 migrations in flight" % kept if kept else ""), kind="system")
        return removed, kept

    def cleanup_firmware(self, which):
        """Remove the older versions from a firmware library ("tag" or "ap"): per board the newest is kept (for tags
        also the newest from the release sources, which is what is offered outside expert mode), and so are local
        builds. Files that don't parse go too. Queued and running updates have their own copy. Returns the removed
        file names."""
        removed = []
        if which == "tag":
            best = {}
            files = self.tagfw.list()
            for e in files:
                if e.get("error"):
                    continue
                for key in ((e["build"], e["chip"], "any"), (e["build"], e["chip"], "repo")):
                    if key[2] == "repo" and e.get("source", "upload") in ("upload", None):
                        continue
                    if key not in best or e["version"] > best[key]["version"]:
                        best[key] = e
            keep = {e["id"] for e in best.values()}
            for e in files:
                if e["id"] not in keep:
                    try:
                        self.tagfw.remove(e["id"])
                        removed.append(e["name"])
                    except (KeyError, OSError):
                        pass
        elif which == "ap":
            files = [e for e in self.fwlib.list() if e["source"] in ("download", "upload")]
            best = {}
            for e in files:
                key = (e["kind"], e["chip"], e["link"], e["size"] > e["app_size"])  # (a full image and an app apart)
                if key not in best or int(e["version"], 16) > int(best[key]["version"], 16):
                    best[key] = e
            keep = {e["path"] for e in best.values()}
            for e in files:
                if e["path"] not in keep:
                    try:
                        os.remove(e["path"])
                        removed.append(e["file"])
                    except OSError:
                        pass
            self._aplib_cache = (None, [])
        else:
            raise ValueError("which: tag or ap")
        if removed:
            self.event(None, "%s firmware library cleaned up: %d older file%s removed" % (
                "tag" if which == "tag" else "AP", len(removed), "" if len(removed) == 1 else "s"), kind="system")
        return removed

    def tag_image_path(self, build):
        """The OEPL2 image for a build: the newest in the library, else a local build (oepl1.build_path), or None."""
        e = self.tagfw.newest(oepl1.marker_build(build))
        if e:
            return e["path"]
        p = oepl1.build_path(build, self.datadir)
        return p if os.path.exists(p) else None

    def ap_update_file(self, mac, fid):
        e, blob = self.fwlib.get(fid)
        okc, why = self.ap_compat(mac, e)
        if not okc:
            raise ValueError("this firmware does not fit the AP: %s" % why)
        return self.ap_update(mac, apfirmware.parse(blob)["app"], "%s %s/%s %s" % (e["file"], e["chip"], e["link"],
                                                                                 e["version"]))

    def usb_devices(self):
        """Espressif USB serial/JTAG devices: registered APs, OEPL2 APs not registered, and others (fresh or
        foreign firmware: these can be flashed). Probing a registered AP's port is skipped (its link owns it)."""
        out = []
        regs = {}
        for m, cfg in self.ap_cfg.items():
            if (cfg.get("target") or "").startswith("serial:"):
                regs[cfg["target"][7:]] = m
        for port in aplink.usb_ports():
            d = {"port": port, "usb_mac": aplink.usb_serial(port) or port,
                 "flash": self.usb_busy.get(port) or self.usb_done.get(port)}
            reg = next((m for p, m in regs.items() if aplink.same_port(p, port)), None)
            if reg:
                l = self.links.get(reg)
                d.update(state="registered", mac=reg, name=self.ap_name(reg),
                         chip=l.chip if l else None, fw="%04x" % l.fw if l and l.fw else None)
            elif port in self.usb_busy:
                d.update(state="flashing")
            else:
                try:
                    i = aplink.usb_config_get(port, timeout=1.5)
                    d.update(state="oepl2", mac=i["mac"][::-1].hex(), chip=i["chip"],
                             fw="%04x" % i["fw"] if i["fw"] else None)
                except Exception as e:  # noqa: BLE001
                    d.update(state="unknown", note="no OEPL2 AP firmware answers (%s)" % e)
            out.append(d)
        return out

    def usb_flash(self, port, fid, name=""):
        """Flash a full image over USB (fresh device, or an AP to reinstall), then provision it. Background."""
        if port not in aplink.usb_ports():
            raise ValueError("not an Espressif USB serial/JTAG port: %s" % port)
        if port in self.usb_busy and self.usb_busy[port].get("state") in ("detecting", "flashing", "provisioning"):
            raise ValueError("this device is being flashed already")
        e, blob = self.fwlib.get(fid)
        if e["kind"] != "full":
            raise ValueError("flashing over USB needs a full image (bootloader, partitions and app)")
        st = self.usb_busy[port] = {"state": "detecting", "percent": 0, "line": "", "error": None, "file": e["file"],
                                    "started": time.time()}
        with self.lock:
            reg = next((m for m, c in self.ap_cfg.items() if (c.get("target") or "").startswith("serial:")
                        and aplink.same_port(c["target"][7:], port)), None)
            if reg and reg in self.links:
                self.links.pop(reg).stop()  # free the port; _load_aps leaves it alone while usb_busy has it
        self.event(None, "USB %s: flashing %s" % (port.rsplit("/", 1)[-1], e["file"]), kind="ap")

        def prog(pct, line):
            st["percent"], st["line"], st["state"] = pct, line, "flashing"

        def run():
            try:
                time.sleep(1.0)
                info = apfirmware.detect(port)
                st["chip"], st["mac"] = info["name"], info["mac"]
                if info["chip"] != e["chip"]:
                    raise ValueError("this device is an %s, the image is for %s" % (info["name"], e["chip"]))
                st["state"] = "flashing"
                apfirmware.flash_full(port, e["chip"], blob, prog)
                st["state"], st["percent"] = "provisioning", 100
                time.sleep(3.0)  # the new firmware boots
                last = None
                for _ in range(5):
                    try:
                        del self.usb_busy[port]
                        r = self.add_ap(port, name or (self.ap_cfg.get(reg) or {}).get("name", ""))
                        st.update(state="done", ap=r["mac"])
                        break
                    except Exception as ex:  # noqa: BLE001
                        last = ex
                        self.usb_busy[port] = st
                        time.sleep(2)
                else:
                    raise RuntimeError("flashed, but provisioning failed: %s" % last)
                self.event(None, "USB %s: flashed and added as AP %s" % (port.rsplit("/", 1)[-1], st["ap"]), kind="ap")
            except Exception as ex:  # noqa: BLE001
                st.update(state="failed", error=str(ex))
                self.event(None, "USB %s: flashing failed: %s" % (port.rsplit("/", 1)[-1], ex), kind="ap", level="warn")
            finally:
                if st["state"] != "done":
                    self.usb_busy.pop(port, None)
                    with self.lock:
                        self._load_aps()  # a registered AP comes back on its old firmware
                self.usb_done[port] = st
        threading.Thread(target=run, daemon=True).start()
        return st

    def tag_palette(self, t):
        """[white, black, accent...] from the identify packet (BW, BWR, BWY, BWRY panels), or None for white/black/red."""
        c = (t.get("info") or {}).get("colors")
        return [tuple(x) for x in c] if c and len(c) >= 2 else None

    def tag_dims(self, t):
        """(width, height, rotation) from the tag's identify packet, else from the OEPL hw-type table."""
        i = t.get("info") or {}
        if "width" in i:  # (no layout TLV 04: rotation 0, as drawable() lets such a tag through)
            return i["width"], i["height"], i.get("rotation", 0)
        return imaging.dims(t["hw"])

    COMMANDS = {"unpair": proto.CMD_UNPAIR, "reboot": proto.CMD_REBOOT, "identify": proto.CMD_IDENTIFY,
                "scan": proto.CMD_SCAN}
    LABELS = {"unpair": "unpair", "reboot": "reboot", "identify": "identify", "scan": "scan for the best AP"}

    def command(self, mac, cmd, args=None):
        """Tag commands. Queued: unpair, reboot, identify, scan, set_mac {mac}, rf_wake {on}, redraw {icons}, measure.
        Immediate: forget,
        cancel_image. Returns the queue item (or None)."""
        args = args or {}
        with self.lock:
            t = self.tag(mac)
            if t is None:
                raise KeyError(mac)
            if cmd == "forget":
                self._forget(t)
                return None
            if cmd == "cancel_image":
                for it in [it for it in t.get("queue") or [] if it["kind"] in DATA_KINDS]:
                    self.cancel_item(mac, it["id"])
                return None
            if t["state"] != "paired":
                raise ValueError("tag is not paired")
            if cmd in self.COMMANDS:
                item = {"kind": "command", "name": cmd, "label": self.LABELS[cmd],
                        "bytes": bytes([self.COMMANDS[cmd]]).hex(), "oneshot": cmd in cmdqueue.ONESHOT}
                fa = args.get("forget_after") if cmd == "unpair" else None
                if fa not in (None, "confirmed", "sent"):
                    raise ValueError("forget_after: 'confirmed' (when the tag confirms the unpair) or 'sent' "
                                     "(also after %d check-in intervals without a confirmation)" % FORGET_WAIT_INTERVALS)
                if fa:
                    item["args"] = {"forget_after": fa}
                    item["label"] = "unpair, then forget"
            elif cmd == "set_mac":
                if t.get("caps") is None:
                    raise ValueError("changing the MAC needs tag firmware 0010 or later (it reports capabilities)")
                if t.get("mac_change"):
                    raise ValueError("a MAC change to %s is already pending" % t["mac_change"]["to"])
                new = tagmodel.validate_new_mac(args.get("mac"), mac, list(self.state["tags"]) + list(self.ap_cfg))
                item = {"kind": "command", "name": "set_mac", "label": "change MAC to %s" % new, "args": {"mac": new},
                        "bytes": (bytes([proto.CMD_SET_MAC]) + proto.mac_bytes(new)).hex(), "oneshot": True}
            elif cmd == "rf_wake":
                if not (t.get("caps") or 0) & proto.CAP_RF_WAKE:
                    raise ValueError("this tag does not report RF wake support")
                on = bool(args.get("on"))
                item = {"kind": "command", "name": "rf_wake", "label": "RF wake %s" % ("on" if on else "off"),
                        "args": {"on": on}, "bytes": bytes([proto.CMD_RF_WAKE, 1 if on else 0]).hex()}
            elif cmd == "clean":
                rf = (t.get("info") or {}).get("refresh")
                if not rf or not rf["redraw_opts"]:
                    raise ValueError("this tag does not take refresh options in REDRAW (identify TLV 0F flags bit0)")
                shown = (t.get("inks_by_image") or {}).get(str(t.get("image_id")))
                mid = refresh.clearing_mode(rf, t.get("temp"), shown)
                opts = refresh.options([mid], t.get("clear_after") or 0)
                item = {"kind": "command", "name": "clean", "label": "clean the display (%s)" % refresh.describe(rf, [mid]),
                        "bytes": (bytes([proto.CMD_REDRAW, 0]) + opts).hex()}
            elif cmd == "led":
                info = (t.get("info") or {}).get("led")
                if not info:
                    raise ValueError("this tag reports no LED it can drive (identify TLV 11)")
                flashes = led.normalise(info, args.get("flashes") or [])
                secs = args.get("seconds")
                if secs is not None and (not isinstance(secs, (int, float)) or secs <= 0):
                    raise ValueError("seconds: a number above 0, or null for until stopped")
                press = bool(args.get("until_press", True))
                item = {"kind": "command", "name": "led", "label": led.label(flashes, secs),
                        "args": {"flashes": flashes, "seconds": secs, "until_press": press},
                        "bytes": led.encode(flashes, secs, press).hex()}
                # pending until the tag acknowledges this very command: its time runs from then (_led_acked)
                t["led"] = {"flashes": flashes, "seconds": secs, "until_press": press, "set_at": time.time(),
                            "until": None, "active": bool(flashes), "pending": True}
            elif cmd == "use_ap":  # move the tag to this AP (no scan for the tag); tests and the weak-AP rule
                ap = args.get("ap")
                link = self.links.get(ap)
                if not link or not link.up:
                    raise ValueError("unknown or offline AP %r" % ap)
                item = {"kind": "command", "name": "use_ap", "label": "move to AP %s" % self.ap_name(ap), "args": {"ap": ap},
                        "bytes": (bytes([proto.CMD_USE_AP]) + link.mac + bytes([self._ap_channel(ap)])).hex()}
            elif cmd == "diag":
                if not proto.supports(t, "diag"):
                    raise ValueError("this tag has no diagnostics screen (identify feature bit 11)")
                secs = int(args.get("seconds") or 0)
                if not 0 <= secs <= 3600:
                    raise ValueError("seconds: 0..3600")
                item = {"kind": "command", "name": "diag", "label": "show diagnostics" + (" for %d s" % secs if secs else ""),
                        "bytes": (bytes([proto.CMD_DIAG]) + (struct.pack("<H", secs) if secs else b"")).hex()}
            elif cmd == "boot_update":
                bl = (t.get("info") or {}).get("bootloader") or {}
                if not proto.supports(t, "boot_update"):
                    raise ValueError("this tag does not report a bootloader update (identify feature bit 10)")
                if bl.get("state") not in (1, 3):
                    raise ValueError("the tag reports its bootloader as %s: no update to do" % bl.get("state_text", "unknown"))
                # test_halt (1-3): firmware built with BOOT_TEST stops the update there, for a power-cut test; others
                # ignore it
                halt = int(args.get("test_halt") or 0)
                if not 0 <= halt <= 3:
                    raise ValueError("test_halt: 0..3")
                item = {"kind": "command", "name": "boot_update", "label": "update the bootloader to %s%s" % (
                    bl.get("version"), " (test: stop at %d)" % halt if halt else ""),
                        "bytes": (bytes([proto.CMD_BOOT_UPDATE]) + (bytes([halt]) if halt else b"")).hex()}
            elif cmd == "segments":
                lay = (t.get("info") or {}).get("segments")
                if not proto.supports(t, "segments") or not lay:
                    raise ValueError("this tag has no segmented display (identify feature bit 14, TLV 17)")
                keep, digits, mask = segments.normalise(lay, args)
                cid = self._new_image_id()
                item = {"kind": "command", "name": "segments", "label": segments.label(keep), "args": keep,
                        "content_id": cid, "bytes": segments.encode(cid, digits, mask).hex()}
                # newer content replaces content that has not gone out yet
                for old in [it for it in t.get("queue") or [] if it["name"] == "segments" and it.get("seq") is None]:
                    cmdqueue.remove(t, old["id"])
            elif cmd == "storage":
                if not proto.supports(t, "storage"):
                    raise ValueError("this tag does not report storage mode (identify feature bit 9)")
                # acknowledged before the tag acts on it: the record goes at the acknowledgement (_command_done)
                item = {"kind": "command", "name": "storage", "label": "storage mode",
                        "bytes": bytes([proto.CMD_STORAGE]).hex()}
            elif cmd == "measure":
                if not proto.supports(t, "measure"):
                    raise ValueError("this tag does not report measuring on request (identify feature bit 8)")
                item = {"kind": "command", "name": "measure", "label": "measure the battery",
                        "bytes": bytes([proto.CMD_MEASURE]).hex()}
            elif cmd == "redraw":
                if not proto.supports(t, "redraw"):
                    raise ValueError("this tag does not report redraw (ZBS243: firmware 0017 or later)")
                icons = args.get("icons") or []
                if not isinstance(icons, list) or not all(isinstance(i, str) for i in icons):
                    raise ValueError("icons must be a list of names (%s)" % ", ".join(REDRAW_ICONS))
                bad = [i for i in icons if i not in REDRAW_ICONS]
                if bad:
                    raise ValueError("unknown icon %r (known: %s)" % (bad[0], ", ".join(REDRAW_ICONS)))
                mask = sum(REDRAW_ICONS[i] for i in set(icons))
                item = {"kind": "command", "name": "redraw", "args": {"icons": sorted(set(icons))},
                        "label": "redraw" + (" with " + " and ".join(sorted(set(icons))) + " icon" + ("s" if len(set(icons)) > 1 else "") if icons else ""),
                        "bytes": bytes([proto.CMD_REDRAW, mask]).hex()}
            else:
                raise ValueError("unknown command %r" % cmd)
            item = self._enqueue(t, item)
            if (item.get("args") or {}).get("forget_after"):
                wait = max(FORGET_WAIT_MIN, FORGET_WAIT_INTERVALS * max(self.effective_interval(t), t.get("reported_interval") or 0))
                t["forget_pending"] = {"item": item["id"], "mode": item["args"]["forget_after"], "queued": time.time(),
                                       "until": time.time() + (wait if item["args"]["forget_after"] == "sent" else FORGET_CONFIRM_MAX)}
            if cmd == "led":
                t["led"]["item"] = item["id"]
            if cmd == "set_mac" and not t.get("mac_change"):
                # register the new MAC at every AP now, same key, fresh counter: both MACs valid until the move
                t["mac_change"] = {"to": item["args"]["mac"], "queued": time.time(), "item": item["id"],
                                   "sent": None}
                self._push_tag(t, mac=item["args"]["mac"], ctr=0)
            self.event(mac, "%s queued" % item["label"], kind="queue")
            self._save()
            return item

    # ---- the label block (model code from the label, a short type name): command 17 LABEL, write-once on the tag
    def set_label(self, mac, model, type_name=""):
        """Queue LABEL: stage the label block (UICR 0x60) and write it. Returns what was decoded from the model code."""
        import m3types
        import zlib
        with self.lock:
            t = self._paired(mac)
            if not proto.supports(t, "label"):
                raise ValueError("this tag can't keep a label (identify feature bit 12: nRF52811 firmware with the setup wizard)")
            have = ((t.get("info") or {}).get("model") or {}).get("model")
            if have:
                raise ValueError("this tag has its label info already (%s): it is written once" % have)
            dec = m3types.decode_model(model)
            if dec.get("error"):
                raise ValueError(dec["error"])
            name = (type_name or "").strip()
            if len(name) > 16 or any(not 32 <= ord(ch) < 127 for ch in name):
                raise ValueError("the type name: at most 16 plain characters (A-Z, 0-9, space, punctuation)")
            blk = m3types.label_block(dec["model"], name)
            staged = bytearray(b"\xff" * 128)
            staged[m3types.LABEL_ADDR:m3types.LABEL_ADDR + 32] = blk
            step = t.get("label_step", 0)
            items = []
            for off in (0, 16):
                step = (step + 1) & 0xFF
                items.append(bytes([proto.CMD_LABEL, 0x07, step, m3types.LABEL_ADDR + off]) + blk[off:off + 16])
            step = (step + 1) & 0xFF
            items.append(bytes([proto.CMD_LABEL, 0x08, step]) + struct.pack("<I", zlib.crc32(bytes(staged)) & 0xFFFFFFFF))
            t["label_step"] = step
            for i, b in enumerate(items):
                self._enqueue(t, {"kind": "command", "name": "label", "args": {"model": dec["model"], "type_name": name},
                                  "label": "label info: %s" % ("write " + dec["model"] if i == 2 else "stage part %d" % (i + 1)),
                                  "bytes": b.hex()})
            self.event(mac, "label info queued: %s (%s)%s" % (dec["model"], dec["text"], ", " + name if name else ""), kind="queue")
            self._save()
            return dec

    def _label_result(self, t, st):
        """CHECKIN TLV 0B outside setup mode: the result of a LABEL step."""
        import m3setup
        if st["op"] != 0x08:
            if st["state"] == 2:
                self.event(t["mac"], "label info refused: %s" % m3setup.ERRORS.get(st["err"], st["err"]), kind="tag", level="warn")
            return
        if st["state"] == 1:
            self.event(t["mac"], "label info written to the tag", kind="tag")
        elif st["state"] == 2:
            self.event(t["mac"], "label info NOT written: %s" % m3setup.ERRORS.get(st["err"], "error %d" % st["err"]),
                       kind="tag", level="warn")

    def _forget(self, t):
        """Drop a tag's record, and its entries at every AP (both MACs during a MAC change)."""
        mac = t["mac"]
        self.state["tags"].pop(mac, None)
        t["state"] = "forgotten"  # a caller still holding the record must not push anything for it any more
        t["queue"] = []
        self.accepts.pop(mac, None)
        self.progress.pop(mac, None)
        self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(mac))
        mc = t.get("mac_change")
        if mc:
            self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(mc["to"]))
        self.event(mac, "forgotten", kind="tag")
        self.bus.publish("tag_removed", {"mac": mac})
        self._save()

    def cancel_item(self, mac, item_id):
        with self.lock:
            t = self.tag(mac)
            if t is None:
                raise KeyError(mac)
            h = cmdqueue.head(t)
            it = cmdqueue.remove(t, item_id)
            if it is None:
                raise KeyError(item_id)
            if it["kind"] in DATA_KINDS and it.get("seq") is not None:
                self._release_image(it["image_id"])
                self.progress.pop(mac, None)
                t.pop("refreshing", None)
            if it["name"] == "set_mac" and (t.get("mac_change") or {}).get("item") == it["id"]:
                self._send_all(aplink.M_TAG_DEL, proto.mac_bytes(t["mac_change"]["to"]))
                t.pop("mac_change", None)
            if (t.get("forget_pending") or {}).get("item") == it["id"]:
                t.pop("forget_pending", None)
            if h is it:
                self._advance(t)
            self.event(mac, "%s cancelled%s" % (it.get("label", it["name"]),
                                               " (it may already have reached the tag)" if it.get("seq") else ""),
                       kind="queue")
            self._save()
            return it

    # ---- APs (web UI)
    def ap_candidates(self):
        """USB-attached APs that are not registered yet (or registered under another port)."""
        busy = set()
        for c in self.ap_cfg.values():
            try:
                busy.add(aplink.normalize_target(c.get("target")))
            except ValueError:
                pass
        out = []
        for port in aplink.usb_ports():
            if any(b.startswith("serial:") and aplink.same_port(b[7:], port) for b in busy):
                continue
            try:
                i = aplink.usb_config_get(port, timeout=1.5)
            except Exception as e:  # noqa: BLE001 - not an OEPL2 AP (or busy)
                out.append({"port": port, "error": str(e)})
                continue
            out.append({"port": port, "mac": i["mac"][::-1].hex(), "chip": i["chip"], "fw": i["fw"],
                        "registered": i["mac"][::-1].hex() in self.ap_cfg})
        return out

    def _register_ap(self, mac, target, psk, name):
        with self.lock:
            if mac in self.links:  # re-adding a known AP (new key or path): restart its link
                self.links.pop(mac).stop()
            aps = self._read_aps()
            old = aps.get(mac, {})
            if not old:
                self._scan_on_ready.add(mac)
            aps[mac] = {"name": name or old.get("name", ""), "target": target, "psk": psk.hex()}
            for k in ("alias", "rf_enabled", "tx_power"):
                if k in old:
                    aps[mac][k] = old[k]
            self._write_aps(aps)
            ch = self._ap_channel(mac)
            self.ap_cfg.pop(mac, None)
            self._load_aps()
            self.event(None, "AP %s added (%s) on %s, channel %d" % (mac, name or "-", target, ch), kind="ap")
            return {"mac": mac, "channel": ch}

    # ---- channel measurement (OEPL2_Protocol spec/12) ------------------------------------------------------------
    def ap_tag_count(self, mac):
        return sum(1 for t in self.state["tags"].values() if t.get("ap") == mac and t["state"] == "paired")

    def start_scan(self, mac, channels=None, per_channel_ms=None, auto=False, rounds=None):
        """Ask an AP to measure channels (all 16 by default). With tags the AP keeps them served (20 ms visits,
        1 s apart), so it measures less per channel. auto: choose the quietest channel afterwards (only while the AP
        has no tags and its channel isn't set by hand)."""
        with self.lock:
            link = self.links.get(mac)
            if not link or not link.up:
                raise ValueError("the AP is not connected")
            if (link.fw or 0) < aplink.AP_FW_SCAN:
                raise ValueError("this AP's firmware can't measure channels (needs %04X or later)" % aplink.AP_FW_SCAN)
            chans = sorted(set(int(c) for c in (channels or chanscan.ALL_CHANNELS)))
            if not chans or any(c not in chanscan.ALL_CHANNELS for c in chans):
                raise ValueError("channels are 11..26")
            tags = self.ap_tag_count(mac)
            if per_channel_ms is None:
                per_channel_ms = 1000 if tags else 2000
            per_channel_ms = max(100, min(10000, int(per_channel_ms)))
            slice_ms, gap = (20, 1000) if tags else (100, 0)
            mask = sum(1 << c for c in chans)
            link.send(aplink.M_SCAN, struct.pack("<IHBH", mask, per_channel_ms, slice_ms, gap))
            visits = per_channel_ms / slice_ms
            expect = len(chans) * (per_channel_ms + visits * gap) / 1000
            self.scans[mac] = {"state": "running", "started": time.time(), "channels": chans, "per_channel_ms":
                               per_channel_ms, "expected_s": round(expect), "auto": auto, "tags": tags,
                               "results": {}, "recommendation": None, "applied": None,
                               "rounds_left": (3 if auto and not tags else 0) if rounds is None else rounds}
            self.event(None, "AP %s: measuring %d channels (about %d s)" % (self.ap_name(mac), len(chans), expect),
                       kind="ap")
            return self.scan_view(mac)

    def stop_scan(self, mac):
        with self.lock:
            s = self.scans.get(mac)
            link = self.links.get(mac)
            if link and link.up:
                link.send(aplink.M_SCAN, struct.pack("<IHBH", 0, 0, 0, 0))
            if s and s["state"] == "running":
                s["state"] = "stopped"
            return self.scan_view(mac)

    def _scan_result(self, mac, p):
        s = self.scans.get(mac)
        r = chanscan.parse(p)
        if not r or not s:
            return
        s["results"][r["channel"]] = r
        s["last_result"] = time.time()
        if r["last"] or r["stopped"]:
            # the recommendation first, then "done": a reader (the web UI, _scan_watch) that sees "done" sees it too
            self._scan_done(mac, s)
            s["state"] = "stopped" if r["stopped"] else "done"

    def scan_summary(self, mac):
        return chanscan.summarize((self.state.get("scan_history") or {}).get(mac) or {})

    def _scan_done(self, mac, s):
        hist = self.state.setdefault("scan_history", {}).setdefault(mac, {})
        chanscan.remember(hist, s["results"], time.time())
        self._save()
        rec = chanscan.recommend(s["results"], self.state["ap_channels"], mac, self.scan_summary(mac))
        s["recommendation"] = rec
        cur = self.state["ap_channels"].get(mac)
        if not rec:
            return
        if s["auto"] and s.get("rounds_left"):  # a new AP: the usable channels a few more times before it settles
            s["next_round"] = time.time() + self.scan_round_s
            return
        self.event(None, "AP %s: channels measured; quietest free channel %d (%s)" % (self.ap_name(mac), rec["channel"],
                                                                                    rec["why"]), kind="ap")
        fixed = (self.state.get("ap_channel_fixed") or {}).get(mac)
        if s["auto"] and not fixed and rec["channel"] != cur and self.ap_tag_count(mac) == 0 and mac in self.ap_cfg:
            self.set_ap(mac, channel=rec["channel"], by_hand=False)
            s["applied"] = rec["channel"]

    def _scan_watch(self, now):
        """A scan that never answers: an AP without channel measurement, or one that lost its link. And the next
        round of a new AP's measurement."""
        for mac, s in list(self.scans.items()):
            if s["state"] == "done" and s.get("next_round") and now >= s["next_round"]:
                link = self.links.get(mac)
                left = s["rounds_left"] - 1
                if link and link.up and self.ap_tag_count(mac) == 0:
                    try:
                        self.start_scan(mac, channels=list(proto.CHANNELS), auto=True, rounds=left)
                    except ValueError as e:  # the AP came back on firmware without scans: no more rounds
                        s["next_round"], s["error"] = None, str(e)
                else:
                    s["next_round"] = None  # tags came, or the link went: no more rounds, nothing moves
                continue
            if s["state"] != "running":
                continue
            last = s.get("last_result") or s["started"]
            # per channel: what we asked for, or the AP's slow pace when it serves tags (20 ms visits a second apart)
            per = max(s["expected_s"] / max(1, len(s["channels"])) * 3, s["per_channel_ms"] / 20 * 1.1) + 20
            if now - last > per:
                s["state"] = "failed"
                s["error"] = "the AP stopped reporting" if s["results"] else "no answer from the AP"
                if s["results"]:
                    self._scan_done(mac, s)

    def scan_view(self, mac):
        s = self.scans.get(mac)
        others = {m: c for m, c in self.state["ap_channels"].items() if m != mac}
        out = {"ap": mac, "channel": self.state["ap_channels"].get(mac), "choosable": list(proto.CHANNELS),
               "other_aps": {c: self.ap_name(m) for m, c in others.items()},
               "fixed": bool((self.state.get("ap_channel_fixed") or {}).get(mac)),
               "groups": [{"key": k, "label": lbl} for k, lbl in chanscan.GROUPS] + [
                   {"key": "other", "label": "something else (Wi-Fi, Bluetooth, ...)"}]}
        if s:
            out.update({k: v for k, v in s.items() if k != "results"})
            out["results"] = [s["results"][c] for c in sorted(s["results"])]
        out["history"] = {str(c): v for c, v in self.scan_summary(mac).items()}
        return out

    def _target_in_use(self, target):
        for m, c in self.ap_cfg.items():
            try:
                if aplink.normalize_target(c.get("target")) == target:
                    return m
            except ValueError:
                pass
        return None

    def add_ap(self, port, name=""):
        """Provision a USB-attached AP (fresh link key), give it a free channel and start using it."""
        kind, path = aplink.parse_target(port)
        if kind != "serial":
            raise ValueError("provisioning needs the AP's USB port")
        psk = os.urandom(16)
        r = aplink.usb_config_set(path, psk=psk, name=name)
        if not r["ok"]:
            raise ValueError("the AP could not store its configuration")
        return self._register_ap(r["mac"][::-1].hex(), "serial:" + path, psk, name)

    def probe_ap(self, target):
        """What an AP at a path says before it has a session (CONFIG_GET): its MAC, whether it has a link key, and
        whether it can be claimed over this link now (OEPL2_Protocol spec/12 "Provisioning")."""
        target = aplink.normalize_target(target)
        try:
            i = aplink.config_get(target)
        except (OSError, TimeoutError, ConnectionError) as e:
            raise ValueError("no answer from %s: %s" % (target, e))
        return {"target": target, "mac": i["mac"][::-1].hex(), "has_psk": i["has_psk"], "claimable": i["claimable"],
                "fw": "%04x" % i["fw"] if i["fw"] else None, "chip": i["chip"]}

    def add_ap_manual(self, target, psk_hex="", name="", claim=False):
        """Add an AP by path: serial (/dev/...) or socket://host:port. With a link key (32 hex digits) the AP is
        only registered (its MAC is read from its HELLO); with claim, an AP without a key is claimed over this link
        (X25519); otherwise a USB AP is provisioned with a fresh key."""
        target = aplink.normalize_target(target)
        used = self._target_in_use(target)
        if used:
            raise ValueError("%s is already used by AP %s" % (target, used))
        psk_hex = (psk_hex or "").strip().lower().replace(" ", "")
        if psk_hex:
            try:
                psk = bytes.fromhex(psk_hex)
            except ValueError:
                psk = b""
            if len(psk) != 16:
                raise ValueError("a link key is 32 hex digits")
            mac = aplink.probe_hello(target)["mac"][::-1].hex()
            return self._register_ap(mac, target, psk, name)
        if claim:
            try:
                r = aplink.claim(target, name or None)
            except (OSError, TimeoutError, ConnectionError) as e:
                raise ValueError("claiming failed: %s" % e)
            mac = r["mac"][::-1].hex()
            self.event(None, "AP %s claimed over %s: link key set by key exchange" % (mac, target), kind="ap",
                       level="warn")
            return self._register_ap(mac, target, r["psk"], name)  # its first session stores the key in the AP
        if target.startswith("serial:"):
            return self.add_ap(target, name)
        raise ValueError("an AP behind TCP needs a link key: claim it over the network (right after switching it on), "
                         "or set it up on USB first and add it here with its link key")

    def set_ap(self, mac, alias=None, rf_enabled=None, target=None, tx_power=None, channel=None, by_hand=True,
               paused=None, share=False):
        """channel: one of proto.CHANNELS, set by hand (it stays), or "auto" (the coordinator chooses again after its
        next channel measurement). share: allow a channel another AP uses (more APs than channels)."""
        with self.lock:
            aps = self._read_aps()
            if mac not in aps:
                raise KeyError(mac)
            cfg = aps[mac]
            ch_changed = False
            if channel == "auto":
                (self.state.setdefault("ap_channel_fixed", {})).pop(mac, None)
                self._save()
                self.event(None, "AP %s: channel chosen automatically again" % self.ap_name(mac), kind="ap")
                channel = None
            if channel is not None:
                try:
                    channel = int(channel)
                except (TypeError, ValueError):
                    raise ValueError("a channel is a number")
                if channel not in proto.CHANNELS:
                    raise ValueError("channel must be one of %s" % ", ".join(map(str, proto.CHANNELS)))
                other = [self.ap_name(m) for m, c in self.state["ap_channels"].items() if c == channel and m != mac]
                if other and not share:
                    raise ValueError("channel %d is used by AP %s: every AP needs its own (or share it)" % (channel, other[0]))
                ch_changed = self.state["ap_channels"].get(mac) != channel
                self.state["ap_channels"][mac] = channel
                # a channel set by hand stays: no automatic choice for this AP afterwards
                self.state.setdefault("ap_channel_fixed", {})[mac] = bool(by_hand)
                self._save()
            if alias is not None:
                cfg["alias"] = str(alias).strip()[:40]
            if target is not None:
                nt = aplink.normalize_target(target)
                used = self._target_in_use(nt)
                if used and used != mac:
                    raise ValueError("%s is already used by AP %s" % (nt, used))
                if nt != cfg.get("target"):
                    cfg["target"] = nt
                    self.event(None, "AP %s moved to %s" % (self.ap_name(mac), nt), kind="ap")
            tx_changed = False
            if tx_power is not None:
                try:
                    tx_power = int(tx_power)
                except (TypeError, ValueError):
                    raise ValueError("TX power is a whole number of dBm")
                if not aplink.TX_POWER_MIN <= tx_power <= aplink.TX_POWER_MAX:
                    raise ValueError("TX power must be %d..%d dBm" % (aplink.TX_POWER_MIN, aplink.TX_POWER_MAX))
                tx_changed = tx_power != int(cfg.get("tx_power", aplink.TX_POWER_DEFAULT))
                cfg["tx_power"] = tx_power
            pause_changed = paused is not None and bool(paused) != bool(cfg.get("paused"))
            if paused is not None:
                cfg["paused"] = bool(paused)
            rf_changed = rf_enabled is not None and bool(rf_enabled) != cfg.get("rf_enabled", True)
            if rf_enabled is not None:
                cfg["rf_enabled"] = bool(rf_enabled)
            self._write_aps(aps)
            self.ap_cfg[mac] = cfg
            self._load_aps()  # reconnects when the path changed
            if tx_changed:
                link = self.links.get(mac)
                if link:
                    link.txpower = tx_power  # also for the next session
                    if link.up and (link.fw or 0) >= aplink.AP_FW_TXPOWER:
                        link.send(aplink.M_TX_POWER, struct.pack("b", tx_power))
                    elif link.up:
                        link.reconnect(0.5)  # older AP firmware takes it only with a new session
                self.event(None, "AP %s: TX power %d dBm" % (self.ap_name(mac), tx_power), kind="ap")
            if ch_changed:
                link = self.links.get(mac)
                if link:
                    link.channel = channel
                    if link.up:
                        link.reconnect(0.5)  # the channel goes with SESSION; its tags find it again by scanning
                self.event(None, "AP %s: channel %d" % (self.ap_name(mac), channel), kind="ap")
            if pause_changed:
                self.event(None, "AP %s: link %s" % (self.ap_name(mac), "PAUSED (no connection until resumed; its tags "
                           "move to another AP)" if cfg["paused"] else "resumed"), kind="ap",
                           level="warn" if cfg["paused"] else "info")
            if rf_changed:
                link = self.links.get(mac)
                if link and link.up:
                    self._send_rf(mac, link)
                self.event(None, "AP %s: radio %s" % (self.ap_name(mac), "on" if cfg["rf_enabled"] else
                                                      "OFF (it stops answering tags; they move to another AP)"),
                           kind="ap", level="info" if cfg["rf_enabled"] else "warn")
            return dict(cfg, psk=None)

    def release_ap(self, mac, timeout=6):
        """Let the AP go (spec/12 "Release"): it erases its link key and restarts, claimable by another coordinator
        for 10 minutes. Then it is removed here. ValueError when it can't (not connected, older firmware, refused):
        nothing is removed then."""
        link = self.links.get(mac)
        if not link or not link.up:
            raise ValueError("the AP must be connected to be released (or remove it without releasing)")
        if (link.fw or 0) < aplink.AP_FW_RELEASE:
            raise ValueError("releasing needs AP firmware %04x or later (it runs %04x): update it first, or remove it "
                             "without releasing" % (aplink.AP_FW_RELEASE, link.fw or 0))
        w = self._release_wait[mac] = {"done": threading.Event(), "status": None}
        try:
            link.send(aplink.M_RELEASE, aplink.RELEASE_BODY)
            if not w["done"].wait(timeout):
                raise ValueError("the AP did not confirm the release: it still has its key")
        finally:
            self._release_wait.pop(mac, None)
        if w["status"]:
            raise ValueError(aplink.RELEASE_STATUS.get(w["status"], "the release failed (%d)" % w["status"]))
        name = self.ap_name(mac)
        self.remove_ap(mac)
        self.event(None, "AP %s released: its link key is erased; another coordinator can claim it in the next 10 "
                   "minutes (Add access point, By path, no link key)" % name, kind="ap", level="warn")

    def remove_ap(self, mac):
        with self.lock:
            link = self.links.pop(mac, None)
            if link:
                link.stop()
            self.ap_cfg.pop(mac, None)
            self.state["ap_channels"].pop(mac, None)
            self.scans.pop(mac, None)  # (a measurement that was running: its results belong to no AP now)
            aps = self._read_aps()
            aps.pop(mac, None)
            self._write_aps(aps)
            self._save()
            self.event(None, "AP %s removed: its tags will scan for another one" % mac, kind="ap")

    def set_alias(self, mac, alias):
        with self.lock:
            t = self.tag(mac)
            t["alias"] = alias.strip()[:40]
            self._push_name(t)  # a tag with a name of its own gets the new one (spec/06)
            self._save()

    def _push_name(self, t):
        """Queue NAME with the coordinator's name for this tag (an earlier one not yet sent goes)."""
        if t["state"] != "paired" or t.get("setup") or not proto.supports(t, "name"):
            return
        n = proto.tag_name(t.get("alias"), (t.get("info") or {}).get("name_max")).encode("ascii")
        t["queue"] = [i for i in t.get("queue") or [] if not (i.get("name") == "name" and i.get("seq") is None)]
        self._enqueue(t, {"kind": "command", "name": "name", "bytes": (bytes([proto.CMD_NAME]) + n).hex(),
                          "label": "name on the tag: %s" % (n.decode() or "(none)")})

    def _name_on_identify(self, t, info):
        """The tag's name and ours after an identify: it gives us its name when we have none; ours wins otherwise."""
        if t["state"] != "paired" or t.get("setup") or not proto.supports(t, "name"):
            return
        theirs = info.get("name") or ""
        if not (t.get("alias") or "").strip():
            if theirs:
                t["alias"] = theirs
                self.event(t["mac"], "named %r, the name the tag keeps itself" % theirs, kind="tag")
        elif proto.tag_name(t["alias"], info.get("name_max")) != theirs:
            self._push_name(t)

    def set_interval(self, mac, secs):
        with self.lock:
            t = self.tag(mac)
            t["interval"] = max(5, min(MAX_INTERVAL, int(secs)))
            if t["state"] == "paired":
                self._push_cmd(t)
            self._save()

    def close(self):
        self._stop = True
        for l in self.links.values():
            l.stop()

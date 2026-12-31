# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""OEPL1 bridge, coordinator side: OEPL1 tags heard by the APs, and moving them to OEPL2 by an OEPL1 firmware update
(OEPL2_Protocol spec/13-oepl1-bridge.md). Separate from the OEPL2 engine on purpose, like the AP's oepl1.c:
the engine calls on_event / on_ready / expecting and the views; delete this module when no OEPL1 tags are left.

Off by default ("Show OEPL1 tags"). While off the APs only listen and nothing is kept or shown. While on, the
APs answer OEPL1 pings and check-ins with "no data" (so tags that lost their OEPL1 AP associate and say what they
are), the tags are listed, and a tag with an OEPL2 build for its board can be migrated.

Migration: a ZBS243 OEPL2 tag image of the matching build gets the OEPL1 board magic at 0x8B (the 8 bytes the OEPL2
build leaves blank); a Solum M3 (nRF52811) image goes out unchanged (OEPL1 M3 firmware checks only the MD5, so the
coordinator's nrf52811 image check is the guard). Its MD5 becomes the dataVer, and every AP offers it to that tag. The AP fetches it 4 KB block by block.
After the transfer the tag applies it and boots OEPL2 unpaired, keeping its MAC; the APs are told to expect its
JOIN_REQ even with pairing closed, and it shows up as a new tag to pair.
"""
import hashlib
import os
import struct
import time

import m3types
import proto

M_OEPL1_CFG, M_OEPL1_OFFER, M_OEPL1_DATA = 0x31, 0x32, 0x33
E_OEPL1, E_OEPL1_NEED, E_OEPL1_XFER = 0xAC, 0xB1, 0xB2
AP_FW_BRIDGE = 0x0305  # AP firmware that can answer OEPL1 tags

APPLY_GRACE_S = 120              # heard on OEPL1 this long after its transfer: the update did not take
APPLY_LOST_S = 24 * 3600         # applying this long without a sign on OEPL1 or OEPL2: lost
UNHEARD_DROP_S = 7 * 24 * 3600   # an OEPL1 tag not heard for a week leaves the list (unless a migration is in flight)
TYPES = {0xE5: "check-in", 0xE3: "short check-in", 0xED: "ping"}
HW = {0x00: '1.54" SSD', 0x01: '2.9" SSD', 0x02: '4.2" SSD', 0x03: '2.2" SSD', 0x04: '2.6" SSD', 0x11: '2.9" UC',
      0x12: '4.2" UC', 0x21: '2.9" freezer', 0x22: '2.7" UC', 0x25: '1.54" 200x200 BW', 0x27: '2.9" UC BW',
      # Gicisky / PICKSMART (Telink, not ZBS243: no OEPL2 build)
      0xB0: 'Gicisky 2.1" BW', 0xB1: 'Gicisky 2.1" BWR', 0xB2: 'Gicisky 2.9" BW', 0xB3: 'Gicisky 2.9" BWR',
      0xB4: 'Gicisky 4.2" BW', 0xB5: 'Gicisky 4.2" BWR', 0xB8: 'Gicisky 7.4" BW', 0xB9: 'Gicisky 7.4" BWR',
      # Solum M3 (nRF52811)
      0x2F: 'M3 4.3" BWR', 0x31: 'M3 2.2" BWR'}
# OEPL1 hwType -> the OEPL2 build that runs on it (subtype 0 boards; OEPL2_Protocol spec/13-oepl1-bridge.md)
BUILDS = {0x00: "M2_ZBS_16_SSDVAR_152_BWR", 0x01: "M2_ZBS_29_SSDVAR_BWR", 0x02: "M2_ZBS_42_SSDVAR_BWR",
          0x03: "M2_ZBS_22_SSDVAR_BWR", 0x04: "M2_ZBS_26_SSDVAR_BWR", 0x12: "M2_ZBS_42_UCVAR_BWR", 0x22: "M2_ZBS_27_UCVAR_BWR"}
# Solum M3 (nRF52811): one OEPL2 build for every M3 size (the tag reads its type from the UICR). Only types tested
# on a display are listed; the M3 firmware knows more (2F tested; 31 at the nRF session's request)
NRF_BUILDS = {0x2F: "M3_UNIVERSAL", 0x31: "M3_UNIVERSAL", 0x37: "M3_UNIVERSAL"}  # 37: the 11.6", first migrated 2026-12-29
# the name a build carries in its image marker and identify TLV 0B (the board's HW_STRING), where it differs from the
# Makefile's BUILD name: release files and the firmware library go by the marker name
MARKER_NAMES = {"M2_ZBS_16_SSDVAR_152_BWR": "16SSDVAR_152BWR", "M2_ZBS_16_SSDVAR2_152_BWR": "16SSDVAR2_152BWR"}
# OEPL1 hwTypes whose boards come in variants the OEPL1 firmware doesn't tell apart: the user picks the build when
# migrating (the first is the default). A wrong pick shows a shifted or garbled picture and may need a flash by jig.
VARIANTS = {0x00: [("M2_ZBS_16_SSDVAR_152_BWR", 'standard 1.54" (most tags)'),
                   ("M2_ZBS_16_SSDVAR2_152_BWR", '1.54" with the picture 8 pixels off (SSDVAR2 panels)')]}


def choices(hw):
    """[(build, label)] that can be chosen for an OEPL1 hwType when migrating; [] if none."""
    if hw in VARIANTS:
        return VARIANTS[hw]
    b, _ = target(hw)
    return [(b, b)] if b else []


def marker_build(build):
    return MARKER_NAMES.get(build, build)
MAGIC_BASE = 0xDEADD0D0BEEFCAFE
MAGIC_AT = 0x8B
WAKE_FW_REFUSED = 0xE0  # the tag refused the image (board magic): the OEPL1 "failed update" wake reason
CHECKIN_MIN = 5         # minutes between check-ins of OEPL1 tags we answer (a migration starts at the next one)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def patch_image(blob, hw, subtype=0):
    """The OEPL2 image with the OEPL1 board magic at 0x8B; refuses an image without the blank there."""
    if len(blob) > 0xF000:
        raise ValueError("image too large for an OEPL1 update (%d bytes)" % len(blob))
    if blob[MAGIC_AT:MAGIC_AT + 8] != bytes(8):
        raise ValueError("this OEPL2 image has no blank board magic at 0x8B (tag firmware before 0011)")
    magic = struct.pack("<Q", (MAGIC_BASE + hw + 256 * subtype) & 0xFFFFFFFFFFFFFFFF)
    return blob[:MAGIC_AT] + magic + blob[MAGIC_AT + 8:]


def build_path(build, datadir=None):
    """Where the OEPL2 image for a build is: ZBS243 builds from tag/build, M3 images in <data>/firmware/tag/."""
    if build in NRF_BUILDS.values():
        return os.path.join(datadir or os.path.join(REPO, "data"), "firmware", "tag", build + ".bin")
    return os.path.join(REPO, "tag", "build", "main_" + build, "fw.bin")


def target(hw):
    """(build, chip) of the OEPL2 firmware for an OEPL1 hwType, or (None, None)."""
    if hw in BUILDS:
        return BUILDS[hw], "zbs243"
    if hw in NRF_BUILDS:
        return NRF_BUILDS[hw], "nrf52811"
    return None, None


def migration_image(raw, hw, build, chip):
    """(image to send, parsed marker). ZBS243: patched with the board magic; nrf52811: checked, sent as it is."""
    fw = proto.parse_fw(raw, chip)
    if fw["build"] != marker_build(build):
        raise ValueError("the image for %s says it is %s" % (build, fw["build"]))
    return (patch_image(raw, hw) if chip == "zbs243" else raw), fw


class Bridge:
    def __init__(self, coord):
        self.c = coord
        self.blobs = {}  # image id -> patched image

    # ---- state
    @property
    def enabled(self):
        return bool(self.c.state.get("oepl1_enabled"))

    def recs(self):
        return self.c.state.setdefault("oepl1", {})

    def set_enabled(self, on):
        self.c.state["oepl1_enabled"] = bool(on)
        if not on:
            for mac, r in self.recs().items():
                if r.get("migration", {}).get("state") in ("offered", "transferring"):
                    self.cancel(mac, quiet=True)
        self.c._save()
        self.send_cfg()
        self.c.event(None, "OEPL1 tags %s" % ("shown: the APs answer them, migration possible" if on else
                                               "hidden: the APs only listen"), kind="oepl1")

    def capable(self, link):
        return (link.fw or 0) >= AP_FW_BRIDGE

    def send_cfg(self, links=None):
        for l in links if links is not None else self.c._up_links():
            if self.capable(l):
                l.send(M_OEPL1_CFG, bytes([1 if self.enabled else 0]) + struct.pack("<H", CHECKIN_MIN))

    def _blob(self, mac, m):
        """The image of a migration; rebuilt from the library after a coordinator restart (blobs live in memory).
        It must come out byte-identical (same MD5 = the dataVer the tag and the APs know), else the offer is stale."""
        iid = m.get("image_id")
        if iid in self.blobs:
            return self.blobs[iid]
        r = self.recs().get(mac) or {}
        path = self.c.tag_image_path(m.get("build"))
        if not path or "hw" not in r:
            return None
        try:
            with open(path, "rb") as f:
                blob, _ = migration_image(f.read(), r["hw"], m["build"], target(r["hw"])[1])
        except (OSError, ValueError):
            return None
        if hashlib.md5(blob).digest()[:8].hex() != m.get("ver"):
            return None
        self.blobs[iid] = blob
        return blob

    def on_ready(self, link):
        self.send_cfg([link])
        for mac, r in self.recs().items():
            m = r.get("migration") or {}
            if m.get("state") in ("offered", "transferring"):
                if self._blob(mac, m) is not None:
                    self._offer(mac, m, [link])
                    self._expect(mac, m, [link])
                else:
                    m.update(state="cancelled", error="its OEPL2 image is gone from the library: migrate again")
            elif m.get("state") in ("applying", "lost"):
                self._expect(mac, m, [link])

    # ---- AP events
    def on_event(self, link, et, p):
        if et == E_OEPL1:
            self._heard(link.mac[::-1].hex(), p)
        elif et == E_OEPL1_NEED:
            mac, iid, block = proto.mac_str(p[:8]), struct.unpack("<I", p[8:12])[0], p[12]
            m0 = (self.recs().get(mac) or {}).get("migration") or {}
            blob = self._blob(mac, m0) if m0.get("image_id") == iid else None
            if blob is None:
                self.c.event(mac, "OEPL1 tag %s: AP %s asked for block %d of image %d, which is not on offer (any more)" % (
                    mac, self.c.ap_name(link.mac[::-1].hex()), block, iid), kind="oepl1", level="warn")
                return
            m = (self.recs().get(mac) or {}).get("migration") or {}
            if block not in m.setdefault("fetched", []):  # once per block: the first sign the tag took the offer
                m["fetched"].append(block)
                if len(m["fetched"]) == 1:
                    self.c.event(mac, "OEPL1 tag %s took the offer: AP %s fetches its blocks" % (
                        mac, self.c.ap_name(link.mac[::-1].hex())), kind="oepl1")
            data = blob[block * 4096:(block + 1) * 4096]
            for off in range(0, len(data), 1024):
                link.send(M_OEPL1_DATA, struct.pack("<IBH", iid, block, off) + data[off:off + 1024])
        elif et == E_OEPL1_XFER:
            mac, kind, block, parts, frames = proto.mac_str(p[:8]), p[8], p[9], p[10], p[11]
            r = self.recs().get(mac)
            m = (r or {}).get("migration")
            if not m:
                return
            if kind == 0:
                m["state"] = "transferring"
                m["blocks_done"] = max(m.get("blocks_done", 0), block + 1)
                m["frames"] = m.get("frames", 0) + frames
                m.setdefault("started", time.time())
            elif kind == 1:
                m.update(state="applying", transferred=time.time())
                self.c.event(mac, "OEPL1 tag %s: OEPL2 firmware transferred (%.0f s); it applies it and boots OEPL2 "
                                  "(unpaired, unless it still has an OEPL2 key)" % (mac, time.time() - m.get("started", m["queued"])),
                             kind="oepl1")
                self.c._save()
            elif kind == 2:
                m["refusals"] = m.get("refusals", 0) + 1
                if m["refusals"] in (1, 10, 100):
                    self.c.event(mac, "OEPL1 tag %s: AP %s turned down its block request %d time%s (busy with another "
                                      "transfer, or a request for an image it doesn't hold)" % (
                                          mac, self.c.ap_name(link.mac[::-1].hex()), m["refusals"],
                                          "" if m["refusals"] == 1 else "s"), kind="oepl1", level="warn")

    def _heard(self, ap, p):
        if not self.enabled or len(p) < 12:
            return
        mac, typ, rssi, lqi, ch = proto.mac_str(p[:8]), p[8], struct.unpack("b", p[9:10])[0], p[10], p[11]
        # (a MAC we know as an OEPL2 tag is listed too: someone put OEPL1 firmware back on it)
        recs = self.recs()
        new = mac not in recs
        rec = recs.setdefault(mac, {"mac": mac, "first_seen": time.time()})
        rec.update({"last_seen": time.time(), "ap": ap, "channel": ch, "rssi": rssi, "lqi": lqi,
                    "last_type": TYPES.get(typ, "%02x" % typ)})
        body = p[12:]
        if typ == 0xE5 and len(body) >= 13:  # AvailDataReq: checksum lqi rssi temp batt(2) hw wake caps ver(2) ch mode
            batt, hw, wake, caps, ver = struct.unpack("<HBBBH", body[4:11])
            rec.update({"battery_mv": batt, "hw": hw, "hw_name": HW.get(hw, "%02x" % hw), "wake": wake, "caps": caps,
                        "fw": ver, "tag_channel": body[11]})
            m = rec.get("migration")
            if m and (m.get("state") == "lost" or (m.get("state") == "applying" and wake != WAKE_FW_REFUSED and
                                                    time.time() - m.get("transferred", 0) > APPLY_GRACE_S)):
                m.update(state="failed", error="it came back on OEPL1 (fw %04x): the update did not take, for example "
                                               "power lost while applying. Migrate again" % ver)
                self._withdraw(mac)
                self.c.event(mac, "OEPL1 tag %s is still on OEPL1 after its update: the migration failed" % mac,
                             kind="oepl1", level="warn")
            if wake == WAKE_FW_REFUSED and m and m.get("state") in ("transferring", "applying"):
                m.update(state="refused", error="the tag refused the image (board check): probably a board variant "
                                                "without an OEPL2 build yet")
                self._withdraw(mac)
                self.c.event(mac, "OEPL1 tag %s refused the OEPL2 image (board variant)" % mac, kind="oepl1",
                             level="warn")
        if new or typ == 0xE5:
            self.c.event(None, "OEPL1 tag %s heard on ch %d via AP %s (%s, %d dBm)%s" % (
                mac, ch, self.c.ap_name(ap), rec["last_type"], rssi,
                (": %s, fw %04x, %d mV" % (rec["hw_name"], rec["fw"], rec["battery_mv"])) if "hw" in rec else ""),
                kind="oepl1", details=dict(rec))
            self.c._save()

    # ---- migration
    def check(self, mac, build=None):
        """(build, None) if the tag can be migrated now (to `build`, default its board's first choice), else (None, reason)."""
        r = self.recs().get(mac)
        if not r:
            return None, "unknown OEPL1 tag"
        if "hw" not in r:
            return None, "the tag has not said what it is yet (it needs a full check-in)"
        ch = [c[0] for c in choices(r["hw"])]
        if not ch:
            return None, "no OEPL2 build for this board (%s) yet" % r.get("hw_name")
        if build and build not in ch:
            return None, "%s is not a build for this board (%s); choose one of %s" % (build, r.get("hw_name"), ", ".join(ch))
        b = build or ch[0]
        if not self.c.tag_image_path(b):
            return None, ("the OEPL2 firmware for %s is not in the firmware library: check the firmware sources "
                          "(Settings), or upload it" % b)
        # no battery gate: OEPL1 firmware does not use the SoC battery gauge and its reading is not reliable.
        # The UI shows the value with that caveat.
        if not any(self.capable(l) for l in self.c._up_links()):
            return None, "no AP with the OEPL1 bridge (AP firmware 0305 or later) is connected"
        return b, None

    def migrate(self, mac, build=None):
        if not self.enabled:
            raise ValueError("switch on 'Show OEPL1 tags' first")
        build, why = self.check(mac, build)
        if not build:
            raise ValueError(why)
        r = self.recs()[mac]
        with open(self.c.tag_image_path(build), "rb") as f:
            raw = f.read()
        blob, fw = migration_image(raw, r["hw"], build, target(r["hw"])[1])
        iid = self.c._new_image_id()
        self.blobs[iid] = blob
        md5 = hashlib.md5(blob).digest()
        m = r["migration"] = {"state": "offered", "build": build, "fw": "%04x" % fw["version"], "image_id": iid,
                              "size": len(blob), "ver": md5[:8].hex(), "blocks": (len(blob) + 4095) // 4096,
                              "blocks_done": 0, "queued": time.time()}
        self._offer(mac, m)
        self._expect(mac, m)
        self.c.event(mac, "OEPL1 tag %s: offering OEPL2 %s %s (%d bytes) at its next check-in" % (
            mac, build, m["fw"], len(blob)), kind="oepl1")
        self.c._save()
        return m

    def expected_macs(self, mac, m):
        """The MACs the tag may ask to join with on OEPL2: its own, and for an M3 the MACs of the type suffixes that share
        its suffix's first byte (OEPL2 firmware can pick another suffix for the same size: 11.6" BA90 -> BA9B)."""
        out = [mac]
        if m.get("build") == "M3_UNIVERSAL" and len(mac) == 16:
            uid = bytes.fromhex(mac[4:12])[::-1]
            hi = int(mac[12:14], 16)
            for _, sfxs in m3types.STYPES.values():
                for sfx in sfxs:
                    if sfx >> 8 == hi:
                        cand = ("0000" + m3types.fw_mac(uid, sfx)).lower()
                        if cand not in out:
                            out.append(cand)
        return out

    def _expect(self, mac, m, links=None):
        """Let the APs answer its OEPL2 JOIN_REQ even with pairing closed (they let a tag with an entry ask to join).
        Sent again whenever an AP connects: an AP that restarted has forgotten it."""
        for x in self.expected_macs(mac, m):
            for l in links if links is not None else self.c._up_links():
                l.send(0x26, proto.mac_bytes(x) + b"\x00")  # M_JOIN_SET mode 0 (wait)

    def _offer(self, mac, m, links=None):
        msg = proto.mac_bytes(mac) + struct.pack("<II", m["image_id"], m["size"]) + bytes.fromhex(m["ver"])
        for l in links if links is not None else self.c._up_links():
            if self.capable(l):
                l.send(M_OEPL1_OFFER, msg)

    def _withdraw(self, mac):
        msg = proto.mac_bytes(mac) + struct.pack("<II", 0, 0) + bytes(8)
        for l in self.c._up_links():
            if self.capable(l):
                l.send(M_OEPL1_OFFER, msg)

    def cancel(self, mac, quiet=False):
        r = self.recs().get(mac)
        m = (r or {}).get("migration")
        if not m:
            raise KeyError(mac)
        self._withdraw(mac)
        self.blobs.pop(m.get("image_id"), None)
        if m["state"] in ("offered", "transferring"):
            m["state"] = "cancelled"
        if not quiet:
            self.c.event(mac, "OEPL1 tag %s: migration cancelled" % mac, kind="oepl1")
        self.c._save()

    def _match(self, mac):
        """The OEPL1 entry of a tag that now speaks OEPL2: the same MAC, or the same id bytes (the first 6 bytes) with a
        migration in flight: OEPL2 firmware can use another type suffix (the 11.6" M3: BA90 on OEPL1, BA9B on OEPL2)."""
        recs = self.recs()
        if mac in recs:
            return mac
        for k, r in recs.items():  # only the MACs it may take (an M3's other suffixes), not every MAC of its batch
            m = r.get("migration") or {}
            if k[:12] == mac[:12] and m.get("state") in ("offered", "transferring", "applying", "lost") \
                    and mac in self.expected_macs(k, m):
                return k
        return None

    def expecting(self, mac):
        """A JOIN_REQ from this MAC on OEPL2: one of our migrations? Then it is listed even with pairing closed."""
        r = self.recs().get(self._match(mac))
        m = (r or {}).get("migration")
        return r if m and m.get("state") in ("offered", "transferring", "applying", "lost") else None

    def joined(self, mac, paired=False):
        """The tag is on OEPL2 now (asked to join, or checked in with the key it kept): its OEPL1 entry goes."""
        k = self._match(mac)
        r = self.recs().pop(k, None) if k else None
        if r:
            m = r.get("migration") or {}
            self.blobs.pop(m.get("image_id"), None)
            self.c.event(mac, "%s: now running OEPL2%s%s, %s" % (
                "migrated from OEPL1" if m else "back from OEPL1", " (%s)" % m["build"] if m else "",
                " as %s (was %s)" % (mac, k) if k != mac else "",
                "paired with the OEPL2 key it kept" if paired else "waiting to be paired"), kind="oepl1")
        return r

    def _age(self):
        """Migrations that never came back become 'lost'; OEPL1 tags not heard for a week leave the list."""
        now, recs = time.time(), self.recs()
        for k, r in list(recs.items()):
            m = r.get("migration") or {}
            if m.get("state") == "applying" and now - m.get("transferred", now) > APPLY_LOST_S and \
                    r.get("last_seen", 0) < m.get("transferred", 0) + APPLY_GRACE_S:
                m.update(state="lost", error="not heard since its update, on OEPL1 or OEPL2: its battery may have died "
                                             "while it applied the update. Insert a fresh battery; if it doesn't come "
                                             "back, it needs a flasher")
                self.c.event(k, "OEPL1 tag %s: not heard for a day since its OEPL2 update" % k, kind="oepl1", level="warn")
            elif m.get("state") not in ("offered", "transferring", "applying", "lost") and now - r.get("last_seen", now) > UNHEARD_DROP_S:
                recs.pop(k)
                self.blobs.pop(m.get("image_id"), None)

    def remove(self, mac=None):
        """Drop one OEPL1 tag from the list (mac) or every one (None); a tag being migrated stays. A tag heard again is
        listed again. Returns the number removed."""
        recs = self.recs()
        busy = lambda r: (r.get("migration") or {}).get("state") in ("offered", "transferring", "applying")
        if mac is not None:
            r = recs.get(mac)
            if not r:
                raise KeyError(mac)
            if busy(r):
                raise ValueError("this tag is being migrated: cancel that first")
            gone = [mac]
        else:
            gone = [m for m, r in recs.items() if not busy(r)]
        for m in gone:
            r = recs.pop(m)
            self.blobs.pop((r.get("migration") or {}).get("image_id"), None)
        if gone:
            self.c.event(None, "OEPL1 list: %s removed" % (gone[0] if mac else "%d tag%s" % (len(gone), "" if len(gone) == 1 else "s")),
                         kind="oepl1")
            self.c._save()
        return len(gone)

    # ---- views
    def view(self):
        if not self.enabled:
            return []
        self._age()
        out = []
        for r in sorted(self.recs().values(), key=lambda r: -r.get("last_seen", 0)):
            d = dict(r)
            build, why = self.check(r["mac"])
            d["oepl2_build"] = target(r.get("hw"))[0]
            d["choices"] = [{"build": b, "label": l, "available": bool(self.c.tag_image_path(b))} for b, l in choices(r.get("hw"))]
            d["can_migrate"] = bool(build)
            d["why_not"] = why
            if "hw" in r:
                d["hw_name"] = HW.get(r["hw"], "%02x" % r["hw"])
            d["why_short"] = None if not why else "no OEPL2 build for this board" if "no OEPL2 build" in why else \
                "waiting for a full check-in" if "full check-in" in why else why
            out.append(d)
        return out

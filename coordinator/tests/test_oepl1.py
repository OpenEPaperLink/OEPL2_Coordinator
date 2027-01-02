# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""OEPL1 bridge (oepl1.py): magic patch, offer, blocks on request, completion, the migrated tag joining."""
import hashlib
import os
import struct
import unittest
from unittest import mock

from fakes import FakeLink, cleanup, ev_join, ev_oepl1, tempdata
import aplink
import coordinator
import oepl1
import proto

OLD = "0000027700112233"


def oepl2_image(size=9000):
    b = bytearray(size)
    b[0] = 0x02
    m = b"OEPL2-FW/M2_ZBS_29_SSDVAR_BWR/0x0015\0"
    b[300:300 + len(m)] = m
    return bytes(b)


class TestBridge(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001", fw=0x0305)
        self.c.links = {"02aa00fffe000001": self.l1}
        self.img = os.path.join(self.d, "fw.bin")
        with open(self.img, "wb") as f:
            f.write(oepl2_image())
        self.p = mock.patch.object(oepl1, "build_path", lambda b, d=None: self.img)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        cleanup(self.d)

    def test_patch(self):
        out = oepl1.patch_image(oepl2_image(), 0x22)
        self.assertEqual(struct.unpack("<Q", out[0x8B:0x93])[0], 0xDEADD0D0BEEFCAFE + 0x22)
        self.assertEqual(len(out), 9000)
        bad = bytearray(oepl2_image())
        bad[0x8C] = 1
        with self.assertRaises(ValueError):
            oepl1.patch_image(bytes(bad), 0x22)

    def test_switch_sends_cfg(self):
        self.c.oepl1.set_enabled(True)
        self.assertEqual(self.l1.of(oepl1.M_OEPL1_CFG)[-1][0], 1)
        self.c.oepl1.set_enabled(False)
        self.assertEqual(self.l1.of(oepl1.M_OEPL1_CFG)[-1][0], 0)

    def test_migration(self):
        with self.assertRaises(ValueError):
            self.c.oepl1.migrate(OLD)  # switch off
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(OLD, batt=2500, hw=0x01))
        self.assertEqual(self.c.oepl1.check(OLD)[1], None)  # OEPL1's battery reading does not block
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(OLD, batt=2950, hw=0x01))
        self.assertEqual(self.c.oepl1.check(OLD), ("M2_ZBS_29_SSDVAR_BWR", None))
        m = self.c.oepl1.migrate(OLD)
        offer = self.l1.of(oepl1.M_OEPL1_OFFER)[-1]
        self.assertEqual(proto.mac_str(offer[:8]), OLD)
        iid, size = struct.unpack("<II", offer[8:16])
        blob = self.c.oepl1.blobs[iid]
        self.assertEqual(offer[16:24], hashlib.md5(blob).digest()[:8])
        self.assertEqual(size, 9000)
        self.assertTrue(self.l1.of(aplink.M_JOIN_SET))  # the APs expect its JOIN_REQ
        # the AP asks for block 2: the last 808 bytes in one record
        self.c._on_event(self.l1, oepl1.E_OEPL1_NEED, proto.mac_bytes(OLD) + struct.pack("<IB", iid, 2))
        data = self.l1.of(oepl1.M_OEPL1_DATA)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0][7:], blob[8192:])
        self.c._on_event(self.l1, oepl1.E_OEPL1_XFER, proto.mac_bytes(OLD) + bytes([0, 2, 42, 42]) + b"\0\0")
        self.assertEqual(m["state"], "transferring")
        self.c._on_event(self.l1, oepl1.E_OEPL1_XFER, proto.mac_bytes(OLD) + bytes([1, 0, 0, 0]) + b"\0\0")
        self.assertEqual(m["state"], "applying")
        # it boots OEPL2 and asks to join, with pairing closed: listed as a new tag
        self.assertFalse(self.c.pairing.is_open())
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(OLD))
        t = self.c.tag(OLD)
        self.assertEqual(t["state"], "pending")
        self.assertIn("Migrated from OEPL1", t["note"])
        self.assertNotIn(OLD, self.c.state["oepl1"])

    def test_offer_survives_restart(self):
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(OLD, hw=0x01))
        m = self.c.oepl1.migrate(OLD)
        self.c._save()
        c2 = coordinator.Coordinator(self.d)  # a restart: blobs are gone from memory
        c2._stop = True
        l = FakeLink("02aa00fffe000001", fw=0x0305)
        c2.links = {"02aa00fffe000001": l}
        c2.oepl1.on_ready(l)
        offer = l.of(oepl1.M_OEPL1_OFFER)[-1]
        self.assertEqual(struct.unpack("<I", offer[8:12])[0], m["image_id"])  # offered again, same image
        c2._on_event(l, oepl1.E_OEPL1_NEED, proto.mac_bytes(OLD) + struct.pack("<IB", m["image_id"], 0))
        self.assertEqual(len(l.of(oepl1.M_OEPL1_DATA)), 4)

    def test_remove_and_clear(self):
        self.c.oepl1.set_enabled(True)
        other = "0000027700112244"
        for m in (OLD, other):
            self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(m, hw=0x01))
        self.c.oepl1.migrate(OLD)
        with self.assertRaises(ValueError):       # being migrated: cancel first
            self.c.oepl1.remove(OLD)
        self.assertEqual(self.c.oepl1.remove(), 1)  # clear keeps the busy one
        self.assertEqual(list(self.c.state["oepl1"]), [OLD])
        self.c.oepl1.cancel(OLD, quiet=True)
        self.c.oepl1.remove(OLD)
        self.assertEqual(self.c.state["oepl1"], {})
        with self.assertRaises(KeyError):
            self.c.oepl1.remove(OLD)

    def test_variant_choice(self):
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(OLD, hw=0x00))
        v = [r for r in self.c.oepl1.view() if r["mac"] == OLD][0]
        self.assertEqual([c["build"] for c in v["choices"]], ["M2_ZBS_16_SSDVAR_152_BWR", "M2_ZBS_16_SSDVAR2_152_BWR"])
        self.assertEqual(self.c.oepl1.check(OLD, "M2_ZBS_16_SSDVAR2_152_BWR")[0], "M2_ZBS_16_SSDVAR2_152_BWR")
        self.assertIsNone(self.c.oepl1.check(OLD, "M2_ZBS_29_SSDVAR_BWR")[0])  # not a build for this board

    def test_m3_unchanged(self):
        """Solum M3 (nRF52811): the image goes out as it is, after the nrf52811 check; no magic, no 0xF000 limit."""
        m3 = "000007000a0b0c9a"
        b = bytearray(struct.pack("<II", 0x20006000, 0x00004101) + bytes(120580 - 8))
        mk = b"OEPL2-FW/M3_UNIVERSAL/0x020E\0"
        b[0x400:0x400 + len(mk)] = mk
        with open(self.img, "wb") as f:
            f.write(bytes(b))
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(m3, hw=0x31))
        self.assertEqual(self.c.oepl1.check(m3), ("M3_UNIVERSAL", None))
        m = self.c.oepl1.migrate(m3)
        self.assertEqual((m["size"], m["blocks"], m["fw"]), (120580, 30, "020e"))
        self.assertEqual(self.c.oepl1.blobs[m["image_id"]], bytes(b))
        # a ZBS243 image where the M3 image should be is refused
        with open(self.img, "wb") as f:
            f.write(oepl2_image())
        self.c.oepl1.cancel(m3, quiet=True)
        with self.assertRaises(ValueError):
            self.c.oepl1.migrate(m3)

    def test_refused_board(self):
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(OLD, hw=0xB3))  # Gicisky (Telink): no OEPL2 build
        self.assertIn("no OEPL2 build", self.c.oepl1.check(OLD)[1])


class TestCompat(unittest.TestCase):
    """OEPL1 compatibility (Settings): on by default; off turns the OEPL1 tag answers off, and is kept."""
    def test_off_and_kept(self):
        d = tempdata({})
        try:
            c = coordinator.Coordinator(d)
            c._stop = True
            self.assertTrue(c.oepl1_compat)
            c.oepl1.set_enabled(True)
            c.set_oepl1_compat(False)
            self.assertFalse(c.oepl1.enabled)
            self.assertIs(c.snapshot(0)["oepl1_compat"], False)
            c2 = coordinator.Coordinator(d)
            c2._stop = True
            self.assertFalse(c2.oepl1_compat)
        finally:
            cleanup(d)


class TestMarkerNames(unittest.TestCase):
    """The 1.54" build's marker name differs from its Makefile name (HW_STRING "16SSDVAR_152BWR")."""
    def image(self, marker):
        blob = bytearray(b"\x02\x00\x10" + b"\x00" * 4096)
        m = ("OEPL2-FW/%s/0x001E\0" % marker).encode()
        blob[300:300 + len(m)] = m
        return bytes(blob)

    def test_154_migrates(self):
        b, chip = oepl1.target(0x00)
        self.assertEqual(oepl1.marker_build(b), "16SSDVAR_152BWR")
        img, fw = oepl1.migration_image(self.image("16SSDVAR_152BWR"), 0x00, b, chip)
        self.assertEqual(fw["build"], "16SSDVAR_152BWR")
        with self.assertRaises(ValueError):
            oepl1.migration_image(self.image("M2_ZBS_29_SSDVAR_BWR"), 0x00, b, chip)
        self.assertEqual(oepl1.marker_build("M2_ZBS_29_SSDVAR_BWR"), "M2_ZBS_29_SSDVAR_BWR")


class TestUnhappy(TestBridge):
    """Migrations that change the MAC, fail, or never come back."""

    def start(self, mac=OLD, hw=0x01):
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(mac, hw=hw))
        m = self.c.oepl1.migrate(mac)
        self.c._on_event(self.l1, oepl1.E_OEPL1_XFER, proto.mac_bytes(mac) + bytes([1, 0, 0, 0]) + b"\0\0")
        self.assertEqual(m["state"], "applying")
        return m

    def test_new_mac_suffix_joins(self):  # an M3 whose OEPL2 firmware uses another suffix (11.6": BA90 -> BA9B)
        import m3types, time
        self.c.oepl1.set_enabled(True)
        old = ("0000" + m3types.fw_mac(bytes.fromhex("00000006"), 0xBA90)).lower()
        m = {"state": "applying", "build": "M3_UNIVERSAL", "transferred": time.time(), "queued": time.time()}
        self.c.state.setdefault("oepl1", {})[old] = {"mac": old, "hw": 0x37, "last_seen": time.time(), "migration": m}
        new = [x for x in self.c.oepl1.expected_macs(old, m) if x != old][0]
        self.assertEqual(new, ("0000" + m3types.fw_mac(bytes.fromhex("00000006"), 0xBA9B)).lower())
        self.c.oepl1.on_ready(self.l1)  # an AP (re)connects: it is told to expect both MACs
        sets = [proto.mac_str(p[:8]) for p in self.l1.of(aplink.M_JOIN_SET)]
        self.assertIn(old, sets)
        self.assertIn(new, sets)
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(new))
        self.assertEqual(self.c.tag(new)["state"], "pending")
        self.assertNotIn(old, self.c.state["oepl1"])  # the OEPL1 entry went

    def test_back_on_oepl1_is_failed(self):
        m = self.start()
        m["transferred"] -= 600  # ten minutes later it checks in on OEPL1 again
        self.c._on_event(self.l1, oepl1.E_OEPL1, ev_oepl1(OLD, hw=0x01))
        self.assertEqual(m["state"], "failed")
        self.c.oepl1.remove(OLD)  # a failed one can be removed (or migrated again)
        self.assertNotIn(OLD, self.c.state["oepl1"])

    def test_never_back_is_lost(self):
        m = self.start()
        m["transferred"] -= 2 * 86400
        self.c.state["oepl1"][OLD]["last_seen"] = m["transferred"]
        self.c.oepl1.view()
        self.assertEqual(m["state"], "lost")
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(OLD))  # a fresh battery: it was fine after all
        self.assertEqual(self.c.tag(OLD)["state"], "pending")

    def test_ap_restart_expects_again(self):
        self.start()
        l2 = FakeLink("02aa00fffe000002", fw=0x0305)
        self.c.oepl1.on_ready(l2)
        self.assertIn(OLD, [proto.mac_str(p[:8]) for p in l2.of(aplink.M_JOIN_SET)])


if __name__ == "__main__":
    unittest.main()

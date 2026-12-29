# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""MEASURE (command 11, identify feature bit 8) and CHECKIN TLV 08 (battery under load, power state)."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata, tlv
import aplink
import coordinator
import proto

MAC = "0000021e0a0b0c00"
CAPS = tlv(4, b"\x21") + tlv(5, b"\x00\xff")
BUILD = "M2_88MZ_75_BWR"


def arm_fw(version=0x0108, size=4096):
    b = bytearray(struct.pack("<II", 0x20127800, 0x00100101) + bytes(size - 8))
    m = b"OEPL2-FW/%s/%04X\0" % (BUILD.encode(), version)
    b[0x200:0x200 + len(m)] = m
    return bytes(b)


def power(mv, state):
    return tlv(8, struct.pack("<HB", mv, state))


class Base(unittest.TestCase):
    def setUp(self):
        t = paired_tag(MAC, caps=0x21, fw=0x0107, last_seen=time.time())
        t["info"] = {"ota_type": "oepl2-88mz100-" + BUILD, "build": BUILD, "fw": 0x0107,
                     "features": ["temperature", "battery", "redraw", "measure"]}
        self.d = tempdata({MAC: t})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.c.links = {"02aa00fffe000001": self.l1}
        self.ctr = 1000

    def tearDown(self):
        cleanup(self.d)

    def checkin(self, tlvs=b"", **kw):
        self.ctr += 1
        body = checkin_body(fw=0x0107, tlvs=CAPS + tlvs, **kw)
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, self.ctr, body))

    def view(self):
        return self.c.tag_view(self.c.tag(MAC))


class TestParse(unittest.TestCase):
    def test_tlv08(self):
        ci = proto.parse_checkin(bytes([0]) + tlv(0x10, struct.pack("<Hb", 2800, 20)) + power(2650, 1))
        self.assertEqual((ci["loaded_mv"], ci["power_state"], ci["measured"]), (2650, 1, True))
        self.assertIn("battery under load", ci["carried"])
        ci = proto.parse_checkin(bytes([0]), prev={"battery_mv": 2800})
        self.assertEqual((ci["loaded_mv"], ci["power_state"], ci["measured"]), (None, None, False))

    def test_feature_bit8(self):
        self.assertIn("measure", proto.parse_ident(bytes([10, 2]) + struct.pack("<H", 0x0100))["features"])


class TestMeasure(Base):
    def test_command_needs_feature(self):
        it = self.c.command(MAC, "measure")
        self.assertEqual((it["bytes"], it["label"]), ("0b", "measure the battery"))
        self.assertTrue(self.view()["supports"]["measure"])
        self.c.tag(MAC)["info"]["features"] = ["redraw"]
        self.assertFalse(self.view()["supports"]["measure"])
        with self.assertRaises(ValueError):
            self.c.command(MAC, "measure")

    def test_both_voltages_and_states(self):
        self.checkin(batt=2900, tlvs=power(2780, 0))
        v = self.view()
        self.assertEqual((v["battery_mv"], v["battery_loaded_mv"]), (2900, 2780))
        self.assertEqual(v["power_state"]["code"], 0)
        self.assertFalse(v["battery"]["low"])
        self.assertIsNotNone(v["battery_at"])
        self.assertEqual(self.c.tag(MAC)["last_checkin"]["loaded_mv"], 2780)
        # too low for firmware updates: low, and firmware is refused up front
        self.checkin(batt=2500, tlvs=power(2380, 1))
        self.assertTrue(self.view()["battery"]["low"])
        with self.assertRaisesRegex(ValueError, "too low for firmware updates"):
            self.c.set_firmware(MAC, arm_fw())
        # a check-in without TLV 08 keeps the state
        self.checkin(batt=2500)
        self.assertEqual(self.view()["power_state"]["code"], 1)
        self.checkin(batt=2900, tlvs=power(2800, 0))
        self.c.set_firmware(MAC, arm_fw())  # accepted again

    def test_empty_then_offline(self):
        self.checkin(batt=2200, tlvs=power(2050, 2))
        t = self.c.tag(MAC)
        t["last_seen"] = time.time() - 10000
        snap = self.c.snapshot()
        v = [x for x in snap["tags"] if x["mac"] == MAC][0]
        self.assertEqual(v["status"], "offline")
        self.assertEqual(v["power_state"]["code"], 2)
        texts = [a["text"] for a in snap["summary"]["alerts"] if a.get("mac") == MAC]
        self.assertEqual(len(texts), 1)
        self.assertIn("battery empty, the tag switched itself off", texts[0])
        self.assertTrue(any("BATTERY EMPTY" in e["text"] for e in self.c.events if e.get("mac") == MAC))


if __name__ == "__main__":
    unittest.main()

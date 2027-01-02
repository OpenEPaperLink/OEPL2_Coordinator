# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Battery type (command 20, identify TLV 19) and the battery-life estimate (identify TLV 1A, TLV 12)."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata, tlv
import aplink
import coordinator
import led
import proto

MAC = "0000064200001234"
CAPS = tlv(4, b"\x21") + tlv(5, b"\x00\xff")


def tlv19(current=0, types=((0, 0, 2450), (1, 0, 2350))):
    return bytes([current, 9]) + b"".join(struct.pack("<BHHHH", ty, cap, low, 2200, 2000) for ty, cap, low in types)


def tlv1a(refresh=((0, 577),)):
    return struct.pack("<HHB", 750, 130, len(refresh)) + b"".join(struct.pack("<BH", m, q) for m, q in refresh)


def ident(current=0):
    b = tlv(0x02, struct.pack("<H", 0x0247)) + tlv(0x08, b"oepl2-nrf52811-M3_UNIVERSAL")
    b += tlv(0x12, bytes([16]) + struct.pack("<H", 1240)) + tlv(0x19, tlv19(current)) + tlv(0x1A, tlv1a())
    return b


class TestParse(unittest.TestCase):
    def test_tlvs(self):
        i = proto.parse_ident(ident(1))
        self.assertEqual(i["battery_types"]["current"], 1)
        self.assertEqual([(e["type"], e["name"], e["low_mv"]) for e in i["battery_types"]["types"]],
                         [(0, "primary cells", 2450), (1, "NiMH", 2350)])
        self.assertIsNone(i["battery_types"]["types"][0]["capacity_mah"])  # 0: unknown
        self.assertEqual(i["energy"], {"per_kb_uC": 750, "image_uC": 130, "refresh_mC": {"0": 57.7}})

    def test_longer_entries_and_short_ones(self):
        v = bytes([0, 11]) + struct.pack("<BHHHH", 0, 620, 2450, 2200, 2000) + b"\x00\x00"
        self.assertEqual(proto.parse_battery_types(v)["types"][0]["capacity_mah"], 620)  # extra bytes skipped
        self.assertIsNone(proto.parse_battery_types(b"\x00\x05"))
        self.assertIsNone(proto.parse_energy(struct.pack("<HHB", 750, 130, 2)))  # says 2 modes, has none


class TestEstimate(unittest.TestCase):
    PW = {"sleep_uA": 1.6, "checkin_uC": 124.0}
    EN = {"per_kb_uC": 750, "image_uC": 130, "refresh_mC": {"0": 57.7}}

    def test_plan_12_a_day(self):
        now = 1_800_000_000
        p = led.plan(self.PW, self.EN, (30, 300), [(now - 3600, 2048)], 0, 620, now=now)
        self.assertEqual(p["per_day"], 12)
        # a picture: 130 + 750 * 2 KB + 57.7 mC = 59.33 mC; 12 a day = 8.24 µA on top of the check-ins
        self.assertEqual(p["picture_mC"], 59.33)
        r30, r300 = p["rows"]
        self.assertEqual(r30["avg_uA"], round(1.6 + 124 / 30 + 12 * 59330 / 86400, 2))
        self.assertGreater(r300["months"], r30["months"])
        self.assertIsNone(led.plan(None, self.EN, (30,), [], 0, 620))
        nop = led.plan(self.PW, None, (30,), [], 0, 620)  # pictures' cost unknown: check-ins only
        self.assertFalse(nop["pictures_counted"])

    def test_pictures_and_life(self):
        now = 1_800_000_000
        pics = [[now - i * 6 * 3600, 1024] for i in range(56)]  # 4 a day for 14 days, 1 KB each
        e = led.estimate(self.PW, self.EN, 30, pics, now - 60 * 86400, None, 1900, now=now)
        self.assertEqual(e["pictures_per_day"], 4.0)
        self.assertAlmostEqual(e["picture_mC"], 0.13 + 0.75 + 57.7, places=2)
        self.assertAlmostEqual(e["avg_uA"], 1.6 + 124 / 30 + 4 * 58580 / 86400, places=1)
        self.assertTrue(e["refresh_known"])
        self.assertAlmostEqual(e["months"], 1900 * 1000 / e["avg_uA"] / 24 / 30.44, places=0)

    def test_new_tag_and_unknowns(self):
        now = 1_800_000_000
        # paired an hour ago with 2 pictures: counted over one day, not over an hour
        e = led.estimate(self.PW, self.EN, 300, [[now - 60, 500], [now - 30, 500]], now - 3600, None, None, now=now)
        self.assertEqual(e["pictures_per_day"], 2.0)
        self.assertIsNone(e["months"])
        # a refresh mode the tag didn't measure: pictures without the refresh
        en = dict(self.EN, refresh_mC={"0": 57.7, "3": 20.0})
        e = led.estimate(self.PW, en, 300, [[now - 60, 1024]], now - 86400 * 20, 5, 620, now=now)
        self.assertFalse(e["refresh_known"])
        self.assertAlmostEqual(e["picture_mC"], 0.88, places=2)
        # no TLV 1A: check-ins only; no TLV 12: nothing
        e = led.estimate(self.PW, None, 300, [[now - 60, 1024]], now - 86400 * 20, None, 620, now=now)
        self.assertIsNone(e["parts"]["pictures_uA"])
        self.assertIsNone(led.estimate(None, self.EN, 300, [], now, None, 620, now=now))


class TestBatteryType(unittest.TestCase):
    def setUp(self):
        t = paired_tag(MAC, caps=0x21, fw=0x0247, last_seen=time.time())
        t["info"] = proto.parse_ident(ident(0))
        self.d = tempdata({MAC: t})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.c.links = {"02aa00fffe000001": self.l1}
        self.ctr = 1000

    def tearDown(self):
        cleanup(self.d)

    def checkin(self, **kw):
        self.ctr += 1
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, self.ctr, checkin_body(fw=0x0247, tlvs=CAPS, **kw)))

    def identify(self, current):
        b = ident(current)
        self.c._on_event(self.l1, aplink.E_ASSOC, proto.mac_bytes(MAC) + struct.pack("<H", len(b)) + b)

    def view(self):
        return self.c.tag_view(self.c.tag(MAC))["battery_type"]

    def test_set_queues_the_command(self):
        self.c.set_battery(MAC, 1)
        q = [i for i in self.c.tag(MAC)["queue"] if i["name"] == "battery"]
        self.assertEqual((len(q), q[0]["bytes"], q[0]["label"]), (1, "1401", "battery type: NiMH"))
        self.assertEqual((self.view()["current"], self.view()["pending"]), (0, 1))
        with self.assertRaisesRegex(ValueError, "takes battery types"):
            self.c.set_battery(MAC, 2)

    def test_no_tlv19_no_command(self):
        self.c.tag(MAC)["info"].pop("battery_types")
        self.assertIsNone(self.view())
        with self.assertRaisesRegex(ValueError, "TLV 19"):
            self.c.set_battery(MAC, 1)

    def test_ack_then_identify(self):
        self.c.set_battery(MAC, 1)
        t = self.c.tag(MAC)
        item = [i for i in t["queue"] if i["name"] == "battery"][0]
        self.assertIsNotNone(item.get("seq"))  # sent to the AP
        self.checkin(ack=item["seq"])
        self.assertEqual([i["name"] for i in t["queue"]], ["identify"])  # to see the type the tag took
        self.identify(1)
        self.assertEqual((self.view()["current"], self.view()["name"]), (1, "NiMH"))
        self.assertTrue(any(e["text"] == "battery type now NiMH" for e in self.c.events if e.get("mac") == MAC))

    def test_repaired_tag_announces_its_type(self):
        self.c.tag(MAC)["info"] = {}
        self.identify(1)
        self.assertEqual(self.view()["current"], 1)
        self.assertTrue(any("the tag's own setting" in e["text"] for e in self.c.events if e.get("mac") == MAC))

    def test_capacity(self):
        self.c.set_battery(MAC, capacity=1900, set_capacity=True)
        v = self.c.tag_view(self.c.tag(MAC))
        self.assertEqual((v["battery_type"]["capacity_mah"], v["energy"]["capacity_mah"]), (1900, 1900))
        self.assertIsNotNone(v["energy"]["months"])
        self.c.set_battery(MAC, capacity=0, set_capacity=True)
        self.assertIsNone(self.c.tag_view(self.c.tag(MAC))["energy"]["months"])  # the tag says 0: unknown


if __name__ == "__main__":
    unittest.main()

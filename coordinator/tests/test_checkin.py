# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""CHECKIN (tag fw >= 001B): only what is new, the rest filled in from the tag's record; AP TX power."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata
import aplink
import coordinator
import proto

MAC = "0000021c0a0b0c11"
AP = "02aa00fffe000001"


def ci(flags=0, **tl):
    b = bytes([flags])
    for t, v in tl.items():
        b += bytes([int(t[1:], 16), len(v)]) + v
    return b


class TestCheckin(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, caps=0x35, fw=0x0018, last_seen=time.time())})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink(AP, fw=0x0309, max_tags=1000)
        self.c.links = {AP: self.l1}
        self.ctr = 100

    def tearDown(self):
        cleanup(self.d)

    def ev(self, et, body, sent=0):
        self.ctr += 1
        self.c._on_event(self.l1, et, ev_checkin(MAC, self.ctr, body, sent_seq=sent))

    def test_fill_in_from_record(self):
        self.ev(aplink.E_CHECKIN, checkin_body(batt=3011, image_id=7))
        t = self.c.tag(MAC)
        self.assertEqual((t["battery_mv"], t["image_id"]), (3011, 7))
        # a boot CHECKIN with everything
        full = ci(0x01, t02=struct.pack("<H", 30), t04=b"\x35", t05=b"\xff\x00", t10=struct.pack("<Hb", 2990, 19),
                   t11=b"\xc0\x50", t12=struct.pack("<I", 7), t13=struct.pack("<H", 0x0019), t14=struct.pack("<H", 0))
        self.ev(aplink.E_CHECKIN, full)
        self.assertEqual((t["battery_mv"], t["temp"], t["fw"], t["tag_rssi"]), (2990, 19, 0x0019, -64))
        # steady state: flags only; everything stays
        self.ev(aplink.E_CHECKIN, ci(0))
        self.assertEqual((t["battery_mv"], t["fw"], t["image_id"], t["reported_interval"]), (2990, 0x0019, 7, 30))
        self.assertEqual(t["last_checkin"]["carried"], [])
        ev = [e for e in self.c.events if e["mac"] == MAC and e["kind"] == "checkin"][-1]
        self.assertIn("2.99 V", ev.get("text") or ev.get("msg"))  # the voltage, from the stored capabilities
        self.assertEqual(t["status"] if "status" in t else "online", "online")

    def test_image_and_command_confirmed(self):
        iid = self.c.set_image(MAC, bytes(9472), b"png")
        t = self.c.tag(MAC)
        item = t["queue"][0]
        item["seq"] = 5
        self.ev(aplink.E_CHECKIN, ci(0, t12=struct.pack("<I", iid)))
        self.assertEqual(t["queue"], [])
        it = self.c.command(MAC, "identify")
        t["queue"][0]["seq"] = 6
        self.ev(aplink.E_CHECKIN, ci(0, t14=struct.pack("<H", 6)))
        self.assertEqual(t["queue"], [])
        self.assertTrue(it)

    def test_tx_power(self):
        self.c._load_aps = lambda: None
        self.c._read_aps = lambda: {AP: {"name": "c6", "target": "x", "psk": "00"}}
        self.c._write_aps = lambda aps: None
        with self.assertRaises(ValueError):
            self.c.set_ap(AP, tx_power=30)
        self.c.set_ap(AP, tx_power=-5)
        self.assertEqual(self.l1.of(aplink.M_TX_POWER), [struct.pack("b", -5)])
        self.assertEqual(self.l1.txpower, -5)
        self.c._on_event(self.l1, aplink.E_TXPOWER, struct.pack("b", -5))
        self.assertEqual(self.c.ap_view(AP, self.l1)["tx_power_applied"], -5)
        self.l1.fw = 0x0307  # older firmware: a new session carries it
        self.c.set_ap(AP, tx_power=0)
        self.assertIn(("reconnect", b""), self.l1.sent)


if __name__ == "__main__":
    unittest.main()

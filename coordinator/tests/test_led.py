# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""LED patterns (led.py, command 12, identify TLV 11, CHECKIN TLV 0A)."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata, tlv
import aplink
import cmdqueue
import coordinator
import led
import proto

MAC = "000006000a0b0c00"
INFO = led.parse_info(bytes([7, 15, 7]))
RED = {"r": 15, "g": 0, "b": 0, "on_ms": 5, "pause_ms": 100}


class TestEncoding(unittest.TestCase):
    def test_info(self):
        self.assertEqual(INFO, {"mask": 7, "colours": ["red", "green", "blue"], "max_on": 15, "max_flashes": 7})
        self.assertEqual(proto.parse_ident(bytes([0x11, 3, 1, 20, 4]))["led"]["max_on"], 15)  # capped at 15 ms
        self.assertIsNone(led.parse_info(b"\x07"))

    def test_pause(self):
        for ms, b in ((0, 0), (10, 1), (1270, 127), (1300, 0x85), (30000, 0x80 | 120), (31750, 0xFF)):
            self.assertEqual(led.pause_byte(ms), b, ms)
        self.assertEqual(led.pause_ms(0x85), 1250)
        self.assertEqual(led.pause_ms(127), 1270)

    def test_bytes(self):
        f = led.normalise(INFO, [RED, {"r": 0, "g": 8, "b": 15, "on_ms": 3, "pause_ms": 2000}])
        self.assertEqual(f[1]["pause_ms"], 2000)
        b = led.encode(f, 300, True)
        self.assertEqual(b[0], 12)
        self.assertEqual(struct.unpack("<H", b[1:3])[0], 0x8000 | 30)
        self.assertEqual(b[3:], bytes([0xF0, 0x05, 10, 0x08, 0xF3, 0x88]))
        self.assertEqual(struct.unpack("<H", led.encode(f, None, False)[1:3])[0], 0x7FFF)
        self.assertEqual(led.encode([], 60), bytes([12, 0, 0]))
        self.assertEqual(len(led.encode(led.normalise(INFO, [RED] * 7))), 24)  # the AP's MAX_CMD exactly

    def test_checks(self):
        for bad in ([RED] * 8, [dict(RED, on_ms=16)], [dict(RED, r=16)], [dict(RED, pause_ms=40000)],
                    [dict(RED, pause_ms=50)], [{"r": 0, "g": 0, "b": 0, "pause_ms": 5000}], "x"):
            with self.assertRaises(ValueError, msg=bad):
                led.normalise(INFO, bad)
        red_only = led.parse_info(bytes([1, 15, 7]))
        with self.assertRaises(ValueError):
            led.normalise(red_only, [dict(RED, g=3)])
        p = led.normalise(INFO, [RED, {"r": 0, "g": 0, "b": 0, "on_ms": 9, "pause_ms": 30000}])  # a pause step
        self.assertEqual((p[1]["on_ms"], p[1]["pause_ms"]), (0, 30000))
        self.assertAlmostEqual(led.on_per_hour_ms(led.normalise(INFO, [dict(RED, pause_ms=995)])), 5 * 3600000 / 1005, delta=1)  # 995 rounds to 1000


class TestEnergy(unittest.TestCase):
    """The tag's energy model (identify TLV 11 bytes 3..7, TLV 12), with the numbers measured on a Solum M3 2.2\"."""
    INFO = led.parse_info(bytes([7, 15, 7, 13, 9, 82, 46, 34]))

    def test_parse(self):
        self.assertEqual(self.INFO["energy"], {"wake_nC": 130, "lit_uA": 450, "red_uA": 4100, "green_uA": 2300,
                                               "blue_uA": 1700})
        self.assertNotIn("energy", INFO)  # 3 bytes: no model
        self.assertEqual(proto.parse_ident(bytes([0x12, 3, 19]) + struct.pack("<H", 1200))["power"],
                         {"sleep_uA": 1.9, "checkin_uC": 120.0})

    def test_presets(self):
        ok = led.cost(self.INFO, led.normalise(self.INFO, [{"r": 0, "g": 15, "b": 0, "on_ms": 5, "pause_ms": 10000}]))
        self.assertAlmostEqual(ok["avg_uA"], 1.39, delta=0.01)
        self.assertAlmostEqual(ok["mah_per_year"], 12.2, delta=0.1)
        self.assertAlmostEqual(ok["percent_cr2450"], 2.0, delta=0.05)
        find = led.cost(self.INFO, led.normalise(self.INFO, [{"r": 15, "g": 15, "b": 15, "on_ms": 10, "pause_ms": 500}]))
        self.assertAlmostEqual(find["avg_uA"], 168, delta=1)
        dark = led.normalise(self.INFO, [RED, {"r": 0, "g": 0, "b": 0, "pause_ms": 1000}])
        self.assertAlmostEqual(led.flash_uC(self.INFO["energy"], dark[1]), 0.13)  # a dark pause: only the wake
        self.assertIsNone(led.cost(INFO, [RED]))  # no model, no estimate
        self.assertEqual(led.baseline({"sleep_uA": 1.9, "checkin_uC": 120.0}, 30), {"avg_uA": 5.9, "mah_per_year": 51.7})


class TestCoordinator(unittest.TestCase):
    def setUp(self):
        t = paired_tag(MAC, caps=0x21, fw=0x0216, last_seen=time.time())
        t["info"]["led"] = INFO
        self.d = tempdata({MAC: t, "0000021c0a0b0c12": paired_tag("0000021c0a0b0c12", caps=0x25)})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.c.links = {"02aa00fffe000001": self.l1}
        self.ctr = 100

    def tearDown(self):
        cleanup(self.d)

    def checkin(self, tlvs=b"", flags=0, ack=None):
        self.ctr += 1
        t = self.c.tag(MAC)
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, self.ctr, checkin_body(
            fw=0x0216, flags=flags, ack=t.get("last_ack_seq", 0) if ack is None else ack, tlvs=tlv(4, b"\x21") + tlvs)))

    def led_item(self):
        return [i for i in self.c.tag(MAC).get("queue") or [] if i["name"] == "led"]

    def test_pattern_state_and_reboot(self):
        t = self.c.tag(MAC)
        it = self.c.command(MAC, "led", {"flashes": [RED], "seconds": 3600, "until_press": True})
        self.assertEqual(it["label"], "LED pattern, 1 flash, 60 min")
        self.assertEqual(cmdqueue.cmd_bytes(t)[0][:3], bytes([12]) + struct.pack("<H", 0x8000 | 360))
        self.assertTrue(t["led"]["pending"])
        self.assertIsNone(t["led"]["until"])
        before = time.time()
        self.checkin(tlv(0x0A, b"\x01"), ack=it["seq"] if "seq" in it else self.led_item()[0]["seq"])
        v = self.c.tag_view(t)["led"]
        self.assertEqual((v["state"]["code"], v["pattern"]["active"], v["pattern"]["pending"]), (1, True, False))
        self.assertGreaterEqual(t["led"]["until"], before + 3600)  # counted from the acknowledgement
        self.assertAlmostEqual(v["pattern"]["on_per_hour_ms"], 5 * 3600000 / 105, delta=1)
        # a reboot: off, and the coordinator sends the pattern again with the time left
        self.checkin(flags=proto.CI_BOOT)
        self.assertEqual(self.c.tag_view(t)["led"]["state"]["code"], 0)
        q = self.led_item()
        self.assertEqual(len(q), 1)
        self.assertLessEqual(q[0]["args"]["seconds"], 3600)
        self.checkin(tlv(0x0A, b"\x01"), ack=q[0]["seq"])
        # ended by a button: not sent again after the next reboot
        self.checkin(tlv(0x0A, b"\x02"))
        self.assertFalse(t["led"]["active"])
        self.checkin(flags=proto.CI_BOOT)
        self.assertFalse(self.led_item())

    def test_old_state_does_not_end_a_new_pattern(self):
        """The race: pattern B is queued while pattern A ends; A's state 0 must not mark B inactive."""
        t = self.c.tag(MAC)
        a = self.c.command(MAC, "led", {"flashes": [RED], "seconds": 20})
        self.checkin(tlv(0x0A, b"\x01"), ack=self.led_item()[0]["seq"])
        b = self.c.command(MAC, "led", {"flashes": [RED], "seconds": None})
        self.checkin(tlv(0x0A, b"\x00"))  # A ran out; B not acknowledged yet
        self.assertTrue(t["led"]["active"] and t["led"]["pending"])
        self.checkin(tlv(0x0A, b"\x01"), ack=self.led_item()[0]["seq"])
        self.assertTrue(t["led"]["active"])
        self.assertFalse(t["led"]["pending"])
        self.assertIsNone(t["led"]["until"])  # until stopped
        self.checkin(flags=proto.CI_BOOT)
        self.assertEqual(len(self.led_item()), 1)  # B is still wanted after a boot
        self.assertNotEqual(a["id"], b["id"])

    def test_refused_pattern_is_not_active(self):
        """A tag on a low battery acknowledges a pattern and reports state 3 in the same check-in: not running."""
        t = self.c.tag(MAC)
        self.c.command(MAC, "led", {"flashes": [RED], "seconds": 30})
        self.checkin(tlv(0x0A, b"\x03"), ack=self.led_item()[0]["seq"])
        v = self.c.tag_view(t)["led"]
        self.assertEqual((v["state"]["code"], v["pattern"]["active"], v["pattern"]["pending"]), (3, False, False))
        self.checkin(flags=proto.CI_BOOT)
        self.assertFalse(self.led_item())  # not sent again after a reboot

    def test_needs_led(self):
        with self.assertRaises(ValueError):
            self.c.command("0000021c0a0b0c12", "led", {"flashes": [RED]})
        self.assertIsNone(self.c.tag_view(self.c.tag("0000021c0a0b0c12"))["led"])
        off = self.c.command(MAC, "led", {"flashes": []})
        self.assertEqual((off["label"], off["bytes"]), ("LED off", "0c0000"))


if __name__ == "__main__":
    unittest.main()

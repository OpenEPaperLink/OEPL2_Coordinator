# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
import struct
import unittest

from fakes import checkin_body, tlv  # noqa: F401
import cmdqueue
import pairing
import proto
import tagmodel


class TestTLV(unittest.TestCase):
    def test_new_tlvs(self):
        body = checkin_body(flags=proto.CI_BOOT, tlvs=tlv(2, struct.pack("<H", 30)) + tlv(4, b"\x25") + tlv(5, b"\x01\x00") +
                            tlv(6, struct.pack("<I", 1234)) + tlv(3, b"\xab\xcd") + tlv(0x7E, b"xyz"))
        ci = proto.parse_checkin(body)
        self.assertEqual(ci["interval"], 30)
        self.assertEqual(ci["caps"], 0x25)
        self.assertEqual(proto.cap_names(ci["caps"]), ["battery_voltage", "rf_wake", "render_done"])
        self.assertEqual(ci["wake_reason"], "RF wake")
        self.assertEqual(ci["reset_reason"], "power-on")
        self.assertEqual(ci["render_done"], 1234)
        self.assertEqual(ci["probe"], "abcd")

    def test_nothing_new(self):
        ci = proto.parse_checkin(checkin_body())
        self.assertIsNone(ci["caps"])
        self.assertIsNone(ci["wake_reason"])
        self.assertIsNone(ci["render_done"])
        ci = proto.parse_checkin(b"\x00", {"battery_mv": 3000, "last_ack_seq": 4})  # the shortest CHECKIN: flags only
        self.assertEqual((ci["ack_seq"], ci["battery_mv"], ci["carried"]), (4, 3000, []))

    def test_truncated_tlv(self):
        ci = proto.parse_checkin(checkin_body(tlvs=b"\x06\x04\x01\x02"))
        self.assertIsNone(ci["render_done"])


class TestBattery(unittest.TestCase):
    def test_by_caps(self):
        self.assertEqual(tagmodel.battery_view({"battery_mv": 2950, "caps": 0x01})["text"], "2.95 V")
        b = tagmodel.battery_view({"battery_mv": 0, "caps": 0x02, "battery_low": True})
        self.assertEqual((b["kind"], b["text"], b["low"]), ("level", "low", True))
        self.assertEqual(tagmodel.battery_view({"battery_mv": 3000, "caps": 0x02})["text"], "OK")
        self.assertEqual(tagmodel.battery_view({"battery_mv": 3000})["text"], "≥ 2.6 V")  # no TLV 04: as before
        self.assertEqual(tagmodel.battery_view({"battery_mv": 2400})["low"], True)

    def test_signal(self):
        self.assertEqual(tagmodel.signal_view({"rssi": -50, "tag_rssi": -60})["level"], "good")
        self.assertEqual(tagmodel.signal_view({"rssi": -50, "tag_rssi": -70})["level"], "fair")
        s = tagmodel.signal_view({"rssi": -80, "tag_rssi": -60})
        self.assertEqual((s["level"], s["bars"], s["worst"]), ("poor", 1, -80))
        self.assertIsNone(tagmodel.signal_view({})["level"])


class TestHwName(unittest.TestCase):
    def test_hw_name(self):
        self.assertEqual(tagmodel.hw_name({"hw": 1}), proto.HW_TYPES[1][0])  # a known hardware type
        self.assertEqual(tagmodel.hw_name({"hw": 0x33, "info": {"build": "OEPL_UNI"}}), "Universal SiLabs firmware")
        self.assertEqual(tagmodel.hw_name({"hw": 0xEE, "info": {"build": "NEW_BOARD"}}), "NEW_BOARD")  # by its build
        self.assertEqual(tagmodel.hw_name({"hw": 0xEE}), "unknown")
        self.assertEqual(tagmodel.hw_name({"hw": 1, "setup": {"phase": "probe"}}), "M3 in setup mode")


class TestMac(unittest.TestCase):
    def test_validate(self):
        v = tagmodel.validate_new_mac
        self.assertEqual(v("00:00:02:1C:0A:0B:0C:99", "0000021c0a0b0c11"), "0000021c0a0b0c99")
        for bad in ("0000000000000000", "ffffffffffffffff", "FFFF-FFFF-FFFF-FFFF", "123", "0000021c0a0b0c1g", "", None):
            with self.assertRaises(ValueError):
                v(bad, "0000021c0a0b0c11")
        with self.assertRaises(ValueError):
            v("0000021c0a0b0c11", "0000021c0a0b0c11")
        with self.assertRaises(ValueError):
            v("000002a90a0b0c1a", "0000021c0a0b0c11", ["000002a90a0b0c1a"])

    def test_move(self):
        tags = {"a" * 16: {"mac": "a" * 16, "alias": "x", "key": "k", "queue": [1], "mac_change": {"to": "b" * 16}}}
        t = tagmodel.move_record(tags, "a" * 16, "b" * 16)
        self.assertEqual(list(tags), ["b" * 16])
        self.assertIs(tags["b" * 16], t)
        self.assertEqual((t["mac"], t["alias"], t["key"], t["queue"], t["previous_macs"]), ("b" * 16, "x", "k", [1], ["a" * 16]))
        self.assertNotIn("mac_change", t)
        with self.assertRaises(ValueError):
            tags["c" * 16] = {"mac": "c" * 16}
            tagmodel.move_record(tags, "c" * 16, "b" * 16)


class TestQueue(unittest.TestCase):
    def tag(self):
        return {"mac": "a" * 16, "queue": [], "cmd_seq": 7}

    def test_order_and_confirm(self):
        t = self.tag()
        img, _ = cmdqueue.add(t, {"kind": "image", "name": "image", "image_id": 5, "size": 2000, "type": 0x31, "flags": 1})
        scan, _ = cmdqueue.add(t, {"kind": "command", "name": "scan", "bytes": "07"})
        cmdqueue.add(t, {"kind": "command", "name": "reboot", "bytes": "03", "oneshot": True})
        self.assertEqual(cmdqueue.cmd_bytes(t), (b"", 0, 0))  # nothing active yet
        h = cmdqueue.activate(t)
        self.assertIs(h, img)
        self.assertEqual(h["seq"], 8)
        cmd, seq, one = cmdqueue.cmd_bytes(t)
        self.assertEqual((cmd[0], seq, one), (proto.CMD_IMAGE, 8, 0))
        ci = {"ack_seq": 8, "image_id": 4, "fw": 1, "render_done": None}
        self.assertFalse(cmdqueue.confirmed(h, ci, 8))  # acknowledged but not on screen yet
        self.assertTrue(cmdqueue.confirmed(h, dict(ci, render_done=5), 0))
        self.assertTrue(cmdqueue.confirmed(h, dict(ci, image_id=5), 0))
        cmdqueue.remove(t, h["id"])
        self.assertIs(cmdqueue.activate(t), scan)
        self.assertFalse(cmdqueue.confirmed(scan, dict(ci, ack_seq=8), 9))  # sent but not acknowledged
        self.assertTrue(cmdqueue.confirmed(scan, dict(ci, ack_seq=9), 0))
        cmdqueue.remove(t, scan["id"])
        rb = cmdqueue.activate(t)
        self.assertTrue(cmdqueue.confirmed(rb, dict(ci, ack_seq=0), rb["seq"]))  # one-shot: sent = done

    def test_replace_and_dedupe(self):
        t = self.tag()
        a, _ = cmdqueue.add(t, {"kind": "image", "name": "image", "image_id": 1, "size": 1, "type": 0x21, "flags": 1})
        cmdqueue.add(t, {"kind": "command", "name": "scan", "bytes": "07"})
        b, old = cmdqueue.add(t, {"kind": "image", "name": "image", "image_id": 2, "size": 1, "type": 0x21, "flags": 1}, replace=True)
        self.assertIs(old, a)
        self.assertIs(t["queue"][0], b)  # same position
        s2, _ = cmdqueue.add(t, {"kind": "command", "name": "scan", "bytes": "07"})
        self.assertEqual(len(t["queue"]), 2)  # not queued twice
        for i in range(cmdqueue.MAX_ITEMS - 2):
            cmdqueue.add(t, {"kind": "command", "name": "x%d" % i, "bytes": "%02x" % (0x10 + i)})
        with self.assertRaises(ValueError):
            cmdqueue.add(t, {"kind": "command", "name": "y", "bytes": "ff"})

    def test_migrate(self):
        t = {"pending_cmd": {"name": "reboot", "seq": 4, "bytes": "03"},
             "pending_image": {"id": 9, "size": 100, "type": 0x21, "flags": 1, "seq": 3}}
        cmdqueue.migrate(t)
        self.assertEqual([i["name"] for i in t["queue"]], ["reboot", "image"])
        self.assertEqual(t["queue"][0]["seq"], 4)
        self.assertIsNone(t["queue"][1]["seq"])
        self.assertNotIn("pending_cmd", t)


class TestPairingWindow(unittest.TestCase):
    def test_timeout(self):
        now = [100.0]
        w = pairing.PairingWindow(clock=lambda: now[0])
        self.assertFalse(w.is_open())
        w.open()
        self.assertTrue(w.is_open())
        self.assertEqual(w.remaining(), 300)
        now[0] += 299
        self.assertTrue(w.is_open())
        now[0] += 2
        self.assertFalse(w.is_open())
        self.assertEqual(w.view()["remaining"], 0)
        w.open(60)
        w.close()
        self.assertFalse(w.is_open())


if __name__ == "__main__":
    unittest.main()

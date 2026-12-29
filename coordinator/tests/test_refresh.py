# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Refresh modes: identify TLV 0F, the choice (refresh.py), IMAGE/REDRAW options, CHECKIN TLV 09."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata, tlv
import aplink
import cmdqueue
import coordinator
import proto
import refresh as R

MAC = "0000021c0a0b0c11"
BW, BWR = 0b011, 0b111


def entry(mid, caps, inks, t_s, max_row=0, tmin=0, tmax=50):
    return struct.pack("<BHBHBbb", mid, caps, inks, round(t_s * 10), max_row, tmin, tmax)


# the 88MZ100 7.5" table as judged on the screen (fw 010C): full, full colour shortened, clearing b/w, quick b/w,
# quickest b/w that leaves shadows of the picture before
FL = R.CAP_FLASHES
MODES = [entry(0, R.CAP_CLEARS | FL, BWR, 30), entry(1, R.CAP_CLEARS | FL, BWR, 23.5),
         entry(2, R.CAP_CLEARS | FL, BW, 7.6), entry(3, FL, BW, 3.9, max_row=20),
         entry(4, R.CAP_SHADOWS | FL, BW, 2.3, max_row=5)]


def tlv0f(modes=MODES, flags=R.RF_REDRAW_OPTS | R.RF_SEQUENCE, n=9):
    return bytes([flags, n]) + b"".join(m + bytes(n - 9) for m in modes)


class TestParse(unittest.TestCase):
    def test_modes(self):
        rf = proto.parse_ident(bytes([15, len(tlv0f())]) + tlv0f())["refresh"]
        self.assertTrue(rf["redraw_opts"] and rf["sequence"])
        self.assertEqual([m["id"] for m in rf["modes"]], [0, 1, 2, 3, 4])
        self.assertEqual(rf["modes"][3], {"id": 3, "caps": FL, "cap_names": ["flashes visibly"], "inks": BW,
                                          "time_s": 3.9, "max_row": 20, "t_min": 0, "t_max": 50})
        self.assertIn("leaves shadows of the picture before", rf["modes"][4]["cap_names"])

    def test_longer_entries_and_missing_mode0(self):
        rf = R.parse_modes(tlv0f([entry(3, 0, BW, 2.3)], n=11))
        self.assertEqual([m["id"] for m in rf["modes"]], [0, 3])  # mode 0 is always there
        self.assertIsNone(R.parse_modes(bytes([0, 8])))

    def test_done(self):
        ci = proto.parse_checkin(bytes([0]) + tlv(9, struct.pack("<BHB", 3, 23, 4)))
        self.assertEqual(ci["refresh"], {"mode": 3, "time_s": 2.3, "since_clear": 4})
        self.assertIn("refresh", ci["carried"])

    def test_inks_used(self):
        size = (12, 2, 0)  # 12 px wide: 4 padding bits per row
        row, plane = 2, 4
        buf = bytearray(plane * 2)
        self.assertEqual(R.inks_used(bytes(buf), size), 0b0001)  # white only; padding is not a pixel
        buf[0] = 0x80  # one black pixel
        buf[plane + 3] = 0x10  # one accent pixel, last pixel of row 2
        self.assertEqual(R.inks_used(bytes(buf), size), 0b0111)
        buf = bytearray([0xFF, 0xF0] * 2 + [0] * plane)  # all black
        self.assertEqual(R.inks_used(bytes(buf), size), 0b0010)


class TestChoose(unittest.TestCase):
    rf = R.parse_modes(tlv0f())

    def test_choices(self):
        self.assertEqual(R.choose(self.rf, "auto", BW), [3])  # the quick clean one, not the shadow-leaving fastest
        self.assertEqual(R.choose(self.rf, "auto", BWR), [1])  # red needs a colour mode
        self.assertEqual(R.choose(self.rf, "fastest", BW), [4])
        self.assertEqual(R.choose(self.rf, "fastest", BWR), [1])
        self.assertEqual(R.choose(self.rf, "best", BW), [0])
        self.assertEqual(R.choose(self.rf, "preview", BWR), [4, 1])  # ends with the quickest clearing colour mode
        self.assertEqual(R.choose(self.rf, "preview", BW), [4, 2])
        wear = R.parse_modes(tlv0f(MODES[:2] + [entry(5, R.CAP_UNBALANCED, BW, 1.6, max_row=5)]))
        self.assertEqual(R.choose(wear, "auto", BW), [1])  # never the unbalanced one
        self.assertEqual(R.choose(wear, "fastest", BW), [5])
        self.assertEqual(R.choose(wear, "preview", BW), [5, 1])
        self.assertEqual(R.choose(self.rf, "mode:2", BWR), [2])  # by hand: as asked
        with self.assertRaises(ValueError):
            R.choose(self.rf, "mode:9", BW)
        with self.assertRaises(ValueError):
            R.choose(self.rf, "sparkles", BW)
        self.assertEqual(R.choose(None, "fastest", BW), [0])  # tags without TLV 0F

    def test_temperature_experimental_weak_keep(self):
        cold = R.parse_modes(tlv0f(MODES[:3] + [entry(3, 0, BW, 2.3, tmin=10)]))
        self.assertEqual(R.choose(cold, "auto", BW, temp=5), [2])
        self.assertEqual(R.choose(cold, "auto", BW, temp=20), [3])
        exp = R.parse_modes(tlv0f(MODES[:1] + [entry(5, R.CAP_EXPERIMENTAL, BWR, 1)]))
        self.assertEqual(R.choose(exp, "fastest", BW), [0])
        self.assertEqual(R.choose(exp, "mode:5", BW), [5])
        weak = R.parse_modes(tlv0f(MODES[:1] + [entry(6, R.CAP_WEAK, BWR, 12)]))
        self.assertEqual(R.choose(weak, "auto", BWR), [0])
        self.assertEqual(R.choose(weak, "auto", BW), [6])
        keep = R.parse_modes(tlv0f(MODES[:1] + [entry(7, R.CAP_KEEPS_OTHER, BW, 3)]))
        self.assertEqual(R.choose(keep, "auto", BW, screen_inks=BW), [7])
        self.assertEqual(R.choose(keep, "auto", BW, screen_inks=BWR), [0])  # red on screen would stay
        self.assertEqual(R.choose(keep, "auto", BW), [0])  # unknown screen: assume the worst
        noseq = R.parse_modes(tlv0f(flags=R.RF_REDRAW_OPTS))
        self.assertEqual(R.choose(noseq, "preview", BW), [0])

    def test_clearing_and_options(self):
        self.assertEqual(R.clearing_mode(self.rf, screen_inks=BW), 2)
        self.assertEqual(R.clearing_mode(self.rf, screen_inks=BWR), 1)
        self.assertEqual(R.clearing_mode(self.rf), 1)  # unknown screen: all inks
        self.assertEqual(R.options([0]), b"")
        self.assertEqual(R.options([4, 2], 3), bytes([1, 2, 4, 2, 3, 1, 3]))
        self.assertEqual(R.options([0], 3), bytes([3, 1, 3]))


class TestCoordinator(unittest.TestCase):
    def setUp(self):
        t = paired_tag(MAC, caps=0x25, fw=0x0108, temp=20, last_seen=time.time())
        t["info"]["refresh"] = R.parse_modes(tlv0f())
        self.d = tempdata({MAC: t, "0000021c0a0b0c12": paired_tag("0000021c0a0b0c12", caps=0x25)})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.c.links = {"02aa00fffe000001": self.l1}

    def tearDown(self):
        cleanup(self.d)

    def test_image_options_and_done(self):
        t = self.c.tag(MAC)
        iid = self.c.set_image(MAC, bytes(9472), b"png")  # all white: b/w is enough
        b, _, _ = cmdqueue.cmd_bytes(t)
        self.assertEqual(b[11:], bytes([1, 1, 3]))
        self.assertEqual(t["inks_by_image"][str(iid)], 0b0001)
        self.c.set_refresh(MAC, choice="best", clear_after=4)
        self.c.set_image(MAC, bytes(9472), b"png")
        self.assertEqual(cmdqueue.cmd_bytes(t)[0][11:], bytes([3, 1, 4]))
        self.c.set_image(MAC, bytes(9472), b"png", refresh_choice="preview")
        self.assertEqual(cmdqueue.cmd_bytes(t)[0][11:], bytes([1, 2, 4, 2, 3, 1, 4]))  # white only: b/w modes
        with self.assertRaises(ValueError):
            self.c.set_refresh(MAC, choice="mode:9")
        # a tag without TLV 0F: IMAGE exactly as before
        u = self.c.tag("0000021c0a0b0c12")
        self.c.set_image(u["mac"], bytes(9472), b"png", refresh_choice="fastest")
        self.assertEqual(len(cmdqueue.cmd_bytes(u)[0]), 11)
        # what ran
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, 2000, checkin_body(
            fw=0x0108, tlvs=tlv(4, b"\x25") + tlv(9, struct.pack("<BHB", 0, 300, 0)))))
        v = self.c.tag_view(t)
        self.assertEqual(v["refresh"]["last"]["mode"], 0)
        self.assertEqual(v["refresh"]["choice"], "best")
        self.assertIsNotNone(v["refresh"]["last_clear_at"])
        self.assertTrue(v["supports"]["clean"])
        self.assertIsNone(self.c.tag_view(u)["refresh"])

    def test_clean_command_and_schedule(self):
        t = self.c.tag(MAC)
        it = self.c.command(MAC, "clean")
        self.assertEqual(bytes.fromhex(it["bytes"]), bytes([proto.CMD_REDRAW, 0, 1, 1, 1]))  # unknown screen: mode 1
        cmdqueue.remove(t, it["id"])
        with self.assertRaises(ValueError):
            self.c.command("0000021c0a0b0c12", "clean")
        self.c.set_refresh(MAC, clean_every_h=1)
        now = time.time()
        t["refresh_last"] = {"mode": 3, "time_s": 2.3, "since_clear": 2, "at": now}
        t["last_clear_at"] = now - 1800
        self.c._clean_due(now)
        self.assertFalse(any(i["name"] == "clean" for i in t.get("queue") or []))
        t["last_clear_at"] = now - 3700
        self.c._clean_due(now)
        self.c._clean_due(now)
        self.assertEqual(sum(i["name"] == "clean" for i in t["queue"]), 1)


if __name__ == "__main__":
    unittest.main()

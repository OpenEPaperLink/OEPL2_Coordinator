# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Segmented displays (segments.py, identify TLV 17, command 19) and digit pairing codes."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata, tlv
import aplink
import cmdqueue
import coordinator
import proto
import segments

MAC = "840b2d00000a0131"  # a segmented tag's shape (OEPL mac_format 2, suffix 0131), not a real one
NAMES = b"bg,lpound,lone,ldot,lpence,spound,sone,sdot,spence,diamond,arrow,star,circle,square"
# what the SEG_UK firmware sends (tag/ident.c kSegDesc)
DESC = bytes([1, 10, 14, 3, 0, 4, 0, 3, 1, 2, 6, 4, 1, 7, 1, 6, 4, 2, 2, 0xFF, 0xFF, 0xFF]) + NAMES
LAYOUT = segments.parse_desc(DESC)


def seg_tag():
    t = paired_tag(MAC, hw=0xF0, caps=0x25, fw=0x002B, last_seen=time.time())
    t["info"] = {"hw_type": 0xF0, "fw": 0x002B, "ota_type": "oepl2-zbs243-SEG_UK", "build": "SEG_UK",
                 "features": ["temperature", "battery", "storage", "segments"], "segments": LAYOUT}
    return t


class TestLayout(unittest.TestCase):
    def test_parse(self):
        info = proto.parse_ident(tlv(0x0A, struct.pack("<H", (1 << 4) | (1 << 5) | (1 << 9) | (1 << 14))) +
                                 bytes([0x17, len(DESC)]) + DESC)
        self.assertIn("segments", info["features"])
        lay = info["segments"]
        self.assertEqual(lay["digits"], 10)
        self.assertEqual(len(lay["icons"]), 14)
        self.assertEqual(lay["icons"][0], "bg")
        self.assertEqual([(g["kind"], g["first"], g["count"], g["dot"], g["one"]) for g in lay["groups"]],
                         [("large", 0, 4, "ldot", "lone"), ("small", 6, 4, "sdot", "sone"),
                          ("smallest", 4, 2, None, None)])
        self.assertIsNone(segments.parse_desc(b"\x02\x0a"))
        self.assertIsNone(segments.parse_desc(bytes([1, 4, 1, 1, 2, 4, 0, 0, 0, 0])))  # group past the digits

    def test_render(self):
        d, m = segments.render(LAYOUT, ["12.34", "56.7", "P1"], ["star"])
        self.assertEqual(d[:4], [0x06, 0x5B, 0x4F, 0x66])
        self.assertEqual(d[4:6], [0x73, 0x06])           # P1 in the smallest row
        self.assertEqual(d[6:], [0x6D, 0x7D, 0x07, 0])  # aligned on the point: "56.7 "
        self.assertEqual(m, (1 << 3) | (1 << 7) | (1 << 11))  # both decimal points, the star
        d, m = segments.render(LAYOUT, {"large": "123.45"})  # a leading 1 uses the large row's "1"
        self.assertEqual(d[:4], [0x5B, 0x4F, 0x66, 0x6D])
        self.assertEqual(m, (1 << 2) | (1 << 3))
        d, _ = segments.render(LAYOUT, ["5.6"])
        self.assertEqual(d[:4], [0, 0x6D, 0x7D, 0])  # " 5.6 "
        d, _ = segments.render(LAYOUT, ["42"])
        self.assertEqual(d[:4], [0, 0, 0x66, 0x5B])  # right-aligned without a point
        for bad in (["23456"], ["234.5"], ["1.234"], ["12.3.4"], [""] * 4, ["", "", "1.2"], {"medium": "1"}, ["@"]):
            with self.assertRaises(ValueError, msg=bad):
                segments.render(LAYOUT, bad)
        with self.assertRaises(ValueError):
            segments.render(LAYOUT, icons=["heart"])

    def test_inverted(self):
        d, m = segments.render(LAYOUT, ["8"], inverted=True)
        self.assertEqual(d[3], 0)        # the 8 is white: every segment off
        self.assertEqual(d[0], 0x7F)     # blank digits black: invisible on the black background
        self.assertEqual(m, (1 << 14) - 1)  # icons black (invisible), and the background

    def test_encode(self):
        b = segments.encode(7, [1] * 10, 0x0801)
        self.assertEqual(b, bytes([19, 7, 0, 0, 0]) + bytes([1] * 10) + bytes([1, 8]))
        self.assertLessEqual(len(b), 24)  # the AP's MAX_CMD


class TestCode(unittest.TestCase):
    def test_digits(self):
        self.assertEqual(proto.check_code("1760-0890-3448-6408"), ("1760089034486408", "ok"))  # shown by the tag
        self.assertEqual(proto.check_code("1760-0890-3448-6409")[1], "typo")
        self.assertEqual(proto.check_code("1760-0890-3448-640")[1], "short")
        self.assertEqual(proto.check_code("1760-0890-3448-64081")[1], "long")
        self.assertEqual(proto.check_code("1760-0890-3448-640a")[1], "bad")
        self.assertEqual(proto.normalize_code("1760 0890 3448 6408"), "176008903448640")
        self.assertEqual(proto.luhn_digit("7992739871"), "3")  # the textbook example
        # the KDF is the same: 15 ASCII characters and a zero byte
        self.assertEqual(len(proto.pairing_key("1760-0890-3448-6408", proto.mac_bytes(MAC))), 16)
        self.assertEqual(proto.check_code("chbs-cvak-mnpq-rstu")[1] in ("ok", "typo"), True)  # letters as before


class TestCoordinator(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: seg_tag(), "0000021c0a0b0c12": paired_tag("0000021c0a0b0c12", caps=0x25)})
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
            fw=0x002B, flags=flags, ack=t.get("last_ack_seq", 0) if ack is None else ack, tlvs=tlv(4, b"\x25") + tlvs)))

    def items(self):
        return [i for i in self.c.tag(MAC).get("queue") or [] if i["name"] == "segments"]

    def test_send_ack_and_reboot(self):
        t = self.c.tag(MAC)
        it = self.c.command(MAC, "segments", {"groups": {"large": "12.34", "smallest": "P1"}, "icons": ["lpound"]})
        self.assertEqual(it["label"], "segments: 12.34 | P1 + lpound")
        b, seq, _ = cmdqueue.cmd_bytes(t)
        self.assertEqual(b[0], 19)
        self.assertEqual(struct.unpack("<I", b[1:5])[0], it["content_id"])
        self.assertEqual(len(b), 17)
        # newer content replaces content that has not gone out (the first one is active: it stays)
        self.c.command(MAC, "segments", {"groups": ["1"]})
        self.c.command(MAC, "segments", {"groups": ["2"]})
        self.assertEqual([i["args"]["groups"] for i in self.items()], [["12.34", "", "P1"], ["2"]])
        self.checkin(tlv(6, struct.pack("<I", it["content_id"])), ack=seq)
        self.assertEqual(t["segments"]["groups"], ["12.34", "", "P1"])
        v = self.c.tag_view(t)["segments"]
        self.assertEqual(v["layout"]["digits"], 10)
        self.assertEqual(v["pending"]["groups"], ["2"])
        self.assertTrue(self.c.tag_view(t)["supports"]["segments"])
        self.checkin(ack=self.items()[0]["seq"])
        self.assertEqual(t["segments"]["groups"], ["2"])
        # a reboot: the content goes again
        self.checkin(flags=proto.CI_BOOT)
        q = self.items()
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]["args"]["groups"], ["2"])
        self.assertIn("after a reboot", q[0]["label"])
        self.checkin(flags=proto.CI_BOOT)  # queued already: not twice
        self.assertEqual(len(self.items()), 1)

    def test_unpair_forgets_content(self):
        t = self.c.tag(MAC)
        self.c.command(MAC, "segments", {"groups": ["1"]})
        self.checkin(ack=self.items()[0]["seq"])
        self.assertIn("segments", t)
        u = self.c.command(MAC, "unpair")
        self.checkin(ack=u["seq"] if u.get("seq") else cmdqueue.head(t)["seq"])
        self.assertNotIn("segments", t)

    def test_refusals(self):
        with self.assertRaises(ValueError):
            self.c.command("0000021c0a0b0c12", "segments", {"groups": ["1"]})
        with self.assertRaises(ValueError):
            self.c.command(MAC, "segments", {"groups": ["123456"]})
        with self.assertRaises(ValueError):
            self.c.set_image(MAC, b"", b"")
        with self.assertRaises(ValueError):
            self.c.set_firmware(MAC, b"\x02" * 2000)
        with self.assertRaises(ValueError):
            self.c.set_nfc(MAC, [])
        t = self.c.tag(MAC)
        self.assertIsNone(self.c.tag_fw_update(t))
        self.assertEqual(self.c.tag_view(t)["type"], "segmented, 10 digits")


class TestFirmware(unittest.TestCase):
    """A segmented tag takes firmware only when it reports FW_MAX (TLV 18: staged in its internal flash)."""
    def setUp(self):
        self.d = tempdata({MAC: seg_tag()})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.c.links = {"02aa00fffe000001": FakeLink("02aa00fffe000001")}

    def tearDown(self):
        cleanup(self.d)

    @staticmethod
    def image(size=30000, build="SEG_UK", ver="002C"):
        b = bytearray(b"\x02\x10\x00" + bytes(size - 3))
        m = ("OEPL2-FW/%s/%s" % (build, ver)).encode() + b"\0"
        b[0x2000:0x2000 + len(m)] = m
        return bytes(b)

    def test_parse(self):
        self.assertEqual(proto.parse_ident(bytes([0x18, 4]) + struct.pack("<I", 0x7C00))["fw_max"], 0x7C00)

    def test_needs_fw_max(self):
        with self.assertRaises(ValueError):
            self.c.set_firmware(MAC, self.image())
        self.c.tag(MAC)["info"]["fw_max"] = 0x7C00
        fw = self.c.set_firmware(MAC, self.image())
        self.assertEqual((fw["build"], fw["version"]), ("SEG_UK", 0x2C))
        q = [i for i in self.c.tag(MAC)["queue"] if i["kind"] == "firmware"]
        self.assertTrue(q and q[0]["flags"] & proto.IMG_FLAG_AUTH_ONLY)
        with self.assertRaises(ValueError):  # more than the tag has room for, forced or not
            self.c.set_firmware(MAC, self.image(0x7C01), force=True)
        with self.assertRaises(ValueError):
            self.c.set_image(MAC, b"", b"")  # still no pictures


if __name__ == "__main__":
    unittest.main()


class TestFont(unittest.TestCase):
    def test_cases_differ_where_seven_segments_can(self):
        import segments
        for up, lo in ("Hh", "Uu", "Oo", "Cc", "Nn", "Ii", "Aa", "Ee", "Ll", "Jj"):
            self.assertNotEqual(segments.char_segments(up), segments.char_segments(lo), up + lo)
        self.assertEqual(segments.char_segments("h"), 0x74)  # c e f g
        self.assertEqual(segments.char_segments("u"), 0x1C)  # c d e
        self.assertEqual(segments.char_segments("o"), 0x5C)  # c d e g
        self.assertEqual(segments.char_segments("r"), segments.char_segments("R"))  # no readable capital R
        self.assertEqual(segments.char_segments("?"), 0x53)
        with self.assertRaises(ValueError):
            segments.char_segments("€")

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The M3 setup wizard (m3setup.py) against a simulated tag in setup mode."""
import struct
import unittest
import zlib

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, tempdata, tlv

import aplink  # noqa: E402
import coordinator  # noqa: E402
import m3setup  # noqa: E402
import m3types  # noqa: E402
import proto  # noqa: E402

SMAC = "000053541a2b3c4d"
UICR_ID = bytes.fromhex("49B6777E")  # the 2.2" dump's id bytes
LABEL = m3types.fw_mac(UICR_ID, 0xB190)


def ev_setup_join(mac, rssi=-55):
    return proto.mac_bytes(mac) + struct.pack("bB", rssi, 10) + struct.pack("<BBHHHBBB", 2, 0, 0x0231, 0, 0, 2, 0x03, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.c.links = {"02aa00fffe000001": self.l1}
        self.now = 1000.0
        self.c.setup.clock = lambda: self.now
        self.ctr = 0
        self.ack = 0

    def tearDown(self):
        cleanup(self.d)

    def join(self, mac=SMAC):
        self.c._on_event(self.l1, aplink.E_JOIN, ev_setup_join(mac))

    def checkin(self, mac=SMAC, setup=None, flags=0):
        """One check-in; it acknowledges the command the AP holds for it (the active queue item), as the tag does."""
        self.ctr += 1
        t = self.c.tag(mac)
        h = t["queue"][0] if t and t.get("queue") else None
        sent = h["seq"] if h and h.get("seq") is not None else 0
        tl = tlv(0x0B, bytes(setup)) if setup else b""
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(mac, self.ctr, checkin_body(ack=self.ack, flags=flags, tlvs=tl),
                                                               sent_seq=sent))
        if sent:
            self.ack = sent  # carried out: the next check-in says so

    def paired(self):
        self.c.set_pairing(True)
        self.c.setup.arm()
        self.join()
        self.c.setup.pick(SMAC)
        self.checkin()
        return self.c.tag(SMAC)


class TestSetup(Base):
    def test_not_listed_as_a_new_tag(self):
        self.c.set_pairing(True)
        self.join()
        self.assertIsNone(self.c.tag(SMAC))
        self.assertEqual([h["mac"] for h in self.c.setup.view()["heard"]], [SMAC])

    def test_pick_needs_arming_and_rate(self):
        self.c.set_pairing(True)
        self.join()
        with self.assertRaises(ValueError):
            self.c.setup.pick(SMAC)  # not armed
        self.c.setup.arm()
        self.c.setup.pick(SMAC)
        self.assertEqual(self.c.tag(SMAC)["state"], "accepting")
        self.assertFalse(self.c.setup.armed())  # one tag per arming
        other = "0000535400000001"
        self.join(other)
        self.c.setup.arm()
        with self.assertRaises(ValueError):
            self.c.setup.pick(other)  # one per 5 minutes
        self.now += m3setup.RATE_S
        self.c.setup.arm()
        self.join(other)
        self.c.setup.pick(other)

    def test_accept_frame(self):
        self.c.set_pairing(True)
        self.c.setup.arm()
        self.join()
        self.c.setup.pick(SMAC)
        p = self.l1.of(aplink.M_JOIN_SET)[-1]
        self.assertEqual(proto.mac_str(p[:8]), SMAC)
        f = proto.Frame(p[9:])
        ks = proto.pairing_key(proto.SETUP_CODE, proto.mac_bytes(SMAC))
        body = f.open(ks, proto.KEYID_SETUP)
        self.assertEqual(body[:16].hex(), self.c.accepts[SMAC]["kt"].hex())
        self.assertEqual(struct.unpack("<H", body[25:27])[0], m3setup.SETUP_INTERVAL)
        self.assertIsNone(f.open(proto.pairing_key("abcdefghijkmnpq", proto.mac_bytes(SMAC)), proto.KEYID_SETUP))

    def test_whole_flow(self):
        t = self.paired()
        self.assertEqual(t["state"], "paired")
        self.assertEqual(t["setup"]["phase"], "label")
        with self.assertRaises(ValueError):
            self.c.setup.label(SMAC, LABEL[:-1] + "%X" % (int(LABEL[-1], 16) ^ 1))  # a typo in the check digit
        v = self.c.setup.label(SMAC, LABEL)
        self.assertEqual(v["phase"], "template")
        idx = v["templates"][0]["index"]
        self.assertTrue(all(m3types.dump_bytes(m3types.DUMPS[x["index"]][1])[0x16] == 0x41 for x in v["templates"]))
        self.c.setup.stage(SMAC, idx)
        q = t["queue"]
        self.assertEqual([i["args"]["op"] for i in q], ["stage", "stage", "test_card"])
        ip = bytes.fromhex(t["setup"]["infopage"])
        self.assertEqual(ip[:4], UICR_ID)
        self.assertEqual(ip[32:], b"\xff" * 96)
        self.assertEqual(bytes.fromhex(q[0]["bytes"])[:4], bytes([proto.CMD_SETUP, 0x07, 1, 0]))
        self.assertEqual(bytes.fromhex(q[0]["bytes"])[4:], ip[:16])
        self.assertLessEqual(max(len(bytes.fromhex(i["bytes"])) for i in q), 24)
        for _ in range(6):  # each command: one check-in brings it, the next acknowledges it
            self.checkin()
        self.assertEqual(t["queue"], [])
        self.checkin(setup=[0x03, 3, 1, 100, 0])  # the card is drawn
        self.assertEqual(t["setup"]["phase"], "confirm_card")
        self.c.setup.commit(SMAC)
        cb = bytes.fromhex(t["queue"][0]["bytes"])
        self.assertEqual(struct.unpack("<I", cb[3:7])[0], zlib.crc32(ip))
        self.checkin()
        self.checkin(setup=[0x08, 4, 1, 100, 0])
        self.assertEqual(t["setup"]["phase"], "selftest")
        self.assertEqual(t["queue"][0]["args"]["op"], "selftest")
        self.checkin()
        self.checkin()  # acknowledged: the tag reboots on the written infopage
        self.checkin(flags=proto.CI_BOOT)
        self.checkin(setup=[0x09, 0, 1, 100, 0])
        self.assertEqual(t["setup"]["phase"], "confirm_selftest")
        self.c.setup.finish(SMAC)
        self.checkin()
        self.assertIsNotNone(self.c.tag(SMAC))
        self.checkin()  # ABORT acknowledged: the session goes
        self.assertIsNone(self.c.tag(SMAC))
        self.assertIn(aplink.M_TAG_DEL, [k for k, _ in self.l1.sent[-5:]])
        # the tag starts again with its real MAC and asks to join like any new tag
        real = ("0000" + LABEL).lower()
        self.c.set_pairing(True)
        self.c._on_event(self.l1, aplink.E_JOIN, proto.mac_bytes(real) + struct.pack("bB", -50, 10) +
                         struct.pack("<BBHHHBBB", 2, 0x41, 0x0231, 200, 200, 3, 1, 0))
        self.assertIn("set up", self.c.tag(real)["note"])

    def test_note_for_a_listed_tag(self):
        """A tag that was paired before (the record is still there) and then set up gets the note too."""
        real = ("0000" + LABEL).lower()
        self.c.state["tags"][real] = {"mac": real, "alias": "old", "state": "paired", "key": "00" * 16, "queue": [],
                                      "cmd_seq": 0, "image_id": 0, "interval": 30, "first_seen": 1.0}
        self.c.setup.finished[real] = self.now
        self.c._on_event(self.l1, aplink.E_JOIN, proto.mac_bytes(real) + struct.pack("bB", -50, 10) +
                         struct.pack("<BBHHHBBB", 2, 0x41, 0x0231, 200, 200, 3, 1, 0))
        t = self.c.tag(real)
        self.assertEqual(t["state"], "pending")
        self.assertIn("set up", t["note"])

    def test_commit_refused_goes_back(self):
        t = self.paired()
        self.c.setup.label(SMAC, LABEL)
        self.c.setup.stage(SMAC, t["setup"]["templates"][0]["index"])
        for _ in range(6):  # each command: one check-in brings it, the next acknowledges it
            self.checkin()
        self.checkin(setup=[0x03, 3, 1, 100, 0])
        self.c.setup.commit(SMAC)
        self.checkin()
        self.checkin(setup=[0x08, 4, 2, 100, 2])  # not blank
        self.assertEqual(t["setup"]["phase"], "confirm_card")
        self.assertIn("not blank", t["setup"]["error"])

    def test_abort_before_joining(self):
        self.c.set_pairing(True)
        self.c.setup.arm()
        self.join()
        self.c.setup.pick(SMAC)
        self.c.setup.finish(SMAC, abort=True)
        self.assertIsNone(self.c.tag(SMAC))

    def test_quiet_session_forgotten(self):
        self.paired()
        self.now += m3setup.QUIET_S + 1
        self.c.setup.tick(self.now)
        self.assertIsNone(self.c.tag(SMAC))

    def test_steps_in_order(self):
        self.paired()
        with self.assertRaises(ValueError):
            self.c.setup.stage(SMAC, 0)  # no label yet
        with self.assertRaises(ValueError):
            self.c.setup.commit(SMAC)
        with self.assertRaises(ValueError):
            self.c.setup.finish(SMAC)
        self.c.setup.finish(SMAC, abort=True)  # giving up is always possible


if __name__ == "__main__":
    unittest.main()


class TestManualPure(unittest.TestCase):
    def test_candidates(self):
        import m3manual
        self.assertEqual(m3manual.resolution_candidates(mm_w=163.2, mm_h=97.9)[0], (800, 480))  # a 7.5" panel
        self.assertEqual(m3manual.resolution_candidates(640, 384), [(640, 384)])
        self.assertEqual(m3manual.mac_suffix("04030201BC9A"), 0xBC90)
        self.assertEqual(m3manual.mac_suffix(LABEL), 0xB190)
        self.assertIsNone(m3manual.orient({}, "tl", False))
        self.assertTrue(m3manual.orient({}, "tr", True)["mh"])
        self.assertTrue(m3manual.orient({}, "tr", False)["dir"])
        self.assertEqual(m3manual.image_turns({"turns": 0}, "tr")["turns"], 3)
        self.assertIsNone(m3manual.image_turns({"turns": 1}, "tl"))

    def test_infopage(self):
        import m3manual
        cfg = {"family": "uc8179", "w": 800, "h": 480, "colours": "BWR", "suffix": 0xBC90}
        ip = m3manual.infopage(bytes.fromhex("21763e05"), cfg, {"model": "EL075H3BRA", "type_name": "test"})
        self.assertEqual(len(ip), 128)
        self.assertEqual((ip[0x09], ip[0x50:0x52], ip[0x60:0x62]), (0x10, b"OD", b"OL"))
        self.assertEqual(ip[0x20:0x50], b"\xff" * 0x30)


class TestManualFlow(Base):
    def done(self, op, state=1, err=0):
        self.checkin(setup=[op, 0, state, 100, err])

    def drain(self):
        for _ in range(2 * len(self.c.tag(SMAC)["queue"]) + 2):
            if not self.c.tag(SMAC)["queue"]:
                break
            self.checkin()

    def test_unknown_type(self):
        t = self.paired()
        v = self.c.setup.label(SMAC, LABEL, manual=True)
        self.assertEqual(v["phase"], "describe")
        self.c.setup.describe(SMAC, {"colours": "BWR", "width": 640, "height": 384, "model": "EL068H3WRA",
                                     "type_name": "M3 Lite 6.8"})
        s = t["setup"]
        self.assertEqual((s["phase"], s["manual"]["cfg"]["family"]), ("attempt", "uc8179"))
        self.drain()
        self.done(0x03, state=2, err=5)  # no refresh with this driver: the next one by itself
        self.assertEqual(s["manual"]["cfg"]["family"], "uc8159")
        n_before = len(t["queue"])
        self.assertEqual(n_before, 3)  # only the stock part and the display block changed, plus the card
        self.drain()
        self.done(0x03)
        self.assertEqual(s["phase"], "feedback")
        self.c.setup.feedback(SMAC, "card")
        self.drain()
        self.done(0x03)
        self.assertEqual(s["phase"], "measure")
        self.c.setup.measure(SMAC, {"right": 600, "right_ticks": 4, "bottom": 350, "bottom_ticks": 3, "left": 0,
                                    "top": 0, "corner1": "tl", "mirrored": False})
        self.assertEqual((s["manual"]["cfg"]["w"], s["manual"]["cfg"]["h"]), (640, 384))  # all of it showed
        self.drain()
        self.done(0x03)
        self.assertEqual(s["phase"], "confirm_manual")
        self.c.setup.confirm_manual(SMAC, True)
        self.assertEqual(s["phase"], "identify")
        t["info"] = {"width": 640, "height": 384, "rotation": 0, "colors": [[255, 255, 255], [0, 0, 0], [255, 0, 0]],
                     "formats": ["raw2bpp"]}
        self.c.setup.on_identify(t)
        self.assertEqual(s["phase"], "image")
        self.c.setup.image_feedback(SMAC, "tl")
        self.assertEqual(s["phase"], "confirm_card")
        ip = bytes.fromhex(s["infopage"])
        self.assertEqual(ip[0x60:0x62], b"OL")
        self.assertEqual(ip[0x64:0x6e], b"EL068H3WRA")
        self.c.setup.commit(SMAC)
        q = [i for i in t["queue"] if (i.get("args") or {}).get("op") == "commit"]
        self.assertEqual(struct.unpack("<I", bytes.fromhex(q[0]["bytes"])[3:7])[0], zlib.crc32(ip))

    # a factory infopage of a type the firmware doesn't know (SETUP_REPORT): it stays, the wizard adds its blocks
    STOCK = UICR_ID + bytes.fromhex("1404050400" "19" "01" "1803" "1001" "380007" "819d" "0000" "7e") + b"\xff" * 9

    def reported(self, t, used=0x03):
        t["info"] = {"setup_report": {"stock": self.STOCK.hex(), "used": used}}

    def test_stock_kept(self):
        t = self.paired()
        self.reported(t)
        v = self.c.setup.label(SMAC, LABEL)  # no template for it: manual, with the stock part's values
        self.assertEqual(v["phase"], "describe")
        self.assertEqual((v["stock"]["width"], v["stock"]["height"], v["stock"]["colours"]), (792, 272, "BWR"))
        self.c.setup.describe(SMAC, {"colours": "BWR", "width": 792, "height": 272, "model": "EL058H3BRA"})
        s = t["setup"]
        self.assertEqual(s["manual"]["cfg"]["family"], "ssd_b")  # the stock controller byte (0x19) first
        self.assertEqual(m3setup.m3manual.family_order("BWR", 792, 272, 0x19)[:2], ["ssd_b", "ssd_dual"])
        ip = bytes.fromhex(s["infopage"])
        self.assertEqual(ip[0:32], self.STOCK)
        self.assertEqual(ip[0x50:0x52], b"OD")
        self.assertEqual(ip[0x64:0x6e], b"EL058H3BRA")
        staged = [bytes.fromhex(i["bytes"])[3] for i in t["queue"] if (i.get("args") or {}).get("op") == "stage"]
        self.assertIn(0, staged)  # the staged copy starts erased: the stock part is staged (the commit skips it)

    def test_stock_other_tag(self):
        t = self.paired()
        self.reported(t)
        with self.assertRaises(ValueError):
            self.c.setup.label(SMAC, m3types.fw_mac(bytes.fromhex("01020304"), 0xB190))

    def test_display_area_used(self):
        t = self.paired()
        self.reported(t, used=0x23)
        with self.assertRaises(ValueError):
            self.c.setup.label(SMAC, LABEL)

    def test_label_block_kept(self):
        t = self.paired()
        self.reported(t, used=0xC3)
        self.c.setup.label(SMAC, LABEL)
        self.c.setup.describe(SMAC, {"colours": "BWR", "width": 792, "height": 272, "model": "EL058H3BYA"})
        s = t["setup"]
        self.assertEqual(bytes.fromhex(s["infopage"])[0x60:0x80], b"\xff" * 32)
        self.assertIn("label info already", s["error"])

    def test_parse_report(self):
        v = bytes([0x01, 32]) + self.STOCK + bytes([0x02, 1, 0x23])
        r = proto.parse_ident(bytes([20, len(v)]) + v)["setup_report"]
        self.assertEqual((r["stock"], r["used"]), (self.STOCK.hex(), 0x23))

    def test_sideways_tried_first(self):
        t = self.paired()
        self.c.setup.label(SMAC, LABEL, manual=True)
        self.c.setup.describe(SMAC, {"colours": "BWR", "width": 522, "height": 152})
        s = t["setup"]
        fam = s["manual"]["cfg"]["family"]
        self.drain()
        self.done(0x03)
        self.c.setup.feedback(SMAC, "garbage")  # first: the same driver with the lines the other way
        self.assertEqual((s["manual"]["cfg"]["family"], s["manual"]["cfg"]["dir"]), (fam, True))
        self.drain()
        self.done(0x03)
        self.c.setup.feedback(SMAC, "garbage")  # then the next driver, the usual way round
        self.assertNotEqual(s["manual"]["cfg"]["family"], fam)
        self.assertFalse(s["manual"]["cfg"]["dir"])

    def test_share_url(self):
        import urllib.parse
        t = self.paired()
        self.c.setup.label(SMAC, LABEL, manual=True)
        self.c.setup.describe(SMAC, {"colours": "BWR", "width": 640, "height": 384, "model": "EL068H3WRA"})
        self.drain()
        self.done(0x03, state=2, err=5)  # no refresh: the next driver
        self.drain()
        self.done(0x03)
        self.c.setup.feedback(SMAC, "card")
        s = t["setup"]
        s["phase"] = "confirm_selftest"
        url = self.c.setup.session_view(t)["share_url"]
        self.assertTrue(url.startswith("https://github.com/OpenEPaperLink/Tag_FW_nRF52811/issues/new?"))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        body, title = q["body"][0], q["title"][0]
        self.assertIn("EL068H3WRA", title)
        self.assertIn("640 x 384", body)
        for secret in (LABEL, LABEL[:8], UICR_ID.hex(), UICR_ID.hex(" ").upper()):
            self.assertNotIn(secret.lower(), body.lower())  # nothing of the MAC
        self.assertIn("UC8179 | 640 x 384 | no refresh", body)  # the first try as it was, not the last settings
        self.assertIn("UC8159", body)

    def test_probe(self):
        import m3manual
        v = bytes([1, 32]) + self.STOCK + bytes([2, 1, 3, 3, 5, 2, 1, 1, 0x2c, 0x01, 4, 6, 0xef, 0x40, 0x14, 0x00, 0x04, 0x30])
        r = proto.parse_ident(bytes([20, len(v)]) + v)["setup_report"]
        self.assertEqual(r["busy"], {"pullup": 0, "pulldown": 1, "first": 1, "settled": 1, "ms": 300})
        self.assertEqual(r["hw"], {"flash_id": "ef4014", "flash_kb": 1024, "nfc": 0x30})
        self.assertEqual(m3manual.busy_kind(r["busy"]), "uc")
        self.assertEqual(m3manual.busy_kind({"pullup": 0, "pulldown": 0, "first": 1, "settled": 0, "ms": 3}), "ssd")
        self.assertEqual(m3manual.busy_kind({"pullup": 1, "pulldown": 0, "first": 1, "settled": 1, "ms": 0}), "none")
        self.assertEqual(m3manual.family_order("BWR", 296, 160, kind="uc")[0], "uc8151")  # small: SSD first normally
        self.assertEqual(m3manual.family_order("BWR", 296, 160, kind="ssd")[0], "ssd_a")
        self.assertEqual(m3manual.family_order("BWR", 800, 480, kind="ssd")[0], "ssd_b")

    def test_probe_sent_and_used(self):
        t = self.paired()
        self.c.setup.label(SMAC, LABEL, manual=True)
        self.assertTrue(any((i.get("args") or {}).get("op") == "probe" for i in t["queue"]))
        t["info"] = {"setup_report": {"busy": {"pullup": 0, "pulldown": 0, "first": 0, "settled": 0, "ms": 2}}}
        self.assertEqual(self.c.setup.session_view(t)["probe"], "ssd")
        self.c.setup.describe(SMAC, {"colours": "BWR", "width": 800, "height": 480})
        self.assertEqual(t["setup"]["manual"]["cfg"]["family"], "ssd_b")  # SSD first, although 800x480 favours UC8179

    def test_probe_unknown_on_old_firmware(self):
        t = self.paired()
        self.c.setup.label(SMAC, LABEL, manual=True)
        self.drain()
        self.done(0x01, state=2, err=7)  # unknown op
        self.assertIsNone(t["setup"].get("error"))
        self.assertEqual(t["setup"]["phase"], "describe")

    def test_buttons_and_led(self):
        t = self.paired()
        self.c.setup.label(SMAC, LABEL, manual=True)
        v = self.c.setup.find_buttons(SMAC)
        self.assertTrue(v["watching"])
        q = [bytes.fromhex(i["bytes"]) for i in t["queue"] if (i.get("args") or {}).get("op") == "watch_pins"]
        self.assertEqual(q[0][1], 0x06)
        sub = bytes([5, 4]) + ((1 << 28) | (1 << 29)).to_bytes(4, "little")
        t["info"] = {"setup_report": proto.parse_ident(bytes([20, len(sub)]) + sub)["setup_report"]}
        self.drain()
        self.done(0x06)
        v = self.c.setup.session_view(t)
        self.assertEqual((v["pins_seen"], v["watching"]), ([28, 29], False))
        self.c.setup.flash_led(SMAC)
        self.drain()
        self.done(0x04)
        self.assertTrue(self.c.setup.session_view(t)["blinked"])

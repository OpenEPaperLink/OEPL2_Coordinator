# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The label block: model code from the label and a type name, kept on the tag (command 17 LABEL, spec/14 draft)."""
import struct
import unittest
import zlib

from fakes import FakeLink, cleanup, paired_tag, tempdata

import aplink  # noqa: E402
import coordinator  # noqa: E402
import m3types  # noqa: E402
import proto  # noqa: E402

MAC = "000004030201bc9a"


def ident(features, model=None):
    blob = bytes([1, 1, 0x36]) + bytes([10, 2]) + struct.pack("<H", features)
    if model:
        v = model[0].encode() + b"\x00" + model[1].encode()
        blob += bytes([21, len(v)]) + v
    return blob


class TestDecode(unittest.TestCase):
    def test_model(self):
        d = m3types.decode_model("EL075H3BRA")
        self.assertEqual((d["size"], d["family"], d["housing"], d["ink"], d["revision"]), (7.5, "Newton M3", "black", "red", "A"))
        self.assertIn("error", m3types.decode_model("ELH75H3WRA x"))
        self.assertTrue(m3types.decode_model("EL099Q9ZZA")["guesses"])

    def test_blocks(self):
        lb = m3types.label_block("EL075H3BRA", "M3 Lite 6.8")
        self.assertEqual((len(lb), lb[:3]), (32, b"OL\x01"))
        self.assertEqual(lb[3], m3types.crc8(lb[4:]))
        db = m3types.display_block(0x10, "auto", "BWR", 480, 800, turns=1, mac_suffix=0xBC90)
        self.assertEqual((len(db), db[:3], db[3]), (16, b"OD\x01", m3types.crc8(db[4:])))
        self.assertEqual(struct.unpack_from("<HH", db, 6), (480, 800))

    def test_join_and_ident(self):
        p = struct.pack("<BBHHHBBB", 2, 0x36, 0x235, 800, 480, 3, 1 | 4, 0) + b"EL075H3BRA"
        self.assertEqual(proto.parse_join_req(p)["model"], "EL075H3BRA")
        self.assertIsNone(proto.parse_join_req(p[:16])["model"])  # an AP before 0310 cut it off
        i = proto.parse_ident(ident(1 << 12, ("EL075H3BRA", "M3 7.5 black")))
        self.assertEqual(i["model"], {"model": "EL075H3BRA", "type_name": "M3 7.5 black"})
        self.assertIn("label", i["features"])


class TestSetLabel(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, hw=0x36, info={"features": ["label"], "width": 800, "height": 480})})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.c.links = {"02aa00fffe000001": self.l1}

    def tearDown(self):
        cleanup(self.d)

    def test_queue(self):
        self.c.set_label(MAC, "el075h3bra", "M3 7.5 black")
        q = [bytes.fromhex(i["bytes"]) for i in self.c.tag(MAC)["queue"]]
        self.assertEqual([b[:2] for b in q], [bytes([17, 7]), bytes([17, 7]), bytes([17, 8])])
        self.assertEqual((q[0][3], q[1][3]), (0x60, 0x70))
        blk = q[0][4:] + q[1][4:]
        self.assertEqual(blk, m3types.label_block("EL075H3BRA", "M3 7.5 black"))
        staged = bytearray(b"\xff" * 128)
        staged[0x60:0x80] = blk
        self.assertEqual(struct.unpack("<I", q[2][3:7])[0], zlib.crc32(bytes(staged)))
        self.assertTrue(all(len(b) <= 24 for b in q))

    def test_refused(self):
        with self.assertRaises(ValueError):
            self.c.set_label(MAC, "nonsense")
        with self.assertRaises(ValueError):
            self.c.set_label(MAC, "EL075H3BRA", "é" * 3)
        self.c.tag(MAC)["info"]["model"] = {"model": "EL075H3BRA", "type_name": ""}
        with self.assertRaises(ValueError):
            self.c.set_label(MAC, "EL075H3BRA")  # write-once
        self.c.tag(MAC)["info"] = {"features": []}
        with self.assertRaises(ValueError):
            self.c.set_label(MAC, "EL075H3BRA")  # firmware without the command

    def test_given_at_pairing(self):
        t = self.c.tag(MAC)
        t["label_pending"] = {"model": "EL075H3BRA", "type_name": ""}
        n = len(ident(1 << 12))
        self.c._on_event(self.l1, aplink.E_ASSOC, proto.mac_bytes(MAC) + struct.pack("<H", n) + ident(1 << 12))
        self.assertEqual([i["name"] for i in t["queue"]], ["label"] * 3)
        self.assertNotIn("label_pending", t)

    def test_view(self):
        t = self.c.tag(MAC)
        t["info"]["model"] = {"model": "EL075H3BRA", "type_name": "Kitchen-type 7.5"}
        v = self.c.tag_view(t)
        self.assertEqual(v["model"]["text"], '7.5" Newton M3, red, black front, revision A')
        self.assertEqual(v["board"], "Kitchen-type 7.5")


if __name__ == "__main__":
    unittest.main()

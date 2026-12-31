# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Regressions for the findings of the 2026-12-31 code review."""
import tempfile
import time
import unittest

from fakes import FakeLink, cleanup, ev_join, paired_tag, tempdata
import aplink
import auth
import coordinator
import imaging

MAC = "0000021c0a0b0c11"


class TestReview(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, caps=0x25)})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1, self.l2 = FakeLink("02aa00fffe000001"), FakeLink("02aa00fffe000002")
        self.c.links = {"02aa00fffe000001": self.l1, "02aa00fffe000002": self.l2}

    def tearDown(self):
        cleanup(self.d)

    def test_reconnecting_ap_gets_pending_accepts(self):
        m = "00000299aabbcc03"
        self.c.set_pairing(True)
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(m, rejects=0))
        self.c.enter_code(m, "byaz-npsr-hfvj-wnnk")
        self.l2.sent.clear()
        self.c._on_ready(self.l2)  # an AP that (re)connects while the code waits for the tag
        sets = [p for k, p in self.l2.sent if k == aplink.M_JOIN_SET]
        self.assertTrue(any(p.startswith(bytes.fromhex(m)[::-1]) for p in sets))

    def test_on_ready_without_paired_tags(self):
        self.c.state["tags"].clear()
        self.c._on_ready(self.l1)

    def test_tag_dims_without_layout(self):
        t = self.c.tag(MAC)
        t["hw"], t["info"] = 0xEF, {"width": 800, "height": 480}
        self.assertEqual(self.c.tag_dims(t), (800, 480, 0))

    def test_refresh_choice_checked_without_modes(self):
        with self.assertRaises(ValueError):
            self.c.set_refresh(MAC, choice="fastst")
        with self.assertRaises(ValueError):
            self.c.set_refresh(MAC, choice=5)
        self.c.set_refresh(MAC, choice="mode:2")  # no modes known yet: the form is fine

    def test_housekeeping_survives_a_bad_ap_entry(self):
        self.c._write_aps({"02aa00fffe000009": {"target": "serial:ttyACM0", "psk": "00" * 16}})
        self.c._load_aps()  # an event, not an exception
        self.assertNotIn("02aa00fffe000009", self.c.links)
        self.assertEqual(aplink.describe_target("serial:ttyACM0")["path"], "serial:ttyACM0")

    def test_g5_lines_with_padded_rows(self):
        bufw, rows = 122, 250  # a width that isn't a multiple of 8: rows padded to 16 bytes
        buf = bytes(2 * rows * ((bufw + 7) // 8))
        self.assertEqual(imaging.max_line_flips(buf, bufw), 0)
        _, _ = imaging.payload(buf, (rows, bufw, 1))


class TestFirstUser(unittest.TestCase):
    def test_second_first_user_refused(self):
        with tempfile.TemporaryDirectory() as d:
            a = auth.Auth(d)
            a.add_user("one", "a long password 1", "setup", True)
            with self.assertRaises(PermissionError):
                a.add_user("two", "a long password 2", "setup", True)


if __name__ == "__main__":
    unittest.main()

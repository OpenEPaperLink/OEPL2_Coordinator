# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Releasing an AP (M_RELEASE / E_RELEASED, AP fw 0312, spec/12 "Release")."""
import threading
import time
import unittest

from fakes import FakeLink, cleanup, tempdata
import aplink
import coordinator

AP = "02aa00fffe000001"


class TestRelease(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.c._write_aps({AP: {"name": "test", "target": "socket://127.0.0.1:1", "psk": "00" * 16}})
        self.c.ap_cfg = self.c._read_aps()
        self.l1 = FakeLink(AP, fw=0x0312)
        self.c.links = {AP: self.l1}

    def tearDown(self):
        cleanup(self.d)

    def answer(self, status, delay=0.05):
        def go():
            time.sleep(delay)
            self.c._on_event(self.l1, aplink.E_RELEASED, bytes([status]))
        threading.Thread(target=go, daemon=True).start()

    def test_released_and_removed(self):
        self.answer(0)
        self.c.release_ap(AP, timeout=2)
        self.assertEqual(self.l1.of(aplink.M_RELEASE), [b"OEPL2-RELEASE"])
        self.assertNotIn(AP, self.c._read_aps())
        self.assertNotIn(AP, self.c.links)
        self.assertTrue(any("released" in e["text"] for e in self.c.events))

    def test_removing_drops_a_running_measurement(self):
        self.c.scans[AP] = {"state": "running", "started": time.time(), "auto": True, "results": {}}
        self.c.remove_ap(AP)
        self.assertNotIn(AP, self.c.scans)
        self.c._scan_watch(time.time() + 3600)  # (the housekeeping that used to fail on it)

    def test_refused_keeps_it(self):
        self.answer(2)
        with self.assertRaisesRegex(ValueError, "could not store"):
            self.c.release_ap(AP, timeout=2)
        self.assertIn(AP, self.c._read_aps())

    def test_no_answer_keeps_it(self):
        with self.assertRaisesRegex(ValueError, "did not confirm"):
            self.c.release_ap(AP, timeout=0.2)
        self.assertIn(AP, self.c._read_aps())

    def test_old_firmware_or_down(self):
        self.l1.fw = 0x0311
        with self.assertRaisesRegex(ValueError, "0312"):
            self.c.release_ap(AP)
        self.l1.fw, self.l1.up = 0x0312, False
        with self.assertRaisesRegex(ValueError, "connected"):
            self.c.release_ap(AP)
        self.assertEqual(self.l1.of(aplink.M_RELEASE), [])




class TestManualChannel(unittest.TestCase):
    """An AP's channel by hand (15, 20, 25, 26 only), shared on request, and back to automatic."""
    def setUp(self):
        self.d = tempdata({})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        B = "02aa00fffe000002"
        self.c._write_aps({AP: {"name": "a", "target": "socket://127.0.0.1:1", "psk": "00" * 16},
                           B: {"name": "b", "target": "socket://127.0.0.1:2", "psk": "11" * 16}})
        self.c.ap_cfg = self.c._read_aps()
        self.c.state["ap_channels"] = {AP: 15, B: 20}
        self.B = B

    def tearDown(self):
        cleanup(self.d)

    def test_by_hand_share_and_auto(self):
        with self.assertRaisesRegex(ValueError, "one of 15, 20, 25, 26"):
            self.c.set_ap(AP, channel=11)
        with self.assertRaisesRegex(ValueError, "used by AP"):
            self.c.set_ap(AP, channel=20)
        self.c.set_ap(AP, channel=20, share=True)
        self.assertEqual(self.c.state["ap_channels"][AP], 20)
        self.assertTrue(self.c.state["ap_channel_fixed"][AP])
        self.c.set_ap(AP, channel="auto")
        self.assertNotIn(AP, self.c.state["ap_channel_fixed"])
        self.assertEqual(self.c.state["ap_channels"][AP], 20)  # (it moves after its next measurement)


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Channel measurement: EV_SCAN parsing, the derived shares, the recommendation, and a scan with tests/fakeap.py."""
import json
import os
import socket
import struct
import time
import unittest

from fakeap import FakeAP
from fakes import cleanup, tempdata
import chanscan
import coordinator

MAC = "8877665544332211"


def ev(ch, busy=10, samples=400, listen=1000, zig=(0, 0), thr=(0, 0), oepl=(0, 0), flags=0):
    g = lambda n, air: struct.pack("<HIb", n, air, -60 if n else -128)  # noqa: E731
    return (struct.pack("<BBHHHbb", ch, flags, listen, samples, busy, -85, -40) + bytes(8) + g(*zig) + g(*thr)
            + g(*oepl) + b"\0")


class TestParse(unittest.TestCase):
    def test_shares(self):
        r = chanscan.parse(ev(25, busy=200, zig=(10, 15000), thr=(100, 90000), flags=chanscan.F_LAST))
        self.assertEqual((r["channel"], r["last"], r["busy_share"]), (25, True, 0.5))
        self.assertEqual(r["share"]["zigbee"], 0.015)
        self.assertEqual(r["share"]["thread"], 0.09)
        self.assertAlmostEqual(r["share"]["other"], 0.5 - 0.015 - 0.09, places=4)  # Wi-Fi and the like
        self.assertEqual(r["frames_per_s"], 110.0)
        self.assertIsNone(r["oepl2"]["max_dbm"])
        self.assertIsNone(chanscan.parse(b"\0" * 20))
        # frames' airtime more than the energy says: "something else" never goes below 0
        r = chanscan.parse(ev(15, busy=4, zig=(50, 500000)))
        self.assertEqual(r["share"]["other"], 0.0)
        self.assertLessEqual(r["share"]["zigbee"], r["busy_share"])

    def test_recommend(self):
        res = {c: chanscan.parse(ev(c, busy=b)) for c, b in ((15, 8), (20, 120), (25, 200), (26, 10))}
        rec = chanscan.recommend(res, {"a": 20, "b": 26}, "a")  # b is on 26: not available to a
        self.assertEqual(rec["channel"], 15)
        rec = chanscan.recommend(res, {"a": 20}, "a")  # 15 and 26 about as quiet: the one farther from... nobody
        self.assertIn(rec["channel"], (15, 26))
        rec = chanscan.recommend(res, {"a": 20, "c": 14}, "a")
        self.assertEqual(rec["channel"], 26)  # equally quiet, farther from AP c on 14
        self.assertIsNone(chanscan.recommend({11: res[15]}, {}, "a"))  # only measured channels that can't be chosen


class TestScanWithFakeAP(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({})
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.ap = FakeAP(self.port, None, bytes.fromhex(MAC)[::-1], fw=0x030D)
        self.c = coordinator.Coordinator(self.d)
        self.target = "socket://127.0.0.1:%d" % self.port

    def tearDown(self):
        self.c.close()
        self.ap.close()
        cleanup(self.d)

    def wait(self, cond, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_new_ap_measures_and_moves(self):
        self.c.add_ap_manual(self.target, claim=True)
        self.assertTrue(self.wait(lambda: (self.c.scans.get(MAC) or {}).get("state") == "done"), self.c.scans)
        v = self.c.scan_view(MAC)
        self.assertEqual(len(v["results"]), 16)
        self.assertTrue(v["auto"])
        rec = v["recommendation"]["channel"]
        self.assertIn(rec, (20, 26))  # the fake AP's quiet channels; 15 (Zigbee) and 25 (Thread) are busy
        self.assertEqual(self.c.state["ap_channels"][MAC], rec)
        self.assertFalse(v["fixed"])
        # by hand: the channel stays fixed
        self.assertTrue(self.wait(lambda: self.c.links[MAC].up))
        self.c.set_ap(MAC, channel=15)
        self.assertTrue(self.c.scan_view(MAC)["fixed"])

    def test_on_request_and_stop(self):
        with open(os.path.join(self.d, "aps.json"), "w") as f:
            json.dump({MAC: {"name": "x", "target": self.target, "psk": "11" * 16}}, f)
        self.ap.psk = bytes.fromhex("11" * 16)
        self.c._load_aps()
        self.assertTrue(self.wait(lambda: MAC in self.c.links and self.c.links[MAC].up))
        self.ap.scan_delay = 0.2
        v = self.c.start_scan(MAC, channels=[15, 20, 25, 26])
        self.assertEqual((v["state"], v["channels"]), ("running", [15, 20, 25, 26]))
        self.c.stop_scan(MAC)
        self.assertEqual(self.c.scan_view(MAC)["state"], "stopped")
        with self.assertRaises(ValueError):
            self.c.start_scan(MAC, channels=[10])

    def test_old_ap(self):
        self.ap.fw = 0x030C
        with open(os.path.join(self.d, "aps.json"), "w") as f:
            json.dump({MAC: {"name": "x", "target": self.target, "psk": "11" * 16}}, f)
        self.ap.psk = bytes.fromhex("11" * 16)
        self.c._load_aps()
        self.assertTrue(self.wait(lambda: MAC in self.c.links and self.c.links[MAC].up))
        with self.assertRaises(ValueError) as e:
            self.c.start_scan(MAC)
        self.assertIn("030D", str(e.exception))


if __name__ == "__main__":
    unittest.main()

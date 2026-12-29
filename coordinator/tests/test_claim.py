# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Claiming an AP over its link: CLAIM/CLAIM_OK, X25519 (OEPL2_Protocol spec/12 "Provisioning"), with tests/fakeap.py."""
import json
import os
import socket
import time
import unittest

from fakeap import FakeAP
from fakes import cleanup, tempdata
import aplink
import coordinator

MAC = "8877665544332211"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TestClaim(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({})
        self.port = free_port()
        self.ap = FakeAP(self.port, None, bytes.fromhex(MAC)[::-1])
        self.target = "socket://127.0.0.1:%d" % self.port
        self.c = coordinator.Coordinator(self.d)

    def tearDown(self):
        self.c.close()
        self.ap.close()
        cleanup(self.d)

    def test_probe_claim_session(self):
        p = self.c.probe_ap(self.target)
        self.assertEqual((p["mac"], p["has_psk"], p["claimable"], p["chip"]), (MAC, False, True, "ESP32-C6"))
        self.c.add_ap_manual(self.target, name="shed", claim=True)
        with open(os.path.join(self.d, "aps.json")) as f:
            aps = json.load(f)
        self.assertIn(MAC, aps)
        self.assertEqual(self.ap.name, "shed")
        self.assertIsNone(self.ap.psk)  # pending until a session succeeds
        self.assertTrue(self.ap.ready.wait(10), "no session under the claimed key")
        self.assertEqual(self.ap.psk.hex(), aps[MAC]["psk"])  # stored by the AP now
        self.assertIsNone(self.ap.pending)
        # claimed: a second claim is refused, and the probe says so
        with self.assertRaises(ValueError) as e:
            aplink.claim(self.target)
        self.assertIn("already has a link key", str(e.exception))
        self.assertFalse(self.c.probe_ap(self.target)["claimable"])

    def test_window_and_pending(self):
        self.ap.claim_window = 0  # more than 10 minutes after power-on
        self.assertFalse(self.c.probe_ap(self.target)["claimable"])
        with self.assertRaises(ValueError) as e:
            self.c.add_ap_manual(self.target, claim=True)
        self.assertIn("claim window", str(e.exception))
        # a claim whose answer was lost: the AP stays unclaimed, and a new claim replaces the pending key
        self.ap.claim_window = 600
        first = aplink.claim(self.target)
        second = aplink.claim(self.target)
        self.assertNotEqual(first["psk"], second["psk"])
        self.assertEqual(self.ap.pending, second["psk"])
        self.assertIsNone(self.ap.psk)
        with self.assertRaises(ValueError):
            self.c.add_ap_manual(self.target)  # TCP without a key and without claim: refused with a hint

    def test_psk_derivation(self):
        # both sides: SHA-256("OEPL2-CLAIM" | shared | apMac | coordPub | apPub)[0..15]
        import hashlib
        args = (bytes(range(32)), bytes(range(8)), b"\x01" * 32, b"\x02" * 32)
        self.assertEqual(aplink.claim_psk(*args), hashlib.sha256(b"OEPL2-CLAIM" + b"".join(args)).digest()[:16])
        self.assertEqual(len(aplink.claim_psk(*args)), 16)



class TestChannel(unittest.TestCase):
    def test_first_ap_takes_the_network_channel(self):
        d = tempdata({})
        try:
            c = coordinator.Coordinator(d, channel=25)
            self.assertEqual(c._pick_channel("02aa00fffe000009"), 25)
            c.state["ap_channels"]["02aa00fffe000009"] = 25
            self.assertNotEqual(c._pick_channel("02aa00fffe00000a"), 25)  # the next AP gets another one
            with open(os.path.join(d, "aps.json"), "w") as f:
                json.dump({"02aa00fffe00000a": {"name": "b", "target": "socket://127.0.0.1:9", "psk": "00" * 16}}, f)
            c.state["ap_channels"]["02aa00fffe00000a"] = 15
            with self.assertRaises(ValueError):
                c.set_ap("02aa00fffe00000a", channel=25)  # taken by the first AP
            with self.assertRaises(ValueError):
                c.set_ap("02aa00fffe00000a", channel=11)  # not an OEPL2 channel
            c.set_ap("02aa00fffe00000a", channel=26)
            self.assertEqual(c.state["ap_channels"]["02aa00fffe00000a"], 26)
            c.close()
        finally:
            cleanup(d)


if __name__ == "__main__":
    unittest.main()

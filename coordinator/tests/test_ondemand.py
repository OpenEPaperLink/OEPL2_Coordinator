# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""AP fw 0303 features on the coordinator side: images by chunk on request, keys placed by AP capacity and fetched on
demand, shared firmware image ids, NFC content, late tags."""
import struct
import time
import unittest

from fakes import FakeLink, checkin_body, cleanup, ev_checkin, paired_tag, tempdata, tlv
import aplink
import coordinator
import ndef
import proto

MAC = "0000021c0a0b0c11"
MAC2 = "0000021c0a0b0c12"
BUILD = "M2_ZBS_29_SSDVAR_BWR"


def fw_blob(version=0x0013, size=5000):
    b = bytearray(size)
    b[0] = 0x02
    m = b"OEPL2-FW/%s/%04x\0" % (BUILD.encode(), version)
    b[100:100 + len(m)] = m
    return bytes(b)


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, caps=0x35, fw=0x0012, last_seen=time.time()),
                           MAC2: paired_tag(MAC2, caps=0x25, fw=0x0012, last_seen=time.time())})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001", fw=0x0303, max_tags=1000)
        self.c.links = {"02aa00fffe000001": self.l1}
        self.ctr = 1000

    def tearDown(self):
        cleanup(self.d)

    def checkin(self, mac=MAC, sent=0, **kw):
        self.ctr += 1
        kw.setdefault("tlvs", tlv(4, b"\x35"))
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(mac, self.ctr, checkin_body(**kw), sent_seq=sent))


class TestChunks(Base):
    def test_info_then_chunks_on_request(self):
        blob = fw_blob(size=5000)
        self.c.set_firmware(MAC, blob)
        info = self.l1.of(aplink.M_IMG_INFO)
        self.assertEqual(len(info), 1)
        iid, total = struct.unpack("<II", info[0][:8])
        self.assertEqual(total, 5000)
        puts = self.l1.of(aplink.M_IMG_PUT)
        self.assertEqual(len(puts), coordinator.PUSH_AHEAD)  # not the whole image
        self.l1.sent.clear()
        self.c._on_event(self.l1, aplink.E_BLOCK_NEED, struct.pack("<IHB", iid, 3, 2))
        puts = self.l1.of(aplink.M_IMG_PUT)
        self.assertEqual([struct.unpack("<I", p[10:14])[0] for p in puts], [3072, 4096])
        self.assertEqual(puts[1][14:], blob[4096:])

    def test_same_version_refused(self):
        with self.assertRaises(ValueError):
            self.c.set_firmware(MAC, fw_blob(version=0x0012))
        self.c.set_firmware(MAC, fw_blob(version=0x0012), force=True)

    def test_forced_same_version_waits_for_the_ack(self):
        self.c.set_firmware(MAC, fw_blob(version=0x0012), force=True)
        seq = self.c.tag(MAC)["queue"][0]["seq"]
        self.checkin(MAC, fw=0x0012)  # still fetching: the running version is no proof of delivery
        self.assertEqual(len(self.c.tag(MAC)["queue"]), 1)
        self.checkin(MAC, fw=0x0012, flags=0x01)  # an unrelated reboot isn't either
        self.assertEqual(len(self.c.tag(MAC)["queue"]), 1)
        self.checkin(MAC, ack=seq, fw=0x0012, flags=0x10)
        self.assertEqual(self.c.tag(MAC)["queue"], [])

    def test_boot_into_new_version_completes_without_ack(self):
        self.c.set_firmware(MAC, fw_blob(version=0x0013))
        self.checkin(MAC, fw=0x0012)
        self.assertEqual(len(self.c.tag(MAC)["queue"]), 1)
        self.checkin(MAC, fw=0x0013, flags=0x01)  # rebooted into it; the ACK was lost
        self.assertEqual(self.c.tag(MAC)["queue"], [])

    def test_old_ap_gets_whole_image(self):
        self.l1.fw = 0x0302
        self.c.set_firmware(MAC, fw_blob(size=5000))
        self.assertEqual(len(self.l1.of(aplink.M_IMG_PUT)), 5)
        self.assertFalse(self.l1.of(aplink.M_IMG_INFO))

    def test_identical_firmware_shares_an_id_and_is_released_last(self):
        blob = fw_blob()
        self.c.set_firmware(MAC, blob)
        self.c.set_firmware(MAC2, blob)
        a = self.c.tag(MAC)["queue"][0]["image_id"]
        b = self.c.tag(MAC2)["queue"][0]["image_id"]
        self.assertEqual(a, b)
        self.l1.sent.clear()
        t = self.c.tag(MAC)
        seq = t["queue"][0]["seq"]
        self.checkin(MAC, ack=seq, fw=0x0012, flags=0x10)  # firmware received, applying (still on the old one)
        self.assertFalse(self.l1.of(aplink.M_IMG_DEL))  # MAC2 still needs it
        seq2 = self.c.tag(MAC2)["queue"][0]["seq"]
        self.checkin(MAC2, ack=seq2, fw=0x0012, flags=0x10)
        self.assertEqual(len(self.l1.of(aplink.M_IMG_DEL)), 1)


class TestKeys(Base):
    def test_capacity_limits_keys_at_connect(self):
        for i in range(10):
            m = "00000200000000%02x" % i
            self.c.state["tags"][m] = paired_tag(m, ap="02aa00fffe000002", last_seen=1000 + i, queue=[])
        self.l1.max_tags = 8  # room for 6
        self.c._on_ready(self.l1)
        keyed = {proto.mac_str(p[:8]) for p in self.l1.of(aplink.M_TAG_SET)}
        self.assertIn(MAC, keyed)  # its own tags first
        self.assertIn(MAC2, keyed)
        self.assertEqual(len(keyed), 6)
        self.assertIn("0000020000000009", keyed)  # then the most recently seen

    def test_key_on_demand_and_eviction(self):
        self.c._on_event(self.l1, aplink.E_TAG_EVICTED, proto.mac_bytes(MAC))
        self.assertNotIn(MAC, self.c.ap_keys.get("02aa00fffe000001", set()))
        self.l1.sent.clear()
        self.c._on_event(self.l1, aplink.E_AUTHFAIL, proto.mac_bytes(MAC) + struct.pack("<BIB", 0x51, 5, 1))
        self.assertEqual(len(self.l1.of(aplink.M_TAG_SET)), 1)
        self.assertEqual(len(self.l1.of(aplink.M_CMD_SET)), 1)
        self.assertIn(MAC, self.c.ap_keys["02aa00fffe000001"])


class TestNfc(Base):
    def test_queue_and_result(self):
        r = self.c.set_nfc(MAC, [{"kind": "url", "url": "https://example.com"}])
        self.assertGreater(r["bytes"], 10)
        h = self.c.tag(MAC)["queue"][0]
        self.assertEqual(h["kind"], "nfc")
        self.assertEqual(h["type"], proto.DATATYPE_NFC)
        self.assertTrue(self.l1.of(aplink.M_IMG_INFO))
        self.checkin(MAC, ack=h["seq"], tlvs=tlv(4, b"\x35") + tlv(7, struct.pack("<BH", 0, r["bytes"])))
        t = self.c.tag(MAC)
        self.assertFalse(t["queue"])
        self.assertTrue(t["nfc_result"]["ok"])
        self.assertTrue(t["nfc"]["ok"])

    def test_needs_nfc_cap(self):
        with self.assertRaises(ValueError):
            self.c.set_nfc(MAC2, [{"kind": "text", "text": "x"}])

    def test_too_big(self):
        with self.assertRaises(ValueError):
            self.c.set_nfc(MAC, [{"kind": "text", "text": "x" * 1400}])

    def test_ndef_records(self):
        a, m = ndef.build([{"kind": "url", "url": "https://www.example.com"}])
        self.assertEqual(a, bytes.fromhex("0310d1010c55026578616d706c652e636f6dfe"))
        a, _ = ndef.build([{"kind": "wifi", "ssid": "net", "password": "12345678"},
                           {"kind": "app", "package": "com.example"}])
        self.assertEqual(a[0], 3)
        self.assertEqual(a[-1], 0xFE)
        with self.assertRaises(ValueError):
            ndef.build([{"kind": "wifi", "ssid": "net", "password": "short"}])


class TestLate(Base):
    def test_late_then_offline(self):
        t = self.c.tag(MAC)
        now = time.time()
        t["last_seen"] = now - 40
        t["reported_interval"] = 30
        self.assertEqual(self.c.tag_view(t, now)["status"], "online")
        t["last_seen"] = now - 70  # 30 * 1.5 + 15 = 60 s
        v = self.c.tag_view(t, now)
        self.assertEqual(v["status"], "late")
        alerts = self.c.snapshot()["summary"]["alerts"]
        self.assertTrue(any(a.get("kind") == "late" for a in alerts))
        t["last_seen"] = now - 200
        self.assertEqual(self.c.tag_view(t, now)["status"], "offline")

    def test_uses_the_interval_the_tag_runs(self):
        t = self.c.tag(MAC)
        now = time.time()
        t["interval"] = 30
        t["reported_interval"] = 1800  # the tag still runs the long one until its next check-in
        t["last_seen"] = now - 600
        self.assertEqual(self.c.tag_view(t, now)["status"], "online")


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
import json
import os
import struct
import time
import unittest

from fakes import read, FakeLink, checkin_body, cleanup, ev_block, ev_checkin, ev_join, ev_oepl1, paired_tag, tempdata, tlv
import aplink
import coordinator
import proto

MAC = "0000021c0a0b0c11"
NEW = "0000021c0a0b0c99"
CAPS = tlv(4, b"\x25") + tlv(5, b"\x00\xff")


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, caps=0x25)})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1, self.l2 = FakeLink("02aa00fffe000001"), FakeLink("02aa00fffe000002")
        self.c.links = {"02aa00fffe000001": self.l1, "02aa00fffe000002": self.l2}
        self.ctr = 1000

    def tearDown(self):
        cleanup(self.d)

    def checkin(self, mac=MAC, link=None, sent=0, **kw):
        self.ctr += 1
        kw.setdefault("tlvs", CAPS)
        self.c._on_event(link or self.l1, aplink.E_CHECKIN, ev_checkin(mac, self.ctr, checkin_body(**kw), sent_seq=sent))


class TestEngine(Base):
    def test_rf_enable_first_on_connect(self):
        self.c.ap_cfg["02aa00fffe000001"] = {"rf_enabled": False}
        self.c._on_ready(self.l1)
        self.assertEqual(self.l1.sent[0], (aplink.M_RF_ENABLE, b"\x00"))
        self.c._on_ready(self.l2)
        self.assertEqual(self.l2.sent[0], (aplink.M_RF_ENABLE, b"\x01"))

    def test_pairing_gate(self):
        now = [time.time()]
        self.c.pairing.clock = lambda: now[0]
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join("00000299aabbcc01"))
        self.assertIsNone(self.c.tag("00000299aabbcc01"))
        self.assertEqual(self.c.snapshot()["summary"]["tags_waiting_outside"], 1)
        self.c.set_pairing(True)
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join("00000299aabbcc01"))
        self.assertEqual(self.c.tag("00000299aabbcc01")["state"], "pending")
        now[0] += 301
        self.c._tick()
        self.assertFalse(self.c.pairing.is_open())
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join("00000299aabbcc02"))
        self.assertIsNone(self.c.tag("00000299aabbcc02"))
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join("00000299aabbcc01"))  # already listed: still handled
        self.assertIsNotNone(self.c.tag("00000299aabbcc01")["last_seen"])

    def test_button_wake(self):
        self.c.tag(MAC)["info"]["buttons"] = [1, 2]
        self.checkin(tlvs=tlv(4, b"\x25") + tlv(5, b"\x02\xff\x02"))
        v = self.c.tag_view(self.c.tag(MAC))
        self.assertEqual((v["wake_button"], v["last_button"]["n"], v["buttons"], v["last_wake_reason"]),
                         (2, 2, [1, 2], "button 2"))
        self.assertTrue(any("woken by button 2" in e["text"] for e in self.c.events))
        self.checkin()  # a timer check-in: the last press stays, this check-in has none
        v = self.c.tag_view(self.c.tag(MAC))
        self.assertEqual((v["wake_button"], v["last_button"]["n"]), (None, 2))

    def test_redraw_command(self):
        t = self.c.tag(MAC)
        t["fw"] = 0x0016
        with self.assertRaises(ValueError):
            self.c.command(MAC, "redraw", {"icons": ["battery"]})
        t["fw"] = 0x0017
        with self.assertRaises(ValueError):
            self.c.command(MAC, "redraw", {"icons": ["sparkles"]})
        for bad in (1, "battery", [1]):
            with self.assertRaises(ValueError):
                self.c.command(MAC, "redraw", {"icons": bad})
        it = self.c.command(MAC, "redraw", {"icons": ["battery", "no-signal"]})
        self.assertEqual(it["bytes"], "0a03")
        self.assertEqual(it["label"], "redraw with battery and no-signal icons")
        self.assertEqual(self.c.command(MAC, "redraw", {})["bytes"], "0a00")

    def test_wrong_code_then_retry(self):
        """After a wrong code the next code entered is judged on the tag's next reject, not the one already counted."""
        m = "00000299aabbcc03"
        self.c.set_pairing(True)
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(m, rejects=0))
        self.c.enter_code(m, "byaz-npsr-hfvj-wnnk")
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(m, rejects=1))  # the tag could not verify the accept
        self.assertEqual(self.c.tag(m)["state"], "pending")
        self.c.enter_code(m, "byaz-npsr-hfvj-wnnk")
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(m, rejects=1))  # same count: not tried yet
        self.assertEqual(self.c.tag(m)["state"], "accepting")
        self.c._on_event(self.l1, aplink.E_JOIN, ev_join(m, rejects=2))
        self.assertEqual(self.c.tag(m)["state"], "pending")

    def test_queue_flow_and_persistence(self):
        c, t = self.c, self.c.tag(MAC)
        iid = c.set_image(MAC, bytes(9472), b"png")
        c.command(MAC, "scan")
        c.command(MAC, "reboot")
        self.assertEqual([i["name"] for i in t["queue"]], ["image", "scan", "reboot"])
        head = t["queue"][0]
        self.assertTrue(self.l1.of(aplink.M_IMG_PUT))       # image data to the tag's AP only
        self.assertFalse(self.l2.of(aplink.M_IMG_PUT))
        cs = self.l2.of(aplink.M_CMD_SET)[-1]              # every AP holds the active command
        self.assertEqual(struct.unpack("<H", cs[8:10])[0], head["seq"])
        # reload from disk: the queue survives a restart
        c2 = coordinator.Coordinator(self.d)
        c2._stop = True
        self.assertEqual([i["name"] for i in c2.tag(MAC)["queue"]], ["image", "scan", "reboot"])
        # transfer: the AP sends it, the last block makes it "refreshing", then the tag reports it on screen
        self.checkin(sent=head["seq"])
        self.assertEqual(c.tag_view(t)["status"], "transferring")
        for b in range(10):
            c._on_event(self.l1, aplink.E_BLOCK, ev_block(MAC, iid, b))
        self.assertEqual(c.tag_view(t)["status"], "refreshing")
        self.checkin(image_id=iid, ack=head["seq"], tlvs=CAPS + tlv(6, struct.pack("<I", iid)))
        self.assertEqual(t["image_id"], iid)
        self.assertEqual(c.tag_view(t)["status"], "online")
        self.assertEqual([i["name"] for i in t["queue"]], ["scan", "reboot"])
        self.assertIn(struct.pack("<I", iid), self.l2.of(aplink.M_IMG_DEL))
        scan = t["queue"][0]
        self.checkin(image_id=iid, ack=scan["seq"])
        reboot = t["queue"][0]
        self.assertEqual(reboot["name"], "reboot")
        self.assertEqual(self.l1.of(aplink.M_CMD_SET)[-1][12], 1)  # one-shot flag
        self.checkin(image_id=iid, ack=scan["seq"], sent=reboot["seq"])
        self.assertEqual(t["queue"], [])

    def test_cancel_active_image(self):
        iid = self.c.set_image(MAC, bytes(100), b"png")
        it = self.c.tag(MAC)["queue"][0]
        self.c.command(MAC, "identify")
        self.c.cancel_item(MAC, it["id"])
        self.assertIn(struct.pack("<I", iid), self.l1.of(aplink.M_IMG_DEL))
        self.assertEqual(self.c.tag(MAC)["queue"][0]["name"], "identify")
        self.assertIsNotNone(self.c.tag(MAC)["queue"][0]["seq"])  # the next one became active

    def test_newer_image_replaces_queued(self):
        a = self.c.set_image(MAC, bytes(100), b"png")
        self.c.command(MAC, "scan")
        b = self.c.set_image(MAC, bytes(100), b"png")
        q = self.c.tag(MAC)["queue"]
        self.assertEqual([(i["name"], i.get("image_id")) for i in q], [("image", b), ("scan", None)])
        self.assertIn(struct.pack("<I", a), self.l1.of(aplink.M_IMG_DEL))

    def test_set_mac(self):
        c, t = self.c, self.c.tag(MAC)
        key, alias = t["key"], t["alias"]
        with self.assertRaises(ValueError):
            c.command(MAC, "set_mac", {"mac": "ffffffffffffffff"})
        item = c.command(MAC, "set_mac", {"mac": NEW})
        for l in (self.l1, self.l2):  # the new MAC is registered at every AP right away: same key, counter 0
            ts = [p for p in l.of(aplink.M_TAG_SET) if p[:8] == proto.mac_bytes(NEW)]
            self.assertEqual(len(ts), 1)
            self.assertEqual(ts[0][8:24], proto.ap_key(bytes.fromhex(key), l.mac))
            self.assertEqual(struct.unpack("<I", ts[0][24:28])[0], 0)
        c.set_image(MAC, bytes(100), b"png")  # queued behind the MAC change: moves along with the record
        self.checkin(sent=item["seq"])        # delivered (one-shot)
        self.assertIsNotNone(t["mac_change"]["sent"])
        self.ctr = 5                          # the tag's counter may restart low
        self.checkin(mac=NEW, flags=proto.CI_BOOT)
        self.assertIsNone(c.tag(MAC))
        t2 = c.tag(NEW)
        self.assertEqual((t2["key"], t2["alias"], t2["previous_macs"]), (key, alias, [MAC]))
        self.assertEqual([i["name"] for i in t2["queue"]], ["image"])
        self.assertIn(proto.mac_bytes(MAC), self.l1.of(aplink.M_TAG_DEL))
        state = json.loads(read(os.path.join(self.d, "state.json")))
        self.assertIn(NEW, state["tags"])
        self.assertNotIn(MAC, state["tags"])

    def test_set_mac_needs_caps_and_failed_change(self):
        t = self.c.tag(MAC)
        t.pop("caps")
        with self.assertRaises(ValueError):
            self.c.command(MAC, "set_mac", {"mac": NEW})
        t["caps"] = 0x25
        item = self.c.command(MAC, "set_mac", {"mac": NEW})
        self.checkin(sent=item["seq"])
        t["mac_change"]["sent"] -= 60
        self.checkin()  # the old MAC checks in again: the change did not happen
        self.assertNotIn("mac_change", t)
        self.assertIn(proto.mac_bytes(NEW), self.l1.of(aplink.M_TAG_DEL))

    def test_rf_wake_needs_cap(self):
        self.c.tag(MAC)["caps"] = 0x01
        with self.assertRaises(ValueError):
            self.c.command(MAC, "rf_wake", {"on": True})
        self.c.tag(MAC)["caps"] = 0x05
        it = self.c.command(MAC, "rf_wake", {"on": True})
        self.assertEqual(bytes.fromhex(it["bytes"]), bytes([proto.CMD_RF_WAKE, 1]))

    def test_checkin_fields(self):
        self.checkin(flags=proto.CI_BOOT, tlvs=tlv(4, b"\x02") + tlv(5, b"\x01\x01"))
        v = self.c.tag_view(self.c.tag(MAC))
        self.assertEqual(v["battery"]["kind"], "level")
        self.assertEqual(v["last_wake_reason"], "RF wake")
        self.assertEqual(v["last_reset_reason"], "watchdog or software reboot")
        ev = [e for e in self.c.events if e["kind"] == "checkin"][-1]
        self.assertEqual(ev["mac"], MAC)
        self.assertEqual(ev["name"], "test")
        for k in ("battery_mv", "rssi_up", "rssi_down", "lqi_up", "lqi_down", "flag_names", "image_id", "fw", "counter",
                  "ap", "wake_reason", "reset_reason", "caps"):
            self.assertIn(k, ev["details"])
        self.checkin(tlvs=b"")  # older firmware without TLV 04 after a non-boot check-in: caps kept
        self.assertEqual(self.c.tag(MAC)["caps"], 0x02)

    def test_oepl1(self):
        self.c._on_event(self.l1, aplink.E_OEPL1, ev_oepl1("0000027700112233"))
        self.assertEqual(self.c.snapshot()["oepl1"], [])  # hidden by default: nothing kept
        self.c.oepl1.set_enabled(True)
        self.c._on_event(self.l1, aplink.E_OEPL1, ev_oepl1("0000027700112233"))
        s = self.c.snapshot()
        self.assertEqual(s["oepl1"][0]["mac"], "0000027700112233")
        self.assertEqual(s["oepl1"][0]["battery_mv"], 2950)


if __name__ == "__main__":
    unittest.main()


class TestForgetAfterUnpair(Base):
    def test_confirmed(self):
        item = self.c.command(MAC, "unpair", {"forget_after": "confirmed"})
        self.assertEqual(item["label"], "unpair, then forget")
        fp = self.c.tag(MAC)["forget_pending"]
        self.assertEqual(fp["mode"], "confirmed")
        self.assertGreater(fp["until"], time.time() + 23 * 3600)
        self.c._tick()
        self.assertIsNotNone(self.c.tag(MAC))        # waits for the tag
        self.checkin(sent=item["seq"])                # the tag took the unpair
        self.assertIsNone(self.c.tag(MAC))
        self.assertTrue(self.l1.of(aplink.M_TAG_DEL))

    def test_deadline(self):
        self.c.command(MAC, "unpair", {"forget_after": "sent"})
        self.c.tag(MAC)["forget_pending"]["until"] = time.time() - 1
        self.c._tick()
        self.assertIsNone(self.c.tag(MAC))

    def test_cancel_keeps_tag(self):
        item = self.c.command(MAC, "unpair", {"forget_after": "confirmed"})
        self.c.cancel_item(MAC, item["id"])
        self.assertNotIn("forget_pending", self.c.tag(MAC))

    def test_bad_mode(self):
        with self.assertRaises(ValueError):
            self.c.command(MAC, "unpair", {"forget_after": "soon"})


class TestStorage(Base):
    def test_needs_feature(self):
        with self.assertRaises(ValueError):
            self.c.command(MAC, "storage")

    def test_forgotten_at_ack(self):
        self.c.tag(MAC)["info"]["features"] = ["storage"]
        item = self.c.command(MAC, "storage")
        self.assertEqual(bytes.fromhex(item["bytes"]), bytes([13]))
        self.c.set_image(MAC, bytes(100), b"png")       # queued behind: must not be pushed once forgotten
        self.checkin(sent=item["seq"])                   # carried to the tag, not yet acknowledged
        self.assertIsNotNone(self.c.tag(MAC))
        n_cmd = len(self.l1.of(aplink.M_CMD_SET))
        self.checkin(ack=item["seq"])                    # the tag confirms
        self.assertIsNone(self.c.tag(MAC))
        self.assertTrue(self.l1.of(aplink.M_TAG_DEL))
        self.assertEqual(len(self.l1.of(aplink.M_CMD_SET)), n_cmd)


class TestRoam(Base):
    def weak(self, rssi=-95):
        self.ctr += 1
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, self.ctr, checkin_body(tlvs=CAPS), rssi=rssi))

    def test_moves_from_weak_ap(self):
        t = self.c.tag(MAC)
        t["ap"] = "02aa00fffe000001"
        t["rssi_by_ap"] = {"02aa00fffe000002": -50}
        t["heard_at"] = {"02aa00fffe000002": time.time()}
        self.weak()                                              # via AP 1, weak
        q = self.c.tag(MAC)["queue"]
        self.assertEqual([i["name"] for i in q], ["use_ap"])
        b = bytes.fromhex(q[0]["bytes"])
        self.assertEqual((b[0], b[1:9]), (5, self.l2.mac))
        self.weak()                                              # not again (rate limit, and queued)
        self.assertEqual(len(self.c.tag(MAC)["queue"]), 1)

    def test_again_after_a_boot(self):  # rate-limited, but a boot's fresh scan may have missed a busy AP
        t = self.c.tag(MAC)
        t["ap"] = "02aa00fffe000001"
        t["rssi_by_ap"] = {"02aa00fffe000002": -50}
        t["heard_at"] = {"02aa00fffe000002": time.time()}
        t["roam_at"] = time.time() - 60
        self.weak()
        self.assertEqual(self.c.tag(MAC)["queue"], [])        # moved a minute ago: not again
        t["last_boot"] = time.time()
        self.weak()
        self.assertEqual([i["name"] for i in self.c.tag(MAC)["queue"]], ["use_ap"])

    def test_no_move_when_not_much_better(self):
        t = self.c.tag(MAC)
        t["ap"] = "02aa00fffe000001"
        t["rssi_by_ap"] = {"02aa00fffe000002": -85}
        t["heard_at"] = {"02aa00fffe000002": time.time()}
        self.weak()
        self.assertEqual(self.c.tag(MAC)["queue"], [])


class TestBootUpdate(Base):
    def test_gated(self):
        t = self.c.tag(MAC)
        with self.assertRaises(ValueError):
            self.c.command(MAC, "boot_update")
        t["info"]["features"] = ["boot_update"]
        t["info"]["bootloader"] = {"state": 0, "state_text": "current", "version": "0002"}
        with self.assertRaises(ValueError):            # already current
            self.c.command(MAC, "boot_update")
        t["info"]["bootloader"]["state"] = 1
        item = self.c.command(MAC, "boot_update")
        self.assertEqual(bytes.fromhex(item["bytes"]), bytes([14]))

    def test_parse(self):
        i = proto.parse_ident(bytes([0x13, 4, 1, 2, 0, 1]))
        self.assertEqual(i["bootloader"], {"state": 1, "state_text": "update possible", "version": "0002", "last_result": "not needed"})


class TestDiag(Base):
    def test_gated_and_bytes(self):
        t = self.c.tag(MAC)
        with self.assertRaises(ValueError):
            self.c.command(MAC, "diag")
        t["info"]["features"] = ["diag"]
        self.assertEqual(bytes.fromhex(self.c.command(MAC, "diag")["bytes"]), bytes([15]))
        self.assertEqual(bytes.fromhex(self.c.command(MAC, "diag", {"seconds": 300})["bytes"]), bytes([15, 0x2C, 0x01]))


class TestRemoveAllFirmware(Base):
    def test_removes_library_files(self):
        lib = os.path.join(self.c.fwlib.dir, "upload-x.bin")
        with open(lib, "wb") as f:
            f.write(b"not firmware")  # not a valid image: not listed, so not touched
        removed, kept = self.c.remove_all_firmware()
        self.assertEqual((removed, kept), (0, 0))
        self.assertTrue(os.path.exists(lib))

    def test_tag_files_and_migrations(self):
        from test_oepl1 import oepl2_image
        self.c.tagfw.add(oepl2_image(), "a.bin")
        self.c.state.setdefault("oepl1", {})["0000027700112233"] = {
            "mac": "0000027700112233", "migration": {"state": "offered", "build": "M2_ZBS_29_SSDVAR_BWR"}}
        self.assertEqual(self.c.remove_all_firmware(), (0, 1))   # kept: a migration in flight needs it
        self.c.state["oepl1"]["0000027700112233"]["migration"]["state"] = "cancelled"
        self.assertEqual(self.c.remove_all_firmware(), (1, 0))
        self.assertEqual(self.c.tagfw.list(), [])


class TestCleanupFirmware(Base):
    def test_tag_library_keeps_the_newest(self):
        from test_tagfirmware import zbs_image
        lib = self.c.tagfw
        lib.add(zbs_image(ver=0x0010), "a.bin", source="https://example.org/r")
        lib.add(zbs_image(ver=0x0011), "b.bin", source="https://example.org/r")  # newest from a source
        lib.add(zbs_image(ver=0x0012), "c.bin")                                 # newest, an upload
        lib.add(zbs_image(build="M2_ZBS_154_SSDVAR_BW", ver=0x0001), "d.bin")   # another build: its only one
        removed = self.c.cleanup_firmware("tag")
        self.assertEqual(len(removed), 1)
        self.assertEqual(sorted((e["build"], e["version"]) for e in lib.list()),
                         [("M2_ZBS_154_SSDVAR_BW", 1), ("M2_ZBS_29_SSDVAR_BWR", 0x11), ("M2_ZBS_29_SSDVAR_BWR", 0x12)])

    def test_ap_library_keeps_the_newest(self):
        from test_oepl1ap import s3_image
        for v in ("0001", "0002"):
            self.c.fwlib.add_upload("s3-%s.bin" % v, s3_image(marker=b"OEPL2-BRIDGE/s3/yellow/%s\0" % v.encode()))
        self.c.fwlib.add_upload("nano.bin", s3_image(marker=b"OEPL2-BRIDGE/s3/c6-nano/0001\0"))
        self.assertEqual(len(self.c.cleanup_firmware("ap")), 1)
        self.assertEqual(sorted((e["link"], e["version"]) for e in self.c.fwlib.list() if e["source"] == "upload"),
                         [("c6-nano", "0001"), ("yellow", "0002")])


class TestReportedImage(Base):
    def test_no_image_stored_after_pairing_again(self):
        # the tag shows image 7; after UNPAIR and pairing again it reports (TLV 12) that it has no image stored
        self.checkin(image_id=7)
        self.assertEqual(self.c.state["tags"][MAC]["image_id"], 7)
        self.checkin(image_id=0)
        self.assertEqual(self.c.state["tags"][MAC]["image_id"], 0)

    def test_a_checkin_without_tlv12_changes_nothing(self):
        self.checkin(image_id=7)
        self.ctr += 1
        body = bytes([0]) + tlv(0x10, struct.pack("<Hb", 2900, 21))  # battery only: no image TLV
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, self.ctr, body + CAPS))
        self.assertEqual(self.c.state["tags"][MAC]["image_id"], 7)

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Moving an OEPL1 AP to OEPL2 (oepl1ap.py), the S3 firmware in the AP library (apfirmware.py "bridge"), and the
side channel (sidechan.py)."""
import struct
import time
import unittest
from unittest import mock

import apfirmware
import oepl1ap
import sidechan


def s3_image(marker=b"OEPL2-BRIDGE/s3/yellow/0001\0", chip=0x0009):
    h = bytearray(64)
    h[0] = 0xE9
    struct.pack_into("<H", h, 12, chip)
    return bytes(h) + b"\0" * 100 + marker + b"\0" * 100


OEPL1_SYSINFO = {"alias": "", "env": "ESP32_S3_16_8_YELLOW_AP", "buildversion": "3.04", "hasC6": 1,
                 "ap_typename": "ESP32-C6", "ap_version": 37, "radio_mac": "A0B1C2FFFE123456", "channel": 25}


class TestLibrary(unittest.TestCase):
    def test_bridge_image(self):
        d = apfirmware.parse(s3_image())
        self.assertEqual((d["kind"], d["chip"], d["link"], d["version"]), ("bridge", "s3", "yellow", "0001"))

    def test_s3_without_marker(self):
        with self.assertRaises(ValueError):
            apfirmware.parse(s3_image(marker=b"something else\0"))

    def test_radio_images_unchanged(self):
        with self.assertRaises(ValueError):  # a C6 chip id without the AP marker is still refused
            apfirmware.parse(s3_image(chip=0x000D))


class TestProbe(unittest.TestCase):
    def test_oepl1_supported(self):
        with mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO)):
            p = oepl1ap.probe("http://10.0.0.5/")
        self.assertEqual((p["kind"], p["ip"], p["supported"], p["board"]), ("oepl1", "10.0.0.5", True, "yellow"))
        for env, board in (("OpenEPaperLink_Mini_AP_v4", "mini-v4"), ("ESP32_S3_C6_NANO_AP", "c6-nano")):
            with mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO, env=env)):
                p = oepl1ap.probe("10.0.0.5")
            self.assertEqual((p["supported"], p["board"]), (True, board))

    def test_oepl1_other_board(self):
        with mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO, env="ESP32_S3_16_8_LILYGO_AP")):
            p = oepl1ap.probe("10.0.0.5")
        self.assertFalse(p["supported"])
        self.assertIn("LILYGO", p["reason"])

    def test_oepl1_without_c6(self):
        with mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO, hasC6=0)):
            self.assertFalse(oepl1ap.probe("10.0.0.5")["supported"])

    def test_bridge(self):
        s = {"device": "OEPL2-AP-1A2B", "marker": "OEPL2-BRIDGE/s3/yellow/0001", "version": "0001", "board": "yellow",
             "c6": {"state": "running", "version": "0311"}, "wifi": {"ssid": "x"}}
        with mock.patch.object(oepl1ap, "http_json", return_value={"env": "OEPL2_BRIDGE_yellow", "oepl2": s}):
            p = oepl1ap.probe("10.0.0.5")
        self.assertEqual((p["kind"], p["target"]), ("bridge", "socket://10.0.0.5:6638"))

    def test_nothing(self):
        with mock.patch.object(oepl1ap, "http_json", side_effect=OSError("refused")):
            self.assertEqual(oepl1ap.probe("10.0.0.5")["kind"], "none")
        with mock.patch.object(oepl1ap, "http_json", return_value={"hello": 1}):
            self.assertEqual(oepl1ap.probe("10.0.0.5")["kind"], "none")

    def test_clean_ip(self):
        self.assertEqual(oepl1ap.clean_ip(" http://10.0.0.5/sysinfo "), "10.0.0.5")
        for bad in ("", "a b", "x@y"):
            with self.assertRaises(ValueError):
                oepl1ap.clean_ip(bad)


class TestMigrator(unittest.TestCase):
    def test_newest_firmware_for_the_board(self):
        lib = mock.Mock()
        lib.list.return_value = [{"kind": "bridge", "link": "yellow", "version": "0001", "file": "a"},
                                 {"kind": "bridge", "link": "yellow", "version": "0003", "file": "b"},
                                 {"kind": "bridge", "link": "other", "version": "0009", "file": "c"},
                                 {"kind": "app", "link": "yellow", "version": "0311", "file": "d"}]
        lib.read.return_value = b"x"
        m = oepl1ap.Migrator(mock.Mock(fwlib=lib))
        self.assertEqual(m.firmware_for("yellow")[0]["file"], "b")
        with self.assertRaises(ValueError):
            m.firmware_for("nope")

    def test_start_refuses_what_it_cant_move(self):
        m = oepl1ap.Migrator(mock.Mock())
        with mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO, env="OTHER")):
            with self.assertRaises(ValueError):
                m.start("10.0.0.5")


class TestUnreachable(unittest.TestCase):
    """A move where the AP never asks for its firmware (a firewall, client isolation): it stops soon, and says why."""
    def run_move(self, d_update=None):
        m = oepl1ap.Migrator(mock.Mock())
        job = {"ip": "127.0.0.1", "firmware": "f", "name": ""}

        def update_ota(url, fields):  # (by now the download is registered)
            for d in m.downloads.values():
                d.update(d_update or {})
            return 200, "ok"
        real_sleep = time.sleep
        with mock.patch.object(oepl1ap, "http_post", side_effect=update_ota), \
                mock.patch.object(oepl1ap, "ASK_TIMEOUT_S", 0.3), \
                mock.patch.object(m, "download_url", return_value="http://192.168.7.2:8470/migrate/x.bin"), \
                mock.patch.object(oepl1ap.time, "sleep", lambda s: real_sleep(0.05)):
            with self.assertRaises(ValueError) as cm:
                m._move(job, b"firmware")
        return str(cm.exception)

    def test_never_asked(self):
        e = self.run_move()
        self.assertIn("did not reach this coordinator at http://192.168.7.2:8470", e)
        self.assertIn("firewall", e)
        self.assertIn("isolation", e)
        self.assertIn("still runs OEPL1", e)

    def test_asked_from_another_address(self):
        self.assertIn("came from 10.9.9.9", self.run_move({"wrong_from": "10.9.9.9"}))


class TestSideChannel(unittest.TestCase):
    def test_parse(self):
        i = {}
        for line in ("device OEPL2-AP-1A2B OEPL2-BRIDGE/s3/yellow/0001 AA:BB:CC:DD:1A:2B", "wifi Home net", "ip 10.0.0.5",
                     "rssi -61", "c6 running 0311 0", "link 1 10.0.0.2", "uptime 42", "hotspot ", "future thing 1", "."):
            sidechan.parse_line(i, line)
        self.assertEqual(i["name"], "OEPL2-AP-1A2B")
        self.assertEqual(i["wifi"], "Home net")
        self.assertEqual(i["rssi"], -61)
        self.assertEqual(i["radio"], {"state": "running", "version": "0311", "percent": 0})
        self.assertEqual(i["link"], {"connected": True, "peer": "10.0.0.2"})
        self.assertNotIn("future", i)


class TestDiscovery(unittest.TestCase):
    def reply(self, ip="10.0.0.9", alias=b"kitchen", ch=25, tags=3, ver=0x25, udp=1, cut=0):
        b = bytes([oepl1ap.PKT_APLIST_REPLY]) + oepl1ap.APLIST.pack(bytes(map(int, ip.split("."))), alias, ch, tags, ver, udp)
        return b[:len(b) - cut]

    def test_request_layout(self):
        r = oepl1ap.aplist_request("10.0.0.2")
        self.assertEqual((r[0], r[1:5], len(r), r[-1]), (0x80, bytes([10, 0, 0, 2]), 1 + 41, 1))  # udpVersion 1

    def test_reply(self):
        self.assertEqual(oepl1ap.parse_aplist_reply(self.reply(), "10.0.0.9"),
                         {"ip": "10.0.0.9", "alias": "kitchen", "channel": 25, "tags": 3, "radio_version": 0x25})
        old = oepl1ap.parse_aplist_reply(self.reply(cut=1), "10.0.0.9")  # older firmware: no udpVersion
        self.assertEqual(old["channel"], 25)
        self.assertIsNone(oepl1ap.parse_aplist_reply(oepl1ap.aplist_request(), "10.0.0.2"))  # our own request
        self.assertIsNone(oepl1ap.parse_aplist_reply(b"\x81short", "10.0.0.9"))

    def test_broadcast_address(self):
        self.assertEqual(oepl1ap._broadcast("192.168.7.150", "255.255.255.0"), "192.168.7.255")
        self.assertEqual(oepl1ap._broadcast("192.168.1.7", "255.255.0.0"), "192.168.255.255")
        self.assertEqual(oepl1ap._broadcast("192.168.1.7", None), "192.168.1.255")

    def test_scan_probes_what_answers(self):
        m = oepl1ap.Migrator(mock.Mock())
        heard = [{"ip": "10.0.0.9", "alias": "kitchen", "channel": 25, "tags": 3, "radio_version": 0x25}]
        with mock.patch.object(oepl1ap, "discover", return_value=heard), \
                mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO)):
            f = m.scan()
        self.assertFalse(f["scanning"])
        self.assertEqual(len(f["aps"]), 1)
        a = f["aps"][0]
        self.assertEqual((a["ip"], a["alias"], a["probe"]["kind"], a["probe"]["supported"], a["job"]),
                         ("10.0.0.9", "kitchen", "oepl1", True, None))
        self.assertEqual(m.coord.event.call_count, 1)  # told once ...
        with mock.patch.object(oepl1ap, "discover", return_value=heard), \
                mock.patch.object(oepl1ap, "http_json", return_value=dict(OEPL1_SYSINFO)):
            m.scan()
        self.assertEqual(m.coord.event.call_count, 1)  # ... not on every look

    def test_compat_off(self):
        m = oepl1ap.Migrator(mock.Mock(oepl1_compat=False))
        with mock.patch.object(oepl1ap, "discover") as d:
            f = m.scan()
        d.assert_not_called()
        self.assertIn("off", f["error"])
        with self.assertRaisesRegex(ValueError, "off"):
            m.start("10.0.0.9")

    def test_scan_error_is_kept(self):
        m = oepl1ap.Migrator(mock.Mock())
        with mock.patch.object(oepl1ap, "discover", side_effect=OSError("port 16033 in use")):
            f = m.scan()
        self.assertIn("16033", f["error"])
        self.assertFalse(f["scanning"])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""USB port names of ESP32 APs: /dev/serial/by-id paths, usb:<serial number>, COMn; resolving them (aplink)."""
import unittest
from unittest import mock

import fakes  # noqa: F401 (sys.path)
import aplink

BYID = aplink.BY_ID + "12:34:56:78:9A:BC-if00"


class TestPorts(unittest.TestCase):
    def test_names(self):
        self.assertEqual(aplink.usb_serial(BYID), "12:34:56:78:9A:BC")
        self.assertEqual(aplink.usb_serial("usb:12:34:56:78:9A:BC"), "12:34:56:78:9A:BC")
        self.assertIsNone(aplink.usb_serial("/dev/ttyUSB0"))
        self.assertTrue(aplink.same_port(BYID, "usb:12:34:56:78:9A:BC"))
        self.assertFalse(aplink.same_port(BYID, "usb:12:34:56:78:9A:BD"))
        self.assertFalse(aplink.same_port("/dev/ttyUSB0", "/dev/ttyUSB1"))

    def test_targets(self):
        self.assertEqual(aplink.normalize_target("usb:12:34:56:78:9A:BC"), "serial:usb:12:34:56:78:9A:BC")
        self.assertEqual(aplink.normalize_target("COM7"), "serial:COM7")
        for bad in ("usb:", "COM", "C:\\\\x", "usb:a b"):
            with self.assertRaises(ValueError):
                aplink.parse_target(bad)

    def test_resolve(self):
        ports = {"12:34:56:78:9A:BC": "/dev/ttyACM1"}
        with mock.patch.object(aplink, "_esp_comports", return_value=ports):
            self.assertEqual(aplink.resolve_port("usb:12:34:56:78:9A:BC"), "/dev/ttyACM1")
            with mock.patch("os.path.exists", return_value=False):  # a container: no /dev/serial/by-id
                self.assertEqual(aplink.resolve_port(BYID), "/dev/ttyACM1")
            with mock.patch("os.path.exists", return_value=True):
                self.assertEqual(aplink.resolve_port(BYID), BYID)
            self.assertEqual(aplink.resolve_port("/dev/ttyUSB0"), "/dev/ttyUSB0")
            with self.assertRaises(ConnectionError):
                aplink.resolve_port("usb:00:00:00:00:00:01")

    def test_list_without_by_id(self):
        with mock.patch("glob.glob", return_value=[]), \
                mock.patch.object(aplink, "_esp_comports", return_value={"B": "COM4", "A": "COM3"}):
            self.assertEqual(aplink.usb_ports(), ["usb:A", "usb:B"])


if __name__ == "__main__":
    unittest.main()

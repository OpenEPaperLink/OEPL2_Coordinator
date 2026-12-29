# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""EFR32 AP update images in the AP firmware library (apfirmware.parse_efr)."""
import hashlib
import struct
import unittest

import fakes  # noqa: F401  (sets sys.path)
import apfirmware


def efr_image(chip=21, load=0x00006000, marker=b"OEPL2-AP/mg21/uart0-b1-b0-115200-gw03/030c\0", size=4096):
    app = bytearray(b"\x00\x80\x00\x20" + b"\x00" * (size - 4))
    app[100:100 + len(marker)] = marker
    app = bytes(app)
    return struct.pack("<8sHHII32s12x", b"OEPL2EFR", 64, chip, load, len(app), hashlib.sha256(app).digest()) + app


class TestEfr(unittest.TestCase):
    def test_parse(self):
        blob = efr_image()
        d = apfirmware.parse(blob)
        self.assertEqual((d["kind"], d["chip"], d["link"], d["version"]), ("app", "mg21", "uart0-b1-b0-115200-gw03", "030c"))
        self.assertEqual(d["app"], blob)  # the whole file goes to the AP
        d24 = apfirmware.parse(efr_image(24, 0x08008000, b"OEPL2-AP/mg24/uart0/030c\0"))
        self.assertEqual(d24["chip"], "mg24")

    def test_refused(self):
        good = efr_image()
        damaged = good[:200] + bytes([good[200] ^ 1]) + good[201:]
        for bad, why in ((damaged, "SHA-256"), (efr_image(load=0x08008000), "loads at"),
                         (efr_image(chip=22), "unknown"), (efr_image(marker=b"OEPL2-AP/mg24/uart0/030c\0"), "marker says"),
                         (good[:1000], "does not fit"), (b"OEPL2EFR" + b"\x00" * 10, "too short")):
            with self.assertRaises(ValueError, msg=why) as e:
                apfirmware.parse(bad)
            self.assertIn(why, str(e.exception))


if __name__ == "__main__":
    unittest.main()

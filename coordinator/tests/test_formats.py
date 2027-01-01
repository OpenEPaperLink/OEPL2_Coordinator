# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""zlib images (data type 0x30) and per-chip firmware validation."""
import struct
import unittest
import zlib

from fakes import cleanup  # noqa: F401  (sets sys.path)

import imaging
import proto


def arm_image(size=111 * 1024, sp=0x20127800, reset=0x00100101, build="M2_88MZ_75_BWR", ver=0x0001):
    b = bytearray(struct.pack("<II", sp, reset) + bytes(size - 8))
    m = b"OEPL2-FW/%s/%04X\0" % (build.encode(), ver)
    b[0x200:0x200 + len(m)] = m
    return bytes(b)


class TestZlib(unittest.TestCase):
    def test_ident_tlv06_with_window(self):
        i = proto.parse_ident(bytes([6, 3]) + struct.pack("<H", 0b1110) + bytes([13]))
        self.assertEqual(i["formats"], ["raw2bpp", "g5", "zlib"])
        self.assertEqual(i["zlib_wbits"], 13)
        i = proto.parse_ident(bytes([6, 2]) + struct.pack("<H", 0b0110))
        self.assertEqual(i["formats"], ["raw2bpp", "g5"])
        self.assertNotIn("zlib_wbits", i)

    def test_payload_roundtrip_and_window(self):
        w, h = 640, 384
        buf = bytearray(w * h // 8 * 2)
        for y in range(h):  # some text-like structure, not trivially compressible
            for x in range(0, w // 8, 7):
                buf[y * w // 8 + x] = (x * 37 + y * 11) & 0xFF
        data, dt = imaging.payload(bytes(buf), (w, h, 0), allow_g5=False, zlib_wbits=13)
        self.assertEqual(dt, proto.DATATYPE_ZLIB)
        self.assertEqual(int.from_bytes(data[:4], "little"), len(buf))
        self.assertEqual((data[4] >> 4) + 8, 13)  # CINFO: the window the stream needs
        self.assertEqual(zlib.decompress(data[4:], 13), bytes(buf))
        # without the window byte no zlib
        _, dt = imaging.payload(bytes(buf), (w, h, 0), allow_g5=False)
        self.assertEqual(dt, proto.DATATYPE_RAW_2BPP)


class TestFirmwareChips(unittest.TestCase):
    def test_chip_from_ota_type(self):
        self.assertEqual(proto.fw_chip("oepl2-88mz100-M2_88MZ_75_BWR"), "88mz100")
        self.assertEqual(proto.fw_chip("oepl2-zbs243-M2_ZBS_29_SSDVAR_BWR"), "zbs243")
        self.assertEqual(proto.fw_chip(None), "zbs243")
        self.assertEqual(proto.fw_chip("oepl2-efr32bg22-SOLUM_M3_BWR_29"), "efr32bg22")  # a chip new to us: as named
        self.assertEqual(proto.fw_chip("something-else"), "zbs243")

    def test_arm_image(self):
        self.assertEqual(proto.parse_fw(arm_image(), "88mz100"), {"build": "M2_88MZ_75_BWR", "version": 1})
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(), "zbs243")  # too large and no LJMP
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(sp=0x20000000), "88mz100")
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(sp=0x20127802), "88mz100")  # not aligned
        self.assertTrue(proto.parse_fw(arm_image(sp=0x20128000), "88mz100"))  # top of SRAM included
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(reset=0x00128001), "88mz100")  # past the code window
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(reset=0x00000101), "88mz100")  # below the link base
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(reset=0x00100100), "88mz100")  # not Thumb
        with self.assertRaises(ValueError):
            proto.parse_fw(arm_image(size=0x2FFE1), "88mz100")

    def test_zbs_image_unchanged(self):
        b = bytearray(b"\x02\x00\x10" + bytes(1021))
        b[0x100:0x123] = b"OEPL2-FW/M2_ZBS_29_SSDVAR_BWR/001B\0"
        self.assertEqual(proto.parse_fw(bytes(b))["version"], 0x1B)
        with self.assertRaises(ValueError):
            proto.parse_fw(bytes(b), "88mz100")




class TestSupports(unittest.TestCase):
    def test_feature_bits_and_zbs_versions(self):
        zbs_old = {"fw": 0x0016, "info": {"ota_type": "oepl2-zbs243-M2_ZBS_29_SSDVAR_BWR", "features": ["battery"]}}
        zbs_new = {"fw": 0x001B, "info": {"ota_type": "oepl2-zbs243-M2_ZBS_29_SSDVAR_BWR"}}
        mz = {"fw": 0x0100, "info": {"ota_type": "oepl2-88mz100-M2_88MZ_75_BWR", "features": ["battery"]}}
        mz_redraw = {"fw": 0x0100, "info": {"ota_type": "oepl2-88mz100-M2_88MZ_75_BWR", "features": ["redraw"]}}
        zbs_old["caps"] = zbs_new["caps"] = mz["caps"] = mz_redraw["caps"] = proto.CAP_NFC
        chipless = {"fw": 0x001C, "caps": 0x01, "info": {"ota_type": "oepl2-zbs243-M2_ZBS_29_SSDVAR_BWR",
                                                          "features": ["nfc", "redraw", "nfc_write"]}}
        self.assertFalse(proto.supports(chipless, "nfc_write"))
        self.assertTrue(proto.supports(chipless, "redraw"))
        self.assertFalse(proto.supports(zbs_old, "redraw"))
        self.assertTrue(proto.supports(zbs_old, "nfc_write"))
        self.assertTrue(proto.supports(zbs_new, "redraw"))
        self.assertFalse(proto.supports(mz, "redraw"))  # a high version on another chip proves nothing
        self.assertFalse(proto.supports(mz, "nfc_write"))
        self.assertTrue(proto.supports(mz_redraw, "redraw"))
        self.assertEqual(proto.parse_ident(bytes([10, 2]) + struct.pack("<H", 0xC0))["features"], ["redraw", "nfc_write"])


class TestG5Limit(unittest.TestCase):
    @unittest.skipIf(imaging.g5 is None, "third_party/g5 is not there")
    def test_busy_lines_go_raw(self):
        w, h = 400, 300
        plain = bytearray(w * h // 8 * 2)
        plain[100:110] = b"\xff" * 10  # one short bar: G5 shrinks this a lot
        self.assertEqual(imaging.max_line_flips(bytes(plain), w), 2)
        _, dt = imaging.payload(bytes(plain), (w, h, 0), g5_max_flips=156)
        self.assertEqual(dt, proto.DATATYPE_G5)
        busy = bytearray(plain)
        busy[0:50] = b"\xaa" * 50  # one line of alternating pixels: 400 changes
        self.assertEqual(imaging.max_line_flips(bytes(busy), w), 400)
        _, dt = imaging.payload(bytes(busy), (w, h, 0), g5_max_flips=156)
        self.assertEqual(dt, proto.DATATYPE_RAW_2BPP)
        _, dt = imaging.payload(bytes(busy), (w, h, 0))  # no limit known (another chip): G5 if smaller
        self.assertEqual(dt, proto.DATATYPE_G5)

    def test_without_g5(self):
        """third_party/g5 removed (its license): zlib for tags that take it, else raw."""
        w, h = 400, 300
        plain = bytearray(w * h // 8 * 2)
        plain[100:110] = b"\xff" * 10
        saved, imaging.g5 = imaging.g5, None
        try:
            self.assertEqual(imaging.payload(bytes(plain), (w, h, 0))[1], proto.DATATYPE_RAW_2BPP)
            self.assertEqual(imaging.payload(bytes(plain), (w, h, 0), zlib_wbits=13)[1], proto.DATATYPE_ZLIB)
        finally:
            imaging.g5 = saved

    def test_ident_tlv0e(self):
        self.assertEqual(proto.parse_ident(bytes([14, 2]) + struct.pack("<H", 156))["g5_max_flips"], 156)


class TestNrf52811(unittest.TestCase):
    def img(self, sp=0x20006000, reset=0x00004101, size=0x10000, marker=b"OEPL2-FW/M3_UNIVERSAL/0x0200\0"):
        b = bytearray(struct.pack("<II", sp, reset) + bytes(size - 8))
        b[0x400:0x400 + len(marker)] = marker
        return bytes(b)

    def test_chip_and_marker(self):
        self.assertEqual(proto.fw_chip("oepl2-nrf52811-M3_UNIVERSAL"), "nrf52811")
        self.assertEqual(proto.parse_fw(self.img(), "nrf52811"), {"build": "M3_UNIVERSAL", "version": 0x0200})
        self.assertEqual(proto.parse_fw(self.img(marker=b"OEPL2-FW/M3_UNIVERSAL/0201\0"), "nrf52811")["version"], 0x0201)

    def test_limits(self):
        for bad in (dict(sp=0x20000000), dict(sp=0x20006004), dict(sp=0x20005ffe), dict(reset=0x00004100),
                    dict(reset=0x00003fff), dict(reset=0x00014001), dict(size=8191), dict(size=0x2C001)):
            with self.assertRaises(ValueError, msg=bad):
                proto.parse_fw(self.img(**bad), "nrf52811")
        self.assertTrue(proto.parse_fw(self.img(size=8192, reset=0x00005fff), "nrf52811"))
        self.assertTrue(proto.parse_fw(self.img(size=0x2C000, reset=0x0002ffff), "nrf52811"))
        with self.assertRaises(ValueError):  # a ZBS243 check would refuse it: no LJMP
            proto.parse_fw(self.img(), "zbs243")



class TestApStats(unittest.TestCase):
    def test_link_bad(self):
        import aplink
        base = struct.pack("<10I", *range(10)) + struct.pack("<HHHI", 3, 400, 5, 80000)
        self.assertNotIn("link_bad", aplink.parse_stats(base))  # AP fw before 030A
        d = aplink.parse_stats(base + struct.pack("<I", 7))
        self.assertEqual((d["link_bad"], d["chunk_in"], d["free_heap"]), (7, 6, 80000))


class TestRotation(unittest.TestCase):
    def test_all_quarter_turns(self):
        from PIL import Image
        w, h = 20, 12
        q = Image.new("P", (w, h), 0)
        q.putpixel((0, 0), 1)       # black: top left of the picture
        q.putpixel((w - 1, 0), 2)   # accent: top right
        for rot, (bw, bh) in ((0, (w, h)), (1, (h, w)), (2, (w, h)), (3, (h, w))):
            buf = imaging.to_buffer(q, (w, h, rot))
            self.assertEqual(len(buf), 2 * ((bw + 7) // 8) * bh)
            back = imaging.from_buffer(buf, (w, h, rot))
            self.assertEqual(back.getpixel((0, 0)), (0, 0, 0), rot)
            self.assertEqual(back.getpixel((w - 1, 0)), (255, 0, 0), rot)
            self.assertEqual(back.getpixel((5, 5)), (255, 255, 255), rot)
        # where the picture's top-left pixel lands in the buffer
        at = {r: [(x, y) for y in range(imaging.buf_size(w, h, r)[1]) for x in range(imaging.buf_size(w, h, r)[0])
                  if imaging.buf_to_image(w, h, r)(x, y) == (0, 0)][0] for r in range(4)}
        self.assertEqual(at, {0: (0, 0), 1: (0, w - 1), 2: (w - 1, h - 1), 3: (h - 1, 0)})
        with self.assertRaises(ValueError):
            imaging.buf_to_image(w, h, 4)

    @unittest.skipIf(imaging.g5 is None, "third_party/g5 is not there")
    def test_payload_g5_header_by_rotation(self):
        w, h = 32, 16
        for rot in range(4):
            bw, bh = imaging.buf_size(w, h, rot)
            buf = bytes(2 * bw // 8 * bh)
            data, dt = imaging.payload(buf, (w, h, rot))
            self.assertEqual(dt, proto.DATATYPE_G5)
            hdr = struct.unpack("<BHHB", data[:6])
            self.assertEqual(hdr, (6, bh, bw, 2) if rot % 2 else (6, bw, bh, 2), rot)


class TestNfcChips(unittest.TestCase):
    def test_short_form_tnb132m(self):
        n = proto.parse_ident(bytes([13, 2, 0x30, 1]))["nfc"]
        self.assertEqual((n["chip"], n["ndef_bytes"]), ("TNB132M (type 3)", 820))
        n = proto.parse_ident(bytes([13, 2, 0x55, 1]))["nfc"]  # an unknown short form: no guess
        self.assertNotIn("chip", n)


class TestButtons(unittest.TestCase):
    def test_wake_button_and_list(self):
        ci = proto.parse_checkin(bytes([0, 5, 3, 2, 0xFF, 1]))
        self.assertEqual((ci["wake_reason"], ci["wake_button"]), ("button 1", 1))
        ci = proto.parse_checkin(bytes([0, 5, 2, 2, 0xFF]))  # no third byte: as before
        self.assertEqual((ci["wake_reason"], ci["wake_button"]), ("button/GPIO", None))
        ci = proto.parse_checkin(bytes([0, 5, 3, 2, 0xFF, 0]))  # 0 = unknown
        self.assertIsNone(ci["wake_button"])
        ci = proto.parse_checkin(bytes([0, 5, 3, 0, 0xFF, 1]))  # a timer wake carries no button
        self.assertEqual((ci["wake_reason"], ci["wake_button"]), ("timer", None))
        self.assertEqual(proto.parse_ident(bytes([0x10, 2]) + struct.pack("<H", 0b1000000011))["buttons"], [1, 2, 10])


if __name__ == "__main__":
    unittest.main()


import os  # noqa: E402


class TestNewChip(unittest.TestCase):
    """A tag type the coordinator has never heard of: everything it needs comes from the tag (identify)."""

    def img(self, size=4096):
        b = bytearray(os.urandom(size))
        m = b"OEPL2-FW/SOLUM_M3_BWR_29/0002\0"
        b[1000:1000 + len(m)] = m
        return bytes(b)

    def test_generic_checks(self):
        self.assertEqual(proto.parse_fw(self.img(), "efr32bg22"), {"build": "SOLUM_M3_BWR_29", "version": 2})
        with self.assertRaisesRegex(ValueError, "at most"):
            proto.parse_fw(self.img(8192), "efr32bg22", most=4096)
        with self.assertRaisesRegex(ValueError, "marker"):
            proto.parse_fw(os.urandom(4096).replace(b"OEPL2-FW/", b"x" * 9), "efr32bg22")
        with self.assertRaisesRegex(ValueError, "too small"):
            proto.parse_fw(self.img(100), "efr32bg22")

    def test_library_takes_a_named_file(self):
        import tagfirmware
        self.assertEqual(tagfirmware.detect(self.img(), "oepl2-efr32bg22-SOLUM_M3_BWR_29-0002.bin")["chip"], "efr32bg22")

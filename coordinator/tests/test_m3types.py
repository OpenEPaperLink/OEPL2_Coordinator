import unittest

import fakes  # noqa: F401 (puts coordinator/ on the import path)
import m3types as m


class TestM3Types(unittest.TestCase):
    def test_every_dump_parses_and_its_mac_checks(self):
        known = 0
        for name, hx in m.DUMPS:
            u = m.parse_uicr(m.dump_bytes(hx))
            if u["stype"] not in m.STYPES:
                continue
            known += 1
            for sfx in m.STYPES[u["stype"]][1]:
                mac = m.fw_mac(u["id"], sfx)
                r = m.check_label(mac)
                self.assertTrue(r["ok"], (name, mac))
                self.assertIn(u["stype"], [f["stype"] for f in r["fits"]], (name, mac))
                self.assertEqual(r["uicr_id"], u["id"].hex())
        self.assertGreater(known, 25)

    def test_worked_example(self):  # the 2.2" dump 49 B6 77 7E, suffix B190
        self.assertEqual(m.fw_mac(bytes.fromhex("49B6777E"), 0xB190), "7E77B649B19A")
        r = m.check_label("0000-7e77-b649-b19a")
        self.assertTrue(r["ok"])
        self.assertEqual(r["type_digits"], "B19")
        self.assertEqual([f["name"] for f in r["fits"]], ['2.2" BWR'])

    def test_carry_suffix(self):  # BA9B: the check digit carries into the type digits
        mac = m.fw_mac(bytes.fromhex("06000000"), 0xBA9B)
        self.assertEqual(mac, "00000006BAA0")
        self.assertTrue(m.check_label(mac)["ok"])

    def test_typo_and_unknown(self):
        self.assertFalse(m.check_label("7E77B649B19B")["ok"])
        self.assertFalse(m.check_label("12345")["ok"])
        r = m.check_label("123456789AB" + "%X" % m.nibble_xor("123456789AB"))  # valid digits, unknown type
        self.assertTrue(r["ok"])
        self.assertEqual(r["fits"], [])
        self.assertIn("new tag type", r["note"])

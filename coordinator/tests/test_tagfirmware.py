# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The tag firmware library (tagfirmware.py): files, release sources, requirements, updates per tag."""
import hashlib
import http.server
import json
import os
import shutil
import tempfile
import threading
import time
import unittest

from fakes import FakeLink, cleanup, paired_tag, tempdata
import coordinator
import tagfirmware

MAC = "0000021c0a0b0c11"
BUILD = "M2_ZBS_29_SSDVAR_BWR"


def zbs_image(build=BUILD, ver=0x001F, pad=2048):
    blob = bytearray(b"\x02\x00\x10" + b"\x00" * pad)
    m = ("OEPL2-FW/%s/%04x\0" % (build, ver)).encode()
    blob[200:200 + len(m)] = m
    return bytes(blob)


class Server:
    """A local web server for a release: a manifest and its files."""
    def __init__(self, files, manifest):
        self.dir = tempfile.mkdtemp(prefix="oepl2rel-")
        for n, b in files.items():
            with open(os.path.join(self.dir, n), "wb") as f:
                f.write(b)
        with open(os.path.join(self.dir, "manifest.json"), "w") as f:
            json.dump(manifest, f)
        d = self.dir

        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **k):
                super().__init__(*a, directory=d, **k)

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/" % self.httpd.server_port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


def entry(name, blob, build, ver, requires=None):
    return {"url": name, "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob), "kind": "tag",
            "chip": "zbs243", "build": build, "version": ver, "requires": requires}


class TestLibrary(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="oepl2lib-")
        self.lib = tagfirmware.Library(self.d)

    def tearDown(self):
        cleanup(self.d)

    def test_add_list_newest(self):
        e = self.lib.add(zbs_image(ver=0x1E))
        self.assertEqual((e["chip"], e["build"], e["version"]), ("zbs243", BUILD, 0x1E))
        self.assertEqual(e["name"], "oepl2-zbs243-%s-001E.bin" % BUILD)
        self.assertEqual(self.lib.add(zbs_image(ver=0x1E))["id"], e["id"])  # the same file once
        self.lib.add(zbs_image(ver=0x20))
        self.lib.add(zbs_image("M2_ZBS_26_SSDVAR_BWR", 0x21))
        self.assertEqual(self.lib.newest(BUILD)["version"], 0x20)
        self.assertIsNone(self.lib.newest(BUILD, "88mz100"))
        with self.assertRaises(ValueError):
            self.lib.add(b"\x00" * 4096)
        self.lib.remove(e["id"])
        self.assertEqual(len(self.lib.list()), 2)

    def test_requires(self):
        e = {"requires": {"ap": "030D"}}
        self.assertIn("access points first", tagfirmware.check(e, [0x030C, 0x030D]))
        self.assertIsNone(tagfirmware.check(e, [0x030D]))
        self.assertIn("coordinator", tagfirmware.check({"requires": {"coordinator": "99.0"}}, []))
        self.assertIn("protocol", tagfirmware.check({"requires": {"protocol": 3}}, []))
        self.assertIsNone(tagfirmware.check({}, []))

    def test_fetch_manifest(self):
        a, b, bad = zbs_image(ver=0x20), zbs_image("M2_ZBS_26_SSDVAR_BWR", 0x20), zbs_image("M2_ZBS_42_SSDVAR_BWR")
        files = {"oepl2-zbs243-%s-0020.bin" % BUILD: a, "oepl2-zbs243-M2_ZBS_26_SSDVAR_BWR-0020.bin": b,
                 "oepl2-zbs243-M2_ZBS_42_SSDVAR_BWR-001F.bin": bad}
        man = {"schema": 1, "files": [entry(n, v, n.split("-")[2], n[-8:-4], {"ap": "030C"}) for n, v in files.items()]}
        man["files"][2]["sha256"] = "00" * 32  # a damaged file
        man["files"].append({"url": "oepl2-ap-c6-usb-030c.bin", "kind": "ap"})  # not ours
        srv = Server(files, man)
        try:
            rep = self.lib.fetch([srv.url + "manifest.json"], wanted={BUILD, "M2_ZBS_42_SSDVAR_BWR"})
            self.assertEqual(rep[0]["new"], ["oepl2-zbs243-%s-0020.bin" % BUILD])
            self.assertEqual(len(rep[0]["errors"]), 1)
            self.assertIn("SHA-256", rep[0]["errors"][0])
            e = self.lib.newest(BUILD)
            self.assertEqual((e["source"], e["requires"]), (srv.url + "manifest.json", {"ap": "030C"}))
            self.assertEqual(self.lib.fetch([srv.url + "manifest.json"], wanted={BUILD})[0]["new"], [])  # nothing new
            # a tag's own URL: its own build only
            rep = self.lib.fetch([(srv.url + "manifest.json", {"M2_ZBS_26_SSDVAR_BWR"})])
            self.assertEqual(rep[0]["new"], ["oepl2-zbs243-M2_ZBS_26_SSDVAR_BWR-0020.bin"])
        finally:
            srv.close()


class TestCoordinator(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, fw=0x1E, last_seen=time.time())})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.l1 = FakeLink("02aa00fffe000001")
        self.l1.fw = 0x030C
        self.c.links = {"02aa00fffe000001": self.l1}

    def tearDown(self):
        cleanup(self.d)

    def test_update_available_and_send(self):
        t = self.c.tag(MAC)
        self.assertIsNone(self.c.tag_view(t)["fw_update"])
        self.c.tagfw.add(zbs_image(ver=0x1E))  # what it runs: no update
        self.assertIsNone(self.c.tag_view(t)["fw_update"])
        e = self.c.tagfw.add(zbs_image(ver=0x20), requires={"ap": "030D"})
        u = self.c.tag_view(t)["fw_update"]
        self.assertEqual((u["version"], u["id"]), ("0020", e["id"]))
        self.assertIn("access points", u["blocked"])
        with self.assertRaises(ValueError):
            self.c.set_firmware_file(MAC, e["id"])
        self.l1.fw = 0x030D
        self.assertIsNone(self.c.tag_view(t)["fw_update"]["blocked"])
        fw = self.c.set_firmware_file(MAC, e["id"])
        self.assertEqual(fw["version"], 0x20)
        self.assertEqual(t["queue"][-1]["kind"], "firmware")

    def checkin(self, fw, flags=0, ack=None):
        import aplink
        import proto
        from fakes import checkin_body, ev_checkin, tlv
        t = self.c.tag(MAC)
        self.ctr = getattr(self, "ctr", 200) + 1
        self.c._on_event(self.l1, aplink.E_CHECKIN, ev_checkin(MAC, self.ctr, checkin_body(
            fw=fw, flags=flags, ack=t.get("last_ack_seq", 0) if ack is None else ack, tlvs=tlv(4, b"\x21"))))
        return proto

    def apply(self):
        """The tag acknowledges the queued firmware and says it applies it."""
        import proto
        t = self.c.tag(MAC)
        h = [q for q in t["queue"] if q["kind"] == "firmware"][0]
        self.checkin(0x1E, flags=proto.CI_OTA_APPLY, ack=h["seq"])
        self.assertTrue(t.get("fw_applying"))

    def test_not_applied_is_sent_once_more(self):
        import proto
        t = self.c.tag(MAC)
        e = self.c.tagfw.add(zbs_image(ver=0x20))
        self.c.set_firmware_file(MAC, e["id"])
        self.apply()
        self.checkin(0x1E, flags=proto.CI_BOOT)  # back on the old version: sent again, once
        self.assertEqual(len([q for q in t["queue"] if q["kind"] == "firmware"]), 1)
        self.apply()
        self.checkin(0x1E, flags=proto.CI_BOOT)  # again not applied: only a warning now
        self.assertFalse([q for q in t["queue"] if q["kind"] == "firmware"])
        self.assertIsNotNone(self.c.tag_view(t)["fw_update"])  # the Update button stays
        self.c.set_firmware_file(MAC, e["id"])  # by hand, and this time it takes
        self.apply()
        self.checkin(0x20, flags=proto.CI_BOOT)
        self.assertNotIn("fw_applying", t)
        self.assertNotIn("fw_retry", t)

    def test_defaults_domains_wanted(self):
        self.assertEqual(self.c.state["fw_sources"], coordinator.DEFAULT_FW_SOURCES)
        t = self.c.tag(MAC)
        t["info"]["ota_url"] = "https://example.org/fw/manifest.json"
        lib = self.c.tag_fw_library()
        self.assertEqual(lib["tag_urls"], [{"url": "https://example.org/fw/manifest.json", "domain": "example.org",
                                            "allowed": False, "tags": 1, "in_sources": False}])
        t["info"]["ota_url"] = "https://github.com/OpenEPaperLink/Tag_FW_ZBS243"  # a default source: no question
        self.assertTrue(self.c.tag_fw_library()["tag_urls"][0]["in_sources"])
        self.assertEqual(self.c._fw_wanted()[1], {"https://github.com/OpenEPaperLink/Tag_FW_ZBS243": {BUILD}})
        self.assertTrue(tagfirmware.same_source("https://github.com/OpenEPaperLink/Tag_FW_ZBS243/releases/",
                                                "https://github.com/openepaperlink/tag_fw_zbs243"))
        t["info"]["ota_url"] = "https://example.org/fw/manifest.json"
        self.c.set_fw_domain("Example.org", True)
        self.assertTrue(self.c.tag_fw_library()["tag_urls"][0]["allowed"])
        with self.assertRaises(ValueError):
            self.c.set_fw_domain("not a domain/", True)
        wanted, own = self.c._fw_wanted()
        self.assertEqual((wanted, own), ({BUILD}, {"https://example.org/fw/manifest.json": {BUILD}}))

    def test_migration_uses_the_library(self):
        self.assertIsNone(self.c.tag_image_path("M2_TEST_BOARD"))
        e = self.c.tagfw.add(zbs_image("M2_TEST_BOARD", 0x20))
        self.assertEqual(self.c.tag_image_path("M2_TEST_BOARD"), e["path"])


if __name__ == "__main__":
    unittest.main()

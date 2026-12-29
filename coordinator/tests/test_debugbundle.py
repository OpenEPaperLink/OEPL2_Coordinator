# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Debug bundles (debugbundle.py): contents, no keys, the log filter."""
import io
import json
import logging
import time
import unittest
import zipfile

from fakes import FakeLink, cleanup, paired_tag, tempdata
import coordinator
import debugbundle

MAC = "0000021c0a0b0c11"
OTHER = "0000021c0a0b0c12"


class TestBundle(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, caps=0x25, last_seen=time.time()), OTHER: paired_tag(OTHER)})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.c.links = {"02aa00fffe000001": FakeLink("02aa00fffe000001")}
        self.ring = debugbundle.install()
        self.ring.lines.clear()
        self.level = logging.getLogger().level
        logging.getLogger().setLevel(logging.INFO)  # as web.py runs it

    def tearDown(self):
        logging.getLogger().setLevel(self.level)
        cleanup(self.d)

    def test_tag_bundle(self):
        key = self.c.tag(MAC)["key"]
        log = logging.getLogger("coord")
        log.info("%s identified: test", MAC)
        log.info("%s identified: someone else", OTHER)
        log.info("- AP c6 connected (session 3)")
        log.info("%s secret %s", MAC, "ab" * 16)
        self.c.event(MAC, "hello", kind="tag")
        self.c.event(OTHER, "not mine", kind="tag")
        z = zipfile.ZipFile(io.BytesIO(debugbundle.build(self.c, MAC)))
        self.assertEqual(sorted(z.namelist()), ["README.txt", "events.json", "log.txt", "tag.json", "versions.json"])
        everything = b"".join(z.read(n) for n in z.namelist()).decode()
        self.assertNotIn(key, everything)  # the tag's key never goes in
        self.assertNotIn("ab" * 16, everything)
        self.assertIn("<redacted>", z.read("log.txt").decode())
        log_txt = z.read("log.txt").decode()
        self.assertIn("identified: test", log_txt)
        self.assertIn("AP c6 connected", log_txt)
        self.assertNotIn(OTHER, log_txt)  # other tags' lines stay out
        self.assertEqual([e["text"] for e in json.loads(z.read("events.json"))], ["hello"])
        self.assertEqual(json.loads(z.read("tag.json"))["mac"], MAC)
        self.assertEqual(json.loads(z.read("versions.json"))["aps"][0]["mac"], "02aa00fffe000001")

    def test_system_bundle(self):
        z = zipfile.ZipFile(io.BytesIO(debugbundle.build(self.c)))
        self.assertNotIn("tag.json", z.namelist())
        v = json.loads(z.read("versions.json"))
        self.assertEqual(sorted(t["mac"] for t in v["tags"]), [MAC, OTHER])
        everything = b"".join(z.read(n) for n in z.namelist()).decode()
        for t in (MAC, OTHER):
            self.assertNotIn(self.c.tag(t)["key"], everything)

    def test_redact(self):
        self.assertEqual(debugbundle.redact({"key": "x", "kt": "y", "power_state": {"code": 0},
                                             "mac": "0000021c0a0b0c11", "list": ["ff" * 16]}),
                         {"power_state": {"code": 0}, "mac": "0000021c0a0b0c11", "list": ["<redacted>"]})
        self.assertTrue(debugbundle.filename(MAC).startswith("oepl2-debug-%s-" % MAC))


if __name__ == "__main__":
    unittest.main()

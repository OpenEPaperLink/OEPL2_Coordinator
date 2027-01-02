# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2027 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Backups (backup.py): export, open with the password, restore."""
import json
import os
import time
import unittest
from unittest import mock

from fakes import cleanup, paired_tag, tempdata
import auth as authmod
import backup
import coordinator

MAC = "0000021c0a0b0c11"


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.d = tempdata({MAC: dict(paired_tag(MAC), image_id=7)})
        self.c = coordinator.Coordinator(self.d)
        self.c._stop = True
        self.a = authmod.Auth(self.d)
        self.a.add_user("admin", "secret123")
        with open(os.path.join(self.c.imgdir, "7.png"), "wb") as f:
            f.write(b"png")
        with open(os.path.join(self.c.imgdir, "8.png"), "wb") as f:
            f.write(b"not referred to")

    def tearDown(self):
        cleanup(self.d)

    def test_round_trip(self):
        blob = backup.export(self.c, self.a, "a good password")
        self.assertTrue(blob.startswith(backup.MAGIC))
        self.assertNotIn(MAC.encode(), blob)  # encrypted
        hdr, files = backup.open_backup(blob, "a good password")
        self.assertEqual(set(files), {"state.json", "aps.json", "users.json", "images/7.png"})  # (not 8: no tag shows it)
        self.a.create_session("admin")
        _, files = backup.open_backup(backup.export(self.c, self.a, "a good password"), "a good password")
        self.assertEqual(json.loads(files["users.json"])["sessions"], {})  # no sign-ins in a backup
        s = backup.summary(hdr, files)
        self.assertEqual((s["tags"], s["users"], s["images"]), (1, 1, 1))

    def test_refusals(self):
        with self.assertRaisesRegex(ValueError, "8 characters"):
            backup.export(self.c, self.a, "short")
        blob = backup.export(self.c, self.a, "a good password")
        with self.assertRaisesRegex(ValueError, "wrong password"):
            backup.open_backup(blob, "another password")
        bad = bytearray(blob)
        bad[-5] ^= 1
        with self.assertRaisesRegex(ValueError, "wrong password, or the file was changed"):
            backup.open_backup(bytes(bad), "a good password")
        with self.assertRaisesRegex(ValueError, "not an OEPL2"):
            backup.open_backup(b"PK\x03\x04 a zip", "x")

    def test_restore_writes_and_keeps_the_old(self):
        blob = backup.export(self.c, self.a, "a good password")
        _, files = backup.open_backup(blob, "a good password")
        self.c.state["tags"][MAC]["alias"] = "changed after the backup"
        self.c._save()
        with mock.patch.object(backup, "restart") as r:
            backup.restore_later(self.c, self.a, files, delay=0)
            for _ in range(100):
                if r.called:
                    break
                time.sleep(0.02)
        self.assertTrue(r.called)
        with open(os.path.join(self.d, "state.json")) as f:
            self.assertNotEqual(json.load(f)["tags"][MAC].get("alias"), "changed after the backup")
        kept = [n for n in os.listdir(self.d) if n.startswith("pre-restore-")]
        self.assertEqual(len(kept), 1)
        with open(os.path.join(self.d, kept[0], "state.json")) as f:
            self.assertEqual(json.load(f)["tags"][MAC]["alias"], "changed after the backup")


if __name__ == "__main__":
    unittest.main()

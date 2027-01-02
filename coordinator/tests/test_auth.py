# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
import os
import unittest

from fakes import read, cleanup, tempdata  # noqa: F401  (sets sys.path)
import auth


class Hdrs(dict):
    def get(self, k, d=None):
        for kk, v in self.items():
            if kk.lower() == k.lower():
                return v
        return d


class TestAuth(unittest.TestCase):
    def setUp(self):
        self.d = tempdata()
        self.now = [1000.0]
        self.a = auth.Auth(self.d, clock=lambda: self.now[0])

    def tearDown(self):
        cleanup(self.d)

    def test_hashing(self):
        h = auth.hash_password("correct horse")
        self.assertEqual(len(bytes.fromhex(h["salt"])), 16)
        self.assertTrue(auth.check_password("correct horse", h))
        self.assertFalse(auth.check_password("wrong horse", h))
        self.assertNotEqual(h["hash"], auth.hash_password("correct horse")["hash"])  # per-user salt

    def test_users_and_file(self):
        self.assertTrue(self.a.needs_setup())
        self.a.add_user("admin", "secret123")
        self.assertFalse(self.a.needs_setup())
        with self.assertRaises(ValueError):
            self.a.add_user("Admin", "secret123")  # case-insensitive duplicate
        with self.assertRaises(ValueError):
            self.a.add_user("bob", "short")
        with self.assertRaises(ValueError):
            self.a.add_user("bad name!", "secret123")
        if os.name != "nt":  # (Windows has no such modes: the installer limits the data folder's access list)
            self.assertEqual(os.stat(os.path.join(self.d, "users.json")).st_mode & 0o777, 0o600)
        raw = read(os.path.join(self.d, "users.json"))
        self.assertNotIn("secret123", raw)
        with self.assertRaises(ValueError):
            self.a.remove_user("admin")  # the last one

    def test_sessions(self):
        self.a.add_user("admin", "secret123")
        self.assertIsNone(self.a.login("admin", "nope"))
        self.assertIsNone(self.a.login("ghost", "secret123"))
        tok = self.a.login("admin", "secret123")
        self.assertEqual(self.a.session_user(tok), "admin")
        self.assertNotIn(tok, read(os.path.join(self.d, "users.json")))  # only the hash is stored
        self.now[0] += auth.SESSION_IDLE + 1
        self.assertIsNone(self.a.session_user(tok))  # idle expiry
        tok = self.a.login("admin", "secret123")
        for _ in range(10):  # sliding, but never past SESSION_MAX
            self.now[0] += auth.SESSION_IDLE - 10
            self.a.session_user(tok)
        self.assertIsNone(self.a.session_user(tok))
        tok = self.a.login("admin", "secret123")
        self.a.logout(tok)
        self.assertIsNone(self.a.session_user(tok))

    def test_password_change_ends_other_sessions(self):
        self.a.add_user("admin", "secret123")
        t1, t2 = self.a.login("admin", "secret123"), self.a.login("admin", "secret123")
        with self.assertRaises(ValueError):
            self.a.set_password("admin", "newsecret1", old="wrong", keep_session=t1)
        self.a.set_password("admin", "newsecret1", old="secret123", keep_session=t1)
        self.assertEqual(self.a.session_user(t1), "admin")
        self.assertIsNone(self.a.session_user(t2))
        self.assertTrue(self.a.verify("admin", "newsecret1"))

    def test_api_keys(self):
        self.a.add_user("admin", "secret123")
        self.a.add_user("bob", "secret123")
        key, info = self.a.create_key("bob", "ha")
        self.assertTrue(key.startswith("oepl2_"))
        self.assertEqual(self.a.key_user(key), "bob")
        self.assertIsNone(self.a.key_user(key + "x"))
        self.assertIsNone(self.a.key_user("nope"))
        self.assertNotIn(key, read(os.path.join(self.d, "users.json")))
        self.assertEqual([k["id"] for k in self.a.keys()], [info["id"]])
        self.a.revoke_key(info["id"])
        self.assertIsNone(self.a.key_user(key))
        key2, _ = self.a.create_key("bob")
        self.a.remove_user("bob")  # deleting a user deletes their keys
        self.assertIsNone(self.a.key_user(key2))

    def test_reload_from_disk(self):
        self.a.add_user("admin", "secret123")
        other = auth.Auth(self.d)  # e.g. users.py while the server runs
        other.add_user("cli", "secret123")
        self.assertIn("cli", [u["name"] for u in self.a.users()])

    def test_csrf_rule(self):
        ok = auth.csrf_ok
        self.assertTrue(ok("GET", Hdrs(), "cookie"))
        self.assertTrue(ok("POST", Hdrs(), "bearer"))
        self.assertFalse(ok("POST", Hdrs(), "cookie"))
        self.assertTrue(ok("POST", Hdrs({"X-Requested-With": "oepl2", "Host": "h:8470"}), "cookie"))
        self.assertTrue(ok("DELETE", Hdrs({"X-Requested-With": "1", "Host": "h:8470", "Origin": "http://h:8470"}), "cookie"))
        self.assertFalse(ok("POST", Hdrs({"X-Requested-With": "1", "Host": "h:8470", "Origin": "http://evil:8470"}), "cookie"))
        self.assertFalse(ok("POST", Hdrs({"X-Requested-With": "1", "Origin": "null"}), "cookie"))

    def test_throttle(self):
        t = auth.Throttle(limit=3, window=60, lockout=30, clock=lambda: self.now[0])
        for _ in range(3):
            self.assertEqual(t.blocked("ip"), 0)
            t.failed("ip")
        self.assertGreater(t.blocked("ip"), 0)
        self.now[0] += 31
        self.assertEqual(t.blocked("ip"), 0)


if __name__ == "__main__":
    unittest.main()

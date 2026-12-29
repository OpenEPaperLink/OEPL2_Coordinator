#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Manage web UI users and API keys from the command line (recovery, scripting). Works while the server runs.

  users.py [--data DIR] list
  users.py [--data DIR] add NAME            (asks for the password; or --password-stdin)
  users.py [--data DIR] passwd NAME         (sets a new password and ends NAME's sessions)
  users.py [--data DIR] del NAME
  users.py [--data DIR] addkey NAME [--label TEXT]   (prints the new API key once)
  users.py [--data DIR] keys
  users.py [--data DIR] revoke KEYID
"""
import argparse
import getpass
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from auth import Auth  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def ask_password(stdin):
    if stdin:
        return sys.stdin.readline().rstrip("\n")
    a = getpass.getpass("password: ")
    if getpass.getpass("again: ") != a:
        sys.exit("the passwords differ")
    return a


def when(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "-"


def main():
    ap = argparse.ArgumentParser(description="OEPL2 web users and API keys")
    ap.add_argument("--data", default=DATA)
    ap.add_argument("--password-stdin", action="store_true", help="read the password from stdin (one line)")
    ap.add_argument("--label", default="")
    ap.add_argument("cmd", choices=["list", "add", "passwd", "del", "addkey", "keys", "revoke"])
    ap.add_argument("name", nargs="?")
    a = ap.parse_args()
    os.makedirs(a.data, mode=0o700, exist_ok=True)
    auth = Auth(a.data)
    try:
        if a.cmd == "list":
            for u in auth.users():
                print("%-20s created %s  last login %s  %d session(s), %d key(s)" % (
                    u["name"], when(u["created"]), when(u["last_login"]), u["sessions"], u["keys"]))
        elif a.cmd == "keys":
            for k in auth.keys():
                print("%s  %-12s %-16s %s...  created %s  last used %s" % (
                    k["id"], k["user"], k["label"] or "-", k["prefix"], when(k["created"]), when(k["last_used"])))
        elif not a.name:
            sys.exit("%s needs a name" % a.cmd)
        elif a.cmd == "add":
            auth.add_user(a.name, ask_password(a.password_stdin), by="cli")
            print("user %s added" % a.name)
        elif a.cmd == "passwd":
            auth.set_password(a.name, ask_password(a.password_stdin))
            print("password for %s changed; their sessions were ended" % a.name)
        elif a.cmd == "del":
            auth.remove_user(a.name)
            print("user %s removed (with their sessions and API keys)" % a.name)
        elif a.cmd == "addkey":
            key, info = auth.create_key(a.name, a.label)
            print("API key %s for %s (shown only now):\n%s" % (info["id"], a.name, key))
        elif a.cmd == "revoke":
            auth.revoke_key(a.name)
            print("key %s revoked" % a.name)
    except (ValueError, KeyError) as e:
        sys.exit("error: %s" % (e.args[0] if e.args else e))


if __name__ == "__main__":
    main()

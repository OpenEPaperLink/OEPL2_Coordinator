#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Set up an OEPL2 access point (ESP32-C6/H2) over USB from the command line: fresh link key, registration in
data/aps.json. The web UI's "Add access point" does the same (and also picks a free channel).

  apsetup.py [--port /dev/serial/by-id/...] [--name living-room]
  apsetup.py --info [--port ...]
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aplink  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def main():
    ap = argparse.ArgumentParser()
    ports = aplink.usb_ports()
    ap.add_argument("--port", default=ports[0] if ports else None)
    ap.add_argument("--name", default="")
    ap.add_argument("--info", action="store_true")
    a = ap.parse_args()
    if not a.port:
        sys.exit("no ESP32 USB serial/JTAG port found")
    if a.info:
        i = aplink.usb_config_get(a.port)
        i["mac"] = i["mac"][::-1].hex()
        print(i)
        return
    psk = os.urandom(16)
    r = aplink.usb_config_set(a.port, psk=psk, name=a.name)
    mac = r["mac"][::-1].hex()
    os.makedirs(DATA, mode=0o700, exist_ok=True)
    path = os.path.join(DATA, "aps.json")
    aps = json.load(open(path)) if os.path.exists(path) else {}
    aps[mac] = {"name": a.name, "target": "serial:" + a.port, "psk": psk.hex()}
    with open(os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(aps, f, indent=1)
    os.replace(path + ".tmp", path)
    print("AP %s registered in %s (the coordinator picks its channel)" % (mac, path))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""OEPL2 coordinator: web UI + API on top of the coordinator engine.

  python web.py [--port 8470] [--host 0.0.0.0] [--channel 20] [--data DIR]
  APs come from DIR/aps.json (see apsetup.py). Users and API keys live in DIR/users.json (see users.py); with no
  users yet, the login page offers to create the first one.
"""
import argparse
import logging
import os
import sys

from aiohttp import web

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proto  # noqa: E402
import debugbundle  # noqa: E402
from auth import Auth  # noqa: E402
from coordinator import Coordinator  # noqa: E402
from webapp import make_app  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    # every option can also come from the environment (OEPL2_HOST, ...), e.g. in a container
    env = os.environ.get
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=env("OEPL2_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(env("OEPL2_PORT", "8470")))
    ap.add_argument("--channel", type=int, choices=proto.CHANNELS,
                    default=int(env("OEPL2_CHANNEL")) if env("OEPL2_CHANNEL") else None)
    ap.add_argument("--data", default=env("OEPL2_DATA", os.path.join(os.path.dirname(HERE), "data")))
    ap.add_argument("--public-url", default=env("OEPL2_PUBLIC_URL", ""),
                    help="how other devices reach this coordinator, e.g. http://192.168.1.10:8470: needed behind NAT or "
                         "a port mapping (Docker); an OEPL1 AP downloads its OEPL2 firmware from it. Default: the "
                         "address the AP is reached from, and --port")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    debugbundle.install()  # recent log lines for debug bundles, wherever stdout goes
    coord = Coordinator(a.data, a.channel)
    coord.migrator.web_port = a.port  # an OEPL1 AP downloads its OEPL2 firmware from this port
    coord.migrator.public_url = a.public_url.rstrip("/")  # ... or from this address
    coord.side.start()
    coord.migrator.start_discovery()  # OEPL1 APs on the network, for the Access points page
    auth = Auth(a.data)
    if auth.needs_setup():
        logging.info("no users yet: open the web UI to create the first account (or: users.py add NAME)")
    # short shutdown: open event streams (browsers) would otherwise hold a stop up for aiohttp's 60 s default
    web.run_app(make_app(coord, auth), host=a.host, port=a.port, print=lambda s: logging.info(s), shutdown_timeout=3)


if __name__ == "__main__":
    main()

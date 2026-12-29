# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Test helpers: a fake AP link (records what the coordinator sends) and event/check-in builders."""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import aplink  # noqa: E402
import proto  # noqa: E402


class FakeLink:
    def __init__(self, mac_hex="02aa00fffe000001", up=True, fw=0x0302, max_tags=None):
        self.mac = proto.mac_bytes(mac_hex)
        self.up = up
        self.target = "socket://127.0.0.1:1"
        self.sent = []
        self.rtt_ms, self.last_error, self.chip, self.fw = 1, None, "ESP32-C6", fw
        self.max_tags, self.chunks, self.free_heap, self.on_trial = max_tags, None, None, False
        self.ready_count = 1
        self.tx_applied, self.txpower = None, 10

    def reconnect(self, delay=0.0):
        self.sent.append(("reconnect", b""))

    def send(self, t, payload=b""):
        self.sent.append((t, bytes(payload)))
        return True

    def stop(self):
        self.up = False

    def of(self, t):
        return [p for (k, p) in self.sent if k == t]


from fakeap import checkin_body, ev_block, ev_checkin, ev_join, ev_oepl1, tlv  # noqa: E402,F401


def tempdata(tags=None):
    d = tempfile.mkdtemp(prefix="oepl2test-")
    import json
    with open(os.path.join(d, "aps.json"), "w") as f:
        json.dump({}, f)
    if tags is not None:
        with open(os.path.join(d, "state.json"), "w") as f:
            json.dump({"tags": tags, "net_id": "00112233445566ff", "next_image_id": 1}, f)
    return d


def paired_tag(mac="0000021c0a0b0c11", **kw):
    t = {"mac": mac, "alias": "test", "state": "paired", "key": os.urandom(16).hex(), "first_seen": 1.0,
         "interval": 30, "image_id": 0, "cmd_seq": 0, "hw": 1, "last_ctr": 100, "ap": "02aa00fffe000001",
         "info": {"width": 296, "height": 128, "rotation": 1, "colors": [[255, 255, 255], [0, 0, 0], [255, 0, 0]],
                  "formats": ["raw2bpp", "g5"], "build": "M2_ZBS_29_SSDVAR_BWR"}}
    t.update(kw)
    return t


def cleanup(d):
    shutil.rmtree(d, ignore_errors=True)


def read(path):
    with open(path) as f:
        return f.read()

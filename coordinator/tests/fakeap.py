#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""A fake OEPL2 access point on TCP, speaking the real coordinator link (HELLO, PSK-derived keys, sealed
records), for tests and UI work without hardware. It records everything the coordinator sends and can
simulate tags: periodic check-ins with TLVs 02/04/05/06, image transfers (EV_BLOCK, then the new image id),
command acknowledgements, reboots, MAC changes, a tag asking to join, and OEPL1 tags heard.

  fakeap.py --port 4790 --psk <32 hex> [--mac 1122334455667788] [--tags MAC,MAC] [--join MAC] [--oepl1 MAC]
            [--every 10] [--channel 25]

Use it with a coordinator on a COPY of the data dir: add the AP as socket://127.0.0.1:4790 with the same key.
"""
import argparse
import os
import socket
import struct
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from cryptography.hazmat.primitives.ciphers.aead import AESCCM  # noqa: E402

import aplink  # noqa: E402
import proto  # noqa: E402


class FakeAP:
    def __init__(self, port, psk, mac=bytes.fromhex("1122334455667788"), fw=0x0302, chip=6):
        self.port, self.psk, self.mac, self.fw, self.chip = port, psk, mac, fw, chip  # mac: OTA order
        self.received = []          # (type, payload) of every record from the coordinator
        self.lock = threading.Lock()
        self.conn = None
        self.ready = threading.Event()
        self.rf = True
        self.sessions = 0
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(4)
        self.handlers = []          # callables(type, payload) for every received record
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        d = aplink.Deslip()
        c.settimeout(0.5)
        k_c2a = k_a2c = None
        rx = -1
        while True:
            try:
                data = c.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            for f in d.feed(data):
                if f[0] == aplink.L_HELLO and len(f) >= 18:
                    nc, ns = f[2:18], os.urandom(16)
                    k_c2a = aplink.cbc_mac(self.psk, b"OEPL2-LINK-C2A\0\0" + nc + ns)
                    k_a2c = aplink.cbc_mac(self.psk, b"OEPL2-LINK-A2C\0\0" + nc + ns)
                    c.sendall(aplink.slip(aplink.L_HELLO_AP, bytes([2]) + self.mac + ns + struct.pack("<H", self.fw)))
                    rx = -1
                    self._tx = 0
                elif f[0] == aplink.L_SEALED and k_c2a:
                    hdr = f[1:5]
                    ctr = struct.unpack("<I", hdr)[0]
                    if ctr <= rx:
                        continue
                    try:
                        m = AESCCM(k_c2a, tag_length=8).decrypt(b"\x01" + hdr + bytes(8), f[5:], bytes([aplink.L_SEALED]) + hdr)
                    except Exception:  # noqa: BLE001 - wrong PSK: drop the connection like the AP does
                        c.close()
                        return
                    rx = ctr
                    self._k_a2c = k_a2c
                    self.conn = c
                    self._on_record(m[0], m[1:])
        if self.conn is c:
            self.conn = None
            self.ready.clear()

    def _send(self, msg):
        c = self.conn
        if not c:
            return False
        with self.lock:
            hdr = struct.pack("<I", self._tx)
            self._tx += 1
            ct = AESCCM(self._k_a2c, tag_length=8).encrypt(b"\x02" + hdr + bytes(8), msg, bytes([aplink.L_SEALED]) + hdr)
            try:
                c.sendall(aplink.slip(aplink.L_SEALED, hdr + ct))
            except OSError:
                return False
        return True

    def _on_record(self, t, p):
        self.received.append((t, p))
        if t == aplink.M_SESSION:
            self.sessions += 1
            ch = p[10] if len(p) > 10 else 20
            self._send(bytes([aplink.E_AP_READY]) + self.mac + struct.pack("<H", self.fw) + bytes([0, 0, self.chip, ch, 0]))
            self.ready.set()
        elif t == aplink.M_PING:
            self._send(bytes([aplink.E_PONG]) + p[:4])
        elif t == aplink.M_RF_ENABLE and p:
            self.rf = p[0] == 1
        for h in self.handlers:
            h(t, p)

    def event(self, et, payload):
        return self._send(bytes([et]) + payload)

    def of(self, t):
        return [p for (k, p) in self.received if k == t]

    def close(self):
        try:
            self.srv.close()
        except OSError:
            pass
        if self.conn:
            self.conn.close()


# ---- payload builders (also used by the tests)
def checkin_body(batt=2900, temp=21, rssi=-50, lqi=60, image_id=0, flags=0, fw=0x0010, ack=0, wake=8, ap_prev=-48, tlvs=b""):
    """A CHECKIN body that carries everything (as right after boot): flags + battery, signal, image id, firmware and
    ack TLVs, then tlvs. wake and ap_prev are not in the format any more (kept for the callers)."""
    return (bytes([flags]) + tlv(0x10, struct.pack("<Hb", batt, temp)) + tlv(0x11, struct.pack("bB", rssi, lqi)) +
            tlv(0x12, struct.pack("<I", image_id)) + tlv(0x13, struct.pack("<H", fw)) + tlv(0x14, struct.pack("<H", ack)) +
            tlvs)


def tlv(t, v):
    return bytes([t, len(v)]) + v


def ev_checkin(mac, ctr, body, rssi=-47, lqi=10, sent_seq=0):
    return proto.mac_bytes(mac) + struct.pack("<IbBH", ctr, rssi, lqi, sent_seq) + body


def ev_join(mac, hw=1, fw=0x0010, rejects=0, rssi=-50, w=296, h=128):
    return proto.mac_bytes(mac) + struct.pack("bB", rssi, 10) + struct.pack("<BBHHHBBB", 2, hw, fw, w, h, 3, 0, rejects)


def ev_block(mac, image_id, block, sent=13):
    return proto.mac_bytes(mac) + struct.pack("<IHBBB", image_id, block, sent, 0, 0)


def ev_oepl1(mac, rssi=-60, ch=11, batt=2950, hw=0x01, ver=0x0027):
    body = bytes([0, 50, 0xC4, 22]) + struct.pack("<HBBBH", batt, hw, 0, 0, ver) + bytes([ch, 0])
    return proto.mac_bytes(mac) + bytes([0xE5]) + struct.pack("b", rssi) + bytes([40, ch]) + body


class Simulator:
    """Simulated tags behind a FakeAP: they check in every `every` seconds and act on the commands they get."""

    def __init__(self, ap, tags, every=10, caps=0x01 | 0x04 | 0x20, join=None, oepl1=None):
        self.ap, self.every = ap, every
        self.tags = {m: {"image_id": 0, "ctr": 0x60000000 + i * 0x100000, "caps": caps if i % 3 != 2 else None,
                         "cmd": None, "acked": 0, "next": time.time() + 2 + i, "boot": True, "interval": 30}
                     for i, m in enumerate(tags)}
        self.join, self.oepl1 = join, oepl1
        self.joined = False
        ap.handlers.append(self._record)
        threading.Thread(target=self._run, daemon=True).start()

    def _record(self, t, p):
        if t == aplink.M_CMD_SET and len(p) >= 14:
            mac = proto.mac_str(p[:8])
            seq, iv, flags, n = struct.unpack("<HHBB", p[8:14])
            tg = self.tags.get(mac)
            if tg is not None:
                tg["cmd"] = (seq, p[14:14 + n]) if n else None
                tg["interval"] = iv
        elif t == aplink.M_JOIN_SET and len(p) >= 9 and self.join and proto.mac_str(p[:8]) == self.join and p[8] == 1:
            threading.Timer(2.0, self._pair_done).start()

    def _pair_done(self):
        m = self.join
        self.tags[m] = {"image_id": 0, "ctr": 1, "caps": 0x02, "cmd": None, "acked": 0, "next": time.time() + 1,
                        "boot": True, "interval": 30}
        self.joined = True

    def _checkin(self, mac, tg, extra_flags=0, render_done=None, wake_reason=0, reset_reason=0xFF, sent=0):
        tg["ctr"] += 1
        tl = tlv(2, struct.pack("<H", tg["interval"]))
        if tg["caps"] is not None:
            tl += tlv(4, bytes([tg["caps"]])) + tlv(5, bytes([wake_reason, reset_reason]))
        if render_done is not None:
            tl += tlv(6, struct.pack("<I", render_done))
        flags = extra_flags | (proto.CI_BOOT if tg["boot"] else 0)
        tg["boot"] = False
        body = checkin_body(batt=2950 if tg["caps"] != 0x02 else 0, image_id=tg["image_id"], flags=flags,
                            ack=tg["acked"], tlvs=tl)
        self.ap.event(aplink.E_CHECKIN, ev_checkin(mac, tg["ctr"], body, sent_seq=sent))

    def _transfer(self, mac, tg, seq, iid, size):
        blocks = (size + 1023) // 1024
        for b in range(blocks):
            time.sleep(0.3)
            self.ap.event(aplink.E_BLOCK, ev_block(mac, iid, b))
        time.sleep(3)  # "refreshing"
        tg["image_id"], tg["acked"] = iid, seq
        self._checkin(mac, tg, render_done=iid)

    def _run(self):
        last_join = last_l1 = 0
        while True:
            time.sleep(0.5)
            if not self.ap.ready.is_set() or not self.ap.rf:
                continue
            now = time.time()
            if self.join and not self.joined and now - last_join > 5:
                last_join = now
                self.ap.event(aplink.E_JOIN, ev_join(self.join))
            if self.oepl1 and now - last_l1 > 15:
                last_l1 = now
                self.ap.event(aplink.E_OEPL1, ev_oepl1(self.oepl1))
            for mac, tg in list(self.tags.items()):
                if now < tg["next"]:
                    continue
                tg["next"] = now + self.every
                cmd = tg["cmd"]
                if not cmd or cmd[0] == tg["acked"]:
                    self._checkin(mac, tg)
                    continue
                seq, c = cmd
                self._checkin(mac, tg, sent=seq)  # this check-in's reply carries the command
                code = c[0]
                if code == proto.CMD_IMAGE:
                    iid, size = struct.unpack("<II", c[1:9])
                    tg["next"] = now + 1e9
                    threading.Thread(target=self._transfer_then, args=(mac, tg, seq, iid, size), daemon=True).start()
                elif code == proto.CMD_REBOOT:
                    tg["boot"], tg["cmd"] = True, None
                    tg["next"] = now + 3
                elif code == proto.CMD_SET_MAC:
                    new = proto.mac_str(c[1:9])
                    tg["boot"], tg["cmd"] = True, None
                    tg["next"] = now + 3
                    self.tags[new] = self.tags.pop(mac)
                elif code == proto.CMD_UNPAIR:
                    self.tags.pop(mac)
                elif code == proto.CMD_RF_WAKE and tg["caps"] is not None:
                    tg["caps"] = (tg["caps"] | 0x08) if c[1] else (tg["caps"] & ~0x08)
                    tg["acked"] = seq
                    tg["next"] = now + 5
                else:
                    tg["acked"] = seq
                    tg["next"] = now + 5

    def _transfer_then(self, mac, tg, seq, iid, size):
        self._transfer(mac, tg, seq, iid, size)
        tg["next"] = time.time() + 5


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4790)
    ap.add_argument("--psk", required=True)
    ap.add_argument("--mac", default="8877665544332211", help="display order (MSB first)")
    ap.add_argument("--tags", default="")
    ap.add_argument("--join")
    ap.add_argument("--oepl1")
    ap.add_argument("--every", type=float, default=10)
    a = ap.parse_args()
    f = FakeAP(a.port, bytes.fromhex(a.psk), proto.mac_bytes(a.mac))
    Simulator(f, [m for m in a.tags.split(",") if m], a.every, join=a.join, oepl1=a.oepl1)
    print("fake AP %s on 127.0.0.1:%d" % (a.mac, a.port), flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        f.close()


if __name__ == "__main__":
    main()

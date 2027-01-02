# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Coordinator <-> AP link (OEPL2_Protocol spec/12-ap-link.md): SLIP frames over TCP or USB serial,
PSK-authenticated AES-CCM records, reconnects, keepalive. Also USB provisioning and UDP discovery."""
import logging
import os
import queue
import re
import socket
import struct
import threading
import time

import serial
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import hashlib

log = logging.getLogger("aplink")

TCP_PORT, UDP_PORT = 4732, 4733
L_HELLO, L_CONFIG_SET, L_CONFIG_GET, L_SEALED = 0x01, 0x02, 0x03, 0x10
L_HELLO_AP, L_CONFIG_OK, L_CONFIG_INFO, L_ERROR = 0x81, 0x82, 0x83, 0x8F
L_CLAIM, L_CLAIM_OK = 0x04, 0x84  # claiming: the link PSK by X25519 over any link (OEPL2_Protocol spec/12)
CLAIM_STATUS = {1: "the AP already has a link key",
                2: "the claim window is over: switch the AP off and on, then try again within 10 minutes",
                3: "the AP could not derive a key"}
M_SESSION, M_TAG_SET, M_TAG_DEL, M_CMD_SET, M_IMG_PUT, M_IMG_DEL, M_JOIN_SET, M_PING, M_COEX, M_PACE, M_RF_ENABLE, \
    M_JOIN_OPEN, M_IMG_INFO, M_OTA_BEGIN, M_OTA_DATA, M_OTA_END, M_STATS = range(0x20, 0x31)
E_AP_READY, E_JOIN, E_CHECKIN, E_BLOCK, E_HEARD, E_IMG_MISSING, E_NEED_SESSION, E_PONG, E_LOG, E_AUTHFAIL, \
    E_DISCOVER, E_ASSOC, E_OEPL1, E_OTA, E_BLOCK_NEED, E_TAG_EVICTED, E_STATS = range(0xA0, 0xB1)
M_TX_POWER = 0x34                     # AP fw 0308: TX power at runtime
E_TXPOWER = 0xB3                      # AP fw 0308: TX power applied
AP_FW_ON_DEMAND = 0x0303  # AP fw from which images are fetched chunk by chunk (M_IMG_INFO, E_BLOCK_NEED)
AP_FW_TXPOWER = 0x0308    # AP fw with M_TX_POWER
AP_FW_SCAN = 0x030D       # AP fw with M_SCAN / E_SCAN (channel measurement)
M_SCAN, E_SCAN = 0x35, 0xB4
M_RELEASE, E_RELEASED = 0x36, 0xB5  # AP fw 0312: erase the link key and restart claimable (spec/12 "Release")
RELEASE_BODY = b"OEPL2-RELEASE"
AP_FW_RELEASE = 0x0312
RELEASE_STATUS = {1: "the AP refused the release", 2: "the AP could not store it (it keeps its key)"}
TX_POWER_DEFAULT, TX_POWER_MIN, TX_POWER_MAX = 10, -24, 20  # dBm; the ESP32-C6/H2 802.15.4 radio's range
STATS_FIELDS = ("block_reqs", "served", "deferred", "waits", "pend_served", "need_sent", "chunk_in", "chunk_evict",
                "tag_evict", "key_ask")
CHIPS = {6: "ESP32-C6", 2: "ESP32-H2", 21: "EFR32MG21", 24: "EFR32MG24"}
EVENT_NAMES = {E_AP_READY: "AP_READY", E_JOIN: "JOIN", E_CHECKIN: "CHECKIN", E_BLOCK: "BLOCK", E_HEARD: "HEARD",
               E_IMG_MISSING: "IMG_MISSING", E_NEED_SESSION: "NEED_SESSION", E_PONG: "PONG", E_LOG: "LOG",
               E_AUTHFAIL: "AUTHFAIL", E_DISCOVER: "DISCOVER", E_OEPL1: "OEPL1", E_OTA: "OTA", E_BLOCK_NEED: "BLOCK_NEED",
               E_TAG_EVICTED: "TAG_EVICTED", E_STATS: "STATS", E_TXPOWER: "TXPOWER", E_SCAN: "SCAN"}


def parse_stats(p):
    """E_STATS payload -> dict (counters since the previous M_STATS)."""
    if len(p) < 50:
        return {}
    d = dict(zip(STATS_FIELDS, struct.unpack("<10I", p[:40])))
    d["tags"], d["max_tags"], d["chunks_used"] = struct.unpack("<HHH", p[40:46])
    d["free_heap"] = struct.unpack("<I", p[46:50])[0]
    if len(p) >= 54:  # AP fw >= 030A: link frames it had to drop (bad CRC, overflow): lost chunks show up here
        d["link_bad"] = struct.unpack("<I", p[50:54])[0]
    return d


def crc16(data):
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def slip(cmd, payload):
    raw = bytes([cmd]) + payload
    raw += struct.pack("<H", crc16(raw))
    return b"\xc0" + raw.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc") + b"\xc0"


class Deslip:
    def __init__(self):
        self.buf, self.esc = bytearray(), False

    def feed(self, data):
        out = []
        for b in data:
            if b == 0xC0:
                if len(self.buf) >= 3 and crc16(self.buf[:-2]) == struct.unpack("<H", self.buf[-2:])[0]:
                    out.append(bytes(self.buf[:-2]))
                self.buf, self.esc = bytearray(), False
            elif self.esc:
                self.buf.append(0xC0 if b == 0xDC else 0xDB if b == 0xDD else b)
                self.esc = False
            elif b == 0xDB:
                self.esc = True
            elif len(self.buf) < 4096:
                self.buf.append(b)
        return out


def cbc_mac(key, msg):
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    x = bytes(16)
    msg = msg + bytes(-len(msg) % 16)
    for o in range(0, len(msg), 16):
        x = e.update(bytes(a ^ b for a, b in zip(x, msg[o:o + 16])))
    return x


# ---- transports ---------------------------------------------------------------------------------------------------
class TcpStream:
    def __init__(self, host, port=TCP_PORT):
        self.s = socket.create_connection((host, port), timeout=5)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.s.settimeout(0.5)

    def read(self):
        try:
            d = self.s.recv(4096)
        except socket.timeout:
            return b""
        if not d:
            raise ConnectionError("AP closed the connection")
        return d

    def write(self, b):
        self.s.sendall(b)

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


class SerialStream:
    def __init__(self, path):
        self.s = serial.Serial(resolve_port(path), 115200, timeout=0.5)

    def read(self):
        d = self.s.read(1)
        if d and self.s.in_waiting:
            d += self.s.read(self.s.in_waiting)
        return d

    def write(self, b):
        self.s.write(b)

    def close(self):
        self.s.close()


def parse_target(target):
    """Normalise an AP target: 'serial:/dev/..', a bare '/dev/..' path, 'tcp://host[:port]' or 'socket://host[:port]'.
    Returns (kind, value): ('serial', path) or ('tcp', (host, port)). Raises ValueError otherwise."""
    t = (target or "").strip()
    for pre in ("tcp://", "socket://"):
        if t.startswith(pre):
            rest = t[len(pre):].rstrip("/")
            host, port = (rest.rsplit(":", 1) if ":" in rest else (rest, ""))
            host = host.strip("[]")
            if not host:
                raise ValueError("no host in %r" % target)
            try:
                p = int(port) if port else TCP_PORT
            except ValueError:
                raise ValueError("bad port in %r" % target) from None
            if not 0 < p < 65536:
                raise ValueError("bad port in %r" % target)
            return "tcp", (host, p)
    if t.startswith("serial:"):
        t = t[7:]
    if "\0" not in t and ((t.startswith("/dev/") and len(t) > 5) or re.fullmatch(r"usb:[0-9A-Za-z:_.-]{1,64}", t)
                           or re.fullmatch(r"COM[0-9]{1,3}", t, re.I)):
        return "serial", t
    raise ValueError("target must be a serial device (/dev/..., usb:<serial number>, COMn), socket://host:port or "
                     "tcp://host:port")


def normalize_target(target):
    kind, v = parse_target(target)
    return "serial:" + v if kind == "serial" else "socket://%s:%d" % v


def describe_target(target):
    """Human form for the UI: the device path, or socket://host:port."""
    try:
        kind, v = parse_target(target)
    except ValueError:  # (a dict either way: the callers read "path")
        return {"kind": "unknown", "path": target}
    return {"kind": kind, "path": v if kind == "serial" else "socket://%s:%d" % v}


def open_stream(target):
    kind, v = parse_target(target)
    if kind == "tcp":
        return TcpStream(*v)
    return SerialStream(v)


def probe_hello(target, timeout=4):
    """Open a target and send HELLO: the plain HELLO_AP tells the AP's MAC (OTA order) and fw, no key needed."""
    s = open_stream(target)
    d = Deslip()
    try:
        s.write(slip(L_HELLO, bytes([2]) + os.urandom(16)))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for f in d.feed(s.read()):
                if f[0] == L_ERROR:
                    raise ConnectionError("AP: %s" % f[1:].decode(errors="replace"))
                if f[0] == L_HELLO_AP and len(f) >= 28:
                    return {"mac": f[2:10], "fw": struct.unpack("<H", f[26:28])[0]}
    finally:
        s.close()
    raise TimeoutError("no answer from %s (not an OEPL2 AP?)" % target)


def _request(target, cmd, payload, rsp, timeout=3):
    """A plain request/answer on any link (before a session): one frame out, the first `rsp` frame back."""
    s = open_stream(target)
    d = Deslip()
    try:
        s.write(slip(cmd, payload))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for f in d.feed(s.read()):
                if f[0] == rsp:
                    return f[1:]
                if f[0] == L_ERROR:
                    raise ConnectionError("AP: %s" % f[1:].decode(errors="replace"))
    finally:
        s.close()
    raise TimeoutError("no answer from %s" % target)


def parse_config_info(r):
    fw = struct.unpack("<H", r[14:16])[0] if len(r) >= 16 else None
    chip = CHIPS.get(r[16], "?") if len(r) >= 17 else None
    return {"mac": r[:8], "has_psk": bool(r[8]), "claimable": len(r) > 9 and r[9] == 1 and not r[8], "fw": fw,
            "chip": chip}


def config_get(target, timeout=3):
    """CONFIG_GET on any link: MAC, whether the AP has a link key, whether it can be claimed now."""
    return parse_config_info(_request(target, L_CONFIG_GET, b"", L_CONFIG_INFO, timeout))


def claim_psk(shared, ap_mac, coord_pub, ap_pub):
    """PSK = SHA-256("OEPL2-CLAIM" | shared | apMac | coordPub | apPub)[0..15] (ap_mac as the AP sends it)."""
    return hashlib.sha256(b"OEPL2-CLAIM" + shared + ap_mac + coord_pub + ap_pub).digest()[:16]


def claim(target, name=None, timeout=5):
    """Claim an AP without a link key: X25519 with a fresh key pair. Returns {"mac", "psk"}; the AP keeps the PSK
    pending until a session opened with it succeeds (so: connect with it next)."""
    priv = X25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    tlv = b""
    if name:
        v = name.encode()[:32]
        tlv += bytes([4, len(v)]) + v
    r = _request(target, L_CLAIM, pub + tlv, L_CLAIM_OK, timeout)
    if len(r) < 9:
        raise ConnectionError("short CLAIM_OK")
    mac, status = r[:8], r[8]
    if status != 0:
        raise ValueError(CLAIM_STATUS.get(status, "claim refused (status %d)" % status))
    if len(r) < 41:
        raise ConnectionError("CLAIM_OK without the AP's public key")
    ap_pub = r[9:41]
    shared = priv.exchange(X25519PublicKey.from_public_bytes(ap_pub))  # raises for an all-zero result
    return {"mac": mac, "psk": claim_psk(shared, mac, pub, ap_pub)}


# ---- the link -----------------------------------------------------------------------------------------------------
REBOOT_FAST_S = 180  # after "AP rebooting": no backoff for this long (an AP's new firmware must see a session in 120 s)

class APLink(threading.Thread):
    """One AP. on_ready(link) after SESSION/AP_READY, on_event(link, type, payload), on_down(link)."""

    def __init__(self, target, psk, net_id, session_alloc, on_ready, on_event, on_down, channel=20, txpower=10):
        super().__init__(daemon=True)
        self.target, self.psk, self.net_id = target, psk, net_id
        self.session_alloc, self.on_ready, self.on_event, self.on_down = session_alloc, on_ready, on_event, on_down
        self.channel, self.txpower = channel, txpower
        self.mac = None
        self.fw = None
        self.up = False
        self.rtt_ms = None
        self.stream = None
        self._lock = threading.Lock()
        self._stop = False
        self._drop = False
        self.paused = False    # by hand: no connection at all (another client needs the AP's port, e.g. its bootloader)
        self.last_error = None
        self.chip = None
        self.max_tags = None   # AP fw 0303+: tag table size, chunk cache, free memory, firmware on trial
        self.chunks = None
        self.free_heap = None
        self.on_trial = False
        self.tx_applied = None  # AP fw 0308: dBm the radio applied (E_TXPOWER)
        self.marker = None     # "OEPL2-AP/<chip>/<link>/<version>" of the running firmware
        self.ota_q = queue.Queue()  # E_OTA answers while an update runs
        self.ota_busy = False
        self.ready_count = 0   # AP_READYs seen: tells a reboot (new session) apart from the old one

    def stop(self):
        self._stop = True
        if self.stream:
            self.stream.close()

    def reconnect(self, delay=0.0):
        """Drop the connection now (after delay); the run loop opens it again."""
        def go():
            time.sleep(delay)
            self._drop = True
        threading.Thread(target=go, daemon=True).start()

    def _seal(self, msg):
        ctr = self.tx_ctr
        self.tx_ctr += 1
        hdr = struct.pack("<I", ctr)
        ct = AESCCM(self.k_c2a, tag_length=8).encrypt(b"\x01" + hdr + bytes(8), msg, bytes([L_SEALED]) + hdr)
        return slip(L_SEALED, hdr + ct)

    def send(self, msg_type, payload=b""):
        with self._lock:
            if not self.up and msg_type != M_SESSION:
                return False
            try:
                self.stream.write(self._seal(bytes([msg_type]) + payload))
                return True
            except OSError as e:
                self.last_error = str(e)
                return False

    def _handshake(self, deslip):
        nc = os.urandom(16)
        self.stream.write(slip(L_HELLO, bytes([2]) + nc))
        end = time.monotonic() + 5
        while time.monotonic() < end:
            for f in deslip.feed(self.stream.read()):
                if f[0] == L_ERROR:
                    raise ConnectionError("AP: %s" % f[1:].decode(errors="replace"))
                if f[0] == L_HELLO_AP and len(f) >= 28:
                    self.mac, ns, self.fw = f[2:10], f[10:26], struct.unpack("<H", f[26:28])[0]
                    self.k_c2a = cbc_mac(self.psk, b"OEPL2-LINK-C2A\0\0" + nc + ns)
                    self.k_a2c = cbc_mac(self.psk, b"OEPL2-LINK-A2C\0\0" + nc + ns)
                    self.tx_ctr, self.rx_ctr = 0, -1
                    return
        raise TimeoutError("no HELLO_AP")

    def _open(self, f):
        hdr = f[1:5]
        ctr = struct.unpack("<I", hdr)[0]
        if ctr <= self.rx_ctr:
            return None
        try:
            m = AESCCM(self.k_a2c, tag_length=8).decrypt(b"\x02" + hdr + bytes(8), f[5:], bytes([L_SEALED]) + hdr)
        except InvalidTag:
            return None
        self.rx_ctr = ctr
        return m

    def new_session(self):
        s = self.session_alloc(self.mac)
        self.send(M_SESSION, struct.pack("<H", s) + self.net_id + struct.pack("<BHb", self.channel, 0x4F32, self.txpower))
        return s

    def _ota_wait(self, timeout):
        try:
            r = self.ota_q.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("the AP did not answer") from None
        st, off = r[0], struct.unpack("<I", r[1:5])[0]
        text = r[5:].decode(errors="replace")
        if st >= 2:
            raise RuntimeError(text or "AP refused the update (status %d)" % st)
        return st, off, text

    def upload_firmware(self, blob, progress=None, reboot=True, chunk=1024):
        """AP firmware update over this link (AP fw 0303+, apota.c). Blocks; progress(sent, total). Returns the AP's
        final message. The AP checks chip and link type itself and boots the new image on trial."""
        if not self.up:
            raise ConnectionError("the AP is not connected")
        if self.ota_busy:
            raise RuntimeError("an update of this AP is already running")
        self.ota_busy = True
        try:
            while not self.ota_q.empty():
                self.ota_q.get_nowait()
            self.send(M_OTA_BEGIN, struct.pack("<I", len(blob)))
            self._ota_wait(15)
            off, resent = 0, 0
            while off < len(blob):
                self.send(M_OTA_DATA, struct.pack("<I", off) + blob[off:off + chunk])
                try:
                    st, got, _ = self._ota_wait(10)
                except TimeoutError:
                    resent += 1
                    if resent > 5:
                        raise
                    continue
                if got != off + len(blob[off:off + chunk]):
                    resent += 1  # the AP tells us where it is: carry on from there
                    if resent > 20:
                        raise RuntimeError("the transfer keeps losing its place (at %d)" % got)
                off = got
                if progress:
                    progress(off, len(blob))
            self.send(M_OTA_END, b"\x01" if reboot else b"\x00")
            while True:
                st, _, text = self._ota_wait(60)  # the AP reads the image back and verifies it
                if st == 1:
                    if reboot:
                        self.reconnect(delay=1.5)  # USB stays open across the AP's reboot: don't wait for silence
                    return text
        finally:
            self.ota_busy = False

    def run(self):
        backoff = 1
        fast_until = 0.0  # after an AP reboot we asked for: retry every second (its new firmware is on trial for 120 s)
        while not self._stop:
            if self.paused:  # not even a connection attempt: those bytes would land in whatever has the port now
                self.last_error = "link paused"
                time.sleep(0.5)
                backoff = 1
                continue
            deslip = Deslip()
            try:
                self.stream = open_stream(self.target)
                self._handshake(deslip)
                session = self.new_session()
                ready_by = time.monotonic() + 5
                last_ping = time.monotonic()
                last_rx = time.monotonic()
                while not self._stop:
                    for f in deslip.feed(self.stream.read()):
                        if f[0] != L_SEALED:
                            continue
                        m = self._open(f)
                        if m is None:
                            continue
                        last_rx = time.monotonic()
                        if m[0] == E_AP_READY:
                            if len(m) >= 15:
                                self.chip = CHIPS.get(m[13], "?")
                            if len(m) >= 16:
                                self.on_trial = m[15] == 1
                            if len(m) >= 26:
                                self.max_tags, self.chunks, self.free_heap = struct.unpack("<HHI", m[16:24])
                            if len(m) > 26:
                                self.marker = m[26:].split(b"\0")[0].decode(errors="replace")
                            self.up = True
                            self.ready_count += 1
                            backoff = 1
                            log.info("AP %s up (session %d, fw %04x)", self.mac[::-1].hex(), session, self.fw)
                            self.on_ready(self)
                        elif m[0] == E_PONG:
                            self.rtt_ms = ((int(time.monotonic() * 1000) - struct.unpack("<I", m[1:5])[0]) & 0xFFFFFFFF)
                        elif m[0] == E_NEED_SESSION:
                            session = self.new_session()
                        elif m[0] == E_OTA:
                            self.ota_q.put(m[1:])
                        else:
                            self.on_event(self, m[0], m[1:])
                    now = time.monotonic()
                    if not self.up and now > ready_by:
                        raise ConnectionError("no AP_READY (wrong PSK?)")
                    if self.up and now - last_ping > 5:
                        last_ping = now
                        self.send(M_PING, struct.pack("<I", int(now * 1000) & 0xFFFFFFFF))
                    if now - last_rx > 20:
                        raise ConnectionError("AP silent for 20 s")
                    if self._drop:
                        self._drop = False
                        fast_until = time.monotonic() + REBOOT_FAST_S
                        raise ConnectionError("reconnecting (AP rebooting)")
                    if self.paused:
                        raise ConnectionError("link paused")
            except Exception as e:  # noqa: BLE001 - any failure: drop and reconnect
                self.last_error = str(e)
                if self.up:
                    log.warning("AP %s down: %s", self.target, e)
                else:
                    log.debug("AP %s: %s", self.target, e)
            was_up = self.up
            self.up = False
            if self.stream:
                self.stream.close()
            if was_up:
                self.on_down(self)
            if time.monotonic() < fast_until:
                backoff = 1  # no doubling while the AP comes back from a reboot
            until = time.monotonic() + backoff
            while time.monotonic() < until and not self.paused and not self._stop:
                time.sleep(0.25)
            backoff = min(backoff * 2, 30)


# ---- provisioning over USB (plain frames, accepted on USB only) --------------------------------------------------
def _usb_request(path, cmd, payload, rsp, timeout=3):
    s = SerialStream(path)
    d = Deslip()
    try:
        s.write(slip(cmd, payload))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for f in d.feed(s.read()):
                if f[0] == rsp:
                    return f[1:]
    finally:
        s.close()
    raise TimeoutError("AP did not answer on %s" % path)


def usb_config_set(path, psk=None, name=None):
    tlv = b""
    for t, v in ((4, name),):
        if v is not None:
            v = v.encode()
            tlv += bytes([t, len(v)]) + v
    if psk is not None:
        tlv += bytes([3, 16]) + psk
    r = _usb_request(path, L_CONFIG_SET, tlv, L_CONFIG_OK)
    return {"mac": r[:8], "ok": r[8] == 0}


def usb_config_get(path, timeout=3):
    return parse_config_info(_usb_request(path, L_CONFIG_GET, b"", L_CONFIG_INFO, timeout))


# ---- USB ports of ESP32 APs --------------------------------------------------------------------------------------
# An AP on USB is kept by a name that stays when it is plugged into another port: on Linux its /dev/serial/by-id path
# (the serial number is in it), elsewhere (Windows, macOS, a container without /dev/serial) `usb:<serial number>`.
# Both are looked up when the port is opened, so an aps.json written on a Linux host also works in a container that
# only has /dev/ttyACM* (given with --device).
BY_ID = "/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_"
ESP_USB = (0x303A, 0x1001)  # Espressif's USB serial/JTAG unit (ESP32-C6, -H2, -S3, ...)


def _esp_comports():
    """{serial number: device} of the ESP32 USB serial/JTAG units pyserial sees."""
    from serial.tools import list_ports
    return {p.serial_number: p.device for p in list_ports.comports()
            if (p.vid, p.pid) == ESP_USB and p.serial_number}


def usb_ports():
    """Serial ports that look like ESP32 USB serial/JTAG units (C6, H2, ...), by the name they are kept under."""
    import glob
    by_id = sorted(glob.glob(BY_ID + "*"))
    if by_id:
        return by_id
    try:
        return ["usb:" + sn for sn in sorted(_esp_comports())]
    except Exception:  # noqa: BLE001 - no way to list ports here
        return []


def usb_serial(port):
    """The USB serial number in a port's name (the chip's MAC), or None."""
    if port.startswith("usb:"):
        return port[4:]
    if port.startswith(BY_ID):
        return port[len(BY_ID):].replace("-if00", "")
    return None


def same_port(a, b):
    """Do two port names mean the same device (a by-id path and usb:<serial> of one AP do)?"""
    sa, sb = usb_serial(a), usb_serial(b)
    return a == b or (sa is not None and sa == sb)


def resolve_port(port):
    """The device to open for a port name: usb:<serial> or a by-id path that isn't there (a container) is looked up
    by its serial number; anything else as it is."""
    sn = usb_serial(port)
    if sn is None or (port.startswith("/dev/") and os.path.exists(port)):
        return port
    dev = _esp_comports().get(sn)
    if not dev:
        raise ConnectionError("no USB device with serial number %s" % sn)
    return dev

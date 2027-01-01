# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""OEPL2 frame formats and crypto (the OEPL2_Protocol repository, spec/). Pure functions, no I/O."""
import os
import re
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

import led
import refresh
import segments

PAN = 0x4F32
CHANNELS = (15, 20, 25, 26)
ALPHABET = "abcdefghijkmnpqrstuvwxyz"
CODE_LEN = 15
MIC_LEN = 8

JOIN_REQ, JOIN_WAIT, DISCOVER, PART_AUTH = 0x01, 0x02, 0x03, 0x05
AP_HERE = 0x42
JOIN_ACCEPT, CHECKIN, REPLY, BLOCK_REQ, PART = 0x41, 0x51, 0x52, 0x53, 0x54
KEYID_PAIR, KEYID_TAG = 1, 2
KEYID_SETUP = 3  # JOIN_ACCEPT of a tag in setup mode, under KDF(SETUP_CODE, mac) (spec/14, draft)
SETUP_CODE = "setupsetupsetup"  # public on purpose: the user-armed window protects the network
SETUP_MAC_PREFIX = "00005354"   # a tag in setup mode: this, then 4 random bytes
JOIN_FLAG_SETUP = 0x02          # JOIN_REQ flags bit 1
CMD_SETUP = 16                  # op step args (m3setup.py)
CMD_LABEL = 17                  # op step args: the infopage's label block (feature bit 12)
CMD_NAME = 18                   # name(0-20): the tag's own name, printable ASCII (feature bit 13, spec/06)
CMD_SEGMENTS = segments.CMD_SEGMENTS  # 19: id(4) digits(n) icons(2): a segmented display (feature bit 14, segments.py)
CMD_BATTERY = 20                # type: the kind of battery, kept by the tag (identify TLV 19, spec/06)
# Battery types (spec/06 "Battery type"): what the tag's thresholds are for
BATTERY_TYPES = {0: "primary cells", 1: "NiMH"}
BATTERY_TYPE_TEXT = {0: "not rechargeable: alkaline, lithium or coin cells", 1: "rechargeable, 1.2 V a cell"}
NAME_MAX = 20
JOIN_FLAG_MODEL = 0x04          # JOIN_REQ flags bit 2: the 10-byte model code from the label follows
CMD_NONE, CMD_IMAGE, CMD_UNPAIR, CMD_REBOOT, CMD_CHANNEL, CMD_USE_AP, CMD_IDENTIFY, CMD_SCAN = 0, 1, 2, 3, 4, 5, 6, 7
CMD_SET_MAC, CMD_RF_WAKE, CMD_REDRAW = 8, 9, 10  # OEPL2_Protocol spec/06-commands.md
CMD_DIAG = 15  # identify feature bit 11: show the diagnostics screen [seconds(2)]
CMD_BOOT_UPDATE = 14  # identify feature bit 10 + TLV 13 state 1: replace the bootloader (only on request)
CMD_STORAGE = 13  # identify feature bit 9: confirm, forget the key, blank the screen, sleep until power-off
CMD_MEASURE = 11  # identify feature bit 8: measure the battery now, check in again ~1 s later with TLV 10 and 08
CMD_LED = 12      # identify TLV 11: an LED pattern (led.py)

IMG_FLAG_AUTH_ONLY = 0x01
DATATYPE_RAW_2BPP, DATATYPE_G5 = 0x21, 0x31
DATATYPE_ZLIB = 0x30  # rawLen(4 LE), then an RFC 1950 stream of the raw 2bpp buffer (window <= the tag's maxWbits)
FW_V2 = 0x0003  # tag firmware speaking protocol v2 (APs, G5, auth-only parts)

CI_BOOT, CI_PAIRED, CI_XFER_FAIL, CI_LOW_BATT, CI_OTA_APPLY, CI_OTA_REJECT = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
CI_EPD_FAULT, CI_EPD_OFF = 0x40, 0x80
EPD_FAULTS = {0x01: "no answer to reset", 0x02: "power-on did not complete", 0x04: "refresh did not start",
              0x08: "refresh did not finish", 0x80: "unknown"}
DATATYPE_FW = 0xF1     # tag firmware image (OTA)
DATATYPE_NFC = 0xE1    # NFC content: the NDEF area (TLVs) the tag writes into its NTAG from block 1 (fw >= 0012)
NFC_STATUS = {0: "written and verified", 1: "no NFC chip", 2: "NFC chip did not answer", 3: "read-back differs",
              4: "content larger than the chip's NDEF area", 5: "transfer failed"}
IMG_FLAG_FORCE = 0x04  # firmware for another board build (probe -> real firmware)
FW_MAX_SIZE = 0xFC00
# tag chips, from identify TLV 08 "oepl2-<chip>-<build>": image size limits and a check of the image's entry point
FW_CHIPS = {
    "zbs243": {"min": 256, "max": FW_MAX_SIZE},
    # the plain image (the tag adds the boot ROM header); code runs from RAM at its 0x100000 alias, at most 160 KB of
    # it, and a file system (fonts, pictures) may follow the code in the same file
    "88mz100": {"min": 1024, "max": 0x2FFE0, "base": 0x00100000, "code": 0x28000, "sram": (0x20100000, 0x20128000)},
    # Solum M3: the app is linked at 0x4000, above the tag's 16 KB bootloader, which refuses images under 8 KB.
    # SRAM is 24 KB; the initial SP is normally its top
    "nrf52811": {"min": 8192, "max": 0x2C000, "base": 0x00004000, "code": 0x2C000, "sram": (0x20000004, 0x20006000)},
}


CHIP_NAME = re.compile(r"^[a-z0-9]{2,24}$")
FW_GENERIC_MIN = 256


def fw_chip(ota_type):
    """Identify TLV 08 'oepl2-<chip>-<build>' -> chip name, whatever the chip (a coordinator needn't know it: see
    parse_fw); zbs243 for tags that predate the TLV or send another form."""
    parts = (ota_type or "").split("-", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "oepl2" and CHIP_NAME.match(parts[1]) else "zbs243"


def parse_fw(blob, chip="zbs243", most=None):
    """An OEPL2 tag firmware image -> {"build", "version"}; raises ValueError for anything else.

    Every image: the OEPL2-FW/<build>/<version> marker, and at most `most` bytes (the tag's identify TLV 18 FW_MAX)
    when given. A chip this coordinator knows (FW_CHIPS) gets its own checks too (size range, reset vector); one it
    doesn't know, only the generic ones: a new tag type needs nothing new here, the tag says what it takes and
    checks the image itself before it applies it (spec/10)."""
    if most and len(blob) > most:
        raise ValueError("%d bytes: this tag takes firmware images of at most %d bytes" % (len(blob), most))
    c = FW_CHIPS.get(chip)
    if c is None:
        if len(blob) < FW_GENERIC_MIN:
            raise ValueError("size %d: too small for a firmware image" % len(blob))
        return _fw_marker(blob)
    if len(blob) < c["min"] or len(blob) > c["max"]:
        raise ValueError("size %d: a %s image is %d..%d bytes" % (len(blob), chip, c["min"], c["max"]))
    if chip == "zbs243":
        if blob[0] != 0x02:
            raise ValueError("does not start with a reset vector (LJMP)")
    else:  # ARM Cortex-M vector table: initial SP in SRAM, reset handler a Thumb address inside the image
        sp, reset = struct.unpack("<II", blob[:8])
        lo, hi = c["sram"]
        if not lo <= sp <= hi or sp & 3:
            raise ValueError("initial stack pointer %08x is not in SRAM: not an ARM image for %s" % (sp, chip))
        if not reset & 1 or not c["base"] <= reset < c["base"] + min(len(blob), c["code"]):
            raise ValueError("reset vector %08x is not a Thumb address inside the image" % reset)
    return _fw_marker(blob)


def _fw_marker(blob):
    """The OEPL2-FW/<build>/<version> marker every OEPL2 tag image carries -> {"build", "version"}."""
    i = blob.find(b"OEPL2-FW/")
    if i < 0:
        raise ValueError("no OEPL2-FW marker: not an OEPL2 tag firmware (fw >= 0006)")
    end = blob.index(b"\0", i)
    _, build, ver = blob[i:end].decode().split("/")
    return {"build": build, "version": int(ver, 16)}

# OEPL hw types we know how to draw for: (name, width, height, rotate for the 2bpp buffer)
HW_SEG_UK = 0xF0  # OEPL's SOLUM_SEG_UK: the segmented tag (SLT-EM007), no pixels (not in HW_TYPES: no dims)
HW_TYPES = {
    0x00: ("1.54\" BWR (SSD1619)", 152, 152, 0),
    0x01: ("2.9\" BWR (SSD1619)", 296, 128, 1),
    0x02: ("4.2\" BWR (SSD1619)", 400, 300, 0),
    0x03: ("2.2\" BWR (SSD)", 212, 104, 1),
    0x04: ("2.6\" BWR (SSD)", 296, 152, 1),
    0x22: ("2.7\" BWR (UC)", 264, 176, 1),
}


def mac_str(mac):
    """Over-the-air order (LSB first) -> conventional MSB-first hex."""
    return mac[::-1].hex()


def mac_bytes(s):
    return bytes.fromhex(s)[::-1]


def luhn_check(data):
    """Luhn mod 24 check letter over ALPHABET (same as the tag's luhnCheck)."""
    factor, total = 2, 0
    for ch in reversed(data):
        add = factor * ALPHABET.index(ch)
        factor = 1 if factor == 2 else 2
        total = (total + add // 24 + add % 24) % 24
    return ALPHABET[(24 - total) % 24]


def luhn_digit(data):
    """The usual Luhn check digit (mod 10): codes of tags that show digits only (the segmented tag)."""
    factor, total = 2, 0
    for ch in reversed(data):
        add = factor * int(ch)
        factor = 1 if factor == 2 else 2
        total += add // 10 + add % 10
    return str((10 - total % 10) % 10)


def check_code(text):
    """-> (letters, state): state 'ok' (16 letters, check letter right), 'legacy' (15 letters, older tag firmware:
    can't be checked), 'typo' (16 letters, check letter wrong), 'short'/'long'/'bad' otherwise. A code of digits only
    (16: 15 random digits and a Luhn check digit) is a segmented tag's; it has no legacy form."""
    c = "".join(ch for ch in text.lower() if ch.isalnum())
    if c and c.isdigit() and c.isascii():
        if len(c) == CODE_LEN + 1:
            return c, "ok" if luhn_digit(c[:CODE_LEN]) == c[CODE_LEN] else "typo"
        return c, "short" if len(c) <= CODE_LEN else "long"
    if any(ch not in ALPHABET for ch in c):
        return c, "bad"
    if len(c) == CODE_LEN + 1:
        return c, "ok" if luhn_check(c[:CODE_LEN]) == c[CODE_LEN] else "typo"
    if len(c) == CODE_LEN:
        return c, "legacy"
    return c, "short" if len(c) < CODE_LEN else "long"


def normalize_code(text):
    """The 15 random letters the pairing key is derived from (the check letter is verified, then dropped)."""
    c, state = check_code(text)
    if state == "typo":
        raise ValueError("this code has a typo (the check letter doesn't match)")
    if state not in ("ok", "legacy"):
        raise ValueError("a code is 16 letters (15 on older tags) from %s, or 16 digits" % ALPHABET)
    return c[:CODE_LEN]


def format_code(c):
    return "-".join(c[i:i + 4] for i in range(0, len(c), 4))


def _aes_block(key, block):
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(block) + e.finalize()


def pairing_key(code, tag_mac):
    """Kp from the code shown on the tag and the tag's MAC (OTA order). 1024 rounds of K = AES(K, B) ^ K."""
    k = normalize_code(code).encode() + b"\x00"
    b = bytes(tag_mac) + b"OEPL2KDF"
    for _ in range(1024):
        k = bytes(x ^ y for x, y in zip(k, _aes_block(k, b)))
    return k


def header(seq, src, dst=None):
    if dst is None:
        return bytes([0x41, 0xC8, seq & 0xFF]) + struct.pack("<H", PAN) + b"\xff\xff" + bytes(src)
    return bytes([0x41, 0xCC, seq & 0xFF]) + struct.pack("<H", PAN) + bytes(dst) + bytes(src)


def nonce(src, ctr, key_id):
    return bytes(src) + struct.pack("<I", ctr) + bytes([key_id])


def seal(key, key_id, seq, src, dst, msg_type, ctr, body):
    hdr = header(seq, src, dst) + bytes([msg_type]) + struct.pack("<I", ctr)
    ct = AESCCM(key, tag_length=MIC_LEN).encrypt(nonce(src, ctr, key_id), bytes(body), hdr)
    return hdr + ct


class Frame:
    """A parsed OEPL2 MAC frame."""
    __slots__ = ("raw", "seq", "dst", "src", "broadcast", "type", "payload", "ctr")

    def __init__(self, raw):
        self.raw = raw
        if len(raw) < 16 or raw[0] != 0x41 or raw[1] not in (0xC8, 0xCC):
            raise ValueError("not an OEPL2 frame")
        if struct.unpack("<H", raw[3:5])[0] != PAN:
            raise ValueError("other PAN")
        self.seq = raw[2]
        if raw[1] == 0xCC:
            self.broadcast, self.dst, self.src, off = False, raw[5:13], raw[13:21], 21
        else:
            self.broadcast, self.dst, self.src, off = True, raw[5:7], raw[7:15], 15
        if len(raw) <= off:
            raise ValueError("no payload")
        self.type = raw[off]
        self.payload = raw[off + 1:]
        self.ctr = None
        if self.type >= 0x40:
            if len(self.payload) < 4 + MIC_LEN:
                raise ValueError("short secured frame")
            self.ctr = struct.unpack("<I", self.payload[:4])[0]

    def open(self, key, key_id):
        """Decrypt and verify a secured frame; returns the plaintext body or None."""
        off = len(self.raw) - len(self.payload)  # first byte after type
        aad = self.raw[:off + 4]
        try:
            return AESCCM(key, tag_length=MIC_LEN).decrypt(nonce(self.src, self.ctr, key_id), self.raw[off + 4:], aad)
        except InvalidTag:
            return None


def parse_join_req(payload):
    proto, hw, fw, w, h, colors, flags = struct.unpack("<BBHHHBB", payload[:10])
    rejects = payload[10] if len(payload) >= 11 else None  # fw >= 0005: accepts that failed verification
    model = None
    if flags & JOIN_FLAG_MODEL and len(payload) >= 21:  # the label's model code (APs from 0310 pass it on)
        model = bytes(payload[11:21]).rstrip(b"\x00\xff").decode("ascii", "replace") or None
    return {"proto": proto, "hw": hw, "fw": fw, "width": w, "height": h, "colors": colors, "flags": flags,
            "rejects": rejects, "model": model}



# CHECKIN TLV 04: capability bits (OEPL2_Protocol spec/05-checkin.md)
CAP_BATT_VOLTAGE, CAP_BATT_LOWONLY, CAP_RF_WAKE, CAP_RF_WAKE_ON, CAP_NFC, CAP_RENDER_DONE = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
CAP_NAMES = {CAP_BATT_VOLTAGE: "battery_voltage", CAP_BATT_LOWONLY: "battery_low_only", CAP_RF_WAKE: "rf_wake",
             CAP_RF_WAKE_ON: "rf_wake_enabled", CAP_NFC: "nfc", CAP_RENDER_DONE: "render_done"}
# CHECKIN TLV 05: wake reason, reset reason
WAKE_REASONS2 = {0: "timer", 1: "RF wake", 2: "button/GPIO", 3: "NFC field", 0xFF: "unknown"}
WAKE_GPIO = 2
MAX_BUTTONS = 10  # OEPL1 WAKEUP_REASON_BUTTON1..10: 1-2 the tag's own buttons, 3-10 added by users
RESET_REASONS = {0: "power-on", 1: "watchdog or software reboot", 2: "software reboot", 3: "low-battery guard",
                 0xFF: "unknown"}  # OEPL2_Protocol spec/05-checkin.md: 0 also covers a brown-out
CI_FLAG_NAMES = {CI_BOOT: "boot", CI_PAIRED: "paired", CI_XFER_FAIL: "transfer failed", CI_LOW_BATT: "battery low",
                 CI_OTA_APPLY: "applying firmware", CI_OTA_REJECT: "firmware refused", CI_EPD_FAULT: "display fault",
                 CI_EPD_OFF: "display given up"}


def flag_names(flags):
    return [n for b, n in CI_FLAG_NAMES.items() if flags & b]


# CHECKIN (tag fw >= 001B): flags, then only TLVs with something new (OEPL2_Protocol spec/05-checkin.md)
CI_BATTERY, CI_SIGNAL, CI_IMAGE, CI_FW, CI_ACK = 0x10, 0x11, 0x12, 0x13, 0x14
CI_POWER = 0x08  # loaded_mV(2) state: sent with TLV 10 by tags with feature bit 8
CI_REFRESH = 0x09  # mode(1) time(2, 0.1 s) sinceClear(1): the refresh that really ran (tags with identify TLV 0F)
CI_SETUP = 0x0B    # op step state progress err: a setup step (m3setup.py)
CI_LED = 0x0A      # state(1): the LED pattern's state (led.STATES), sent when it changed (tags with identify TLV 11)
# CHECKIN TLV 08 state
POWER_NORMAL, POWER_NO_OTA, POWER_EMPTY = 0, 1, 2
POWER_STATES = {POWER_NORMAL: "normal", POWER_NO_OTA: "too low for firmware updates",
                POWER_EMPTY: "battery empty, the tag switched itself off"}
CI_TLV_NAMES = {1: "display fault", 2: "interval", 3: "battery probe", 4: "capabilities", 5: "wake/reset reason",
                6: "image on screen", 7: "NFC result", CI_POWER: "battery under load", CI_REFRESH: "refresh", CI_LED: "LED state", CI_SETUP: "setup step",
                CI_BATTERY: "battery/temperature", CI_SIGNAL: "signal",
                CI_IMAGE: "image id", CI_FW: "firmware", CI_ACK: "command done"}


def parse_checkin(body, prev=None):
    """A CHECKIN body -> its fields. What the tag did not send (nothing new) comes from prev, the tag's record:
    battery_mv, temp, tag_rssi, tag_lqi, image_id, fw, last_ack_seq. tag_rssi: how the tag hears the AP. "carried"
    lists the fields this check-in had."""
    prev = prev or {}
    flags = body[0] if body else 0
    tlv, o = {}, 1
    while o + 2 <= len(body):
        t, l = body[o], body[o + 1]
        tlv[t] = body[o + 2:o + 2 + l]
        o += 2 + l
    epd = tlv[1][0] if tlv.get(1) else 0
    b, g, i, f, a = (tlv.get(k, b"") for k in (CI_BATTERY, CI_SIGNAL, CI_IMAGE, CI_FW, CI_ACK))
    out = {"flags": flags,
           "battery_mv": struct.unpack("<H", b[:2])[0] if len(b) >= 2 else prev.get("battery_mv"),
           "temp": struct.unpack("b", b[2:3])[0] if len(b) >= 3 else prev.get("temp"),
           "tag_rssi": struct.unpack("b", g[:1])[0] if len(g) >= 1 else prev.get("tag_rssi"),
           "tag_lqi": g[1] if len(g) >= 2 else prev.get("tag_lqi"),
           "image_id": struct.unpack("<I", i[:4])[0] if len(i) >= 4 else (prev.get("image_id") or 0),
           "image_reported": len(i) >= 4,  # TLV 12 in this check-in: 0 then means the tag has no image stored
           "fw": struct.unpack("<H", f[:2])[0] if len(f) >= 2 else prev.get("fw"),
           "ack_seq": struct.unpack("<H", a[:2])[0] if len(a) >= 2 else prev.get("last_ack_seq", 0),
           "epd_fault": [n for bit, n in EPD_FAULTS.items() if epd & bit],
           "probe": tlv[3].hex() if 3 in tlv else None,
           "interval": struct.unpack("<H", tlv[2][:2])[0] if len(tlv.get(2, b"")) >= 2 else None,
           "caps": tlv[4][0] if tlv.get(4) else None,
           "measured": len(b) >= 2,  # TLV 10 came with this check-in: a fresh measurement
           "loaded_mv": None, "power_state": None,
           "refresh": refresh.parse_done(tlv[CI_REFRESH]) if CI_REFRESH in tlv else None,
           "led_state": tlv[CI_LED][0] if tlv.get(CI_LED) else None,
           "setup": ({"op": tlv[CI_SETUP][0], "step": tlv[CI_SETUP][1], "state": tlv[CI_SETUP][2],
                      "progress": tlv[CI_SETUP][3], "err": tlv[CI_SETUP][4]} if len(tlv.get(CI_SETUP, b"")) >= 5 else None),
           "wake_reason": None, "reset_reason": None, "wake_button": None, "render_done": None, "nfc_result": None,
           "carried": [CI_TLV_NAMES.get(k, "tlv %02x" % k) for k in tlv]}
    if len(tlv.get(5, b"")) >= 2:
        out["wake_reason"] = WAKE_REASONS2.get(tlv[5][0], "0x%02x" % tlv[5][0])
        out["reset_reason"] = RESET_REASONS.get(tlv[5][1], "0x%02x" % tlv[5][1])
        # optional third byte: which button (1..10, OEPL1 numbering) woke it, with wake 2; 0 = unknown
        if len(tlv[5]) >= 3 and tlv[5][0] == WAKE_GPIO and 1 <= tlv[5][2] <= MAX_BUTTONS:
            out["wake_button"] = tlv[5][2]
            out["wake_reason"] = "button %d" % tlv[5][2]
    if len(tlv.get(CI_POWER, b"")) >= 3:
        out["loaded_mv"] = struct.unpack("<H", tlv[CI_POWER][:2])[0]
        out["power_state"] = tlv[CI_POWER][2]
    if len(tlv.get(6, b"")) >= 4:
        out["render_done"] = struct.unpack("<I", tlv[6][:4])[0]
    if len(tlv.get(7, b"")) >= 3:  # NFC write result
        st, n = tlv[7][0], struct.unpack("<H", tlv[7][1:3])[0]
        out["nfc_result"] = {"status": st, "ok": st == 0, "bytes": n, "text": NFC_STATUS.get(st, "status %d" % st)}
    return out


def cap_names(caps):
    return [n for b, n in CAP_NAMES.items() if (caps or 0) & b]


IDENT_TYPES = {1: "hw_type", 2: "fw", 3: "size", 4: "layout", 5: "colors", 6: "formats", 7: "transfer", 8: "ota_type",
               9: "ota_url", 10: "features", 11: "build", 12: "eeprom", 13: "nfc", 14: "g5_max_flips",
               15: "refresh", 16: "buttons", 17: "led", 18: "power", 19: "bootloader", 20: "setup_report", 21: "model",
               22: "name", 23: "segments", 24: "fw_max", 25: "battery_types", 26: "energy"}
BOOT_STATES = {0: "current", 1: "update possible", 2: "unknown bootloader",
               3: "update unfinished"}  # 3: page 0 is the stub (power lost mid-update): no firmware update until done
BOOT_RESULTS = {0: "done", 1: "not needed", 2: "battery too low", 3: "flash protected", 4: "verify failed"}
# ZBS243 firmware before TLV 0E (<= 001C) decodes G5 into 164-entry flip arrays without bounds checks
G5_MAX_FLIPS_ZBS_OLD = 156
FORMAT_BITS = {0: "raw1bpp", 1: "raw2bpp", 2: "g5", 3: "zlib"}
FEATURE_BITS = {0: "button", 1: "nfc", 2: "led", 3: "rfwake", 4: "temperature", 5: "battery", 6: "redraw",
                7: "nfc_write", 8: "measure", 9: "storage", 10: "boot_update", 11: "diag", 12: "label",
                13: "name", 14: "segments"}
# ZBS243 firmware that predates a feature bit: the version that brought the feature
FEATURE_SINCE_ZBS = {"redraw": 0x0017, "nfc_write": 0x0012}


def tag_name(alias, most=NAME_MAX):
    """What a tag keeps of a coordinator name: the first `most` characters (its identify TLV 16), other than printable
    ASCII as '?'."""
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in (alias or "").strip())[:most or NAME_MAX].rstrip()


# nRF52811 0241-0244 kept the name in the settings key of image slot 1 (KV 9): reading it gave the slot's bytes, and
# writing it overwrote the slot's record. Fixed in 0245: no NAME to those.
NAME_BROKEN_NRF = (0x0241, 0x0244)


def supports(t, feature):
    """Does this tag support a command or data type? Its identify features say so; ZBS243 firmware older than the
    feature bit is judged by its version. Version numbers mean nothing across chips."""
    i = t.get("info") or {}
    if feature == "name" and fw_chip(i.get("ota_type")) == "nrf52811" and \
            NAME_BROKEN_NRF[0] <= (t.get("fw") or 0) <= NAME_BROKEN_NRF[1]:
        return False
    if feature == "nfc_write" and not (t.get("caps") or 0) & CAP_NFC:  # no chip found at boot (fw 001C set the bit anyway)
        return False
    if feature in (i.get("features") or []):
        return True
    since = FEATURE_SINCE_ZBS.get(feature)
    return since is not None and fw_chip(i.get("ota_type")) == "zbs243" and (t.get("fw") or 0) >= since


def parse_battery_types(v):
    """Identify TLV 19: current entryLen, then per type: type capacity(2, mAh) low(2) noUpdate(2) empty(2), mV.
    {current, types: [{type, name, capacity_mah, low_mv, no_update_mv, empty_mv}]} or None."""
    if len(v) < 2 or v[1] < 9:
        return None
    types = []
    for i in range(2, len(v) - v[1] + 1, v[1]):
        ty, cap, low, nou, empty = struct.unpack_from("<BHHHH", v, i)
        types.append({"type": ty, "name": BATTERY_TYPES.get(ty, "type %d" % ty), "capacity_mah": cap or None,
                      "low_mv": low, "no_update_mv": nou, "empty_mv": empty})
    return {"current": v[0], "types": types} if types else None


def parse_energy(v):
    """Identify TLV 1A: perKB(2, uC) image(2, uC) n, then n x mode refresh(2, 0.1 mC).
    {per_kb_uC, image_uC, refresh_mC: {mode: mC}} or None."""
    if len(v) < 5 or len(v) < 5 + 3 * v[4]:
        return None
    per_kb, image = struct.unpack_from("<HH", v, 0)
    refresh = {}
    for i in range(v[4]):
        mode, q = struct.unpack_from("<BH", v, 5 + 3 * i)
        refresh[str(mode)] = q / 10  # (str: the state file is JSON)
    return {"per_kb_uC": per_kb, "image_uC": image, "refresh_mC": refresh}


def parse_ident(blob):
    """TLV identify packet -> dict. Unknown types are kept as hex under their number (forward compatible)."""
    out, o = {}, 0
    while o + 2 <= len(blob):
        t, l = blob[o], blob[o + 1]
        v = blob[o + 2:o + 2 + l]
        o += 2 + l
        if len(v) < l:
            break
        if t == 1:
            out["hw_type"] = v[0]
        elif t == 2:
            out["fw"] = struct.unpack("<H", v)[0]
        elif t == 3:
            out["width"], out["height"] = struct.unpack("<HH", v)
        elif t == 4:
            out["rotation"], out["msb_first"], out["planes"], out["one_is_ink"] = v[0], v[1] == 0, v[2], v[3] == 1
        elif t == 5:
            out["colors"] = [tuple(v[1 + 3 * i:4 + 3 * i]) for i in range(v[0])]
        elif t == 6:
            m = struct.unpack("<H", v[:2])[0]
            out["formats"] = [n for b, n in FORMAT_BITS.items() if m & (1 << b)]
            if len(v) >= 3 and 9 <= v[2] <= 15:  # zlib: the largest window the tag's inflater takes (log2 bytes)
                out["zlib_wbits"] = v[2]
        elif t == 7:
            out["transfer"] = {"max_block": 1 << v[0], "max_part": v[1], "burst": v[2], "min_gap_ms": v[3] / 4,
                               "rx_buffers": v[4]}
        elif t == 24 and len(v) >= 4:  # FW_MAX: the largest firmware image the tag takes (spec/07, /10)
            out["fw_max"] = struct.unpack("<I", v[:4])[0]
        elif t == 25:  # BATTERY: the battery type in use and the ones the tag takes (spec/07, /06)
            bt = parse_battery_types(v)
            if bt:
                out["battery_types"] = bt
        elif t == 26:  # ENERGY: what pictures cost (spec/07 "Energy estimates")
            en = parse_energy(v)
            if en:
                out["energy"] = en
        elif t == 23:  # SEGMENTS: a segmented display's digits, rows and icons (segments.py)
            lay = segments.parse_desc(v)
            if lay:
                out["segments"] = lay
            else:
                out["tlv_23"] = bytes(v).hex()
        elif t == 22 and len(v) >= 1:  # NAME: max name (spec/06); anything but printable ASCII is not a name
            nm = bytes(v[1:])
            ok = all(32 <= c < 127 for c in nm)
            out["name_max"], out["name"] = v[0], nm.decode("ascii") if ok else ""
            if not ok:
                out["name_invalid"] = nm.hex()
        elif t in (8, 9, 11):
            out[IDENT_TYPES[t]] = v.decode(errors="replace")
        elif t == 10:
            m = struct.unpack("<H", v)[0]
            out["features"] = [n for b, n in FEATURE_BITS.items() if m & (1 << b)]
        elif t == 12:
            out["eeprom"] = struct.unpack("<I", v)[0]
        elif t == 17:  # an LED the coordinator can drive with command 12 (led.py)
            info = led.parse_info(v)
            if info:
                out["led"] = info
        elif t == 18:  # the tag's own energy use: sleep current, charge of a check-in (led.py)
            pw = led.parse_power(v)
            if pw:
                out["power"] = pw
        elif t == 19 and len(v) >= 3:  # bootloader: state version(2) [lastResult] (spec/06 "Bootloader update")
            out["bootloader"] = {"state": v[0], "state_text": BOOT_STATES.get(v[0], "?"), "version": "%04x" % struct.unpack("<H", v[1:3])[0],
                                 "last_result": BOOT_RESULTS.get(v[3], "0x%02x" % v[3]) if len(v) >= 4 else None}
        elif t == 20:  # SETUP_REPORT (spec/14): sub-TLVs; 01 STOCK the real infopage 0x00-0x1F, 02 USED pieces
            rep, i = {}, 0
            while i + 2 <= len(v) and i + 2 + v[i + 1] <= len(v):
                st, sv = v[i], bytes(v[i + 2:i + 2 + v[i + 1]])
                if st == 1 and len(sv) == 32:
                    rep["stock"] = sv.hex()
                elif st == 2 and sv:
                    rep["used"] = sv[0]
                elif st == 3 and len(sv) >= 5:  # BUSY (PROBE): pull-up|pull-down<<1, after reset, settled, ms(2)
                    rep["busy"] = {"pullup": sv[0] & 1, "pulldown": sv[0] >> 1 & 1, "first": sv[1], "settled": sv[2],
                                   "ms": sv[3] | sv[4] << 8}
                elif st == 5 and len(sv) >= 4:  # PINS (WATCH_PINS): bit n = P0.n changed
                    rep["pins"] = [n for n in range(32) if int.from_bytes(sv[:4], "little") >> n & 1]
                elif st == 4 and len(sv) >= 6:  # HW: flash id(3) flash KB(2) nfc address
                    rep["hw"] = {"flash_id": sv[0:3].hex(), "flash_kb": sv[3] | sv[4] << 8, "nfc": sv[5]}
                i += 2 + v[i + 1]
            out["setup_report"] = rep
        elif t == 21:  # MODEL: the label's model code, 0, a short type name (spec/14)
            m, _, n = bytes(v).partition(b"\x00")
            out["model"] = {"model": m.decode("ascii", "replace"), "type_name": n.decode("ascii", "replace")}
        elif t == 16 and len(v) >= 2:  # the buttons the tag has: bit i = button i + 1
            m = struct.unpack("<H", v[:2])[0]
            out["buttons"] = [i + 1 for i in range(MAX_BUTTONS) if m & (1 << i)]
        elif t == 15:  # refresh modes (refresh.py)
            rf = refresh.parse_modes(v)
            if rf:
                out["refresh"] = rf
        elif t == 14 and len(v) >= 2:  # G5: most colour changes per line the tag's decoder takes
            out["g5_max_flips"] = struct.unpack("<H", v[:2])[0]
        elif t == 13 and len(v) >= 2:  # NFC chip (fw >= 0012): addr, how found, block 0 (CC in bytes 12..15)
            n = {"addr": v[0], "method": {1: "hardware I2C", 2: "bit-bang", 3: "bit-bang (swapped)"}.get(v[1], v[1])}
            if len(v) >= 18:
                b0 = v[2:18]
                n["serial"] = b0[:7].hex()
                n["cc"] = b0[12:16].hex()
                # what the tag will write: whole 16-byte blocks inside the declared NDEF area (CC byte 2 x 8 bytes)
                n["ndef_bytes"] = (b0[14] // 2) * 16 if b0[12] == 0xE1 else 864  # no CC yet: the tag declares 1k
                n["chip"] = ("NTAG I2C 2k" if b0[14] > 0x6D else "NTAG I2C 1k") if b0[12] == 0xE1 else "NTAG I2C (no CC)"
            elif v[0] == 0x30:  # short form: 3ALogics TNB132M, an NFC Forum type 3 (FeliCa) tag (Solum M3)
                n["chip"] = "TNB132M (type 3)"
                n["ndef_bytes"] = 820  # the area: 03, a 3-byte length, a message of at most 816 bytes, FE
            out["nfc"] = n
        else:
            out["tlv_%d" % t] = v.hex()
    return out


def new_key():
    return os.urandom(16)


def block_mac(tag_key, image_id, block, data):
    """8-byte CBC-MAC of one image block, keyed with AES(Kt, "OEPL2-BLOCK-MAC\0") (fixed-length per block)."""
    kmac = _aes_block(tag_key, b"OEPL2-BLOCK-MAC\x00")
    e = Cipher(algorithms.AES(kmac), modes.ECB()).encryptor()
    x = e.update(struct.pack("<IHH", image_id, block, len(data)) + b"OP2BLKMC")
    padded = bytes(data) + bytes(-len(data) % 16)
    for o in range(0, len(padded), 16):
        x = e.update(bytes(a ^ b for a, b in zip(x, padded[o:o + 16])))
    return x[:8]


def ap_key(tag_key, ap_mac):
    """Ka: the per (tag, AP) key. ap_mac in over-the-air order."""
    return _aes_block(tag_key, b"OEPL2AP\x00" + bytes(ap_mac))

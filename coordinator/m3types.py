"""Solum M3 (nRF52811) tag types, for the setup wizard (protocol spec/14, draft).

The universal M3 firmware reads the tag type from the UICR CUSTOMER area (its "infopage", tagtype_db.cpp in
Tag_FW_nRF52811). An erased UICR leaves a tag that can't say what it is; this module holds what is known about the
types (the public UICR dumps from tagtype_db.cpp) and checks the MAC a user types in from the tag's label.

The MAC the firmware uses (and Solum prints, 12 hex digits; OEPL shows 0000 in front) is the 4 UICR id bytes, then a
per-type 16-bit suffix with the XOR of all nibbles added to its low byte. For a suffix ending in 0 that makes the
nibble XOR of the whole label 0, and the 3 digits before the check digit are the stock type number. A suffix that
doesn't end in 0 (B2DA, BA9B) can carry into the type digits: BA9B + C prints as BAA7.
"""
import re
import struct
from functools import reduce

# type byte (UICR 0x16) -> (name, [suffixes]); several suffixes: told apart by buttons, colour or button pins
STYPES = {
    0x40: ("1.6\" BWR", [0xB0D0]),
    0x41: ("2.2\" BWR", [0xB190]),
    0x20: ("2.2\" BW", [0x8090]),
    0x51: ("2.2\" BWR Lite", [0xE1D0]),
    0x43: ("2.6\" BWR", [0xB3D0]),
    0x44: ("2.7\" BWR", [0xB490]),
    0x42: ("2.9\" BWR", [0xB290, 0xB2DA]),  # B290 with 2 buttons, B2DA (Lite) without
    0x4E: ("2.9\" BW", [0xAEB0]),
    0x22: ("2.9\" BW freezer", [0x82D0]),
    0x46: ("4.2\" BWR / BWY", [0xB6D0, 0xC690]),  # third colour 01 red, 02 yellow
    0x47: ("4.3\" BWR", [0xB7D0, 0xE790]),  # E790 with button pin 31 in mode 0x55
    0x63: ("5.85\" BWR", [0xE3D0]),
    0x24: ("5.85\" BW freezer", [0x84D0]),
    0x48: ("6.0\" BWR", [0xB890]),
    0x4C: ("7.5\" BWR", [0xBC90]),
    0x64: ("9.7\" BWR", [0xE4D0]),
    0x4D: ("1.3\" peghook BWR", [0xBDB0]),
    0x65: ("11.6\" BWR", [0xBA90]),
    0x4A: ("11.6\" BWR (B)", [0xBA9B]),
    0x66: ("1.6\" BWRY", [0x9290]),
    0x67: ("2.4\" BWRY", [0x9390]),
    0x68: ("3.0\" BWRY", [0x9490]),
    0x7A: ("6.0\" BWRY", [0x7F90]),
}

# controller byte (UICR 0x09) -> driver family in the universal firmware (identifyTagInfo)
CONTROLLERS = {0x0A: "SSD", 0x0F: "SSD", 0x12: "SSD", 0x15: "SSD", 0x19: "SSD", 0x0C: "SSD", 0x0D: "UC8151",
               0x0E: "UC var43", 0x1A: "UC var43", 0x11: "UC8159", 0x10: "UC8179", 0x17: "BWRY"}

# UICR CUSTOMER[0..31] of real tags (tagtype_db.cpp); bytes 0-3 are that tag's MAC id
DUMPS = [
    ('6.0 UC8159', "93472E06160115040011015802C001040003819D000048FFFFFFFFFFFFFFFFFF"),
    ('4.3 UCvar43 (no buttons)', "6265F60616070404000E010A029800380007019C000047036800000000000000"),
    ('4.3 UCvar43 (no buttons)', "E05FF60616070404000E010A029800380007019C000047036800000000000000"),
    ('4.3 UCvar43-dif batch (no buttons)', "B142680616030E04000E010A029800380007019C000047FFFFFFFFFFFFFFFFFF"),
    ('4.3 with buttons', "7856341217011E04001A010A029800380007819D000047030A00000000000000"),
    ('2.2 SSD1619', "49B6777E16060F04000F012801A000390007819D000041031400000000000000"),
    ('2.6 Lite (no buttons)', "DF00C605150A14040015016801B800380007019C000043FFFFFFFFFFFFFFFFFF"),
    ('1.6 Lite SSD1619 (no buttons)', "E516520616021804001201C800C800040007019C000040FFFFFFFFFFFFFFFFFF"),
    ('2.9 SSD1619', "67CC227E150B15040015018001A800390007819D000042FFFFFFFFFFFFFFFFFF"),
    ('2.9 UC8151', "0B81080414090F04000D018001A800380007819D000042FFFFFFFFFFFFFFFFFF"),
    ('2.9 Lite (SSD) (no buttons)', "2636427E160314040015018001A800380007019C000042FFFFFFFFFFFFFFFFFF"),
    ('4.2 SSD', "F1D5B205150A040400120190012C01040007019C000046FFFFFFFFFFFFFFFFFF"),
    ('4.2 EL042H3WRA BWR (controller 0x0A)', "F6839A031404050400 0A 01 90012C01 04 00 07 81 9D 0000 46 FFFFFFFFFFFFFFFFFF".replace(" ", "")),
    ('4.2 SSD Yellow', "79191C061601050400120290012C01040007819D000046FFFFFFFFFFFFFFFFFF"),
    ('7.4 UC8179', "CAFEBADE150B1204001001E0012003390003819D00004CFFFFFFFFFFFFFFFFFF"),
    ('9.7 SSD', "F322BC05150A0D04001901A002C0033807070180000064FFFFFFFFFFFFFFFFFF"),
    ('9.7 type 2', "ADBAFECA150A1B04001901A002C0033807070180000064FFFFFFFFFFFFFFFFFF"),
    ('2.7 ? (buttons, leds, BWR)', "92641D0515061204000D012C01C800380007819D000044FFFFFFFFFFFFFFFFFF"),
    ('5.85 BWR', "92C3800515081904001201180310010407070180000063FFFFFFFFFFFFFFFFFF"),
    ('5.85 BW', "22F0BF05150A1404001200180310010407070180000024FFFFFFFFFFFFFFFFFF"),
    ('2.6"', "9978B105150A0604000D016801B8003807070180000043FFFFFFFFFFFFFFFFFF"),
    ('2.9" FREEZER', "72921E7E150B09040015008001A800380001019C000022FFFFFFFFFFFFFFFFFF"),
    ('2.9" BW', "2FA50306150C07040015008001A800380007811D00004EFFFFFFFFFFFFFFFFFF"),
    ('2.2" BWR Lite', "7EF1E805150B1704001201FA008000380007019C000051FFFFFFFFFFFFFFFFFF"),
    ('(no name)', "3150530616021904001201C800C800040007019C000040FFFFFFFFFFFFFFFFFF"),
    ('1.3-peghook', "4BF3DE0415050704000F01C8009000380007011900004DFFFFFFFFFFFFFFFFFF"),
    ('11.6" BWR', "C1D3420616020A04000A018002C003380003819D00004AFFFFFFFFFFFFFFFFFF"),
    ('2.7" BWR', "045A1F0515061204000D012C01C800380007819D000044FFFFFFFFFFFFFFFFFF"),
    ('1.6 BWRY', "F5713E0716090404001703A800A800050007819D000066FFFFFFFFFFFFFFFFFF"),
    ('2.4 BWRY', "F8FABF7E16090D040017032801A800390007819D000067FFFFFFFFFFFFFFFFFF"),
    ('3.0 BWRY', "6B75A67E160815040017039001A800390007819D000068FFFFFFFFFFFFFFFFFF"),
]


def dump_bytes(hexstr):
    b = bytes.fromhex(hexstr.replace(" ", ""))
    assert len(b) == 32, hexstr
    return b


def parse_uicr(b):
    """The fields identifyTagInfo() uses, from UICR CUSTOMER bytes."""
    return {"id": b[0:4], "controller": b[0x09], "family": CONTROLLERS.get(b[0x09]), "third_color": b[0x0A],
            "xres": b[0x0B] | b[0x0C] << 8, "yres": b[0x0D] | b[0x0E] << 8, "caps": (b[0x12], b[0x13]),
            "buttons": bool(b[0x12] & 0x80), "stype": b[0x16], "type_name": STYPES.get(b[0x16], ("?",))[0]}


def nibble_xor(digits):
    return reduce(lambda a, c: a ^ int(c, 16), digits, 0)


def fw_mac(uicr_id, suffix):
    """The 12 label digits the universal firmware makes from UICR bytes 0-3 and a suffix (boardGetOwnMac)."""
    mac = [suffix & 0xFF, suffix >> 8, uicr_id[0], uicr_id[1], uicr_id[2], uicr_id[3], 0, 0]
    ck = 0
    for c in mac:
        ck ^= c ^ (c >> 4)
    lo = (suffix & 0xFF) + (ck & 0x0F)  # a byte add: the firmware doesn't carry into the next byte
    suffix = (suffix & 0xFF00) | (lo & 0xFF)
    return "%02X%02X%02X%02X%04X" % (uicr_id[3], uicr_id[2], uicr_id[1], uicr_id[0], suffix)


def normalize(text):
    """A MAC as typed: 12 hex digits, or 16 with 0000 in front; separators and spaces are ignored."""
    d = re.sub(r"[^0-9A-Fa-f]", "", text or "").upper()
    if len(d) == 16 and d.startswith("0000"):
        d = d[4:]
    return d if len(d) == 12 else None


def check_label(text):
    """What a typed label MAC says: valid or not, the UICR id bytes, and the tag types it fits."""
    d = normalize(text)
    if not d:
        return {"ok": False, "error": "a MAC has 12 hex digits (16 with 0000 in front)"}
    uicr_id = bytes.fromhex(d[0:8])[::-1]
    fits = [{"stype": st, "name": name, "suffix": "%04X" % sfx}
            for st, (name, sfxs) in STYPES.items() for sfx in sfxs if fw_mac(uicr_id, sfx) == d]
    ok = bool(fits) or nibble_xor(d) == 0
    out = {"ok": ok, "mac": "0000" + d, "uicr_id": uicr_id.hex(), "type_digits": d[8:11], "fits": fits}
    if not ok:
        out["error"] = "the check digit doesn't match: a typing error?"
    elif not fits:
        out["note"] = "valid, but type %s is not one the firmware knows: a new tag type?" % d[8:11]
    return out


# ---- the label's model code (e.g. EL075H3BRA) -------------------------------------------------------------------
# Our reading of Solum's scheme, from labels seen so far; the parts marked "guess" need more labels to confirm.
# From 13 Solum labels (2026-12-31): EL + size in tenths of an inch + family + housing letter + ink + revision.
# The certification lines (IC, FCC ID, R-R-SLU) carry a base model that may differ (ELH75H3WRA for EL075H3BRA, the
# 2.7" EL027H3BRA certified as EL029H3WRA): only the MODEL line is the tag's own.
FAMILIES = {"H3": "Newton M3", "H4": "Newton H4", "F3": "F3 (Silabs)", "F5": "F5 (Silabs)", "F6": "F6 (Silabs)"}
#   F5/F6: four-colour tags in the EFR32xG22 firmware's notes (EL016F5C4C, EL042F5C4C, EL043F5C4C, EL016F6W4A)  # H4: 1.6" and 2.9", hardware not known yet;
#                                                                        F3: a 2.6" whose label says "Silabs"
HOUSINGS = {"W": "white", "B": "black"}  # the front bezel's colour (user, 31 Dec): the back can be grey on both
INKS = {"R": "red", "Y": "yellow", "4": "red and yellow"}  # 4: four colours (BWRY); a BW tag's letter is not known
HOUSINGS["C"] = "C"  # seen on the F5 BWRY tags (EL0xxF5C4C), meaning open
REVISIONS = {"A", "C"}           # seen: A, and C on the 4.2", 4.3" and the H4 tags (meaning open: not buttons or LED)


def decode_model(text):
    """'EL075H3BRA' -> {model, size (inches), family, housing, ink, revision, guesses: [...]} or {error}."""
    m = re.fullmatch(r"EL(\d{3})([A-Z]\d)([A-Z])([A-Z0-9])([A-Z0-9]?)", re.sub(r"[\s-]", "", text or "").upper())
    if not m:
        return {"error": "a model code looks like EL075H3BRA (on the label, after MODEL:)"}
    size, fam, housing, ink, rev = m.groups()
    out = {"model": m.group(0), "size": int(size) / 10, "family": FAMILIES.get(fam, fam), "housing": HOUSINGS.get(housing),
           "ink": INKS.get(ink), "revision": rev or None, "guesses": []}
    if fam not in FAMILIES:
        out["guesses"].append("family %s unknown" % fam)
    if housing not in HOUSINGS:
        out["guesses"].append("housing letter %s unknown" % housing)
    if ink not in INKS:
        out["guesses"].append("ink letter %s unknown" % ink)
    if fam in ("H4", "F3", "F5", "F6"):
        out["guesses"].append("%s: this firmware may not run on it (not an nRF52811 Newton M3 as far as known)" % fam)
    out["text"] = "%g\" %s%s%s" % (out["size"], out["family"], ", %s" % out["ink"] if out["ink"] else "",
                                   (", %s front" % out["housing"] if out["housing"] in ("black", "white") else ", housing %s" % housing)) + (", revision %s" % rev if rev else "")
    return out


# ---- the OEPL2 blocks in the infopage (OEPL2_Protocol spec/14) ------------------------------------------------
DISPLAY_ADDR, LABEL_ADDR = 0x50, 0x60
HW_M3_CUSTOM = 0xEF
DRIVERS = {"auto": 0, "unissd": 1, "dualssd": 2, "uc8151": 3, "uc_var43": 4, "uc8159": 5, "uc8179": 6, "uc8159_var": 7,
           "bwry": 8, "dualucbwry": 9}
COLOURS = {"BW": 0, "BWR": 1, "BWY": 2, "BWRY": 3}


def crc8(data):
    c = 0
    for x in data:
        c ^= x
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def _block(kind, body):
    return b"O" + kind + b"\x01" + bytes([crc8(body)]) + body


def display_block(controller, driver, colours, xres, yres, hw_type=HW_M3_CUSTOM, direction_right=False, mirror_v=False,
                  mirror_h=False, turns=0, xoff=0, yoff=0, mac_suffix=0xFFFF):
    geom = int(direction_right) | int(mirror_v) << 1 | int(mirror_h) << 2 | (turns & 3) << 4
    body = struct.pack("<BBHHBBBBH", controller, (DRIVERS.get(driver, driver) & 0x0F) | COLOURS.get(colours, colours) << 4,
                       xres, yres, hw_type, geom, xoff & 0xFF, yoff & 0xFF, mac_suffix)
    return _block(b"D", body)


def label_block(model="", type_name=""):
    def ascii_field(s, n):
        b = (s or "").encode("ascii", "replace")[:n]
        return b + b"\x00" * (n - len(b))
    return _block(b"L", ascii_field(model, 10) + ascii_field(type_name, 16) + b"\xff\xff")

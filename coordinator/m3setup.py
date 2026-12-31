# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Setting up a Solum M3 whose infopage was erased (OEPL2_Protocol spec/14, draft; milestone 1: known tag types).

Such a tag can't show a pairing code: its firmware enters setup mode, with a random MAC (SETUP_MAC_PREFIX + 4 bytes),
and asks to join with JOIN_REQ flag SETUP. The coordinator answers only while the user armed "Set up a tag" (10
minutes), the pairing window is open and the user picked that MAC; then it accepts under the fixed, public setup code
(key id 3), at most one new setup tag per 5 minutes. A session the coordinator doesn't hear from for 10 minutes is
forgotten.

The steps, each a SETUP command (op step args) whose result comes back in CHECKIN TLV 0B (op step state progress err):
  label      the user types the MAC on the tag's label: it gives the infopage's id bytes and the tag type (m3types)
  stage      INFO_STAGE the type's infopage template with those id bytes, then TEST_CARD: the tag draws with it
  confirm    the user compares the card with the picture (corners 1-4 clockwise from the top left, UP at the top)
  commit     INFO_COMMIT (crc32): the tag writes it (only erased words, or words that already hold the value)
  selftest   INFO_SELFTEST: the tag reboots on the real infopage and draws the card again
  finish     ABORT (leave setup mode): the session is forgotten; the tag starts with its real MAC, unpaired, and
             pairs like any other tag with the code on its screen
"""
import struct
import time
import urllib.parse
import zlib

import aplink
import m3manual
import m3types
import proto

ARM_S = 600      # "Set up a tag" stays armed this long
RATE_S = 300     # one new setup tag per 5 minutes
QUIET_S = 600    # a session not heard from for this long is forgotten
HEARD_S = 120    # setup tags heard in the last 2 minutes are listed
SETUP_INTERVAL = 3
OPS = {"probe": 0x01, "test_card": 0x03, "blink": 0x04, "watch_pins": 0x06, "stage": 0x07, "commit": 0x08, "selftest": 0x09, "abort": 0x0A}
OP_NAMES = {v: k for k, v in OPS.items()}
STATES = {0: "busy", 1: "done", 2: "failed"}
ERRORS = {0: None, 1: "bad arguments", 2: "the infopage is not blank and differs (erase it with a programmer)",
          3: "checksum mismatch", 4: "writing failed", 5: "the display did not refresh", 6: "nothing staged",
          7: "unknown step", 8: "the infopage does not describe a known display"}


def templates(stype):
    """The UICR dumps of a tag type (m3types.DUMPS), as (index, name)."""
    return [(i, name) for i, (name, hexs) in enumerate(m3types.DUMPS) if m3types.dump_bytes(hexs)[0x16] == stype]


def infopage(template_index, uicr_id):
    """128 bytes: the template's 32, its id bytes replaced by the label's, the rest erased."""
    b = bytearray(m3types.dump_bytes(m3types.DUMPS[template_index][1])) + b"\xff" * 96
    b[0:4] = uicr_id
    return bytes(b)


class SetupWizard:
    def __init__(self, coord, clock=time.time):
        self.c, self.clock = coord, clock
        self.heard = {}          # mac -> {rssi, ap, last, count}
        self.armed_until = 0.0
        self.picked = None
        self.last_accept = 0.0
        self.finished = {}       # real MAC -> when its setup ended (it joins as a new tag)

    # ---- state
    def armed(self):
        return self.clock() < self.armed_until

    def sessions(self):
        return [t for t in self.c.state["tags"].values() if t.get("setup")]

    def view(self):
        now = self.clock()
        heard = [dict(mac=m, ago=int(now - h["last"]), **{k: h[k] for k in ("rssi", "ap", "count")})
                 for m, h in self.heard.items() if now - h["last"] < HEARD_S and m not in self.c.state["tags"]]
        heard.sort(key=lambda h: -(h["rssi"] if h["rssi"] is not None else -128))
        wait = max(0, int(self.last_accept + RATE_S - now)) if self.last_accept else 0
        return {"armed": self.armed(), "remaining": max(0, int(self.armed_until - now)), "picked": self.picked,
                "pairing_open": self.c.pairing.is_open(), "next_accept_in": wait, "heard": heard,
                "sessions": [self.session_view(t) for t in self.sessions()]}

    def session_view(self, t):
        s = t["setup"]
        out = {k: s.get(k) for k in ("phase", "step", "status", "label", "template", "templates", "infopage",
                                     "error", "started", "last_heard")}
        m = s.get("manual")
        if m:
            out["manual"] = {"desc": m["desc"], "cfg": m["cfg"], "family": m3manual.FAMILY[m["cfg"]["family"]]["name"],
                             "tries": m["tries"], "resolutions": m["res"], "history": m["history"][-10:],
                             "pattern": m.get("pattern", 0)}
        if s.get("stock"):
            out["stock"] = s["stock"]
        rep = (t.get("info") or {}).get("setup_report") or {}
        kind = m3manual.busy_kind(rep.get("busy"))
        if kind:
            out["probe"] = kind
        if "pins" in rep:
            out["pins_seen"] = rep["pins"]
        out["watching"], out["blinked"] = bool(s.get("watching")), bool(s.get("blinked"))
        if s.get("manual") and s.get("phase") in ("confirm_selftest", "leaving"):
            out["share_url"] = self.share_url(t)
        out["mac"] = t["mac"]
        out["state"] = t["state"]
        return out

    SHARE_REPO = "https://github.com/OpenEPaperLink/Tag_FW_nRF52811/issues/new"

    def share_url(self, t):
        """A prefilled GitHub issue with what the manual flow found (OEPL2_Protocol spec/14, sharing): opened by the
        user in their browser, nothing is sent from here. Without the MAC: the infopage's id bytes (0-3) and the low
        digit of the MAC suffix are left out."""
        import version
        s = t["setup"]
        m = s["manual"]
        c = m["cfg"]
        f = m3manual.FAMILY[c["family"]]
        lab = (m.get("label") or {})
        model = lab.get("model") or ""
        dec = m3types.decode_model(model) if model else {}
        ip = bytes.fromhex(s["infopage"]) if s.get("infopage") else b""
        stock, _ = self._report(t)
        disp = bytearray(ip[0x50:0x60]) if len(ip) >= 0x60 else bytearray()
        if disp:
            disp[14] &= 0xF0  # the suffix's low digit comes from the MAC's check digit
        rep = (t.get("info") or {}).get("setup_report") or {}
        b, hw = rep.get("busy"), rep.get("hw")
        probe_text = ("%s: pull-up %d, pull-down %d, after reset %d, settled %d after %d ms" % (
            m3manual.busy_kind(b), b["pullup"], b["pulldown"], b["first"], b["settled"], b["ms"])) if b else None
        hw_text = ("flash id %s, %d KB, NFC %s" % (hw["flash_id"], hw["flash_kb"], "%02X" % hw["nfc"] if hw["nfc"] else "none")) if hw else None
        title = "New M3 type: %s %d x %d %s (setup wizard)" % (model or ("type digits " + s["label"]["type_digits"]),
                                                               c["w"], c["h"], c["colours"])
        geo = ", ".join(n for n, on in (("drawn sideways", c.get("dir")), ("mirrored vertically", c.get("mv")),
                                         ("mirrored horizontally", c.get("mh"))) if on) or "as drawn"
        tries = "\n".join("| %d | %s | %s x %s | %s |" % (i + 1, m3manual.FAMILY[h["cfg"]["family"]]["name"], h["cfg"]["w"],
                                                         h["cfg"]["h"], h["seen"]) for i, h in enumerate(m["history"][-20:]))
        body = "\n".join([
            "A Solum M3 that this firmware does not know, set up by hand with the OEPL2 setup wizard (coordinator %s, "
            "tag firmware %04X)." % (version.VERSION, t.get("fw") or 0),
            "",
            "**Please add:** a photo of the tag's test card as the wizard left it, and of its label (you may cover the MAC).",
            "",
            "| | |", "|---|---|",
            "| model code (label) | %s |" % (model or "not given"),
            "| decoded | %s |" % (dec.get("text") or "-"),
            "| type digits (label) | %s |" % s["label"]["type_digits"],
            "| resolution | %d x %d |" % (c["w"], c["h"]),
            "| colours | %s |" % c["colours"],
            "| driver | %s (controller byte %02X, display block driver %d) |" % (
                f["name"], f["controller"], m3types.DRIVERS[f["driver"]]),
            "| geometry | %s, %d quarter turns for pictures |" % (geo, c.get("turns", 0)),
            "| offsets | x %d, y %d |" % (c.get("xoff", 0), c.get("yoff", 0)),
            "| buttons, LED | %s, %s |" % ("yes" if c.get("buttons") else "no", "yes" if c.get("led") else "no"),
            "| BUSY line (PROBE) | %s |" % (probe_text or "not measured"),
            "| flash, NFC | %s |" % (hw_text or "-"),
            "",
            "Factory infopage (bytes 04-1F; 00-03 are part of the MAC, left out): `%s`" % (
                stock[4:].hex(" ").upper() if stock else "erased (the tag had none)"),
            "",
            "Display block written by the wizard (infopage 0x50, low digit of the MAC suffix left out): `%s`" % (
                bytes(disp).hex(" ").upper() if disp else "-"),
            "",
            "Tries:", "", "| # | driver | size | the tag showed |", "|---|---|---|---|", tries,
        ])
        return self.SHARE_REPO + "?" + urllib.parse.urlencode({"title": title, "body": body})

    @staticmethod
    def _report(t):
        """(stock bytes or None, used mask or None) from the tag's SETUP_REPORT: its infopage as it really is."""
        r = (t.get("info") or {}).get("setup_report") or {}
        stock = bytes.fromhex(r["stock"]) if r.get("stock") else None
        if stock and stock == b"\xff" * 32:
            stock = None
        return stock, r.get("used")

    # ---- user actions
    def arm(self, on=True):
        if on:
            self.armed_until = self.clock() + ARM_S
            if not self.c.pairing.is_open():
                self.c.set_pairing(True)
        else:
            self.armed_until, self.picked = 0.0, None
        return self.view()

    def pick(self, mac):
        mac = mac.lower()
        now = self.clock()
        if not self.armed():
            raise ValueError("start 'Set up a tag' first")
        if not self.c.pairing.is_open():
            raise ValueError("the pairing window is closed")
        h = self.heard.get(mac)
        if not h or now - h["last"] > HEARD_S:
            raise ValueError("this setup tag has not been heard in the last 2 minutes")
        if self.last_accept and now - self.last_accept < RATE_S:
            raise ValueError("one new setup tag per 5 minutes: wait %d s" % (self.last_accept + RATE_S - now))
        if mac in self.c.state["tags"]:
            raise ValueError("this tag is already being set up")
        self.picked = mac
        self._accept(mac, h)
        return self.view()

    def _session(self, mac):
        t = self.c.tag(mac.lower())
        if t is None or not t.get("setup"):
            raise KeyError(mac)
        return t

    def label(self, mac, text, manual=False):
        """The MAC on the tag's label: which types it fits, and their infopage templates. A valid MAC of a type
        nobody knows (or manual: the user's choice) goes to the manual flow (describe)."""
        t = self._session(mac)
        chk = m3types.check_label(text)
        if not chk["ok"]:
            raise ValueError(chk.get("error") or "not a valid MAC")
        s = t["setup"]
        stock, used = self._report(t)
        if used is not None and used & 0x20:
            raise ValueError("this tag's infopage already holds something at 0x50-0x5F, where the display block goes: "
                             "only a programmer can erase it")
        s["stock"] = None
        if stock:  # a factory infopage of a type this firmware doesn't know: it stays, the wizard adds its blocks
            if stock[0:4] != bytes.fromhex(chk["uicr_id"]):
                raise ValueError("that MAC isn't this tag's: its infopage says %s" %
                                 m3types.fw_mac(stock[0:4], 0)[:8])
            u = m3types.parse_uicr(stock)
            s["stock"] = {"controller": u["controller"], "colours": {0: "BW", 1: "BWR", 2: "BWY", 3: "BWRY"}.get(
                u["third_color"]), "width": u["xres"], "height": u["yres"], "buttons": u["buttons"],
                "stype": u["stype"], "label_used": bool(used is not None and used & 0xC0)}
        s["label"] = chk
        if manual or not chk["fits"] or stock:
            s["phase"], s["templates"] = "describe", []
            self._send(t, "probe", b"", "setup: measure the display's BUSY line")  # its answer orders the drivers
            self.c._save()
            return self.session_view(t)
        s["templates"] = [{"index": i, "name": n, "stype": f["stype"], "type": f["name"]}
                          for f in chk["fits"] for i, n in templates(f["stype"])]
        s["phase"] = "template"
        self.c._save()
        return self.session_view(t)

    def stage(self, mac, index):
        """Stage the template with the label's id bytes, then have the tag draw the test card with it."""
        t = self._session(mac)
        s = t["setup"]
        if not s.get("label"):
            raise ValueError("enter the MAC on the label first")
        if index not in [x["index"] for x in s.get("templates") or []]:
            raise ValueError("that template does not fit the label's tag type")
        ip = infopage(index, bytes.fromhex(s["label"]["uicr_id"]))
        s["template"], s["infopage"], s["error"] = index, ip.hex(), None
        for off in range(0, 32, 16):  # only the first 32 bytes differ from erased
            self._send(t, "stage", bytes([off]) + ip[off:off + 16], "setup: stage bytes %d-%d" % (off, off + 15))
        self._send(t, "test_card", b"\x00", "setup: draw the test card")
        s["phase"] = "card"
        self.c._save()
        return self.session_view(t)

    def commit(self, mac):
        t = self._session(mac)
        s = t["setup"]
        if s.get("phase") != "confirm_card" or not s.get("infopage"):
            raise ValueError("confirm the test card first")
        crc = zlib.crc32(bytes.fromhex(s["infopage"])) & 0xFFFFFFFF
        self._send(t, "commit", struct.pack("<I", crc), "setup: write the infopage")
        s["phase"], s["error"] = "commit", None
        self.c._save()
        return self.session_view(t)

    def finish(self, mac, abort=False):
        """Leave setup mode (after the self-test, or to give up): the session goes once the tag has the command."""
        t = self._session(mac)
        s = t["setup"]
        if not abort and s.get("phase") != "confirm_selftest":
            raise ValueError("the self-test has to pass first")
        if t["state"] != "paired":  # it never joined: nothing to tell it
            self.c.accepts.pop(t["mac"], None)
            self.c.event(t["mac"], "setup aborted before the tag joined", kind="pair")
            self.c._forget(t)
            return {"mac": t["mac"], "phase": "gone"}
        self._send(t, "abort", b"", "setup: leave setup mode")
        s["phase"] = "leaving" if not abort else "aborting"
        if not abort and s.get("label"):
            self.finished[s["label"]["mac"].lower()] = self.clock()
        self.c._save()
        return self.session_view(t)

    # ---- a type nobody knows (m3manual): describe, then try drivers and sizes with the user's feedback
    def describe(self, mac, d):
        """What the user knows: colours (BW/BWR/BWY/BWRY), resolution or visible size in mm, buttons, LED, the
        model code and a type name (both optional; they go into the label block)."""
        t = self._session(mac)
        s = t["setup"]
        if s.get("phase") not in ("describe", "feedback", "measure", "confirm_manual", "image"):
            raise ValueError("enter the MAC on the label first")
        colours = str(d.get("colours") or "").upper()
        if colours not in m3types.COLOURS:
            raise ValueError("colours: BW, BWR, BWY or BWRY")
        num = lambda k: float(d[k]) if d.get(k) not in (None, "") else None  # noqa: E731
        res = m3manual.resolution_candidates(num("width"), num("height"), num("mm_w"), num("mm_h"))
        if not res:
            raise ValueError("no known panel resolution fits that size: enter the resolution if you know it")
        model = (d.get("model") or "").strip()
        if model:
            dec = m3types.decode_model(model)
            if dec.get("error"):
                raise ValueError(dec["error"])
            model = dec["model"]
        name = (d.get("type_name") or "").strip()
        if len(name) > 16 or any(not 32 <= ord(ch) < 127 for ch in name):
            raise ValueError("the type name: at most 16 plain characters")
        st = s.get("stock") or {}
        if st.get("label_used") and (model or name):
            model, name = "", ""  # the tag has a label block already (write-once)
            note = "the tag has label info already: the model and type name are left as they are"
        else:
            note = None
        w, h = res[0]
        kind = m3manual.busy_kind(((t.get("info") or {}).get("setup_report") or {}).get("busy"))
        cfg = {"family": m3manual.family_order(colours, w, h, st.get("controller"), kind)[0], "w": w, "h": h, "colours": colours,
               "buttons": bool(d.get("buttons")), "led": bool(d.get("led")),
               "suffix": m3manual.mac_suffix(s["label"]["mac"][4:])}
        s["manual"] = {"desc": {k: d.get(k) for k in ("colours", "width", "height", "mm_w", "mm_h", "buttons", "led")},
                       "label": {"model": model, "type_name": name}, "res": res, "ri": 0, "fi": 0, "cfg": cfg,
                       "tries": 0, "history": [], "staged": None}
        s["error"] = None
        self._attempt(t)
        s["error"] = note
        return self.session_view(t)

    def find_buttons(self, mac, seconds=10):
        """WATCH_PINS: the tag watches its button pins while the user presses each button."""
        t = self._session(mac)
        self._send(t, "watch_pins", bytes([max(3, min(30, int(seconds)))]), "setup: watch the button pins")
        t["setup"]["watching"] = True
        return self.session_view(t)

    def flash_led(self, mac):
        """BLINK: three white flashes on the LED's pins, for the user to confirm."""
        t = self._session(mac)
        self._send(t, "blink", bytes([7, 100, 3]), "setup: flash the LED")
        t["setup"]["blinked"] = False
        return self.session_view(t)

    def feedback(self, mac, seen):
        """What the tag showed: nothing, garbage, stripes (sheared, repeated: the width is off), half (one half of
        the screen), card (the test card, in any shape)."""
        t = self._session(mac)
        s = t["setup"]
        if s.get("phase") != "feedback":
            raise ValueError("wait for the tag to draw")
        if seen not in ("nothing", "garbage", "stripes", "half", "card"):
            raise ValueError("seen: nothing, garbage, stripes, half or card")
        s["manual"]["history"].append({"cfg": dict(s["manual"]["cfg"]), "seen": seen})
        if seen == "card":
            self._attempt(t, pattern=1, after="measure")
        else:
            self._next(t, seen)
        self.c._save()
        return self.session_view(t)

    def _next(self, t, seen):
        m = t["setup"]["manual"]
        c = m["cfg"]
        order = m3manual.family_order(c["colours"], c["w"], c["h"], (t["setup"].get("stock") or {}).get("controller"),
                                      m3manual.busy_kind(((t.get("info") or {}).get("setup_report") or {}).get("busy")))
        if seen in ("garbage", "stripes") and not m.get("dir_tried"):
            # a panel drawn sideways (the 2.9", 4.3", 11.6"): with the lines the wrong way the controller gets lines of
            # the wrong length, which shows as noise or stripes, never as a turned card: the other way first
            c["dir"], m["dir_tried"] = not c.get("dir"), True
            self._attempt(t)
            return
        m["dir_tried"] = False
        c["dir"] = False
        if seen == "half" and c["family"] != "ssd_dual":
            c["family"] = "ssd_dual"
        elif seen == "stripes":  # the right controller, another size
            m["ri"] += 1
            if m["ri"] >= len(m["res"]):
                t["setup"]["error"] = "no size of the list worked: enter the resolution if you know it"
                t["setup"]["phase"] = "describe"
                return
            c["w"], c["h"] = m["res"][m["ri"]]
        else:  # nothing or garbage: the next driver
            i = order.index(c["family"]) + 1 if c["family"] in order else 0
            if i >= len(order):
                m["ri"] += 1
                if m["ri"] >= len(m["res"]):
                    t["setup"]["error"] = ("none of this firmware's display drivers showed anything: the type needs "
                                           "a firmware that knows its controller (share what you found)")
                    t["setup"]["phase"] = "describe"
                    return
                c["w"], c["h"] = m["res"][m["ri"]]
                i = 0
            c["family"] = order[i]
        self._attempt(t)

    def measure(self, mac, d):
        """From the ruler card: the last number at the right and bottom and the short ticks after it, the first
        number at the left and top (0: the edge shows), where corner 1 (the top ruler's start) is, mirrored text."""
        t = self._session(mac)
        s = t["setup"]
        if s.get("phase") != "measure":
            raise ValueError("wait for the ruler card")
        c = s["manual"]["cfg"]
        num = lambda k: int(d.get(k) or 0)  # noqa: E731
        right = num("right") + 10 * num("right_ticks")
        bottom = num("bottom") + 10 * num("bottom_ticks")
        if right and right < c["w"] - 10:
            c["w"] = (right + 9) // 8 * 8
        if bottom and bottom < c["h"] - 10:
            c["h"] = bottom
        c["xoff"], c["yoff"] = num("left"), num("top")
        o = m3manual.orient(c, d.get("corner1") or "tl", bool(d.get("mirrored")))
        if o:
            s["manual"]["cfg"] = o
        self._attempt(t, pattern=1 if o else 0, after="measure" if o else "confirm_manual")
        self.c._save()
        return self.session_view(t)

    def confirm_manual(self, mac, good):
        """The tag's own card is right (good): next, a picture from the coordinator, for its rotation. Not right:
        measure again."""
        t = self._session(mac)
        s = t["setup"]
        if s.get("phase") != "confirm_manual":
            raise ValueError("wait for the test card")
        if not good:
            self._attempt(t, pattern=1, after="measure")
        else:
            self._identify_then_image(t)
        self.c._save()
        return self.session_view(t)

    def image_feedback(self, mac, corner):
        """Where the coloured block of the coordinator's test picture showed (tl tr br bl)."""
        t = self._session(mac)
        s = t["setup"]
        if s.get("phase") != "image":
            raise ValueError("wait for the picture")
        if corner not in ("tl", "tr", "br", "bl"):
            raise ValueError("corner: tl, tr, br or bl")
        c = m3manual.image_turns(s["manual"]["cfg"], corner)
        if c is None:  # right: what is staged is what gets written
            s["phase"] = "confirm_card"
        else:
            s["manual"]["cfg"] = c
            self._stage_ip(t)
            self._identify_then_image(t)
        self.c._save()
        return self.session_view(t)

    def _identify_then_image(self, t):
        """IDENTIFY: the tag reports the staged display; the picture follows when the identify is in (on_identify)."""
        self.c._enqueue(t, {"kind": "command", "name": "identify", "label": "setup: identify with the staged display",
                            "bytes": bytes([proto.CMD_IDENTIFY]).hex()})
        t["setup"]["phase"] = "identify"

    def on_identify(self, t):
        s = t["setup"]
        if s.get("phase") != "identify":
            return
        import imaging
        dims, pal = self.c.tag_dims(t), self.c.tag_palette(t)
        q = imaging.render(imaging.test_card(dims, "OEPL2 setup", pal), dims, pal, imaging.options({}))
        import io
        png = io.BytesIO()
        imaging.preview(q).save(png, "PNG")
        self.c.set_image(t["mac"], imaging.to_buffer(q, dims), png.getvalue())
        s["phase"] = "image"

    def _stage_ip(self, t):
        """Stage the infopage of the current settings: only the 16-byte pieces that changed since the last time."""
        s = t["setup"]
        m = s["manual"]
        stock, _ = self._report(t) if s.get("stock") else (None, None)
        ip = m3manual.infopage(bytes.fromhex(s["label"]["uicr_id"]), m["cfg"], m.get("label"), stock)
        old = bytes.fromhex(m["staged"]) if m.get("staged") else b"\xff" * 128
        for off in range(0, 128, 16):
            if ip[off:off + 16] != old[off:off + 16]:
                self._send(t, "stage", bytes([off]) + ip[off:off + 16], "setup: stage bytes %d-%d" % (off, off + 15))
        m["staged"] = s["infopage"] = ip.hex()

    def _attempt(self, t, pattern=0, after="feedback"):
        m = t["setup"]["manual"]
        t["setup"]["error"] = None
        m["tries"] += 1
        m["pattern"], m["after"] = pattern, after
        self._stage_ip(t)
        self._send(t, "test_card", bytes([pattern]), "setup: %s" % ("the ruler card" if pattern else "try " +
                                                                  m3manual.FAMILY[m["cfg"]["family"]]["name"]))
        t["setup"]["phase"] = "attempt"

    # ---- radio events
    def on_join(self, t, mac, link, rssi, lqi, info):
        now = self.clock()
        h = self.heard.setdefault(mac, {"count": 0, "first": now})
        h.update(last=now, rssi=rssi, ap=link.mac[::-1].hex())
        h["count"] += 1
        if t is not None:
            self.c._seen(t, link, rssi, lqi)
        elif self.picked == mac and self.armed() and self.c.pairing.is_open():
            self._accept(mac, h)

    def _accept(self, mac, h):
        c = self.c
        now = self.clock()
        links = c._up_links()
        if not links:
            raise ValueError("no access point is connected")
        t = c.state["tags"][mac] = {"mac": mac, "alias": "Setup tag", "state": "pending", "key": None,
                                     "first_seen": now, "interval": SETUP_INTERVAL, "image_id": 0, "queue": [],
                                     "cmd_seq": 0, "hw": 0,
                                     "setup": {"phase": "joining", "step": 0, "started": now, "last_heard": now}}
        kp = proto.pairing_key(proto.SETUP_CODE, proto.mac_bytes(mac))
        kt = proto.new_key()
        c.accepts[mac] = {"kp": kp, "kt": kt, "until": now + 120, "joins": 0}
        t["last_ctr"] = -1
        for l in links:
            l.send(aplink.M_TAG_DEL, proto.mac_bytes(mac))
            c._push_tag(t, [l], key=kt)
            l.send(aplink.M_JOIN_SET, proto.mac_bytes(mac) + b"\x01" +
                   c._join_frame(t, l, kp, kt, key_id=proto.KEYID_SETUP))
        t["state"] = "accepting"
        self.last_accept = now
        self.picked = None
        self.armed_until = 0.0  # one tag per arming
        c.event(mac, "setup tag accepted (setup code, key id 3)", kind="pair")
        c.bus.publish("tag_new", {"mac": mac})
        c._save()

    def on_checkin(self, t, ci):
        s = t["setup"]
        s["last_heard"] = self.clock()
        if s.get("phase") == "joining":
            s["phase"] = "label"
        m = s.get("manual")
        if m and ci["flags"] & proto.CI_BOOT and s.get("phase") not in ("selftest", "leaving", "aborting"):
            m["staged"] = None  # the tag's staged copy went with the restart: stage everything again
            if s.get("phase") in ("measure", "confirm_manual", "image", "identify", "attempt"):
                s["phase"], s["error"] = "feedback", "the tag restarted: say again what it shows (the test card: try again)"
        st = ci.get("setup")
        if st:
            op = OP_NAMES.get(st["op"], "op %02x" % st["op"])
            state = STATES.get(st["state"], st["state"])
            s["status"] = {"op": op, "step": st["step"], "state": state, "err": ERRORS.get(st["err"], st["err"])}
            if state == "failed" and op == "test_card" and s.get("phase") == "attempt":
                # the panel did not refresh with this driver: the next one, without asking
                s["manual"]["history"].append({"cfg": dict(s["manual"]["cfg"]), "seen": "no refresh (BUSY)"})
                self._next(t, "nothing")
                self.c._save()
                return
            if state == "failed" and op in ("probe", "watch_pins", "blink"):
                s.pop("watching", None)  # firmware without these ops (unknown op): nothing measured
                if op != "probe":
                    s["error"] = "this tag's firmware can't do that yet (0244 and later)"
            elif op == "watch_pins" and state == "done":
                s.pop("watching", None)  # the pins come with the identify that follows
            elif op == "blink" and state == "done":
                s["blinked"] = True
            elif state == "failed":
                s["error"] = "%s: %s" % (op, ERRORS.get(st["err"], "error %d" % st["err"]))
                s["phase"] = {"test_card": "template", "commit": "confirm_card", "selftest": "confirm_card"}.get(op, s["phase"])
            elif state == "done":
                if op == "test_card" and s.get("phase") == "card":
                    s["phase"] = "confirm_card"
                elif op == "test_card" and s.get("phase") == "attempt":
                    s["phase"] = s["manual"].pop("after", "feedback")
                elif op == "commit" and s.get("phase") == "commit":
                    self._send(t, "selftest", b"", "setup: self-test on the written infopage")
                    s["phase"] = "selftest"
                elif op == "selftest":
                    s["phase"] = "confirm_selftest"
        if s.get("phase") in ("leaving", "aborting") and not t.get("queue"):
            self.c.event(t["mac"], "setup ended%s" % (": the tag starts as %s" % s["label"]["mac"]
                                                      if s.get("label") and s["phase"] == "leaving" else ""), kind="pair")
            self.c._forget(t)
            return
        self.c._save()

    def tick(self, now=None):
        now = now or self.clock()
        if self.armed_until and now >= self.armed_until:
            self.armed_until, self.picked = 0.0, None
        for m in [m for m, h in self.heard.items() if now - h["last"] > HEARD_S]:
            del self.heard[m]
        for t in self.sessions():
            if now - (t["setup"].get("last_heard") or 0) > QUIET_S:
                self.c.event(t["mac"], "setup session forgotten: not heard for 10 minutes", kind="pair", level="warn")
                self.c._forget(t)
        for m in [m for m, at in self.finished.items() if now - at > 3600]:
            del self.finished[m]

    def note_for(self, mac):
        """A note for a new tag that just left setup mode (its real MAC)."""
        if mac in self.finished:
            return "Just set up as an M3 (setup wizard): enter the code it shows to pair it."
        return None

    # ---- commands
    def _send(self, t, op, args, label):
        s = t["setup"]
        s["step"] = (s.get("step", 0) + 1) & 0xFF
        item = {"kind": "command", "name": "setup", "label": label, "args": {"op": op, "step": s["step"]},
                "bytes": (bytes([proto.CMD_SETUP, OPS[op], s["step"]]) + args).hex()}
        return self.c._enqueue(t, item)

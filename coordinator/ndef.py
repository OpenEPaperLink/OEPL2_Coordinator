# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""NDEF content for the tags' NFC chips (NTAG I2C): records, messages, and the NDEF area the tag writes from block 1.

Supported record kinds (the common ones phones act on):
  url      {"url"}                                  URI record (with the standard prefix codes)
  text     {"text", "lang"="en"}                    Text record
  contact  {"name", "org", "title", "phone", "email", "url", "address", "note"}   vCard 3.0 (MIME text/vcard)
  wifi     {"ssid", "password", "auth"="wpa2"|"wpa"|"open"|"wpa3"}  Wi-Fi Simple Config credential
  phone    {"number"}                               tel: URI
  email    {"to", "subject", "body"}                mailto: URI
  sms      {"number", "body"}                       sms: URI
  geo      {"lat", "lon", "label"}                  geo: URI
  app      {"package"}                              Android Application Record (opens or installs the app)
A message may hold several records (e.g. a URL plus an app record).
"""
import struct
from urllib.parse import quote

URI_PREFIXES = ["", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:", "ftp://anonymous:anonymous@",
                "ftp://ftp.", "ftps://", "sftp://", "smb://", "nfs://", "ftp://", "dav://", "news:", "telnet://", "imap:",
                "rtsp://", "urn:", "pop:", "sip:", "sips:", "tftp:", "btspp://", "btl2cap://", "btgoep://",
                "tcpobex://", "irdaobex://", "file://", "urn:epc:id:", "urn:epc:tag:", "urn:epc:pat:", "urn:epc:raw:",
                "urn:epc:", "urn:nfc:"]
TNF_WELL_KNOWN, TNF_MIME, TNF_EXTERNAL = 1, 2, 4
MAX_TEXT = 1500


def _record(tnf, rtype, payload, first, last):
    rtype = rtype.encode() if isinstance(rtype, str) else rtype
    sr = len(payload) < 256
    hdr = (0x80 if first else 0) | (0x40 if last else 0) | (0x10 if sr else 0) | tnf
    out = bytes([hdr, len(rtype)])
    out += bytes([len(payload)]) if sr else struct.pack(">I", len(payload))
    return out + rtype + payload


def _uri(uri):
    code = 0
    for i, p in enumerate(URI_PREFIXES):
        if p and uri.startswith(p) and len(p) > len(URI_PREFIXES[code]):
            code = i
    return (TNF_WELL_KNOWN, "U", bytes([code]) + uri[len(URI_PREFIXES[code]):].encode())


def _need(d, key, what=None):
    v = str(d.get(key) or "").strip()
    if not v:
        raise ValueError("%s is required" % (what or key))
    if len(v) > MAX_TEXT:
        raise ValueError("%s is too long" % (what or key))
    return v


def _vcard_escape(s):
    return s.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def _wifi(d):
    ssid = _need(d, "ssid", "the network name").encode()
    auth = (d.get("auth") or "wpa2").lower()
    pw = str(d.get("password") or "").encode()
    if auth != "open" and not 8 <= len(pw) <= 63:
        raise ValueError("a WPA password is 8 to 63 characters")
    auth_type = {"open": 0x0001, "wpa": 0x0002, "wpa2": 0x0020, "wpa3": 0x0020}.get(auth)
    if auth_type is None:
        raise ValueError("auth is open, wpa, wpa2 or wpa3")
    enc = 0x0001 if auth == "open" else 0x0008  # none / AES

    def attr(t, v):
        return struct.pack(">HH", t, len(v)) + v
    cred = (attr(0x1026, b"\x01") + attr(0x1045, ssid) + attr(0x1003, struct.pack(">H", auth_type)) +
            attr(0x100F, struct.pack(">H", enc)) + attr(0x1027, b"" if auth == "open" else pw) +
            attr(0x1020, b"\xff" * 6))
    payload = attr(0x100E, cred)
    return (TNF_MIME, "application/vnd.wfa.wsc", payload)


def record_parts(rec):
    """One record description (dict with "kind") -> (tnf, type, payload)."""
    k = rec.get("kind")
    if k == "url":
        u = _need(rec, "url", "the URL")
        if "://" not in u and not u.startswith(("tel:", "mailto:")):
            u = "https://" + u
        return _uri(u)
    if k == "text":
        lang = (rec.get("lang") or "en").encode()[:8]
        return (TNF_WELL_KNOWN, "T", bytes([len(lang)]) + lang + _need(rec, "text", "the text").encode())
    if k == "phone":
        return _uri("tel:" + _need(rec, "number", "the phone number").replace(" ", ""))
    if k == "email":
        q = [(n, rec.get(n)) for n in ("subject", "body") if rec.get(n)]
        qs = "&".join("%s=%s" % (n, quote(str(v))) for n, v in q)
        return _uri("mailto:" + _need(rec, "to", "the address") + ("?" + qs if qs else ""))
    if k == "sms":
        b = rec.get("body")
        return _uri("sms:" + _need(rec, "number", "the phone number").replace(" ", "") +
                    ("?body=" + quote(str(b)) if b else ""))
    if k == "geo":
        try:
            lat, lon = float(rec.get("lat")), float(rec.get("lon"))
        except (TypeError, ValueError):
            raise ValueError("latitude and longitude are numbers") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("latitude -90..90, longitude -180..180")
        label = rec.get("label")
        return _uri("geo:%.6f,%.6f" % (lat, lon) + ("?q=%.6f,%.6f(%s)" % (lat, lon, quote(str(label))) if label else ""))
    if k == "contact":
        name = _need(rec, "name", "the name")
        lines = ["BEGIN:VCARD", "VERSION:3.0", "FN:" + _vcard_escape(name)]
        parts = name.rsplit(" ", 1)
        lines.append("N:%s;%s;;;" % ((_vcard_escape(parts[1]), _vcard_escape(parts[0])) if len(parts) == 2 else
                                    (_vcard_escape(name), "")))
        for key, tag in (("org", "ORG"), ("title", "TITLE"), ("phone", "TEL"), ("email", "EMAIL"), ("url", "URL"),
                         ("note", "NOTE")):
            if rec.get(key):
                lines.append("%s:%s" % (tag, _vcard_escape(str(rec[key]).strip())))
        if rec.get("address"):
            lines.append("ADR:;;%s;;;;" % _vcard_escape(str(rec["address"]).strip()))
        lines.append("END:VCARD")
        return (TNF_MIME, "text/vcard", ("\r\n".join(lines) + "\r\n").encode())
    if k == "wifi":
        return _wifi(rec)
    if k == "app":
        pkg = _need(rec, "package", "the package name")
        return (TNF_EXTERNAL, "android.com:pkg", pkg.encode())
    raise ValueError("unknown record kind %r" % k)


def message(records):
    """A list of record descriptions -> NDEF message bytes."""
    if not records:
        raise ValueError("no records")
    parts = [record_parts(r) for r in records]
    return b"".join(_record(t, ty, p, i == 0, i == len(parts) - 1) for i, (t, ty, p) in enumerate(parts))


def area(msg):
    """The NDEF area from block 1: NDEF message TLV (03), then the terminator TLV (FE)."""
    n = len(msg)
    ln = bytes([n]) if n < 0xFF else b"\xff" + struct.pack(">H", n)
    return b"\x03" + ln + msg + b"\xfe"


def build(records, capacity=None):
    """records -> (area bytes, message bytes). Raises ValueError if it does not fit capacity (bytes)."""
    m = message(records)
    a = area(m)
    if capacity is not None and len(a) > capacity:
        raise ValueError("the content needs %d bytes, the tag's NFC chip holds %d" % (len(a), capacity))
    return a, m


def describe(records):
    """Short human description for logs and the queue."""
    out = []
    for r in records:
        k = r.get("kind")
        v = {"url": r.get("url"), "text": (r.get("text") or "")[:30], "contact": r.get("name"), "wifi": r.get("ssid"),
             "phone": r.get("number"), "email": r.get("to"), "sms": r.get("number"),
             "geo": "%s,%s" % (r.get("lat"), r.get("lon")), "app": r.get("package")}.get(k)
        out.append("%s %s" % (k, v) if v else str(k))
    return ", ".join(out)

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Per-tag command queue (pure functions on a tag record).

t["queue"] is an ordered list of items. Only the head is "active": it has a command sequence number and is what
the APs hold for the tag (CMD_SET, plus the image data for images). When the tag confirms the head, it is removed
and the next item becomes active. Items:

  {"id", "kind": "command"|"image"|"firmware"|"nfc", "name", "label", "queued", "seq" (None until active),
   "active_since", command: "bytes" (hex), "oneshot"; image/firmware: "image_id", "size", "type", "flags"[, "fw"]}

Confirmation rules (OEPL2_Protocol spec/06-commands.md "Delivery"):
  command  the tag's CHECKIN ackSeq equals the item's seq; one-shot commands (reboot, unpair, set_mac: the tag resets
           right after) count as done once the AP reports it sent them (cmdSeqSent)
  image    the tag reports the image id on screen (CHECKIN imageId, or TLV 06 render done)
  firmware ackSeq equals the seq, or the tag reports the new version
  nfc      ackSeq equals the seq (the result comes in CHECKIN TLV 07)
"""
import os
import struct
import time

import proto

MAX_ITEMS = 16
ONESHOT = ("reboot", "unpair", "set_mac")


def new_id():
    return os.urandom(4).hex()


def migrate(t):
    """Older state files: pending_cmd / pending_image -> queue (keeping their seq: the APs may still hold them)."""
    q = t.setdefault("queue", [])
    pc, pi = t.pop("pending_cmd", None), t.pop("pending_image", None)
    if q:
        return
    now = time.time()
    if pc:
        q.append({"id": new_id(), "kind": "command", "name": pc["name"], "label": pc["name"], "queued": now,
                  "seq": pc["seq"], "active_since": now, "bytes": pc["bytes"], "oneshot": pc["name"] in ONESHOT})
    if pi:
        it = {"id": new_id(), "kind": "firmware" if pi.get("fw") else "image", "queued": pi.get("queued", now),
              "seq": None if pc else pi["seq"], "active_since": None if pc else now, "image_id": pi["id"],
              "size": pi["size"], "type": pi["type"], "flags": pi["flags"]}
        if pi.get("fw"):
            it.update(name="firmware", label="firmware %04x" % pi["fw"]["version"], fw=pi["fw"])
        else:
            it.update(name="image", label="image %d" % pi["id"])
        q.append(it)


def head(t):
    q = t.get("queue") or []
    return q[0] if q else None


def activate(t, now=None):
    """Give the head a sequence number if it has none yet. Returns the head or None."""
    h = head(t)
    if h and h.get("seq") is None:
        t["cmd_seq"] = (t.get("cmd_seq", 0) % 0xFFFF) + 1
        h["seq"] = t["cmd_seq"]
        h["active_since"] = now or time.time()
    return h


def cmd_bytes(t):
    """(command bytes, seq, one-shot flag) for the AP's CMD_SET: the active head, or nothing."""
    h = head(t)
    if not h or h.get("seq") is None:
        return b"", 0, 0
    if h["kind"] == "command":
        return bytes.fromhex(h["bytes"]), h["seq"], 1 if h.get("oneshot") else 0
    # refresh options (refresh.py) follow the IMAGE args, for tags that describe their modes
    return (struct.pack("<BIIBB", proto.CMD_IMAGE, h["image_id"], h["size"], h["type"], h["flags"]) +
            bytes.fromhex(h.get("opts", "")), h["seq"], 0)


def add(t, item, replace=False):
    """Append an item (or, with replace, take the place of the first queued item of the same kind: a newer image
    supersedes one not yet on screen). Returns (item, replaced item or None)."""
    q = t.setdefault("queue", [])
    item.setdefault("id", new_id())
    item.setdefault("queued", time.time())
    item.setdefault("seq", None)
    item.setdefault("active_since", None)
    item.setdefault("label", item.get("name"))
    if replace:
        for i, old in enumerate(q):
            if old["kind"] == item["kind"]:
                q[i] = item
                return item, old
    if item["kind"] == "command":
        for old in q:  # the same command already waiting (not yet sent): don't queue it twice
            if old["kind"] == "command" and old["bytes"] == item["bytes"] and old.get("seq") is None:
                return old, None
    if len(q) >= MAX_ITEMS:
        raise ValueError("the queue for this tag is full (%d items)" % MAX_ITEMS)
    q.append(item)
    return item, None


def remove(t, item_id):
    q = t.get("queue") or []
    for i, it in enumerate(q):
        if it["id"] == item_id:
            return q.pop(i)
    return None


def confirmed(item, ci, sent_seq):
    """Does this check-in (parsed CHECKIN, plus the seq the AP sent in its reply) complete the active item?"""
    if not item or item.get("seq") is None:
        return False
    if item["kind"] == "command":
        return ci["ack_seq"] == item["seq"] or (bool(item.get("oneshot")) and sent_seq == item["seq"])
    if item["kind"] == "firmware":
        # the tag acknowledged it, or it booted into the new version (the ACK can be lost in the reboot). A check-in's
        # fw is carried from the record when the tag didn't send TLV 13, so only a boot with a version the tag didn't
        # run when the item was queued counts: a forced resend of the running version waits for the ACK
        return ci["ack_seq"] == item["seq"] or (
            bool(ci["flags"] & proto.CI_BOOT) and ci["fw"] == item["fw"]["version"]
            and item.get("fw_before") != item["fw"]["version"])
    if item["kind"] == "nfc":
        return ci["ack_seq"] == item["seq"]
    return ci["image_id"] == item["image_id"] or ci.get("render_done") == item["image_id"]


def public(item):
    keep = ("id", "kind", "name", "label", "queued", "seq", "active_since", "image_id", "size", "args")
    d = {k: item[k] for k in keep if k in item}
    d["active"] = item.get("seq") is not None
    if item.get("fw"):
        d["fw"] = item["fw"]
    if item.get("nfc"):
        d["nfc"] = {k: item["nfc"].get(k) for k in ("bytes", "summary")}
    return d

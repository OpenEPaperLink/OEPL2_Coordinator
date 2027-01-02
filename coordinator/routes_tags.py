# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Tags: list/detail, settings, pairing (code, window), commands and queue, images (upload, live preview, send),
firmware (docs/api.md "Tags")."""
import io
import os
import secrets
import time

from aiohttp import web
from PIL import Image, UnidentifiedImageError

import debugbundle
import imaging
import ndef
import segments
import proto
from webapp import blocking, body_json, err, ok

UPLOAD_TTL = 1800
UPLOAD_MAX = 16
UPLOAD_PIXELS = 2048  # uploads are kept at most this big (longest side): plenty for any tag


def _decode(raw):
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise ValueError("cannot read this image: %s" % e) from None
    img = imaging._flatten(img)
    if max(img.size) > UPLOAD_PIXELS:
        img.thumbnail((UPLOAD_PIXELS, UPLOAD_PIXELS), Image.LANCZOS)
    return img


def setup(app, ctx):
    c = ctx.coord
    r = web.RouteTableDef()

    def tag_or_404(req):
        t = c.tag(req.match_info["mac"])
        if t is None:
            raise web.HTTPNotFound(text='{"error": "no such tag"}', content_type="application/json")
        return t

    def drawable(t):
        if t.get("hw") not in proto.HW_TYPES and "width" not in (t.get("info") or {}):
            raise ValueError("unknown display type: the tag hasn't identified itself yet")

    def view(mac):
        with c.lock:
            t = c.tag(mac)
            return c.tag_view(t) if t else None

    @r.get("/api/tags")
    async def tags(req):
        with c.lock:
            return web.json_response([c.tag_view(t) for t in c.state["tags"].values()])

    @r.get("/api/tags/{mac}")
    async def tag(req):
        tag_or_404(req)
        return web.json_response(view(req.match_info["mac"]))

    async def _settings(req):
        t = tag_or_404(req)
        b = await body_json(req)
        try:
            if "alias" in b:
                c.set_alias(t["mac"], str(b["alias"]))
            if "interval" in b:
                c.set_interval(t["mac"], int(b["interval"]))
            if any(k in b for k in ("refresh", "clear_after", "clean_every_h")):
                c.set_refresh(t["mac"], choice=b.get("refresh"), clear_after=b.get("clear_after"),
                              clean_every_h=b.get("clean_every_h"))
            if "battery_type" in b or "battery_capacity_mah" in b:
                c.set_battery(t["mac"], b.get("battery_type"), b.get("battery_capacity_mah"),
                              "battery_capacity_mah" in b)
        except (TypeError, ValueError) as e:
            return err(str(e))
        return ok(tag=view(t["mac"]))

    r.patch("/api/tags/{mac}")(_settings)
    r.post("/api/tags/{mac}/settings")(_settings)  # older UI / scripts

    @r.post("/api/tags/{mac}/code")
    async def code(req):
        t = tag_or_404(req)
        b = await body_json(req)
        try:
            await blocking(c.enter_code, t["mac"], b.get("code", ""), b.get("model") or None, b.get("type_name") or None)
        except (ValueError, KeyError) as e:
            return err(str(e))
        return ok()

    @r.post("/api/tags/{mac}/command")
    async def command(req):
        t = tag_or_404(req)
        b = await body_json(req)
        cmd = b.get("cmd")
        if cmd == "label":
            try:
                return ok(label=await blocking(c.set_label, t["mac"], str(b.get("model") or ""), str(b.get("type_name") or "")))
            except ValueError as e:
                return err(str(e))
        if cmd not in ("unpair", "reboot", "forget", "cancel_image", "identify", "scan", "set_mac", "rf_wake", "redraw", "measure", "clean", "led", "storage", "boot_update", "use_ap", "diag"):
            return err("unknown command")
        try:
            item = c.command(t["mac"], cmd, {k: b[k] for k in ("mac", "on", "icons", "flashes", "seconds", "until_press", "forget_after", "ap", "seconds", "test_halt")
                                              if k in b})
        except (ValueError, KeyError) as e:
            return err(e.args[0] if e.args else str(e))
        return ok(item=item and {k: item[k] for k in ("id", "name", "label")})

    @r.post("/api/tags/{mac}/led")
    async def led_pattern(req):
        """{flashes: [{r, g, b, on_ms, pause_ms}], seconds: n | null, until_press}: an LED pattern; flashes [] = off."""
        t = tag_or_404(req)
        b = await body_json(req)
        try:
            item = c.command(t["mac"], "led", {k: b[k] for k in ("flashes", "seconds", "until_press") if k in b})
        except (ValueError, KeyError) as e:
            return err(e.args[0] if e.args else str(e))
        return ok(item={k: item[k] for k in ("id", "name", "label")}, tag=view(t["mac"]))

    @r.post("/api/tags/{mac}/segments")
    async def segments_send(req):
        """{groups: [text per row] | {row: text}, icons: [name], inverted}: what a segmented tag shows (queued)."""
        t = tag_or_404(req)
        b = await body_json(req)
        try:
            item = c.command(t["mac"], "segments", {k: b[k] for k in ("groups", "icons", "inverted") if k in b})
        except (ValueError, KeyError, TypeError) as e:
            return err(e.args[0] if e.args else str(e))
        return ok(item={k: item[k] for k in ("id", "name", "label")}, tag=view(t["mac"]))

    @r.post("/api/tags/{mac}/segments/preview")
    async def segments_preview(req):
        """The same body: {digits: [a..g bits per digit], mask: icon bits}, or {error} while the text doesn't fit."""
        t = tag_or_404(req)
        b = await body_json(req)
        lay = (t.get("info") or {}).get("segments")
        if not lay:
            return err("this tag has no segmented display")
        try:
            keep, digits, mask = segments.normalise(lay, {k: b[k] for k in ("groups", "icons", "inverted") if k in b})
        except (ValueError, TypeError) as e:
            return ok(error=str(e))
        return ok(digits=digits, mask=mask, label=segments.label(keep))

    @r.get("/api/tags/{mac}/debug-bundle")
    async def bundle(req):
        """One tag's debug bundle (debugbundle.py), for a bug report: no keys."""
        t = tag_or_404(req)
        data = await blocking(debugbundle.build, c, t["mac"])
        return web.Response(body=data, content_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="%s"' % debugbundle.filename(t["mac"])})

    @r.get("/api/tags/{mac}/queue")
    async def queue(req):
        tag_or_404(req)
        return web.json_response(view(req.match_info["mac"])["queue"])

    @r.delete("/api/tags/{mac}/queue/{item}")
    async def cancel(req):
        t = tag_or_404(req)
        try:
            c.cancel_item(t["mac"], req.match_info["item"])
        except KeyError:
            return err("no such queue item", 404)
        return ok()

    @r.get("/api/pairing")
    async def pairing(req):
        return web.json_response(c.pairing.view())

    @r.post("/api/pairing")
    async def set_pairing(req):
        b = await body_json(req)
        secs = b.get("seconds")
        try:
            secs = max(10, min(3600, int(secs))) if secs else None
        except (TypeError, ValueError):
            return err("seconds must be a number")
        return web.json_response(c.set_pairing(bool(b.get("open")), secs))

    # ---- images
    def _gc_uploads():
        now = time.time()
        for k in [k for k, u in ctx.uploads.items() if now - u["t"] > UPLOAD_TTL]:
            del ctx.uploads[k]
        while len(ctx.uploads) >= UPLOAD_MAX:
            del ctx.uploads[min(ctx.uploads, key=lambda k: ctx.uploads[k]["t"])]

    @r.post("/api/uploads")
    async def upload(req):
        """Keep a picture for previews and sending: -> {token}. Multipart field "file", or the raw image as body."""
        if req.content_type.startswith("multipart/"):
            raw = None
            async for part in await req.multipart():
                if part.name == "file":
                    raw = await part.read()
        else:
            raw = await req.read()
        if not raw:
            return err("no image")
        try:
            img = await blocking(_decode, raw)
        except ValueError as e:
            return err(str(e))
        _gc_uploads()
        token = secrets.token_urlsafe(12)
        ctx.uploads[token] = {"img": img, "t": time.time(), "user": req["user"]}
        return web.json_response({"token": token, "width": img.width, "height": img.height})

    def _source(t, b, raw=None):
        if b.get("testcard") not in (None, "", "0", False):
            return imaging.test_card(c.tag_dims(t), t.get("alias") or "OEPL2", c.tag_palette(t))
        if raw is not None:
            return _decode(raw)
        u = ctx.uploads.get(b.get("token") or "")
        if not u:
            raise ValueError("upload expired: choose the picture again")
        u["t"] = time.time()
        return u["img"]

    def _render(t, b, raw=None):
        drawable(t)
        opts = imaging.options(b.get("options") if isinstance(b.get("options"), dict) else b)
        return imaging.render(_source(t, b, raw), c.tag_dims(t), c.tag_palette(t), opts)

    @r.post("/api/tags/{mac}/preview")
    async def preview(req):
        """Exactly what the tag would show, as PNG at the tag's resolution. Nothing is queued."""
        t = tag_or_404(req)
        b = await body_json(req)

        def run():
            q = _render(t, b)
            png = io.BytesIO()
            imaging.preview(q).save(png, "PNG")
            return png.getvalue()
        try:
            png = await blocking(run)
        except ValueError as e:
            return err(str(e))
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "no-store"})

    @r.post("/api/tags/{mac}/image")
    async def image(req):
        """Render and queue an image. JSON {token | testcard, options..., encrypt, compress, nodraw}, or multipart
        with "file" and the same fields (older scripts)."""
        t = tag_or_404(req)
        raw = None
        if req.content_type.startswith("multipart/"):
            b = {}
            async for part in await req.multipart():
                if part.name == "file":
                    raw = await part.read()
                else:
                    b[part.name] = (await part.read()).decode()
            if raw is None and not b.get("testcard") and not b.get("token"):
                return err("no image")
        else:
            b = await body_json(req)

        def run():
            q = _render(t, b, raw)
            buf = imaging.to_buffer(q, c.tag_dims(t))
            png = io.BytesIO()
            imaging.preview(q).save(png, "PNG")
            flag = lambda k, d: str(b.get(k, d)) in ("1", "True", "true")
            return c.set_image(t["mac"], buf, png.getvalue(), encrypt=flag("encrypt", "0"),
                               compress=flag("compress", "1"), no_draw=flag("nodraw", "0"),
                               refresh_choice=b.get("refresh") or None)
        try:
            iid = await blocking(run)
        except ValueError as e:
            return err(str(e))
        return ok(image_id=iid, tag=view(t["mac"]))

    @r.get("/api/images/{iid}.png")
    async def image_png(req):
        try:
            iid = int(req.match_info["iid"])
        except ValueError:
            raise web.HTTPNotFound()
        p = os.path.join(c.imgdir, "%d.png" % iid)
        if not os.path.exists(p):
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Cache-Control": "private, max-age=86400"})

    @r.post("/api/tags/{mac}/nfc")
    async def nfc(req):
        """{records: [{kind: url|text|contact|wifi|phone|email|sms|geo|app, ...}]} (ndef.py)."""
        t = tag_or_404(req)
        b = await body_json(req)
        try:
            return ok(**c.set_nfc(t["mac"], b.get("records") or []))
        except (ValueError, KeyError, TypeError) as e:
            return err(str(e))

    @r.post("/api/tags/{mac}/nfc/preview")
    async def nfc_preview(req):
        """Size check without queueing: {bytes, capacity}."""
        t = tag_or_404(req)
        b = await body_json(req)
        cap = ((t.get("info") or {}).get("nfc") or {}).get("ndef_bytes", 864)
        try:
            area, _ = ndef.build(b.get("records") or [])
        except (ValueError, TypeError) as e:  # incomplete while the user types: not an HTTP error
            return ok(error=str(e), bytes=None, capacity=cap, fits=False)
        return ok(bytes=len(area), capacity=cap, fits=len(area) <= cap)

    @r.post("/api/tags/{mac}/firmware")
    async def firmware(req):
        """A firmware update: a file (multipart "file", "force"), or a library file (JSON {id, force})."""
        t = tag_or_404(req)
        blob, force, fid = None, False, None
        if req.content_type == "application/json":
            b = await body_json(req)
            fid, force = str(b.get("id") or ""), bool(b.get("force"))
            if not fid:
                return err("give the id of a file in the tag firmware library")
        else:
            async for part in await req.multipart():
                if part.name == "file":
                    blob = await part.read()
                elif part.name == "force":
                    force = (await part.read()).decode() == "1"
            if not blob:
                return err("no firmware file")
        try:
            fw = c.set_firmware_file(t["mac"], fid, force) if fid else c.set_firmware(t["mac"], blob, force)
        except KeyError:
            return err("no such file in the tag firmware library", 404)
        except ValueError as e:
            return err(str(e))
        return ok(**fw)

    # ---- the tag firmware library (tagfirmware.py); checking the sources: POST /api/aps/firmware/fetch
    @r.get("/api/firmware/tag")
    async def tag_fw(req):
        return web.json_response(await blocking(c.tag_fw_library))

    @r.post("/api/firmware/tag")
    async def tag_fw_upload(req):
        name, blob = "firmware.bin", None
        async for part in await req.multipart():
            if part.name == "file":
                name = part.filename or name
                blob = await part.read()
        if not blob:
            return err("no firmware file")
        try:
            e = c.tagfw.add(blob, name)
        except ValueError as ex:
            return err(str(ex))
        return ok(file={k: v for k, v in e.items() if k != "path"})

    @r.delete("/api/firmware")
    async def fw_delete_all(req):  # Settings: remove all firmware (AP and tag), local builds and migrations' files stay
        removed, kept = await blocking(c.remove_all_firmware)
        return ok(removed=removed, kept=kept)

    @r.post("/api/firmware/tag/cleanup")
    async def tag_fw_cleanup(req):
        """Keep the newest per build (and the newest from the release sources); remove the rest."""
        return ok(removed=await blocking(c.cleanup_firmware, "tag"))

    @r.delete("/api/firmware/tag/{fid}")
    async def tag_fw_delete(req):
        try:
            c.tagfw.remove(req.match_info["fid"])
        except KeyError:
            return err("no such file", 404)
        return ok()

    @r.put("/api/firmware/domains")
    async def fw_domain(req):
        """{domain, allowed}: allow (or stop allowing) firmware from a tag's own URL on this domain."""
        b = await body_json(req)
        try:
            return ok(domains=c.set_fw_domain(b.get("domain"), bool(b.get("allowed", True))))
        except ValueError as e:
            return err(str(e))

    @r.put("/api/firmware/auto_check")
    async def fw_auto(req):
        b = await body_json(req)
        return ok(auto_check=c.set_fw_auto_check(b.get("on", True)))

    app.add_routes(r)

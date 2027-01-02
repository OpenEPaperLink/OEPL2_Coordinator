# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Access points: list, USB candidates, add (USB provisioning or manual path), rename / move / RF switch, remove,
firmware (library, sources, update over the link, USB flashing), pacing override for benchmarks
(docs/api.md "Access points")."""
import time

from aiohttp import web

import aplink
import oepl1ap
from webapp import blocking, body_json, err, ok


def setup(app, ctx):
    c = ctx.coord
    r = web.RouteTableDef()

    def aps():
        with c.lock:
            return [c.ap_view(m, l) for m, l in c.links.items()]

    @r.get("/api/aps")
    async def list_aps(req):
        return web.json_response(aps())

    @r.get("/api/aps/candidates")
    async def candidates(req):
        return web.json_response(await blocking(c.ap_candidates))

    @r.post("/api/aps/probe")
    async def probe(req):
        """{target}: what the AP there says before a session: mac, has_psk, claimable, fw, chip."""
        b = await body_json(req)
        try:
            return ok(ap=await blocking(c.probe_ap, str(b.get("target") or "")))
        except Exception as e:  # noqa: BLE001
            return err(str(e))

    @r.post("/api/aps")
    async def add(req):
        """{port, name}: provision a USB AP found by /candidates. {target, psk?, name, claim?}: add by path; claim =
        set the link key over that link by key exchange (an AP without a key, within 10 minutes of power-on)."""
        b = await body_json(req)
        try:
            if b.get("port"):
                res = await blocking(c.add_ap, b["port"], str(b.get("name", "")))
            elif b.get("target"):
                res = await blocking(c.add_ap_manual, b["target"], str(b.get("psk") or ""), str(b.get("name", "")),
                                     bool(b.get("claim")))
            else:
                return err("give port (USB provisioning) or target (serial path or socket://host:port)")
        except Exception as e:  # noqa: BLE001 - report to the UI (serial/socket errors, timeouts, validation)
            return err(str(e))
        return ok(**res)

    # ---- an AP by its IP address: what it is; moving an OEPL1 AP (S3+C6) to OEPL2 (oepl1ap.py)
    @r.post("/api/aps/ip-probe")
    async def ip_probe(req):
        """{ip}: {kind: oepl1 | bridge | none, ...}."""
        b = await body_json(req)
        try:
            return ok(probe=await blocking(oepl1ap.probe, b.get("ip")))
        except ValueError as e:
            return err(str(e))

    @r.post("/api/aps/oepl1-migrate")
    async def migrate(req):
        """{ip, name?}: move the OEPL1 AP there to OEPL2; progress in GET /api/aps/oepl1-migrate."""
        b = await body_json(req)
        try:
            return ok(job=await blocking(c.migrator.start, oepl1ap.clean_ip(b.get("ip")), str(b.get("name") or "")))
        except ValueError as e:
            return err(str(e))

    @r.get("/api/aps/oepl1-migrate")
    async def migrations(req):
        return web.json_response(c.migrator.view())

    @r.post("/api/aps/{mac}/bridge-update")
    async def bridge_update(req):
        """Update the S3 firmware of an S3+C6 AP (the newest for its board in the library); progress in the AP's
        bridge_job."""
        try:
            return ok(job=await blocking(c.migrator.bridge_update, req.match_info["mac"]))
        except ValueError as e:
            return err(str(e))

    @r.get("/api/aps/oepl1-found")
    async def oepl1_found(req):
        """OEPL1 APs on the network (found at startup and every 30 minutes): {scanned_at, scanning, error, aps:
        [{ip, alias, channel, tags, radio_version, probe: (as ip-probe), job: (a move, as oepl1-migrate) | null}]}."""
        return web.json_response(c.migrator.found_view())

    @r.post("/api/aps/oepl1-found/scan")
    async def oepl1_found_scan(req):
        """Look again now (about 3 s, plus asking each AP found)."""
        return web.json_response(await blocking(c.migrator.scan))

    @r.get("/migrate/{token}.bin")
    async def migrate_download(req):
        """The OEPL2 S3 firmware for an OEPL1 AP being moved: outside /api (the AP has no login), found only by its
        one-time token, and only from the AP's own address."""
        d = c.migrator.download(req.match_info["token"])
        if d and req.remote != d["ip"]:
            d["wrong_from"] = req.remote  # (the move says so: a NAT or proxy between the AP and this computer)
        if not d or req.remote != d["ip"]:
            raise web.HTTPNotFound()
        d.setdefault("asked", time.time())
        blob = d["blob"]
        resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(blob))})
        await resp.prepare(req)
        for i in range(0, len(blob), 16384):
            await resp.write(blob[i:i + 16384])
            d["sent"] = min(len(blob), i + 16384)
        await resp.write_eof()
        d["done"] = True
        return resp

    # ---- AP firmware: library, release sources, update over the link, flashing over USB (docs/api.md)
    @r.get("/api/aps/firmware")
    async def firmware(req):
        return web.json_response(await blocking(c.ap_firmware))

    @r.post("/api/aps/firmware/fetch")
    async def fw_fetch(req):
        try:
            return ok(report=await blocking(c.fetch_firmware))
        except Exception as e:  # noqa: BLE001
            return err(str(e))

    @r.put("/api/aps/firmware/sources")
    async def fw_sources(req):
        b = await body_json(req)
        try:
            return ok(sources=c.set_fw_sources(b.get("sources") or []))
        except ValueError as e:
            return err(str(e))

    @r.post("/api/aps/firmware/upload")
    async def fw_upload(req):
        name, blob = "firmware.bin", None
        async for part in await req.multipart():
            if part.name == "file":
                name = part.filename or name
                blob = await part.read()
        if not blob:
            return err("no firmware file")
        try:
            return ok(file=c.fwlib.add_upload(name, blob))
        except ValueError as e:
            return err(str(e))

    @r.post("/api/aps/firmware/cleanup")
    async def ap_fw_cleanup(req):
        """Keep the newest per chip, link and kind (app and full image apart); remove older downloads and uploads."""
        return ok(removed=await blocking(c.cleanup_firmware, "ap"))

    @r.delete("/api/aps/firmware/{fid}")
    async def fw_delete(req):
        try:
            c.fwlib.remove(req.match_info["fid"])
        except KeyError:
            return err("no such downloaded or uploaded file", 404)
        return ok()

    @r.get("/api/usb")
    async def usb(req):
        return web.json_response(await blocking(c.usb_devices))

    @r.post("/api/usb/flash")
    async def usb_flash(req):
        """{port, file, name?}: write a full image to an Espressif USB device, then provision it as an AP."""
        b = await body_json(req)
        try:
            st = c.usb_flash(str(b.get("port") or ""), str(b.get("file") or ""), str(b.get("name") or ""))
        except KeyError:
            return err("no such firmware file", 404)
        except ValueError as e:
            return err(str(e))
        return ok(flash=st)

    @r.post("/api/aps/{mac}/update")
    async def update(req):
        """{file}: update the AP's firmware over its link (AP fw 0303+)."""
        b = await body_json(req)
        try:
            st = await blocking(c.ap_update_file, req.match_info["mac"], str(b.get("file") or ""))
        except KeyError:
            return err("no such firmware file", 404)
        except ValueError as e:
            return err(str(e))
        return ok(ota=st)

    @r.get("/api/aps/{mac}/stats")
    async def stats(req):
        return web.json_response(c.ap_stats.get(req.match_info["mac"]) or {})

    @r.patch("/api/aps/{mac}")
    async def change(req):
        b = await body_json(req)
        try:
            c.set_ap(req.match_info["mac"], alias=b.get("alias"), rf_enabled=b.get("rf_enabled"),
                     target=b.get("target"), tx_power=b.get("tx_power"), channel=b.get("channel"),
                     paused=b.get("paused"), share=bool(b.get("share")))
        except KeyError:
            return err("no such AP", 404)
        except ValueError as e:
            return err(str(e))
        return ok()

    @r.get("/api/aps/{mac}/scan")
    async def scan_get(req):
        return web.json_response(c.scan_view(req.match_info["mac"]))

    @r.post("/api/aps/{mac}/scan")
    async def scan_start(req):
        """{channels?: [11..26], per_channel_ms?, apply?}: measure channels (AP fw 030D+); apply = switch to the
        quietest free channel afterwards (only while the AP has no tags and its channel isn't set by hand)."""
        b = await body_json(req)
        try:
            return ok(scan=c.start_scan(req.match_info["mac"], b.get("channels"), b.get("per_channel_ms"),
                                        bool(b.get("apply"))))
        except ValueError as e:
            return err(str(e))

    @r.delete("/api/aps/{mac}/scan")
    async def scan_stop(req):
        return ok(scan=c.stop_scan(req.match_info["mac"]))

    @r.delete("/api/aps/{mac}")
    async def remove(req):
        """?release=1: release it first (spec/12), so another coordinator can claim it; nothing is removed when that
        fails."""
        if req.query.get("release") in ("1", "true"):
            try:
                await blocking(c.release_ap, req.match_info["mac"])
            except ValueError as e:
                return err(str(e))
            return ok(released=True)
        c.remove_ap(req.match_info["mac"])
        return ok()

    @r.post("/api/aps/{mac}/pace")
    async def pace(req):  # benchmarks: override tags' gapQ / ack (null = the tag's own)
        b = await body_json(req)
        link = c.links.get(req.match_info["mac"])
        if not link or not link.up:
            return err("AP not connected", 404)
        g, a = b.get("gapq"), b.get("ack")
        link.send(aplink.M_PACE, bytes([0xFF if g is None else int(g), 0xFF if a is None else int(a)]))
        return ok()

    app.add_routes(r)

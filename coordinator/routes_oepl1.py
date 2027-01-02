# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""OEPL1 bridge (oepl1.py): show OEPL1 tags or not, migrate one to OEPL2 (optionally a chosen build), cancel, remove from the list. Removable with oepl1.py."""
from aiohttp import web

from webapp import blocking, body_json, err, ok


def setup(app, ctx):
    c = ctx.coord
    r = web.RouteTableDef()

    @r.get("/api/oepl1")
    async def get_(req):
        with c.lock:
            return web.json_response({"enabled": c.oepl1.enabled, "tags": c.oepl1.view()})

    @r.put("/api/oepl1")
    async def put_(req):
        b = await body_json(req)
        if b.get("enabled") and not c.oepl1_compat:
            return err("OEPL1 compatibility is off (Settings)")
        with c.lock:
            c.oepl1.set_enabled(bool(b.get("enabled")))
            return ok(enabled=c.oepl1.enabled)

    @r.post("/api/oepl1/{mac}/migrate")
    async def migrate(req):
        b = await body_json(req) if req.can_read_body else {}
        if not c.oepl1_compat:
            return err("OEPL1 compatibility is off (Settings)")
        try:
            with c.lock:
                return ok(migration=c.oepl1.migrate(req.match_info["mac"], b.get("build") or None))
        except (ValueError, KeyError, OSError) as e:
            return err(str(e))

    @r.delete("/api/oepl1/{mac}/migrate")
    async def cancel(req):
        try:
            with c.lock:
                c.oepl1.cancel(req.match_info["mac"])
        except KeyError:
            return err("no migration for this tag", 404)
        return ok()

    @r.delete("/api/oepl1/{mac}")
    async def remove(req):
        try:
            with c.lock:
                c.oepl1.remove(req.match_info["mac"])
        except KeyError:
            return err("unknown OEPL1 tag", 404)
        except ValueError as e:
            return err(str(e))
        return ok()

    @r.delete("/api/oepl1")
    async def clear(req):
        with c.lock:
            return ok(removed=c.oepl1.remove())

    app.add_routes(r)

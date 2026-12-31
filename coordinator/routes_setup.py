# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The M3 setup wizard (m3setup.py): arm, pick a setup tag, then label, template, commit, finish or abort."""
from aiohttp import web

from webapp import body_json, err, ok


def setup(app, ctx):
    c = ctx.coord
    r = web.RouteTableDef()

    def run(fn, *a, **kw):
        try:
            with c.lock:
                return ok(**fn(*a, **kw))
        except KeyError:
            return err("no setup session for this tag", 404)
        except ValueError as e:
            return err(str(e))

    @r.get("/api/setup")
    async def view(req):
        with c.lock:
            return web.json_response(c.setup.view())

    @r.post("/api/setup/arm")
    async def arm(req):
        b = await body_json(req) if req.can_read_body else {}
        return run(lambda: c.setup.arm(b.get("on", True)))

    @r.post("/api/setup/pick")
    async def pick(req):
        b = await body_json(req)
        return run(lambda: c.setup.pick(str(b.get("mac") or "")))

    @r.post("/api/setup/{mac}/label")
    async def label(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.label(req.match_info["mac"], str(b.get("label") or ""), bool(b.get("manual")))})

    @r.post("/api/setup/{mac}/buttons")
    async def buttons(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.find_buttons(req.match_info["mac"], b.get("seconds") or 10)})

    @r.post("/api/setup/{mac}/blink")
    async def blink(req):
        return run(lambda: {"session": c.setup.flash_led(req.match_info["mac"])})

    @r.post("/api/setup/{mac}/describe")
    async def describe(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.describe(req.match_info["mac"], b)})

    @r.post("/api/setup/{mac}/feedback")
    async def feedback(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.feedback(req.match_info["mac"], str(b.get("seen") or ""))})

    @r.post("/api/setup/{mac}/measure")
    async def measure(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.measure(req.match_info["mac"], b)})

    @r.post("/api/setup/{mac}/confirm")
    async def confirm(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.confirm_manual(req.match_info["mac"], bool(b.get("good")))})

    @r.post("/api/setup/{mac}/image")
    async def image(req):
        b = await body_json(req)
        return run(lambda: {"session": c.setup.image_feedback(req.match_info["mac"], str(b.get("corner") or ""))})

    @r.post("/api/setup/{mac}/stage")
    async def stage(req):
        b = await body_json(req)
        try:
            idx = int(b.get("template"))
        except (TypeError, ValueError):
            return err("template: the index of one of the session's templates")
        return run(lambda: {"session": c.setup.stage(req.match_info["mac"], idx)})

    @r.post("/api/setup/{mac}/commit")
    async def commit(req):
        return run(lambda: {"session": c.setup.commit(req.match_info["mac"])})

    @r.post("/api/setup/{mac}/finish")
    async def finish(req):
        return run(lambda: {"session": c.setup.finish(req.match_info["mac"])})

    @r.post("/api/setup/{mac}/abort")
    async def abort(req):
        return run(lambda: {"session": c.setup.finish(req.match_info["mac"], abort=True)})

    app.add_routes(r)

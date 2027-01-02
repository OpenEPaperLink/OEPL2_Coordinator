# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The web application: authentication middleware, security headers, static UI, and the API route modules
(routes_auth, routes_tags, routes_aps, routes_system). See docs/api.md."""
import asyncio
import json
import os

from aiohttp import web

import auth as authmod

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
PUBLIC = {"/api/auth/status", "/api/auth/login", "/api/auth/setup"}
CSP = ("default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def err(msg, status=400):
    return web.json_response({"error": msg}, status=status)


def ok(**kw):
    return web.json_response(dict(ok=True, **kw))


async def body_json(req):
    try:
        b = await req.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise web.HTTPBadRequest(text=json.dumps({"error": "the body must be JSON"}), content_type="application/json")
    if not isinstance(b, dict):
        raise web.HTTPBadRequest(text=json.dumps({"error": "the body must be a JSON object"}),
                                 content_type="application/json")
    return b


def blocking(fn, *a):
    return asyncio.get_running_loop().run_in_executor(None, fn, *a)


class Ctx:
    """What the route modules share."""

    def __init__(self, coord, auth, bus):
        self.coord, self.auth, self.bus = coord, auth, bus
        self.uploads = {}


def identify(auth, req):
    """-> (user, via) from a bearer API key or the session cookie; (None, None) if neither is valid."""
    return identify_rights(auth, req)[:2]


def identify_rights(auth, req):
    """-> (user, via, rights): rights None is full access (a session, or a key without rights)."""
    h = req.headers.get("Authorization", "")
    if h[:7].lower() == "bearer ":
        k = auth.key_info(h[7:].strip())
        return (k[0], "bearer", k[1]) if k else (None, None, None)
    u = auth.session_user(req.cookies.get(authmod.COOKIE))
    return (u, "cookie", None) if u else (None, None, None)


def cut_snapshot(s, rights):
    """A snapshot with only what a key with these rights may see (None: all of it)."""
    if rights is None:
        return s
    return {k: v for k, v in s.items()
            if k in ("coordinator", "channel", "now") or authmod.SNAPSHOT_RIGHTS.get(k) in rights}


def make_middlewares(ctx):
    @web.middleware
    async def security(req, handler):
        try:
            resp = await handler(req)
        except web.HTTPException as e:
            resp = e
        if not resp.prepared:
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("X-Frame-Options", "DENY")
            resp.headers.setdefault("Referrer-Policy", "same-origin")
            resp.headers.setdefault("Content-Security-Policy", CSP)
            if req.path.startswith("/api/") or req.path == "/" or req.path.endswith((".js", ".css", ".html")):
                resp.headers.setdefault("Cache-Control", "no-cache")
        if isinstance(resp, web.HTTPException):
            raise resp
        return resp

    @web.middleware
    async def authenticate(req, handler):
        if not req.path.startswith("/api/"):
            return await handler(req)
        if req.path in PUBLIC:
            if not authmod.csrf_ok(req.method, req.headers, "cookie"):
                return err("missing %s header (CSRF protection)" % authmod.CSRF_HEADER, 403)
            return await handler(req)
        user, via, rights = identify_rights(ctx.auth, req)
        if not user:
            return err("not logged in", 401)
        if not authmod.csrf_ok(req.method, req.headers, via):
            return err("missing %s header or wrong Origin (CSRF protection)" % authmod.CSRF_HEADER, 403)
        if not authmod.allowed(rights, req.method, req.path):
            need = authmod.right_for(req.method, req.path)
            return err("this API key may not do that (it needs %s)" % (
                "the right %s" % need if need else "full access"), 403)
        req["user"], req["via"], req["rights"] = user, via, rights
        return await handler(req)

    return [security, authenticate]


def make_app(coord, auth, bus=None):
    import routes_aps
    import routes_auth
    import routes_oepl1
    import routes_setup
    import routes_system
    import routes_tags
    ctx = Ctx(coord, auth, bus or coord.bus)
    app = web.Application(client_max_size=20 * 1024 * 1024, middlewares=make_middlewares(ctx))
    app["ctx"] = ctx

    async def index(req):
        return web.FileResponse(os.path.join(STATIC, "index.html"))

    app.router.add_get("/", index)
    app.router.add_static("/static/", STATIC, follow_symlinks=False)
    for m in (routes_auth, routes_tags, routes_aps, routes_system, routes_oepl1, routes_setup):
        m.setup(app, ctx)
    return app

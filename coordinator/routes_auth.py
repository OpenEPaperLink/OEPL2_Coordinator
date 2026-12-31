# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Login, first-run setup, users and API keys (docs/api.md "Authentication")."""
from aiohttp import web

import auth as authmod
from webapp import blocking, body_json, err, identify, ok


def _cookie(resp, req, token):
    resp.set_cookie(authmod.COOKIE, token, max_age=authmod.SESSION_MAX, httponly=True, samesite="Strict",
                    secure=req.secure, path="/")


def setup(app, ctx):
    a = ctx.auth
    r = web.RouteTableDef()

    @r.get("/api/auth/status")
    async def status(req):
        user, via = identify(a, req)
        return web.json_response({"setup_needed": a.needs_setup(), "user": user, "via": via})

    @r.post("/api/auth/setup")
    async def first_user(req):
        b = await body_json(req)
        if not a.needs_setup():
            return err("there are users already: log in", 403)
        try:
            name = await blocking(a.add_user, b.get("user"), b.get("password"), "setup", True)
        except PermissionError as e:
            return err(str(e), 403)
        except ValueError as e:
            return err(str(e))
        token = await blocking(a.create_session, name)
        ctx.coord.event(None, "first user %s created" % name, kind="settings")
        resp = web.json_response({"ok": True, "user": name})
        _cookie(resp, req, token)
        return resp

    @r.post("/api/auth/login")
    async def login(req):
        b = await body_json(req)
        who = req.remote or "?"
        wait = a.throttle.blocked(who)
        if wait:
            return web.json_response({"error": "too many failed logins: wait %d s" % wait, "retry_after": wait},
                                     status=429, headers={"Retry-After": str(wait)})
        name, pw = str(b.get("user", "")), str(b.get("password", ""))
        token = await blocking(a.login, name, pw)
        if not token:
            a.throttle.failed(who)
            ctx.coord.event(None, "failed login for %r from %s" % (name[:32], who), kind="settings", level="warn")
            return err("wrong user name or password", 401)
        a.throttle.ok(who)
        resp = web.json_response({"ok": True, "user": name})
        _cookie(resp, req, token)
        return resp

    @r.post("/api/auth/logout")
    async def logout(req):
        a.logout(req.cookies.get(authmod.COOKIE))
        resp = web.json_response({"ok": True})
        resp.del_cookie(authmod.COOKIE, path="/")
        return resp

    @r.get("/api/users")
    async def users(req):
        return web.json_response(a.users())

    @r.post("/api/users")
    async def add_user(req):
        b = await body_json(req)
        try:
            name = await blocking(a.add_user, b.get("name"), b.get("password"), req["user"])
        except ValueError as e:
            return err(str(e))
        ctx.coord.event(None, "user %s added by %s" % (name, req["user"]), kind="settings")
        return ok(name=name)

    @r.delete("/api/users/{name}")
    async def del_user(req):
        name = req.match_info["name"]
        try:
            a.remove_user(name)
        except KeyError:
            return err("no such user", 404)
        except ValueError as e:
            return err(str(e))
        ctx.coord.event(None, "user %s removed by %s" % (name, req["user"]), kind="settings")
        return ok()

    @r.post("/api/users/me/password")
    async def passwd(req):
        b = await body_json(req)
        try:
            await blocking(lambda: a.set_password(req["user"], b.get("new", ""), old=b.get("old", ""),
                                                  keep_session=req.cookies.get(authmod.COOKIE)))
        except ValueError as e:
            return err(str(e))
        ctx.coord.event(None, "user %s changed their password" % req["user"], kind="settings")
        return ok()

    @r.get("/api/keys")
    async def keys(req):
        return web.json_response(a.keys())

    @r.post("/api/keys")
    async def add_key(req):
        b = await body_json(req)
        key, info = a.create_key(req["user"], str(b.get("label", "")))
        ctx.coord.event(None, "API key %s (%s) created by %s" % (info["id"], info["label"] or "-", req["user"]),
                        kind="settings")
        return ok(key=key, **info)

    @r.delete("/api/keys/{kid}")
    async def del_key(req):
        try:
            a.revoke_key(req.match_info["kid"])
        except KeyError:
            return err("no such key", 404)
        ctx.coord.event(None, "API key %s revoked by %s" % (req.match_info["kid"], req["user"]), kind="settings")
        return ok()

    app.add_routes(r)

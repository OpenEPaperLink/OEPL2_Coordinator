# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""State, version, activity, settings, and the server-sent event stream (docs/api.md "Events")."""
import asyncio
import time
import json
import logging

from aiohttp import web


import backup
import debugbundle
import version
import auth as authmod
from webapp import blocking, body_json, cut_snapshot, err, identify, ok

log = logging.getLogger("web")
KEEPALIVE = 15
DIFF_EVERY = 1.0


def _dump(o):
    return json.dumps(o, separators=(",", ":"), sort_keys=True)


async def _publisher(app):
    """Watch the coordinator's views and publish what changed: tag, tag_removed, ap, ap_removed, summary,
    pairing, settings, oepl1. (Activity entries are published by the engine itself as they happen.)"""
    ctx = app["ctx"]
    c, bus = ctx.coord, ctx.bus
    last = {"tags": {}, "aps": {}, "summary": None, "pairing": None, "quiet": None, "oepl1": None, "oepl1_enabled": None,
            "oepl1_compat": None}
    while True:
        await asyncio.sleep(DIFF_EVERY)
        if not len(bus):
            last["tags"].clear()
            last["aps"].clear()
            continue
        try:
            s = await blocking(c.snapshot, 0)
        except Exception:  # noqa: BLE001
            log.exception("snapshot")
            continue
        for kind, key, items in (("tag", "tags", s["tags"]), ("ap", "aps", s["aps"])):
            seen = set()
            for it in items:
                seen.add(it["mac"])
                d = _dump(it)
                if last[key].get(it["mac"]) != d:
                    last[key][it["mac"]] = d
                    bus.publish(kind, it)
            for m in set(last[key]) - seen:
                del last[key][m]
                bus.publish(kind + "_removed", {"mac": m})
        for k, kind in (("summary", "summary"), ("pairing", "pairing"), ("quiet", "settings"), ("oepl1", "oepl1"),
                        ("oepl1_enabled", "oepl1_enabled"), ("oepl1_compat", "oepl1_compat")):
            d = _dump(s[k])
            if d != last[k]:
                last[k] = d
                bus.publish(kind, {"quiet": s["quiet"]} if k == "quiet" else s[k])


def setup(app, ctx):
    c, a = ctx.coord, ctx.auth
    r = web.RouteTableDef()

    # ---- backups (backup.py): full access only (they hold every key)
    @r.post("/api/backup/export")
    async def backup_export(req):
        """{password} -> the encrypted backup file."""
        b = await body_json(req)
        try:
            data = await blocking(backup.export, c, a, str(b.get("password") or ""))
        except ValueError as e:
            return err(str(e))
        c.event(None, "backup downloaded by %s" % req["user"], kind="settings")
        return web.Response(body=data, content_type="application/octet-stream", headers={
            "Content-Disposition": 'attachment; filename="%s"' % backup.filename(c)})

    async def _backup_form(req):
        blob, pw = None, ""
        async for part in await req.multipart():
            if part.name == "file":
                blob = await part.read()
            elif part.name == "password":
                pw = await part.text()
        if not blob:
            raise ValueError("no backup file")
        return await blocking(backup.open_backup, blob, pw)

    @r.post("/api/backup/inspect")
    async def backup_inspect(req):
        """multipart file, password -> what the backup holds: {created, coordinator, network, tags, aps, users, images}."""
        try:
            hdr, files = await _backup_form(req)
        except ValueError as e:
            return err(str(e))
        return ok(backup=backup.summary(hdr, files), current_network=c.state.get("net_id"))

    @r.post("/api/backup/restore")
    async def backup_restore(req):
        """multipart file, password -> replaces the tags, APs, users and settings with the backup's, and restarts."""
        try:
            hdr, files = await _backup_form(req)
        except ValueError as e:
            return err(str(e))
        s = backup.summary(hdr, files)
        c.event(None, "backup from %s restored by %s: restarting" % (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(s["created"] or 0)), req["user"]), kind="settings", level="warn")
        backup.restore_later(c, a, files)
        return ok(backup=s, restarting=True)

    @r.get("/api/debug-bundle")
    async def bundle(req):
        """The whole system's debug bundle (debugbundle.py): versions, APs, tag list, events, recent log; no keys."""
        data = await blocking(debugbundle.build, c)
        return web.Response(body=data, content_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="%s"' % debugbundle.filename()})

    @r.get("/api/version")
    async def ver(req):
        return web.json_response({"name": "oepl2-coordinator", "version": version.VERSION, "api": version.API_VERSION,
                                  "protocol": version.PROTOCOL, "network": c.state["net_id"], "user": req["user"]})

    @r.get("/api/state")
    async def state(req):
        try:
            n = int(req.query.get("events", 200))
        except ValueError:
            n = 200
        return web.json_response(cut_snapshot(await blocking(c.snapshot, max(0, min(1000, n))), req.get("rights")))

    @r.get("/api/activity")
    async def activity(req):
        mac, kind = req.query.get("mac"), req.query.get("kind")
        try:
            limit, after = int(req.query.get("limit", 200)), int(req.query.get("after", 0))
        except ValueError:
            return err("limit and after are numbers")
        with c.lock:
            ev = [e for e in c.events if e["id"] > after and (not mac or e["mac"] == mac) and
                  (not kind or e["kind"] in kind.split(","))]
        return web.json_response(ev[-max(1, min(1000, limit)):])

    @r.get("/api/settings")
    async def settings(req):
        return web.json_response({"quiet": c.snapshot(0)["quiet"], "oepl1_compat": c.oepl1_compat})

    async def _quiet(b):
        q = b.get("quiet", b)
        try:
            c.set_quiet(q.get("enabled", True), q.get("from", "23:00"), q.get("to", "07:00"), q.get("interval", 1800))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return err("quiet hours: %s" % e)
        return ok(quiet=c.snapshot(0)["quiet"])

    @r.put("/api/settings")
    async def put_settings(req):
        """{quiet: {...}} and/or {oepl1_compat: bool}."""
        b = await body_json(req)
        if "oepl1_compat" in b:
            await blocking(c.set_oepl1_compat, bool(b["oepl1_compat"]))
            if "quiet" not in b:
                return ok(oepl1_compat=c.oepl1_compat)
        return await _quiet(b)

    @r.post("/api/quiet")
    async def quiet(req):  # older UI / scripts
        return await _quiet(await body_json(req))

    @r.get("/api/events")
    async def events(req):
        """Server-sent events. ?kinds=tag,ap,activity filters; ?snapshot=0 skips the initial full state."""
        kinds = set(k for k in req.query.get("kinds", "").split(",") if k) or None
        rights = req.get("rights")
        if rights is not None:  # a limited API key: only the kinds its rights cover
            mine = {k for k, need in authmod.STREAM_RIGHTS.items() if need in rights}
            kinds = (kinds & mine) if kinds else mine
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                           "X-Accel-Buffering": "no"})
        await resp.prepare(req)
        sub = ctx.bus.subscribe(kinds=kinds)
        try:
            await resp.write(b"retry: 3000\n\n")
            if req.query.get("snapshot", "1") != "0":
                s = cut_snapshot(await blocking(c.snapshot, 200), rights)
                await resp.write(("event: snapshot\ndata: %s\n\n" % _dump(s)).encode())
            checked = time.monotonic()
            while True:
                try:
                    item = await asyncio.wait_for(sub.q.get(), KEEPALIVE)
                except asyncio.TimeoutError:
                    item = None
                if time.monotonic() - checked >= KEEPALIVE or item is None:  # (a busy stream is never idle)
                    if identify(a, req)[0] is None:  # logged out / key revoked meanwhile
                        break
                    checked = time.monotonic()
                if item is None:
                    await resp.write(b": keepalive\n\n")
                    continue
                seq, kind, data = item
                await resp.write(("id: %d\nevent: %s\ndata: %s\n\n" % (seq, kind, _dump(data))).encode())
                if sub.overflow and sub.q.empty():
                    break
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            ctx.bus.unsubscribe(sub)
        return resp

    async def start(app):
        app["publisher"] = asyncio.create_task(_publisher(app))

    async def stop(app):
        app["publisher"].cancel()

    app.on_startup.append(start)
    app.on_cleanup.append(stop)
    app.add_routes(r)


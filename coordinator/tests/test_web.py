# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The web app end to end: aiohttp test server + the real engine + a fake AP on TCP (real link crypto)."""
import asyncio
import io
import json
import os
import socket
import unittest

from fakes import cleanup, paired_tag, tempdata
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

import aplink
import auth as authmod
from coordinator import Coordinator
from fakeap import FakeAP, checkin_body, ev_checkin, tlv
from webapp import make_app

MAC = "0000021c0a0b0c11"
X = {"X-Requested-With": "test"}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


async def until(cond, timeout=8.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


class TestWeb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempdata({MAC: paired_tag(MAC, ap="8877665544332211")})
        port = free_port()
        psk = os.urandom(16)
        self.ap = FakeAP(port, psk, bytes.fromhex("8877665544332211")[::-1])
        with open(os.path.join(self.d, "aps.json"), "w") as f:
            json.dump({"8877665544332211": {"name": "fake", "target": "socket://127.0.0.1:%d" % port, "psk": psk.hex()}}, f)
        self.c = Coordinator(self.d)
        self.auth = authmod.Auth(self.d)
        self.client = TestClient(TestServer(make_app(self.c, self.auth)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.c.close()
        self.ap.close()
        cleanup(self.d)

    async def login(self):
        r = await self.client.post("/api/auth/setup", json={"user": "admin", "password": "secret123"}, headers=X)
        self.assertEqual(r.status, 200)
        return r

    async def test_key_rights(self):
        cl = self.client
        await self.login()
        r = await cl.get("/api/keys/rights")
        self.assertIn("tags.images", [x["id"] for x in (await r.json())["rights"]])
        self.assertEqual((await cl.post("/api/keys", json={"label": "x", "rights": ["nope"]}, headers=X)).status, 400)
        r = await cl.post("/api/keys", json={"label": "picture frame", "rights": ["tags.view", "tags.images"]}, headers=X)
        key = (await r.json())["key"]
        self.assertEqual((await r.json())["rights"], ["tags.view", "tags.images"])
        full = (await (await cl.post("/api/keys", json={"label": "all"}, headers=X)).json())["key"]
        await cl.post("/api/auth/logout", headers=X)
        cl.session.cookie_jar.clear()
        b, f = {"Authorization": "Bearer " + key}, {"Authorization": "Bearer " + full}
        self.assertEqual((await cl.get("/api/tags", headers=b)).status, 200)
        self.assertEqual((await cl.get("/api/tags/" + MAC, headers=b)).status, 200)
        self.assertEqual((await cl.get("/api/version", headers=b)).status, 200)
        r = await cl.post("/api/tags/%s/image" % MAC, json={"testcard": True}, headers=b)
        self.assertEqual(r.status, 200, await r.text())
        for method, path, body in (("PATCH", "/api/tags/" + MAC, {"alias": "x"}), ("POST", "/api/pairing", {"open": True}),
                                   ("GET", "/api/aps", None), ("GET", "/api/keys", None), ("POST", "/api/keys", {}),
                                   ("GET", "/api/activity", None), ("PUT", "/api/settings", {"oepl1_compat": False}),
                                   ("GET", "/api/users", None), ("GET", "/api/debug-bundle", None)):
            r = await cl.request(method, path, json=body, headers=b)
            self.assertEqual(r.status, 403, "%s %s" % (method, path))
        s = await (await cl.get("/api/state", headers=b)).json()
        self.assertIn("tags", s)
        self.assertNotIn("aps", s)
        self.assertNotIn("events", s)
        self.assertEqual((await cl.get("/api/aps", headers=f)).status, 200)  # a key without rights: full access
        self.assertEqual((await cl.get("/api/keys", headers=f)).status, 200)

    async def test_auth_and_csrf(self):
        cl = self.client
        r = await cl.get("/api/auth/status")
        self.assertTrue((await r.json())["setup_needed"])
        self.assertEqual((await cl.get("/api/state")).status, 401)
        self.assertEqual((await cl.get("/api/images/1.png")).status, 401)
        r = await cl.post("/api/auth/setup", json={"user": "admin", "password": "secret123"})
        self.assertEqual(r.status, 403)  # no X-Requested-With
        sc = (await self.login()).headers["Set-Cookie"]
        self.assertIn(authmod.COOKIE + "=", sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        self.assertEqual((await cl.post("/api/auth/setup", json={"user": "x", "password": "secret123"}, headers=X)).status, 403)
        self.assertEqual((await cl.get("/api/state")).status, 200)
        self.assertEqual((await cl.post("/api/pairing", json={"open": True})).status, 403)
        self.assertEqual((await cl.post("/api/pairing", json={"open": True}, headers=dict(X, Origin="http://evil.example"))).status, 403)
        r = await cl.post("/api/pairing", json={"open": True}, headers=X)
        self.assertTrue((await r.json())["open"])
        # API key: bearer requests need no CSRF header
        r = await cl.post("/api/keys", json={"label": "ha"}, headers=X)
        key = (await r.json())["key"]
        await cl.post("/api/auth/logout", headers=X)
        self.assertEqual((await cl.get("/api/state")).status, 401)
        cl.session.cookie_jar.clear()
        b = {"Authorization": "Bearer " + key}
        r = await cl.get("/api/version", headers=b)
        self.assertEqual((await r.json())["user"], "admin")
        self.assertEqual((await cl.post("/api/pairing", json={"open": False}, headers=b)).status, 200)
        self.assertEqual((await cl.get("/api/version", headers={"Authorization": "Bearer oepl2_wrong"})).status, 401)
        # wrong password, throttled after 5
        for _ in range(5):
            r = await cl.post("/api/auth/login", json={"user": "admin", "password": "nope"}, headers=X)
            self.assertEqual(r.status, 401)
        self.assertEqual((await cl.post("/api/auth/login", json={"user": "admin", "password": "secret123"}, headers=X)).status, 429)

    async def test_link_rf_and_checkin(self):
        await self.login()
        self.assertTrue(await until(lambda: self.ap.ready.is_set()))
        types = [t for t, _ in self.ap.received]
        self.assertEqual(types[0], aplink.M_SESSION)
        self.assertEqual(self.ap.received[1], (aplink.M_RF_ENABLE, b"\x01"))
        self.assertIn(aplink.M_TAG_SET, types)
        r = await self.client.patch("/api/aps/8877665544332211", json={"rf_enabled": False, "alias": "Kitchen"}, headers=X)
        self.assertEqual(r.status, 200)
        self.assertTrue(await until(lambda: not self.ap.rf))
        aps = await (await self.client.get("/api/aps")).json()
        self.assertEqual((aps[0]["name"], aps[0]["rf_enabled"], aps[0]["link"]), ("Kitchen", False, "tcp"))
        body = checkin_body(tlvs=tlv(4, b"\x21") + tlv(5, b"\x00\xff"))
        self.ap.event(aplink.E_CHECKIN, ev_checkin(MAC, 10 ** 6, body))
        self.assertTrue(await until(lambda: (self.c.tag(MAC).get("last_checkin") or {}).get("caps") == 0x21))
        t = await (await self.client.get("/api/tags/" + MAC)).json()
        self.assertEqual(t["battery"]["kind"], "voltage")
        self.assertEqual(t["ap_name"], "Kitchen")

    async def test_events_stream(self):
        await self.login()
        r = await self.client.get("/api/events")
        self.assertEqual(r.headers["Content-Type"], "text/event-stream")

        async def next_event():
            ev, data = None, None
            while True:
                line = (await r.content.readline()).decode().rstrip("\n")
                if line.startswith("event: "):
                    ev = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                elif line == "" and ev:
                    return ev, data
        ev, data = await asyncio.wait_for(next_event(), 5)
        self.assertEqual(ev, "snapshot")
        self.assertIn("tags", data)
        await self.client.post("/api/pairing", json={"open": True}, headers=X)
        seen = set()
        while "pairing" not in seen:
            ev, data = await asyncio.wait_for(next_event(), 5)
            seen.add(ev)
        r.close()

    async def test_upload_preview_send(self):
        await self.login()
        png = io.BytesIO()
        Image.new("RGB", (640, 480), (200, 30, 30)).save(png, "PNG")
        r = await self.client.post("/api/uploads", data={"file": png.getvalue()}, headers=X)
        tok = (await r.json())["token"]
        r = await self.client.post("/api/tags/%s/preview" % MAC, json={"token": tok, "options": {"fit": "contain", "dither": "atkinson"}}, headers=X)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.content_type, "image/png")
        im = Image.open(io.BytesIO(await r.read()))
        self.assertEqual(im.size, (296, 128))
        self.assertEqual(len(self.c.tag(MAC)["queue"]), 0)  # a preview queues nothing
        r = await self.client.post("/api/tags/%s/preview" % MAC, json={"token": tok, "options": {"dither": "magic"}}, headers=X)
        self.assertEqual(r.status, 400)
        r = await self.client.post("/api/tags/%s/image" % MAC, json={"token": tok, "options": {"fit": "cover"}}, headers=X)
        j = await r.json()
        self.assertEqual(j["tag"]["queue"][0]["kind"], "image")
        r = await self.client.get("/api/images/%d.png" % j["image_id"])
        self.assertEqual(r.status, 200)
        r = await self.client.post("/api/tags/%s/command" % MAC, json={"cmd": "scan"}, headers=X)
        item = (await r.json())["item"]
        q = await (await self.client.get("/api/tags/%s/queue" % MAC)).json()
        self.assertEqual([i["name"] for i in q], ["image", "scan"])
        r = await self.client.delete("/api/tags/%s/queue/%s" % (MAC, item["id"]), headers=X)
        self.assertEqual(r.status, 200)
        r = await self.client.post("/api/tags/%s/command" % MAC, json={"cmd": "set_mac", "mac": "ffffffffffffffff"}, headers=X)
        self.assertEqual(r.status, 400)


if __name__ == "__main__":
    unittest.main()

"""The Home switches in the cloud: who gets in, what is confirmed, and Raya on the Mac using them."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests
import websockets

from home import hub as H
from home.cloud import CloudHub, open_hub
from tests.test_home import Board, free_port
from tools import home_cloud_setup as S

ROOT = Path(__file__).resolve().parent.parent
APP, BOARD = "a" * 43, "b" * 64


class CloudBoard(Board):
    def __init__(self, port, secret=BOARD):
        super().__init__(port, secret)
        self.headers = {"X-Raya-Board": H._mac(secret, "door")}

    async def join(self):
        real = websockets.connect
        try:
            websockets.connect = lambda url: real(url, additional_headers=self.headers)
            return await super().join()
        finally:
            websockets.connect = real


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class CloudCase(unittest.IsolatedAsyncioTestCase):
    names = '{"light3": "Porch", "heater": "x", "fan": 3}'

    def setUp(self):
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.p = subprocess.Popen(["node", str(ROOT / "tests/cloud_local.mjs"), str(self.port)], stdout=subprocess.PIPE,
                                  text=True, env={**os.environ, "APP_KEY": APP, "BOARD_SECRET": BOARD, "NAMES": self.names})
        self.addCleanup(self.p.stdout.close)
        self.addCleanup(self.p.wait)
        self.addCleanup(self.p.kill)
        self.assertEqual(self.p.stdout.readline().strip(), "ready")

    async def call(self, path, body=None, **h):
        h = {k.replace("_", "-"): v for k, v in h.items()} or {"Authorization": f"Bearer {APP}"}
        return await asyncio.to_thread(lambda: requests.request("GET" if body is None else "POST", self.url + path, headers=h,
                                                                data=None if body is None else json.dumps(body), timeout=8))

    async def set(self, **b):
        r = await self.call("/api/home/set", b)
        return r.status_code, r.json()

    async def test_nobody_gets_in_without_a_key(self):
        n = (await self.call("/__test/calls")).text
        for path, body in (("/api/state", None), ("/api/live", None), ("/api/home/set", {"id": "fan", "on": True}),
                           ("/api/home/rename", {"id": "fan", "name": "x"})):
            for h in ({"X": "1"}, {"Authorization": "Bearer wrong"}, {"Cookie": f"__Host-raya_home={APP}"}):
                self.assertEqual((await self.call(path, body, **h)).status_code, 401, (path, h))
        self.assertEqual((await self.call("/board", X="1")).status_code, 403)
        self.assertEqual((await self.call("/api/pair", {"key": "wrong"}, Origin=self.url)).status_code, 401)
        self.assertEqual((await self.call("/__test/calls")).text, n)       # strangers never reach the switches

    async def test_pairing_a_phone(self):
        self.assertEqual((await self.call("/api/pair", {"key": APP}, Origin="https://evil.example")).status_code, 403)
        r = await self.call("/api/pair", {"key": APP}, Origin=self.url)
        c = r.headers["set-cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(part, c)
        self.assertNotIn(APP, c)
        cookie = c.split(";")[0]
        self.assertEqual((await self.call("/api/state", Cookie=cookie)).status_code, 200)
        b = {"id": "fan", "on": True}
        self.assertEqual((await self.call("/api/home/set", b, Cookie=cookie, Origin="https://evil.example")).status_code, 403)
        self.assertEqual((await self.call("/api/home/set", b, Cookie=cookie, Origin=self.url)).status_code, 409)   # no board yet

    async def test_a_board_with_the_wrong_secret_is_refused(self):
        with self.assertRaises(Exception):
            await CloudBoard(self.port, "c" * 64).join()
        b = CloudBoard(self.port, "c" * 64)
        b.headers = {"X-Raya-Board": H._mac(BOARD, "door")}                 # even past the first door
        with self.assertRaises(Exception):
            await b.join()
            await asyncio.wait_for(b.ws.wait_closed(), 2)
            raise ConnectionError
        self.assertFalse((await self.call("/api/state")).json()["online"])

    async def test_switches_only_what_the_board_confirms(self):
        self.assertEqual((await self.set(id="fan", on=True))[1]["error"], "offline")
        b = await CloudBoard(self.port).join()
        self.assertTrue(b.hub_ok)
        code, r = await self.set(id="light2", on=True)
        self.assertEqual((code, b.on["light2"]), (200, 1))
        self.assertTrue(next(d for d in r["devices"] if d["id"] == "light2")["on"])
        self.assertEqual((await self.set(id="all", on=True))[0], 409)
        self.assertEqual((await self.set(id="heater", on=True))[0], 409)
        self.assertEqual((await self.set(id="fan", on="yes"))[0], 409)
        self.assertEqual((await self.set(id="all", on=False))[0], 200)
        self.assertFalse(any(b.on.values()))
        b.jammed = True
        self.assertEqual((await self.set(id="fan", on=True))[1]["error"], "timeout")
        n = len(b.got)
        await b.ws.close()
        await asyncio.sleep(.2)
        self.assertEqual((await self.set(id="fan", on=True))[1]["error"], "offline")
        b = await CloudBoard(self.port).join()
        await asyncio.sleep(.2)
        self.assertEqual(b.got, [], "a refused command must not arrive later")
        self.assertGreater(n, 0)

    async def test_still_knows_everything_after_sleeping(self):
        b = await CloudBoard(self.port).join()
        await self.set(id="fan", on=True)
        await self.call("/api/home/rename", {"id": "light1", "name": "  Bed\n lamp "})
        self.assertEqual((await self.call("/api/home/rename", {"id": "light2", "name": "bed LAMP"})).status_code, 409)
        await self.call("/__test/sleep", {})
        s = (await self.call("/api/state")).json()
        self.assertEqual((s["online"], s["devices"][0]["on"], s["devices"][1]["name"]), (True, True, "Bed lamp"))
        self.assertEqual((await self.set(id="light3", on=True))[0], 200)
        self.assertEqual(b.on["light3"], 1)

    async def test_a_board_that_lost_power_shows_as_gone(self):
        b = await CloudBoard(self.port).join()
        await asyncio.sleep(.1)
        await self.call("/__test/later", {})
        self.assertFalse((await self.call("/api/state")).json()["online"])
        b.task.cancel()
        await asyncio.gather(b.task, return_exceptions=True)
        await b.ws.send("ping")
        self.assertEqual(await b.ws.recv(), "pong")
        self.assertTrue((await self.call("/api/state")).json()["online"])

    async def test_a_goodbye_is_answered(self):
        b = await CloudBoard(self.port).join()
        t = time.monotonic()
        await b.ws.close()
        self.assertLess(time.monotonic() - t, 2)
        self.assertFalse((await self.call("/api/state")).json()["online"])

    async def test_a_restarted_board_takes_over(self):
        old = await CloudBoard(self.port).join()
        new = await CloudBoard(self.port).join()
        self.assertEqual((await self.set(id="fan", on=True))[0], 200)
        self.assertEqual((new.on["fan"], old.on["fan"]), (1, 0))

    async def test_raya_on_the_mac(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "home.json"
            H.Hub(path).ensure_secret()
            self.assertIs(type(open_hub(path)), H.Hub)
            S.save_cloud(H.Hub(path), {"url": "https://x.y.workers.dev", "key": APP})
            hub = open_hub(path)
            self.assertIsInstance(hub, CloudHub)
            H.Hub(path)._save()
            self.assertIsInstance(open_hub(path), CloudHub, "saving names must keep the server's address")
            self.assertEqual(path.stat().st_mode & 0o77, 0)
            hub.url = self.url
            told = []
            hub.on_change(told.append)
            b = await CloudBoard(self.port).join()
            await hub.listen()
            await asyncio.sleep(.5)
            self.assertTrue(hub.online)
            self.assertIn("confirmed", await asyncio.to_thread(hub.say, "on", "light two"))
            self.assertEqual(b.on["light2"], 1)
            await self.set(id="fan", on=True)                              # a phone elsewhere
            await asyncio.sleep(.2)
            self.assertIn("Fan", await asyncio.to_thread(hub.say, "status"))
            self.assertTrue(told[-1]["devices"][0]["on"])
            await hub.rename("fan", "Ceiling fan")
            self.assertIn("Ceiling fan off", await asyncio.to_thread(hub.say, "off", "the ceiling fan"))
            self.p.kill()
            await asyncio.sleep(.5)
            self.assertFalse(hub.online)
            self.assertIn("Not confirmed", await asyncio.to_thread(hub.say, "on", "fan"))
            kept = H.Hub(path)                                             # what --off would go back to
            self.assertEqual((kept.devices[0]["name"], kept.devices[3]["name"]), ("Ceiling fan", "Porch"))
            await hub.stop()


class Setup(unittest.TestCase):
    def test_names_go_along_and_the_board_stays_pointed_at_the_server(self):
        from tools import home_board_setup as B
        with tempfile.TemporaryDirectory() as t:
            hub = H.Hub(Path(t) / "home.json")
            asyncio.run(hub.rename("light1", "Bed lamp"))
            self.assertEqual(S.own_names(hub), {"light1": "Bed lamp"})
            self.assertEqual(B.where(hub, "", False), (B.this_computer(), False))
            S.save_cloud(hub, {"url": "https://x.y.workers.dev", "key": APP})
            self.assertEqual(B.where(hub, "", False), ("x.y.workers.dev", True))
            self.assertEqual(B.where(hub, "mac.local", False), ("mac.local", False))

    def test_signs_in_with_only_what_it_needs(self):
        asked = []

        def fake(cmd, **k):
            asked.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '{"loggedIn": false}')
        with mock.patch.object(S.subprocess, "run", fake):
            S.sign_in()
        self.assertEqual(asked[1][3:], ["login", "--scopes", "account:read", "user:read", "workers_scripts:write"])

    def test_the_same_nine_things_everywhere(self):
        js = (ROOT / "cloud/worker.js").read_text("utf-8")
        for d in H.DEFAULT_DEVICES:
            self.assertIn(re.sub(r"\d", "", d["name"]).strip(), js)
            self.assertIn(f'kind: "{d["kind"]}"', js)

    def test_page_has_every_file_it_asks_for_and_no_secret(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "public"
            S.build(out)
            wants = re.findall(r'(?:href|src)="(/[^"]+)"', (out / "index.html").read_text("utf-8"))
            wants += [i["src"] for i in json.loads((out / "manifest.webmanifest").read_text("utf-8"))["icons"]]
            wants += re.findall(r"url\((/[^)]+)\)", (out / "static/app/raya.css").read_text("utf-8"))
            for w in wants:
                self.assertTrue((out / w[1:]).is_file(), w)
            self.assertFalse([p for p in out.rglob("*") if p.name in ("home.json", "secrets.h", "app.html")])

    def test_finds_the_address(self):
        self.assertEqual(S.address('{"targets":["https://raya-home.some-one.workers.dev"]}'), "https://raya-home.some-one.workers.dev")
        self.assertEqual(S.address("{}"), "")


if __name__ == "__main__":
    unittest.main()

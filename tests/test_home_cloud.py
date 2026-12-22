"""The Home switches in the cloud: who gets in, what is confirmed, and Raya on the Mac using them."""
import asyncio
import json
import re
import socket
import subprocess
import sys
import tarfile
import io
import tempfile
import time
import unittest
from pathlib import Path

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


class CloudCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.keys = Path(self.tmp.name) / "keys.json"
        self.keys.write_text(json.dumps({"url": self.url, "app_key": APP, "board_secret": BOARD}))
        self.page = Path(self.tmp.name) / "page"
        S.build(self.page)
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.p = subprocess.Popen([sys.executable, "-m", "home.server", str(self.keys), self.tmp.name, str(self.page), str(self.port)],
                                  cwd=ROOT, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                return socket.create_connection(("127.0.0.1", self.port), .2).close()
            except OSError:
                time.sleep(.05)
        self.fail("the server didn't start")

    def stop(self):
        self.p.kill()
        self.p.wait()

    async def call(self, path, body=None, **h):
        h = {k.replace("_", "-"): v for k, v in h.items()} or {"Authorization": f"Bearer {APP}"}
        return await asyncio.to_thread(lambda: requests.request("GET" if body is None else "POST", self.url + path, headers=h,
                                                                data=None if body is None else json.dumps(body), timeout=8))

    async def set(self, **b):
        r = await self.call("/api/home/set", b)
        return r.status_code, r.json()

    async def test_nobody_gets_in_without_a_key(self):
        for path, body in (("/api/state", None), ("/api/home/set", {"id": "fan", "on": True}),
                           ("/api/home/rename", {"id": "fan", "name": "x"})):
            for h in ({"X": "1"}, {"Authorization": "Bearer wrong"}, {"Cookie": f"__Host-raya_home={APP}"}):
                self.assertEqual((await self.call(path, body, **h)).status_code, 401, (path, h))
        self.assertEqual((await self.call("/api/pair", {"key": "wrong"}, Origin=self.url)).status_code, 401)
        for path, h in (("/api/live", {}), ("/api/live", {"Cookie": "__Host-raya_home=x"}), ("/board", {}), ("/board", {"X-Raya-Board": "x"})):
            with self.assertRaises(websockets.exceptions.InvalidStatus):
                await websockets.connect(self.url.replace("http", "ws") + path, additional_headers=h)

    async def test_pairing_a_phone(self):
        self.assertEqual((await self.call("/api/pair", {"key": APP}, Origin="https://evil.example")).status_code, 403)
        r = await self.call("/api/pair", {"key": APP}, Origin=self.url)
        c = r.headers["set-cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(part.lower(), c.lower())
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

    async def test_names_survive_a_restart_and_switches_do_not_wait(self):
        b = await CloudBoard(self.port).join()
        await self.set(id="fan", on=True)
        await self.call("/api/home/rename", {"id": "light1", "name": "  Bed\n lamp "})
        self.assertEqual((await self.call("/api/home/rename", {"id": "light2", "name": "bed LAMP"})).status_code, 409)
        self.stop()
        self.start()
        s = (await self.call("/api/state")).json()
        self.assertEqual((s["online"], s["devices"][0]["on"], s["devices"][1]["name"]), (False, None, "Bed lamp"))
        b.task.cancel()
        await CloudBoard(self.port).join()
        self.assertEqual((await self.set(id="light3", on=True))[0], 200)

    async def test_an_open_phone_sees_changes(self):
        cookie = (await self.call("/api/pair", {"key": APP}, Origin=self.url)).headers["set-cookie"].split(";")[0]
        live = self.url.replace("http", "ws") + "/api/live"
        with self.assertRaises(websockets.exceptions.InvalidStatus):
            await websockets.connect(live, additional_headers={"Cookie": cookie, "Origin": "https://evil.example"})
        async with websockets.connect(live, additional_headers={"Cookie": cookie, "Origin": self.url}) as ws:
            self.assertFalse(json.loads(await ws.recv())["online"])
            await CloudBoard(self.port).join()
            await self.set(id="fan", on=True)
            m = {}
            while not (m.get("online") and m["devices"][0]["on"]):
                m = json.loads(await asyncio.wait_for(ws.recv(), 2))
            await ws.send("look")
            self.assertEqual(json.loads(await asyncio.wait_for(ws.recv(), 2)), m)
            self.assertNotIn(BOARD, json.dumps(m))

    async def test_the_page_is_locked_down(self):
        r = await self.call("/", X="1")
        self.assertEqual(r.status_code, 200)
        self.assertIn("default-src 'none'", r.headers["content-security-policy"])
        for path in ("/keys.json", "/home.json", "/../keys.json", "/%2e%2e/keys.json", "/static/"):
            self.assertEqual((await self.call(path, X="1")).status_code, 404, path)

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
            S.save_cloud(H.Hub(path), {"url": "https://raya.example.org", "key": APP, "up": True})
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
            self.assertIn("Not done", await asyncio.to_thread(hub.say, "on", "fan"))
            await hub.stop()


class Setup(unittest.TestCase):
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

    def test_sends_only_what_the_server_needs(self):
        with tarfile.open(fileobj=io.BytesIO(S.bundle("https://raya.example.org", APP, BOARD))) as t:
            names = {n.removeprefix("raya-home/") for n in t.getnames()}
            self.assertEqual(t.getmember("raya-home/keys.json").mode & 0o77, 0)
        self.assertEqual({n for n in names if n.endswith(".py")}, {"home/__init__.py", "home/hub.py", "home/server.py"})
        self.assertTrue({"install.sh", "raya-home.service", "requirements.txt", "page/index.html"} <= names)
        self.assertFalse([n for n in names if "secrets" in n or n.endswith(("home.json", "api_keys.json", "app.html"))])

    def test_server_code_needs_nothing_from_the_mac(self):
        with tempfile.TemporaryDirectory() as t:
            with tarfile.open(fileobj=io.BytesIO(S.bundle("https://raya.example.org", APP, BOARD))) as tar:
                tar.extractall(t, filter="data")
            code = "import sys, home.server; bad = {'PyQt6', 'sounddevice', 'dashboard', 'requests', 'certifi'} & set(sys.modules); sys.exit(str(bad) if bad else 0)"
            subprocess.run([sys.executable, "-c", code], cwd=Path(t) / "raya-home", check=True)

    def test_installer(self):
        sh = ROOT / "cloud/install.sh"
        subprocess.run(["bash", "-n", str(sh)], check=True)
        for bad in ("a;reboot", "$(id)", "A B", ""):
            self.assertNotEqual(subprocess.run(["bash", str(sh), bad], capture_output=True).returncode, 0)
        import importlib.metadata as md
        for line in (ROOT / "cloud/requirements.txt").read_text().splitlines():
            if line and not line.startswith("#"):
                name, v = line.split("==")
                self.assertEqual(md.version(name), v, "the server should run what the tests ran")


if __name__ == "__main__":
    unittest.main()

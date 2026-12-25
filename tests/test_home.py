"""Home control: who may be the board, what the switches report, and what Raya says about them."""
import asyncio
import json
import re
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import websockets

from home import hub as H

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Board:
    """Does what firmware/raya_home/raya_home.ino does."""

    def __init__(self, port, secret):
        self.url, self.secret = f"ws://127.0.0.1:{port}/board", secret
        self.on = {d["id"]: 0 for d in H.DEFAULT_DEVICES}
        self.mute = self.jammed = False
        self.got = []

    async def join(self):
        self.ws = await websockets.connect(self.url)
        n = "ab" * 16
        await self.ws.send(json.dumps({"t": "hello", "id": "home", "n": n}))
        c = json.loads(await self.ws.recv())
        self.hub_ok = c["h"] == H._mac(self.secret, "hub:" + n)
        await self.ws.send(json.dumps({"t": "auth", "h": H._mac(self.secret, "board:" + c["n"])}))
        json.loads(await self.ws.recv())                     # ok, or the connection closes here
        await self.report()
        self.task = asyncio.create_task(self.run())
        return self

    async def report(self):
        await self.ws.send(json.dumps({"t": "state", "s": self.on}))

    async def run(self):
        async for m in self.ws:
            s = json.loads(m)["s"]
            self.got.append(s)
            if self.mute:
                continue
            if not self.jammed:
                self.on.update(s)
            await self.report()


class HomeCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "home.json"
        self.hub = H.Hub(self.path)
        self.hub.ensure_secret()
        self.port = free_port()
        self.assertTrue(await self.hub.listen("127.0.0.1", self.port))
        await asyncio.sleep(.2)

    async def asyncTearDown(self):
        await self.hub.stop()
        self.tmp.cleanup()

    async def board(self, secret=None):
        b = await Board(self.port, secret or self.hub.secret).join()
        for _ in range(100):
            if self.hub._state:
                break
            await asyncio.sleep(.01)
        return b

    def on(self, device):
        return next(d["on"] for d in self.hub.snapshot()["devices"] if d["id"] == device)


class TheLine(HomeCase):
    async def test_each_side_proves_itself_and_the_secret_is_never_sent(self):
        b = await self.board()
        self.assertTrue(b.hub_ok)
        self.assertTrue(self.hub.online)

    async def test_wrong_secret_is_refused(self):
        with self.assertRaises(websockets.ConnectionClosed):
            await Board(self.port, "f" * 64).join()
        self.assertFalse(self.hub.online)

    async def test_nothing_else_is_reachable_on_the_boards_port(self):
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertIn(b"404", (await r.read())[:20])
        w.close()

    async def test_no_port_is_opened_before_a_board_is_set_up(self):
        fresh = H.Hub(Path(self.tmp.name) / "other.json")
        self.assertFalse(await fresh.listen("127.0.0.1", free_port()))

    async def test_a_restarted_board_takes_over_from_its_old_line(self):
        a = await self.board()
        b = await self.board()
        await self.hub.set({"fan": True})
        self.assertEqual((a.on["fan"], b.on["fan"]), (0, 1))


class Switching(HomeCase):
    async def test_shows_what_the_board_reports(self):
        b = await self.board()
        await self.hub.set({"light2": True})
        self.assertTrue(self.on("light2"))
        self.assertFalse(self.on("light1"))
        self.assertEqual(b.got, [{"light2": 1}])

    async def test_not_connected_is_refused_and_not_kept_for_later(self):
        with self.assertRaises(H.HomeError) as e:
            await self.hub.set({"charge1": True})
        self.assertEqual(e.exception.code, "offline")
        b = await self.board()
        await asyncio.sleep(.1)
        self.assertEqual(b.got, [])
        self.assertFalse(self.on("charge1"))

    async def test_no_answer_and_wrong_answer_are_both_reported(self):
        b = await self.board()
        with mock.patch.object(H, "ANSWER_SECS", .3):
            for fault in ("mute", "jammed"):
                setattr(b, fault, True)
                t = time.monotonic()
                with self.assertRaises(H.HomeError) as e:
                    await self.hub.set({"light1": True})
                self.assertEqual(e.exception.code, "timeout")
                self.assertLess(time.monotonic() - t, 1)
                self.assertFalse(self.on("light1"))
                setattr(b, fault, False)

    async def test_when_the_line_drops_nothing_is_claimed_to_be_on(self):
        b = await self.board()
        await self.hub.set({"fan": True})
        await b.ws.close()
        await asyncio.sleep(.1)
        self.assertFalse(self.hub.online)
        self.assertIsNone(self.on("fan"))

    async def test_names_are_kept_and_checked(self):
        await self.hub.rename("light1", "  Bed\nlamp ")
        self.assertEqual(H.Hub(self.path).devices[1]["name"], "Bed lamp")
        for bad in ("", "  ", "bed LAMP"):
            with self.assertRaises(H.HomeError):
                await self.hub.rename("light2", bad)
        self.assertEqual(self.path.stat().st_mode & 0o77, 0)


class SetUpWhileRunning(unittest.TestCase):
    def test_renaming_keeps_a_secret_made_by_the_setup_tool(self):
        with tempfile.TemporaryDirectory() as t:
            running, tool = H.Hub(Path(t) / "home.json"), H.Hub(Path(t) / "home.json")
            secret = tool.ensure_secret()
            asyncio.run(running.rename("light1", "Lamp"))
            self.assertEqual(H.Hub(Path(t) / "home.json").secret, secret)


class ByVoice(HomeCase):
    async def say(self, *a):
        return await asyncio.to_thread(self.hub.say, *a)

    async def test_what_people_say(self):
        b = await self.board()
        for words, device in (("light two", "light2"), ("the fan", "fan"), ("Light 3", "light3"),
                              ("second switch", None), ("charging port 1", "charge1"), ("switch one", "switch1")):
            d = self.hub.find(words)
            self.assertEqual(d and d["id"], device, words)
        self.assertIn("confirmed", await self.say("on", "light two"))
        self.assertTrue(b.on["light2"])
        await self.say("turn on", "all the lights")
        self.assertEqual([b.on[f"light{n}"] for n in (1, 2, 3)], [1, 1, 1])
        self.assertIn("Light 1", await self.say("status"))
        await self.say("on", "switch 2")
        self.assertIn("confirmed", await self.say("off", "all the switches"))
        self.assertFalse(b.on["switch2"])
        await self.hub.rename("light1", "Lamp")
        await self.hub.rename("switch1", "Light 1")
        self.assertEqual(self.hub.find("light one")["id"], "switch1")
        await self.say("off", "everything")
        self.assertFalse(any(b.on.values()))

    async def test_never_guesses_or_claims_what_did_not_happen(self):
        b = await self.board()
        self.assertIn("don't know", await self.say("on", "light"))
        self.assertIn("don't know", await self.say("on", "light 7"))
        self.assertIn("won't", await self.say("on", "everything"))
        self.assertEqual(b.got, [])
        await b.ws.close()
        await asyncio.sleep(.1)
        self.assertIn("Not done", await self.say("on", "fan"))

    async def test_no_answer_is_not_called_not_done(self):       # it may still switch a moment later
        await self.board()
        self.hub.say_secs = .1

        async def slow(_want):
            await asyncio.sleep(1)
        self.hub.set = slow
        self.assertIn("Not confirmed", await self.say("on", "fan"))


class OnThePhone(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from dashboard import server as S
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with mock.patch("home.hub.CONFIG_FILE", Path(self.tmp.name) / "home.json"):
            self.d = S.DashboardServer()
        self.d.home = H.Hub(Path(self.tmp.name) / "home.json")
        self.c = TestClient(self.d.app)
        self.auth = {"Authorization": "Bearer " + self.d._issue_token("K")}

    def test_needs_sign_in(self):
        for path in ("set", "rename"):
            self.assertEqual(self.c.post(f"/api/home/{path}", json={"id": "fan", "on": True}).status_code, 401)

    def test_the_page_can_load_its_own_files_and_nothing_else(self):
        for name in ("raya.css", "home.css", "home.js", "national-park-bold.ttf"):
            self.assertEqual(self.c.get(f"/static/app/{name}").status_code, 200, name)
        for name in ("app.html", "..%2fserver.py", "crypto-js.min.js"):
            self.assertEqual(self.c.get(f"/static/app/{name}").status_code, 404, name)

    def test_answers(self):
        def post(path, **body):
            r = self.c.post(f"/api/home/{path}", json=body, headers=self.auth)
            return r.status_code, r.json()
        self.assertEqual(post("set", id="fan", on=True)[0], 503)
        self.assertEqual(post("set", id="fan", on="yes")[0], 400)
        self.assertEqual(post("set", id="all", on=True)[0], 400)
        code, r = post("rename", id="fan", name="Ceiling fan")
        self.assertEqual((code, r["devices"][0]["name"]), (200, "Ceiling fan"))
        self.assertNotIn("secret", json.dumps(r))


class TheBoardsProgram(unittest.TestCase):
    ino = (ROOT / "firmware/raya_home/raya_home.ino").read_text("utf-8")

    def test_switches_the_same_devices_on_separate_safe_pins(self):
        pins = dict(re.findall(r'\{"(\w+)",\s*(\d+), false\}', self.ino))
        self.assertEqual(set(pins), {d["id"] for d in H.DEFAULT_DEVICES})
        self.assertEqual(len(set(pins.values())), len(pins))
        unsafe = {0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 34, 35, 36, 39}
        self.assertFalse(unsafe & {int(p) for p in pins.values()})

    def test_carries_the_cloud_line(self):
        roots = (ROOT / "firmware/raya_home/roots.h").read_text("utf-8")
        self.assertEqual(roots.count("BEGIN CERTIFICATE"), roots.count("END CERTIFICATE"))
        self.assertGreaterEqual(roots.count("BEGIN CERTIFICATE"), 4)
        s = self.ino
        self.assertLess(s.index("ws.beginSslWithCA"), s.index("ws.setExtraHeaders"))     # begin resets the headers
        self.assertIn('hmacHex("door")', s)
        self.assertIn('if (!asked) { configTime(', s)          # asking again and again never gets an answer
        self.assertIn('ws.sendTXT("ping")', s)

    def test_relays_are_off_before_the_pins_drive_them(self):
        s = self.ino[self.ino.index("void setup()"):]
        self.assertLess(s.index("gpio_set_level"), s.index("pinMode"))

    def test_wifi_details_are_saved_exactly(self):
        from tools import home_wifi as W
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "secrets.h"
            out.write_text('#define WIFI_NAME     "x"\n#define WIFI_PASSWORD "y"\n#define RAYA_SECRET   "keep"\n', "utf-8")
            W.save(out, 'My "home"', "a\\b1??/ c")
            self.assertEqual(out.read_text("utf-8"), '#define WIFI_NAME     "My \\"home\\""\n'
                             '#define WIFI_PASSWORD "a\\\\b1\\?\\?/ c"\n#define RAYA_SECRET   "keep"\n')
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        self.assertEqual(W.problem("Home", "12345678"), "")
        self.assertEqual(W.problem("Cafe", ""), "")
        for name, password in (("", "12345678"), ("Home", "short"), ("n" * 33, "12345678"), ("Home", "1234567\x1b[A")):
            self.assertTrue(W.problem(name, password))

    def test_setup_keeps_what_was_typed(self):
        from tools import home_board_setup as T
        with tempfile.TemporaryDirectory() as t:
            out, hub = Path(t) / "secrets.h", H.Hub(Path(t) / "home.json")
            (Path(t) / "secrets.example.h").write_text((ROOT / "firmware/raya_home/secrets.example.h").read_text())
            self.assertTrue(T.write(out, hub, "mac.local", False))
            cert = '"-----BEGIN-----\\n" \\\n  "abc\\n" \\\n  "-----END-----\\n"'
            out.write_text(out.read_text().replace("your Wi-Fi password", "p\\\\1 w") + "#define MY_CERT " + cert + "\n")
            self.assertFalse(T.write(out, hub, "raya.example.com", True))
            s = out.read_text()
            self.assertIn('"p\\\\1 w"', s)
            self.assertIn(cert, s)
            self.assertIn("RAYA_PORT     443", s)
            self.assertIn('RAYA_HOST     "raya.example.com"', s)
            self.assertIn(hub.secret, s)
            self.assertEqual(out.stat().st_mode & 0o77, 0)


if __name__ == "__main__":
    unittest.main()

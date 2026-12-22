"""Phone access from anywhere: who gets in, what is remembered, approvals and voice on the phone.

Nothing here talks to Tailscale or Gemini; the `tailscale` command is replaced by a fake."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import approval as A                    # noqa: E402
from dashboard import server as S                    # noqa: E402
from dashboard import tailnet as T                   # noqa: E402

HOST, OWNER = "mac.example.ts.net", "me@example.com"


def http(path, data=None, token=None, host=HOST, login=OWNER, ip="100.64.0.9", extra=None):
    h = {"Content-Type": "application/json", "Host": host, "X-Forwarded-For": ip}
    if login:
        h["Tailscale-User-Login"] = login
    if token:
        h["Authorization"] = f"Bearer {token}"
    h.update(extra or {})
    req = urllib.request.Request(f"http://127.0.0.1:{S.PRIVATE_PORT}{path}", headers=h,
                                 data=json.dumps(data).encode() if data is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(S, "PRIVATE_PORT", 18210)
        p.start(); self.addCleanup(p.stop)
        self.d = self.server()

    def server(self):
        d = S.DashboardServer()
        d._phones_file = self.tmp / "phones.json"
        return d

    async def call(self, *a, **k):
        return await asyncio.get_running_loop().run_in_executor(None, lambda: http(*a, **k))

    async def on(self, d=None):
        d = d or self.d
        ok, msg = await d.start_private(HOST, OWNER)
        self.assertTrue(ok, msg)
        self.addAsyncCleanup(d.stop_private)

    async def pair(self, d=None, **k):
        st, body = await self.call("/login", {"pin": (d or self.d).new_key()}, **k)
        self.assertEqual(st, 200, body)
        return json.loads(body)

    def ws(self, path, token, login=OWNER):
        import websockets
        return websockets.connect(f"ws://{HOST}:{S.PRIVATE_PORT}{path}?token={token}", host="127.0.0.1",
                                  additional_headers={"Tailscale-User-Login": login} if login else {})


class WhoGetsIn(Base):
    async def test_only_the_owners_devices_reach_the_page(self):
        await self.on()
        self.assertEqual((await self.call("/login"))[0], 200)
        for why, k in {
            "someone else on the network": {"login": "other@example.com"},
            "no Tailscale account (tagged machine, Funnel, local program)": {"login": None},
            "another address for the same port (a web page's trick)": {"host": "127.0.0.1:18210"},
            "public Funnel traffic": {"extra": {"Tailscale-Funnel-Request": "?1"}},
        }.items():
            for path in ("/login", "/", "/static/img/icon-192.png"):
                self.assertEqual((await self.call(path, **k))[0], 403, why)
        key = self.d.new_key()
        self.assertEqual((await self.call("/login", {"pin": key}, login="other@example.com"))[0], 403)
        self.assertIn(key, self.d._pending_keys, "a refused request must not use up the code")

    async def test_websockets_are_guarded_too(self):
        await self.on()
        tok = (await self.pair())["token"]
        async with self.ws("/ws", tok) as w:
            self.assertTrue(json.loads(await w.recv())["type"])
        for path, t, login in (("/ws", tok, None), ("/ws", tok, "other@example.com"), ("/ws", "wrong", OWNER),
                               ("/ws/phone-audio", tok, None), ("/ws/phone-audio", "wrong", OWNER)):
            with self.assertRaises(Exception):
                async with self.ws(path, t, login) as w:
                    await w.recv()

    async def test_listens_on_this_computer_only(self):
        await self.on()
        self.assertEqual({s.getsockname()[0] for srv in self.d._private_server.servers for s in srv.sockets},
                         {"127.0.0.1"})
        self.assertFalse(self.d.running, "the same-Wi-Fi listeners stay off")

    async def test_wrong_codes_are_limited_per_phone(self):
        await self.on()
        codes = [(await self.call("/login", {"pin": "ZZZZZZ"}, ip="100.64.0.1"))[0] for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual((await self.call("/login", {"pin": "ZZZZZZ"}, ip="100.64.0.2"))[0], 401)


class RememberedPhones(Base):
    async def test_a_phone_stays_paired_across_a_restart(self):
        await self.on()
        dev = (await self.pair())["device_token"]
        f = self.tmp / "phones.json"
        self.assertEqual(os.stat(f).st_mode & 0o777, 0o600)
        self.assertNotIn(dev, f.read_text(), "only a hash may be stored")
        await self.d.stop_private()
        again = self.server()
        await self.on(again)
        st, body = await self.call("/api/device-login", {"device_token": dev})
        self.assertEqual(st, 200)
        self.assertEqual((await self.call("/api/files", token=json.loads(body)["token"]))[0], 200)
        self.assertEqual((await self.call("/api/device-login", {"device_token": "made-up"}))[0], 401)

    async def test_a_known_phone_is_not_locked_out_by_wrong_codes(self):
        await self.on()
        dev = (await self.pair())["device_token"]
        for _ in range(6):
            await self.call("/login", {"pin": "ZZZZZZ"})
        self.assertEqual((await self.call("/api/device-login", {"device_token": dev}))[0], 200)

    async def test_forget_signs_everyone_out_now(self):
        await self.on()
        d = await self.pair()
        async with self.ws("/ws", d["token"]) as w:
            await self.d.forget_phones()
            with self.assertRaises(Exception):
                for _ in range(5):
                    await asyncio.wait_for(w.recv(), 2)
        self.assertEqual((await self.call("/api/files", token=d["token"]))[0], 401)
        self.assertEqual((await self.call("/api/device-login", {"device_token": d["device_token"]}))[0], 401)
        self.assertFalse((self.tmp / "phones.json").exists())

    async def test_a_lost_phone_can_be_forgotten_while_the_link_is_off(self):
        await self.on()
        dev = (await self.pair())["device_token"]
        await self.d.stop_private()
        self.assertEqual(self.d.remembered, 1)
        await self.d.forget_phones()
        self.assertEqual(self.d.remembered, 0)
        await self.on()
        self.assertEqual((await self.call("/api/device-login", {"device_token": dev}))[0], 401)

    async def test_unused_phones_expire(self):
        await self.on()
        dev = (await self.pair())["device_token"]
        self.d._device_sessions[S._hash(dev)]["expires"] = time.time() - 1
        self.assertEqual((await self.call("/api/device-login", {"device_token": dev}))[0], 401)

    async def test_nothing_is_saved_in_same_wifi_mode(self):
        self.d._remember_phone("iPhone")
        self.assertFalse((self.tmp / "phones.json").exists())


class Approvals(Base):
    def card(self):
        return A.Card(title="Send this?", verb="Send", fields=[
            A.Field("to", "To", "Ravi <ravi@example.com>"), A.Field("text", "Message", "x" * 5000, True, True)])

    async def ask(self, timeout=20):
        """An action waits for approval, as a real one does. Returns (its decision, later; the phone's card)."""
        loop, d = asyncio.get_running_loop(), self.d

        class Player:
            def review_card(self, req):
                asyncio.run_coroutine_threadsafe(d.track_card(req), loop)
        result = loop.run_in_executor(None, A.ask, Player(), self.card(), timeout)
        for _ in range(100):
            if d._cards:
                break
            await asyncio.sleep(0.02)
        return result, d._card_msg(next(iter(d._cards)))

    async def answer(self, tok, c, approve, **k):
        return await self.call("/api/approve", {"id": c["id"], "rev": c["rev"], "approve": approve}, token=tok, **k)

    async def test_shows_everything_and_approves(self):
        await self.on()
        tok = (await self.pair())["token"]
        result, c = await self.ask()
        self.assertEqual([f["value"] for f in c["fields"]], ["Ravi <ravi@example.com>", "x" * 5000])
        self.assertEqual((await self.answer("wrong", c, True))[0], 401)
        self.assertEqual((await self.answer(tok, {**c, "id": "other"}, True))[0], 409)
        self.assertEqual((await self.call("/api/approve", {"id": c["id"], "rev": c["rev"], "approve": "yes"},
                                          token=tok))[0], 400)
        self.assertFalse(result.done())
        self.assertEqual((await self.answer(tok, c, True))[0], 200)
        r = await result
        self.assertTrue(r.approved); self.assertEqual(r.by, "phone")
        self.assertEqual((await self.answer(tok, c, True))[0], 409, "a card is answered once")

    async def test_a_changed_card_needs_reading_again(self):
        await self.on()
        tok = (await self.pair())["token"]
        result, c = await self.ask()
        A.pending().edit({"text": "something else"})
        st, body = await self.answer(tok, c, True)
        self.assertEqual((st, json.loads(body)["error"]), (409, "changed"))
        self.assertFalse(result.done())
        self.assertEqual((await self.answer(tok, c, False))[0], 200, "declining always works")
        self.assertFalse((await result).approved)

    async def test_no_answer_means_no(self):
        with mock.patch.object(A.PendingCard, "wait", lambda s: (s.event.wait(.3) or s.answer(False, "timeout"))
                               and s.decision):
            result, _ = await self.ask()
            self.assertFalse((await result).approved)

    async def test_a_phone_that_connects_late_sees_the_card_and_old_cards_never_come_back(self):
        await self.on()
        tok = (await self.pair())["token"]
        result, c = await self.ask()

        async def seen():
            got = []
            async with self.ws("/ws", tok) as w:
                try:
                    while True:
                        got.append(json.loads(await asyncio.wait_for(w.recv(), .6)))
                except asyncio.TimeoutError:
                    return [m["id"] for m in got if m["type"] == "card"]
        self.assertEqual(await seen(), [c["id"]])
        A.pending().answer(True, "click")
        await result
        await asyncio.sleep(.4)
        self.assertEqual(await seen(), [])


class Voice(Base):
    async def test_voice_goes_only_to_phones_that_asked(self):
        await self.on()
        tok = (await self.pair())["token"]
        async with self.ws("/ws", tok) as a, self.ws("/ws", tok) as b:
            await a.send(json.dumps({"type": "speaker", "on": True}))
            for _ in range(50):
                if self.d.has_speaker:
                    break
                await asyncio.sleep(.02)
            self.d.send_voice(b"\x01\x02" * 100)
            self.d.flush_voice()
            self.d.send_voice(b"\x03\x04")

            async def drain(w):
                got = []
                try:
                    while True:
                        got.append(await asyncio.wait_for(w.recv(), .5))
                except asyncio.TimeoutError:
                    return got
            got = await drain(a)
            self.assertEqual(got[-1], b"\x03\x04")
            self.assertIn("voice_flush", got[-2], "stopping drops what was still waiting")
            self.assertFalse([m for m in await drain(b) if isinstance(m, bytes)])
        for _ in range(50):
            if not self.d.has_speaker:
                break
            await asyncio.sleep(.02)
        self.assertFalse(self.d.has_speaker, "a phone that left gets nothing")

    async def test_every_sound_wakes_her(self):
        await self.on()
        tok, woke = (await self.pair())["token"], []
        self.d.set_wake_callback(lambda: woke.append(1))
        async with self.ws("/ws/phone-audio", tok) as w:
            await asyncio.sleep(.2)
            n = len(woke)
            await w.send(b"\0\0" * 640)
            await asyncio.sleep(.2)
        self.assertGreater(len(woke), n)

    async def test_a_stalled_phone_does_not_hold_raya_up(self):
        class Stalled:
            async def send_json(self, m):
                await asyncio.sleep(60)
        self.d._clients.add(Stalled())
        with mock.patch.object(S, "SEND_TIMEOUT_SECS", .1):
            await asyncio.wait_for(self.d.broadcast({"type": "status", "state": "active"}), 2)
        self.assertFalse(self.d._clients)

    async def test_end_of_turn_survives_a_full_queue(self):
        await self.on()
        tok = (await self.pair())["token"]
        async with self.ws("/ws/phone-audio", tok) as w:
            for _ in range(260):
                await w.send(b"\0\0" * 640)
            await w.send(b"")
            await asyncio.sleep(.4)
        items = []
        while not self.d._phone_audio_queue.empty():
            items.append(self.d._phone_audio_queue.get_nowait()["data"])
        self.assertEqual(items[-1], b"")


class WhereSheAnswers(unittest.TestCase):
    def raya(self, speaker=True):
        import main
        r = main.RayaLive.__new__(main.RayaLive)
        r._dashboard = mock.Mock(has_speaker=speaker)
        r._phone_active, r._input_from_phone, r._phone_play_until, r._loop = False, False, 0.0, None
        return r

    def test_she_answers_where_she_was_asked(self):
        r = self.raya()
        self.assertFalse(r._reply_goes_to_phone())
        r._input_from_phone = True
        self.assertTrue(r._reply_goes_to_phone())
        r._dashboard.has_speaker = False
        self.assertFalse(r._reply_goes_to_phone(), "a silent phone leaves her on the Mac")

    def test_stop_only_drops_the_answer_being_given(self):
        r = self.raya()
        r.audio, r._turn_done_event, r.ui = None, None, mock.Mock()
        r.set_speaking = lambda v: None
        r._awaiting_reply = False
        for still_coming in (True, False):
            r._answering = still_coming
            r.interrupt()
            self.assertEqual(r._interrupted, still_coming)

    def test_the_phone_mic_ignores_her_own_voice(self):
        r = self.raya()
        self.assertFalse(r._phone_may_echo())
        r._play_on_phone(bytes(48000))                   # one second
        self.assertTrue(r._phone_may_echo())
        r._quiet_phone()
        self.assertFalse(r._phone_may_echo())


class LockedMac(unittest.TestCase):
    def test_only_screen_work_is_refused(self):
        from actions import mac_actions
        from actions.mac import apple_apps, screen
        with mock.patch.object(screen, "is_locked", lambda: True), \
                mock.patch.object(apple_apps, "note", lambda *a: "Noted."):
            self.assertEqual(mac_actions.run("whatsapp_message", {"to": "x", "text": "y"}), screen.LOCKED)
            self.assertEqual(mac_actions.run("note", {"text": "milk"}), "Noted.")


class FakeTailscale:
    """Stands in for the `tailscale` command."""

    def __init__(self, serve=None, consent=False, state="Running"):
        self.serve, self.consent, self.state, self.calls = serve or {}, consent, state, []

    def __call__(self, args, timeout=10.0):
        self.calls.append(args)
        if args[0] == "status":
            return 0, json.dumps({"BackendState": self.state, "Self": {"DNSName": HOST + ".", "UserID": 7},
                                  "User": {"7": {"LoginName": "Me@Example.com"}}}), ""
        if args[1:] == ["status", "--json"]:
            return 0, json.dumps(self.serve), ""
        port = next(a for a in args if a.startswith("--https=")).split("=")[1]
        if args[-1] == "off":
            self.serve.get("Web", {}).pop(f"{HOST}:{port}", None)
            self.serve.get("TCP", {}).pop(port, None)
        elif self.consent:
            return -1, "", "Serve is not enabled on your tailnet.\nTo enable, visit:\n\n  https://login.tailscale.com/f/serve?node=abc\n"
        else:
            self.serve.setdefault("Web", {})[f"{HOST}:{port}"] = {"Handlers": {"/": {"Proxy": args[-1]}}}
            self.serve.setdefault("TCP", {})[port] = {"HTTPS": True}
        return 0, "", ""


class TailscaleLink(unittest.TestCase):
    def use(self, fake):
        for name, v in (("_run", fake), ("find_cli", lambda: "/x/tailscale")):
            p = mock.patch.object(T, name, v)
            p.start(); self.addCleanup(p.stop)
        return fake

    def test_states(self):
        with mock.patch.object(T, "find_cli", lambda: None):
            self.assertEqual(T.status().state, "missing")
        f = self.use(FakeTailscale())
        t = T.status()
        self.assertEqual((t.state, t.host, t.owner), ("ready", HOST, OWNER))
        f.state = "NeedsLogin"
        self.assertEqual(T.status().state, "signed_out")
        f.state = "Stopped"
        self.assertEqual(T.status().state, "stopped")

    def test_link_on_and_off(self):
        f = self.use(FakeTailscale())
        self.assertEqual(T.enable(HOST, 8010).url, f"https://{HOST}")
        n = len(f.calls)
        self.assertTrue(T.enable(HOST, 8010).ok)
        self.assertEqual(len(f.calls), n + 1, "already there: only looked")
        T.disable(HOST, 8010)
        self.assertFalse(f.serve["Web"])

    def test_leaves_other_things_alone(self):
        other = {"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}},
                 "TCP": {"443": {"HTTPS": True}}}
        f = self.use(FakeTailscale(other))
        self.assertEqual(T.enable(HOST, 8010).url, f"https://{HOST}:8443")
        T.disable(HOST, 8010)
        self.assertEqual(list(f.serve["Web"]), [f"{HOST}:443"])

    def test_never_public(self):
        ours = {"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8010"}}}},
                "TCP": {"443": {"HTTPS": True}}, "AllowFunnel": {f"{HOST}:443": True}}
        f = self.use(FakeTailscale(ours))
        link = T.enable(HOST, 8010)
        self.assertFalse(link.ok); self.assertIn("public", link.message)
        self.assertFalse([c for c in f.calls if "funnel" in c])

    def test_owner_is_asked_once_for_https(self):
        self.use(FakeTailscale(consent=True))
        link = T.enable(HOST, 8010)
        self.assertFalse(link.ok)
        self.assertEqual(link.consent_url, "https://login.tailscale.com/f/serve?node=abc")


if __name__ == "__main__":
    unittest.main()

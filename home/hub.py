"""
home/hub.py — what the ESP32 switches, and the line to it.

The board dials out to the hub and keeps that connection open; nothing ever
connects in to the house. So the same board works with the hub on the Mac (home
Wi-Fi) or in the cloud (cloud/worker.js speaks the same words) by changing one address in its secrets.h.

Messages are small JSON texts:
    board  {"t":"hello","id":"home","n":<random>}
    hub    {"t":"challenge","n":<random>,"h":HMAC(secret, "hub:" + board's n)}
    board  {"t":"auth","h":HMAC(secret, "board:" + hub's n)}
    hub    {"t":"ok"}
    board  {"t":"state","s":{"light1":1,"fan":0,…}}        after joining and after every change
    hub    {"t":"set","s":{"light1":1}}
Both sides prove they know the secret and it is never sent.

What the phone shows is what the board reported, never what was asked for. A
command that can't be delivered now is refused, not kept: nobody wants a socket
switching on an hour later.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from difflib import SequenceMatcher
from pathlib import Path

BOARD_PORT = 8020
ANSWER_SECS = 3.0          # how long a switch may take before we say it didn't answer
AUTH_SECS = 8.0
CONFIG_FILE = Path(__file__).resolve().parent.parent / "config" / "home.json"

DEFAULT_DEVICES = [
    {"id": "fan", "name": "Fan", "kind": "fan"},
    *({"id": f"light{n}", "name": f"Light {n}", "kind": "light"} for n in (1, 2, 3)),
    *({"id": f"switch{n}", "name": f"Switch {n}", "kind": "switch"} for n in (1, 2, 3)),
    *({"id": f"charge{n}", "name": f"Charging {n}", "kind": "charge"} for n in (1, 2)),
]


class HomeError(Exception):
    """Something the person should be told, in words they can act on."""

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code


def _mac(secret: str, text: str) -> str:
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


class Hub:
    say_secs = ANSWER_SECS + 2

    def __init__(self, path: Path = CONFIG_FILE):
        self._path = Path(path)
        self._ws = None
        self._state: dict[str, bool] = {}          # only what the board reported since it joined
        self._changed = asyncio.Event()
        self._listeners: list = []
        self._server = None
        self._server_task = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._load()

    # ── what's installed ─────────────────────────────────────────────────
    def _read(self) -> dict:
        try:
            d = json.loads(self._path.read_text("utf-8"))
        except (OSError, ValueError):
            d = {}
        return d if isinstance(d, dict) else {}

    def _load(self) -> None:
        d = self._read()
        names = d.get("names") if isinstance(d.get("names"), dict) else {}
        self.secret = str(d.get("secret") or "")
        self.devices = [{**x, "name": str(names.get(x["id"]) or x["name"])} for x in DEFAULT_DEVICES]

    def _save(self) -> None:
        saved = self._read()                       # the setup tools write here too, maybe since we started
        self.secret = self.secret or str(saved.get("secret") or "")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({**saved, "secret": self.secret, "names": {d["id"]: d["name"] for d in self.devices}}, f, indent=2)
        os.replace(tmp, self._path)

    def ensure_secret(self) -> str:
        if not self.secret:
            self.secret = secrets.token_hex(32)
            self._save()
        return self.secret

    async def rename(self, device_id: str, name: str) -> None:
        d = self._get(device_id)
        name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(name))).strip()[:24]
        if not name:
            raise HomeError("name", "A name can't be empty.")
        if any(o is not d and o["name"].lower() == name.lower() for o in self.devices):
            raise HomeError("name", f"Something else is already called {name}.")
        d["name"] = name
        self._save()
        self._tell()

    def _get(self, device_id: str) -> dict:
        for d in self.devices:
            if d["id"] == device_id:
                return d
        raise HomeError("unknown", "There's no such device.")

    def find(self, spoken: str) -> dict | None:
        """The device someone means by "light two", "the fan" or a slightly misheard name."""
        words = {"one": "1", "two": "2", "to": "2", "too": "2", "three": "3", "first": "1", "second": "2", "third": "3"}

        def norm(s: str) -> str:
            s = re.sub(r"[^\w\s]", " ", s.lower())
            s = re.sub(r"\b(the|my|please|port|socket)\b", " ", s)
            return " ".join(words.get(w, w) for w in s.split())

        want = norm(spoken or "")
        if not want:
            return None
        for alias in (lambda d: d["name"], lambda d: re.sub(r"(\d)", r" \1", d["id"])):   # real names first
            for d in self.devices:
                if want == norm(alias(d)):
                    return d
        scored = sorted(((SequenceMatcher(None, want, norm(d["name"])).ratio(), d) for d in self.devices),
                        key=lambda x: -x[0])
        # Two names that fit equally well is a question for the person, not a guess.
        if scored[0][0] >= .8 and scored[0][0] - scored[1][0] >= .1 and \
                re.findall(r"\d", want) == re.findall(r"\d", norm(scored[0][1]["name"])):
            return scored[0][1]
        return None

    # ── state ────────────────────────────────────────────────────────────
    @property
    def online(self) -> bool:
        return self._ws is not None

    def snapshot(self) -> dict:
        return {"online": self.online, "ready": bool(self.secret),
                "devices": [{**d, "on": self._state.get(d["id"])} for d in self.devices]}

    def on_change(self, fn) -> None:
        """fn(snapshot) runs on the event loop whenever something changes."""
        self._listeners.append(fn)

    def _tell(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()
        snap = self.snapshot()
        for fn in self._listeners:
            fn(snap)

    async def set(self, want: dict[str, bool]) -> None:
        """Switch things and wait until the board says it happened."""
        for k in want:
            self._get(k)
        ws = self._ws
        if ws is None:
            raise HomeError("offline", "The ESP32 isn't connected.")
        if all(self._state.get(k) is v for k, v in want.items()):
            return
        end = time.monotonic() + ANSWER_SECS
        try:
            await asyncio.wait_for(ws.send_text(json.dumps({"t": "set", "s": {k: int(v) for k, v in want.items()}})),
                                   ANSWER_SECS)
            while not all(self._state.get(k) is v for k, v in want.items()):
                if self._ws is not ws:
                    raise HomeError("offline", "The ESP32 disconnected before it answered.")
                await asyncio.wait_for(self._changed.wait(), max(.01, end - time.monotonic()))
        except HomeError:
            raise
        except Exception:
            raise HomeError("timeout", "The ESP32 didn't confirm it. Check the device itself.") from None

    async def all_off(self) -> None:
        await self.set({d["id"]: False for d in self.devices})

    # ── the board's connection ───────────────────────────────────────────
    async def serve_board(self, ws) -> None:
        """One board, from hello to goodbye. `ws` is a Starlette WebSocket."""
        await ws.accept()
        try:
            if not await asyncio.wait_for(self._handshake(ws), AUTH_SECS):
                await ws.close(code=4001)
                return
        except Exception:
            try:
                await ws.close(code=4001)
            except Exception:
                pass
            return
        old, self._ws, self._state = self._ws, ws, {}
        self._loop = asyncio.get_running_loop()
        if old is not None:                         # the board restarted; its old line is dead
            asyncio.create_task(self._close(old))
        print("[Home] ESP32 connected.")
        self._tell()
        try:
            while True:
                m = self._parse(await ws.receive_text())
                if self._ws is not ws:
                    return
                if m.get("t") == "state" and isinstance(m.get("s"), dict):
                    known = {d["id"] for d in self.devices}
                    self._state.update({k: bool(v) for k, v in m["s"].items() if k in known})
                    self._tell()
        except Exception:
            pass                                    # went away
        finally:
            if self._ws is ws:
                self._ws, self._state = None, {}
                print("[Home] ESP32 disconnected.")
                self._tell()

    @staticmethod
    async def _close(ws) -> None:
        try:
            await ws.close(code=4000)
        except Exception:
            pass

    @staticmethod
    def _parse(text: str) -> dict:
        if len(text) > 2048:
            return {}
        try:
            m = json.loads(text)
        except ValueError:
            return {}
        return m if isinstance(m, dict) else {}

    async def _handshake(self, ws) -> bool:
        if not self.secret:
            return False
        hello = self._parse(await ws.receive_text())
        theirs = str(hello.get("n") or "")
        if hello.get("t") != "hello" or not 16 <= len(theirs) <= 128:
            return False
        mine = secrets.token_hex(16)
        await ws.send_text(json.dumps({"t": "challenge", "n": mine, "h": _mac(self.secret, "hub:" + theirs)}))
        auth = self._parse(await ws.receive_text())
        if auth.get("t") != "auth" or not hmac.compare_digest(str(auth.get("h") or "").encode(),
                                                              _mac(self.secret, "board:" + mine).encode()):
            print("[Home] Refused a board with the wrong secret.")
            return False
        await ws.send_text('{"t":"ok"}')
        return True

    # ── listening for the board ──────────────────────────────────────────
    def board_app(self):
        """A web app with exactly one door: the board's. Nothing of Raya's is reachable here."""
        from starlette.applications import Starlette
        from starlette.routing import WebSocketRoute
        return Starlette(routes=[WebSocketRoute("/board", self.serve_board)])

    async def listen(self, host: str = "0.0.0.0", port: int = BOARD_PORT) -> bool:
        """Only once a board has been set up; before that no port is opened."""
        self._loop = asyncio.get_running_loop()
        if not self.secret or self._server is not None:
            return False
        import socket
        import uvicorn
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError as e:
            s.close()
            print(f"[Home] Can't listen for the ESP32 on port {port}: {e.strerror}.")
            return False
        # A dead Wi-Fi link says nothing, so ask every 10 s and drop it if there's no reply.
        self._server = uvicorn.Server(uvicorn.Config(self.board_app(), log_level="warning", access_log=False,
                                                     ws_ping_interval=10, ws_ping_timeout=10, ws_max_size=4096,
                                                     limit_concurrency=20, lifespan="off"))
        self._server.install_signal_handlers = lambda: None
        self._server_task = asyncio.create_task(self._server.serve(sockets=[s]))
        print(f"[Home] Listening for the ESP32 on port {port}.")
        return True

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
            await asyncio.gather(self._server_task, return_exceptions=True)
            self._server = self._server_task = None

    # ── for Raya's voice (called from a worker thread) ───────────────────
    def say(self, action: str, device: str = "") -> str:
        """Do what was asked and return what actually happened."""
        action = (action or "").strip().lower().replace(" ", "_")
        if not self.secret:
            return "No ESP32 has been set up yet. The steps are in docs/home-control.md."
        if action in ("status", "list"):
            if not self.online:
                return "The ESP32 isn't connected, so I can't see what's on."
            on = [d["name"] for d in self.devices if self._state.get(d["id"])]
            return ("On now: " + ", ".join(on) if on else "Everything is off") + ". Devices: " + \
                ", ".join(d["name"] for d in self.devices) + "."
        if action not in ("on", "off", "turn_on", "turn_off"):
            return "I can turn things on or off, or say what's on."
        on = action.endswith("on")
        key = re.sub(r"[^a-z ]", "", (device or "").lower())
        key = " ".join(w for w in key.split() if w not in ("all", "the", "my", "of")) or key.strip()
        kinds = {"lights": "light", "switches": "switch", "charging": "charge", "charging ports": "charge",
                 "charging points": "charge", "chargers": "charge"}
        if key in kinds and not re.search(r"\d", device):
            chosen, label = [d for d in self.devices if d["kind"] == kinds[key]], key
        elif key in ("everything", "all", "devices"):
            if on:
                return "I won't switch everything on at once. Which one?"
            chosen, label = self.devices, "everything"
        else:
            d = self.find(device)
            if d is None:
                return f"I don't know which one that is. There's {', '.join(d['name'] for d in self.devices)}."
            chosen, label = [d], d["name"]
        if self._loop is None:
            return "The ESP32 isn't connected."
        try:
            asyncio.run_coroutine_threadsafe(self.set({d["id"]: on for d in chosen}), self._loop).result(self.say_secs)
        except HomeError as e:
            return f"{'Not confirmed' if e.code == 'timeout' else 'Not done'}. {e}"
        except Exception:                          # it may still happen, so don't say it didn't
            return "Not confirmed. There was no answer in time. Check the device itself."
        return f"{label[:1].upper() + label[1:]} {'on' if on else 'off'}. The ESP32 confirmed it."

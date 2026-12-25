"""
home/cloud.py — the same Home, when the ESP32 is connected to cloud/ instead of this Mac.

The board has one line at a time. Once tools/home_cloud_setup.py has put the switches
online, that line goes there, and Raya on the Mac asks the server like a phone does.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import time

from home.hub import CONFIG_FILE, Hub, HomeError

LOOK_SECS = 45


def open_hub(path=None) -> Hub:
    hub = Hub(path) if path else Hub()
    c = hub._read().get("cloud")
    if isinstance(c, dict) and str(c.get("url", "")).startswith("https://") and c.get("key"):
        return CloudHub(hub._path)
    return hub


class CloudHub(Hub):
    say_secs = 10

    def __init__(self, path=CONFIG_FILE):
        super().__init__(path)
        c = self._read().get("cloud") or {}
        self.url, self._key = str(c.get("url", "")).rstrip("/"), str(c.get("key", ""))
        self._online = False
        self._line = None                          # the live connection's task

    @property
    def online(self) -> bool:
        return self._online

    def _took(self, m: dict) -> None:
        """The server's word on what's there and what's on."""
        got = {d["id"]: d for d in m.get("devices", []) if isinstance(d, dict) and "id" in d}
        if not got:
            return
        before = [d["name"] for d in self.devices]
        for d in self.devices:
            d["name"] = str(got.get(d["id"], d).get("name") or d["name"])
        if before != [d["name"] for d in self.devices]:
            try:
                self._save()                       # so the names are still here if Home comes back to this Mac
            except OSError:
                pass
        self._online = bool(m.get("online"))
        self._state = {k: d["on"] for k, d in got.items() if isinstance(d.get("on"), bool)} if self._online else {}
        self._tell()

    def _ssl(self):
        import certifi
        return ssl.create_default_context(cafile=certifi.where()) if self.url.startswith("https") else None

    async def listen(self, *_a, **_k) -> bool:
        self._loop = asyncio.get_running_loop()
        if self._line is None:
            self._line = asyncio.create_task(self._follow())
        return True

    async def _follow(self) -> None:
        """Keep a line open so the Home tab changes when a phone elsewhere switches something."""
        import websockets
        wait, told = 2, False
        while True:
            began = time.monotonic()
            try:
                async with websockets.connect("ws" + self.url[4:] + "/api/live", ssl=self._ssl(), open_timeout=10,
                                              max_size=16384, additional_headers={"Authorization": f"Bearer {self._key}"}) as ws:
                    print("[Home] Connected to the Home server.")
                    told = False
                    while True:
                        try:
                            self._took(json.loads(await asyncio.wait_for(ws.recv(), LOOK_SECS)))
                        except asyncio.TimeoutError:
                            await ws.send("look")            # also how we learn that the board lost power
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if not told:
                    told = True
                    code = getattr(getattr(e, "response", None), "status_code", None)
                    print("[Home] The Home server refused this Mac's key. Run tools/home_cloud_setup.py again, then restart Raya."
                          if code == 401 else f"[Home] Can't reach the Home server ({type(e).__name__}). Still trying.")
            if self._online:
                self._online, self._state = False, {}
                self._tell()
            wait = 2 if time.monotonic() - began > 60 else min(wait * 2, 60)
            await asyncio.sleep(wait)

    async def _ask(self, path: str, body: dict) -> None:
        import requests

        def post():
            return requests.post(f"{self.url}/api/home/{path}", json=body, timeout=(3, 6), allow_redirects=False,
                                 headers={"Authorization": f"Bearer {self._key}"})
        try:
            r = await asyncio.to_thread(post)
            m = r.json()
        except Exception:
            raise HomeError("timeout", "The Home server didn't answer. Check the device itself.") from None
        self._took(m)
        if r.status_code != 200:
            raise HomeError(str(m.get("error") or "server"), str(m.get("text") or "The Home server refused that."))

    async def set(self, want: dict[str, bool]) -> None:
        for k in want:
            self._get(k)
        await self._ask("set", {"set": want})

    async def rename(self, device_id: str, name: str) -> None:
        self._get(device_id)
        await self._ask("rename", {"id": device_id, "name": str(name)})

    async def stop(self) -> None:
        if self._line is not None:
            self._line.cancel()
            await asyncio.gather(self._line, return_exceptions=True)
            self._line = None

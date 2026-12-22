"""
home/server.py — the Home switches on a small server, so they work with the Mac off.

It holds only home/hub.py and the Home page: nothing here can reach the Mac. It listens on
the server itself; Caddy in front of it owns the public address and the encryption. Doors:
    the page     anyone can load it, and without a paired phone it can do nothing
    /api/…       a paired phone (cookie) or Raya on the Mac (bearer key)
    /board       the ESP32, which proves itself in a header and again in the hub's handshake

    python -m home.server <keys.json> <data folder> <page folder>
keys.json: {"url": "https://…", "app_key": "…", "board_secret": "…"}
"""

from __future__ import annotations

import asyncio
import hmac
import json
import sys
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnect

from home.hub import Hub, HomeError, _mac

PORT = 8030
COOKIE = "__Host-raya_home"
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
                               "connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex",
    "Cache-Control": "no-cache",
}


def _same(a: str | None, b: str) -> bool:
    return hmac.compare_digest((a or "").encode(), b.encode())


class HomeServer:
    def __init__(self, url: str, app_key: str, board_secret: str, data: Path, page: Path | None = None):
        if min(len(app_key), len(board_secret)) < 32:
            raise ValueError("The keys are missing or too short.")
        self.url, self._key, self._session = url.rstrip("/"), app_key, _mac(app_key, "phone")
        self.hub = Hub(Path(data) / "home.json")
        self.hub.secret = board_secret
        self.hub.on_change(self._tell)
        self._door = _mac(board_secret, "door")
        self._phones: dict = {}                    # each open page and what it still has to be told
        routes = [Route("/api/pair", self.pair, methods=["POST"]), Route("/api/state", self.state),
                  Route("/api/home/set", self.set, methods=["POST"]),
                  Route("/api/home/rename", self.rename, methods=["POST"]),
                  WebSocketRoute("/api/live", self.live), WebSocketRoute("/board", self.board)]
        if page:
            routes.append(Mount("/", StaticFiles(directory=page, html=True)))
        self.app = Starlette(routes=routes)

    # ── who's asking ─────────────────────────────────────────────────────
    def _allowed(self, c, changes: bool = True) -> int:
        """0 if this phone or Mac may go on, or the refusal."""
        if _same(c.headers.get("authorization"), f"Bearer {self._key}"):
            return 0
        if not _same(c.cookies.get(COOKIE), self._session):
            return 401
        # Not another website using this phone's cookie.
        return 403 if changes and c.headers.get("origin") != self.url else 0

    @staticmethod
    async def _body(req: Request) -> dict:
        if int(req.headers.get("content-length") or 9999) > 2048:
            return {}
        try:
            b = await req.json()
        except ValueError:
            return {}
        return b if isinstance(b, dict) else {}

    async def pair(self, req: Request):
        if req.headers.get("origin") != self.url:
            return JSONResponse({"error": "origin"}, 403)
        if not _same(str((await self._body(req)).get("key") or ""), self._key):
            return JSONResponse({"error": "pair"}, 401)
        r = JSONResponse({"ok": True})
        r.set_cookie(COOKIE, self._session, max_age=34560000, path="/", secure=True, httponly=True, samesite="strict")
        return r

    # ── the switches ─────────────────────────────────────────────────────
    def _snap(self) -> dict:
        return {"type": "home", **self.hub.snapshot()}

    async def state(self, req: Request):
        no = self._allowed(req, changes=False)
        return JSONResponse({"error": "unpaired"}, no) if no else JSONResponse(self._snap())

    async def _do(self, req: Request, act):
        no = self._allowed(req)
        if no:
            return JSONResponse({"error": "unpaired" if no == 401 else "origin"}, no)
        try:
            await act(await self._body(req))
        except HomeError as e:
            return JSONResponse({"ok": False, "error": e.code, "text": str(e), **self._snap()}, 409)
        return JSONResponse({"ok": True, **self._snap()})

    async def set(self, req: Request):
        async def act(b):
            want = b.get("set") if "set" in b else {str(b.get("id")): b.get("on")}
            if want == {"all": False}:
                return await self.hub.all_off()
            if not isinstance(want, dict) or not want or not all(isinstance(v, bool) for v in want.values()):
                raise HomeError("bad", "Say which one, and on or off.")
            await self.hub.set(want)
        return await self._do(req, act)

    async def rename(self, req: Request):
        return await self._do(req, lambda b: self.hub.rename(str(b.get("id", "")), str(b.get("name", ""))))

    # ── the lines ────────────────────────────────────────────────────────
    def _tell(self, _snap: dict) -> None:
        for changed in self._phones.values():
            changed.set()

    async def live(self, ws):
        if self._allowed(ws):
            return await ws.close(code=4001)       # before accepting, so it's a plain refusal
        await ws.accept()
        changed = self._phones[ws] = asyncio.Event()
        changed.set()

        async def tell():
            while True:
                await changed.wait()
                changed.clear()                    # a slow phone gets the latest state, not a backlog
                await ws.send_json(self._snap())
        t = asyncio.create_task(tell())
        try:
            while True:
                if await ws.receive_text() == "look":
                    changed.set()
        except (WebSocketDisconnect, RuntimeError, KeyError):
            pass
        finally:
            self._phones.pop(ws, None)
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    async def board(self, ws):
        if not _same(ws.headers.get("x-raya-board"), self._door):
            return await ws.close(code=4001)
        await self.hub.serve_board(ws)

    async def __call__(self, scope, receive, send):
        async def with_headers(m):
            if m["type"] == "http.response.start":
                m["headers"] = [*m.get("headers", []), *((k.lower().encode(), v.encode()) for k, v in HEADERS.items())]
            await send(m)
        await self.app(scope, receive, with_headers if scope["type"] == "http" else send)


def main(keys: str, data: str, page: str, port: int = PORT) -> None:
    import uvicorn
    k = json.loads(Path(keys).read_text("utf-8"))
    app = HomeServer(k["url"], k["app_key"], k["board_secret"], Path(data), Path(page))
    # Asks every line for a sign of life, so a board that lost power shows as gone within 20 s.
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, lifespan="off",
                ws_ping_interval=10, ws_ping_timeout=10, ws_max_size=4096, limit_concurrency=200)


if __name__ == "__main__":
    main(*sys.argv[1:4], *map(int, sys.argv[4:5]))

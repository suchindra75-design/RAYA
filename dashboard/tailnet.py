"""
dashboard/tailnet.py — reach the phone page from anywhere, through Tailscale.

Tailscale is a private network between the owner's own devices. `tailscale
serve` gives this computer an HTTPS address that only devices on that network
can open, and passes requests to Raya's page on 127.0.0.1. Nothing is opened
on the router and nothing is reachable from the public internet; Tailscale's
public option (Funnel) is never used, and a port that has it on is refused.

Everything here shells out to the `tailscale` command, so call it off the
event loop. Raya never installs Tailscale or signs in: the owner does that.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass

SERVE_PORTS = (443, 8443)          # the first one nobody else is using
_MAC_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
_PATHS = ("/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale", _MAC_APP_CLI)
_CONSENT = re.compile(r"https://login\.tailscale\.com/\S+")

DOWNLOAD_URL = "https://tailscale.com/download"


@dataclass
class Tailnet:
    state: str                 # missing | stopped | signed_out | ready | error
    message: str = ""
    host: str = ""             # this computer's name on the private network
    owner: str = ""            # the Tailscale account this computer is signed in to


@dataclass
class Link:
    ok: bool
    url: str = ""
    message: str = ""
    consent_url: str = ""      # the owner must allow HTTPS here once


def find_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return next((p for p in _PATHS if os.access(p, os.X_OK)), None)


def _run(args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    """(exit code, stdout, stderr). -1 when it didn't finish in time, with what it printed so far."""
    cli = find_cli()
    if cli is None:
        return 127, "", "Tailscale isn't installed."
    # The Mac app's own binary acts as the command-line tool when told to.
    env = {**os.environ, "TAILSCALE_BE_CLI": "1"}
    try:
        r = subprocess.run([cli, *args], capture_output=True, text=True, timeout=timeout, env=env,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        def _s(b):
            return b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")
        return -1, _s(e.stdout), _s(e.stderr)
    except OSError as e:
        return 126, "", str(e)


def status() -> Tailnet:
    if find_cli() is None:
        return Tailnet("missing", "Tailscale isn't installed on this Mac.")
    code, out, err = _run(["status", "--json"])
    try:
        d = json.loads(out)
    except ValueError:
        return Tailnet("stopped", "Tailscale isn't running. Open the Tailscale app."
                       if code != 126 else f"Tailscale couldn't be started: {err[:120]}")
    state = d.get("BackendState", "")
    if state in ("NeedsLogin", "NoState", "NeedsMachineAuth"):
        return Tailnet("signed_out", "Sign in to Tailscale on this Mac.")
    if state != "Running":
        return Tailnet("stopped", "Tailscale is turned off. Turn it on in the Tailscale app.")
    me = d.get("Self") or {}
    host = str(me.get("DNSName") or "").rstrip(".").lower()
    user = (d.get("User") or {}).get(str(me.get("UserID"))) or {}
    owner = str(user.get("LoginName") or "").lower()
    if not host or not owner or owner == "tagged-devices":
        # Without an owner the page couldn't tell the owner's phone from anyone else's.
        return Tailnet("error", "Tailscale didn't say whose Mac this is, so the link stays off.")
    return Tailnet("ready", "", host, owner)


def _serve_config() -> dict:
    _, out, _ = _run(["serve", "status", "--json"])
    try:
        d = json.loads(out)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _handlers(cfg: dict, host: str, port: int) -> dict:
    return ((cfg.get("Web") or {}).get(f"{host}:{port}") or {}).get("Handlers") or {}


def _is_ours(cfg: dict, host: str, port: int, local_port: int) -> bool:
    h = _handlers(cfg, host, port)
    return set(h) == {"/"} and str((h["/"] or {}).get("Proxy", "")).rstrip("/") == f"http://127.0.0.1:{local_port}"


def _is_public(cfg: dict, host: str, port: int) -> bool:
    return bool((cfg.get("AllowFunnel") or {}).get(f"{host}:{port}"))


def _url(host: str, port: int) -> str:
    return f"https://{host}" + ("" if port == 443 else f":{port}")


def enable(host: str, local_port: int) -> Link:
    """Point https://<host> at 127.0.0.1:<local_port>, leaving any other Serve setup alone."""
    cfg = _serve_config()
    for port in SERVE_PORTS:
        if _is_ours(cfg, host, port, local_port):
            if _is_public(cfg, host, port):
                return Link(False, message="Tailscale Funnel would make this page public, so the link stays off. "
                                           f"Turn Funnel off for port {port} and try again.")
            return Link(True, _url(host, port))
    taken = {str(p) for p in (cfg.get("TCP") or {})}
    port = next((p for p in SERVE_PORTS if str(p) not in taken and not _is_public(cfg, host, p)), None)
    if port is None:
        return Link(False, message="Tailscale is already sharing something else on ports 443 and 8443.")
    code, out, err = _run(["serve", "--bg", f"--https={port}", f"http://127.0.0.1:{local_port}"], timeout=20)
    said = f"{out}\n{err}"
    ask = _CONSENT.search(said)
    if code != 0:
        if ask:
            return Link(False, message="Tailscale needs your OK once to use HTTPS.", consent_url=ask.group(0))
        return Link(False, message=f"Tailscale couldn't set up the link: {said.strip()[:160] or 'no answer'}")
    cfg = _serve_config()                       # trust what Tailscale reports, not the exit code
    if not _is_ours(cfg, host, port, local_port):
        return Link(False, message="Tailscale didn't keep the link. Open the Tailscale app and try again.")
    if _is_public(cfg, host, port):
        _run(["serve", f"--https={port}", "off"])
        return Link(False, message="Tailscale Funnel is on for this port, so the link was turned off again.")
    return Link(True, _url(host, port))


def disable(host: str, local_port: int) -> None:
    """Remove only the link Raya made."""
    cfg = _serve_config()
    for port in SERVE_PORTS:
        if _is_ours(cfg, host, port, local_port):
            _run(["serve", f"--https={port}", "off"])

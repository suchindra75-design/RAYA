"""Launch and focus apps, open URLs, wait for windows."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from . import ax

_APP_DIRS = [Path("/Applications"), Path("/System/Applications"),
             Path("/System/Applications/Utilities"), Path.home() / "Applications",
             Path("/Applications/Utilities")]

# Spoken names → the app's real name on macOS.
_SYNONYMS = {
    "chrome": "Google Chrome", "google chrome": "Google Chrome", "gmail": "Google Chrome",
    "whatsapp": "WhatsApp", "whats app": "WhatsApp", "facetime": "FaceTime", "face time": "FaceTime",
    "imessage": "Messages", "messages": "Messages", "sms": "Messages", "mail": "Mail",
    "calendar": "Calendar", "notes": "Notes", "music": "Music", "apple music": "Music",
    "spotify": "Spotify", "finder": "Finder", "settings": "System Settings",
    "system preferences": "System Settings", "terminal": "Terminal", "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code", "code": "Visual Studio Code", "safari": "Safari",
    "contacts": "Contacts", "textedit": "TextEdit", "text edit": "TextEdit",
}


def resolve_name(name: str) -> str:
    n = (name or "").strip()
    return _SYNONYMS.get(n.lower(), n)


def app_path(name: str) -> Path | None:
    n = resolve_name(name)
    for d in _APP_DIRS:
        p = d / f"{n}.app"
        if p.exists():
            return p
    low = n.lower()
    for d in _APP_DIRS:
        try:
            for p in d.glob("*.app"):
                if p.stem.lower() == low:
                    return p
        except OSError:
            continue
    return None


def _open(args: list[str], timeout: float = 15) -> bool:
    try:
        r = subprocess.run(["/usr/bin/open", *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0
    except Exception:
        return False


def launch(name: str, wait_window: bool = True, timeout: float = 12.0):
    """Open (or bring forward) an app. Returns its NSRunningApplication or None."""
    n = resolve_name(name)
    p = app_path(n)
    ok = _open(["-a", str(p)]) if p else _open(["-a", n])
    if not ok:
        return None
    app = ax.wait_for(lambda: ax.find_running(n), timeout=timeout)
    if app is None:
        return None
    if wait_window:
        ax.wait_for(lambda: ax.windows(app), timeout=timeout)
    return app


def focus(app) -> bool:
    """Bring an already running app to the front and wait until it is frontmost."""
    if app is None:
        return False
    bundle = str(app.bundleIdentifier() or "")
    if bundle:
        _open(["-b", bundle])
    else:
        app.activateWithOptions_(1 << 1)
    return bool(ax.wait_for(lambda: (ax.frontmost_app() is not None and
                                     ax.frontmost_app().processIdentifier() == app.processIdentifier()),
                            timeout=5))


def open_url(url: str, app_name: str | None = None) -> bool:
    if app_name:
        p = app_path(app_name)
        return _open(["-a", str(p) if p else resolve_name(app_name), url])
    return _open([url])


def osascript(script: str, timeout: float = 30) -> tuple[bool, str]:
    """Run AppleScript. Returns (ok, stdout-or-error). Arguments must be passed in,
    never formatted into the script text, so use run_applescript() for user data."""
    try:
        r = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "AppleScript timed out"
    return (r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip())


def run_applescript(script: str, *args: str, timeout: float = 30) -> tuple[bool, str]:
    """Run an AppleScript whose `on run argv` handler receives args as strings.

    User-provided text (names, message bodies) only ever travels as argv, so a
    quote or `"; do shell script …` inside it cannot change the script."""
    try:
        r = subprocess.run(["/usr/bin/osascript", "-", *args], input=script,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "AppleScript timed out"
    return (r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip())

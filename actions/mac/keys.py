"""
Keyboard, mouse and clipboard through Quartz events.

Coordinates are screen points with a top-left origin (the same space as AX
frames). Needs the Accessibility permission to post events.
"""

from __future__ import annotations

import time

import AppKit
import Quartz

_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
    "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
    "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51,
    "escape": 53, "esc": 53, "forwarddelete": 117, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
_ALIASES = {"arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
            "page_up": "pageup", "page_down": "pagedown", "del": "forwarddelete", "ret": "return"}
_MODS = {
    "cmd": Quartz.kCGEventFlagMaskCommand, "command": Quartz.kCGEventFlagMaskCommand,
    "meta": Quartz.kCGEventFlagMaskCommand, "super": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate, "option": Quartz.kCGEventFlagMaskAlternate,
    "opt": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl, "control": Quartz.kCGEventFlagMaskControl,
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
}

_TAP = Quartz.kCGHIDEventTap


class WrongTarget(RuntimeError):
    """The event would land in a different app than the one we meant."""


def _post(ev, pid: int) -> None:
    # Keyboard events always go straight to one app's queue, never to "whatever
    # is in front", so a stray keystroke can't land in another window. Callers
    # bring the app forward first and check the result through AX afterwards.
    if not pid:
        raise WrongTarget("no target app for the key event")
    Quartz.CGEventPostToPid(int(pid), ev)


def parse_combo(combo: str) -> tuple[int, int]:
    """'cmd+shift+a' → (keycode, flags). Raises ValueError for unknown keys."""
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty key combination")
    flags = 0
    for m in parts[:-1]:
        if m not in _MODS:
            raise ValueError(f"unknown modifier '{m}'")
        flags |= _MODS[m]
    key = _ALIASES.get(parts[-1], parts[-1])
    if key in _MODS and len(parts) == 1:
        raise ValueError("a modifier on its own is not a key press")
    if key not in _KEYCODES:
        raise ValueError(f"unknown key '{parts[-1]}'")
    return _KEYCODES[key], flags


def is_send_key(combo: str) -> bool:
    """Return/Enter with or without cmd: the keys that send a message or submit a form."""
    try:
        code, flags = parse_combo(combo)
    except ValueError:
        return False
    return code == 36 and not (flags & Quartz.kCGEventFlagMaskShift)


def press(combo: str, pid: int) -> None:
    code, flags = parse_combo(combo)
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        _post(ev, pid)
        time.sleep(0.02)
    time.sleep(0.05)


def type_text(text: str, pid: int, delay: float = 0.012) -> None:
    """Type text as unicode key events, one character per key press. Newlines
    become Shift+Return so they never send a chat message by accident; use
    paste() for long text.

    One character per event matters: text fields accept several characters in
    one event, but keypad-style apps such as Calculator read only the first
    ("128*7=" arrived as "1")."""
    for i, line in enumerate(text.split("\n")):
        if i:
            press("shift+return", pid)
        for ch in line:
            code = _KEYCODES.get(ch.lower(), 0) if len(ch.lower()) == 1 else 0
            for down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
                Quartz.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
                _post(ev, pid)
            time.sleep(delay)


# ── clipboard ─────────────────────────────────────────────────────────────────

def clipboard_text() -> str:
    pb = AppKit.NSPasteboard.generalPasteboard()
    return str(pb.stringForType_(AppKit.NSPasteboardTypeString) or "")


def _snapshot_clipboard() -> list[dict]:
    pb = AppKit.NSPasteboard.generalPasteboard()
    saved = []
    for item in pb.pasteboardItems() or []:
        d = {}
        for t in item.types() or []:
            data = item.dataForType_(t)
            if data is not None:
                d[t] = data
        saved.append(d)
    return saved


def _restore_clipboard(saved: list[dict]) -> None:
    pb = AppKit.NSPasteboard.generalPasteboard()
    pb.clearContents()
    if not saved:
        return
    items = []
    for d in saved:
        it = AppKit.NSPasteboardItem.alloc().init()
        for t, data in d.items():
            it.setData_forType_(data, t)
        items.append(it)
    pb.writeObjects_(items)


def paste(text: str, pid: int, restore: bool = True) -> None:
    """Paste text into the focused field, then put the old clipboard back."""
    saved = _snapshot_clipboard() if restore else None
    pb = AppKit.NSPasteboard.generalPasteboard()
    pb.clearContents()
    pb.setString_forType_(text, AppKit.NSPasteboardTypeString)
    time.sleep(0.05)
    press("cmd+v", pid)
    time.sleep(0.35)          # let the target app read the clipboard first
    if restore:
        _restore_clipboard(saved or [])


# ── mouse ─────────────────────────────────────────────────────────────────────

def _mouse(kind, x, y, button=Quartz.kCGMouseButtonLeft, clicks=1):
    ev = Quartz.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), button)
    if clicks > 1:
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, clicks)
    Quartz.CGEventPost(_TAP, ev)


def move(x: float, y: float) -> None:
    _mouse(Quartz.kCGEventMouseMoved, x, y)
    time.sleep(0.03)


def click(x: float, y: float, button: str = "left", count: int = 1,
          expect_pid: int | None = None) -> None:
    """Click at a screen point. With expect_pid, refuse unless that app owns the
    element under the point (so a window that moved can't take the click)."""
    if expect_pid:
        from . import ax
        owner = ax.pid_of(ax.element_at(x, y))
        if owner != int(expect_pid):
            raise WrongTarget(f"the point ({x:.0f}, {y:.0f}) is not in the expected app's window")
    if button == "right":
        down, up, b = Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight
    else:
        down, up, b = Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft
    move(x, y)
    for n in range(1, max(1, count) + 1):
        _mouse(down, x, y, b, n)
        time.sleep(0.03)
        _mouse(up, x, y, b, n)
        time.sleep(0.06)


def scroll(dy: int = -3, dx: int = 0, at: tuple[float, float] | None = None) -> None:
    """Scroll by lines; negative dy scrolls the content down (like the wheel)."""
    if at:
        move(*at)
    ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx))
    Quartz.CGEventPost(_TAP, ev)
    time.sleep(0.08)

"""
Accessibility (AX) helpers: read and operate other apps' windows.

Needs the Accessibility permission for the app that runs Raya
(System Settings → Privacy & Security → Accessibility).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, Iterator

import AppKit
from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyAttributeNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCopyElementAtPosition,
    AXUIElementCreateApplication,
    AXUIElementCreateSystemWide,
    AXUIElementGetPid,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXUIElementSetMessagingTimeout,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

# Roles a person can act on. Text is listed separately so outlines stay short.
ACTIONABLE = {
    "AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXCheckBox", "AXRadioButton",
    "AXPopUpButton", "AXComboBox", "AXMenuButton", "AXLink", "AXMenuItem", "AXTab",
    "AXSlider", "AXIncrementor", "AXDisclosureTriangle", "AXCell", "AXSwitch",
}
TEXTUAL = {"AXStaticText", "AXHeading"}
TEXT_INPUT = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}


def trusted() -> bool:
    return bool(AXIsProcessTrusted())


# ── raw attribute access ──────────────────────────────────────────────────────

def attr(el, name: str):
    if el is None:
        return None
    try:
        err, v = AXUIElementCopyAttributeValue(el, name, None)
    except Exception:
        return None
    return v if err == 0 else None


def attr_names(el) -> list[str]:
    try:
        err, names = AXUIElementCopyAttributeNames(el, None)
        return list(names or []) if err == 0 else []
    except Exception:
        return []


def set_attr(el, name: str, value) -> bool:
    try:
        return AXUIElementSetAttributeValue(el, name, value) == 0
    except Exception:
        return False


def perform(el, action: str = "AXPress") -> bool:
    try:
        return AXUIElementPerformAction(el, action) == 0
    except Exception:
        return False


def children(el) -> list:
    return list(attr(el, "AXChildren") or [])


def frame(el) -> tuple[float, float, float, float] | None:
    """(x, y, w, h) in screen points, top-left origin."""
    pos, size = attr(el, "AXPosition"), attr(el, "AXSize")
    if pos is None or size is None:
        return None
    try:
        ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
        ok2, s = AXValueGetValue(size, kAXValueCGSizeType, None)
    except Exception:
        return None
    if not (ok1 and ok2):
        return None
    return (float(p.x), float(p.y), float(s.width), float(s.height))


def center(el) -> tuple[float, float] | None:
    f = frame(el)
    if not f or f[2] <= 0 or f[3] <= 0:
        return None
    return (f[0] + f[2] / 2, f[1] + f[3] / 2)


def _clean(s) -> str:
    if s is None:
        return ""
    s = str(s).replace("‎", "").replace("‏", "").replace("￼", "")
    return re.sub(r"\s+", " ", s).strip()


def label(el) -> str:
    """The best human-readable name of an element."""
    for a in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp", "AXIdentifier"):
        v = _clean(attr(el, a))
        if v:
            return v
    return ""


def value_text(el) -> str:
    v = attr(el, "AXValue")
    return _clean(v) if isinstance(v, str) or hasattr(v, "length") else ""


def role(el) -> str:
    return str(attr(el, "AXRole") or "")


# ── apps and windows ──────────────────────────────────────────────────────────

def running_apps() -> list:
    return list(AppKit.NSWorkspace.sharedWorkspace().runningApplications())


def _app_name(a) -> str:
    return _clean(a.localizedName())


def find_running(name_or_bundle: str):
    """NSRunningApplication by bundle id or (case-insensitive) name, or None."""
    key = _clean(name_or_bundle).lower()
    if not key:
        return None
    apps = running_apps()
    for a in apps:
        if str(a.bundleIdentifier() or "").lower() == key:
            return a
    for a in apps:
        if _app_name(a).lower() == key:
            return a
    for a in apps:
        n = _app_name(a).lower()
        if a.activationPolicy() == 0 and n and (n.startswith(key) or key in n):
            return a
    return None


def frontmost_app():
    return AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()


def app_element(app_or_pid):
    pid = app_or_pid if isinstance(app_or_pid, int) else app_or_pid.processIdentifier()
    el = AXUIElementCreateApplication(pid)
    try:
        AXUIElementSetMessagingTimeout(el, 2.0)
    except Exception:
        pass
    return el


def enable_web_accessibility(app) -> None:
    """Chromium and Electron apps only build their web AX tree when asked."""
    el = app_element(app)
    set_attr(el, "AXManualAccessibility", True)
    set_attr(el, "AXEnhancedUserInterface", True)


def windows(app) -> list:
    return list(attr(app_element(app), "AXWindows") or [])


def focused_window(app=None):
    app = app or frontmost_app()
    if app is None:
        return None
    el = app_element(app)
    return attr(el, "AXFocusedWindow") or attr(el, "AXMainWindow") or next(iter(windows(app)), None)


def focused_element():
    sys_el = AXUIElementCreateSystemWide()
    return attr(sys_el, "AXFocusedUIElement")


def element_at(x: float, y: float):
    try:
        err, el = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), float(x), float(y), None)
        return el if err == 0 else None
    except Exception:
        return None


def pid_of(el) -> int | None:
    try:
        err, pid = AXUIElementGetPid(el, None)
        return int(pid) if err == 0 else None
    except Exception:
        return None


def describe_frontmost() -> dict:
    """{'app', 'bundle', 'pid', 'window', 'focused'} for the app the person is using."""
    app = frontmost_app()
    if app is None:
        return {}
    win = focused_window(app)
    foc = focused_element()
    return {
        "app": _app_name(app),
        "bundle": str(app.bundleIdentifier() or ""),
        "pid": int(app.processIdentifier()),
        "window": _clean(attr(win, "AXTitle")) if win is not None else "",
        "focused": (f"{role(foc)} '{label(foc)}'" if foc is not None else ""),
    }


# ── tree walking and search ───────────────────────────────────────────────────

def walk(root, max_depth: int = 40, max_nodes: int = 4000) -> Iterator[tuple[object, int]]:
    """Depth-first (element, depth), bounded so a huge web page can't hang us."""
    stack = [(root, 0)]
    seen = 0
    while stack and seen < max_nodes:
        el, d = stack.pop()
        seen += 1
        yield el, d
        if d < max_depth:
            kids = children(el)
            for k in reversed(kids):
                stack.append((k, d + 1))


def find_all(root, *, roles: set[str] | None = None, label_re: str | None = None,
             value_re: str | None = None, pred: Callable | None = None,
             max_nodes: int = 4000, limit: int = 50) -> list:
    lr = re.compile(label_re, re.I) if label_re else None
    vr = re.compile(value_re, re.I) if value_re else None
    out = []
    for el, _ in walk(root, max_nodes=max_nodes):
        if roles and role(el) not in roles:
            continue
        if lr and not lr.search(label(el)):
            continue
        if vr and not vr.search(value_text(el)):
            continue
        if pred and not pred(el):
            continue
        out.append(el)
        if len(out) >= limit:
            break
    return out


def find(root, **kw):
    r = find_all(root, limit=1, **kw)
    return r[0] if r else None


def wait_for(fn: Callable[[], object], timeout: float = 8.0, interval: float = 0.25):
    """Poll fn() until it returns something truthy or the timeout passes."""
    end = time.monotonic() + timeout
    while True:
        try:
            v = fn()
        except Exception:
            v = None
        if v:
            return v
        if time.monotonic() >= end:
            return None
        time.sleep(interval)


# ── an outline of a window for the model ──────────────────────────────────────

@dataclass
class Outline:
    text: str
    elements: dict[int, object] = field(default_factory=dict)
    frames: dict[int, tuple] = field(default_factory=dict)


def outline(root, max_chars: int = 7000, max_nodes: int = 2500) -> Outline:
    """Compact, numbered list of what's in a window.

    Actionable elements get an id the agent can click: `[12] AXButton "Send"`.
    Visible text is listed without an id. Off-screen and zero-size nodes are skipped.
    """
    out = Outline("")
    lines: list[str] = []
    used = 0
    n = 0
    for el, d in walk(root, max_nodes=max_nodes):
        r = role(el)
        if r not in ACTIONABLE and r not in TEXTUAL:
            continue
        f = frame(el)
        if f is None or f[2] < 2 or f[3] < 2:
            continue
        lab = label(el)
        val = value_text(el)
        if r in TEXTUAL:
            txt = val or lab
            if not txt:
                continue
            line = f"{'  ' * min(d, 6)}text \"{txt[:160]}\""
        else:
            n += 1
            out.elements[n] = el
            out.frames[n] = f
            bits = [f"[{n}] {r[2:].lower()}"]
            if lab:
                bits.append(f"\"{lab[:80]}\"")
            if val and val != lab:
                bits.append(f"value=\"{val[:120]}\"")
            if attr(el, "AXEnabled") is False:
                bits.append("(disabled)")
            if attr(el, "AXFocused"):
                bits.append("(focused)")
            line = f"{'  ' * min(d, 6)}{' '.join(bits)}"
        if used + len(line) > max_chars:
            lines.append("… (more elements not shown)")
            break
        lines.append(line)
        used += len(line) + 1
    out.text = "\n".join(lines)
    return out


def menu_bar_items(app) -> list[str]:
    bar = attr(app_element(app), "AXMenuBar")
    return [label(c) for c in children(bar)] if bar is not None else []


def app_behind_raya():
    """The app the person was using: the frontmost app that isn't this process.

    Uses the on-screen window order (front to back), which needs no extra
    permission, so it still works while Raya's own window has focus."""
    import os
    import Quartz
    me = os.getpid()
    front = frontmost_app()
    if front is not None and front.processIdentifier() != me:
        return front
    info = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID) or []
    for w in info:
        if int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        pid = int(w.get("kCGWindowOwnerPID", 0))
        if pid and pid != me:
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is not None and app.activationPolicy() == 0:
                return app
    return None


# Public names for helpers other modules use.
app_name = _app_name
clean = _clean

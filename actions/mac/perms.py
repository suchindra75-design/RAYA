"""Which macOS permissions Raya's Mac control has, and how to turn the rest on."""

from __future__ import annotations

import os
import sys


def responsible_app() -> str:
    """The app macOS asks permissions for: the one that started Raya."""
    try:
        import psutil
        p = psutil.Process(os.getpid())
        for _ in range(8):
            p = p.parent()
            if p is None:
                break
            exe = p.exe()
            if ".app/" in exe:
                return exe.split(".app/")[0].rsplit("/", 1)[-1]
    except Exception:
        pass
    return os.path.basename(sys.executable)


def status() -> dict[str, str]:
    from . import ax, contacts, screen
    return {
        "accessibility": "granted" if ax.trusted() else "missing",
        "screen_recording": "granted" if screen.has_permission() else "missing",
        "contacts": contacts.authorization(),
    }


def missing_text() -> str:
    """One paragraph naming exactly what to turn on, or '' when all is set."""
    st = status()
    app = responsible_app()
    need = []
    if st["accessibility"] != "granted":
        need.append("Accessibility (to read windows, click and type)")
    if st["screen_recording"] != "granted":
        need.append("Screen & System Audio Recording (to see the screen)")
    if st["contacts"] in ("denied",):
        need.append("Contacts (to find people by name)")
    if not need:
        return ""
    return (f"For Mac control, turn on {app} in System Settings → Privacy & Security under: "
            + "; ".join(need) + ". Restart Raya afterwards.")


def request_missing() -> None:
    """Ask macOS to show its own permission prompts (each appears once)."""
    from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
    from . import screen
    try:
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    except Exception:
        pass
    if not screen.has_permission():
        screen.request_permission()

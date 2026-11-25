"""
A global "double-tap Right Option" shortcut that wakes Raya (or puts it to
sleep) from any app.

Listens only to modifier-key changes (NSEventMaskFlagsChanged), never to what
is typed. Global monitoring needs the Accessibility permission, which Mac
control needs anyway; without it only taps inside Raya's own window count.
Install on the GUI (main) thread.
"""

from __future__ import annotations

import time

RIGHT_OPTION = 61                 # virtual key code
DOUBLE_TAP_S = 0.45

_monitors: list = []              # keep references, or the monitors are released


class DoubleTap:
    """Pure timing logic, separate from AppKit so it can be tested."""

    def __init__(self, on_trigger, window_s: float = DOUBLE_TAP_S):
        self.on_trigger = on_trigger
        self.window_s = window_s
        self._last_down = -1e9
        self._down = False

    def key(self, keycode: int, option_down: bool, now: float | None = None) -> bool:
        """Feed one flags-changed event. Returns True when it triggered."""
        now = time.monotonic() if now is None else now
        if keycode != RIGHT_OPTION:
            self._last_down = -1e9          # another modifier in between: not a double tap
            return False
        if option_down and not self._down:
            self._down = True
            if now - self._last_down <= self.window_s:
                self._last_down = -1e9
                self.on_trigger()
                return True
            self._last_down = now
        elif not option_down:
            self._down = False
        return False


def install(on_trigger) -> bool:
    """Start watching for the double tap. Returns False if AppKit isn't available."""
    try:
        import AppKit
    except Exception:
        return False
    tap = DoubleTap(on_trigger)
    mask = AppKit.NSEventMaskFlagsChanged
    opt = AppKit.NSEventModifierFlagOption

    def _handle(event):
        try:
            tap.key(int(event.keyCode()), bool(int(event.modifierFlags()) & opt))
        except Exception as e:
            print(f"[Hotkey] {e}")

    def _local(event):
        _handle(event)
        return event

    g = AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, _handle)
    l = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, _local)
    _monitors.extend(m for m in (g, l) if m is not None)
    return bool(_monitors)

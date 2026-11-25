"""
actions/mac — Raya's hands on macOS.

Small, synchronous building blocks on top of PyObjC:

    ax        Accessibility: read the focused app and window, find and press
              elements, a compact outline of a window for the model
    keys      Quartz keyboard and mouse events, clipboard-safe paste
    apps      launch / focus apps, open URLs, wait for windows
    screen    screenshots of the screen or one window
    contacts  look people up in the macOS address book
    perms     which macOS permissions are granted, and how to grant them

Everything here only *does* things; deciding whether an action is allowed
(approval cards) happens in actions/approval.py and the callers.
"""

import platform

IS_MAC = platform.system() == "Darwin"

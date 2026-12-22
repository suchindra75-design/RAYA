"""
Screenshots in screen-point coordinates.

Needs the Screen Recording permission for the app that runs Raya; without it
macOS returns only the desktop wallpaper and menu bar.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import Quartz


def has_permission() -> bool:
    try:
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return True


LOCKED = ("The Mac's screen is locked, so nothing on it can be clicked or typed. It was NOT done. Tell the user "
          "to unlock the Mac first; answering questions and searching still work.")


def is_locked() -> bool:
    try:
        d = Quartz.CGSessionCopyCurrentDictionary()
        return bool(d and d.get("CGSSessionScreenIsLocked"))
    except Exception:
        return False


def request_permission() -> bool:
    try:
        return bool(Quartz.CGRequestScreenCaptureAccess())
    except Exception:
        return False


@dataclass
class Shot:
    png: bytes
    left: float           # region origin in screen points
    top: float
    width: float          # region size in screen points
    height: float
    img_w: int            # image size in pixels (what the model sees)
    img_h: int

    def to_screen(self, x: float, y: float) -> tuple[float, float]:
        """Image pixel → screen point."""
        return (self.left + x * self.width / self.img_w, self.top + y * self.height / self.img_h)

    def to_image(self, x: float, y: float) -> tuple[int, int]:
        return (round((x - self.left) * self.img_w / self.width),
                round((y - self.top) * self.img_h / self.height))


def main_display_bounds() -> tuple[float, float, float, float]:
    b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return (b.origin.x, b.origin.y, b.size.width, b.size.height)


def capture(region: tuple[float, float, float, float] | None = None, max_side: int = 1400) -> Shot:
    """Capture a region (x, y, w, h in points; default: main display) as PNG,
    downscaled so its longest side is at most max_side pixels."""
    import mss
    from PIL import Image

    if region is None:
        region = main_display_bounds()
    x, y, w, h = (float(v) for v in region)
    # Keep the region on the main display; window frames can poke past the edge.
    dx, dy, dw, dh = main_display_bounds()
    x0, y0 = max(x, dx), max(y, dy)
    x1, y1 = min(x + w, dx + dw), min(y + h, dy + dh)
    if x1 - x0 < 4 or y1 - y0 < 4:
        x0, y0, x1, y1 = dx, dy, dx + dw, dy + dh
    with mss.mss() as sct:
        raw = sct.grab({"left": int(x0), "top": int(y0), "width": int(x1 - x0), "height": int(y1 - y0)})
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    scale = min(1.0, max_side / max(img.size))
    if scale < 1.0:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return Shot(buf.getvalue(), x0, y0, x1 - x0, y1 - y0, img.width, img.height)


def capture_window(win_el, max_side: int = 1400, pad: float = 0) -> Shot:
    from . import ax
    f = ax.frame(win_el) if win_el is not None else None
    if not f:
        return capture(None, max_side)
    return capture((f[0] - pad, f[1] - pad, f[2] + 2 * pad, f[3] + 2 * pad), max_side)

"""Draw the phone page's home-screen icons from Raya's own face (ui_face.py).

    python tools/make_phone_icons.py
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QPointF, Qt                                   # noqa: E402
from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter      # noqa: E402
from PyQt6.QtWidgets import QApplication                               # noqa: E402

from ui_face import FaceModel, draw_scene                              # noqa: E402

OUT = ROOT / "dashboard" / "static" / "img"


def draw(size: int, radius: float) -> QImage:
    """`radius` is the head's size as a share of the icon."""
    big = 1024
    m = FaceModel()
    m.set_state("ready")
    m.reduce = True
    for _ in range(240):
        m._next_blink = 9.0
        m.step(1 / 60)
    img = QImage(big, big, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    g = QLinearGradient(QPointF(0, 0), QPointF(big * .6, big))
    for at, c in ((0, "#6A55D8"), (.55, "#3B2F8F"), (1, "#1D1840")):
        g.setColorAt(at, QColor(c))
    p.fillRect(img.rect(), g)
    p.translate(0, big * .075)                 # she floats above centre; an icon wants her in the middle
    draw_scene(p, m, big, big, big * radius, [])
    p.end()
    return img.convertToFormat(QImage.Format.Format_RGB32).scaled(
        size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)


if __name__ == "__main__":
    app = QApplication([])
    OUT.mkdir(exist_ok=True)
    for name, size, r in (("icon-192", 192, .25), ("icon-512", 512, .25),
                          ("icon-maskable-512", 512, .19), ("apple-touch-icon", 180, .25)):
        draw(size, r).save(str(OUT / f"{name}.png"))
        print(OUT / f"{name}.png")

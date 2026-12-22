"""Draw the phone app's icons: Raya's face as raya.css draws it, on the counter's marigold.

    python tools/make_phone_icons.py
"""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QByteArray, QRectF                  # noqa: E402
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QPainter      # noqa: E402
from PyQt6.QtSvg import QSvgRenderer                         # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "img"
FACE = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="8 0 152 152">
<path d="M84 30V14" stroke="#161614" stroke-width="6" stroke-linecap="round"/>
<circle cx="84" cy="11" r="8" fill="#FFC233" stroke="#161614" stroke-width="5"/>
<rect x="16" y="28" width="136" height="118" rx="54" fill="#FDFDFB" stroke="#161614" stroke-width="5"/>
<rect x="33" y="50" width="102" height="66" rx="31" fill="#161614"/>
<g fill="#7FEBFF"><rect x="54" y="66" width="15" height="25" rx="7.5"/><rect x="99" y="66" width="15" height="25" rx="7.5"/></g>
<path d="M75 97q9 7 18 0" fill="none" stroke="#7FEBFF" stroke-width="5" stroke-linecap="round"/></svg>"""


def draw(size: int, share: float) -> QImage:
    """`share` is how much of the icon's width she takes."""
    img = QImage(size, size, QImage.Format.Format_RGB32)
    img.fill(QColor("#FFC233"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    w = size * share
    QSvgRenderer(QByteArray(FACE)).render(p, QRectF((size - w) / 2, (size - w) / 2 - size * .015, w, w))
    p.end()
    return img


if __name__ == "__main__":
    app = QGuiApplication([])
    OUT.mkdir(exist_ok=True)
    for name, size, share in (("icon-192", 192, .74), ("icon-512", 512, .74),
                              ("icon-maskable-512", 512, .58), ("apple-touch-icon", 180, .74)):
        draw(size, share).save(str(OUT / f"{name}.png"))
        print(OUT / f"{name}.png")

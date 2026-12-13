"""
tools/promo_ui.py — the portfolio promo: Raya's real window, framed and filmed, set to music.

It drives the same hidden window and script as record_ui.py (real app, scripted
conversation, macOS `say` voices), renders it at 2× so zooms stay sharp, and
composes each frame like a product film:

  title card → the window rises onto a backdrop that takes Raya's colours →
  the camera pushes in on each moment (wake and wave, an e-mail drafted and
  sent, a WhatsApp message, music on YouTube) with one short caption per beat
  and a result card for each task → end card.

Camera moves and captions start on the music's beats (112 BPM). The music sits
under the voices and ducks while anyone speaks; the mix is normalised to −14 LUFS.

    ../../../.venv/bin/python tools/promo_ui.py docs/portfolio/raya-promo.mp4 --music path/to/music.wav

Options: --still 12.5 (save one PNG at that second), --fps 60, --crf 16.
The music file is not in the repo (generated with Gemini Lyria RealTime).
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import record_ui as R                                                    # noqa: E402

from PyQt6.QtCore import QPointF, QRectF, Qt                             # noqa: E402
from PyQt6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter,  # noqa: E402
                         QPainterPath, QPen, QRadialGradient)

OW, OH = 1920, 1080
SR = 48000
BPM = 112.0
BEAT = 60.0 / BPM
BAR = 4 * BEAT
MUSIC_DOWNBEAT = 2.012            # a downbeat in the music file (s): from its kick track
BW, BH = 1440.0, 810.0            # the window on screen at zoom 1
CX, CY = OW / 2, 486.0            # where the camera's focus lands


def smooth(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * (3 - 2 * u)


def ease_io(u: float) -> float:                     # ease-in-out cubic
    u = max(0.0, min(1.0, u))
    return 4 * u ** 3 if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


def ease_out_back(u: float, k: float = 1.6) -> float:
    u = max(0.0, min(1.0, u))
    return 1 + (k + 1) * (u - 1) ** 3 + k * (u - 1) ** 2


def snap(t: float) -> float:
    return round(t / BEAT) * BEAT


def qc(rgb, a: float = 1.0) -> QColor:
    c = QColor.fromRgbF(*(max(0.0, min(1.0, v)) for v in rgb))
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def font(px: float, weight=QFont.Weight.Bold, family: str = "Avenir Next") -> QFont:
    f = QFont(family)
    f.setPixelSize(max(1, int(px)))
    f.setWeight(weight)
    return f


# ── the edit ──────────────────────────────────────────────────────────────

class Edit:
    """Where everything is in promo time (τ): shots, captions, intro and outro."""

    def __init__(self, T: dict, face_uv: tuple[float, float], r_uv: float, cap_v: float, cards: dict):
        self.T = T
        self.intro_end = 2 * BAR                                     # the window lands on bar 3
        self.app0 = self.intro_end + BEAT - T["wake"]                # "Okay Raya" one beat after it lands
        a = lambda k, d=0.0: snap(self.app0 + T[k] + d)              # noqa: E731  app event → beat in τ
        fu, fv = face_uv
        face = (fu, fv + 0.01)
        lowest = OH - 250

        def on_card(key):                     # frame an approval card, its Send button above the lower third
            u, v, h = cards[key]
            return (min(1.75, (lowest - CY) * 2 * 0.94 / (h * BH)), u, v, True)
        # (start τ, zoom, focus u, focus v, free): each move takes two beats
        shots = [
            (0.0, 1.0, 0.5, 0.5, False),
            (a("wake", -0.5), 1.45, *face, False),
            (a("ask1", -0.2), 1.22, fu + 0.05, 0.58, False),
            (a("act1", -0.1), 1.42, fu + r_uv * 1.1, fv, False),
            (a("card1", -0.2), *on_card("mail")),
            (a("sent1", -0.1), 1.26, fu + 0.10, 0.58, False),
            (a("ask2", -0.2), 1.3, fu + 0.03, 0.58, False),
            (a("card2", -0.2), *on_card("chat")),
            (a("sent2", -0.1), 1.26, fu + 0.10, 0.58, False),
            (a("ask3", -0.2), 1.38, fu + 0.02, fv, False),
            (a("play", -0.1), 1.26, fu + 0.10, 0.58, False),
            (a("thanks", -0.3), 1.0, 0.5, 0.5, False),
        ]
        # keep Raya's own caption (in the app) above the lower third, so the two never collide
        self.shots = [(t0, z, u, v if free else max(v, cap_v - (lowest - CY) / (z * BH)))
                      for (t0, z, u, v, free) in shots]
        self.outro = snap(self.app0 + T["slept"] + 0.9)
        self.end = self.outro + 2 * BAR + BEAT
        # (start τ, end τ, line): each caption runs until the next one starts
        cap = [
            (a("wake", -0.5), "Say “Okay Raya”"),
            (a("woke", 0.2), "She wakes up, ready to work"),
            (a("ask1", -0.2), "“Email Maya the launch notes”"),
            (a("card1", -0.2), "She writes the draft in Gmail"),
            (a("yes1", -0.1), "Say “send it”, and it's sent"),
            (a("ask2", -0.2), "Text anyone on WhatsApp"),
            (a("card2", -0.2), "Check it, click Send"),
            (a("ask3", -0.2), "“Play some lo-fi on YouTube”"),
            (a("play", -0.1), "It's playing before you finish"),
            (a("thanks", -0.3), "Your Mac, run by voice"),
        ]
        self.captions = [(s, (cap[i + 1][0] if i + 1 < len(cap) else self.outro), line)
                         for i, (s, line) in enumerate(cap)]
        # result cards: (start τ, end τ, icon, title, detail)
        self.pops = [
            (a("sent1"), a("ask2", 0.4), "check", "Email sent", "to Maya · Gmail"),
            (a("sent2"), a("ask3", 0.4), "check", "Message sent", "to Sam · WhatsApp"),
            (a("play"), a("thanks", -0.4), "play", "Now playing", "lo-fi beats · YouTube"),
        ]
        self.cues = sorted({round(s[0], 3) for s in self.shots[1:]} | {round(c[0], 3) for c in self.captions}
                           | {round(self.intro_end, 3), round(self.outro, 3)} | {round(q[0], 3) for q in self.pops})

    def camera(self, tau: float) -> tuple[float, float, float]:
        z, u, v = self.shots[0][1:]
        for start, z1, u1, v1 in self.shots[1:]:
            k = ease_io((tau - start) / (2 * BEAT))
            if k <= 0:
                break
            z, u, v = z + (z1 - z) * k, u + (u1 - u) * k, v + (v1 - v) * k
        if tau > self.outro:                                          # pull back for the end card
            k = ease_io((tau - self.outro) / (2 * BEAT))
            z, u, v = z + (0.82 - z) * k, u + (0.5 - u) * k, v + (0.5 - v) * k
        return z, u, v


# ── drawing ───────────────────────────────────────────────────────────────

def backdrop(p: QPainter, tau: float, cols, pulse: float, small: QImage) -> None:
    """Deep twilight gradient that takes Raya's current colours, with two soft drifting glows."""
    top, mid, acc = cols
    sw, sh = small.width(), small.height()
    q = QPainter(small)
    dark = (0.035, 0.03, 0.09)
    g = QLinearGradient(0, 0, sw, sh)
    g.setColorAt(0.0, qc(tuple(d * 0.6 + t * 0.4 for d, t in zip(dark, top))))
    g.setColorAt(1.0, qc(dark))
    q.fillRect(0, 0, sw, sh, g)
    for (x, y, r, col, a) in ((0.18 + 0.05 * math.sin(tau * 0.31), 0.25 + 0.04 * math.cos(tau * 0.27), 0.65, mid, 0.55),
                              (0.85 + 0.04 * math.cos(tau * 0.23), 0.80 + 0.04 * math.sin(tau * 0.29), 0.60, acc, 0.40)):
        rg = QRadialGradient(QPointF(x * sw, y * sh), r * sw)
        rg.setColorAt(0.0, qc(col, a * (0.85 + 0.25 * pulse)))
        rg.setColorAt(1.0, qc(col, 0.0))
        q.fillRect(0, 0, sw, sh, rg)
    q.end()
    p.drawImage(QRectF(0, 0, OW, OH), small)


def window_card(p: QPainter, img: QImage, rect: QRectF, z: float, alpha: float, shadow: QImage) -> None:
    rad = 20 * z
    p.save()
    p.setOpacity(alpha)
    pad = 90 * z
    p.drawImage(rect.adjusted(-pad, -pad * 0.6, pad, pad * 1.4), shadow)
    clip = QPainterPath()
    clip.addRoundedRect(rect, rad, rad)
    p.setClipPath(clip)
    p.drawImage(rect, img)
    p.setClipping(False)
    p.setPen(QPen(QColor(255, 255, 255, 40), 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, rad, rad)
    p.restore()


def make_shadow() -> QImage:
    """A soft drop shadow for the window card, blurred once."""
    w, h = 320, 200
    a = np.zeros((h, w), np.float32)
    a[int(h * 0.18):int(h * 0.80), int(w * 0.14):int(w * 0.86)] = 1.0
    for _ in range(3):                                              # three box blurs ≈ gaussian
        k = 15
        a = np.cumsum(np.pad(a, ((0, 0), (k, k)), mode="edge"), 1)
        a = (a[:, 2 * k:] - a[:, :-2 * k]) / (2 * k)
        a = np.cumsum(np.pad(a, ((k, k), (0, 0)), mode="edge"), 0)
        a = (a[2 * k:, :] - a[:-2 * k, :]) / (2 * k)
    rgba = np.zeros((h, w, 4), np.uint8)
    rgba[..., 3] = (np.clip(a, 0, 1) * 170).astype(np.uint8)
    img = QImage(rgba.data, w, h, w * 4, QImage.Format.Format_RGBA8888)
    return img.copy()


def text_center(p: QPainter, x: float, y: float, s: str, f: QFont, col: QColor) -> float:
    p.setFont(f)
    w = QFontMetricsF(f).horizontalAdvance(s)
    p.setPen(col)
    p.drawText(QPointF(x - w / 2, y), s)
    return w


def caption(p: QPainter, tau: float, start: float, end: float, line: str) -> None:
    """Lower-third caption: the line rises word by word over a scrim; it clears before the next."""
    k_in = (tau - start) / 0.45
    k_out = (end - tau) / 0.3
    if k_in <= 0 or k_out <= 0:
        return
    out = smooth(k_out)
    y = OH - 92
    # scrim so it reads over any frame
    g = QLinearGradient(0, OH - 300, 0, OH)
    g.setColorAt(0.0, QColor(6, 4, 18, 0))
    g.setColorAt(0.55, QColor(6, 4, 18, int(170 * out * smooth(k_in * 2))))
    g.setColorAt(1.0, QColor(6, 4, 18, int(225 * out * smooth(k_in * 2))))
    p.fillRect(QRectF(0, OH - 300, OW, 300), g)
    f = font(54, QFont.Weight.Bold)
    fm = QFontMetricsF(f)
    words = line.split(" ")
    widths = [fm.horizontalAdvance(w_) for w_ in words]
    space = fm.horizontalAdvance(" ")
    total_w = sum(widths) + space * (len(words) - 1)
    x = CX - total_w / 2
    # a solid pill behind the line, so the app's small print never shows through
    pa = smooth(k_in * 2.5) * out
    pw = (total_w + 76) * (0.92 + 0.08 * ease_out_back(k_in * 1.2, 1.2))
    pill = QRectF(CX - pw / 2, y - 58, pw, 82)
    p.setPen(QPen(QColor(255, 255, 255, int(34 * pa)), 1.5))
    p.setBrush(QColor(14, 10, 34, int(225 * pa)))
    p.drawRoundedRect(pill, 41, 41)
    p.setFont(f)
    for i, (w_, ww) in enumerate(zip(words, widths)):
        u = (tau - start - 0.06 * i) / 0.42
        e = ease_out_back(u, 1.4)
        al = smooth(u * 2) * out
        if al > 0:
            p.setPen(QColor(0, 0, 0, int(110 * al)))
            p.drawText(QPointF(x + 2, y + 3 + 26 * (1 - e)), w_)
            p.setPen(qc((1, 1, 1), al))
            p.drawText(QPointF(x, y + 26 * (1 - e)), w_)
        x += ww + space


def title_card(p: QPainter, tau: float, leave: float, accent) -> None:
    """RAYA dropping in letter by letter (slap and settle), then a subline; it lifts away as the window rises."""
    lift = ease_io((tau - leave) / (2 * BEAT))
    if lift >= 1:
        return
    a_all = 1 - lift
    y0 = 520 - 140 * lift
    f = font(230, QFont.Weight.Black)
    f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 18)
    fm = QFontMetricsF(f)
    word = "RAYA"
    ws = [fm.horizontalAdvance(c) for c in word]
    x = CX - (sum(ws) + 18 * (len(word) - 1)) / 2
    p.setFont(f)
    for i, (c, w_) in enumerate(zip(word, ws)):
        u = (tau - 0.15 - i * BEAT / 2) / 0.5
        e = ease_out_back(u, 2.0)
        al = smooth(u * 3) * a_all
        if al > 0:
            p.setPen(qc(accent, 0.35 * al))
            p.drawText(QPointF(x + 6, y0 + 8 - 90 * (1 - e)), c)
            p.setPen(qc((1, 0.97, 1.0), al))
            p.drawText(QPointF(x, y0 - 90 * (1 - e)), c)
        x += w_ + 18
    u = (tau - 4 * BEAT * 0.5 - 0.2) / 0.5
    text_center(p, CX, y0 + 86, "The desktop assistant you talk to.", font(40, QFont.Weight.DemiBold),
                qc((0.86, 0.83, 1.0), smooth(u) * a_all))


def end_card(p: QPainter, tau: float, start: float, accent) -> None:
    u0 = tau - start
    if u0 <= 0:
        return
    f = font(170, QFont.Weight.Black)
    f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 14)
    e = ease_out_back(u0 / 0.55, 1.8)
    p.save()
    p.translate(CX, 470)
    p.scale(0.8 + 0.2 * e, 0.8 + 0.2 * e)
    text_center(p, 0, 0, "RAYA", f, qc((1, 0.97, 1.0), smooth(u0 / 0.25)))
    p.restore()
    text_center(p, CX, 560, "Email. Messages. Music. Just ask.", font(42, QFont.Weight.DemiBold),
                qc((0.88, 0.85, 1.0), smooth((u0 - BEAT) / 0.4)))
    lf = font(20, QFont.Weight.DemiBold, "Menlo")
    lf.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 3)
    text_center(p, CX, 640, "PYTHON · PYQT6 · GEMINI LIVE", lf, qc(accent, 0.9 * smooth((u0 - 2 * BEAT) / 0.4)))


def result_pop(p: QPainter, tau: float, start: float, end: float, icon: str, title: str, detail: str) -> None:
    """A task's result, big and plain: an icon disc, a title and one detail line; it slaps in and clears."""
    u = (tau - start) / 0.5
    k_out = (end - tau) / 0.3
    if u <= 0 or k_out <= 0:
        return
    e = ease_out_back(u, 2.0)
    a = smooth(u * 3) * smooth(k_out)
    tf, df = font(64, QFont.Weight.Black), font(30, QFont.Weight.DemiBold)
    w = max(QFontMetricsF(tf).horizontalAdvance(title), QFontMetricsF(df).horizontalAdvance(detail))
    W_, H_ = w + 210, 170
    p.save()
    p.translate(1390, 250)
    p.rotate(-3 * (1 - e))
    p.scale(0.6 + 0.4 * e, 0.6 + 0.4 * e)
    rect = QRectF(-W_ / 2, -H_ / 2, W_, H_)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, int(90 * a)))
    p.drawRoundedRect(rect.translated(0, 10), 44, 44)
    p.setBrush(qc((1, 0.97, 1.0), a))
    p.drawRoundedRect(rect, 44, 44)
    # icon disc, its mark drawing on
    dc = QPointF(rect.left() + 92, 0)
    green = (0.16, 0.72, 0.45) if icon == "check" else (0.92, 0.18, 0.24)
    p.setBrush(qc(green, a))
    p.drawEllipse(dc, 50 * (0.7 + 0.3 * e), 50 * (0.7 + 0.3 * e))
    k = smooth((tau - start - 0.15) / 0.3)
    if icon == "check":
        pts = [QPointF(dc.x() - 22, dc.y() + 2), QPointF(dc.x() - 6, dc.y() + 18), QPointF(dc.x() + 24, dc.y() - 16)]
        path = QPainterPath(pts[0])
        if k < 0.4:
            q = k / 0.4
            path.lineTo(pts[0] + (pts[1] - pts[0]) * q)
        else:
            path.lineTo(pts[1])
            path.lineTo(pts[1] + (pts[2] - pts[1]) * ((k - 0.4) / 0.6))
        p.setPen(QPen(qc((1, 1, 1), a), 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
    else:
        tri = QPainterPath(QPointF(dc.x() - 14, dc.y() - 22))
        tri.lineTo(dc.x() + 24, dc.y())
        tri.lineTo(dc.x() - 14, dc.y() + 22)
        tri.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qc((1, 1, 1), a * k))
        p.drawPath(tri)
    x = rect.left() + 172
    p.setFont(tf)
    p.setPen(qc((0.16, 0.06, 0.30), a))
    p.drawText(QPointF(x, -6), title)
    p.setFont(df)
    p.setPen(qc((0.42, 0.36, 0.55), a))
    p.drawText(QPointF(x, 46), detail)
    p.restore()


# ── audio ─────────────────────────────────────────────────────────────────

def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as w:
        sr, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    return (x.reshape(-1, ch) if ch > 1 else np.stack([x, x], 1)), sr


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    n = int(len(x) * sr_out / sr_in)
    t = np.linspace(0, len(x) - 1, n)
    return np.interp(t, np.arange(len(x)), x).astype(np.float32)


def mix(voices24: np.ndarray, music_path: Path, edit: Edit, total: float) -> tuple[np.ndarray, np.ndarray]:
    """Voices placed at the app's start, music on the beat grid, ducked under speech. Returns (stereo, kick envelope)."""
    n = int(total * SR)
    v = np.zeros(n, np.float32)
    vr = resample(voices24, R.RATE, SR)
    i0 = int(edit.app0 * SR)
    v[i0:i0 + len(vr)] = vr[:max(0, n - i0)]
    music, msr = read_wav(music_path)
    if msr != SR:
        music = np.stack([resample(music[:, c], msr, SR) for c in range(2)], 1)
    # music time m = τ + off, with a downbeat of the music on τ = 0 (mod one bar)
    off = MUSIC_DOWNBEAT - BAR
    while off < 0:
        off += BAR
    m = np.zeros((n, 2), np.float32)
    j0 = int(off * SR)
    seg = music[j0:j0 + n]
    m[:len(seg)] = seg
    # fades
    t = np.arange(n) / SR
    m *= np.clip(t / 1.6, 0, 1)[:, None]
    m *= np.clip((total - t) / 1.8, 0, 1)[:, None]
    # ducking: follow the voices' level (fast attack, slow release)
    env = np.abs(v)
    hop = 480
    blocks = np.sqrt(np.add.reduceat(env ** 2, np.arange(0, n, hop)) / hop)
    sm = np.zeros_like(blocks)
    for k in range(1, len(blocks)):
        a = 0.5 if blocks[k] > sm[k - 1] else 0.06
        sm[k] = sm[k - 1] + (blocks[k] - sm[k - 1]) * a
    duck = 1.0 - 0.62 * np.clip(sm / 0.05, 0, 1)
    duck = np.repeat(duck, hop)[:n]
    m *= (0.55 * duck)[:, None]
    out = m + v[:, None] * 0.95
    # kick envelope (for a subtle beat-reactive glow)
    lo = np.convolve(seg[:, 0] if len(seg) else np.zeros(1), np.ones(400) / 400, mode="same")
    kick = np.zeros(n, np.float32)
    kick[:len(lo)] = np.abs(lo)
    return out, kick


# ── main ──────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--music", required=True)
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--crf", type=int, default=16)
    ap.add_argument("--still", type=float, default=None)
    args = ap.parse_args()
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="raya-promo-"))
    S = R.Session(SimpleNamespace(size="1440x810", raya_voice="Samantha", user_voice="Rishi"), work)
    S.step(0.0, 0.0)
    fx, fy = S.face_centre()
    cap = S.stage.caption
    cap_v = (cap.mapTo(S.win, cap.rect().bottomLeft()).y() + 4) / S.H
    cards = {k: ((x + w / 2) / S.W, (y + h / 2) / S.H, h / S.H) for k, (x, y, w, h) in S.card_rect.items()}
    edit = Edit(S.T, (fx / S.W, fy / S.H), S.face._base_radius() / S.W, cap_v, cards)
    print(f"face at {fx / S.W:.3f},{fy / S.H:.3f}; app caption bottom at v={cap_v:.3f}", flush=True)
    total = edit.end
    audio, kick = mix(S.voices(), Path(args.music), edit, total)
    print(f"promo {total:.1f}s, app starts at {edit.app0:.2f}s, outro {edit.outro:.2f}s; results at "
          + ", ".join(f"{q[0]:.1f}–{q[1]:.1f}s" for q in edit.pops), flush=True)

    shadow = make_shadow()
    small = QImage(192, 108, QImage.Format.Format_RGB32)
    accent = (0.72, 0.65, 1.0)
    ff = None
    if args.still is None:
        wav_path = work / "mix.wav"
        with wave.open(str(wav_path), "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        loud = work / "mix_norm.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav_path),
                        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", str(SR), str(loud)], check=True)
        (out.with_suffix(".cues.json")).write_text(__import__("json").dumps(edit.cues))
        ff = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{OW}x{OH}",
             "-r", str(args.fps), "-i", "-", "-i", str(loud), "-map", "0:v", "-map", "1:a",
             "-c:v", "libx264", "-preset", "slow", "-crf", str(args.crf), "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out)],
            stdin=subprocess.PIPE)

    dt = 1.0 / args.fps
    n = int(total * args.fps)
    frames = {int(args.still * args.fps)} if args.still is not None else None
    last_app = -1.0
    start = time.monotonic()
    for fi in range(n if frames is None else max(frames) + 1):
        tau = fi * dt
        t_app = min(max(0.0, tau - edit.app0), S.T["end"])
        if t_app > last_app:
            S.step(t_app, t_app - max(0.0, last_app) if last_app >= 0 else dt)
            last_app = t_app
        if frames is not None and fi not in frames:
            continue
        rise = ease_io((tau - (edit.intro_end - 2 * BEAT)) / (2 * BEAT))
        fade = 1 - smooth((tau - edit.outro - BEAT) / (2 * BEAT))
        if rise > 0 and fade > 0:
            win_img = S.grab(2.0)
        img = QImage(OW, OH, QImage.Format.Format_ARGB32)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        i = min(len(kick) - 1, int(tau * SR))
        pulse = float(min(1.0, kick[max(0, i - 2400):i + 1].max() * 6)) if i > 0 else 0.0
        backdrop(p, tau, S.face.model.bg, pulse, small)
        title_card(p, tau, edit.intro_end - 3 * BEAT, accent)
        # the window: rises in at the end of the intro, follows the camera, fades for the end card
        z, fu, fv = edit.camera(tau)
        zz = z * (0.9 + 0.1 * rise)
        x0 = CX - zz * fu * BW
        y0 = CY - zz * fv * BH + 160 * (1 - rise)
        rect = QRectF(x0, y0, BW * zz, BH * zz)
        if rise > 0 and fade > 0:
            window_card(p, win_img, rect, zz, smooth(rise * 2.2) * fade, shadow)
            # the cursor, in window coordinates
            cx_, cy_, pressed = S.cursor
            if edit.app0 <= tau < edit.outro:
                s = zz * BW / S.W
                R.draw_cursor(p, x0 + cx_ * s, y0 + cy_ * s, s * 1.0, pressed, S.click_ring())
        for (c0, c1, line) in edit.captions:
            caption(p, tau, c0, c1, line)
        for q in edit.pops:
            result_pop(p, tau, *q)
        end_card(p, tau, edit.outro + 2 * BEAT, accent)
        # final fade to black
        if tau > total - 1.0:
            p.fillRect(QRectF(0, 0, OW, OH), QColor(0, 0, 0, int(255 * smooth((tau - (total - 1.0)) / 1.0))))
        p.end()
        if ff is None:
            img.save(str(out))
            print(f"saved still at {args.still}s → {out}")
            return 0
        ptr = img.constBits()
        ptr.setsize(img.sizeInBytes())
        ff.stdin.write(bytes(ptr))
        if fi % args.fps == 0:
            print(f"  {tau:5.1f}s / {total:.1f}s  ({time.monotonic() - start:.0f}s elapsed)", flush=True)
    ff.stdin.close()
    rc = ff.wait()
    print(f"{'wrote' if rc == 0 else 'ffmpeg failed:'} {out}")
    return rc


if __name__ == "__main__":
    sys.exit(main())

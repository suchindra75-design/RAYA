"""
ui_face.py — Raya as a character: a small pearly robot with a glowing visor face.

One FaceModel holds everything that moves (expression, gaze, hands, antenna,
gestures, colours) and eases between poses, so state changes never cut. One
QPainter view (FaceView) draws it over a colourful animated gradient.

What Raya does in each state (all driven by real app state):

  asleep      eyes closed, head lowered, little z's float up; night colours
  connecting  eyes look around, antenna pulses; dusk blue
  ready       calm smile, floats gently, blinks, eyes follow your cursor; twilight violet
  listening   eyes wide, head tilts, a hand cupped by her ear with sound arcs that
              follow your mic level; aqua
  processing  looks up, hand on chin, a thought bubble with dots; sunset
  acting      looks at a holographic screen beside her and taps it while she works
              on your Mac (computer_task / mac_action); emerald
  speaking    mouth moves with her voice, hands gesture; magenta
  muted       a hand over her mouth; slate
  error       worried brows, red antenna; crimson

Interaction: her eyes and head follow the cursor; click her to wake her when
she's asleep, or to give her a pat (she squints happily, blushes, hearts float
up); drag her and she stretches after the cursor, then springs back; a
double-click (or waking up) makes her wave hello.

Frame rate follows need: 60 fps while she talks, gestures or is dragged,
30 fps otherwise, 15 fps asleep or muted, nothing while hidden or minimised.
Under the OS "reduce motion" setting she doesn't float, sway, bounce or wave;
expressions still change (with short fades), and hello is a raised hand.
"""

from __future__ import annotations

import math
import os
import random
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                         QRadialGradient)
from PyQt6.QtWidgets import QWidget

from ui_theme import UIFont, reduce_motion

# Tools that operate the Mac's screen: Raya shows her holographic screen while one runs.
SCREEN_TOOLS = {"computer_task", "mac_action", "computer_control", "desktop_control", "browser_control"}

# state: background (top, middle glow, accent glow), eye glow, and the pose
LOOKS = {
    "asleep":     dict(bg=("#0B0C26", "#22185A", "#3B2A7A"), eye="#7C86E8"),
    "connecting": dict(bg=("#141B44", "#33408F", "#6F63D6"), eye="#C3CBFF"),
    "ready":      dict(bg=("#1D1450", "#6236B8", "#FF7FAE"), eye="#8FF3FF"),
    "listening":  dict(bg=("#08304F", "#138FB8", "#5BF0DC"), eye="#7FFFEA"),
    "processing": dict(bg=("#3A1452", "#D1546A", "#FFB547"), eye="#FFD27A"),
    "acting":     dict(bg=("#08332F", "#16946E", "#8BF0B5"), eye="#8CFFC4"),
    "speaking":   dict(bg=("#33105A", "#B444D0", "#FF8CC6"), eye="#FFB8EA"),
    "muted":      dict(bg=("#1B1B30", "#36365A", "#5F5F88"), eye="#B6B6D6"),
    "error":      dict(bg=("#330A22", "#9E2848", "#FF7A7A"), eye="#FF9A9A"),
}
GREET_S = 1.9          # length of the wave
PAT_S = 1.2            # length of the pat reaction


def _rgb(hex_str: str) -> tuple[float, float, float]:
    c = QColor(hex_str)
    return (c.redF(), c.greenF(), c.blueF())


def _qc(rgb, a: float = 1.0) -> QColor:
    c = QColor.fromRgbF(*(max(0.0, min(1.0, v)) for v in rgb))
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def _lerp(a, b, t):
    return a + (b - a) * t


def _mixc(a, b, t):
    return tuple(_lerp(x, y, t) for x, y in zip(a, b))


# Colours ease in OKLCH, so a change never passes through mud or grey, and never
# sweeps through amber (which means "thinking") unless amber is where it starts or ends.
def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def to_oklch(rgb) -> tuple[float, float, float]:
    r, g, b = (_lin(v) for v in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return (L, math.hypot(a, bb), math.atan2(bb, a))


def from_oklch(lch) -> tuple[float, float, float]:
    L, c, h = lch
    a, b = c * math.cos(h), c * math.sin(h)
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (_gam(4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_),
            _gam(-1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_),
            _gam(-0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_))


_AMBER = (math.radians(40), math.radians(110))


def _in_amber(h: float) -> bool:
    return _AMBER[0] <= h % (2 * math.pi) <= _AMBER[1]


def hue_path(a: float, b: float) -> float:
    """Signed hue change a → b: the short way, unless that sweeps through amber
    while neither end is amber — then the long way round."""
    d = math.remainder(b - a, 2 * math.pi)
    if _in_amber(a) or _in_amber(b):
        return d
    return d - math.copysign(2 * math.pi, d) if any(_in_amber(a + d * u / 12) for u in range(1, 12)) else d


def _ease_lch(cur, target, k):
    """Step an OKLCH colour toward a target (hue along hue_path)."""
    return (cur[0] + (target[0] - cur[0]) * k, cur[1] + (target[1] - cur[1]) * k,
            cur[2] + hue_path(cur[2], target[2]) * k)


class _Spring:
    """A damped spring toward a target (for hands, antenna, drag stretch)."""

    def __init__(self, x: float = 0.0, k: float = 90.0, damp: float = 12.0):
        self.x, self.v, self.k, self.damp = x, 0.0, k, damp

    def step(self, target: float, dt: float, snap: bool = False, calm: bool = False) -> float:
        if snap:
            self.x, self.v = target, 0.0
            return self.x
        if calm:                                      # reduce motion: glide there, no overshoot
            self.x += (target - self.x) * (1 - math.exp(-dt / 0.12))
            self.v = 0.0
            return self.x
        n = max(1, int(dt / 0.008) + 1)              # sub-steps keep it stable at 15 fps
        h = dt / n
        for _ in range(n):
            a = self.k * (target - self.x) - self.damp * self.v
            self.v += a * h
            self.x += self.v * h
        return self.x


# Poses: expression targets plus where the hands go (in head radii, from the head centre; y down)
#   eye_open 0..1, happy 0..1 (squint arcs), worry 0..1, smile -1..1, tilt (rad),
#   look (x, y) when no cursor, hand_l / hand_r positions, drop = head lowered
POSES = {
    "asleep":     dict(eye_open=0.0, happy=0.0, worry=0.0, smile=0.2, tilt=0.10, look=(0.0, 0.4), drop=0.16,
                       hand_l=(-1.25, 0.80), hand_r=(1.25, 0.80)),
    "connecting": dict(eye_open=1.0, happy=0.0, worry=0.0, smile=0.3, tilt=0.0, look=None, drop=0.0,
                       hand_l=(-1.38, 0.55), hand_r=(1.38, 0.55)),
    "ready":      dict(eye_open=1.0, happy=0.0, worry=0.0, smile=0.7, tilt=0.0, look=(0.0, 0.0), drop=0.0,
                       hand_l=(-1.38, 0.55), hand_r=(1.38, 0.55)),
    "listening":  dict(eye_open=1.15, happy=0.0, worry=0.0, smile=0.5, tilt=-0.12, look=(-0.25, -0.05), drop=0.0,
                       hand_l=(-1.22, -0.08), hand_r=(1.38, 0.58)),
    "processing": dict(eye_open=0.95, happy=0.0, worry=0.0, smile=0.15, tilt=0.08, look=(0.45, -0.55), drop=0.0,
                       hand_l=(-1.38, 0.62), hand_r=(0.50, 0.94)),
    "acting":     dict(eye_open=1.0, happy=0.0, worry=0.0, smile=0.45, tilt=0.06, look=(0.85, 0.05), drop=0.0,
                       hand_l=(-1.38, 0.62), hand_r=(1.42, 0.12)),
    "speaking":   dict(eye_open=1.0, happy=0.25, worry=0.0, smile=0.6, tilt=0.0, look=(0.0, 0.0), drop=0.0,
                       hand_l=(-1.32, 0.42), hand_r=(1.32, 0.42)),
    "muted":      dict(eye_open=0.9, happy=0.0, worry=0.0, smile=0.0, tilt=0.0, look=(0.0, 0.1), drop=0.0,
                       hand_l=(-1.38, 0.62), hand_r=(0.08, 0.36)),
    "error":      dict(eye_open=1.0, happy=0.0, worry=1.0, smile=-0.5, tilt=0.0, look=(0.0, 0.0), drop=0.0,
                       hand_l=(-0.98, 0.22), hand_r=(0.98, 0.22)),
}


class FaceModel:
    """Everything that moves, independent of drawing. step() advances it."""

    def __init__(self, seed: int = 3):
        self.state = "connecting"
        self.accent = None
        self.activity = ""                       # shown on the holographic screen while acting
        self.reduce = False
        self.t = 0.0
        self._rnd = random.Random(seed)
        lk, ps = LOOKS["connecting"], POSES["connecting"]
        self._bg_lch = [to_oklch(_rgb(c)) for c in lk["bg"]]
        self._eye_lch = to_oklch(_rgb(lk["eye"]))
        self.bg = [_rgb(c) for c in lk["bg"]]
        self.eye = _rgb(lk["eye"])
        self.ex = {k: float(ps[k]) for k in ("eye_open", "happy", "worry", "smile", "tilt", "drop")}
        self.level = 0.0
        self.bands = [0.0, 0.0, 0.0]
        self._lvl_in, self._bands_in = 0.0, [0.0, 0.0, 0.0]
        self.mouth = 0.0
        self._peak = 0.0
        self.gaze = [0.0, 0.0]
        self.hover = (0.0, 0.0)                  # cursor relative to head centre, in head radii
        self.hovering = False
        self.blink = 1.0                         # 1 open, 0 shut
        self._next_blink = 2.0
        self._blink_t = -1.0
        self.hands = {k: [_Spring(v, 70, 11), _Spring(w, 70, 11)] for k, (v, w) in
                      (("l", ps["hand_l"]), ("r", ps["hand_r"]))}
        self.antenna = _Spring(0.0, 60, 5)       # lags behind head motion (follow-through)
        self.stretch = [_Spring(0.0, 140, 9), _Spring(0.0, 140, 9)]   # drag offset, springs back
        self.drag = None                         # (dx, dy) in radii while dragging
        self.greet_t = -1.0
        self.pat_t = -1.0
        self.blush = 0.0
        self.hearts: list[list[float]] = []      # x, y, age
        self.zzz_phase = 0.0
        self.think_phase = 0.0
        self.scan = 0.0
        self.tap = 0.0
        self.look_around = 0.0
        self._prev_head = (0.0, 0.0)
        # props fade in and out (also under reduce motion: a fade is not movement)
        self.pres = {"arcs": 0.0, "bubble": 0.0, "holo": 0.0, "zzz": 0.0}
        self.holo_text = ""                      # kept while the screen fades out
        self.front_r = False                     # right hand drawn in front of the head

    # ── inputs ────────────────────────────────────────────────────────────

    def set_state(self, state: str) -> None:
        self.state = state if state in LOOKS else "ready"

    def feed(self, level: float, bands: list[float] | None = None) -> None:
        self._lvl_in = max(0.0, min(1.0, level))
        if bands:
            n = len(bands)
            a, b = max(1, n // 4), max(2, n // 2)
            self._bands_in = [max(0.0, min(1.0, v)) for v in
                              (sum(bands[:a]) / a, sum(bands[a:b]) / max(1, b - a), sum(bands[b:]) / max(1, n - b))]
        else:
            self._bands_in = [self._lvl_in] * 3

    def greet(self) -> None:
        self.greet_t = 0.0

    def pat(self) -> None:
        self.pat_t = 0.0
        if not self.reduce:
            for i in range(3):
                side = -1 if i % 2 else 1          # beside the antenna, not on it
                self.hearts.append([side * self._rnd.uniform(0.45, 0.85), -0.75 - 0.12 * i, -0.12 * i])

    @property
    def busy(self) -> bool:
        return (self.greet_t >= 0 or self.pat_t >= 0 or self.drag is not None or self.level > 0.04
                or self.state in ("speaking", "listening", "acting", "processing") or bool(self.hearts)
                or abs(self.stretch[0].v) + abs(self.stretch[1].v) > 0.05 or self.state == "error"
                or any(0.01 < v < 0.99 for v in self.pres.values()))

    # ── animation ─────────────────────────────────────────────────────────

    def step(self, dt: float) -> None:
        dt = max(0.0, min(0.1, dt))
        self.t += dt
        st = self.state
        lk, ps = LOOKS[st], POSES[st]
        k = 1 - math.exp(-dt / (0.15 if self.reduce else 0.30))
        eye_hex = self.accent if (st == "listening" and self.accent) else lk["eye"]
        self._bg_lch = [_ease_lch(c, to_oklch(_rgb(t)), k) for c, t in zip(self._bg_lch, lk["bg"])]
        self._eye_lch = _ease_lch(self._eye_lch, to_oklch(_rgb(eye_hex)), k)
        self.bg = [from_oklch(c) for c in self._bg_lch]
        self.eye = from_oklch(self._eye_lch)
        kx = 1 - math.exp(-dt / (0.10 if self.reduce else 0.16))      # expressions answer quicker
        for key in self.ex:
            self.ex[key] += (ps[key] - self.ex[key]) * kx
        # audio
        react = 1.0 if st in ("speaking", "listening") else 0.0
        lin = self._lvl_in * react
        def ease(cur, tgt, up, down):            # time-based, so 30 and 60 fps feel the same
            return cur + (tgt - cur) * (1 - math.exp(-dt / (up if tgt > cur else down)))
        self.level = ease(self.level, lin, 0.04, 0.14)
        self.bands = [ease(o, n * react, 0.035, 0.12) for o, n in zip(self.bands, self._bands_in)]
        # Speech sits high on the meter (≈0.8–0.95) and dips between syllables, so the mouth opens
        # relative to a slowly falling peak: syllable peaks open it, the dips close it.
        raw = self._lvl_in if st == "speaking" else 0.0
        self._peak = max(raw, self._peak - dt * 0.25)
        floor = self._peak - 0.22
        want_mouth = 0.0 if raw < 0.08 else max(0.0, min(1.0, (raw - floor) / 0.22)) ** 1.3
        self.mouth = ease(self.mouth, want_mouth, 0.03, 0.08)
        # blinking (also under reduce motion: it's tiny and keeps her alive)
        if self._blink_t >= 0:
            self._blink_t += dt
            u = self._blink_t / 0.16
            self.blink = abs(1 - 2 * min(1.0, u)) if u < 1 else 1.0
            if u >= 1:
                self._blink_t = -1.0
                self._next_blink = self.t + self._rnd.uniform(2.2, 5.5)
                if self._rnd.random() < 0.18:
                    self._next_blink = self.t + 0.22            # sometimes a double blink
        elif self.t >= self._next_blink and st not in ("asleep",):
            self._blink_t = 0.0
        # gaze: cursor when it's near, otherwise the pose's look (connecting: looks around)
        if st == "connecting" and not self.reduce:
            self.look_around += dt
            tgt = (0.55 * math.sin(self.look_around * 0.9), 0.2 * math.sin(self.look_around * 1.7))
        else:
            tgt = ps["look"] or (0.0, 0.0)
        if st == "acting" and not self.reduce:
            tgt = (tgt[0] + 0.12 * math.sin(self.t * 3.1), tgt[1] + 0.08 * math.sin(self.t * 1.3))
        if self.hovering and st not in ("asleep", "acting", "processing"):
            hx, hy = self.hover
            d = max(1.0, math.hypot(hx, hy) / 1.4)
            tgt = (max(-1, min(1, hx / d * 0.75)), max(-1, min(1, hy / d * 0.75)))
        gk = 1 - math.exp(-dt / 0.12)
        self.gaze[0] += (tgt[0] - self.gaze[0]) * gk
        self.gaze[1] += (tgt[1] - self.gaze[1]) * gk
        # hands
        hl, hr = ps["hand_l"], ps["hand_r"]
        if self.greet_t >= 0:
            hr = (1.18 + (0.0 if self.reduce else 0.18 * math.sin(self.greet_t * 2 * math.pi * 2.2)
                          * self._wave_env()), -0.62)
        if st == "speaking" and not self.reduce:
            g = 0.10 * math.sin(self.t * 5.0) * (0.3 + self.level)
            hl, hr = (hl[0] - g * 0.5, hl[1] - g - 0.12 * self.level), (hr[0] + g * 0.5, hr[1] + g - 0.12 * self.level)
        if st == "acting" and not self.reduce:
            self.tap = max(0.0, math.sin(self.t * 7.0)) ** 3
            hr = (hr[0] + 0.05 * self.tap, hr[1] - 0.05 * self.tap)
        if not self.reduce:
            bob = 0.03 * math.sin(self.t * 1.6 + 1.2)
            hl, hr = (hl[0], hl[1] + bob), (hr[0], hr[1] - bob)
        for side, tgt_h in (("l", hl), ("r", hr)):
            for i in range(2):
                self.hands[side][i].step(tgt_h[i], dt, calm=self.reduce)
        # drag stretch (springs back with a wobble when let go; no wobble under reduce motion)
        for i in range(2):
            tgt_s = 0.0 if self.drag is None else max(-0.45, min(0.45, self.drag[i] * 0.5))
            self.stretch[i].step(tgt_s, dt, calm=self.reduce)
        # antenna follow-through: lags the head's sideways motion and tilt
        hx_now = self.stretch[0].x + self.ex["tilt"]
        vel = (hx_now - self._prev_head[0]) / max(dt, 1e-3)
        self._prev_head = (hx_now, 0.0)
        self.antenna.step(max(-0.6, min(0.6, -vel * 0.08 - self.ex["tilt"] * 0.6)), dt, calm=self.reduce)
        # props: ~180 ms in, ~120 ms out
        want = {"arcs": st == "listening", "bubble": st == "processing", "holo": st == "acting", "zzz": st == "asleep"}
        for name, on in want.items():
            self.pres[name] = ease(self.pres[name], 1.0 if on else 0.0, 0.06, 0.04)
            if self.pres[name] < 0.005 and not on:
                self.pres[name] = 0.0
        if st == "acting" and self.activity:
            self.holo_text = self.activity
        # the hand over the face (thinking, muted) only changes drawing order once it's clear of the head
        want_front = st in ("processing", "muted")
        hx_r, hy_r = self.hands["r"][0].x, self.hands["r"][1].x
        if want_front != self.front_r and (abs(hx_r) > 1.15 or hy_r > 1.0):
            self.front_r = want_front
        # gestures
        if self.greet_t >= 0:
            self.greet_t += dt
            if self.greet_t > GREET_S:
                self.greet_t = -1.0
        if self.pat_t >= 0:
            self.pat_t += dt
            if self.pat_t > PAT_S:
                self.pat_t = -1.0
        want_blush = 1.0 if (self.pat_t >= 0 or self.greet_t >= 0) else (0.35 if st == "speaking" else 0.0)
        self.blush += (want_blush - self.blush) * (1 - math.exp(-dt / 0.25))
        for h in self.hearts:
            h[2] += dt
        self.hearts = [h for h in self.hearts if h[2] < 1.6]
        if not self.reduce:
            self.zzz_phase += dt
            self.think_phase += dt
            self.scan += dt

    # ── derived values the view reads ─────────────────────────────────────

    def happy(self) -> float:
        h = self.ex["happy"]
        if self.pat_t >= 0:
            h = max(h, math.sin(min(1.0, self.pat_t / PAT_S) * math.pi) * 1.6)
        if self.greet_t >= 0:
            h = max(h, math.sin(min(1.0, self.greet_t / GREET_S) * math.pi) * 1.3)
        return min(1.0, h)

    def _wave_env(self) -> float:
        g = self.greet_t
        return min(1.0, g * 4) * min(1.0, (GREET_S - g) * 3) if g >= 0 else 0.0

    def wave_angle(self) -> float:
        """Rotation of the waving hand about its wrist (radians)."""
        if self.greet_t < 0 or self.reduce:
            return 0.0
        return 0.45 * math.sin(self.greet_t * 2 * math.pi * 2.2 + 0.6) * self._wave_env()

    def squash(self) -> tuple[float, float]:
        """x, y scale of the head (pat squish, hello hop, drag stretch)."""
        if self.reduce:
            return 1.0, 1.0
        y = 1.0
        if self.pat_t >= 0:
            g = self.pat_t
            y += -0.16 * math.sin(g * 2 * math.pi * 1.4) * math.exp(-g * 3.0) * min(1.0, g * 10)
        if self.greet_t >= 0:
            g = self.greet_t
            y += 0.08 * math.sin(g * 2 * math.pi * 1.2 - 0.4) * math.exp(-g * 2.0) * min(1.0, g * 8)
        sx, sy = self.stretch[0].x, self.stretch[1].x
        y *= 1.0 + abs(sy) * 0.35
        x = 1.0 / math.sqrt(max(0.5, y)) * (1.0 + abs(sx) * 0.3)
        return x, y

    def head_offset(self) -> tuple[float, float]:
        """Head centre offset in radii (float, hop, drop, drag)."""
        if self.reduce:
            return self.stretch[0].x * 0.6, self.ex["drop"] + self.stretch[1].x * 0.6
        float_y = 0.045 * math.sin(self.t * 1.6) if self.state != "asleep" else 0.02 * math.sin(self.t * 0.8)
        hop = 0.0
        if self.greet_t >= 0 and self.greet_t < 0.5:
            hop = 0.18 * math.sin(self.greet_t / 0.5 * math.pi)
        return self.stretch[0].x * 0.6, float_y + self.ex["drop"] - hop + self.stretch[1].x * 0.6

    def center(self, w: float, h: float, base: float) -> tuple[float, float]:
        ox, oy = self.head_offset()
        return w * 0.5 + ox * base, h * 0.43 + oy * base

    def tilt(self) -> float:
        t = self.ex["tilt"] + self.gaze[0] * 0.07
        if not self.reduce:
            t += 0.025 * math.sin(self.t * 0.9)
            if self.state == "error":
                t += 0.03 * math.sin(self.t * 2 * math.pi * 7.0)     # a 7 Hz shake reads at 60 fps
        return t


# ── the view ──────────────────────────────────────────────────────────────

class FaceView(QWidget):
    wake_requested = pyqtSignal()
    renderer = "painter"
    FPS = {"busy": 16, "calm": 33, "idle": 66}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.model = FaceModel()
        self.audio = None
        self.level_source = None
        self._bg_small: QImage | None = None
        self._bg: QPixmap | None = None
        self._bg_age = 99
        self._stars = [(random.Random(9).random(), random.Random(i).random(), random.Random(i * 7).random())
                       for i in range(46)]
        self._last = time.monotonic()
        self._press = None
        self._moved = False
        self._paint_ms = 0.0
        self.setMouseTracking(True)
        self.setAccessibleName("Raya")
        self.setToolTip("Click to pat · drag to stretch · double-click to say hello")
        self._warm_font()
        self._tmr = QTimer(self)
        self._tmr.setTimerType(Qt.TimerType.PreciseTimer)
        self._tmr.timeout.connect(self._tick)
        if not os.environ.get("RAYA_NO_ANIM"):
            self._tmr.start(self.FPS["calm"])

    @staticmethod
    def _warm_font() -> None:
        """Load the holo screen's font now, at startup: its first draw otherwise stalls ~200 ms mid-animation."""
        img = QImage(8, 8, QImage.Format.Format_ARGB32_Premultiplied)
        p = QPainter(img)
        p.setFont(QFont(UIFont(10.0, QFont.Weight.DemiBold)))
        p.drawText(0, 8, "Calculator 128 × 7")
        p.end()

    # geometry
    def _base_radius(self) -> float:
        return max(36.0, min(self.width() * 0.15, self.height() * 0.19))

    def _rel(self, pos: QPointF) -> tuple[float, float, float]:
        R = self._base_radius()
        cx, cy = self.model.center(self.width(), self.height(), R)
        dx, dy = (pos.x() - cx) / R, (pos.y() - cy) / R
        return dx, dy, math.hypot(dx, dy * 1.1)

    def _on_face(self, pos: QPointF) -> bool:
        return self._rel(pos)[2] <= 1.25

    # animation
    def advance(self, dt: float) -> None:
        self.model.reduce = reduce_motion()
        if self.level_source is not None:
            self.model.feed(*self.level_source())
        self.model.step(dt)
        self._bg_age += 1

    def _tick(self):
        now = time.monotonic()
        dt, self._last = now - self._last, now
        win = self.window()
        if not self.isVisible() or self.width() < 10 or (win is not None and win.isMinimized()):
            return
        self.advance(dt)
        m = self.model
        want = (self.FPS["busy"] if (m.busy and not m.reduce) else
                self.FPS["idle"] if m.state in ("asleep", "muted") else self.FPS["calm"])
        if self._tmr.interval() != want:
            self._tmr.setInterval(want)
        self.update()

    # mouse
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._on_face(e.position()):
            self._press = e.position()
            self._moved = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            e.accept()
            return
        e.ignore()

    def mouseMoveEvent(self, e):
        dx, dy, d = self._rel(e.position())
        self.model.hover = (dx, dy)
        self.model.hovering = d < 4.0
        if self._press is not None:
            R = self._base_radius()
            ddx, ddy = (e.position().x() - self._press.x()) / R, (e.position().y() - self._press.y()) / R
            if abs(ddx) + abs(ddy) > 0.06:
                self._moved = True
            self.model.drag = (ddx, ddy) if self._moved else None
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor if d <= 1.25 else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, e):
        if self._press is None:
            e.ignore()
            return
        self._press = None
        self.model.drag = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if not self._moved:
            if self.model.state == "asleep":
                self.wake_requested.emit()
            else:
                self.model.pat()
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if self._on_face(e.position()):
            self.model.greet()
            e.accept()
            return
        e.ignore()

    def leaveEvent(self, e):
        self.model.hovering = False

    def frame_ms(self) -> float:
        return self._paint_ms

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._bg = None

    # painting
    def _background(self) -> QPixmap:
        """The colourful gradient: drawn small, scaled up soft, refreshed a few times a second."""
        W, H = self.width(), self.height()
        if self._bg is not None and self._bg.size() == self.size() and self._bg_age < 4:
            return self._bg
        self._bg_age = 0
        m = self.model
        sw, sh = 96, max(16, int(96 * H / max(1, W)))
        img = QImage(sw, sh, QImage.Format.Format_RGB32)
        p = QPainter(img)
        top, mid, acc = m.bg
        g = QLinearGradient(0, 0, 0, sh)
        g.setColorAt(0.0, _qc(top)); g.setColorAt(0.55, _qc(_mixc(top, mid, 0.55))); g.setColorAt(1.0, _qc(top))
        p.fillRect(0, 0, sw, sh, g)
        t = 0.0 if m.reduce else m.t
        # her aura is part of the background too: it's big, soft, and cheap at this size
        R = self._base_radius()
        hx, hy = m.center(W, H, R)
        for (x, y, r, col, a) in ((0.25 + 0.08 * math.sin(t * 0.21), 0.30 + 0.06 * math.cos(t * 0.17), 0.75, mid, 0.85),
                                  (0.78 + 0.07 * math.cos(t * 0.19), 0.72 + 0.05 * math.sin(t * 0.23), 0.70, acc, 0.55),
                                  (hx / W, hy / H, 2.4 * R / W, _mixc(acc, (1, 1, 1), 0.3), 0.40 + 0.3 * m.level)):
            rg = QRadialGradient(QPointF(x * sw, y * sh), r * sw)
            rg.setColorAt(0.0, _qc(col, a)); rg.setColorAt(1.0, _qc(col, 0.0))
            p.fillRect(0, 0, sw, sh, rg)
        # darken the top and bottom bands where the text sits
        v = QLinearGradient(0, 0, 0, sh)
        v.setColorAt(0.0, QColor(0, 0, 0, 90)); v.setColorAt(0.2, QColor(0, 0, 0, 0))
        v.setColorAt(0.60, QColor(0, 0, 0, 0)); v.setColorAt(1.0, QColor(0, 0, 0, 160))
        p.fillRect(0, 0, sw, sh, v)
        p.end()
        dpr = self.devicePixelRatioF()
        big = img.scaled(int(W * dpr), int(H * dpr), Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
        pm = QPixmap.fromImage(big)
        pm.setDevicePixelRatio(dpr)
        self._bg = pm
        return pm

    def paintEvent(self, _):
        t0 = time.perf_counter()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._background())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_scene(p, self.model, self.width(), self.height(), self._base_radius(), self._stars)
        p.end()
        self._paint_ms = (time.perf_counter() - t0) * 1000


# ── drawing ───────────────────────────────────────────────────────────────

SHELL = (0.965, 0.95, 1.0)          # pearly white-lavender


def _head_path(cx, cy, a, b, n=2.7, pts=64) -> QPainterPath:
    path = QPainterPath()
    for i in range(pts + 1):
        u = i / pts * 2 * math.pi
        c, s = math.cos(u), math.sin(u)
        x = cx + a * math.copysign(abs(c) ** (2 / n), c)
        y = cy + b * math.copysign(abs(s) ** (2 / n), s)
        (path.moveTo if i == 0 else path.lineTo)(x, y)
    path.closeSubpath()
    return path


def _glow(p: QPainter, x, y, r, rgb, a):
    g = QRadialGradient(QPointF(x, y), r)
    g.setColorAt(0.0, _qc(rgb, a)); g.setColorAt(1.0, _qc(rgb, 0.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(x, y), r, r)


def _hand(p: QPainter, x, y, r, tint, angle=0.0, alpha=1.0):
    """A round mitten hand with a little thumb, shaded like the head. angle swings it about its wrist."""
    p.save()
    p.translate(x, y + r * 1.1)
    p.rotate(math.degrees(angle))
    p.translate(0, -r * 1.1)
    p.setPen(Qt.PenStyle.NoPen)
    body = _mixc(SHELL, tint, 0.10)
    g = QRadialGradient(QPointF(-r * 0.35, -r * 0.4), r * 1.5)
    g.setColorAt(0.0, _qc((1, 1, 1), alpha)); g.setColorAt(0.55, _qc(body, alpha))
    g.setColorAt(1.0, _qc(_mixc(body, tint, 0.45), alpha))
    p.setBrush(g)
    p.drawEllipse(QPointF(r * 0.62, -r * 0.18), r * 0.36, r * 0.30)        # thumb
    p.drawEllipse(QPointF(0, 0), r, r * 0.92)
    p.restore()


def draw_scene(p: QPainter, m: FaceModel, W: int, H: int, R: float, stars) -> None:
    top, mid, acc = m.bg
    eye = m.eye
    tint = _mixc(acc, mid, 0.4)
    # twinkling sparkles, drawn as round points in three brightness groups (3 draw calls)
    groups: list[list[QPointF]] = [[], [], []]
    tt = 0 if m.reduce else m.t
    for i, (sx, sy, ph) in enumerate(stars):
        a = 0.5 + 0.5 * math.sin(tt * (0.7 + ph) + i)
        groups[min(2, int(a * 3))].append(QPointF(((sx + i * 0.137) % 1) * W, ((sy * 0.9 + i * 0.071) % 1) * H))
    for k, pts in enumerate(groups):
        if pts:
            p.setPen(QPen(QColor(255, 255, 255, 50 + 50 * k), 2.2, cap=Qt.PenCapStyle.RoundCap))
            p.drawPoints(pts)
    cx, cy = m.center(W, H, R)
    sx, sy = m.squash()
    a, b = R * 1.05 * sx, R * 0.90 * sy
    # contact shadow on the "floor": smaller and lighter when she floats higher
    floor_y = H * 0.43 + R * 1.62
    lift = max(0.0, min(1.0, (floor_y - (cy + b)) / (R * 1.2)))
    sh = QRadialGradient(QPointF(cx, floor_y), R * 1.25)
    sh.setColorAt(0.0, QColor(0, 0, 0, int(95 * (1.0 - 0.45 * lift)))); sh.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.setBrush(sh)
    p.setPen(Qt.PenStyle.NoPen)
    p.save()
    p.translate(cx, floor_y); p.scale(1.0 - 0.25 * lift, 0.22); p.translate(-cx, -floor_y)
    p.drawEllipse(QPointF(cx, floor_y), R * 1.25, R * 1.25)
    p.restore()

    hands = {s: (cx + m.hands[s][0].x * R, cy + m.hands[s][1].x * R) for s in ("l", "r")}
    st = m.state
    hand_r = R * 0.26
    front_r = m.front_r

    # listening: sound arcs by the cupped hand
    pa = m.pres["arcs"]
    if pa > 0:
        hx, hy = hands["l"]
        p.setBrush(Qt.BrushStyle.NoBrush)
        for k in range(3):
            amp = max(0.15, m.level) * (1 - k * 0.22)
            p.setPen(QPen(_qc(eye, (0.55 * amp + 0.15) * pa), 2.2))
            rr = R * (0.32 + 0.16 * k + 0.08 * m.level)
            p.drawArc(QRectF(hx - rr - R * 0.25, hy - rr, rr * 2, rr * 2), 130 * 16, 100 * 16)

    # holographic screen while acting
    ph_ = m.pres["holo"]
    if ph_ > 0:                                          # grows out from her hand
        hx_, hy_ = cx + R * 2.25, cy - R * 0.15
        sc = 1.0 if m.reduce else 0.85 + 0.15 * ph_
        p.save()
        p.setOpacity(ph_)
        ax, ay = hands["r"]
        p.translate(ax, ay); p.scale(sc, sc); p.translate(-ax, -ay)
        _holo(p, m, hx_, hy_, R, eye)
        p.restore()

    # back hand(s)
    _hand(p, *hands["l"], hand_r, tint)
    if not front_r:
        _hand(p, *hands["r"], hand_r, tint, angle=m.wave_angle())

    # head (tilted around its centre)
    p.save()
    p.translate(cx, cy)
    p.rotate(math.degrees(m.tilt()))
    p.translate(-cx, -cy)
    # antenna with follow-through
    ant = m.antenna.x
    base = QPointF(cx, cy - b * 0.96)
    tip = QPointF(cx + ant * R * 0.9, cy - b - R * 0.52)
    stem = QPainterPath(base)
    stem.quadTo(QPointF(cx + ant * R * 0.2, cy - b - R * 0.25), tip)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(_qc(_mixc(SHELL, tint, 0.35)), R * 0.06, cap=Qt.PenCapStyle.RoundCap))
    p.drawPath(stem)
    bulb = eye if st != "error" else _rgb("#FF4D5E")
    pulse = 0.5 + 0.5 * math.sin((0 if m.reduce else m.t) * (6.0 if st in ("processing", "connecting", "error") else 2.0))
    on = 0.25 if st == "asleep" else 0.75 + 0.25 * pulse
    _glow(p, tip.x(), tip.y(), R * 0.38, bulb, 0.55 * on)
    p.setBrush(_qc(_mixc(bulb, (1, 1, 1), 0.35 * on)))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(tip, R * 0.11, R * 0.11)
    # shell
    head = _head_path(cx, cy, a, b)
    lx, ly = -0.35 - m.gaze[0] * 0.15, -0.45 - m.gaze[1] * 0.1
    body = _mixc(SHELL, tint, 0.08)
    g = QRadialGradient(QPointF(cx + lx * a, cy + ly * b), R * 2.0)
    g.setColorAt(0.0, _qc((1, 1, 1))); g.setColorAt(0.45, _qc(body))
    g.setColorAt(0.85, _qc(_mixc(body, tint, 0.38))); g.setColorAt(1.0, _qc(_mixc(body, top, 0.55)))
    p.setBrush(g)
    p.drawPath(head)
    # rim light from the background colour along the lower edge
    p.save()
    p.setClipPath(head)
    rim = QLinearGradient(0, cy, 0, cy + b)
    rim.setColorAt(0.0, _qc(acc, 0.0)); rim.setColorAt(1.0, _qc(_mixc(acc, (1, 1, 1), 0.3), 0.55))
    p.fillRect(QRectF(cx - a, cy, a * 2, b), rim)
    p.restore()
    # visor (the face screen), shifted toward where she looks so the head reads as round
    gx, gy = m.gaze
    vx, vy = cx + gx * R * 0.10, cy + R * 0.04 + gy * R * 0.06
    vw, vh = a * 1.42, b * 1.08
    visor = QPainterPath()
    visor.addRoundedRect(QRectF(vx - vw / 2, vy - vh / 2, vw, vh), vh * 0.42, vh * 0.42)
    vg = QLinearGradient(0, vy - vh / 2, 0, vy + vh / 2)
    vg.setColorAt(0.0, QColor("#1C1946")); vg.setColorAt(1.0, QColor("#09081C"))
    p.setBrush(vg)
    p.setPen(QPen(_qc(_mixc(body, tint, 0.5)), max(1.5, R * 0.025)))
    p.drawPath(visor)
    p.save()
    p.setClipPath(visor)
    _glow(p, vx, vy + vh * 0.1, vw * 0.55, eye, 0.16 + 0.15 * m.level)       # screen glow
    # cheeks
    if m.blush > 0.02:
        for s in (-1, 1):
            _glow(p, vx + s * vw * 0.36, vy + vh * 0.18, R * 0.22, _rgb("#FF6FA8"), 0.55 * m.blush)
    _eyes(p, m, vx + gx * R * 0.09, vy - vh * 0.08 + gy * R * 0.07, R, eye)
    _mouth(p, m, vx + gx * R * 0.07, vy + vh * 0.24 + gy * R * 0.05, R, eye)
    # glossy reflection across the top of the visor
    gl = QLinearGradient(0, vy - vh / 2, 0, vy)
    gl.setColorAt(0.0, QColor(255, 255, 255, 55)); gl.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(gl); p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(vx - vw * 0.42, vy - vh * 0.47, vw * 0.84, vh * 0.42), vh * 0.3, vh * 0.3)
    p.restore()
    # specular highlight on the shell
    _glow(p, cx + lx * a * 0.9, cy + ly * b * 1.1, R * 0.32, (1, 1, 1), 0.85)
    p.restore()

    if front_r:
        _hand(p, *hands["r"], hand_r, tint)

    # sleep z's, thinking bubble, hearts
    pz = m.pres["zzz"]
    if pz > 0:
        # drawn as strokes, not text: the first text draw at a new size can stall ~200 ms loading the font
        p.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(3):
            ph = ((m.zzz_phase * 0.35 + i / 3) % 1.0) if not m.reduce else (i / 3 + 0.15)
            zs = R * (0.13 if i % 2 else 0.17)
            zx, zy = cx + R * (0.9 + 0.45 * ph), cy - R * (0.9 + 0.9 * ph)
            p.setPen(QPen(_qc((0.85, 0.88, 1.0), math.sin(ph * math.pi) * 0.9 * pz), max(1.5, R * 0.035),
                          cap=Qt.PenCapStyle.RoundCap, join=Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([QPointF(zx, zy - zs), QPointF(zx + zs, zy - zs), QPointF(zx, zy), QPointF(zx + zs, zy)])
    pb = m.pres["bubble"]
    if pb > 0:                                           # grows out from her head
        bx, by = cx + R * 1.25, cy - R * 1.35
        p.save()
        p.setOpacity(pb)
        sc = 1.0 if m.reduce else 0.85 + 0.15 * pb
        p.translate(cx + R * 0.8, cy - R * 0.9); p.scale(sc, sc); p.translate(-(cx + R * 0.8), -(cy - R * 0.9))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 215))
        p.drawEllipse(QPointF(cx + R * 0.85, cy - R * 0.95), R * 0.06, R * 0.06)
        p.drawEllipse(QPointF(cx + R * 1.0, cy - R * 1.12), R * 0.10, R * 0.10)
        p.drawRoundedRect(QRectF(bx - R * 0.45, by - R * 0.25, R * 0.9, R * 0.5), R * 0.25, R * 0.25)
        for i in range(3):
            up = 0.5 + 0.5 * math.sin(m.think_phase * 6.0 - i * 0.9)
            p.setBrush(_qc(_mixc(eye, top, 0.45), 0.5 + 0.5 * up))
            p.drawEllipse(QPointF(bx + (i - 1) * R * 0.24, by - R * 0.05 * up), R * 0.065, R * 0.065)
        p.restore()
    for hx, hy, age in m.hearts:
        if age < 0:
            continue
        u = age / 1.6
        _heart(p, cx + hx * R + math.sin(age * 5 + hx * 9) * R * 0.08, cy + (hy - u * 0.9) * R,
               R * (0.13 + 0.05 * u), _rgb("#FF5C9A"), math.sin(min(1.0, u * 1.2) * math.pi))


def _eyes(p, m: FaceModel, ex, ey, R, col):
    o = m.ex["eye_open"] * m.blink
    happy = m.happy()
    worry = m.ex["worry"]
    w, h = R * 0.24, R * 0.40
    for s in (-1, 1):
        x = ex + s * R * 0.37
        _glow(p, x, ey, R * 0.35, col, 0.40)
        # three eye shapes cross-fade instead of switching: closed (asleep), happy arc, open pill
        a_sleep = _smooth(0.22, 0.04, o) * (1.0 if m.ex["eye_open"] < 0.6 else 0.0)
        a_happy = _smooth(0.35, 0.65, happy) * (1 - a_sleep)
        a_open = 1 - a_sleep - a_happy
        if a_sleep > 0.01:
            p.setPen(QPen(_qc(col, 0.9 * a_sleep), R * 0.045, cap=Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(x - w * 0.8, ey - h * 0.35, w * 1.6, h * 0.55), 200 * 16, 140 * 16)
        if a_happy > 0.01:
            p.setPen(QPen(_qc(col, a_happy), R * 0.075, cap=Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(x - w * 0.75, ey - h * 0.25, w * 1.5, h * 0.75), 20 * 16, 140 * 16)
        if a_open <= 0.01:
            continue
        hh = max(R * 0.03, h * o * (1 - 0.55 * happy))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_qc(col, a_open))
        p.drawRoundedRect(QRectF(x - w / 2, ey - hh / 2, w, hh), w / 2, min(w / 2, hh / 2))
        if hh > R * 0.12:                                # catchlight
            p.setBrush(QColor(255, 255, 255, int(220 * a_open)))
            p.drawEllipse(QPointF(x - w * 0.18, ey - hh * 0.22), w * 0.16, w * 0.16)
        if worry > 0.05:
            p.setPen(QPen(_qc(col, worry), R * 0.05, cap=Qt.PenCapStyle.RoundCap))
            yb = ey - h * 0.62
            p.drawLine(QPointF(x - s * w * 0.7, yb - R * 0.07 * worry), QPointF(x + s * w * 0.6, yb + R * 0.02))


def _mouth(p, m: FaceModel, mx, my, R, col):
    if m.state == "muted":
        return                                            # her hand covers it
    open_ = m.mouth
    a_open = _smooth(0.03, 0.18, open_)                   # smile line ⇄ open mouth blend as she talks
    if a_open < 0.99:
        smile = m.ex["smile"] + 0.3 * _smooth(0.3, 0.6, m.happy())
        wdt = R * 0.26
        path = QPainterPath(QPointF(mx - wdt / 2, my))
        path.quadTo(QPointF(mx, my + R * 0.16 * smile * (1 - a_open)), QPointF(mx + wdt / 2, my))
        p.setPen(QPen(_qc(col, 1 - a_open), R * 0.055, cap=Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
    if a_open > 0.01:
        wdt = R * (0.20 + 0.10 * m.bands[1])
        hgt = R * (0.02 + 0.28 * open_)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_qc(col, a_open))
        p.drawRoundedRect(QRectF(mx - wdt / 2, my - hgt * 0.35, wdt, hgt), min(wdt, hgt) / 2, min(wdt, hgt) / 2)


def _smooth(e0: float, e1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)


def _heart(p, x, y, s, col, a):
    path = QPainterPath(QPointF(x, y + s * 0.9))
    path.cubicTo(QPointF(x - s * 1.4, y), QPointF(x - s * 0.7, y - s * 1.1), QPointF(x, y - s * 0.35))
    path.cubicTo(QPointF(x + s * 0.7, y - s * 1.1), QPointF(x + s * 1.4, y), QPointF(x, y + s * 0.9))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_qc(col, a))
    p.drawPath(path)


def _holo(p, m: FaceModel, x, y, R, col):
    """A floating holographic screen she taps while working on your Mac."""
    w, h = R * 1.55, R * 1.05
    p.save()
    p.translate(x, y)
    p.shear(0.0, -0.12)
    rect = QRectF(-w / 2, -h / 2, w, h)
    _glow(p, 0, 0, w * 0.75, col, 0.22)
    g = QLinearGradient(0, -h / 2, 0, h / 2)
    g.setColorAt(0.0, _qc(col, 0.30)); g.setColorAt(1.0, _qc(col, 0.12))
    p.setBrush(g)
    p.setPen(QPen(_qc(col, 0.85), max(1.2, R * 0.02)))
    p.drawRoundedRect(rect, R * 0.08, R * 0.08)
    p.setClipRect(rect.adjusted(R * 0.06, R * 0.06, -R * 0.06, -R * 0.06))
    p.setPen(Qt.PenStyle.NoPen)
    rows = 6
    off = 0.0 if m.reduce else (m.scan * 0.6) % 1.0
    for i in range(rows + 1):
        yy = -h / 2 + R * 0.38 + (i - off) * h * 0.11
        ww = w * (0.35 + 0.45 * ((i * 37) % 10) / 10)
        p.setBrush(_qc((1, 1, 1), 0.35))
        p.drawRoundedRect(QRectF(-w / 2 + R * 0.12, yy, ww, R * 0.035), R * 0.017, R * 0.017)
    if m.holo_text:
        f = QFont(UIFont(max(8.0, R * 0.105), QFont.Weight.DemiBold))
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 235))
        text = m.holo_text.split(" — ", 1)[-1].rstrip("…")
        p.drawText(QRectF(-w / 2 + R * 0.12, -h / 2 + R * 0.06, w - R * 0.24, R * 0.26),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
    sy = (-h / 2) + ((0.5 + 0.5 * math.sin(m.scan * 2.2)) if not m.reduce else 0.5) * h
    p.setPen(QPen(_qc(col, 0.9), max(1.0, R * 0.02)))
    p.drawLine(QPointF(-w / 2, sy), QPointF(w / 2, sy))
    p.restore()


def make_face_view(parent=None) -> FaceView:
    return FaceView(parent)

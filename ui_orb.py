"""
ui_orb.py — Raya's living orb: a 3D, audio-reactive sphere with orbiting particles.

One OrbModel holds everything that moves (colours, energy, rotation, rings,
the hello gesture) and eases between looks, so state changes never cut. Two
views draw the same model:

  OrbGLView      a GLSL sphere (lit, fresnel rim, flowing interior, wobbling
                 silhouette, scan grid) plus GL point sprites for the rings.
                 Used whenever an OpenGL context is available.
  OrbPainterView a QPainter version of the same scene for machines or test
                 runs without OpenGL (offscreen Qt, RAYA_ORB=2d).

Looks, all driven by real app state:

  asleep      small, dim ember, slow breathing; nothing orbits
  connecting  pearl, pulsing softly
  ready       pearl glass, calm breathing, one slow ring
  listening   tightens and brightens in the accent colour, ripples with your mic level
  processing  amber swirl, two rings orbit quickly
  acting      emerald, latitude grid with a scan line sweeping over it (Raya is
              working on your screen: computer_task / mac_action)
  speaking    rose-violet, surface and rings pulse with Raya's voice spectrum
  muted       graphite, still
  error       red, slight tremor

Interaction: drag the orb to spin it (it keeps the spin and slows down), the
light and a slight lean follow the cursor, a click wakes Raya when asleep, a
double-click (or waking up) plays the hello gesture: a squash-and-stretch hop,
a side-to-side wave and a ripple ring.

Frame rate follows need: 60 fps while sound, gestures or dragging move it,
30 fps when calm, 12 fps asleep or muted, nothing while hidden or minimised.
Under the OS "reduce motion" setting nothing drifts or spins on its own; level
still shows as brightness, and the hello gesture becomes a single soft pulse.
"""

from __future__ import annotations

import math
import os
import random
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QRadialGradient, QVector3D, QVector4D, QPixmap
from PyQt6.QtWidgets import QApplication, QWidget

from ui_theme import C, qcol, reduce_motion

# Tools that operate the Mac's screen: the orb shows the "acting" look while one runs.
SCREEN_TOOLS = {"computer_task", "mac_action", "computer_control", "desktop_control", "browser_control"}


def _rgb(hex_str: str) -> tuple[float, float, float]:
    c = QColor(hex_str)
    return (c.redF(), c.greenF(), c.blueF())


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def to_oklab(rgb) -> tuple[float, float, float]:
    """sRGB 0..1 → OKLab. Looks blend in OKLCH (hue the short way) so teal→amber or
    emerald→rose never pass through mud or grey."""
    r, g, b = (_lin(v) for v in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def to_oklch(rgb) -> tuple[float, float, float]:
    L, a, b = to_oklab(rgb)
    return (L, math.hypot(a, b), math.atan2(b, a))


def from_oklch(lch) -> tuple[float, float, float]:
    L, c, h = lch
    return from_oklab((L, c * math.cos(h), c * math.sin(h)))


_AMBER = (math.radians(40), math.radians(110))     # "thinking" hues: other changes don't pass through them


def _in_amber(h: float) -> bool:
    h = h % (2 * math.pi)
    return _AMBER[0] <= h <= _AMBER[1]


def hue_path(a: float, b: float) -> float:
    """Signed hue change from a to b: the short way, unless that sweeps through amber
    (which means "thinking") while neither end is amber — then the long way."""
    d = math.remainder(b - a, 2 * math.pi)
    if _in_amber(a) or _in_amber(b):
        return d
    crosses = any(_in_amber(a + d * u / 12) for u in range(1, 12))
    return d - math.copysign(2 * math.pi, d) if crosses else d


def from_oklab(lab) -> tuple[float, float, float]:
    L, a, b = lab
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (_gam(4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_),
            _gam(-1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_),
            _gam(-0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_))


# state: c1 (body), c2 (rim / glow), c3 (highlight bands), and numbers:
#   size   radius scale       bright  body brightness    glow   halo / rim
#   flow   interior speed     disp    silhouette wobble  ring   ring visibility
#   ring_v ring speed         scan    grid amount        spin   auto spin (rad/s)
#   react  how much audio level moves it                 tremor jitter
def _looks() -> dict[str, dict]:
    return {
        "asleep":     dict(c1="#1C2033", c2="#4B4E7A", c3="#7A6AA8", size=0.78, bright=0.55, glow=0.30, flow=0.10,
                           disp=0.15, ring=0.0, ring_v=0.10, scan=0.0, spin=0.05, react=0.0, tremor=0.0, stars=0.35),
        "connecting": dict(c1="#3A4256", c2="#AFC3DC", c3="#E6EEF8", size=0.92, bright=0.85, glow=0.55, flow=0.35,
                           disp=0.30, ring=0.35, ring_v=0.35, scan=0.0, spin=0.18, react=0.0, tremor=0.0, stars=0.6),
        "ready":      dict(c1="#33405A", c2="#9DB6D8", c3="#EAF1FA", size=1.0, bright=1.0, glow=0.70, flow=0.35,
                           disp=0.35, ring=0.55, ring_v=0.25, scan=0.0, spin=0.16, react=0.25, tremor=0.0, stars=0.8),
        "listening":  dict(c1="#14596A", c2="#3FE0D0", c3="#D6FFF9", size=0.94, bright=1.15, glow=1.0, flow=0.9,
                           disp=0.55, ring=0.75, ring_v=0.55, scan=0.0, spin=0.30, react=1.0, tremor=0.0, stars=1.0),
        "processing": dict(c1="#5A3412", c2="#FFB347", c3="#FFE6B0", size=0.98, bright=1.05, glow=0.95, flow=1.8,
                           disp=0.45, ring=1.0, ring_v=1.6, scan=0.0, spin=0.65, react=0.0, tremor=0.0, stars=0.9),
        "acting":     dict(c1="#0E4A3A", c2="#3DDC97", c3="#B8FFE0", size=1.0, bright=1.0, glow=0.95, flow=0.8,
                           disp=0.25, ring=0.9, ring_v=1.1, scan=1.0, spin=0.45, react=0.0, tremor=0.0, stars=0.9),
        "speaking":   dict(c1="#4A1E5E", c2="#FF6FAE", c3="#FFD6EA", size=1.04, bright=1.15, glow=1.05, flow=1.2,
                           disp=0.45, ring=0.85, ring_v=0.8, scan=0.0, spin=0.35, react=1.0, tremor=0.0, stars=1.0),
        "muted":      dict(c1="#26282C", c2="#6B6F76", c3="#92969D", size=0.86, bright=0.6, glow=0.30, flow=0.05,
                           disp=0.10, ring=0.15, ring_v=0.05, scan=0.0, spin=0.03, react=0.0, tremor=0.0, stars=0.4),
        "error":      dict(c1="#4A1A1E", c2="#FF5A66", c3="#FFC2C6", size=0.9, bright=0.9, glow=0.8, flow=0.5,
                           disp=0.40, ring=0.3, ring_v=0.2, scan=0.0, spin=0.05, react=0.0, tremor=1.0, stars=0.5),
    }


LOOKS = _looks()
_NUM_KEYS = ("size", "bright", "glow", "flow", "disp", "ring", "ring_v", "scan", "spin", "react", "tremor", "stars")
GREET_S = 1.7          # length of the hello gesture


class OrbModel:
    """Everything that moves, independent of how it's drawn. step() advances it."""

    N_RING_A, N_RING_B, N_DUST = 64, 40, 46
    _SNAP = tuple(9 + _NUM_KEYS.index(k) for k in ("spin", "ring_v", "flow"))

    def __init__(self, seed: int = 11):
        self.state = "connecting"
        self.accent = None                       # listening colour follows the UI accent when set
        self._cur = self._target_vec("connecting")
        self.level = 0.0                         # smoothed 0..1 audio level
        self.bands = [0.0, 0.0, 0.0]             # smoothed low / mid / high
        self._lvl_in, self._bands_in = 0.0, [0.0, 0.0, 0.0]
        self.flow = 0.0                          # interior phase (integrated speed)
        self.ring_phase = 0.0
        self.scan_phase = 0.0
        self.t = 0.0
        self.yaw, self.pitch, self.roll = 0.0, 0.28, 0.0
        self.vyaw, self.vpitch = 0.0, 0.0        # drag inertia (rad/s)
        self.dragging = False
        self.hover = (0.0, 0.0)                  # cursor relative to orb centre, in radii (y down)
        self.hovering = False
        self._lean = [0.0, 0.0]
        self.greet_t = -1.0                      # seconds into the hello gesture, -1 = none
        self.reduce = False
        rnd = random.Random(seed)
        self._dust = [(rnd.uniform(0, 2 * math.pi), rnd.uniform(-0.9, 0.9), rnd.uniform(1.25, 2.3),
                       rnd.uniform(0.15, 0.6) * rnd.choice((-1, 1)), rnd.uniform(0.6, 1.0)) for _ in range(self.N_DUST)]

    # ── inputs ────────────────────────────────────────────────────────────

    def _target_vec(self, state: str) -> list[float]:
        lk = LOOKS.get(state, LOOKS["ready"])
        c1 = lk["c1"]
        c2 = self.accent if (state == "listening" and self.accent) else lk["c2"]
        return [*to_oklch(_rgb(c1)), *to_oklch(_rgb(c2)), *to_oklch(_rgb(lk["c3"]))] + [lk[k] for k in _NUM_KEYS]

    def set_state(self, state: str) -> None:
        self.state = state if state in LOOKS else "ready"

    def feed(self, level: float, bands: list[float] | None = None) -> None:
        self._lvl_in = max(0.0, min(1.0, level))
        if bands:
            n = len(bands)
            a, b = max(1, n // 4), max(2, n // 2)
            lo = sum(bands[:a]) / a
            mid = sum(bands[a:b]) / max(1, b - a)
            hi = sum(bands[b:]) / max(1, n - b)
            self._bands_in = [max(0.0, min(1.0, v)) for v in (lo, mid, hi)]
        else:
            self._bands_in = [self._lvl_in] * 3

    def greet(self) -> None:
        self.greet_t = 0.0

    def drag_by(self, dx: float, dy: float, dt: float) -> None:
        """dx, dy in radii since the last move."""
        self.yaw += dx * 1.6
        self.pitch = max(-1.2, min(1.2, self.pitch + dy * 1.6))
        if dt > 0:
            cap = 6.0                                         # rad/s: a hard flick never gets dizzying
            self.vyaw = max(-cap, min(cap, 0.6 * self.vyaw + 0.4 * (dx * 1.6 / dt)))
            self.vpitch = max(-cap, min(cap, 0.6 * self.vpitch + 0.4 * (dy * 1.6 / dt)))

    # ── named values ──────────────────────────────────────────────────────

    def c1(self): return from_oklch(self._cur[0:3])
    def c2(self): return from_oklch(self._cur[3:6])
    def c3(self): return from_oklch(self._cur[6:9])

    def v(self, key: str) -> float:
        return self._cur[9 + _NUM_KEYS.index(key)]

    @property
    def busy(self) -> bool:
        """Something is moving fast enough to want 60 fps."""
        return (self.greet_t >= 0 or self.dragging or abs(self.vyaw) > 0.05 or self.level > 0.04
                or self.state in ("listening", "speaking", "processing", "acting"))

    # ── animation ─────────────────────────────────────────────────────────

    def step(self, dt: float) -> None:
        dt = max(0.0, min(0.1, dt))
        self.t += dt
        target = self._target_vec(self.state)
        # ~0.7 s to settle on a new look. Under reduce motion colours still fade (quicker),
        # only the motion values (spin, ring speed, flow) snap.
        k = 1 - math.exp(-dt / (0.2 if self.reduce else 0.35))
        snap = self._SNAP if self.reduce else ()
        cur = []
        for i, (a, b) in enumerate(zip(self._cur, target)):
            if i in snap:
                cur.append(b)
            elif i in (2, 5, 8):                  # hue: round the colour wheel, never through amber
                cur.append(a + hue_path(a, b) * k)
            else:
                cur.append(a + (b - a) * k)
        self._cur = cur
        react = self.v("react")
        lin = self._lvl_in * react
        self.level += (lin - self.level) * (0.5 if lin > self.level else 0.15)
        self.bands = [o + (n * react - o) * (0.55 if n * react > o else 0.18) for o, n in zip(self.bands, self._bands_in)]
        if not self.reduce:                       # under reduce motion nothing drifts on its own; drag still works
            self.flow += dt * self.v("flow") * (1.0 + 1.6 * self.level)
            self.ring_phase += dt * self.v("ring_v") * (1.0 + 1.2 * self.level)
            self.scan_phase += dt * 0.9
            if not self.dragging:
                self.yaw += dt * (self.v("spin") + self.vyaw)
                self.pitch += dt * self.vpitch
        if not self.dragging:
            decay = math.exp(-dt / 0.9)
            self.vyaw *= decay
            self.vpitch *= decay
            self.pitch += (0.28 - self.pitch) * (1 - math.exp(-dt / 1.6))   # drift back to a slight top view
        hx, hy = self.hover if (self.hovering and not self.reduce) else (0.0, 0.0)
        lean_k = 1 - math.exp(-dt / 0.25)
        self._lean[0] += (max(-1.5, min(1.5, hx)) - self._lean[0]) * lean_k
        self._lean[1] += (max(-1.5, min(1.5, hy)) - self._lean[1]) * lean_k
        self.roll = 0.0
        if self.greet_t >= 0:
            self.greet_t += dt
            if self.greet_t > GREET_S:
                self.greet_t = -1.0
            elif not self.reduce:
                g = self.greet_t
                # the wave: two side-to-side swings that settle
                self.roll = 0.32 * math.sin(g * 2 * math.pi * 1.6) * math.exp(-g * 1.6) * min(1.0, g * 6)

    # ── derived values the views read ─────────────────────────────────────

    def breathing(self) -> float:
        if self.reduce:
            return 0.0
        speed = 0.45 if self.state == "asleep" else 0.8
        amt = 0.035 if self.state in ("asleep", "ready", "connecting", "muted") else 0.012
        if self.state == "connecting":
            amt, speed = 0.06, 1.3
        return amt * math.sin(self.t * speed * 2 * math.pi / 2.0)

    def squash(self) -> tuple[float, float]:
        """x, y scale of the body for the hello hop."""
        if self.greet_t < 0:
            return 1.0, 1.0
        g = self.greet_t
        if self.reduce:
            return 1.0, 1.0                       # reduce motion: the hello is a glow pulse only
        # anticipation squash, stretch on the hop, squash on landing, settle
        y = 1.0 + 0.16 * math.sin(g * 2 * math.pi * 1.25 - 0.6) * math.exp(-g * 2.2) * min(1.0, g * 8)
        return 1.0 / math.sqrt(y), y

    def hop(self) -> float:
        """Vertical offset of the hello hop, in radii (positive = up)."""
        if self.greet_t < 0 or self.reduce:
            return 0.0
        g = self.greet_t
        return max(0.0, 0.30 * math.sin(min(g / 0.55, 1.0) * math.pi)) if g < 0.55 else 0.0

    def ripple(self) -> float:
        """Hello ripple progress 0..1, or -1."""
        if self.greet_t < 0 or self.reduce:
            return -1.0
        g = self.greet_t - 0.35
        return -1.0 if g < 0 else min(1.0, g / 1.2) if g < 1.2 else -1.0

    @staticmethod
    def ripple_shape(rp: float) -> tuple[float, float]:
        """Radius (in orb radii) and alpha of the ripple: eases out, fades in then out."""
        e = 1 - (1 - rp) ** 3
        fade_in = max(0.0, min(1.0, rp / 0.08))
        return 1.0 + 1.9 * e, (1 - rp) * fade_in * fade_in * (3 - 2 * fade_in)

    def burst(self) -> float:
        if self.greet_t < 0 or self.reduce:
            return 0.0
        g = self.greet_t
        return math.sin(min(1.0, g / 1.1) * math.pi) * 0.55 if g < 1.1 else 0.0

    def pulse(self) -> float:
        """Extra glow 0..1 during the hello (the whole gesture under reduce motion)."""
        if self.greet_t < 0:
            return 0.0
        return math.sin(min(1.0, self.greet_t / GREET_S) * math.pi) * (1.0 if self.reduce else 0.5)

    def shape_bands(self) -> list[float]:
        """Bands that bend the silhouette: none under reduce motion (level shows as light)."""
        return [0.0, 0.0, 0.0] if self.reduce else self.bands

    def radius(self, base: float) -> float:
        grow = 0.0 if self.reduce else 0.14 * self.level
        return base * self.v("size") * (1.0 + self.breathing() + grow)

    def center(self, w: float, h: float, base: float) -> tuple[float, float]:
        """Orb centre in widget px (y down), with the lean and the hop applied."""
        cx, cy = w * 0.5, h * 0.44
        trem = self.v("tremor")
        jx = jy = 0.0
        if trem > 0.01 and not self.reduce:
            jx = math.sin(self.t * 47.0) * 1.6 * trem
            jy = math.cos(self.t * 39.0) * 1.2 * trem
        return (cx + self._lean[0] * base * 0.06 + jx,
                cy + self._lean[1] * base * 0.05 - self.hop() * base + jy)

    def light(self) -> tuple[float, float, float]:
        """Light direction in view space (y up), following the cursor."""
        hx, hy = self._lean
        x, y, z = -0.45 + hx * 0.55, 0.55 - hy * 0.55, 0.85
        n = math.sqrt(x * x + y * y + z * z)
        return (x / n, y / n, z / n)

    def rotation(self) -> list[list[float]]:
        """3×3 rotation (rows), view = R · model. Yaw about y, then pitch about x, then roll about z."""
        cy, sy = math.cos(self.yaw), math.sin(self.yaw)
        cp, sp = math.cos(self.pitch), math.sin(self.pitch)
        cr, sr = math.cos(self.roll), math.sin(self.roll)
        ry = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]
        rx = [[1, 0, 0], [0, cp, -sp], [0, sp, cp]]
        rz = [[cr, -sr, 0], [sr, cr, 0], [0, 0, 1]]

        def mul(a, b):
            return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        return mul(rz, mul(rx, ry))

    def particles(self, cx: float, cy: float, R: float) -> list[tuple[float, float, float, float, float, float, float]]:
        """Orbiting points as (x, y, size_px, r, g, b, alpha) in widget px, back to front."""
        ring = self.v("ring")
        burst = self.burst()
        if ring < 0.02 and burst <= 0:
            return []
        m = self.rotation()
        c2, c3 = self.c2(), self.c3()
        lvl = self.level
        lo, mid, hi = self.bands
        f = 4.5                                   # camera distance in radii (perspective)
        out = []

        def emit(x, y, z, size, mixc, alpha):
            vx = m[0][0] * x + m[0][1] * y + m[0][2] * z
            vy = m[1][0] * x + m[1][1] * y + m[1][2] * z
            vz = m[2][0] * x + m[2][1] * y + m[2][2] * z
            s = f / (f - vz)
            px, py = cx + vx * R * s, cy - vy * R * s
            a = alpha * (0.45 + 0.55 * (vz + 2.4) / 4.8)
            if vz < 0 and math.hypot(px - cx, py - cy) < R * 0.98:
                a *= 0.10                          # behind the body
            col = tuple(c2[i] + (c3[i] - c2[i]) * mixc for i in range(3))
            out.append((vz, px, py, size * s, *col, max(0.0, min(1.0, a))))

        tilt_a, tilt_b = 1.08, -0.92
        ca, sa = math.cos(tilt_a), math.sin(tilt_a)
        cb, sb = math.cos(tilt_b), math.sin(tilt_b)
        ra = (1.72 + 0.14 * lo + burst) * (1.0 + 0.04 * math.sin(self.t * 1.3))
        for i in range(self.N_RING_A):
            u = i / self.N_RING_A * 2 * math.pi + self.ring_phase
            wob = 1.0 + 0.05 * math.sin(u * 5 + self.flow * 2) * (0.3 + mid)
            x, y0 = math.cos(u) * ra * wob, math.sin(u) * ra * wob
            emit(x, y0 * ca, y0 * sa, 2.6 + 1.6 * hi * (i % 3 == 0), 0.3 + 0.7 * (i % 4 == 0), ring)
        rb = (2.15 + 0.12 * mid + burst * 1.3)
        ring_b = ring * max(0.0, min(1.0, (self.v("ring_v") - 0.3) / 0.6)) + burst
        if ring_b > 0.02:
            for i in range(self.N_RING_B):
                u = -i / self.N_RING_B * 2 * math.pi - self.ring_phase * 0.7
                x, y0 = math.cos(u) * rb, math.sin(u) * rb
                emit(x, y0 * cb, y0 * sb, 2.1, 0.6, min(1.0, ring_b) * 0.85)
        for ang, h, rad, sp, br in self._dust:
            a = ang + self.ring_phase * sp
            rr = rad * (1.0 + burst * 0.8 + 0.15 * lvl)
            ch = math.sqrt(max(0.0, 1 - h * h))
            emit(math.cos(a) * ch * rr, h * rr, math.sin(a) * ch * rr, 1.6 + 1.4 * br, 1.0, (ring * 0.6 + burst) * br)
        out.sort(key=lambda t: t[0])
        return [t[1:] for t in out]


# ── shared widget behaviour ───────────────────────────────────────────────

class _OrbBase:
    """Mouse handling, frame pacing and the audio feed, shared by both views."""

    wake_requested = None    # set as pyqtSignal on the concrete classes
    FPS = {"busy": 16, "calm": 33, "idle": 83}

    def _orb_init(self):
        self.model = OrbModel()
        self.audio = None                  # AudioEngine with levels(); read each frame
        self.level_source = None           # callable() -> (level, bands) set by the stage
        self._last = time.monotonic()
        self._press = None
        self._moved = False
        self._last_move = (0.0, QPointF())
        self._paint_ms = 0.0
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAccessibleName("Raya")
        self.setToolTip("Drag to spin · double-click to say hello")
        self._tmr = QTimer(self)
        self._tmr.setTimerType(Qt.TimerType.PreciseTimer)
        self._tmr.timeout.connect(self._tick)
        if not os.environ.get("RAYA_NO_ANIM"):
            self._tmr.start(self.FPS["calm"])

    def _base_radius(self) -> float:
        return max(40.0, min(self.width() * 0.19, self.height() * 0.22))

    def advance(self, dt: float) -> None:
        """Step the model by dt (used by the timer and by the recorder for fixed-step frames)."""
        self.model.reduce = reduce_motion()
        if self.level_source is not None:
            lvl, bands = self.level_source()
            self.model.feed(lvl, bands)
        self.model.step(dt)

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

    def _rel(self, pos: QPointF) -> tuple[float, float, float]:
        R = self.model.radius(self._base_radius())
        cx, cy = self.model.center(self.width(), self.height(), self._base_radius())
        dx, dy = (pos.x() - cx) / R, (pos.y() - cy) / R
        return dx, dy, math.hypot(dx, dy)

    def _on_orb(self, pos: QPointF) -> bool:
        return self._rel(pos)[2] <= 1.25

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._on_orb(e.position()):
            self._press = e.position()
            self._last_move = (time.monotonic(), e.position())
            self._moved = False
            self.model.dragging = True
            self.model.vyaw = self.model.vpitch = 0.0
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            e.accept()
            return
        e.ignore()

    def mouseMoveEvent(self, e):
        dx, dy, d = self._rel(e.position())
        self.model.hover = (dx, dy)
        self.model.hovering = d < 3.0
        if self.model.dragging:
            t0, p0 = self._last_move
            now = time.monotonic()
            R = max(1.0, self.model.radius(self._base_radius()))
            mx, my = (e.position().x() - p0.x()) / R, (e.position().y() - p0.y()) / R
            if self._press is not None and (e.position() - self._press).manhattanLength() > 4:
                self._moved = True
            self.model.drag_by(mx, my, now - t0)
            self._last_move = (now, e.position())
            self.update()
        elif not self.model.dragging:
            self.setCursor(Qt.CursorShape.OpenHandCursor if d <= 1.25 else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, e):
        if self.model.dragging:
            self.model.dragging = False
            if time.monotonic() - self._last_move[0] > 0.08:
                self.model.vyaw = self.model.vpitch = 0.0       # held still before letting go: no fling
            if self.model.reduce:
                self.model.vyaw = self.model.vpitch = 0.0       # reduce motion: never keeps spinning
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if not self._moved and self.model.state == "asleep" and self.wake_requested is not None:
                self.wake_requested.emit()
            self._press = None
            e.accept()
            return
        e.ignore()

    def mouseDoubleClickEvent(self, e):
        if self._on_orb(e.position()):
            self.model.greet()
            e.accept()
            return
        e.ignore()

    def leaveEvent(self, e):
        self.model.hovering = False

    def frame_ms(self) -> float:
        """CPU time of the last paint, in ms (for tests and tuning)."""
        return self._paint_ms


# ── QPainter view (no OpenGL) ─────────────────────────────────────────────

class OrbPainterView(_OrbBase, QWidget):
    wake_requested = pyqtSignal()
    renderer = "painter"

    def __init__(self, parent=None):
        QWidget.__init__(self, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._bg: QPixmap | None = None
        self._orb_init()

    def _background(self) -> QPixmap:
        if self._bg is None or self._bg.size() != self.size():
            pm = QPixmap(self.size())
            pm.fill(qcol(C.BG))
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            g = QRadialGradient(QPointF(self.width() * 0.5, self.height() * 0.44), max(self.width(), self.height()) * 0.65)
            g.setColorAt(0.0, qcol("#171A22")); g.setColorAt(1.0, qcol(C.BG))
            p.fillRect(pm.rect(), g)
            rnd = random.Random(5)
            p.setPen(Qt.PenStyle.NoPen)
            for _ in range(int(self.width() * self.height() / 5200)):
                c = QColor(200, 212, 255, rnd.randint(25, 110))
                p.setBrush(c)
                p.drawEllipse(QPointF(rnd.random() * self.width(), rnd.random() * self.height()), 0.8, 0.8)
            p.end()
            self._bg = pm
        return self._bg

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._bg = None

    def paintEvent(self, _):
        t0 = time.perf_counter()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._background())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_scene(p, self.model, self.width(), self.height(), self._base_radius())
        p.end()
        self._paint_ms = (time.perf_counter() - t0) * 1000


def _qc(rgb, a: float = 1.0) -> QColor:
    c = QColor.fromRgbF(max(0.0, min(1.0, rgb[0])), max(0.0, min(1.0, rgb[1])), max(0.0, min(1.0, rgb[2])))
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def paint_scene(p: QPainter, m: OrbModel, W: int, H: int, base: float) -> None:
    """The QPainter version of the orb (also used to draw a still for tests)."""
    R = m.radius(base)
    cx, cy = m.center(W, H, base)
    c1, c2, c3 = m.c1(), m.c2(), m.c3()
    glow, bright, lvl = m.v("glow") + 0.6 * m.pulse(), m.v("bright"), m.level
    sx, sy = m.squash()
    # halo
    hg = QRadialGradient(QPointF(cx, cy), R * 3.0)
    hg.setColorAt(0.0, _qc(c2, 0.30 * glow * (0.7 + 0.5 * lvl)))
    hg.setColorAt(0.35, _qc(c2, 0.10 * glow))
    hg.setColorAt(1.0, _qc(c2, 0.0))
    p.fillRect(QRectF(cx - R * 3, cy - R * 3, R * 6, R * 6), hg)
    # ripple
    rp = m.ripple()
    if rp >= 0:
        p.setBrush(Qt.BrushStyle.NoBrush)
        rk, ra = m.ripple_shape(rp)
        p.setPen(QPen(_qc(c3, ra * 0.8), 2.0 + 3 * (1 - rp)))
        rr = R * rk
        p.drawEllipse(QPointF(cx, cy), rr, rr)
    # particles behind the body (dimmed by the model) go under it, the rest over it
    back, front = [], []
    for t in m.particles(cx, cy, R):
        (back if (t[6] < 0.2 and math.hypot(t[0] - cx, t[1] - cy) < R) else front).append(t)
    p.setPen(Qt.PenStyle.NoPen)
    for x, y, s, r, g, b, a in back:
        p.setBrush(_qc((r, g, b), a)); p.drawEllipse(QPointF(x, y), s * 0.5, s * 0.5)
    # body: silhouette wobbles with the noise phase and the voice bands
    disp = m.v("disp")
    lo, mid, hi = m.shape_bands()
    path = QPainterPath()
    n = 64
    for i in range(n + 1):
        a = i / n * 2 * math.pi
        wob = disp * (0.45 * math.sin(a * 2 + m.flow * 1.1) * 0.5 + 0.35 * math.sin(a * 3 + m.flow * 1.3) * lo
                      + 0.2 * math.sin(a * 7 - m.flow * 2.1) * hi + 0.25 * math.sin(a * 5 + m.flow * 0.7) * mid)
        rr = R * (1.0 + wob * 0.11)
        x, y = cx + math.cos(a) * rr * sx, cy - math.sin(a) * rr * sy
        (path.moveTo if i == 0 else path.lineTo)(x, y)
    lx, ly, _lz = m.light()
    body = QRadialGradient(QPointF(cx + lx * R * 0.45, cy - ly * R * 0.45), R * 1.35)
    body.setColorAt(0.0, _qc(tuple(min(1.0, (c3[i] * 0.5 + c2[i] * 0.5) * bright) for i in range(3))))
    body.setColorAt(0.45, _qc(tuple(c1[i] * bright * 1.2 + c2[i] * 0.15 for i in range(3))))
    body.setColorAt(1.0, _qc(tuple(c1[i] * 0.6 for i in range(3))))
    p.setBrush(body)
    p.drawPath(path)
    # flowing band across the body
    p.save()
    p.setClipPath(path)
    band = QRadialGradient(QPointF(cx + math.cos(m.flow) * R * 0.5, cy + math.sin(m.flow * 0.8) * R * 0.4), R * 0.9)
    band.setColorAt(0.0, _qc(c3, 0.28 + 0.3 * lvl)); band.setColorAt(1.0, _qc(c3, 0.0))
    p.fillRect(QRectF(cx - R * 1.3, cy - R * 1.3, R * 2.6, R * 2.6), band)
    if m.v("scan") > 0.02:
        sc = m.v("scan")
        p.setPen(QPen(_qc(c3, 0.25 * sc), 1.0))
        for k in range(-3, 4):
            yy = cy + k * R / 3.5
            p.drawLine(QPointF(cx - R, yy), QPointF(cx + R, yy))
        sy_ = cy + math.sin(m.scan_phase * 2.0) * R * 0.85
        p.setPen(QPen(_qc(c3, 0.9 * sc), 2.0))
        p.drawLine(QPointF(cx - R, sy_), QPointF(cx + R, sy_))
    p.restore()
    # rim + specular highlight
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(_qc(c2, 0.55 * glow + 0.3 * lvl), 1.6 + 2.0 * lvl))
    p.drawPath(path)
    hl = QRadialGradient(QPointF(cx + lx * R * 0.5, cy - ly * R * 0.5), R * 0.32)
    hl.setColorAt(0.0, QColor(255, 255, 255, 120)); hl.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(hl)
    p.drawEllipse(QPointF(cx + lx * R * 0.5, cy - ly * R * 0.5), R * 0.32, R * 0.32)
    for x, y, s, r, g, b, a in front:
        p.setBrush(_qc((r, g, b), a)); p.drawEllipse(QPointF(x, y), s * 0.5, s * 0.5)


# ── OpenGL view ───────────────────────────────────────────────────────────

_VERT = """#version 120
attribute vec2 a_pos;
void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }
"""

_FRAG = """#version 120
uniform vec2 u_res;      // logical px
uniform float u_px;      // device pixel ratio
uniform vec2 u_center;   // logical px, origin bottom-left
uniform float u_radius;
uniform mat3 u_rot;
uniform vec3 u_c1, u_c2, u_c3, u_bg, u_light, u_bands;
uniform float u_flow, u_energy, u_disp, u_glow, u_bright, u_scan, u_scanPhase, u_ripple, u_stars, u_time;
uniform vec2 u_squash, u_parallax;

float hash3(vec3 p) { p = fract(p * 0.3183099 + 0.1); p *= 17.0; return fract(p.x * p.y * p.z * (p.x + p.y + p.z)); }
float vnoise(vec3 x) {
    vec3 i = floor(x), f = fract(x); f = f * f * (3.0 - 2.0 * f);
    return mix(mix(mix(hash3(i), hash3(i + vec3(1,0,0)), f.x), mix(hash3(i + vec3(0,1,0)), hash3(i + vec3(1,1,0)), f.x), f.y),
               mix(mix(hash3(i + vec3(0,0,1)), hash3(i + vec3(1,0,1)), f.x), mix(hash3(i + vec3(0,1,1)), hash3(i + vec3(1,1,1)), f.x), f.y), f.z);
}
float hash2(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }

vec3 stars(vec2 fc) {
    vec3 acc = vec3(0.0);
    for (int L = 0; L < 2; L++) {
        float fl = float(L);
        float sc = mix(34.0, 63.0, fl);
        vec2 q = (fc + u_parallax * mix(5.0, 13.0, fl)) / sc;
        vec2 id = floor(q), f = fract(q) - 0.5;
        float h = hash2(id + fl * 17.0);
        vec2 off = vec2(hash2(id + 3.1), hash2(id + 7.7)) - 0.5;
        float d = length(f - off * 0.7);
        float tw = 0.55 + 0.45 * sin(u_time * (0.5 + h * 1.6) + h * 40.0);
        acc += vec3(0.72, 0.80, 1.0) * smoothstep(0.075, 0.0, d) * tw * step(0.74, h) * (h - 0.6) * 3.0;
    }
    return acc;
}

void main() {
    vec2 fc = gl_FragCoord.xy / u_px;
    vec2 p = (fc - u_center) / u_radius;
    p /= u_squash;
    float d = length(p);
    float ang = atan(p.y, p.x);
    float n0 = vnoise(vec3(cos(ang) * 1.4 + u_flow * 0.35, sin(ang) * 1.4, u_flow * 0.25));
    float wob = u_disp * ((n0 - 0.5) * 0.9 + 0.35 * sin(ang * 3.0 + u_flow * 1.3) * u_bands.x
                          + 0.22 * sin(ang * 7.0 - u_flow * 2.1) * u_bands.z + 0.25 * sin(ang * 5.0 + u_flow * 0.7) * u_bands.y);
    float R = 1.0 + wob * 0.11;
    float aa = 1.2 / u_radius;

    vec3 col = u_bg;
    vec2 uv = fc / u_res;
    col += vec3(0.035, 0.04, 0.06) * (1.0 - length(uv - vec2(0.5, 0.56)));
    col += stars(fc) * u_stars;
    float outside = max(d - R, 0.0);
    col += u_c2 * u_glow * 0.42 * exp(-outside * 3.4) * (0.65 + 0.5 * u_energy);
    col += u_c1 * u_glow * 0.30 * exp(-outside * 1.0);
    if (u_ripple >= 0.0) {
        float rr = 1.0 + 1.9 * (1.0 - pow(1.0 - u_ripple, 3.0));      // eases out
        float w = 0.03 + 0.07 * u_ripple;
        float fade = (1.0 - u_ripple) * smoothstep(0.0, 0.08, u_ripple);   // fades in, then out
        col += mix(u_c3, u_c2, u_ripple) * smoothstep(w, 0.0, abs(d - rr)) * fade * 0.85;
    }

    float mask = smoothstep(R + aa, R - aa, d);
    if (mask > 0.0) {
        vec2 q = p / R;
        float z = sqrt(max(0.0, 1.0 - dot(q, q)));
        vec3 n = vec3(q, z);
        vec3 w = n * u_rot;                       // view -> model (u_rot is orthonormal)
        // flowing interior: domain-warped noise, thin luminous filaments, a core that glows with the voice
        float a = vnoise(w * 1.25 + vec3(0.0, u_flow * 0.25, 0.0));
        vec3 wq = w + 0.65 * vec3(a - 0.5, vnoise(w * 1.4 + 4.0 + u_flow * 0.2) - 0.5, 0.5 - a);
        float b = vnoise(wq * 2.1 - vec3(u_flow * 0.18));
        float fil = pow(1.0 - abs(sin((wq.y * 1.8 + b * 1.4) * 3.14159 + u_flow * 0.6)), 7.0);
        float fil2 = pow(1.0 - abs(sin((wq.x * 1.5 - b * 1.1) * 3.14159 - u_flow * 0.45)), 9.0);
        vec3 base = mix(u_c1, u_c2, smoothstep(0.15, 0.95, b) * 0.85);
        base += u_c3 * (fil * 0.42 + fil2 * 0.25) * (0.7 + 0.6 * u_energy);
        vec3 L = normalize(u_light);
        float diff = clamp(dot(n, L), 0.0, 1.0);
        float rim = pow(1.0 - z, 2.6);
        vec3 h = normalize(L + vec3(0.0, 0.0, 1.0));
        float spec = pow(clamp(dot(n, h), 0.0, 1.0), 60.0);
        vec3 orb = base * (0.42 + 0.58 * diff) * u_bright;
        orb += mix(u_c2, u_c3, 0.4) * pow(z, 2.2) * (0.10 + 0.55 * u_energy) * u_bright;   // inner light
        orb += u_c2 * rim * (0.9 + u_energy * 1.3) * u_glow;
        orb += vec3(1.0) * spec * 0.5;
                if (u_scan > 0.001) {
            float lat = asin(clamp(w.y, -1.0, 1.0));
            float lon = atan(w.z, w.x);
            float gl = abs(fract(lat * 7.0 / 3.14159) - 0.5);
            float go = abs(fract(lon * 9.0 / 6.28318) - 0.5);
            float lines = max(smoothstep(0.05, 0.0, 0.5 - gl), smoothstep(0.04, 0.0, 0.5 - go) * z);
            float sweep = exp(-pow((n.y - sin(u_scanPhase * 2.0) * 0.85) * 7.0, 2.0));
            orb += u_c3 * u_scan * (lines * 0.45 + sweep * 0.7);
        }
        col = mix(col, orb, mask);
    }
    vec2 vv = uv - 0.5;
    col *= 1.0 - dot(vv, vv) * 0.6;
    col += (hash2(fc + fract(u_time)) - 0.5) / 255.0;   // dither: no banding in the dark gradient
    gl_FragColor = vec4(col, 1.0);
}
"""

_PVERT = """#version 120
attribute vec3 a_pt;     // x, y in logical px (y down), size in px
attribute vec4 a_col;
uniform vec2 u_res;
uniform float u_px;
varying vec4 v_col;
void main() {
    vec2 c = a_pt.xy / u_res * 2.0 - 1.0;
    gl_Position = vec4(c.x, -c.y, 0.0, 1.0);
    gl_PointSize = a_pt.z * u_px * 3.4;
    v_col = a_col;
}
"""

_PFRAG = """#version 120
varying vec4 v_col;
void main() {
    float r = length(gl_PointCoord - 0.5) * 2.0;
    float core = smoothstep(0.32, 0.0, r);
    float halo = smoothstep(1.0, 0.0, r);
    gl_FragColor = vec4((v_col.rgb * 0.7 + 0.3) * v_col.a * (core * 1.2 + halo * halo * 0.55), 0.0);
}
"""

try:
    from PyQt6.QtOpenGL import (QOpenGLShader, QOpenGLShaderProgram, QOpenGLVersionFunctionsFactory,
                                QOpenGLVersionProfile)
    from PyQt6.QtOpenGLWidgets import QOpenGLWidget
    _HAVE_GL = True
except Exception:                                          # pragma: no cover - PyQt6 without OpenGL
    _HAVE_GL = False
    QOpenGLWidget = QWidget                                # type: ignore


class OrbGLView(_OrbBase, QOpenGLWidget):                  # type: ignore[misc]
    wake_requested = pyqtSignal()
    failed = pyqtSignal(str)
    renderer = "gl"

    def __init__(self, parent=None):
        QOpenGLWidget.__init__(self, parent)
        self._prog = self._pprog = self._f = None
        self._broken = ""
        self._orb_init()

    def initializeGL(self):
        try:
            prof = QOpenGLVersionProfile()
            prof.setVersion(2, 1)
            self._f = QOpenGLVersionFunctionsFactory.get(prof, self.context())
            self._f.initializeOpenGLFunctions()
            self._prog = self._build(_VERT, _FRAG)
            self._pprog = self._build(_PVERT, _PFRAG)
        except Exception as e:                             # driver without GL 2.1 / GLSL 1.20
            self._broken = str(e) or e.__class__.__name__
            QTimer.singleShot(0, lambda: self.failed.emit(self._broken))

    def _build(self, vs: str, fs: str):
        prog = QOpenGLShaderProgram(self)
        if not (prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vs)
                and prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fs) and prog.link()):
            raise RuntimeError("orb shader: " + prog.log().strip()[:300])
        return prog

    _QUAD = None

    def paintGL(self):
        if self._broken or self._prog is None:
            return
        t0 = time.perf_counter()
        f, m = self._f, self.model
        W, H = max(1, self.width()), max(1, self.height())
        dpr = self.devicePixelRatioF()
        base = self._base_radius()
        R = m.radius(base)
        cx, cy = m.center(W, H, base)
        f.glDisable(0x0BE2)                                 # GL_BLEND
        pr = self._prog
        pr.bind()
        pr.setUniformValue("u_res", float(W), float(H))
        pr.setUniformValue("u_px", float(dpr))
        pr.setUniformValue("u_center", float(cx), float(H - cy))
        pr.setUniformValue("u_radius", float(R))
        rot = m.rotation()
        from PyQt6.QtGui import QMatrix3x3
        # QMatrix3x3 takes row-major values; GLSL `n * u_rot` then applies the transpose (view -> model)
        pr.setUniformValue("u_rot", QMatrix3x3([v for row in rot for v in row]))
        for name, rgb in (("u_c1", m.c1()), ("u_c2", m.c2()), ("u_c3", m.c3()), ("u_bg", _rgb(C.BG)),
                          ("u_light", m.light()), ("u_bands", tuple(m.shape_bands()))):
            pr.setUniformValue(name, QVector3D(*rgb))
        sx, sy = m.squash()
        pr.setUniformValue("u_squash", float(sx), float(sy))
        lx, ly = m._lean
        pr.setUniformValue("u_parallax", float(-lx), float(ly))
        for name, val in (("u_flow", m.flow), ("u_energy", m.level), ("u_disp", m.v("disp")), ("u_glow", m.v("glow") + 0.6 * m.pulse()),
                          ("u_bright", m.v("bright")), ("u_scan", m.v("scan")), ("u_scanPhase", m.scan_phase),
                          ("u_ripple", m.ripple()), ("u_stars", m.v("stars")), ("u_time", 0.0 if m.reduce else m.t)):
            pr.setUniformValue(name, float(val))
        loc = pr.attributeLocation("a_pos")
        pr.enableAttributeArray(loc)
        from PyQt6.QtGui import QVector2D
        if OrbGLView._QUAD is None:
            OrbGLView._QUAD = [QVector2D(-1, -1), QVector2D(1, -1), QVector2D(-1, 1), QVector2D(1, 1)]
        pr.setAttributeArray(loc, OrbGLView._QUAD)
        f.glDrawArrays(0x0005, 0, 4)                        # GL_TRIANGLE_STRIP
        pr.disableAttributeArray(loc)
        pr.release()

        parts = m.particles(cx, cy, R)
        if parts:
            pp = self._pprog
            pp.bind()
            f.glEnable(0x0BE2)
            f.glBlendFunc(1, 1)                             # additive: GL_ONE, GL_ONE
            f.glEnable(0x8642)                              # GL_VERTEX_PROGRAM_POINT_SIZE
            f.glEnable(0x8861)                              # GL_POINT_SPRITE (gl_PointCoord on GL 2.1)
            f.glTexEnvi(0x8861, 0x8862, 1)                  # GL_COORD_REPLACE = GL_TRUE
            pp.setUniformValue("u_res", float(W), float(H))
            pp.setUniformValue("u_px", float(dpr))
            la, lc = pp.attributeLocation("a_pt"), pp.attributeLocation("a_col")
            pp.enableAttributeArray(la); pp.enableAttributeArray(lc)
            pp.setAttributeArray(la, [QVector3D(x, y, s) for x, y, s, *_ in parts])
            pp.setAttributeArray(lc, [QVector4D(r, g, b, a) for _x, _y, _s, r, g, b, a in parts])
            f.glDrawArrays(0x0000, 0, len(parts))           # GL_POINTS
            pp.disableAttributeArray(la); pp.disableAttributeArray(lc)
            f.glDisable(0x0BE2)
            pp.release()
        self._paint_ms = (time.perf_counter() - t0) * 1000


def gl_allowed() -> bool:
    """OpenGL view unless told otherwise or running on a platform with no GPU surface."""
    if os.environ.get("RAYA_ORB", "").lower() in ("2d", "painter", "off"):
        return False
    if not _HAVE_GL:
        return False
    app = QApplication.instance()
    plat = app.platformName() if app is not None else ""
    return plat not in ("offscreen", "minimal", "vnc")


def make_orb_view(parent=None):
    return OrbGLView(parent) if gl_allowed() else OrbPainterView(parent)

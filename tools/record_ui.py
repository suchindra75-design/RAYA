"""
tools/record_ui.py — record a short demo of Raya's window for the portfolio.

It drives the real MainWindow (hidden, never on screen; no mic, no network, no
API key) through a scripted conversation with spoken lines from macOS `say`,
renders every frame at a fixed 60 fps step so the motion is perfectly smooth,
and muxes the voices in:

  asleep → "Okay Raya" → wakes and waves → a pat (hearts)
  → "Email Maya the launch notes…" → drafts it → her real approval card shows the
    mail → "Send it." → sent
  → "Message Sam on WhatsApp…" → the WhatsApp card → a click on Send → sent
  → "Play some lo-fi on YouTube" → playing
  → "Thanks Raya, good night" → back to sleep

The actions are staged: no app is opened and nothing is sent. The cards, task
rows and states are Raya's real UI, fed the events a live session would send.

Run (about 3–4 minutes on an Intel Mac):

    ../../../.venv/bin/python tools/record_ui.py docs/portfolio/raya-face-demo.mp4

Options: --fps 60  --size 1440x810  --out-size 1920x1080  --raya-voice Samantha
--user-voice Rishi  --still 12.5 (save one PNG at that second instead of a video).
The window uses a throwaway config (assistant "Raya", no user name, a fake key),
so nothing personal ends up in the video.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QEvent, QPointF, Qt                         # noqa: E402
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPainterPath, QPen  # noqa: E402
from PyQt6.QtWidgets import QApplication                            # noqa: E402

RATE = 24000
BANDS = 24


# ── audio ─────────────────────────────────────────────────────────────────

def say(text: str, voice: str, work: Path) -> np.ndarray:
    aiff, wav = work / "s.aiff", work / "s.wav"
    subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{RATE}", "-c", "1", str(aiff), str(wav)],
                   check=True, capture_output=True)
    with wave.open(str(wav)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0


def meter(track: np.ndarray, t: float, prev: list[float]) -> tuple[float, list[float]]:
    """dBFS and a 24-band spectrum like audio.engine computes, 40 ms around t."""
    i = int(t * RATE)
    blk = track[max(0, i - 480):i + 480]
    rms = float(np.sqrt(np.mean(blk * blk))) if len(blk) else 0.0
    db = 20 * math.log10(rms + 1e-9)
    if rms > 1e-4:
        mag = np.abs(np.fft.rfft(blk * np.hanning(len(blk))))
        edges = np.geomspace(2, len(mag) - 1, BANDS + 1).astype(int)
        bands = [float(np.mean(mag[edges[k]:max(edges[k] + 1, edges[k + 1])])) for k in range(BANDS)]
        new = [min(1.0, max(0.0, (20 * math.log10(b + 1e-9) + 30) / 45)) for b in bands]
        spec = [max(n, 0.85 * o) for n, o in zip(new, prev)]
    else:
        spec = [0.85 * o for o in prev]
    return db, spec


class FakeAudio:
    """Stands in for AudioEngine: the levels come from the scripted voices."""
    settings = SimpleNamespace(processing_enabled=False)
    is_playing = False

    def __init__(self):
        self._lv = {"mic_db": -120.0, "out_db": -120.0, "speech": False, "playing": False,
                    "spectrum": [0.0] * BANDS, "mic_spectrum": [0.0] * BANDS, "sending": True}

    def levels(self):
        return self._lv

    def stats(self):
        return {"input_error": None, "output_error": None, "processing_error": None,
                "processing_active": False, "round_trip_ms": None}

    def capture(self, *a, **k):
        return False


class VClock:
    """time module stand-in whose monotonic() and time() follow the video's clock."""

    def __init__(self):
        self.t = 1000.0
        self._epoch = time.time() - self.t

    def monotonic(self):
        return self.t

    def time(self):
        return self._epoch + self.t

    def __getattr__(self, k):
        return getattr(time, k)


# ── cursor ────────────────────────────────────────────────────────────────

def draw_cursor(p: QPainter, x: float, y: float, s: float, pressed: bool, click_ring: float) -> None:
    if click_ring >= 0:
        r = (8 + 26 * click_ring) * s
        p.setPen(QPen(QColor(255, 255, 255, int(200 * (1 - click_ring))), 2 * s))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(x, y), r, r)
    pts = [(0, 0), (0, 17), (4, 13), (7, 20), (9.5, 19), (6.5, 12.5), (12, 12.5)]
    k = s * (1.25 if not pressed else 1.1)
    path = QPainterPath()
    for i, (a, b) in enumerate(pts):
        (path.moveTo if i == 0 else path.lineTo)(x + a * k, y + b * k)
    path.closeSubpath()
    p.setPen(QPen(QColor(0, 0, 0, 230), 1.3 * s))
    p.setBrush(QColor(255, 255, 255))
    p.drawPath(path)


def ease(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * (3 - 2 * u)


# ── the script ────────────────────────────────────────────────────────────

# What the screen shows for each request (staged; example people, no real addresses)
MAIL = dict(to="Maya · maya@example.com", subject="Launch notes",
            body="Hi Maya,\n\nHere are the launch notes for this week. We ship on Friday.\n\nThanks!")
CHAT = dict(to="Sam", message="Running five minutes late, see you soon!")
SONG = "lo-fi beats to focus to"


def build(args, work: Path):
    U, V = args.user_voice, args.raya_voice
    lines = {
        "wake": ("Okay Raya.", U),
        "ask1": ("Email Maya the launch notes, and tell her we ship on Friday.", U),
        "draft": ("Here's the draft. Shall I send it?", V),
        "yes1": ("Send it.", U),
        "sent1": ("Sent.", V),
        "ask2": ("Message Sam on WhatsApp: running five minutes late.", U),
        "sent2": ("Sent to Sam.", V),
        "ask3": ("Play some lo-fi on YouTube.", U),
        "play": ("Playing lo-fi beats on YouTube.", V),
        "thanks": ("Thanks Raya. Good night.", U),
        "night": ("Good night!", V),
    }
    clips = {k: say(t, v, work) for k, (t, v) in lines.items()}
    dur = {k: len(c) / RATE for k, c in clips.items()}
    T = {}
    T["wake"] = 2.2
    T["woke"] = T["wake"] + dur["wake"] + 0.15
    T["pat"] = T["woke"] + 1.7
    T["ask1"] = T["woke"] + 3.0
    T["think1"] = T["ask1"] + dur["ask1"] + 0.2
    T["act1"] = T["think1"] + 0.5
    T["card1"] = T["act1"] + 0.9           # the draft is ready: the approval card shows it
    T["draft"] = T["card1"] + 0.3
    T["yes1"] = T["draft"] + dur["draft"] + 0.35
    T["send1"] = T["yes1"] + dur["yes1"] + 0.15
    T["sent1"] = T["send1"] + 0.35
    T["ask2"] = T["sent1"] + dur["sent1"] + 1.5
    T["think2"] = T["ask2"] + dur["ask2"] + 0.2
    T["act2"] = T["think2"] + 0.4
    T["card2"] = T["act2"] + 0.7
    T["click2"] = T["card2"] + 1.5           # the cursor presses Send on the card
    T["sent2"] = T["click2"] + 0.4
    T["ask3"] = T["sent2"] + dur["sent2"] + 1.5
    T["think3"] = T["ask3"] + dur["ask3"] + 0.2
    T["act3"] = T["think3"] + 0.3
    T["play"] = T["act3"] + 0.8
    T["played"] = T["play"] + dur["play"] + 0.1
    T["thanks"] = T["played"] + 1.6
    T["night"] = T["thanks"] + dur["thanks"] + 0.4
    T["slept"] = T["night"] + dur["night"] + 0.3
    T["end"] = T["slept"] + 2.4
    total = int(T["end"] * RATE) + RATE
    user, raya = np.zeros(total, np.float32), np.zeros(total, np.float32)
    for k, (_, v) in lines.items():
        track = user if v == U else raya
        i = int(T[k] * RATE)
        track[i:i + len(clips[k])] += clips[k] * (0.9 if track is user else 1.0)
    return lines, T, dur, user, raya


class Session:
    """The hidden window, its fake audio and the scripted timeline, stepped one frame at a time."""

    def __init__(self, args, work: Path):
        self.args = args
        self.lines, self.T, self.dur, self.user, self.raya = build(args, work)
        W, H = (int(v) for v in args.size.split("x"))
        self.W, self.H = W, H
        import memory.config_manager as cm
        import ui as U
        import ui_conversation
        import ui_face
        import ui_stage
        from actions.approval import Card, Field, PendingCard
        self._card_types = (Card, Field, PendingCard)
        cfg = work / "api_keys.json"
        cfg.write_text(json.dumps({"gemini_api_key": "TEST-KEY-not-real-0000000", "os_system": "mac",
                                   "assistant_name": "Raya"}))
        for p in (mock.patch.object(cm, "CONFIG_FILE", cfg), mock.patch.object(cm, "CONFIG_DIR", work),
                  mock.patch.object(U, "API_FILE", cfg), mock.patch.object(U, "CONFIG_DIR", work)):
            p.start()
        self.clock = VClock()
        ui_stage.time = self.clock
        ui_face.time = self.clock
        ui_conversation.time = self.clock
        self.app = QApplication.instance() or QApplication(sys.argv)
        self.app.setStyle("Fusion")
        win = self.win = U.MainWindow("face.png")
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        win.resize(W, H)
        win.show()
        j = self.j = object.__new__(U.RayaUI)
        j._app, j._win = self.app, win
        self.audio = FakeAudio()
        win.audio = self.audio
        win.stage.attach_audio(self.audio)
        self.stage, self.face = win.stage, win.stage.face
        self.stage._tick.stop()
        self.face._tmr.stop()
        for _ in range(30):
            self.app.processEvents()
            time.sleep(0.01)
        self.done: set[str] = set()
        self.ocx = self.ocy = None
        self.mic_spec, self.out_spec = [0.0] * BANDS, [0.0] * BANDS
        self.t0_clock = self.clock.t
        j.set_connection("connected")
        j.set_wake_state("asleep")
        j.set_state("SLEEPING")
        self.t = 0.0
        self.cursor = (0.0, 0.0, False)
        self.req = None
        # where each approval card and its Send button land in the window (measured, then hidden)
        self.card_rect, self.send_at = {}, {}
        panel = win._confirm_panel
        for key in ("mail", "chat"):
            req = PendingCard(self.make_card(key), 90)
            panel.show_card(req)
            panel._card_req = req
            win._position_confirm_panel()
            self.app.processEvents()
            g = panel.geometry()
            o = panel.mapTo(win, panel.rect().topLeft())
            self.card_rect[key] = (o.x(), o.y(), g.width(), g.height())
            b = panel._allow_btn
            bc = b.mapTo(win, b.rect().center())
            self.send_at[key] = (bc.x(), bc.y())
            panel._open = False
            panel._tick.stop()
            panel.hide()
            panel._card_req = None
        self._flush_deletes()

    def _flush_deletes(self) -> None:
        """Run pending deleteLater()s (the app's event loop would; this script steps it by hand)."""
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        self.app.processEvents()

    def make_card(self, key: str):
        Card, Field, _ = self._card_types
        if key == "mail":
            return Card("Send an e-mail from Gmail", [
                Field("from", "From", "your Gmail in Chrome", editable=False),
                Field("to", "To", MAIL["to"], editable=False),
                Field("subject", "Subject", MAIL["subject"]),
                Field("body", "Message", MAIL["body"], multiline=True),
            ], note="Sends from the Gmail window Raya opened in Chrome.", verb="Send", kind="email")
        return Card("Send a WhatsApp message", [
            Field("to", "To", CHAT["to"], editable=False),
            Field("message", "Message", CHAT["message"], multiline=True),
        ], note="Sends from your WhatsApp desktop app.", verb="Send", kind="whatsapp_message")

    def show_card(self, key: str, call_id: str) -> None:
        _, _, PendingCard = self._card_types
        self.req = PendingCard(self.make_card(key), 90)
        self.j.tool_event(call_id, "mac_action", "approval")
        self.win._enqueue_confirm(self.req)
        self._flush_deletes()
        self.win._confirm_panel._tick.stop()          # the countdown would run on wall-clock time

    def answer_card(self, call_id: str) -> None:
        self.win._confirm_panel._finish(True)
        self.j.tool_event(call_id, "mac_action", "done")

    def face_centre(self):
        face = self.face
        base = face._base_radius()
        cx, cy = face.model.center(face.width(), face.height(), base)
        o = face.mapTo(self.win, face.rect().topLeft())
        return cx + o.x(), cy + o.y()

    def cursor_at(self, t: float) -> tuple[float, float, bool]:
        """Cursor keyframes (window px): glide in, pat Raya, rest, press Send on the WhatsApp card, rest."""
        T, cx, cy = self.T, self.ocx, self.ocy
        R = self.face._base_radius()
        sx, sy = self.send_at["chat"]
        x, y, w, h = self.card_rect["mail"]
        rest = (x + w + 60, y + h - 30)                 # beside the cards, never on them
        keys = [(0.0, cx + R * 3.2, cy + R * 2.2), (T["wake"], cx + R * 1.9, cy + R * 1.2),
                (T["woke"] + 0.5, cx + R * 1.4, cy - R * 0.5),
                (T["pat"] - 0.2, cx - R * 0.2, cy - R * 0.55), (T["pat"] + 0.4, cx - R * 0.2, cy - R * 0.55),
                (T["ask1"] + 0.4, *rest), (T["card2"] + 0.3, *rest),
                (T["click2"] - 0.1, sx, sy), (T["click2"] + 0.5, sx, sy),
                (T["ask3"], *rest), (T["end"] + 1, *rest)]
        for (t0, x0, y0), (t1, x1, y1) in zip(keys, keys[1:]):
            if t0 <= t <= t1:
                e = ease((t - t0) / max(1e-6, t1 - t0))
                return x0 + (x1 - x0) * e, y0 + (y1 - y0) * e, T["click2"] <= t < T["click2"] + 0.12
        return keys[-1][1], keys[-1][2], False

    def click_ring(self) -> float:
        T, t = self.T, self.t
        for k, d in (("pat", 0.4), ("click2", 0.45)):
            if 0 <= t - T[k] < d:
                return (t - T[k]) / d
        return -1.0

    def _send_mouse(self, kind, x: float, y: float, pressed: bool):
        o = self.face.mapTo(self.win, self.face.rect().topLeft())
        local = QPointF(x - o.x(), y - o.y())
        btn = Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton
        btns = Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton
        QApplication.sendEvent(self.face, QMouseEvent(kind, local, local, btn, btns, Qt.KeyboardModifier.NoModifier))

    def _once(self, key: str, t: float, fn) -> None:
        if key not in self.done and self.t >= t:
            self.done.add(key)
            fn()

    def _words(self, text: str, start: float, length: float) -> str:
        ws = text.split()
        n = int(len(ws) * max(0.0, min(1.0, (self.t - start) / max(0.1, length))) + 0.999)
        return " ".join(ws[:n])

    def _say(self, key: str, t: float) -> None:
        """Raya's caption while she speaks a line."""
        if self.T[key] <= t < self.T[key] + self.dur[key]:
            self.j.set_speaking_text(self._words(self.lines[key][0], self.T[key], self.dur[key]))

    def step(self, t: float, dt: float) -> None:
        """Advance the app to time t (seconds from the start of the script)."""
        self.t = t
        T, j, lines, once = self.T, self.j, self.lines, self._once
        self.clock.t = self.t0_clock + t
        if self.ocx is None:
            self.ocx, self.ocy = self.face_centre()
        mdb, self.mic_spec = meter(self.user, t, self.mic_spec)
        odb, self.out_spec = meter(self.raya, t, self.out_spec)
        self.audio._lv = {**self.audio._lv, "mic_db": mdb, "speech": mdb > -42, "mic_spectrum": self.mic_spec,
                          "out_db": odb, "spectrum": self.out_spec}
        once("woke", T["woke"], lambda: (j.set_wake_state("awake"), j.set_state("LISTENING")))
        once("pat_dn", T["pat"], lambda: self._send_mouse(QEvent.Type.MouseButtonPress, *self.cursor_at(t)[:2], True))
        once("pat_up", T["pat"] + 0.08, lambda: self._send_mouse(QEvent.Type.MouseButtonRelease, *self.cursor_at(t)[:2], False))
        # each request: heard word by word → thinking → the action runs → Raya answers
        for n, ask, think in ((1, "ask1", "think1"), (2, "ask2", "think2"), (3, "ask3", "think3")):
            if T[ask] <= t < T[think]:
                j.set_hearing_text(self._words(lines[ask][0], T[ask], self.dur[ask]))
            once(think, T[think], lambda a=ask: (j.add_message("user", lines[a][0]), j.set_state("THINKING")))
        # 1 · e-mail: drafted in Gmail, shown on her approval card, sent when told to
        once("act1", T["act1"], lambda: j.tool_event("m1", "mac_action", "started", "Gmail · draft to Maya"))
        once("card1", T["card1"], lambda: self.show_card("mail", "m1"))
        once("draft", T["draft"], lambda: j.set_state("SPEAKING"))
        self._say("draft", t)
        once("draft_end", T["draft"] + self.dur["draft"], lambda: (j.add_message("assistant", lines["draft"][0]),
                                                                    j.set_state("LISTENING")))
        if T["yes1"] <= t < T["send1"]:
            j.set_hearing_text(lines["yes1"][0])
        once("send1", T["send1"], lambda: (j.add_message("user", lines["yes1"][0]), self.answer_card("m1")))
        once("sent1", T["sent1"], lambda: j.set_state("SPEAKING"))
        self._say("sent1", t)
        once("sent1_end", T["sent1"] + self.dur["sent1"] + 0.1,
             lambda: (j.add_message("assistant", "Sent to Maya from Gmail."), j.set_state("LISTENING")))
        # 2 · WhatsApp: the card comes up, the cursor presses Send
        once("act2", T["act2"], lambda: j.tool_event("m2", "mac_action", "started", "WhatsApp · Sam"))
        once("card2", T["card2"], lambda: self.show_card("chat", "m2"))
        once("click2", T["click2"] + 0.1, lambda: self.answer_card("m2"))
        once("sent2", T["sent2"], lambda: j.set_state("SPEAKING"))
        self._say("sent2", t)
        once("sent2_end", T["sent2"] + self.dur["sent2"] + 0.1,
             lambda: (j.add_message("assistant", lines["sent2"][0]), j.set_state("LISTENING")))
        # 3 · YouTube
        once("act3", T["act3"], lambda: j.tool_event("y1", "youtube_video", "started", SONG))
        once("play0", T["play"] - 0.05, lambda: j.tool_event("y1", "youtube_video", "done"))
        once("play", T["play"], lambda: j.set_state("SPEAKING"))
        self._say("play", t)
        once("played", T["played"], lambda: (j.add_message("assistant", lines["play"][0]), j.set_state("LISTENING")))
        if T["thanks"] <= t < T["night"]:
            j.set_hearing_text(self._words(lines["thanks"][0], T["thanks"], self.dur["thanks"]))
        once("night0", T["night"] - 0.3, lambda: (j.add_message("user", lines["thanks"][0]), j.set_state("THINKING")))
        once("night", T["night"], lambda: j.set_state("SPEAKING"))
        if T["night"] <= t < T["slept"]:
            j.set_speaking_text(self._words(lines["night"][0], T["night"], self.dur["night"]))
        once("slept", T["slept"], lambda: (j.add_message("assistant", lines["night"][0]),
                                           j.set_wake_state("asleep"), j.set_state("SLEEPING")))
        # the cursor hovers over the face
        cx_, cy_, pressed = self.cursor = self.cursor_at(t)
        self._send_mouse(QEvent.Type.MouseMove, cx_, cy_, False)    # her eyes follow it (presses are events above)
        self.app.processEvents()
        self.stage._refresh()
        self.face.advance(dt)
        self.face.update()

    def grab(self, scale: float = 2.0) -> QImage:
        """The window rendered at `scale`× (a hidden window has no Retina screen, so grab() would be 1×)."""
        img = QImage(int(self.W * scale), int(self.H * scale), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(scale)
        img.fill(QColor(0, 0, 0))
        p = QPainter(img)
        self.win.render(p)
        p.end()
        img.setDevicePixelRatio(1.0)
        return img

    def voices(self) -> np.ndarray:
        return np.clip(self.user + self.raya, -1, 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--size", default="1440x810")
    ap.add_argument("--out-size", default="1920x1080")
    ap.add_argument("--raya-voice", default="Samantha")
    ap.add_argument("--user-voice", default="Rishi")
    ap.add_argument("--still", type=float, default=None)
    args = ap.parse_args()
    OW, OH = (int(v) for v in args.out_size.split("x"))
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="raya-rec-"))
    S = Session(args, work)
    print(f"renderer: {S.face.renderer}", flush=True)

    ff = None
    if args.still is None:
        audio_wav = work / "voices.wav"
        with wave.open(str(audio_wav), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
            w.writeframes((S.voices() * 32767).astype(np.int16).tobytes())
        ff = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{OW}x{OH}",
             "-r", str(args.fps), "-i", "-", "-i", str(audio_wav), "-map", "0:v", "-map", "1:a",
             "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
             "-c:a", "aac", "-b:a", "160k", "-shortest", str(out)], stdin=subprocess.PIPE)

    dt = 1.0 / args.fps
    n = int(S.T["end"] * args.fps)
    start = time.monotonic()
    frames = [int(args.still * args.fps)] if args.still is not None else range(n)
    for fi in range(max(frames) + 1):
        S.step(fi * dt, dt)
        if fi not in frames:
            continue
        img = S.grab().scaled(OW, OH, Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_ARGB32)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = OW / S.W
        cx_, cy_, pressed = S.cursor
        draw_cursor(p, cx_ * s, cy_ * s, s, pressed, S.click_ring())
        p.end()
        if ff is None:
            img.save(str(out))
            print(f"saved still at {args.still}s → {out}")
            return 0
        ptr = img.constBits()
        ptr.setsize(img.sizeInBytes())
        ff.stdin.write(bytes(ptr))
        if fi % args.fps == 0:
            print(f"  {fi * dt:5.1f}s / {S.T['end']:.1f}s  ({time.monotonic() - start:.0f}s elapsed)", flush=True)
    ff.stdin.close()
    rc = ff.wait()
    print(f"{'wrote' if rc == 0 else 'ffmpeg failed:'} {out}")
    return rc


if __name__ == "__main__":
    sys.exit(main())

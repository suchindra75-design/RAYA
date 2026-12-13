"""
ui_stage.py — the central "stage": what Raya is doing, as a living 3D orb plus a line of words.

States (all driven by real app state; nothing here is decorative-only):
  ready       connected, mic open, nobody talking        pearl orb breathing, one slow ring
  listening   your speech detected on the mic (VAD)       orb tightens, glows and ripples with your mic level
  processing  Gemini is working / a tool is running       amber swirl, two fast rings
  acting      Raya is operating your screen               emerald orb with a scan line
  speaking    Raya audio is playing                       orb and rings pulse with Raya's voice spectrum
  muted       microphone muted                            graphite, still
  connecting  connecting / reconnecting to Gemini         slow pulse
  asleep      waiting for the wake word                   small dim ember
  error       something needs attention                   red tremor + one action

The orb lives in ui_orb.py (OpenGL with a QPainter fallback). It fills the
stage behind the title, caption and controls; drag spins it, double-click (or
waking Raya) plays the hello gesture, a click wakes Raya when asleep.
"""

from __future__ import annotations

import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QVBoxLayout, QWidget

from ui_orb import SCREEN_TOOLS, make_orb_view
from ui_theme import C, button, label, qcol

STATE_TEXT = {
    "ready":      ("Ready", "Speak or type a message."),
    "listening":  ("Listening", "Go ahead — I'm listening."),
    "processing": ("Thinking", "Working on it…"),
    "acting":     ("On your screen", "Working in your apps…"),
    "speaking":   ("Speaking", ""),
    "muted":      ("Muted", "Microphone muted. Press F4 or the mic button to unmute."),
    "connecting": ("Connecting", "Connecting to Gemini…"),
    "asleep":     ("Asleep", "Say “okay Raya” or “hey buddy”, double-tap Right Option, or click the orb. "
                             "Nothing leaves this Mac until then."),
    "error":      ("Something's wrong", ""),
}

_DEFAULT_ACCENT = "#c2c7ce"     # silver: no custom accent chosen


class MicButton(QAbstractButton):
    """Round microphone button. Checked = muted."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(56, 56)
        self.setToolTip("Mute / unmute microphone (F4)")
        self._hover = False
        self.level = 0.0

    def enterEvent(self, e):
        self._hover = True; self.update()

    def leaveEvent(self, e):
        self._hover = False; self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        muted = self.isChecked()
        r = QRectF(2, 2, self.width() - 4, self.height() - 4)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0, qcol(C.HOVER if self._hover else "#26292E")); g.setColorAt(1, qcol(C.PANEL))
        p.setBrush(g)
        ring = C.RED if muted else (C.PRI if self.level > 0.05 else C.BORDER_B)
        p.setPen(QPen(qcol(ring, 220), 1.4 + (0 if muted else 1.6 * self.level)))
        p.drawEllipse(r)
        cx, cy = self.width() / 2, self.height() / 2
        p.setPen(QPen(qcol(C.RED if muted else C.TEXT), 1.7, cap=Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(cx - 4.5, cy - 11, 9, 14), 4.5, 4.5)
        arc = QRectF(cx - 8, cy - 6, 16, 13)
        p.drawArc(arc, 200 * 16, 140 * 16)
        p.drawLine(QPointF(cx, cy + 7), QPointF(cx, cy + 11))
        if muted:
            p.drawLine(QPointF(cx - 11, cy + 11), QPointF(cx + 11, cy - 11))


class VoiceStage(QWidget):
    """Orb + title + caption + control dock. Public API mirrors app state."""
    mute_toggled = pyqtSignal(bool)
    interrupt_requested = pyqtSignal()
    error_action = pyqtSignal()
    wake_requested = pyqtSignal()

    def __init__(self, assistant_name: str = "Raya", parent=None):
        super().__init__(parent)
        self.setObjectName("VoiceStage")
        self._name = assistant_name
        self._backend_state = "INITIALISING"
        self._muted = False
        self._activity = ""
        self._error: tuple[str, str, str | None, bool] | None = None
        self._speaking_caption = ""
        self._hearing_caption = ""      # live transcript of the user
        self._hearing_at = 0.0
        self._gate_hint = ""            # e.g. "Ignored — not your voice"
        self._gate_hint_at = 0.0
        self._screen_calls: set[str] = set()
        self._wake = "off"
        self._vstate = "connecting"
        self._proc_since = 0.0          # when "processing" was first derived (held back if it's a blip)
        self.audio = None
        self.speech_seen_at = 0.0       # last time VAD heard speech

        # the orb fills the stage; everything else sits on top of it
        self.orb = make_orb_view(self)
        self.orb.level_source = self._levels
        self.orb.wake_requested.connect(self.wake_requested.emit)
        if hasattr(self.orb, "failed"):
            self.orb.failed.connect(self._orb_failed)
        self.orb.lower()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 18)
        lay.setSpacing(8)
        self.title = label("", 26, C.TEXT, QFont.Weight.Light)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self.title)
        lay.addStretch(1)               # the orb shows through here
        self.caption = label("", 13, C.TEXT_MED, wrap=True)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.caption.setMaximumHeight(60)
        self.caption.setMinimumHeight(40)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self.caption)
        row = QHBoxLayout(); row.addStretch()
        self.error_btn = button("Open settings", "secondary", 28)
        self.error_btn.clicked.connect(self.error_action.emit)
        self.error_btn.hide()
        row.addWidget(self.error_btn); row.addStretch()
        lay.addLayout(row)

        dock = QHBoxLayout(); dock.setSpacing(14); dock.addStretch()
        self.interrupt_btn = button("Interrupt   esc", "ghost", 32)
        self.interrupt_btn.setToolTip("Stop Raya speaking (Esc)")
        self.interrupt_btn.clicked.connect(self.interrupt_requested.emit)
        self.mic = MicButton()
        self.mic.toggled.connect(self._on_mic)
        self._spacer = QWidget(); self._spacer.setFixedSize(self.interrupt_btn.sizeHint())
        self._spacer.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._spacer.setStyleSheet("background: transparent;")
        dock.addWidget(self.interrupt_btn); dock.addWidget(self.mic); dock.addWidget(self._spacer)
        dock.addStretch()
        lay.addLayout(dock)
        self.hint = label("F4 mutes  ·  Esc interrupts  ·  drag the orb to spin it  ·  ⌘, settings", 10.5, C.TEXT_DIM)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self.hint)

        self._tick = QTimer(self)                  # re-evaluate ready vs listening
        self._tick.timeout.connect(self._refresh)
        self._tick.start(200)
        self._refresh()

    # ── public API (called on the GUI thread) ─────────────────────────────

    def attach_audio(self, engine) -> None:
        self.audio = engine
        self.orb.audio = engine

    def set_backend_state(self, state: str) -> None:
        """LISTENING | THINKING | PROCESSING | SPEAKING | SLEEPING | INITIALISING"""
        self._backend_state = state
        if state in ("LISTENING", "SPEAKING", "THINKING", "PROCESSING"):
            self.clear_error(only_connection=True)
        if state != "SPEAKING":
            self._speaking_caption = ""
        else:
            self._hearing_caption = ""
        if state == "LISTENING":
            self._activity = ""
        self._refresh()

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        self.mic.blockSignals(True); self.mic.setChecked(muted); self.mic.blockSignals(False)
        self.mic.update()
        self._refresh()

    def set_activity(self, text: str) -> None:
        """What Raya is doing right now (e.g. 'Searching the web for …')."""
        self._activity = text
        self._refresh()

    def set_tool_state(self, call_id: str, tool: str, status: str) -> None:
        """Tool progress: screen tools that are running switch the orb to its 'acting' look."""
        if tool in SCREEN_TOOLS and status == "started":
            self._screen_calls.add(call_id)
        else:
            self._screen_calls.discard(call_id)
        self._refresh()

    def set_speaking_text(self, text: str) -> None:
        self._speaking_caption = text
        self._refresh()

    def set_gate_hint(self, text: str) -> None:
        """Brief, quiet note from the voice filter (shown for ~2.5 s while idle)."""
        self._gate_hint = text
        self._gate_hint_at = time.monotonic()
        self._refresh()
        QTimer.singleShot(2600, self._refresh)

    def set_hearing_text(self, text: str) -> None:
        """Live transcript of what the user is saying (shown until Raya answers)."""
        self._hearing_caption = text
        self._hearing_at = time.monotonic()
        self._refresh()

    def set_error(self, title: str, detail: str = "", action: str | None = "Open settings",
                  connection: bool = False) -> None:
        self._error = (title, detail, action, connection)
        self._refresh()

    def clear_error(self, only_connection: bool = False) -> None:
        if self._error and (not only_connection or self._error[3]):
            self._error = None
            self._refresh()

    def set_name(self, name: str) -> None:
        self._name = name
        self.orb.setAccessibleName(name)
        self._refresh()

    def set_wake_state(self, state: str) -> None:
        """asleep | awake | listen_all — waking up plays the hello gesture."""
        if state in ("awake", "listen_all") and self._wake == "asleep":
            self.greet()
        self._wake = state
        self._refresh()

    def greet(self) -> None:
        """Play the hello gesture: a hop, a little wave and a ripple."""
        self.orb.model.greet()

    @property
    def visual_state(self) -> str:
        return self._vstate

    # ── internals ────────────────────────────────────────────────────────

    def _orb_failed(self, why: str) -> None:
        """OpenGL didn't work on this machine: swap in the QPainter orb."""
        from ui_orb import OrbPainterView
        old = self.orb
        self.orb = OrbPainterView(self)
        self.orb.model = old.model
        self.orb.audio, self.orb.level_source = old.audio, old.level_source
        self.orb.wake_requested.connect(self.wake_requested.emit)
        self.orb.setGeometry(self.rect())
        self.orb.lower()
        self.orb.show()
        old.hide()
        old.deleteLater()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.orb.setGeometry(self.rect())

    def _levels(self) -> tuple[float, list[float] | None]:
        lv = self.audio.levels() if self.audio is not None else None
        if not lv:
            return 0.0, None
        if lv.get("speech"):
            self.speech_seen_at = time.monotonic()
        st = self._vstate
        if st == "speaking":
            db, spec = lv.get("out_db", -120.0), lv.get("spectrum") or None
            return max(0.0, min(1.0, (db + 50.0) / 40.0)), list(spec) if spec else None
        if st in ("listening", "ready"):
            db = lv.get("mic_db", -120.0)
            spec = lv.get("mic_spectrum") or None
            return max(0.0, min(1.0, (db + 58.0) / 40.0)), list(spec) if spec else None
        return 0.0, None

    def _on_mic(self, muted: bool):
        self._muted = muted
        self.mute_toggled.emit(muted)
        self._refresh()

    def _derive(self) -> str:
        if self._error:
            return "error"
        if self._muted:
            return "muted"
        b = self._backend_state
        if b == "SPEAKING":
            return "speaking"
        if self._screen_calls:
            return "acting"
        if b in ("THINKING", "PROCESSING"):
            return "processing"
        if b in ("SLEEPING", "INITIALISING"):
            return "asleep" if (b == "SLEEPING" and self._wake == "asleep") else "connecting"
        heard = time.monotonic() - self.speech_seen_at < 1.2
        return "listening" if heard else "ready"

    PROCESSING_HOLD_S = 0.35           # a "thinking" blip shorter than this never shows (no colour flash)

    def _refresh(self):
        lv = self.audio.levels() if self.audio is not None else None
        if lv and lv.get("speech"):
            self.speech_seen_at = time.monotonic()    # also here, so it works without the orb timer
        st = self._derive()
        if st != "processing":
            self._proc_since = 0.0
        elif self._vstate not in ("processing", "connecting", "asleep"):
            now = time.monotonic()
            if not self._proc_since:
                self._proc_since = now
                QTimer.singleShot(int(self.PROCESSING_HOLD_S * 1000) + 20, self._refresh)
            if now - self._proc_since < self.PROCESSING_HOLD_S:
                st = self._vstate                 # keep the current look until it's clearly thinking
        self._vstate = st
        model = self.orb.model
        model.set_state(st)
        model.accent = C.PRI if C.PRI.lower() != _DEFAULT_ACCENT else None
        title, cap = STATE_TEXT[st]
        if st == "ready":
            title = self._name
        if st == "error":
            title, cap, action, _ = self._error
            self.error_btn.setText(action or "")
            self.error_btn.setVisible(bool(action))
        else:
            self.error_btn.hide()
        if st in ("processing", "acting") and self._activity:
            cap = self._activity
        if st == "speaking" and self._speaking_caption:
            cap = self._speaking_caption
        if (self._gate_hint and st in ("listening", "ready")
                and time.monotonic() - self._gate_hint_at < 2.5):
            cap = self._gate_hint
        if (self._hearing_caption and st in ("listening", "ready", "processing")
                and not (st == "processing" and self._activity)
                and time.monotonic() - self._hearing_at < 6.0):
            cap = f"“{self._hearing_caption}”"
        if self.title.text() != title:
            self.title.setText(title)
            self.orb.setAccessibleDescription(f"{title}. {cap}")
        if self.caption.text() != cap:
            self.caption.setText(cap)
        self.title.setStyleSheet(f"color: {C.RED if st == 'error' else C.TEXT}; background: transparent;")
        busy = st in ("speaking", "processing", "acting")
        self.interrupt_btn.setVisible(busy)
        self._spacer.setVisible(busy)
        lv = self.audio.levels() if self.audio is not None else {}
        self.mic.level = 0.0 if self._muted else max(0.0, min(1.0, (lv.get("mic_db", -120) + 55) / 40))
        self.mic.update()

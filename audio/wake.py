"""
audio/wake.py — Raya sleeps until it hears its name or a wake phrase.

    asleep        the mic is open ONLY for a small on-device speech recognizer
                  (Whisper tiny.en through faster-whisper). Nothing is sent to
                  Gemini or anywhere else and nothing is written to disk. The
                  last few seconds live in a memory ring buffer so the words
                  spoken right after the name aren't lost; older audio is
                  discarded as it ages.
    awake         "okay Raya", "Raya, wake up", "wake up Raya", "hey buddy", or a
                  sentence with "Raya" at the start: Gemini connects, the
                  buffered command is replayed, and Raya stays awake for
                  follow-ups until `awake_s` pass with nothing going on.
    listen_all    "Raya, listen to everything": stays awake until "Raya, stop
                  listening" or "Raya, go to sleep". Only this local detector (or
                  the person typing it) can turn the mode on; Gemini can only
                  turn it off, so text on a screen can never make Raya listen.

A transcript only leaves this module as a WakeEvent naming what was heard; it is
never logged in full or stored.

Only the first few seconds of each stretch of speech are transcribed (the name
has to come first), which keeps CPU low even with a TV talking all evening.

Threads: feed() runs on the audio DSP thread and never blocks. Recognition runs
on one worker thread. Callbacks run on that worker thread.
"""

from __future__ import annotations

import collections
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RATE = 16000
FRAME_MS = 10

BASE_DIR = Path(__file__).resolve().parent.parent
MODEL_NAME = "tiny.en"                       # Systran/faster-whisper-tiny.en on Hugging Face
MODEL_DIR = BASE_DIR / "models" / "whisper-tiny.en"
MODEL_MB = 75

STATES = ("asleep", "awake", "listen_all")
_DEBUG = bool(os.environ.get("RAYA_WAKE_DEBUG"))


def model_present() -> bool:
    return (MODEL_DIR / "model.bin").exists() and (MODEL_DIR / "config.json").exists()


def download_model(progress=None) -> None:
    """Fetch the Whisper tiny.en model (~75 MB, once) into models/. Blocking."""
    from faster_whisper.utils import download_model as _dl
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    _dl(MODEL_NAME, output_dir=str(MODEL_DIR))
    if not model_present():
        raise RuntimeError("The wake-word model download was incomplete.")


# ── matching the transcript ───────────────────────────────────────────────────
#
# The recognizer doesn't know the name, so "Raya" comes out as RAYA, RIAH, RYA,
# NIA, RAIL, HAYRA ("hey Raya"), O K RAYA… The rules below were tuned on test
# clips in six voices (tests/test_wake.py) to catch those without firing on
# look-alikes such as RYAN, MARIA, RAIN, RAILWAY, REAR, EVERYBODY.

_GREET = ("HEY", "HAY", "HE", "HA", "HERE", "OKAY", "OK", "O")
_NOT_NAME = {"RYAN", "RAIN", "RAN", "RAY", "RAW", "REAR", "REAL", "RIOT", "RAILWAY", "RAILS", "AREA",
             "ERA", "ROW", "RAID", "RAISE", "RAYS", "NEAR", "IDEA", "MARIA", "IRA", "ARIA", "HERE", "HEAR"}
_NAME_KEYS = {"RAIA", "RIA", "RAA", "RAIAR", "RAIER", "RAIL", "NIA", "RA", "RAI"}
# "okay Raya" run together: O KAYAH, A CAIAH, A CAYRA → K/C + this key
_OKAY_MERGED = {"AIA", "AIRA", "AIAR", "ADIA", "ARIA", "ADIAR", "ADIA"}
_WAKE_UP = re.compile(r"\b(WAKE|WIG|WAG|WEAK|WEEK|QUICK|WALK)\s?UP")
_STOP = re.compile(r"\b(STOP|STOPPED|STOB|STOCK)\s+LISTEN|\bGO\s?TO\s+SLEEP|\bGOTE\s+TO\s+SLEEP|\bASLEEP\b")
_LISTEN_ALL = re.compile(r"\bLISTEN(ED|S)?\s+(TO|THROUGH)\s+EVERYTHING|\bTO\s+EVERYTHING\b")
_BUDDY_WORDS = {"HAYBODY", "HEYBODY", "HEREBODY", "HEYBUDDY", "HAYBUDDY", "HEBUDDY", "HEBODY"}
_BUDDY = re.compile(r"^(?:(HEY|HAY|HE|A|HERE)\s?)?(BUDDY|BODY)$|^(HEY|HAY|HERE)(BUDDY|BODY)$")


def _key(word: str) -> str:
    k = word.upper().replace("H", "").replace("Y", "I")
    return re.sub(r"(.)\1+", r"\1", k)


def _edit1(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    return any(a == b[:i] + b[i + 1:] for i in range(len(b)))


_STRONG_WORDS = {"RAYA", "RAIA", "RAYAH", "RAIYA", "RAAYA", "RIAH", "RYAH", "RAWYA", "RAYYA"}
# Words that, right after "okay"/"hey", are how a run-together greeting hides the name.
_GREET_MERGED = ("OKAY", "OKI", "OKE", "OKAI", "HEY", "HAY")
_GREETINGS = {"OKAY", "OK", "HEY", "HAY", "HI", "O", "OKI"}
# A weak name form ("Ria", "Raja") only counts when one of these follows it:
# family talk says "Raja, you…", "Riya, come here", not "Riya, open WhatsApp".
_COMMAND = {"OPEN", "SEND", "MESSAGE", "TEXT", "CALL", "PLAY", "PAUSE", "STOP", "WHAT", "WHAT'S", "WHATS",
            "CHECK", "DRAFT", "WRITE", "TYPE", "SEARCH", "EMAIL", "MAIL", "WHATSAPP", "LISTEN", "GO",
            "TELL", "SHOW", "FIND", "REMIND", "SET", "TURN", "CLOSE", "START", "CAN", "COULD", "PLEASE",
            "READ", "SCHEDULE", "WAKE", "HOW", "MAKE", "TAKE", "SAVE", "NOTE", "ADD", "CREATE", "REPLY",
            "LOOK", "SWITCH", "MUTE", "VOLUME", "SKIP", "NEXT", "BOOK", "ORDER", "WHERE", "WHEN", "WHO"}


def name_strength(word: str) -> int:
    """0: not the name. 1: could be the name but is also an everyday word or
    name in Indian languages (Ria/Riya, Ra/raa, Raja, Rania): needs context.
    2: clearly "Raya". 3: a greeting run into the name ("OKIRAYA")."""
    w = re.sub(r"[^A-Z]", "", word.upper())
    if not w or w in _NOT_NAME or len(w) > 9:
        return 0
    for g in _GREET_MERGED:                           # "OKIRAYA", "OKAYRAYA", "HEYRAYA"
        if w.startswith(g) and name_strength(w[len(g):]) >= 2:
            return 3
    if w[:1] in ("K", "C") and _key(w[1:]) in _OKAY_MERGED:
        return 3                                      # "O KAYAH", "A CAIAH": okay + Raya
    if w in _STRONG_WORDS or _key(w) == "RAIA":
        return 2
    if len(w) > 8:
        return 0
    cands = [w]
    for g in _GREET:                                  # "HAYRA", "HEYRA"
        if w.startswith(g) and len(w) - len(g) >= 2:
            cands.append(w[len(g):])
    for c in cands:
        if c in _NOT_NAME or (c.endswith("N") and len(c) > 2) or len(c) > 6:
            continue
        k = _key(c)
        if k in _NAME_KEYS or (k.startswith("R") and _edit1(k, "RAIA")):
            return 1
    return 0


def is_name(word: str) -> bool:
    return name_strength(word) > 0


@dataclass
class Match:
    kind: str            # name | buddy | wake_up | stop | listen_all
    after: str           # words heard after the name (the command, if any)


def match(text: str) -> list[Match]:
    """What a stretch of transcript asks for. The name must come early in the
    utterance (within the first three words), so a name in the middle of someone
    else's sentence doesn't wake Raya."""
    t = re.sub(r"\bO K\b", "OKAY", re.sub(r"\s+", " ", text.upper())).strip()
    words = t.split(" ") if t else []
    out: list[Match] = []
    wake_up = bool(_WAKE_UP.search(t))
    for i, w in enumerate(words[:3]):
        strength = name_strength(w)
        if not strength:
            continue
        before = words[:i]
        rest_words = words[i + 1:]
        rest = " ".join(rest_words)
        greeted = bool(before) and before[-1] in _GREETINGS
        only_filler = all(b in _GREETINGS or b in ("SO", "AND", "UM", "UH", "HMM") for b in before)
        commanded = bool(rest_words) and rest_words[0] in _COMMAND     # "Ria, open…" (not "ra, I'll call")
        key = _key(re.sub(r"[^A-Z]", "", w))
        ok = (strength == 3 or wake_up
              or (strength == 2 and only_filler)
              or (strength == 1 and greeted and key != "RA")      # "okay ra" is everyday Telugu-English
              or commanded)
        if not ok:
            continue
        out.append(Match("name", rest))
        if _STOP.search(rest):
            out.append(Match("stop", rest))
        elif _LISTEN_ALL.search(rest):
            out.append(Match("listen_all", rest))
        elif _WAKE_UP.search(rest) or _WAKE_UP.search(" ".join(before)):
            out.append(Match("wake_up", rest))
        return out
    # "okay Ryan": Whisper's favourite spelling of "okay Raya" (but not "hey Ryan")
    if len(words) >= 2 and words[0] in ("OKAY", "OK") and words[1] == "RYAN":
        return [Match("name", " ".join(words[2:]))]
    # "wake up Raya": after WAKE UP the name may also come out as ROYAL / …RIA
    if _WAKE_UP.match(t) and any(is_name(w) or w in ("ROYAL", "RAYAL") or (w.endswith("RIA") and len(w) <= 6)
                                 for w in words[1:4]):
        return [Match("name", ""), Match("wake_up", "")]
    # "Wake up Raya" with the name lost: a bare "wake up" said on its own (as
    # heard from the user's own voice). Gemini stays silent if it wasn't meant.
    if _WAKE_UP.fullmatch(t):
        return [Match("name", ""), Match("wake_up", "")]
    # "hey buddy" run together (HAYBODY, HEYBODY, HEREBODY) is specific enough to
    # count anywhere in a short utterance; "BUDDY"/"BODY" alone only on its own.
    if len(words) <= 8 and any(w in _BUDDY_WORDS for w in words):
        return [Match("buddy", "")]
    if len(words) <= 2 and _BUDDY.search(t):
        return [Match("buddy", "")]
    return out


def command_words(after: str) -> str:
    """The command part after the name, without wake-up filler."""
    s = _WAKE_UP.sub("", after.upper())
    return re.sub(r"\s+", " ", s).strip()


@dataclass
class WakeEvent:
    kind: str           # wake | name | listen_all | stop | typed
    phrase: str         # what kind of phrase, e.g. "Raya" (never the full transcript)
    at: float           # monotonic time of detection
    command: bool = False   # did words follow the name (a command, so no briefing)?


class WakeController:
    """On-device wake detection plus the asleep / awake / listen_all state."""

    PREROLL_S = 6.0          # audio kept from before the name was recognised
    MAX_BUFFER_S = 15.0      # cap while Gemini is still connecting
    WINDOW_S = 3.0           # transcribe at most this much of each utterance (the name comes first)
    END_SILENCE_S = 0.5      # an utterance ends after this much non-speech
    MIN_SPEECH_S = 0.45      # shorter bursts (a cough, a word from the TV) aren't transcribed

    def __init__(self, on_event, awake_s: float = 30.0, model=None):
        self.on_event = on_event
        self.awake_s = awake_s
        self.state = "asleep"
        self.session_ready = False
        self._lock = threading.Lock()
        self._ring: collections.deque = collections.deque(maxlen=int(self.PREROLL_S * 1000 / FRAME_MS))
        self._held: list | None = None           # frames since waking, until Gemini is ready
        self._q: queue.Queue = queue.Queue(maxsize=1500)
        self._stop = threading.Event()
        self._fired: set[str] = set()            # kinds already acted on in this utterance
        self._continued = False                  # the utterance went on past the window
        if model is None:
            from faster_whisper import WhisperModel
            # One thread: each call is a fixed 30 s window, so threads only make it burstier.
            model = WhisperModel(str(MODEL_DIR), device="cpu", compute_type="int8", cpu_threads=1)
        self._model = model
        self._worker = threading.Thread(target=self._run, name="wake-asr", daemon=True)
        self._worker.start()

    # ── audio thread ─────────────────────────────────────────────────────────
    def feed(self, frame: np.ndarray, speech: bool, listen: bool = True) -> None:
        """Every processed 10 ms mic frame (int16). `listen=False` while Raya's
        own voice is playing (or the mic is muted), so it can't wake itself."""
        with self._lock:
            if self._held is not None:
                self._held.append((frame, speech))
                cap = int(self.MAX_BUFFER_S * 1000 / FRAME_MS)
                if len(self._held) > cap:
                    del self._held[: len(self._held) - cap]
            else:
                self._ring.append((frame, speech))
        try:
            self._q.put_nowait((frame, speech) if listen else (None, False))
        except queue.Full:
            pass

    @property
    def open(self) -> bool:
        """May mic audio go to Gemini now?"""
        return self.state != "asleep" and self.session_ready

    def take_held(self) -> list:
        """Frames buffered since waking (with a little before), once, when Gemini is ready."""
        with self._lock:
            held, self._held = self._held, None
        return held or []

    def drop_held(self) -> None:
        with self._lock:
            self._held = None

    # ── state changes (any thread) ───────────────────────────────────────────
    def _go_awake(self, state: str = "awake") -> bool:
        with self._lock:
            was = self.state
            if was == "asleep":
                self._held = list(self._ring)
                self._ring.clear()
            if state == "listen_all" or was == "asleep":
                self.state = state
            return was == "asleep"

    def wake(self, kind: str = "typed", phrase: str = "", command: bool = True) -> None:
        self._go_awake()
        self.on_event(WakeEvent(kind, phrase, time.monotonic(), command))

    def listen_all(self) -> None:
        self._go_awake("listen_all")

    def end_listen_all(self) -> None:
        with self._lock:
            if self.state == "listen_all":
                self.state = "awake"

    def sleep(self) -> None:
        with self._lock:
            self.state = "asleep"
            self.session_ready = False
            self._held = None
            self._ring.clear()

    def close(self) -> None:
        self._stop.set()

    # ── worker ───────────────────────────────────────────────────────────────
    def _run(self) -> None:
        pre: collections.deque = collections.deque(maxlen=30)     # 300 ms before speech starts
        buf: list[np.ndarray] = []
        in_utt, windowed, silence = False, False, 0
        window = int(self.WINDOW_S * 1000 / FRAME_MS)
        end = int(self.END_SILENCE_S * 1000 / FRAME_MS)
        min_speech = int(self.MIN_SPEECH_S * 1000 / FRAME_MS)
        voiced = 0
        while not self._stop.is_set():
            try:
                frame, speech = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if frame is None:                      # not listening (Raya talking / muted)
                in_utt, windowed, buf = False, False, []
                pre.clear()
                continue
            if not in_utt:
                pre.append(frame)
                if speech:
                    in_utt, windowed, silence, voiced = True, False, 0, 1
                    buf = list(pre)
                continue
            silence = 0 if speech else silence + 1
            voiced += 1 if speech else 0
            if not windowed:
                buf.append(frame)
                if len(buf) >= window:
                    windowed = True
                    self._transcribe(buf, continued=True)
                    buf = []
            if silence >= end:
                if not windowed and buf and voiced >= min_speech:
                    self._transcribe(buf, continued=False)
                in_utt, windowed, buf = False, False, []
                pre.clear()

    def _transcribe(self, frames: list[np.ndarray], continued: bool) -> None:
        x = np.concatenate(frames).astype(np.float32) / 32768.0
        try:
            segs, _ = self._model.transcribe(x, language="en", beam_size=1, without_timestamps=True,
                                             condition_on_previous_text=False, vad_filter=False)
            text = " ".join(s.text for s in segs)
        except Exception as e:
            print(f"[Wake] recognizer failed: {e}")
            return
        self.process_text(text, continued)

    def process_text(self, text: str, continued: bool = False) -> None:
        """Act on one utterance's transcript (also used by tests)."""
        norm = re.sub(r"\s+", " ", re.sub(r"[^A-Z' ]", " ", text.upper())).strip()
        if _DEBUG and norm:
            # Opt-in (RAYA_WAKE_DEBUG=1), local stdout only: for tuning to a voice.
            print(f"[WakeDbg] heard {norm!r} → {[m.kind for m in match(norm)]} while {self.state}")
        self._fired.clear()
        self._continued = continued
        self._heard = norm
        if norm:
            self._check(norm, final=True)

    def _check(self, text: str, final: bool) -> None:
        """Act on a partial or final transcript of the current utterance."""
        found = match(text)
        if self.state == "asleep" and any(m.kind == "stop" for m in found):
            return                     # "Raya, go to sleep" while asleep: nothing to do
        for m in found:
            now = time.monotonic()
            if m.kind in self._fired:
                continue
            if m.kind in ("name", "buddy"):
                if self.state != "asleep":
                    self._fired.add(m.kind)
                    continue
                # Wake on the end of the utterance, or as soon as a couple of
                # command words follow; audio keeps buffering meanwhile.
                cmd = command_words(m.after) or ("…" if self._continued else "")
                if not final and len(cmd.split()) < 2:
                    continue
                self._fired.add(m.kind)
                phrase = "hey buddy" if m.kind == "buddy" else "Raya"
                # The one short utterance that woke Raya (local log only), so wrong wakes can be tuned out.
                print(f"[Wake] woke on “{phrase}”{' with a command' if cmd else ''} "
                      f"(heard {getattr(self, '_heard', text)[:60]!r})")
                self.wake("wake" if (m.kind == "buddy" or not cmd) else "name", phrase, command=bool(cmd))
            elif m.kind == "wake_up":
                self._fired.add(m.kind)
            elif m.kind == "listen_all":
                self._fired.add(m.kind)
                print("[Wake] heard “listen to everything”")
                self.listen_all()
                self.on_event(WakeEvent("listen_all", "listen to everything", now))
            elif m.kind == "stop":
                self._fired.add(m.kind)
                if self.state != "asleep":
                    print("[Wake] heard “stop listening / go to sleep”")
                    self.on_event(WakeEvent("stop", "stop listening", now))

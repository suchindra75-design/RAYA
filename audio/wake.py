"""
audio/wake.py — Raya sleeps until it hears its name or a wake phrase.

    asleep        the mic is open ONLY for a small on-device speech recognizer
                  (sherpa-onnx streaming zipformer, English). Nothing is sent to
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

Threads: feed() runs on the audio DSP thread and never blocks. Recognition runs
on one worker thread. Callbacks run on that worker thread.
"""

from __future__ import annotations

import collections
import hashlib
import os
import queue
import re
import tarfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RATE = 16000
FRAME_MS = 10

BASE_DIR = Path(__file__).resolve().parent.parent
MODEL_DIR = BASE_DIR / "models" / "asr-streaming-zipformer-en-20M"
ARCHIVE = "sherpa-onnx-streaming-zipformer-en-20M-2023-02-17"
MODEL_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/" + ARCHIVE + ".tar.bz2"
MODEL_SHA256 = "9c559283e8498d3fe95913c79ca1cb454bb26281ac2b102b41306c7d752765d9"
MODEL_MB = 128          # download size; ~45 MB is kept
_FILES = {
    "encoder": "encoder-epoch-99-avg-1.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1.int8.onnx",
    "joiner": "joiner-epoch-99-avg-1.int8.onnx",
    "tokens": "tokens.txt",
}

STATES = ("asleep", "awake", "listen_all")
_DEBUG = bool(os.environ.get("RAYA_WAKE_DEBUG"))


def model_present() -> bool:
    return all((MODEL_DIR / f).exists() for f in _FILES.values())


def download_model(progress=None) -> None:
    """Fetch the recognizer (~128 MB archive), check its SHA-256 and keep only
    the four files it needs (~45 MB). Blocking."""
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MODEL_DIR / "download.part"
    h = hashlib.sha256()
    with urllib.request.urlopen(MODEL_URL, timeout=60) as r, open(tmp, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk); h.update(chunk); got += len(chunk)
            if progress and total:
                progress(got / total)
    if h.hexdigest() != MODEL_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("The wake-word model failed its checksum and was discarded.")
    install_from_archive(tmp)
    tmp.unlink(missing_ok=True)


def install_from_archive(path: Path) -> None:
    wanted = {f"{ARCHIVE}/{name}": name for name in _FILES.values()}
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "r:bz2") as tar:
        for m in tar.getmembers():
            if m.name in wanted and m.isfile():           # exact names only: no path tricks
                src = tar.extractfile(m)
                if src is None:
                    continue
                out = MODEL_DIR / wanted[m.name]
                part = out.with_name(out.name + ".part")
                with open(part, "wb") as dst:
                    dst.write(src.read())
                os.replace(part, out)
    if not model_present():
        raise RuntimeError("The wake-word model archive was missing files.")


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


def is_name(word: str) -> bool:
    w = re.sub(r"[^A-Z]", "", word.upper())
    if not w or w in _NOT_NAME or len(w) > 8:
        return False
    cands = [w]
    for g in _GREET:                                  # "HAYRA", "HEYRA", "OKAYRAYA"
        if w.startswith(g) and len(w) - len(g) >= 2:
            cands.append(w[len(g):])
    if w[:1] in ("K", "C") and _key(w[1:]) in _OKAY_MERGED:
        return True
    for c in cands:
        if c in _NOT_NAME or (c.endswith("N") and len(c) > 2) or len(c) > 6:
            continue
        k = _key(c)
        if k in _NAME_KEYS or (k.startswith("R") and _edit1(k, "RAIA")):
            return True
    return False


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
    for i, w in enumerate(words[:3]):
        if is_name(w):
            rest = " ".join(words[i + 1:])
            out.append(Match("name", rest))
            if _STOP.search(rest):
                out.append(Match("stop", rest))
            elif _LISTEN_ALL.search(rest):
                out.append(Match("listen_all", rest))
            elif _WAKE_UP.search(rest) or _WAKE_UP.search(" ".join(words[:i])):
                out.append(Match("wake_up", rest))
            return out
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

    PREROLL_S = 3.0          # audio kept from before the name was recognised
    MAX_BUFFER_S = 15.0      # cap while Gemini is still connecting

    def __init__(self, on_event, awake_s: float = 30.0):
        import sherpa_onnx
        self.on_event = on_event
        self.awake_s = awake_s
        self.state = "asleep"
        self.session_ready = False
        self._lock = threading.Lock()
        self._ring: collections.deque = collections.deque(maxlen=int(self.PREROLL_S * 1000 / FRAME_MS))
        self._held: list | None = None           # frames since waking, until Gemini is ready
        self._q: queue.Queue = queue.Queue(maxsize=1000)
        self._stop = threading.Event()
        self._fired: set[str] = set()            # kinds already acted on in this utterance
        self._rec = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(MODEL_DIR / _FILES["tokens"]), encoder=str(MODEL_DIR / _FILES["encoder"]),
            decoder=str(MODEL_DIR / _FILES["decoder"]), joiner=str(MODEL_DIR / _FILES["joiner"]),
            num_threads=1, sample_rate=RATE, feature_dim=80, decoding_method="greedy_search")
        self._stream = self._rec.create_stream()
        self._audio_t = 0.0
        self._last_change = 0.0
        self._full_len = 0
        self._utt_start = 0
        self._recent: collections.deque = collections.deque(maxlen=15)   # ~1.5 s of 100 ms chunks
        self._worker = threading.Thread(target=self._run, name="wake-asr", daemon=True)
        self._worker.start()

    # ── audio thread ─────────────────────────────────────────────────────────
    def feed(self, frame: np.ndarray, speech: bool, listen: bool = True) -> None:
        """Every processed 10 ms mic frame (int16). `listen=False` while Raya's
        own voice is playing, so it can't wake itself."""
        with self._lock:
            if self._held is not None:
                self._held.append((frame, speech))
                cap = int(self.MAX_BUFFER_S * 1000 / FRAME_MS)
                if len(self._held) > cap:
                    del self._held[: len(self._held) - cap]
            else:
                self._ring.append((frame, speech))
        try:
            # Raya's own voice is replaced by silence so the recognizer's timing stays continuous.
            self._q.put_nowait(frame if listen else np.zeros_like(frame))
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
        batch: list[np.ndarray] = []
        while not self._stop.is_set():
            try:
                f = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            batch.append(f)
            if len(batch) < 10:                        # decode every 100 ms
                continue
            x = np.concatenate(batch).astype(np.float32) / 32768.0
            batch = []
            try:
                self.process(x)
            except Exception as e:
                print(f"[Wake] recognizer failed: {e}")
                time.sleep(1)

    # The stream is never reset at pauses: a reset makes the recognizer lose
    # the first ~0.6 s of the next sentence, which is exactly where the name
    # is. Sentences are split by pauses in the transcript instead.
    PAUSE_S = 0.8
    MAX_TEXT = 3000

    def process(self, x: np.ndarray) -> None:
        """Recognise a chunk of float audio and act on it (also used by tests)."""
        self._audio_t += len(x) / RATE
        self._recent.append(x)
        self._stream.accept_waveform(RATE, x)
        while self._rec.is_ready(self._stream):
            self._rec.decode_stream(self._stream)
        full = self._rec.get_result(self._stream)
        if len(full) != self._full_len:
            self._full_len = len(full)
            self._last_change = self._audio_t
        utt = full[self._utt_start:].strip()
        final = bool(utt) and self._audio_t - self._last_change >= self.PAUSE_S
        if utt:
            self._check(utt, final)
        if final and _DEBUG:
            # Opt-in (RAYA_WAKE_DEBUG=1), local stdout only: for tuning to a voice.
            print(f"[WakeDbg] heard {utt!r} → {[m.kind for m in match(utt)]} while {self.state}")
        if final:
            self._utt_start = len(full)
            self._fired.clear()
            if len(full) > self.MAX_TEXT:
                self._restart_stream()

    def _restart_stream(self) -> None:
        """Start a fresh stream (bounded memory), warmed up with recent audio."""
        self._stream = self._rec.create_stream()
        warm = np.concatenate(list(self._recent)) if self._recent else np.zeros(RATE, np.float32)
        self._stream.accept_waveform(RATE, warm)
        while self._rec.is_ready(self._stream):
            self._rec.decode_stream(self._stream)
        self._full_len = self._utt_start = len(self._rec.get_result(self._stream))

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
                cmd = command_words(m.after)
                if not final and len(cmd.split()) < 2:
                    continue
                self._fired.add(m.kind)
                phrase = "hey buddy" if m.kind == "buddy" else "Raya"
                print(f"[Wake] woke on “{phrase}”{' with a command' if cmd else ''}")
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

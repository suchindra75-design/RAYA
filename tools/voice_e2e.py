"""
End-to-end voice test: drive a running Raya with spoken commands and time
every stage from its log.

Start a test instance first (it never uses the real mic or speaker, and runs
beside your normal Raya):

    RAYA_TEST_INPUT_DIR=/tmp/raya-inject RAYA_WAKE_DEBUG=1 QT_QPA_PLATFORM=offscreen \
        python -u main.py > /tmp/raya-e2e.log 2>&1

then:

    python tools/voice_e2e.py /tmp/raya-e2e.log /tmp/raya-inject results.jsonl \
        --voices Rishi,Geeta,Lekha [--rounds 1] [--only time,joke]

Clips are made with macOS `say` (Indian-English voices by default) and cached
in ~/Library/Caches/Raya/voice-e2e. Only harmless commands: it asks the time,
jokes, weather and news, and opens Notes, Calendar and Claude — no messages,
calls or memory writes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import wave
from pathlib import Path

CLIPS = Path.home() / "Library" / "Caches" / "Raya" / "voice-e2e"

# Each scenario: (text, what should happen). The first step wakes Raya.
SCENARIOS = [
    ("time",    [("Okay Raya, what time is it?", "answer")]),
    ("joke",    [("Raya, tell me a short joke.", "answer"), ("Tell me another one.", "answer")]),
    ("weather", [("Okay Raya, what's the weather in Hyderabad?", "tool:weather_report")]),
    ("notes",   [("Raya, open Notes.", "tool:open_app"), ("Now open Calendar.", "tool:open_app")]),
    ("chain",   [("Raya, open Notes and then open Calendar.", "tool:open_app")]),
    ("claude",  [("Raya, open Claude.", "tool:open_app")]),
    ("news",    [("Okay Raya, what's the latest cricket news?", "tool:web_search")]),
    ("bare",    [("Okay Raya.", "answer"), ("What day is it today?", "answer")]),
    ("buddy",   [("Hey buddy, how are you?", "answer")]),
    ("sleep",   [("Raya, what is two plus two?", "answer"), ("Okay, go to sleep.", "sleep")]),
]


def clip(voice: str, text: str) -> tuple[Path, float]:
    CLIPS.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40]
    wav = CLIPS / f"{voice}_{safe}.wav"
    if not wav.exists():
        aiff = wav.with_suffix(".aiff")
        subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)],
                       check=True)
        aiff.unlink()
    with wave.open(str(wav)) as w:
        return wav, w.getnframes() / 16000


class Log:
    """New lines of Raya's log, each stamped with when it appeared."""

    def __init__(self, path: str):
        self.f = open(path, "r", errors="replace")
        self.f.seek(0, 2)
        self.buf = ""

    def lines(self) -> list[tuple[float, str]]:
        chunk = self.f.read()
        if not chunk:
            return []
        self.buf += chunk
        *done, self.buf = self.buf.split("\n")
        t = time.monotonic()
        return [(t, line) for line in done]


def wait_for(log: Log, until: str, quiet_s: float = 2.0, limit_s: float = 40.0) -> list[tuple[float, str]]:
    """Read lines until `until` appears and then nothing new for `quiet_s`."""
    got, last, t0, seen = [], time.monotonic(), time.monotonic(), False
    while time.monotonic() - t0 < limit_s:
        new = log.lines()
        if new:
            got += new
            last = time.monotonic()
            seen = seen or any(re.search(until, line) for _, line in new)
        elif seen and time.monotonic() - last > quiet_s:
            break
        time.sleep(0.05)
    return got


def run_step(log: Log, inject: str, voice: str, text: str, expect: str) -> dict:
    wav, dur = clip(voice, text)
    tmp = Path(inject) / f".{wav.name}.tmp"
    tmp.write_bytes(wav.read_bytes())
    t_drop = time.monotonic()
    os.rename(tmp, Path(inject) / wav.name)
    until = r"💤 Asleep" if expect == "sleep" else r"\[Raya\] Said:|💤 Asleep|No wake followed"
    got = wait_for(log, until, limit_s=dur + 40)
    start = next((t for t, line in got if "[TestInput] playing" in line), t_drop)
    end = start + dur

    def first(pat: str):
        return next((round(t - end, 2) for t, line in got if re.search(pat, line)), None)

    tools = [m.group(1) for _, line in got for m in [re.search(r"🔧 (\w+)", line)] if m]
    rec = {
        "voice": voice, "text": text, "expect": expect, "dur": round(dur, 2),
        "wake": first(r"\[Wake\] woke"), "connected": first(r"Connected|already connected"),
        "tool": first(r"\[Raya\] 📞"), "answer": first(r"\[Lat\] Raya started answering"),
        "heard": next((line.split("Heard:", 1)[1].strip() for _, line in got if "Heard:" in line), ""),
        "said": " | ".join(line.split("Said:", 1)[1].strip() for _, line in got if "Said:" in line),
        "tools": tools, "slept": any("💤 Asleep" in line for _, line in got),
        "errors": [line for _, line in got if "Error" in line or "❌" in line][:3],
    }
    if expect == "answer":
        rec["ok"] = bool(rec["said"])
    elif expect.startswith("tool:"):
        rec["ok"] = expect[5:] in tools
    else:
        rec["ok"] = rec["slept"] or "listening_mode" in tools
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log")
    ap.add_argument("inject_dir")
    ap.add_argument("out")
    ap.add_argument("--voices", default="Rishi")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    only = set(filter(None, a.only.split(",")))
    log = Log(a.log)
    with open(a.out, "a") as out:
        for r in range(a.rounds):
            for voice in a.voices.split(","):
                for name, steps in SCENARIOS:
                    if only and name not in only:
                        continue
                    rec = {}
                    for i, (text, expect) in enumerate(steps):
                        rec = run_step(log, a.inject_dir, voice, text, expect)
                        rec.update(scenario=name, step=i, round=r)
                        out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        out.flush()
                        print(f"{'OK ' if rec['ok'] else 'BAD'} {voice:<6} {name:<8} {i} wake={rec['wake']} "
                              f"conn={rec['connected']} tool={rec['tool']} ans={rec['answer']} | "
                              f"heard={rec['heard'][:40]!r} said={rec['said'][:50]!r}", flush=True)
                        time.sleep(1.0)
                    if not rec.get("slept"):          # each scenario starts from asleep
                        run_step(log, a.inject_dir, voice, "Raya, go to sleep.", "sleep")
                    time.sleep(2.0)


if __name__ == "__main__":
    main()

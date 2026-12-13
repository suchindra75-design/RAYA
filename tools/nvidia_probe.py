"""
tools/nvidia_probe.py — check which free NVIDIA models can do Raya's jobs.

For every model in core.brain.NVIDIA_SLOTS it tries three things through the
brain's own NVIDIA path (same keys, same message translation):
  text   — a plain short answer
  tools  — picks the right function and fills its arguments
  image  — reads a number off a generated picture

Prints pass/fail and seconds per check. Keys are never printed.
Run:  ../../../.venv/bin/python tools/nvidia_probe.py [model-substring ...]
"""

import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google.genai import types  # noqa: E402

from core import brain  # noqa: E402

TOOLS = [{
    "name": "open_app",
    "description": "Open an app on the Mac.",
    "parameters": {"type": "OBJECT", "properties": {"app_name": {"type": "STRING"}},
                   "required": ["app_name"]},
}, {
    "name": "web_search",
    "description": "Search the web.",
    "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}, "required": ["query"]},
}]


def _picture() -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (480, 200), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 110)
    except OSError:
        font = ImageFont.load_default()
    d.text((60, 40), "4729", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _call(model, contents, tools=None):
    t0 = time.monotonic()
    r = brain._nvidia(model, contents, "", tools, 0.1, 40.0, False)
    return r, time.monotonic() - t0


def probe(model: str) -> dict:
    out = {}
    try:
        r, s = _call(model, "Reply with exactly one word: ready")
        out["text"] = ("ok" if "ready" in r.text.lower() else f"odd: {r.text[:40]!r}", s)
    except Exception as e:
        out["text"] = (f"fail: {str(e)[:90]}", 0.0)
    try:
        r, s = _call(model, "Please open Calculator.", TOOLS)
        calls = [p.function_call for p in r.candidates[0].content.parts if getattr(p, "function_call", None)]
        good = calls and calls[0].name == "open_app" and "calc" in str(dict(calls[0].args or {})).lower()
        out["tools"] = ("ok" if good else f"odd: {[(c.name, dict(c.args or {})) for c in calls] or r.text[:40]!r}", s)
    except Exception as e:
        out["tools"] = (f"fail: {str(e)[:90]}", 0.0)
    try:
        img = types.Part(inline_data=types.Blob(mime_type="image/png", data=_picture()))
        contents = [types.Content(role="user", parts=[img, types.Part(text="What number is in this image? Digits only.")])]
        r, s = _call(model, contents)
        out["image"] = ("ok" if "4729" in r.text else f"odd: {r.text[:40]!r}", s)
    except Exception as e:
        out["image"] = (f"fail: {str(e)[:90]}", 0.0)
    return out


def main():
    if not brain.has_key(brain.NVIDIA):
        print("No NVIDIA key in config/api_keys.json (nvidia_key_* or nvidia_api_key).")
        return 1
    wanted = sys.argv[1:]
    for slot, model in brain.NVIDIA_SLOTS.items():
        if wanted and not any(w in model or w in slot for w in wanted):
            continue
        res = probe(model)
        line = "  ".join(f"{k} {v[0]} ({v[1]:.1f}s)" for k, v in res.items())
        print(f"{model:45s} {line}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

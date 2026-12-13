"""
core/brain.py — one place where Raya's background work picks a model.

Raya's voice stays on Gemini Live. Everything behind it (the computer agent now;
web search, approvals and the rest next) asks the brain instead of calling
Gemini directly. For each job the brain has an ordered list of candidate
models across providers, and a health tracker that moves work away from a
model that is out of quota (429), overloaded (503/504) or too slow, and back
once it has rested.

Conversations stay in Gemini's message format (google.genai types.Content), so
callers don't change. For NVIDIA (an OpenAI-compatible API) the brain
translates messages, screenshots and tool calls on the way out and back.

Keys come from config/api_keys.json and are never printed: "gemini_api_key",
and for NVIDIA one slot per model ("nvidia_key_<model>", see NVIDIA_SLOTS) or a
single "nvidia_api_key". An NVIDIA key works for every model, so a model uses
its own slot first and the other keys after it, moving on when a key is out of
quota. A provider without a key is simply skipped.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field

GEMINI = "gemini"
NVIDIA = "nvidia"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

# The free NVIDIA models Raya uses, by the short name of their key slot.
NVIDIA_SLOTS = {
    "nemotron_super_vl": "nvidia/nemotron-3.5-super-vl-120b-a12b",     # screenshots + tools
    "nemotron_lightning": "nvidia/nemotron-3.5-lightning-30b-a3b",     # fast text
    "inkling_2_small": "thinkingmachines/inkling-2-small",             # screenshots + text
    "kimi_k3_1_pro": "moonshotai/kimi-k3.1-pro",                       # agent work, text only
    "glm_5_3_flash": "z-ai/glm-5.3-flash",                             # timed out in tests: key only
}

# Gemini 3 wants a signature on function calls in history; calls written by
# another model get Google's documented placeholder.
_FOREIGN_SIGNATURE = b"skip_thought_signature_validator"


# ── which models may do which job ─────────────────────────────────────────────

@dataclass(frozen=True)
class Candidate:
    provider: str
    model: str
    vision: bool = True
    tools: bool = True

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"


def _cfg() -> dict:
    try:
        from memory.config_manager import load_api_keys
        return load_api_keys() or {}
    except Exception:
        return {}


def candidates(job: str) -> list[Candidate]:
    """Models for a job, best first. "brain" in config/api_keys.json may override
    the NVIDIA model names: {"brain": {"nvidia_vision": ..., "nvidia_fast": ...}}."""
    from memory.config_manager import get_agent_model, get_text_model
    over = _cfg().get("brain") or {}
    nv = NVIDIA_SLOTS
    nv_vision = over.get("nvidia_vision", nv["nemotron_super_vl"])
    nv_fast = over.get("nvidia_fast", nv["nemotron_lightning"])
    # Measured on the free tier (Dec 2026): Super VL answers text, tools and
    # screenshots in about 1-2 s; Lightning is fast but text-only and sometimes
    # stalls; Inkling 2 Small works but takes 30-40 s with tools or images; Kimi
    # is often queue-full (503); GLM-5.3 Flash timed out every time, so it is
    # left out (its key slot still serves the other models).
    if job == "agent":            # screen tasks: screenshots + tool calls
        out = [Candidate(GEMINI, get_agent_model()), Candidate(NVIDIA, nv_vision),
               Candidate(GEMINI, get_text_model()),
               Candidate(GEMINI, "gemini-3.8-flash"), Candidate(GEMINI, "gemini-3.5-flash"),
               Candidate(NVIDIA, nv["inkling_2_small"]), Candidate(NVIDIA, nv["kimi_k3_1_pro"], vision=False)]
    elif job == "fast":           # short text answers: routing, yes/no, tiny summaries
        out = [Candidate(GEMINI, get_text_model(lite=True), vision=False, tools=False),
               Candidate(NVIDIA, nv_vision, vision=False, tools=False),
               Candidate(NVIDIA, nv_fast, vision=False, tools=False),
               Candidate(GEMINI, get_text_model(), vision=False, tools=False)]
    else:
        raise ValueError(f"unknown job {job!r}")
    seen, uniq = set(), []
    for c in out:
        if c.model and c.key not in seen:
            seen.add(c.key)
            uniq.append(c)
    return uniq


# ── health ────────────────────────────────────────────────────────────────────

QUOTA_REST_S = 60.0       # after a 429
BUSY_REST_S = 15.0        # after a 503/504/timeout
BROKEN_REST_S = 600.0     # bad key, unknown model: likely a setup problem


def classify(err: BaseException | str) -> str:
    """quota | busy | broken | bad_request | other"""
    m = str(err)
    if "429" in m or "RESOURCE_EXHAUSTED" in m or "rate limit" in m.lower() or "quota" in m.lower():
        return "quota"
    if any(k in m for k in ("503", "504", "500", "UNAVAILABLE", "DEADLINE", "overloaded", "Overloaded")) \
            or "timed out" in m.lower() or "timeout" in m.lower():
        return "busy"
    if any(k in m for k in ("401", "403", "404", "API key", "API_KEY", "not found", "NOT_FOUND", "no key")):
        return "broken"
    if "400" in m or "INVALID_ARGUMENT" in m:
        return "bad_request"
    return "other"


@dataclass
class _Stat:
    ewma_s: float | None = None
    rest_until: float = 0.0
    last: str = ""
    calls: int = 0
    fails: int = 0


class Health:
    """Per-model latency and rest times, shared by all jobs (thread-safe)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._s: dict[str, _Stat] = {}

    def _get(self, key: str) -> _Stat:
        return self._s.setdefault(key, _Stat())

    def ok(self, key: str, seconds: float) -> None:
        with self._lock:
            s = self._get(key)
            s.calls += 1
            s.ewma_s = seconds if s.ewma_s is None else 0.7 * s.ewma_s + 0.3 * seconds
            s.rest_until, s.last = 0.0, "ok"

    def fail(self, key: str, kind: str, now: float | None = None) -> float:
        rest = {"quota": QUOTA_REST_S, "busy": BUSY_REST_S, "broken": BROKEN_REST_S}.get(kind, 0.0)
        now = time.monotonic() if now is None else now
        with self._lock:
            s = self._get(key)
            s.calls += 1
            s.fails += 1
            s.last = kind
            if rest:
                s.rest_until = max(s.rest_until, now + rest)
        return rest

    def resting(self, key: str, now: float | None = None) -> float:
        """Seconds left before this model may be tried again (0 = ready)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            return max(0.0, self._get(key).rest_until - now)

    def latency(self, key: str) -> float | None:
        with self._lock:
            return self._get(key).ewma_s

    def snapshot(self) -> dict:
        with self._lock:
            return {k: vars(v).copy() for k, v in self._s.items()}


health = Health()

SLOW_S = {"agent": 20.0, "fast": 4.0}     # usually slower than this → try others first


def order(job: str, cands: list[Candidate], has_key, now: float | None = None) -> list[Candidate]:
    """Usable candidates in the order to try: ready before resting, fast before
    slow, then the configured preference. A resting model is still tried last,
    so a job never fails just because everything had a bad minute."""
    now = time.monotonic() if now is None else now
    slow = SLOW_S.get(job, 20.0)
    ranked = []
    for i, c in enumerate(cands):
        if not has_key(c.provider):
            continue
        rest = health.resting(c.key, now)
        lat = health.latency(c.key)
        ranked.append(((rest > 0, rest, lat is not None and lat > slow, i), c))
    return [c for _, c in sorted(ranked, key=lambda t: t[0])]


# ── translation: Gemini messages ⇄ OpenAI chat messages ───────────────────────

def _schema(s):
    """Gemini schema dict (types in capitals) → JSON schema."""
    if not isinstance(s, dict):
        return s
    out = {}
    for k, v in s.items():
        if k == "type" and isinstance(v, str):
            out[k] = v.lower()
        elif k == "properties" and isinstance(v, dict):
            out[k] = {pk: _schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _schema(v)
        else:
            out[k] = v
    return out


def tools_to_openai(decls: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": d["name"], "description": d.get("description", ""),
                                              "parameters": _schema(d.get("parameters") or
                                                                    {"type": "OBJECT", "properties": {}})}}
            for d in decls]


def to_openai(contents: list, system: str = "") -> list[dict]:
    """Gemini Contents → OpenAI chat messages (images as data URLs, tool calls with ids)."""
    msgs: list[dict] = [{"role": "system", "content": system}] if system else []
    pending: dict[str, list[str]] = {}          # tool name → ids not answered yet
    for c in contents:
        parts = list(c.parts or [])
        if c.role == "model":
            text = "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))
            calls = []
            for p in parts:
                fc = getattr(p, "function_call", None)
                if fc is None:
                    continue
                cid = fc.id or f"call_{uuid.uuid4().hex[:12]}"
                pending.setdefault(fc.name, []).append(cid)
                calls.append({"id": cid, "type": "function",
                              "function": {"name": fc.name, "arguments": json.dumps(dict(fc.args or {}))}})
            m = {"role": "assistant", "content": text or None}
            if calls:
                m["tool_calls"] = calls
            msgs.append(m)
            continue
        user: list[dict] = []
        for p in parts:
            fr = getattr(p, "function_response", None)
            if fr is not None:
                ids = pending.get(fr.name) or []
                cid = fr.id or (ids.pop(0) if ids else f"call_{uuid.uuid4().hex[:12]}")
                msgs.append({"role": "tool", "tool_call_id": cid,
                             "content": json.dumps(fr.response, ensure_ascii=False, default=str)})
            elif getattr(p, "inline_data", None) is not None and p.inline_data.data:
                b64 = base64.b64encode(p.inline_data.data).decode()
                user.append({"type": "image_url",
                             "image_url": {"url": f"data:{p.inline_data.mime_type or 'image/png'};base64,{b64}"}})
            elif getattr(p, "text", None):
                user.append({"type": "text", "text": p.text})
        if user:
            if all(u["type"] == "text" for u in user):
                msgs.append({"role": "user", "content": "\n".join(u["text"] for u in user)})
            else:
                msgs.append({"role": "user", "content": user})
    return msgs


def from_openai(message: dict):
    """An OpenAI assistant message → a Gemini Content (role model)."""
    from google.genai import types
    parts = []
    text = (message.get("content") or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()      # reasoning models
    if text:
        parts.append(types.Part(text=text))
    for tc in message.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        parts.append(types.Part(function_call=types.FunctionCall(id=tc.get("id"), name=fn.get("name"),
                                                                 args=args if isinstance(args, dict) else {}),
                                thought_signature=_FOREIGN_SIGNATURE))
    return types.Content(role="model", parts=parts or [types.Part(text="")])


@dataclass
class _Cand:
    content: object


@dataclass
class Reply:
    """Looks like a google-genai response where callers need it."""
    candidates: list = field(default_factory=list)
    model: str = ""

    @property
    def text(self) -> str:
        if not self.candidates:
            return ""
        return "".join(getattr(p, "text", "") or "" for p in self.candidates[0].content.parts or [])


# ── providers ─────────────────────────────────────────────────────────────────

_gemini_clients: dict = {}


def _gemini(model: str, contents, system: str, tools: list[dict] | None, temperature: float,
            timeout_s: float, json_mode: bool):
    from google import genai
    from google.genai import types
    key = _cfg().get("gemini_api_key", "")
    if not key:
        raise RuntimeError("no key for gemini")
    timeout_s = max(10.0, timeout_s)                 # Gemini's minimum deadline
    ck = (key[-6:], int(timeout_s))
    client = _gemini_clients.get(ck)
    if client is None:
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=int(timeout_s * 1000)))
        _gemini_clients[ck] = client          # kept alive: the client closes itself when collected
    cfg = {"temperature": temperature}
    if system:
        cfg["system_instruction"] = system
    if tools:
        cfg["tools"] = [types.Tool(function_declarations=tools)]
        cfg["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
    if json_mode:
        cfg["response_mime_type"] = "application/json"
    return client.models.generate_content(model=model, contents=contents, config=types.GenerateContentConfig(**cfg))


def nvidia_keys(model: str, cfg: dict | None = None) -> list[str]:
    """NVIDIA keys to try for a model: its own slot first, then every other
    filled slot, then "nvidia_api_key"; duplicates dropped."""
    cfg = _cfg() if cfg is None else cfg
    own = [f"nvidia_key_{s}" for s, m in NVIDIA_SLOTS.items() if m == model]
    rest = [k for k in cfg if k.startswith("nvidia_key_") and k not in own]
    out = []
    for name in own + sorted(rest) + ["nvidia_api_key"]:
        v = cfg.get(name)
        if isinstance(v, str) and v.strip() and v.strip() not in out:
            out.append(v.strip())
    return out


_key_rest: dict[str, float] = {}       # key fingerprint → monotonic time it may be used again
_key_lock = threading.Lock()


def _fp(key: str) -> str:
    return key[-8:]


def _nvidia(model: str, contents, system: str, tools: list[dict] | None, temperature: float,
            timeout_s: float, json_mode: bool) -> Reply:
    import requests
    keys = nvidia_keys(model)
    if not keys:
        raise RuntimeError("no key for nvidia")
    now = time.monotonic()
    with _key_lock:
        keys.sort(key=lambda k: _key_rest.get(_fp(k), 0.0) > now)      # rested keys first
    if isinstance(contents, str):
        from google.genai import types
        contents = [types.Content(role="user", parts=[types.Part(text=contents)])]
    body = {"model": model, "messages": to_openai(contents, system), "temperature": temperature,
            "max_tokens": 1024}
    if tools:
        body["tools"] = tools_to_openai(tools)
        body["tool_choice"] = "auto"
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    err = None
    for key in keys:
        r = requests.post(NVIDIA_URL, json=body, timeout=timeout_s,
                          headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
        if r.status_code == 200:
            msg = (r.json().get("choices") or [{}])[0].get("message") or {}
            return Reply(candidates=[_Cand(from_openai(msg))], model=model)
        err = RuntimeError(f"{r.status_code} {r.text[:200]}")
        if r.status_code in (401, 403, 429):          # this key is the problem: try the next one
            with _key_lock:
                _key_rest[_fp(key)] = time.monotonic() + (QUOTA_REST_S if r.status_code == 429 else BROKEN_REST_S)
            continue
        break                                         # the model or request is the problem
    raise err


PROVIDERS = {GEMINI: _gemini, NVIDIA: _nvidia}


def has_key(provider: str) -> bool:
    if provider == NVIDIA:
        return bool(nvidia_keys(""))
    return bool(_cfg().get(f"{provider}_api_key"))


# ── the one entry point ───────────────────────────────────────────────────────

TIMEOUT_S = {"agent": 30.0, "fast": 10.0}      # Gemini refuses deadlines under 10 s


def generate(job: str, contents, *, system: str = "", tools: list[dict] | None = None,
             temperature: float = 0.2, json_mode: bool = False, vision: bool = False, log=print):
    """Run one model call for `job` on the best model available right now.
    Returns a google-genai response (or a Reply that looks like one)."""
    cands = [c for c in candidates(job) if (c.vision or not vision) and (c.tools or not tools)]
    tried, last = [], None
    for c in order(job, cands, has_key):
        t0 = time.monotonic()
        try:
            resp = PROVIDERS[c.provider](c.model, contents, system, tools, temperature,
                                         TIMEOUT_S.get(job, 30.0), json_mode)
        except Exception as e:
            kind = classify(e)
            rest = health.fail(c.key, kind)
            last = e
            tried.append(c.model)
            why = {"quota": "out of quota", "busy": "busy or slow", "broken": "not usable (key or model)",
                   "bad_request": "rejected the request"}.get(kind, "failed")
            log(f"[Brain] {c.model} {why}" + (f" — resting {rest:.0f} s" if rest else "") + f" ({str(e)[:60]})")
            continue                                     # logged above; try the next model
        took = time.monotonic() - t0
        health.ok(c.key, took)
        note = f" after {', '.join(tried)} failed" if tried else ""
        log(f"[Brain] {job} → {c.provider}/{c.model} in {took:.1f}s{note}")
        return resp
    if last is not None:
        raise last
    raise RuntimeError(f"No model is available for {job}: add a Gemini or NVIDIA key.")


def text(job: str, prompt: str, *, json_mode: bool = False, temperature: float = 0.0, log=print) -> str:
    """A short text answer (routing, yes/no, tiny summaries)."""
    r = generate(job, prompt, json_mode=json_mode, temperature=temperature, log=log)
    return (getattr(r, "text", None) or "").strip()

"""
actions/approval.py — approval cards for actions that reach other people or
can't be undone: sending, calling, posting, buying, deleting.

A card shows exactly what will happen, with the fields the person may change
(recipient, message, subject…). It is answered by

  * a click on Allow / Deny in Raya's window,
  * a tap on a paired phone that shows the same card (dashboard/server.py), or
  * the person's own words, spoken or typed while the card is open
    ("yes send it", "no", "change it to 6 pm"), judged by review_reply().

The model that drives Raya never answers a card: no tool argument can approve
anything, and text read from the screen, web pages, mail or the clipboard
never reaches review_reply(). Unanswered cards are denied after the timeout.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field

DEFAULT_TIMEOUT = 90

DECLINED = (
    "The user declined this action on the approval card, or did not answer in time. "
    "It was NOT performed. Tell the user briefly and do not retry unless they ask again."
)


@dataclass
class Field:
    key: str
    label: str
    value: str
    editable: bool = True
    multiline: bool = False


@dataclass
class Card:
    title: str                                  # "Send a WhatsApp message"
    fields: list[Field] = field(default_factory=list)
    note: str = ""                              # one line under the fields
    verb: str = "Allow"                         # text on the approve button: Send, Call…
    kind: str = ""                              # whatsapp_message, email_send, …

    def values(self) -> dict[str, str]:
        return {f.key: f.value for f in self.fields}

    def get(self, key: str, default: str = "") -> str:
        for f in self.fields:
            if f.key == key:
                return f.value
        return default

    def detail_text(self) -> str:
        lines = []
        for f in self.fields:
            v = f.value if len(f.value) <= 800 else f.value[:800] + "…"
            lines.append(f"{f.label}: {v}" if not f.multiline else f"{f.label}:\n{v}")
        if self.note:
            lines.append(self.note)
        return "\n".join(lines)


@dataclass
class Decision:
    approved: bool
    values: dict[str, str]
    by: str = "click"           # click | voice | text | phone | timeout | no_ui


class PendingCard:
    """The card currently on screen. The UI and the voice reviewer both answer it."""

    def __init__(self, card: Card, timeout: int):
        self.card = card
        self.timeout = timeout
        self.event = threading.Event()
        self._lock = threading.Lock()
        self.decision: Decision | None = None
        self.on_change = None           # UI callback: card fields changed (voice edit)

    def answer(self, approved: bool, by: str = "click", values: dict | None = None) -> bool:
        with self._lock:
            if self.event.is_set():
                return False
            if values:
                self._apply(values)
            self.decision = Decision(approved, self.card.values(), by)
            self.event.set()
            return True

    def answer_if(self, unchanged, by: str) -> str:
        """Approve only if `unchanged()` still holds, checked together with the answer so an
        edit can't slip in between. Returns ok | changed | gone."""
        with self._lock:
            if self.event.is_set():
                return "gone"
            if not unchanged():
                return "changed"
            self.decision = Decision(True, self.card.values(), by)
            self.event.set()
            return "ok"

    def _apply(self, values: dict) -> list[str]:
        changed = []
        for f in self.card.fields:
            if f.editable and f.key in values and values[f.key] is not None:
                new = str(values[f.key])
                if new != f.value:
                    f.value = new
                    changed.append(f.key)
        return changed

    def edit(self, values: dict) -> list[str]:
        with self._lock:
            if self.event.is_set():
                return []
            changed = self._apply(values)
        if changed and self.on_change:
            try:
                self.on_change(self.card)
            except Exception:
                pass
        return changed

    @property
    def title(self) -> str:
        return self.card.title

    @property
    def done(self) -> bool:
        return self.event.is_set()

    def wait(self) -> Decision:
        if not self.event.wait(self.timeout + 3):
            self.answer(False, "timeout")
        return self.decision or Decision(False, self.card.values(), "timeout")


_current: PendingCard | None = None
_current_lock = threading.Lock()


def pending() -> PendingCard | None:
    with _current_lock:
        return _current if (_current is not None and not _current.done) else None


def ask(player, card: Card, timeout: int = DEFAULT_TIMEOUT) -> Decision:
    """Show the card and block this worker thread until it is answered.
    Fails closed: no UI, an error or no answer means Deny."""
    global _current
    req = PendingCard(card, timeout)
    show = getattr(player, "review_card", None)
    if show is None:
        legacy = getattr(player, "confirm_action", None)
        if legacy is None:
            print(f"[Approval] No UI available — refusing: {card.title}")
            return Decision(False, card.values(), "no_ui")
        try:
            ok = bool(legacy(card.title, card.detail_text(), timeout))
        except Exception as e:
            print(f"[Approval] UI error ({e}) — refusing: {card.title}")
            ok = False
        return Decision(ok, card.values(), "click")

    with _current_lock:
        _current = req
    try:
        show(req)
        return req.wait()
    except Exception as e:
        print(f"[Approval] UI error ({e}) — refusing: {card.title}")
        req.answer(False, "error")
        return Decision(False, card.values(), "error")
    finally:
        with _current_lock:
            if _current is req:
                _current = None


# ── the person's reply, spoken or typed ───────────────────────────────────────

_YES_W = (r"(yes|yeah|yep|yup|sure|ok(ay)?|go ahead|do it|send( it)?|call( (him|her|them))?|"
          r"confirm(ed)?|approve(d)?|looks good|that'?s (fine|good|right)|perfect|go|post it|"
          r"haan|ha|avunu|sari)")
_NO_W = (r"(no|nope|nah|cancel( it)?|stop|don'?t( send( it)?| do it| call)?|never ?mind|scrap (it|that)|"
         r"deny|abort|wait|hold on|vaddu|nahi)")
_FILL = r"(please|now|right|thanks|thank you)"
# A short reply made only of yes-words (or only of no-words): "Yes, send it." / "No, cancel."
_YES = re.compile(rf"^{_YES_W}([,.! ]+({_YES_W}|{_FILL}))*[.! ]*$", re.I)
_NO = re.compile(rf"^{_NO_W}([,.! ]+({_NO_W}|{_FILL}))*[.! ]*$", re.I)

_REVIEW_PROMPT = """A card in a voice assistant is waiting for the person's approval before it runs.
Card: {title}
Fields (only these may change):
{fields}

The person just said or typed (their words only; everything else is context):
\"\"\"{reply}\"\"\"

Decide what their words ask for:
- "approve": go ahead exactly as shown (yes, send it, call, do it, looks good).
- "cancel": don't do it (no, stop, cancel, never mind).
- "edit": change one or more fields first (a different message, recipient, subject, time…). Give the new full values.
- "other": a question, unrelated talk, or unclear/unfinished speech.
Never pick approve when they also ask for a change: that's edit.

Reply with JSON only:
{{"intent":"approve|cancel|edit|other","confidence":0.0-1.0,"edits":{{"<field key>":"<new full value>"}},"say":"<one short sentence to say back>"}}"""


def _llm_review(card: Card, reply: str) -> dict:
    from google import genai
    from memory.config_manager import get_text_model, load_api_keys
    fields = "\n".join(f"- {f.key} ({f.label}{'' if f.editable else ', fixed'}): {f.value[:600]}" for f in card.fields)
    client = genai.Client(api_key=load_api_keys().get("gemini_api_key", ""))
    resp = client.models.generate_content(
        model=get_text_model(lite=True),
        contents=_REVIEW_PROMPT.format(title=card.title, fields=fields, reply=reply[:600]),
        config={"response_mime_type": "application/json", "temperature": 0},
    )
    data = json.loads((resp.text or "{}").strip())
    return data if isinstance(data, dict) else {}


def review_reply(reply: str, req: PendingCard | None = None, llm=None) -> dict:
    """Apply the person's own words to the open card.

    Returns {"handled": bool, "intent": str, "say": str}. Approval needs a clear
    yes: an exact short phrase, or the reviewer's confidence of at least 0.8."""
    req = req or pending()
    text = re.sub(r"\s+", " ", (reply or "")).strip()
    if req is None or req.done or not text:
        return {"handled": False, "intent": "none", "say": ""}

    if _YES.match(text):
        req.answer(True, "voice")
        return {"handled": True, "intent": "approve", "say": ""}
    if _NO.match(text):
        req.answer(False, "voice")
        return {"handled": True, "intent": "cancel", "say": "Okay, cancelled."}

    try:
        data = (llm or _llm_review)(req.card, text)
    except Exception as e:
        print(f"[Approval] voice review failed: {e}")
        return {"handled": False, "intent": "other", "say": "Sorry, I didn't catch that. Should I go ahead?"}

    intent = str(data.get("intent", "other")).lower()
    conf = float(data.get("confidence", 0) or 0)
    say = str(data.get("say") or "").strip()
    if intent == "approve" and conf >= 0.8:
        req.answer(True, "voice")
        return {"handled": True, "intent": "approve", "say": say}
    if intent == "cancel" and conf >= 0.6:
        req.answer(False, "voice")
        return {"handled": True, "intent": "cancel", "say": say or "Okay, cancelled."}
    if intent == "edit":
        edits = data.get("edits") or {}
        changed = req.edit(edits if isinstance(edits, dict) else {})
        if changed:
            return {"handled": True, "intent": "edit", "say": say or "Updated. Go ahead?"}
        return {"handled": True, "intent": "edit", "say": "What should I change?"}
    return {"handled": False, "intent": "other", "say": say}

"""
WhatsApp desktop (net.whatsapp.WhatsApp) through deep links and Accessibility.

Opening a chat uses `whatsapp://send?phone=<digits>&text=<text>`, which puts the
text in the chat's compose box without sending it. Sending and calling press
the app's own Send / "Start voice call with …" buttons through AX, so nothing
depends on which window has keyboard focus. Every step is checked by reading
the window back; nothing is reported as done unless the window shows it.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import quote

from . import apps, ax
from .contacts import normalize_phone

BUNDLE = "net.whatsapp.WhatsApp"


class WhatsAppError(RuntimeError):
    pass


@dataclass
class Chat:
    app: object
    win: object
    header: str           # the chat title WhatsApp shows (contact name or number)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("‎", "").replace("‏", "")).strip()


def app(launch: bool = True):
    a = ax.find_running(BUNDLE)
    if a is None and launch:
        a = apps.launch("WhatsApp")
        if a is not None:
            time.sleep(1.5)
    if a is None:
        raise WhatsAppError("WhatsApp desktop isn't installed or didn't open.")
    return a


def window(a):
    for w in ax.windows(a):
        if composer(w) is not None:
            return w
    ws = ax.windows(a)
    return ws[0] if ws else None


def composer(win):
    return ax.find(win, roles={"AXTextArea", "AXTextField"}, label_re=r"^Compose message$") if win is not None else None


def composer_text(win) -> str:
    c = composer(win)
    v = ax.attr(c, "AXValue") if c is not None else None
    return _norm(str(v)) if v is not None else ""


def send_button(win):
    return ax.find(win, roles={"AXButton"}, label_re=r"^Send$")


def call_button(win, video: bool = False):
    kind = "video" if video else "voice"
    return ax.find(win, roles={"AXButton"}, label_re=rf"^Start {kind} call with")


def header(win) -> str:
    """The open chat's title: the button at the top of the chat pane."""
    c = composer(win)
    wf = ax.frame(win)
    cf = ax.frame(c) if c is not None else None
    if not wf or not cf:
        return ""
    skip = re.compile(r"^(More|New Chat|Edit|You|Archived|Search|add)$|^Start (voice|video) call", re.I)
    for b in ax.find_all(win, roles={"AXButton"}, limit=400):
        f = ax.frame(b)
        if not f or f[1] > wf[1] + 110 or f[0] < cf[0] - 60:
            continue
        lab = _norm(ax.label(b))
        if lab and not skip.search(lab):
            return lab
    return ""


def _error_text(win) -> str:
    for el in ax.find_all(win, roles={"AXStaticText"}, limit=400):
        t = _norm(ax.value_text(el) or ax.label(el))
        if re.search(r"(phone number .*invalid|isn.t on WhatsApp|not on WhatsApp|couldn.t find)", t, re.I):
            return t
    return ""


def header_matches(head: str, name: str = "", digits: str = "") -> bool:
    h = _norm(head).lower()
    if not h:
        return False
    hd = re.sub(r"\D", "", h)
    if digits and len(hd) >= 7 and hd[-9:] == digits[-9:]:
        return True
    n = _norm(name).lower()
    if n:
        if h == n or h.startswith(n) or n.startswith(h):
            return True
        first = n.split(" ")[0]
        if len(first) >= 3 and h.split(" ")[0] == first:
            return True
    return False


def open_chat(digits: str, text: str | None = None, expect_name: str = "", timeout: float = 12.0) -> Chat:
    """Open the chat with a phone number, optionally pre-filling the compose box.

    The chat is accepted when its title matches the number or the expected
    name, or, for a contact saved under another name, when the title changed
    to a new chat and the compose box holds exactly our text."""
    digits = re.sub(r"\D", "", digits or "")
    if not digits:
        raise WhatsAppError("No phone number for this contact.")
    a = app()
    w0 = window(a)
    before = header(w0) if w0 is not None else ""
    url = f"whatsapp://send?phone={digits}"
    if text:
        url += "&text=" + quote(text, safe="")
    if not apps.open_url(url):
        raise WhatsAppError("Couldn't open the WhatsApp link.")
    want = _norm(text or "")
    fixed: list = []
    time.sleep(0.6)

    def _ready():
        w = window(a)
        if w is None:
            return None
        err = _error_text(w)
        if err:
            return ("error", err, "")
        h = header(w)
        if not h:
            return None
        right_chat = header_matches(h, expect_name, digits)
        if want and composer_text(w) != want:
            # WhatsApp keeps an existing draft and ignores the link's text; once
            # we know it's the right chat, replace the box's contents directly.
            if right_chat and not fixed:
                fixed.append(True)
                c = composer(w)
                if c is not None:
                    ax.set_attr(c, "AXValue", text)
            return None
        if right_chat or h != before:
            return ("ok", w, h)
        return None

    r = ax.wait_for(_ready, timeout=timeout, interval=0.3)
    if r is None:
        w = window(a)
        shown = header(w) if w is not None else ""
        raise WhatsAppError("WhatsApp didn't open that chat" + (f" (it shows '{shown}')" if shown else "") + ".")
    if r[0] == "error":
        raise WhatsAppError(f"WhatsApp says: {r[1]}")
    return Chat(a, r[1], r[2])


def list_matches(name: str, titled: list) -> list:
    """Chat-list rows (title, element) that `name` refers to, best tier only.

    Exact title first; then a title whose words start the heard name ("Lallu" for
    a mis-heard "Lallu you is myself") or the other way round ("Lallu" for a chat
    "Lallu Kumar"). Group chats and Raya-sounding junk are left to the caller's
    card and checks; several equally good rows are returned so the caller asks."""
    want = _norm(name).lower().strip(" .,!?")
    wwords = want.split()
    if not wwords:
        return []
    tiers: list[list] = [[], [], [], []]
    for title, el in titled:
        t = title.lower().strip()
        twords = t.split()
        if t == want:
            tiers[0].append((title, el))
        elif twords and wwords[:len(twords)] == twords:
            tiers[1].append((title, el))
        elif len(wwords) <= len(twords) and twords[:len(wwords)] == wwords:
            tiers[2].append((title, el))
        elif twords and twords[0] == wwords[0] and len(wwords[0]) >= 3:
            tiers[3].append((title, el))          # same first name only
    for tier in tiers:
        if tier:
            return tier
    return []


def open_chat_from_list(name: str, timeout: float = 6.0) -> Chat:
    """Fallback without a phone number: open a chat whose title is exactly `name`
    in the visible chat list. Refuses when several chats match."""
    a = app()
    apps.focus(a)
    w = window(a)
    if w is None:
        raise WhatsAppError("WhatsApp has no open window.")
    titled = []
    for b in ax.find_all(w, roles={"AXButton"}, limit=600):
        lab = _norm(ax.label(b))
        title = re.sub(r",\s*\d+ unread messages?.*$", "", lab).strip()
        if title:
            titled.append((title, b))
    rows = list_matches(name, titled)
    if not rows:
        raise WhatsAppError(f"I couldn't find '{name}' in WhatsApp's chat list.")
    if len(rows) > 1:
        names = ", ".join(t for t, _ in rows[:4])
        raise WhatsAppError(f"Several WhatsApp chats could be '{name}': {names}. Which one?")
    title, row = rows[0]
    ax.perform(row)
    r = ax.wait_for(lambda: (lambda w2: (w2, header(w2)) if w2 is not None and
                             header_matches(header(w2), title) else None)(window(a)), timeout=timeout)
    if not r:
        raise WhatsAppError(f"Couldn't open the chat with {name}.")
    return Chat(a, r[0], r[1])


def set_draft(chat: Chat, text: str) -> bool:
    c = composer(chat.win)
    if c is None:
        return False
    ax.set_attr(c, "AXValue", text)
    return bool(ax.wait_for(lambda: composer_text(chat.win) == _norm(text), timeout=3))


def clear_draft(chat: Chat) -> bool:
    return set_draft(chat, "") or composer_text(chat.win) == ""


def _message_visible(win, text: str) -> bool:
    want = _norm(text)
    snippet = want[:60]
    for el in ax.find_all(win, roles={"AXStaticText", "AXButton", "AXGroup", "AXCell"}, limit=3000,
                          max_nodes=6000):
        t = _norm(ax.value_text(el) or ax.label(el))
        if snippet and snippet in t and ("Your message" in t or t.startswith(snippet) or t == want):
            return True
    return False


def send_current(chat: Chat, text: str, timeout: float = 10.0) -> str:
    """Press Send for the text already in the compose box and confirm it was sent.
    Returns a short status; raises WhatsAppError if it can't be confirmed."""
    w = chat.win
    if composer_text(w) != _norm(text):
        raise WhatsAppError("The compose box no longer holds the approved message; nothing was sent.")
    if header(w) != chat.header:
        raise WhatsAppError("A different chat is open now; nothing was sent.")
    btn = send_button(w)
    if btn is None or not ax.perform(btn):
        raise WhatsAppError("Couldn't press WhatsApp's Send button; nothing was sent.")
    ok = ax.wait_for(lambda: composer_text(w) == "" and _message_visible(w, text), timeout=timeout, interval=0.3)
    if ok:
        return "sent"
    if composer_text(w) == "":
        return "sent_unconfirmed"
    raise WhatsAppError("WhatsApp didn't send it: the message is still in the compose box.")


def in_call(a) -> bool:
    for w in ax.windows(a):
        if ax.find(w, roles={"AXButton"}, label_re=r"^(End call|End|Hang up|Leave call)$|end call", limit=1):
            return True
        if ax.find(w, roles={"AXStaticText"}, value_re=r"^(Calling|Ringing|Connecting)", limit=1):
            return True
    return False


def start_call(chat: Chat, video: bool = False, timeout: float = 10.0) -> str:
    if header(chat.win) != chat.header:
        raise WhatsAppError("A different chat is open now; no call was started.")
    btn = call_button(chat.win, video)
    if btn is None:
        raise WhatsAppError(f"This chat has no {'video' if video else 'voice'} call button "
                            "(groups and your own chat can't be called this way).")
    if not ax.perform(btn):
        raise WhatsAppError("Couldn't press the call button; no call was started.")
    if ax.wait_for(lambda: in_call(chat.app), timeout=timeout, interval=0.4):
        return "calling"
    return "pressed_unconfirmed"


def phone_digits(raw: str) -> str:
    return normalize_phone(raw)

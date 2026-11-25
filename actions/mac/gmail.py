"""
Gmail in Google Chrome: draft or send a mail through the person's own,
signed-in Gmail tab.

Compose opens in a new Chrome window (never replacing a tab the person is
using) at Gmail's documented compose URL with To / Subject / Body filled in.
Raya reads the window back through Accessibility before showing the approval
card, presses Gmail's own Send button only after approval, and reports "sent"
only when Gmail shows that the message was sent.

Note: the compose URL (with the recipient, subject and body) ends up in
Chrome's history like any page you open.
"""

from __future__ import annotations

import re
import subprocess
import time
from urllib.parse import quote

from actions.approval import DECLINED, Card, Field, ask
from . import apps, ax, keys

CHROME = "com.google.Chrome"


class GmailError(RuntimeError):
    pass


def _chrome():
    a = ax.find_running(CHROME)
    if a is None:
        if apps.app_path("Google Chrome") is None:
            raise GmailError("Google Chrome isn't installed.")
        a = apps.launch("Google Chrome", wait_window=False)
        time.sleep(2)
    if a is None:
        raise GmailError("Couldn't open Google Chrome.")
    ax.enable_web_accessibility(a)
    return a


def compose_url(to: str, subject: str, body: str) -> str:
    q = "view=cm&fs=1&tf=1"
    if to:
        q += "&to=" + quote(to, safe="@,")
    if subject:
        q += "&su=" + quote(subject, safe="")
    if body:
        q += "&body=" + quote(body, safe="")
    return "https://mail.google.com/mail/?" + q


def _profile_args() -> list[str]:
    from memory.config_manager import load_api_keys
    prof = str(load_api_keys().get("gmail_chrome_profile") or "").strip()
    return [f"--profile-directory={prof}"] if prof else []


def _open_window(url: str) -> bool:
    try:
        r = subprocess.run(["/usr/bin/open", "-na", "Google Chrome", "--args", "--new-window",
                            *_profile_args(), url], capture_output=True, timeout=15)
        return r.returncode == 0
    except Exception:
        return False


def _web(win):
    return ax.find(win, roles={"AXWebArea"}, max_nodes=400)


def _compose_window(chrome, exclude: set):
    for w in ax.windows(chrome):
        if id(w) in exclude:
            continue
        t = ax.clean(ax.attr(w, "AXTitle"))
        if "Compose Mail" in t or ("Gmail" in t and _send_button(w) is not None):
            return w
    return None


def _send_button(win):
    web = _web(win) or win
    return ax.find(web, roles={"AXButton"}, label_re=r"^Send\b", max_nodes=5000)


def _field(win, label_re: str):
    web = _web(win) or win
    return ax.find(web, roles={"AXTextField", "AXTextArea", "AXComboBox"}, label_re=label_re, max_nodes=5000)


def _texts(win, limit=4000) -> list[str]:
    web = _web(win) or win
    out = []
    for el, _ in ax.walk(web, max_nodes=limit):
        t = ax.label(el) or ax.value_text(el)
        if t:
            out.append(t)
    return out


def account_of(win) -> str:
    m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", ax.clean(ax.attr(win, "AXTitle")))
    return m.group(0) if m else ""


def _signed_out(win) -> bool:
    t = ax.clean(ax.attr(win, "AXTitle")).lower()
    return "sign in" in t or "google accounts" in t


def _body_text(win) -> str:
    el = _field(win, r"^(Message Body|Body)$")
    if el is None:
        web = _web(win) or win
        el = ax.find(web, roles={"AXTextArea"}, max_nodes=5000)
    return ax.value_text(el) if el is not None else ""


def read_compose(win) -> dict:
    subj = _field(win, r"^Subject$")
    texts = " ".join(_texts(win))
    return {"account": account_of(win), "subject": ax.value_text(subj) if subj is not None else "",
            "body": _body_text(win), "all_text": texts}


def open_compose(to: str, subject: str, body: str, timeout: float = 25.0):
    chrome = _chrome()
    before = {id(w) for w in ax.windows(chrome)}
    if not _open_window(compose_url(to, subject, body)):
        raise GmailError("Couldn't open a Chrome window for Gmail.")

    def _ready():
        ax.enable_web_accessibility(chrome)
        for w in ax.windows(chrome):
            if _signed_out(w):
                return ("signed_out", w)
        w = _compose_window(chrome, set())
        if w is None:
            return None
        info = read_compose(w)
        addr = to.split(",")[0].strip().lower()
        if addr and addr not in info["all_text"].lower():
            return None
        if body and body.strip()[:30] and body.strip()[:30] not in info["body"]:
            return None
        return ("ok", w)

    r = ax.wait_for(_ready, timeout=timeout, interval=0.6)
    if r is None:
        raise GmailError("Gmail's compose window didn't finish loading in Chrome.")
    if r[0] == "signed_out":
        raise GmailError("Gmail isn't signed in in Chrome. Sign in to Gmail in Chrome, then ask again.")
    return chrome, r[1]


def _replace_field(chrome, win, el, text: str) -> bool:
    pid = int(chrome.processIdentifier())
    apps.focus(chrome)
    ax.perform(win, "AXRaise")
    if not ax.set_attr(el, "AXFocused", True):
        c = ax.center(el)
        if c is None:
            return False
        keys.click(*c, expect_pid=pid)
    time.sleep(0.2)
    keys.press("cmd+a", pid)
    keys.paste(text, pid)
    time.sleep(0.4)
    return text.strip()[:30] in ax.value_text(el)


def _sent(win) -> bool:
    texts = " ".join(_texts(win, 6000))
    return bool(re.search(r"Message sent", texts))


def email(to: str, subject: str, body: str, send: bool = True, player=None) -> str:
    from actions.mac_actions import resolve_email
    r = resolve_email(to)
    subject, body = (subject or "").strip(), (body or "").strip()
    if not body and not subject:
        return "What should the mail say?"
    try:
        chrome, win = open_compose(r.value, subject, body)
    except GmailError as e:
        return str(e)
    acct = account_of(win)
    if not send:
        saved = ax.wait_for(lambda: any(re.search(r"Draft saved|^Saved$", t) for t in _texts(win)), timeout=8)
        return (f"Drafted in Gmail{(' (' + acct + ')') if acct else ''} to {r.display}: the compose window is "
                f"open in Chrome{' and Gmail saved it to Drafts' if saved else ''}. Nothing was sent.")

    card = Card("Send an e-mail from Gmail", [
        Field("from", "From", acct or "your Gmail in Chrome", editable=False),
        Field("to", "To", r.display, editable=False),
        Field("subject", "Subject", subject),
        Field("body", "Message", body, multiline=True),
    ], note="Sends from the Gmail window Raya opened in Chrome.", verb="Send", kind="email")
    d = ask(player, card)
    if not d.approved:
        return (DECLINED + " The draft is still open in Chrome; Gmail may keep it in Drafts.")
    new_subj, new_body = d.values.get("subject", subject).strip(), d.values.get("body", body).strip()
    if new_subj != subject:
        el = _field(win, r"^Subject$")
        if el is None or not _replace_field(chrome, win, el, new_subj):
            return "I couldn't change the subject in Gmail, so I didn't send it. The draft is open in Chrome."
    if new_body != body:
        el = _field(win, r"^(Message Body|Body)$")
        if el is None or not _replace_field(chrome, win, el, new_body):
            return "I couldn't change the message in Gmail, so I didn't send it. The draft is open in Chrome."
    info = read_compose(win)
    if r.value.split(",")[0].lower() not in info["all_text"].lower():
        return "The recipient in Gmail doesn't match any more, so I didn't send it."
    btn = _send_button(win)
    if btn is None or not ax.perform(btn):
        return "I couldn't press Gmail's Send button. The draft is open in Chrome; nothing was sent."
    if ax.wait_for(lambda: _sent(win), timeout=12, interval=0.5):
        return f"Sent from Gmail{(' (' + acct + ')') if acct else ''} to {r.display}."
    return "I pressed Send in Gmail but couldn't confirm it went. Please check the Gmail window in Chrome."

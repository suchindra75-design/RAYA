"""
actions/mac_actions.py — the "apps" kit: doing things in the person's Mac apps.

Each verb resolves who/what it is about, prepares the action in the real app
(draft in the chat box, compose window filled in…), shows an approval card when
the action reaches someone else, then performs it and reads the app back to
confirm. Results say exactly what happened: sent, drafted, cancelled, or failed.

    whatsapp_message  whatsapp_call  phone_call  facetime_call  imessage
    email (Gmail in Chrome)  calendar_event  note  music  dictate

macOS only. Needs Accessibility, Automation and (for names) Contacts access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from actions.approval import DECLINED, Card, Field, ask
from actions.mac import IS_MAC

ACTIONS = ("whatsapp_message", "whatsapp_call", "phone_call", "facetime_call", "imessage",
           "email", "calendar_event", "note", "music", "dictate")

# Actions that reach other people; these always go through an approval card.
RISKY = {"whatsapp_message", "whatsapp_call", "phone_call", "facetime_call", "imessage", "email"}


# Done by talking to the app directly, so a locked screen doesn't matter.
WORKS_LOCKED = {"calendar_event", "note", "music", "imessage"}


class NeedsInput(Exception):
    """Something only the person can settle (which of two contacts, a missing address)."""


class ContactsUnavailable(NeedsInput):
    """Contacts can't be read; callers with another way to find people (WhatsApp's chat list) use it."""


@dataclass
class Recipient:
    display: str        # "Ravi Kumar (+91 98450 12345)"
    name: str
    value: str          # phone digits or e-mail address


def _people(query: str):
    from actions.mac import contacts
    try:
        return contacts.search(query)
    except PermissionError as e:
        raise ContactsUnavailable(str(e))


def resolve_phone(to: str) -> Recipient:
    from actions.mac import contacts
    to = (to or "").strip()
    if not to:
        raise NeedsInput("Who should I contact?")
    if contacts.looks_like_phone(to):
        d = contacts.normalize_phone(to)
        if not d:
            raise NeedsInput(f"'{to}' doesn't look like a full phone number.")
        return Recipient(f"+{d}", "", d)
    if to.lower() in ("me", "myself", "my own number", "my number"):
        me = contacts.me()
        if me and me.best_phone():
            d = contacts.normalize_phone(me.best_phone())
            return Recipient(f"{me.name} (+{d})", me.name, d)
        raise NeedsInput("Your own card in Contacts has no phone number.")
    people = [p for p in _people(to) if p.phones]
    if not people:
        raise LookupError(to)
    if len(people) > 1 and people[0].score == people[1].score:
        names = ", ".join(p.name for p in people[:4])
        raise NeedsInput(f"I found several contacts for '{to}': {names}. Which one?")
    p = people[0]
    if len({contacts.normalize_phone(n) for _, n in p.phones}) > 1:
        # Several numbers: prefer mobile; the card shows which one will be used.
        pass
    d = contacts.normalize_phone(p.best_phone())
    if not d:
        raise NeedsInput(f"{p.name}'s number in Contacts looks incomplete.")
    return Recipient(f"{p.name} (+{d})", p.name, d)


def resolve_email(to: str) -> Recipient:
    from actions.mac import contacts
    to = (to or "").strip()
    if not to:
        raise NeedsInput("Who should the mail go to?")
    addrs = [a.strip() for a in re.split(r"[,;]", to) if a.strip()]
    if addrs and all(contacts.looks_like_email(a) for a in addrs):
        return Recipient(", ".join(addrs), "", ", ".join(addrs))
    people = [p for p in _people(to) if p.emails]
    if not people:
        raise NeedsInput(f"I couldn't find an e-mail address for '{to}' in Contacts. What's the address?")
    if len(people) > 1 and people[0].score == people[1].score:
        names = ", ".join(p.name for p in people[:4])
        raise NeedsInput(f"I found several contacts for '{to}': {names}. Which one?")
    p = people[0]
    return Recipient(f"{p.name} <{p.best_email()}>", p.name, p.best_email())


# ── WhatsApp ──────────────────────────────────────────────────────────────────

def _not_found(err, why) -> str:
    """Chat-list fallback failed too: say both reasons."""
    if isinstance(why, ContactsUnavailable):
        return f"{err} Also, {str(why)[0].lower()}{str(why)[1:]}"
    return str(err)


def whatsapp_message(to: str, text: str, send: bool = True, player=None) -> str:
    from actions.mac import whatsapp as wa
    text = (text or "").strip()
    if not text:
        return "What should the message say?"
    try:
        r = resolve_phone(to)
        chat = wa.open_chat(r.value, text, expect_name=r.name)
    except (LookupError, ContactsUnavailable) as why:
        try:
            r = Recipient(to, to, "")
            chat = wa.open_chat_from_list(to)
            if not wa.set_draft(chat, text):
                return f"I opened the chat with {chat.header} but couldn't put the message in the box."
        except wa.WhatsAppError as e:
            return _not_found(e, why)
    except (NeedsInput, wa.WhatsAppError) as e:
        return str(e)

    if not send:
        return (f"Drafted in WhatsApp: the message is in the chat box for {chat.header}, not sent. "
                "Say 'send it' if you want me to send it.")

    card = Card("Send a WhatsApp message", [
        Field("to", "To", f"{chat.header}" + (f" · +{r.value}" if r.value and r.value not in chat.header.replace(' ', '') else ""),
              editable=False),
        Field("message", "Message", text, multiline=True),
    ], note="Sends from your WhatsApp desktop app.", verb="Send", kind="whatsapp_message")
    d = ask(player, card)
    if not d.approved:
        wa.clear_draft(chat)
        return DECLINED
    final = d.values.get("message", text).strip()
    if final != text and not wa.set_draft(chat, final):
        return "I couldn't update the message in WhatsApp with your change, so nothing was sent."
    try:
        status = wa.send_current(chat, final)
    except wa.WhatsAppError as e:
        return str(e)
    if status == "sent":
        return f"Sent on WhatsApp to {chat.header}, and it shows in the chat."
    return (f"Pressed Send in WhatsApp for {chat.header} and the box emptied, but I couldn't see the "
            "message in the chat to confirm it. Please glance at WhatsApp.")


def whatsapp_call(to: str, video: bool = False, player=None) -> str:
    from actions.mac import whatsapp as wa
    try:
        r = resolve_phone(to)
        chat = wa.open_chat(r.value, None, expect_name=r.name)
    except (LookupError, ContactsUnavailable) as why:
        try:
            r = Recipient(to, to, "")
            chat = wa.open_chat_from_list(to)
        except wa.WhatsAppError as e:
            return _not_found(e, why)
    except (NeedsInput, wa.WhatsAppError) as e:
        return str(e)
    if wa.call_button(chat.win, video) is None:
        return (f"The WhatsApp chat with {chat.header} has no {'video' if video else 'voice'} call button, "
                "so I can't call from there.")
    kind = "video" if video else "voice"
    card = Card(f"Start a WhatsApp {kind} call", [
        Field("to", "Call", chat.header + (f" · +{r.value}" if r.value else ""), editable=False),
    ], note="Starts the call from your WhatsApp desktop app.", verb="Call", kind="whatsapp_call")
    d = ask(player, card)
    if not d.approved:
        return DECLINED
    try:
        status = wa.start_call(chat, video)
    except wa.WhatsAppError as e:
        return str(e)
    if status == "calling":
        return f"Calling {chat.header} on WhatsApp ({kind})."
    return (f"I pressed WhatsApp's {kind} call button for {chat.header}, but I couldn't see the call window "
            "to confirm it started.")


# ── dispatcher used by main.py and the computer agent ─────────────────────────

def run(action: str, args: dict, player=None) -> str:
    if not IS_MAC:
        return "These app actions only work on macOS."
    action = (action or "").strip().lower()
    if action not in WORKS_LOCKED:
        from actions.mac import screen
        if screen.is_locked():
            return screen.LOCKED
    to = str(args.get("to") or args.get("receiver") or "").strip()
    text = str(args.get("text") or args.get("message") or args.get("body") or "").strip()
    send = _truthy(args.get("send"), True)
    video = _truthy(args.get("video"), False)
    try:
        if action == "whatsapp_message":
            return whatsapp_message(to, text, send, player)
        if action == "whatsapp_call":
            return whatsapp_call(to, video, player)
        if action == "phone_call":
            from actions.mac.calls import phone_call
            return phone_call(to, player)
        if action == "facetime_call":
            from actions.mac.calls import facetime_call
            return facetime_call(to, video, player)
        if action == "imessage":
            from actions.mac.apple_apps import imessage
            return imessage(to, text, send, player)
        if action == "email":
            from actions.mac.gmail import email
            return email(to, str(args.get("subject") or ""), text, send, player)
        if action == "calendar_event":
            from actions.mac.apple_apps import calendar_event
            return calendar_event(args, player)
        if action == "note":
            from actions.mac.apple_apps import note
            return note(str(args.get("subject") or args.get("title") or ""), text, player)
        if action == "music":
            from actions.mac.apple_apps import music
            return music(str(args.get("command") or args.get("query") or text), str(args.get("app") or ""), player)
        if action == "dictate":
            from actions.mac.apple_apps import dictate
            return dictate(text, player)
    except NeedsInput as e:
        return str(e)
    except PermissionError as e:
        return str(e)
    return f"Unknown app action '{action}'. Use one of: {', '.join(ACTIONS)}."


def _truthy(v, default: bool) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "y", "send")

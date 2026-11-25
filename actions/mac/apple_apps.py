"""
Apple apps through AppleScript: Messages, Calendar, Notes, Music / Spotify,
plus dictating text into whatever field the person is working in.

User text only ever reaches AppleScript as argv (apps.run_applescript), never
pasted into the script source. macOS asks once per app for Automation access.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from urllib.parse import quote

from actions.approval import DECLINED, Card, Field, ask
from . import apps, ax, keys


def _automation_hint(err: str, app: str) -> str:
    if "-1743" in err or "not allowed" in err.lower() or "not authorised" in err.lower() \
            or "not authorized" in err.lower():
        return (f"macOS blocked Raya from controlling {app}. Allow it in System Settings → Privacy & "
                f"Security → Automation (turn on {app} under the app that runs Raya), then ask again.")
    return f"{app} reported an error: {err[:160]}"


# ── Messages (iMessage / SMS) ─────────────────────────────────────────────────

_SEND_IMESSAGE = """
on run argv
    set theTarget to item 1 of argv
    set theText to item 2 of argv
    tell application "Messages"
        set svc to missing value
        try
            set svc to 1st account whose service type = iMessage and enabled is true
        end try
        if svc is missing value then error "No iMessage account is signed in."
        send theText to participant theTarget of svc
    end tell
    return "ok"
end run
"""


def imessage(to: str, text: str, send: bool = True, player=None) -> str:
    from actions.mac_actions import resolve_phone, resolve_email, NeedsInput
    from . import contacts
    text = (text or "").strip()
    if not text:
        return "What should the message say?"
    if contacts.looks_like_email(to):
        r = resolve_email(to)
        target, shown = r.value, r.display
    else:
        try:
            r = resolve_phone(to)
        except LookupError:
            raise NeedsInput(f"I couldn't find '{to}' in Contacts. What's their number?")
        target, shown = "+" + r.value, r.display
    if not send:
        ok = apps.open_url(f"sms:{target}&body={quote(text)}", "Messages")
        return (f"Drafted in Messages for {shown}, not sent." if ok
                else "Couldn't open Messages with the draft.")
    card = Card("Send an iMessage", [
        Field("to", "To", shown, editable=False),
        Field("message", "Message", text, multiline=True),
    ], note="Sends from the Messages app on this Mac.", verb="Send", kind="imessage")
    d = ask(player, card)
    if not d.approved:
        return DECLINED
    ok, out = apps.run_applescript(_SEND_IMESSAGE, target, d.values.get("message", text))
    if not ok:
        return "Not sent. " + _automation_hint(out, "Messages")
    return (f"Sent through Messages to {shown}. macOS accepted it; delivery shows in the Messages app.")


# ── Calendar ──────────────────────────────────────────────────────────────────

_NEW_EVENT = """
on run argv
    set {theTitle, y1, m1, d1, h1, n1, y2, m2, d2, h2, n2, theLoc, theNotes, calName} to argv
    set s to current date
    set day of s to 1
    set year of s to (y1 as integer)
    set month of s to (m1 as integer)
    set day of s to (d1 as integer)
    set time of s to ((h1 as integer) * 3600 + (n1 as integer) * 60)
    set e to current date
    set day of e to 1
    set year of e to (y2 as integer)
    set month of e to (m2 as integer)
    set day of e to (d2 as integer)
    set time of e to ((h2 as integer) * 3600 + (n2 as integer) * 60)
    tell application "Calendar"
        if calName is "" then
            set cal to missing value
            repeat with c in calendars
                if writable of c then
                    set cal to c
                    exit repeat
                end if
            end repeat
        else
            set cal to calendar calName
        end if
        if cal is missing value then error "No writable calendar."
        set ev to make new event at end of events of cal with properties {summary:theTitle, start date:s, end date:e, location:theLoc, description:theNotes}
        return (name of cal) & "|" & (uid of ev)
    end tell
end run
"""


def _parse_when(s: str) -> datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    for f in (None, "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.fromisoformat(s) if f is None else datetime.strptime(s, f)
        except ValueError:
            continue
    return None


def calendar_event(args: dict, player=None) -> str:
    title = str(args.get("subject") or args.get("title") or args.get("text") or "").strip()
    start = _parse_when(str(args.get("start") or ""))
    if not title or start is None:
        return "I need a title and a start time (ISO format, e.g. 2026-11-26T15:00) for the event."
    end = _parse_when(str(args.get("end") or "")) or start + timedelta(hours=1)
    if end <= start:
        end = start + timedelta(hours=1)
    a = [title, *(str(v) for v in (start.year, start.month, start.day, start.hour, start.minute)),
         *(str(v) for v in (end.year, end.month, end.day, end.hour, end.minute)),
         str(args.get("location") or ""), str(args.get("notes") or ""), str(args.get("calendar") or "")]
    ok, out = apps.run_applescript(_NEW_EVENT, *a, timeout=40)
    if not ok:
        return "No event was added. " + _automation_hint(out, "Calendar")
    cal = out.split("|", 1)[0]
    return (f"Added “{title}” to your {cal} calendar, {start:%a %d %b %H:%M}–{end:%H:%M}.")


# ── Notes ─────────────────────────────────────────────────────────────────────

_NEW_NOTE = """
on run argv
    set {theTitle, theBody} to argv
    tell application "Notes"
        set n to make new note with properties {name:theTitle, body:theBody}
        return name of n
    end tell
end run
"""


def note(title: str, body: str, player=None) -> str:
    import html
    title = (title or "").strip() or (body.strip().split("\n")[0][:60] if body else "")
    if not title and not body:
        return "What should the note say?"
    html_body = f"<h1>{html.escape(title)}</h1>" + "".join(
        f"<div>{html.escape(line) or '<br>'}</div>" for line in (body or "").split("\n"))
    ok, out = apps.run_applescript(_NEW_NOTE, title, html_body)
    if not ok:
        return "No note was created. " + _automation_hint(out, "Notes")
    return f"Created a note “{out or title}” in Notes."


# ── Music / Spotify ───────────────────────────────────────────────────────────

_CONTROL = {
    "play": "play", "resume": "play", "pause": "pause", "stop": "pause", "toggle": "playpause",
    "next": "next track", "skip": "next track", "previous": "previous track", "back": "previous track",
}

_PLAY_SEARCH = """
on run argv
    set q to item 1 of argv
    tell application "Music"
        set hits to (every track of library playlist 1 whose name contains q or artist contains q or album contains q)
        if (count of hits) is 0 then return "none"
        play item 1 of hits
        return name of item 1 of hits & " — " & artist of item 1 of hits
    end tell
end run
"""


def _player_app(prefer: str) -> str:
    p = (prefer or "").lower()
    if "spotify" in p:
        return "Spotify"
    if "music" in p or "apple" in p:
        return "Music"
    if ax.find_running("com.spotify.client"):
        return "Spotify"
    if ax.find_running("com.apple.Music"):
        return "Music"
    return "Spotify" if apps.app_path("Spotify") else "Music"


def music(command: str, app: str = "", player=None) -> str:
    cmd = (command or "").strip()
    if not cmd:
        return "Play, pause, next, previous, or what should I play?"
    name = _player_app(app)
    verb = _CONTROL.get(cmd.lower().split(" ")[0]) if len(cmd.split()) <= 2 else None
    if verb:
        ok, out = apps.osascript(f'tell application "{name}" to {verb}')
        if not ok:
            return _automation_hint(out, name)
        time.sleep(0.6)
        # `name` is one of two fixed app names, never user text.
        ok, st = apps.osascript(f'tell application "{name}" to (player state as text) & "|" & '
                                f'(name of current track) & " — " & (artist of current track)')
        state, _, track = (st if ok else "").partition("|")
        return f"{name}: {state or 'done'}" + (f", {track}" if track and state == "playing" else "") + "."
    query = cmd[5:].strip() if cmd.lower().startswith("play ") else cmd
    if name == "Music":
        ok, out = apps.run_applescript(_PLAY_SEARCH, query)
        if ok and out != "none":
            return f"Playing {out} in Music."
        if ok:
            return f"Nothing in your Music library matches “{query}”."
        return _automation_hint(out, "Music")
    apps.open_url(f"spotify:search:{quote(query)}")
    return (f"Opened Spotify's search for “{query}”. I can't start a search result directly; "
            "ask me to play the top result and I'll click it.")


# ── dictate: type text where the person is working ────────────────────────────

def dictate(text: str, player=None) -> str:
    text = (text or "").strip()
    if not text:
        return "What should I type?"
    app = ax.app_behind_raya()
    if app is None:
        return "I couldn't tell which app you're typing in."
    from . import apps as _apps
    _apps.focus(app)
    time.sleep(0.25)
    foc = ax.focused_element()
    if foc is None or ax.role(foc) not in ax.TEXT_INPUT | {"AXWebArea"}:
        return (f"There's no text field selected in {ax.app_name(app)}. Click where the text should go "
                "and ask again.")
    if ax.attr(foc, "AXSubrole") == "AXSecureTextField":
        return "That's a password field; I won't type into it."
    pid = int(app.processIdentifier())
    keys.paste(text, pid)
    time.sleep(0.3)
    got = ax.value_text(foc)
    if got and text[:40].strip() in got:
        return f"Typed it into {ax.app_name(app)}."
    return f"Pasted the text into {ax.app_name(app)}; I couldn't read the field back to confirm."

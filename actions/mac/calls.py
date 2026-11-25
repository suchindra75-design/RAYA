"""
Phone calls (through the person's iPhone, "Calls from iPhone") and FaceTime.

macOS shows its own "Call …?" prompt for tel: and FaceTime links. After the
person approves Raya's card, Raya presses that prompt's Call button; if it
can't find the prompt it says so instead of claiming the call started.
"""

from __future__ import annotations

import re
import time

from actions.approval import DECLINED, Card, Field, ask
from . import apps, ax

_PROMPT_OWNERS = ("com.apple.FaceTime", "com.apple.notificationcenterui", "com.apple.UserNotificationCenter",
                  "com.apple.TelephonyUtilities", "com.apple.CallHistoryPluginHelper")


def _prompt_call_button():
    for bundle in _PROMPT_OWNERS:
        app = ax.find_running(bundle)
        if app is None:
            continue
        el = ax.app_element(app)
        for root in [*ax.windows(app), el]:
            b = ax.find(root, roles={"AXButton"}, label_re=r"^(Call|Call Back|FaceTime|FaceTime Audio|Audio|Video)$",
                        max_nodes=800)
            if b is not None:
                return b
    return None


def in_call() -> bool:
    app = ax.find_running("com.apple.FaceTime")
    if app is None:
        return False
    for w in ax.windows(app):
        if ax.find(w, roles={"AXButton"}, label_re=r"^(End|End Call|Leave|Hang Up)$", max_nodes=800):
            return True
        if ax.find(w, roles={"AXStaticText"}, value_re=r"^(Calling|Ringing|Connecting)", max_nodes=800):
            return True
    return False


def _place(url: str, who: str, kind: str) -> str:
    if not apps.open_url(url):
        return f"Couldn't open the {kind} link, so no call was started."
    btn = ax.wait_for(_prompt_call_button, timeout=8, interval=0.3)
    if btn is not None:
        ax.perform(btn)
    if ax.wait_for(in_call, timeout=10, interval=0.4):
        return f"Calling {who} ({kind})."
    if btn is None:
        return (f"I opened the {kind} for {who}, but I couldn't find macOS's Call button to press. "
                "If a prompt is showing, press Call there.")
    return f"I pressed Call for {who}, but I couldn't see the call window to confirm it started."


def phone_call(to: str, player=None) -> str:
    from actions.mac_actions import resolve_phone
    try:
        r = resolve_phone(to)
    except LookupError:
        return f"I couldn't find '{to}' in Contacts. What's their number?"
    card = Card("Call from your iPhone", [
        Field("to", "Call", r.display, editable=False),
    ], note="Uses Calls from iPhone (FaceTime settings). Your carrier's normal rates apply.",
        verb="Call", kind="phone_call")
    d = ask(player, card)
    if not d.approved:
        return DECLINED
    return _place(f"tel://+{r.value}", r.name or f"+{r.value}", "phone call")


def facetime_call(to: str, video: bool = True, player=None) -> str:
    from actions.mac_actions import resolve_phone, resolve_email
    from . import contacts
    if contacts.looks_like_email(to):
        r = resolve_email(to)
        handle = r.value
    else:
        try:
            r = resolve_phone(to)
        except LookupError:
            return f"I couldn't find '{to}' in Contacts. What's their number or Apple ID?"
        handle = "+" + r.value
    kind = "FaceTime video" if video else "FaceTime audio"
    card = Card(f"Start a {kind} call", [Field("to", "Call", r.display, editable=False)],
                verb="Call", kind="facetime_call")
    d = ask(player, card)
    if not d.approved:
        return DECLINED
    scheme = "facetime" if video else "facetime-audio"
    compact = re.sub(r"\s", "", handle)
    return _place(f"{scheme}://{compact}", r.name or handle, kind)

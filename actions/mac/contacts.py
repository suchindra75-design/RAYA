"""
Look people up in the macOS address book (Contacts framework).

Needs the Contacts permission (macOS asks the first time). Nothing here
leaves the Mac.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

_CALLING_CODES = {
    "IN": "91", "US": "1", "CA": "1", "GB": "44", "AU": "61", "NZ": "64", "AE": "971", "SA": "966",
    "QA": "974", "SG": "65", "MY": "60", "LK": "94", "NP": "977", "BD": "880", "PK": "92",
    "DE": "49", "FR": "33", "ES": "34", "IT": "39", "NL": "31", "IE": "353", "TR": "90",
    "JP": "81", "KR": "82", "CN": "86", "HK": "852", "ZA": "27", "NG": "234", "KE": "254",
    "BR": "55", "MX": "52",
}


@dataclass
class Person:
    name: str
    phones: list[tuple[str, str]] = field(default_factory=list)   # (label, number)
    emails: list[tuple[str, str]] = field(default_factory=list)
    nickname: str = ""
    organization: str = ""
    score: int = 0

    def best_phone(self) -> str:
        if not self.phones:
            return ""
        pref = ("mobile", "iphone", "whatsapp", "main", "home")
        for p in pref:
            for lab, num in self.phones:
                if p in lab.lower():
                    return num
        return self.phones[0][1]

    def best_email(self) -> str:
        return self.emails[0][1] if self.emails else ""


def country_calling_code() -> str:
    from memory.config_manager import load_api_keys
    cc = str(load_api_keys().get("phone_country_code") or "").strip().lstrip("+")
    if cc.isdigit():
        return cc
    try:
        import AppKit
        return _CALLING_CODES.get(str(AppKit.NSLocale.currentLocale().countryCode() or ""), "")
    except Exception:
        return ""


def normalize_phone(raw: str, default_cc: str | None = None) -> str:
    """'+91 98450-12345' → '919845012345' (digits with country code, no '+').
    Numbers without a country code get the Mac's (or config's) code. '' if invalid."""
    s = (raw or "").strip()
    if not s:
        return ""
    plus = s.startswith("+") or s.startswith("00")
    digits = re.sub(r"\D", "", s)
    if s.startswith("00"):
        digits = digits[2:]
    if not plus:
        cc = country_calling_code() if default_cc is None else default_cc
        digits = digits.lstrip("0")
        if cc and not (digits.startswith(cc) and len(digits) > 10):
            digits = cc + digits
    return digits if 7 <= len(digits) <= 15 else ""


def looks_like_phone(s: str) -> bool:
    return bool(re.fullmatch(r"\+?[\d\s().-]{7,20}", (s or "").strip()))


def looks_like_email(s: str) -> bool:
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", (s or "").strip()))


# ── Contacts framework ────────────────────────────────────────────────────────

def _store():
    import Contacts
    return Contacts.CNContactStore.alloc().init()


def authorization() -> str:
    """'granted' | 'denied' | 'not_determined' | 'unavailable'."""
    try:
        import Contacts
        st = Contacts.CNContactStore.authorizationStatusForEntityType_(Contacts.CNEntityTypeContacts)
    except Exception:
        return "unavailable"
    return {0: "not_determined", 1: "denied", 2: "denied", 3: "granted", 4: "granted"}.get(int(st), "denied")


def request_access(timeout: float = 60) -> bool:
    import Contacts
    if authorization() == "granted":
        return True
    done = threading.Event()
    result = {"ok": False}

    def _cb(granted, err):
        result["ok"] = bool(granted)
        done.set()

    _store().requestAccessForEntityType_completionHandler_(Contacts.CNEntityTypeContacts, _cb)
    done.wait(timeout)
    return result["ok"]


def _keys():
    import Contacts
    return [Contacts.CNContactGivenNameKey, Contacts.CNContactFamilyNameKey,
            Contacts.CNContactMiddleNameKey, Contacts.CNContactNicknameKey,
            Contacts.CNContactOrganizationNameKey, Contacts.CNContactPhoneNumbersKey,
            Contacts.CNContactEmailAddressesKey]


def _to_person(c) -> Person:
    import Contacts
    given, family = str(c.givenName() or ""), str(c.familyName() or "")
    name = " ".join(p for p in (given, str(c.middleName() or ""), family) if p).strip()
    org = str(c.organizationName() or "")
    phones = []
    for lv in c.phoneNumbers() or []:
        lab = Contacts.CNLabeledValue.localizedStringForLabel_(lv.label()) if lv.label() else ""
        phones.append((str(lab or ""), str(lv.value().stringValue())))
    emails = []
    for lv in c.emailAddresses() or []:
        lab = Contacts.CNLabeledValue.localizedStringForLabel_(lv.label()) if lv.label() else ""
        emails.append((str(lab or ""), str(lv.value())))
    return Person(name=name or org, phones=phones, emails=emails,
                  nickname=str(c.nickname() or ""), organization=org)


def all_people() -> list[Person]:
    import Contacts
    req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(_keys())
    people: list[Person] = []

    def _each(contact, stop):
        people.append(_to_person(contact))

    _store().enumerateContactsWithFetchRequest_error_usingBlock_(req, None, _each)
    return people


def me() -> Person | None:
    if authorization() != "granted":
        try:
            found = _via_app("me")
        except PermissionError:
            return None
        return found[0] if found else None
    try:
        c, err = _store().unifiedMeContactWithKeysToFetch_error_(_keys(), None)
    except Exception:
        return None
    return _to_person(c) if c is not None else None


# ── Fallback: ask the Contacts app ────────────────────────────────────────────
# A process started from Terminal (or any app without a Contacts usage string)
# can't get the Contacts permission: macOS refuses silently and never lists it.
# Asking the Contacts app over Apple Events needs only the Automation permission,
# which macOS does prompt for ("… wants to control Contacts").

_AS_PEOPLE = """
on run argv
    set FS to character id 31
    set RS to character id 30
    set out to ""
    tell application "Contacts"
        if item 1 of argv is "me" then
            set ps to {my card}
        else
            set ps to every person
        end if
        repeat with p in ps
            set ln to (name of p as text) & FS & (nickname of p as text) & FS & (organization of p as text) & FS
            repeat with ph in phones of p
                set ln to ln & (label of ph as text) & "=" & (value of ph as text) & RS
            end repeat
            set ln to ln & FS
            repeat with em in emails of p
                set ln to ln & (label of em as text) & "=" & (value of em as text) & RS
            end repeat
            set out to out & ln & linefeed
        end repeat
    end tell
    return out
end run
"""

_app_cache: dict[str, tuple[float, list]] = {}


def _clean_label(lab: str) -> str:
    lab = re.sub(r"^_\$!<|>!\$_$", "", lab or "")
    return "" if lab == "missing value" else lab


def _parse_people(out: str) -> list[Person]:
    people = []
    for line in out.split("\n"):            # not splitlines(): it also splits on \x1e
        parts = line.rstrip("\r").split("\x1f")
        if len(parts) < 5:
            continue
        name, nick, org, phones, emails = (x if x != "missing value" else "" for x in parts[:5])

        def _pairs(blob):
            res = []
            for item in blob.split("\x1e"):
                if "=" in item:
                    lab, val = item.split("=", 1)
                    if val and val != "missing value":
                        res.append((_clean_label(lab), val))
            return res
        people.append(Person(name=name or org, phones=_pairs(phones), emails=_pairs(emails),
                             nickname=nick, organization=org))
    return people


def _via_app(which: str = "all") -> list[Person]:
    """Everyone (or just your own card) read through the Contacts app; cached for a minute."""
    import time
    hit = _app_cache.get(which)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    from . import apps
    from .ax import find_running
    was_running = find_running("com.apple.AddressBook") is not None
    ok, out = apps.run_applescript(_AS_PEOPLE, which, timeout=40)
    if not was_running:
        apps.run_applescript('on run argv\ntell application "Contacts" to quit\nend run', timeout=5)
    if not ok:
        if "-1743" in out or "not allowed" in out.lower() or "not authori" in out.lower():
            raise PermissionError(
                "macOS blocked Raya from reading Contacts. Turn on Contacts under the app that runs Raya "
                "in System Settings → Privacy & Security → Automation, then ask again.")
        if "-1728" in out and which == "me":
            return []                     # no "my card" set
        raise PermissionError(f"I couldn't read Contacts: {out[:120]}")
    people = _parse_people(out)
    _app_cache[which] = (time.monotonic(), people)
    return people


def _everyone() -> list[Person]:
    st = authorization()
    if st == "not_determined":
        request_access(timeout=15)        # shows macOS's prompt where the app is allowed to ask
    if authorization() == "granted":
        return all_people()
    return _via_app("all")


def _score(query: str, p: Person) -> int:
    q = re.sub(r"\s+", " ", query.strip().lower())
    if not q:
        return 0
    full = p.name.lower()
    first = full.split(" ")[0] if full else ""
    nick = p.nickname.lower()
    if q in (full, nick):
        return 100
    if q == first:
        return 80
    if full.startswith(q + " ") or q in full.split(" "):
        return 70
    if nick and nick.startswith(q):
        return 60
    if q in full:
        return 40
    if p.organization and q == p.organization.lower():
        return 30
    qparts = q.split(" ")
    if len(qparts) > 1 and all(part in full for part in qparts):
        return 50
    return 0


def search(query: str, limit: int = 5) -> list[Person]:
    """People whose name matches, best first (Contacts permission, or Automation of the Contacts app)."""
    q = (query or "").strip()
    if not q:
        return []
    people = _everyone()                  # raises PermissionError when neither way works
    if looks_like_phone(q):
        want = normalize_phone(q)[-9:]
        hits = [p for p in people if any(normalize_phone(n)[-9:] == want for _, n in p.phones)]
        for p in hits:
            p.score = 100
        return hits[:limit]
    scored = []
    for p in people:
        s = _score(q, p)
        if s:
            p.score = s
            scored.append(p)
    scored.sort(key=lambda p: -p.score)
    if scored and scored[0].score >= 80:
        top = scored[0].score
        scored = [p for p in scored if p.score == top]
    return scored[:limit]

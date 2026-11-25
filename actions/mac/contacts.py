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
    try:
        c, err = _store().unifiedMeContactWithKeysToFetch_error_(_keys(), None)
    except Exception:
        return None
    return _to_person(c) if c is not None else None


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
    """People whose name matches, best first. Requires the Contacts permission."""
    if authorization() != "granted" and not request_access():
        raise PermissionError("Contacts access is off. Turn it on in System Settings → "
                              "Privacy & Security → Contacts for the app that runs Raya.")
    q = (query or "").strip()
    if not q:
        return []
    if looks_like_phone(q):
        want = normalize_phone(q)[-9:]
        hits = [p for p in all_people() if any(normalize_phone(n)[-9:] == want for _, n in p.phones)]
        for p in hits:
            p.score = 100
        return hits[:limit]
    scored = []
    for p in all_people():
        s = _score(q, p)
        if s:
            p.score = s
            scored.append(p)
    scored.sort(key=lambda p: -p.score)
    if scored and scored[0].score >= 80:
        top = scored[0].score
        scored = [p for p in scored if p.score == top]
    return scored[:limit]

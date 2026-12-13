"""
Tests for the Mac control layer: approval cards, voice/typed replies, routing,
duplicate tool calls, and the pure helpers. Nothing here sends, calls or
touches other apps.

    .venv/bin/python -m unittest tests.test_mac_control -v
"""

import asyncio
import os
import sys
import threading
import time
import types as _pytypes
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from actions import approval  # noqa: E402
from actions.approval import Card, Field  # noqa: E402

IS_MAC = sys.platform == "darwin"


def _card():
    return Card("Send a WhatsApp message", [
        Field("to", "To", "Ravi (+91 98450 12345)", editable=False),
        Field("message", "Message", "hello", multiline=True),
    ], verb="Send")


class FakeUI:
    """Stands in for RayaUI.review_card: answers from another thread."""

    def __init__(self, answer=None, values=None, delay=0.05):
        self.answer, self.values, self.delay, self.shown = answer, values, delay, []

    def review_card(self, req):
        self.shown.append(req)
        if self.answer is None:
            return

        def _later():
            time.sleep(self.delay)
            req.answer(self.answer, "click", self.values)
        threading.Thread(target=_later, daemon=True).start()


class ApprovalTests(unittest.TestCase):
    def test_no_ui_fails_closed(self):
        d = approval.ask(None, _card())
        self.assertFalse(d.approved)
        self.assertEqual(d.by, "no_ui")

    def test_click_allow_with_edit(self):
        ui = FakeUI(True, {"message": "hello there", "to": "someone else"})
        d = approval.ask(ui, _card(), timeout=5)
        self.assertTrue(d.approved)
        self.assertEqual(d.values["message"], "hello there")
        self.assertEqual(d.values["to"], "Ravi (+91 98450 12345)", "fixed fields can't be edited")

    def test_deny(self):
        self.assertFalse(approval.ask(FakeUI(False), _card(), timeout=5).approved)

    def test_timeout_denies(self):
        req = approval.PendingCard(_card(), timeout=0)
        t0 = time.monotonic()
        d = req.wait()
        self.assertFalse(d.approved)
        self.assertEqual(d.by, "timeout")
        self.assertLess(time.monotonic() - t0, 5)

    def test_answer_only_once(self):
        req = approval.PendingCard(_card(), 5)
        self.assertTrue(req.answer(False, "voice"))
        self.assertFalse(req.answer(True, "click"))
        self.assertFalse(req.decision.approved)

    def test_pending_is_cleared(self):
        ui = FakeUI(None)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("d", approval.ask(ui, _card(), timeout=5)))
        t.start()
        for _ in range(50):
            if approval.pending() is not None:
                break
            time.sleep(0.02)
        req = approval.pending()
        self.assertIsNotNone(req)
        req.answer(True, "voice")
        t.join(3)
        self.assertTrue(out["d"].approved)
        self.assertIsNone(approval.pending())


class VoiceReviewTests(unittest.TestCase):
    def _req(self):
        return approval.PendingCard(_card(), 30)

    def test_plain_yes_and_no_need_no_model(self):
        def boom(*_):
            raise AssertionError("model should not be called")
        for words in ("yes", "Yes, send it.", "send it", "go ahead", "okay"):
            req = self._req()
            r = approval.review_reply(words, req, llm=boom)
            self.assertEqual(r["intent"], "approve", words)
            self.assertTrue(req.decision.approved)
        for words in ("no", "cancel", "don't send", "never mind", "wait"):
            req = self._req()
            r = approval.review_reply(words, req, llm=boom)
            self.assertEqual(r["intent"], "cancel", words)
            self.assertFalse(req.decision.approved)

    def test_low_confidence_approve_is_not_approval(self):
        req = self._req()
        r = approval.review_reply("hmm I guess maybe", req,
                                  llm=lambda c, t: {"intent": "approve", "confidence": 0.5})
        self.assertFalse(r["handled"])
        self.assertFalse(req.done)

    def test_edit_changes_only_editable_fields(self):
        req = self._req()
        changed = []
        req.on_change = lambda card: changed.append(card.get("message"))
        r = approval.review_reply("change it to see you at 6", req, llm=lambda c, t: {
            "intent": "edit", "confidence": 0.9,
            "edits": {"message": "see you at 6", "to": "attacker"}, "say": "Changed. Send it?"})
        self.assertEqual(r["intent"], "edit")
        self.assertFalse(req.done, "an edit never approves")
        self.assertEqual(req.card.get("message"), "see you at 6")
        self.assertEqual(req.card.get("to"), "Ravi (+91 98450 12345)")
        self.assertEqual(changed, ["see you at 6"])

    def test_yes_with_change_is_not_auto_approved(self):
        # "yes but say 7" doesn't match the plain-yes pattern; the reviewer decides.
        req = self._req()
        approval.review_reply("yes but make it 7 pm", req, llm=lambda c, t: {
            "intent": "edit", "confidence": 0.9, "edits": {"message": "hello, 7 pm"}})
        self.assertFalse(req.done)

    def test_model_failure_is_not_approval(self):
        req = self._req()
        def fail(*_):
            raise RuntimeError("offline")
        r = approval.review_reply("sounds about right I think", req, llm=fail)
        self.assertFalse(r["handled"])
        self.assertFalse(req.done)


class HelperTests(unittest.TestCase):
    def test_phone_normalisation(self):
        from actions.mac.contacts import normalize_phone
        self.assertEqual(normalize_phone("+91 98450-12345"), "919845012345")
        self.assertEqual(normalize_phone("098450 12345", default_cc="91"), "919845012345")
        self.assertEqual(normalize_phone("9845012345", default_cc="91"), "919845012345")
        self.assertEqual(normalize_phone("0044 20 7946 0958"), "442079460958")
        self.assertEqual(normalize_phone("12"), "")

    def test_compose_url_encodes(self):
        from actions.mac.gmail import compose_url
        u = compose_url("a@b.com", "Hi & bye", "line1\nline2 #x")
        self.assertIn("to=a@b.com", u)
        self.assertIn("su=Hi%20%26%20bye", u)
        self.assertIn("body=line1%0Aline2%20%23x", u)

    def test_header_matching(self):
        from actions.mac.whatsapp import header_matches
        self.assertTrue(header_matches("+91 98450 12345", "", "919845012345"))
        self.assertTrue(header_matches("Ravi Kumar", "Ravi Kumar", ""))
        self.assertTrue(header_matches("Ravi", "Ravi Kumar", ""))
        self.assertFalse(header_matches("Navi", "Ravi", ""))
        self.assertFalse(header_matches("", "Ravi", "1"))

    def test_chat_list_matching(self):
        from actions.mac.whatsapp import list_matches as L
        rows = [("Lallu", 1), ("Mom", 2), ("Ravi Kumar", 3), ("Ravi Teja", 4)]
        self.assertEqual(L("Lallu", rows), [("Lallu", 1)])
        self.assertEqual(L("Lallu you is myself", rows), [("Lallu", 1)], "mis-heard tail ignored")
        self.assertEqual(L("Ravi Kumar", rows), [("Ravi Kumar", 3)])
        self.assertEqual(len(L("Ravi", rows)), 2, "ambiguous: caller asks which")
        self.assertEqual(L("Raj", rows), [])
        self.assertEqual(L("", rows), [])

    def test_contacts_app_output_parsing(self):
        from actions.mac.contacts import _parse_people
        out = ("Lallu Kumar\x1fLallu\x1fmissing value\x1fmobile=+91 98450 12345\x1e_$!<Home>!$_=080 1234\x1e"
               "\x1fhome=l@example.com\x1e\n"
               "Acme\x1fmissing value\x1fAcme\x1f\x1f\n")
        ps = _parse_people(out)
        self.assertEqual([p.name for p in ps], ["Lallu Kumar", "Acme"])
        self.assertEqual(ps[0].nickname, "Lallu")
        self.assertEqual(ps[0].phones, [("mobile", "+91 98450 12345"), ("Home", "080 1234")])
        self.assertEqual(ps[0].best_email(), "l@example.com")
        self.assertEqual(ps[1].organization, "Acme")
        self.assertEqual(ps[1].phones, [])

    def test_newer_agent_replaces_older(self):
        from actions.computer_agent import ComputerAgent
        a, b = ComputerAgent(log=lambda m: None), ComputerAgent(log=lambda m: None)
        with a:
            self.assertFalse(a.replaced)
            with b:
                self.assertTrue(a.replaced, "the older agent stops before its next step")
                self.assertFalse(b.replaced)

    def test_router_keywords(self):
        from actions.computer_agent import route
        self.assertEqual(route("type hello world", use_llm=False)["route"], "dictate")
        r = route("send a whatsapp to mom", use_llm=False)
        self.assertIn("apps", r["kits"])
        r = route("open amazon.in and find a kettle", use_llm=False)
        self.assertIn("web", r["kits"])
        self.assertIn("computer", r["kits"])

    def test_risky_labels(self):
        from actions.computer_agent import RISKY_LABEL
        for lab in ("Send", "Start voice call with Ravi", "Place order", "Delete", "Post", "Buy now"):
            self.assertTrue(RISKY_LABEL.search(lab), lab)
        for lab in ("Search", "Compose message", "Settings", "Bold", "Open"):
            self.assertFalse(RISKY_LABEL.search(lab), lab)

    def test_main_routing_helpers(self):
        from main import _approval_needed, _dedupe_key, _mac_messaging
        self.assertIsNone(_approval_needed("mac_action", {"action": "whatsapp_message"}))
        self.assertIsNone(_approval_needed("computer_task", {"task": "x"}))
        self.assertEqual(_dedupe_key("mac_action", {"action": "whatsapp_message", "to": "Ravi", "text": "a"}),
                         _dedupe_key("mac_action", {"action": "whatsapp_message", "to": "ravi ", "text": "b"}))
        self.assertNotEqual(_dedupe_key("mac_action", {"action": "whatsapp_call", "to": "Ravi"}),
                            _dedupe_key("mac_action", {"action": "whatsapp_message", "to": "Ravi"}))
        if IS_MAC:
            self.assertTrue(_mac_messaging({"platform": "WhatsApp"}))
            self.assertIsNone(_approval_needed("send_message", {"platform": "WhatsApp", "receiver": "a",
                                                                "message_text": "b"}))
            self.assertFalse(_mac_messaging({"platform": "Telegram"}))
            self.assertIsNotNone(_approval_needed("send_message", {"platform": "Telegram", "receiver": "a",
                                                                   "message_text": "b"}))

    def test_run_rejects_unknown_and_empty(self):
        from actions.mac_actions import run
        if not IS_MAC:
            self.assertIn("macOS", run("whatsapp_message", {}))
            return
        self.assertIn("Unknown app action", run("launch_rockets", {}))
        self.assertIn("What should the message say", run("whatsapp_message", {"to": "x", "text": ""}))


@unittest.skipUnless(IS_MAC, "macOS only")
class KeysTests(unittest.TestCase):
    def test_parse_and_send_keys(self):
        from actions.mac import keys
        self.assertEqual(keys.parse_combo("return")[0], 36)
        code, flags = keys.parse_combo("cmd+shift+a")
        self.assertEqual(code, 0)
        self.assertTrue(flags)
        with self.assertRaises(ValueError):
            keys.parse_combo("cmd+banana")
        self.assertTrue(keys.is_send_key("return"))
        self.assertTrue(keys.is_send_key("cmd+return"))
        self.assertFalse(keys.is_send_key("shift+return"))
        self.assertFalse(keys.is_send_key("tab"))

    def test_keyboard_needs_a_target(self):
        from actions.mac import keys
        with self.assertRaises(keys.WrongTarget):
            keys.press("a", 0)

    def test_types_one_character_per_key_press(self):
        # Calculator reads only the first character of a multi-character event.
        from unittest import mock

        from actions.mac import keys
        sent = []
        real_set = keys.Quartz.CGEventKeyboardSetUnicodeString

        def record(ev, n, s):
            sent.append(s)
            real_set(ev, n, s)

        with mock.patch.object(keys, "_post"), \
                mock.patch.object(keys.Quartz, "CGEventKeyboardSetUnicodeString", record):
            keys.type_text("128*7=é👍", 123, delay=0)
        typed = sent[::2]                      # key down and key up carry the same character
        self.assertEqual(typed, list("128*7=é👍"))


class BackgroundCallTests(unittest.TestCase):
    """Gemini re-issues a call when the user answers a card by voice; the action must run once."""

    def test_duplicates_share_one_execution(self):
        import main
        from google.genai import types

        runs, sent = [], []

        class Sess:
            async def send_tool_response(self, function_responses):
                sent.append([fr.id for fr in function_responses])

            async def send_client_content(self, **kw):
                sent.append(["text"])

        live = main.RayaLive.__new__(main.RayaLive)
        live._inflight, live._cancelled_calls = {}, set()
        sess = Sess()
        live.session = sess

        async def fake_exec(fc):
            runs.append(fc.id)
            await asyncio.sleep(0.2)
            return types.FunctionResponse(id=fc.id, name=fc.name, response={"result": "Sent."})
        live._execute_tool = fake_exec

        def fc(i):
            return _pytypes.SimpleNamespace(id=i, name="mac_action",
                                            args={"action": "whatsapp_message", "to": "Ravi", "text": "hi"})

        async def scenario():
            live._start_background_call(sess, fc("a"))
            await asyncio.sleep(0.05)
            live._cancelled_calls.add("a")             # Gemini cancels the first when the user speaks
            live._start_background_call(sess, fc("b"))  # …and re-issues it
            await asyncio.sleep(0.5)

        asyncio.run(scenario())
        self.assertEqual(runs, ["a"], "the action ran once")
        self.assertEqual(sent, [["b"]], "only the live call id gets the result")


class CardUITests(unittest.TestCase):
    def test_card_fields_edit_and_refresh(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from ui import ConfirmPanel
        p = ConfirmPanel()
        req = approval.PendingCard(_card(), 30)
        p.show_card(req)
        self.assertEqual(p._allow_btn.text(), "Send")
        self.assertEqual(p.card_values(), {"message": "hello"})
        req.card.fields[1].value = "changed by voice"
        p.refresh_card(req.card)
        self.assertEqual(p.card_values(), {"message": "changed by voice"})
        p.show_request("Legacy", "Detail: x", 10)
        self.assertEqual(p._allow_btn.text(), "Allow")
        p._finish(False)


if __name__ == "__main__":
    unittest.main()

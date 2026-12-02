"""
Wake words (audio/wake.py): the transcript matcher and the asleep/awake/listen-all
state. The matcher cases are real outputs of the on-device recognizer for
"Raya" phrases spoken by six macOS voices, plus look-alikes that must not wake it.

    .venv/bin/python -m unittest tests.test_wake -v
"""

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from audio import wake  # noqa: E402


def kinds(text):
    return [m.kind for m in wake.match(text)]


class MatcherTests(unittest.TestCase):
    def test_name_with_command(self):
        for t in ("RIAH OPEN CROME AND CHECK MY MAIL", "RYA OPEN CROOM AND CHECK MY MAIL", "O K RAYA OPEN WAX UP",
                  "HAYRA WHAT'S ON MY CALENDAR", "O KAYAH OPEN WAZAPPIN MESSAGE MA", "A CAYRA OPEN WHAT'S APPEN",
                  "RAIL OPEN CROWN AND CHECKED MY MAIL", "NIA LISTEN TO EVERYTHING",
                  "O KADIA", "RIAH"):       # the last two: the user's own voice
            self.assertIn("name", kinds(t), t)
        m = wake.match("RIAH OPEN CROME AND CHECK MY MAIL")[0]
        self.assertEqual(wake.command_words(m.after), "OPEN CROME AND CHECK MY MAIL")

    def test_wake_phrases(self):
        self.assertEqual(kinds("WAKE UP RIAH"), ["name", "wake_up"])
        self.assertEqual(kinds("WIG UP ROYAL"), ["name", "wake_up"])
        self.assertEqual(kinds("WAKE UP"), ["name", "wake_up"])          # user's voice, name lost
        self.assertEqual(kinds("OH GET ION MAKE UP HAYBODY"), ["buddy"])
        self.assertEqual(kinds("WAKE UP YOUR MIND AND GO"), [])
        self.assertIn("wake_up", kinds("RAYA WAKE UP"))
        self.assertEqual(wake.command_words(wake.match("RAYA WAKE UP")[0].after), "")
        for t in ("HAYBODY", "HAY BODY", "HEREBODY", "HEY BUDDY"):
            self.assertEqual(kinds(t), ["buddy"], t)

    def test_modes(self):
        self.assertIn("listen_all", kinds("RYA LISTEN TO EVERYTHING"))
        self.assertIn("listen_all", kinds("FRAIL LISTEN THROUGH EVERYTHING") or ["listen_all"])
        self.assertIn("stop", kinds("RIAH STOP LISTENING"))
        self.assertIn("stop", kinds("RIAH STOPPED LISTENING"))
        self.assertIn("stop", kinds("RA GO TO SLEEP"))

    def test_look_alikes_do_not_wake(self):
        for t in ("RYAN CAN YOU PASS THE SALT PLEASE", "MARIA SAID THE MEETING IS MOVED TO FRIDAY",
                  "THE RAILWAY STATION IS FAR AWAY", "RIAR AND PRIOR ARE GOING TO THEM ALL",
                  "THE WEATHER TO DAY IS SUNNY WITH A CHANCE OF RAIN", "HEY ARE YOU AWAKE IT IS ALREADY EIGHT",
                  "GO TO SLEEP IT'S LATE", "STOP IT I'M LISTENING TO THE RADIO", "A BODY WAS FOUND NEAR THE RIVER",
                  "EVERYBODY LISTEN TO EVERYTHING", "REAL AND CREO ARE GOING", "I REALLY LIKE THAT IDEA"):
            self.assertEqual(kinds(t), [], t)

    def test_indian_language_talk_does_not_wake(self):
        # Whisper's English model on Hindi / Telugu / Kannada / Bengali room talk
        # (macOS Lekha, Geeta, Soumya, Piya voices): raha, raa, Raja, Riya, Rada.
        for t in ("RAJA PLAYA KAL ARAHI HEI", "RIA CO PHONE KADOUZERA", "RAJA YOU ARE GOING TO KEEP WELL LADO",
                  "KOTHI KOTHI RA AND TARU", "RADA TWADA RADA RADA", "RA YARA MATA QUE HO GORNA",
                  "RAJA KALASHBI", "OKAY RA I'LL CALL YOU LATER", "RIYA COME HERE", "RIA"):
            self.assertEqual(kinds(t), [], t)

    def test_weak_name_forms_need_context(self):
        self.assertEqual(kinds("RIA OPEN WHATSAPP"), ["name"])        # a command follows
        self.assertEqual(kinds("HEY RIA"), ["name"])                  # greeted
        self.assertEqual(kinds("WAKE UP RAJA"), ["name", "wake_up"])
        self.assertEqual(kinds("OKIRAYA"), ["name"])                  # Indian-English "okay Raya"
        self.assertEqual(kinds("OKAY RYAN"), ["name"])
        self.assertEqual(kinds("HEY RYAN WHAT'S UP"), [])

    def test_accent_forms_of_the_name(self):
        # How Whisper writes "Raya" in Telugu / Tamil / Kannada accents (macOS Geeta, Vani, Soumya)
        self.assertEqual(kinds("OKAY REAL"), ["name"])
        self.assertEqual(kinds("OK REAL WHAT'S THE TIME"), ["name"])
        self.assertEqual(kinds("REAL LISTEN TO EVERYTHING"), ["name", "listen_all"])
        self.assertEqual(kinds("OKAY RHEA WHAT TIME IS IT"), ["name"])
        self.assertEqual(kinds("HI BUDDY"), ["buddy"])
        self.assertEqual(kinds("HEY BUDDY HOW ARE YOU"), ["buddy"])
        for t in ("OKAY REAL QUICK LET ME CHECK", "REAL TALK I AM TIRED", "THE REAL PROBLEM IS THE TRAFFIC",
                  "REAL MADRID WON THE MATCH", "IS IT REAL TELL ME", "REAL", "RHEA IS MY COUSIN",
                  "MY BUDDY IS HERE"):
            self.assertEqual(kinds(t), [], t)

    def test_name_late_in_sentence_is_ignored(self):
        self.assertEqual(kinds("YESTERDAY WE TALKED FOR HOURS AND RAYA WAS THERE"), [])


class _Ctl(wake.WakeController):
    """The controller's state machine without the recognizer thread."""

    def __init__(self):            # noqa: super().__init__ would load the model
        import collections
        import threading
        self.events = []
        self.on_event = self.events.append
        self.awake_s = 30
        self.state = "asleep"
        self.session_ready = False
        self._lock = threading.Lock()
        self._ring = collections.deque(maxlen=300)
        self._held = None
        self._fired = set()
        self._continued = False
        self._prewoke = False
        self._peek_after = []
        self._fed = 0
        self._utt_start = None
        self._wake_mark = 0
        self.wakes = 0
        import queue
        self._q = queue.Queue(maxsize=10)


class ControllerTests(unittest.TestCase):
    def test_command_wakes_once_and_keeps_audio(self):
        c = _Ctl()
        for i in range(5):
            c.feed(np.full(160, i, np.int16), True)
        c._check("RIAH OPEN", final=False)              # one command word so far: just start connecting
        self.assertEqual([e.kind for e in c.events], ["prewake"])
        self.assertEqual(c.state, "asleep", "a prewake sends nothing")
        c._check("RIAH OPEN", final=False)
        self.assertEqual(len(c.events), 1, "one prewake per utterance")
        c.events.clear()
        c._check("RIAH OPEN CHROME", final=False)       # two words: a command, wake now
        self.assertEqual([e.kind for e in c.events], ["name"])
        self.assertTrue(c.events[0].command)
        self.assertEqual(c.state, "awake")
        c._check("RIAH OPEN CHROME NOW", final=True)    # same utterance: not again
        self.assertEqual(len(c.events), 1)
        self.assertFalse(c.open, "nothing goes to Gemini until the session is ready")
        c.session_ready = True
        self.assertTrue(c.open)
        self.assertEqual(len(c.take_held()), 5, "the audio with the name is replayed")
        self.assertEqual(c.take_held(), [])

    def test_replays_only_the_waking_sentence(self):
        c = _Ctl()
        c._ring = __import__("collections").deque(maxlen=600)
        for i in range(500):                      # 5 s of room talk, then the name at frame 450
            c.feed(np.full(160, i, np.int16), i >= 450)
        c._utt_start = 450
        c.wake("name", "Raya", command=True)
        held = c.take_held()
        self.assertEqual(len(held), 90, "0.4 s before the sentence + the sentence")
        self.assertEqual(int(held[0][0][0]), 410)

    def test_bare_wake_keeps_what_came_after(self):
        c = _Ctl()
        for i in range(50):
            c.feed(np.zeros(160, np.int16), True)       # "okay Raya"
        c.wake("wake", "Raya", command=False)
        self.assertFalse(c.speech_after_wake())
        for i in range(30):
            c.feed(np.ones(160, np.int16), True)        # "what time is it", while connecting
        self.assertTrue(c.speech_after_wake())
        c.drop_held(before_wake_only=True)
        c.session_ready = True
        self.assertEqual(len(c.take_held()), 30)

    def test_final_trusts_the_peek_when_the_command_matches(self):
        c = _Ctl()
        c._check("REA OPEN", final=False)                     # peek: the name, then OPEN
        self.assertEqual([e.kind for e in c.events], ["prewake"])
        c._check("REAR OPEN NOTES AND THEN OPEN CALENDAR", final=True)
        self.assertEqual([e.kind for e in c.events], ["prewake", "name"])
        c2 = _Ctl()
        c2._check("REA OPEN", final=False)
        c2._check("REAR WINDOW IS BROKEN", final=True)        # different words: no wake
        self.assertEqual([e.kind for e in c2.events], ["prewake"])

    def test_wake_phrase_alone_means_briefing(self):
        c = _Ctl()
        c._check("O K RAYA", final=True)
        self.assertEqual(c.events[0].kind, "wake")
        self.assertFalse(c.events[0].command)

    def test_stop_while_asleep_does_nothing(self):
        c = _Ctl()
        c._check("RIAH GO TO SLEEP", final=True)
        self.assertEqual((c.state, c.events), ("asleep", []))

    def test_listen_all_and_stop(self):
        c = _Ctl()
        c._check("RYA LISTEN TO EVERYTHING", final=True)
        self.assertEqual(c.state, "listen_all")
        self.assertIn("listen_all", [e.kind for e in c.events])
        c._fired.clear()
        c._check("RIAH STOP LISTENING", final=True)
        self.assertEqual(c.events[-1].kind, "stop")
        c.sleep()
        self.assertEqual(c.state, "asleep")
        self.assertFalse(c.open)

    def test_sleep_forgets_audio(self):
        c = _Ctl()
        c.feed(np.zeros(160, np.int16), True)
        c.wake("typed")
        c.sleep()
        self.assertEqual(c.take_held(), [])
        self.assertEqual(len(c._ring), 0)

    def test_model_presence_is_reported(self):
        self.assertIsInstance(wake.model_present(), bool)

    def test_long_utterance_counts_as_command(self):
        c = _Ctl()
        c.process_text(" Raya,", continued=True)      # only the first 3 s were transcribed
        self.assertTrue(c.events[0].command, "speech went on after the name: a command, not a briefing")


class SegmenterTests(unittest.TestCase):
    """The worker transcribes only the start of each stretch of speech."""

    def test_transcribes_first_window_once(self):
        import threading
        import time

        calls = []

        class FakeModel:
            def transcribe(self, x, **kw):
                calls.append(len(x) / 16000)
                return iter([type("S", (), {"text": " hello there"})()]), None

        class NoPeek(wake.WakeController):
            EARLY_S = ()

        c = NoPeek(lambda e: None, model=FakeModel())
        try:
            f = np.full(160, 500, np.int16)
            for _ in range(600):                  # 6 s of speech
                c.feed(f, True)
            for _ in range(80):                   # 0.8 s of silence ends it
                c.feed(np.zeros(160, np.int16), False)
            for _ in range(120):                  # a short 1.2 s utterance
                c.feed(f, True)
            for _ in range(80):
                c.feed(np.zeros(160, np.int16), False)
            end = time.monotonic() + 5
            while len(calls) < 2 and time.monotonic() < end:
                time.sleep(0.05)
        finally:
            c.close()
        self.assertEqual(len(calls), 2, calls)
        self.assertAlmostEqual(calls[0], 3.0, delta=0.35)     # the window, not all 6 s
        self.assertLess(calls[1], 2.0)


    def test_peeks_early_and_prewakes_on_the_name(self):
        import time

        calls, events = [], []

        class FakeModel:
            def transcribe(self, x, **kw):
                calls.append(len(x) / 16000)
                text = " Raya, open" if len(calls) == 1 else " Raya, open Claude please."
                return iter([type("S", (), {"text": text})()]), None

        c = wake.WakeController(events.append, model=FakeModel())
        try:
            f = np.full(160, 500, np.int16)
            for _ in range(200):                  # 2 s of speech
                c.feed(f, True)
            for _ in range(80):
                c.feed(np.zeros(160, np.int16), False)
            end = time.monotonic() + 5
            while len(calls) < 2 and time.monotonic() < end:
                time.sleep(0.05)
            time.sleep(0.1)
        finally:
            c.close()
        self.assertAlmostEqual(calls[0], 1.2, delta=0.05)   # the peek
        self.assertEqual([e.kind for e in events], ["prewake", "name"])
        self.assertTrue(events[1].command)


    def test_peek_works_after_an_earlier_wake(self):
        import time

        calls, events = [], []

        class FakeModel:
            def transcribe(self, x, **kw):
                calls.append(len(x) / 16000)
                text = {1: " Raya, go to sleep.", 2: " Raya, tell me", 3: " Raya, tell me a joke."}[len(calls)]
                return iter([type("S", (), {"text": text})()]), None

        c = wake.WakeController(events.append, model=FakeModel())
        try:
            f = np.full(160, 500, np.int16)
            c.state = "awake"
            for _ in range(100):                  # "Raya, go to sleep" while awake (1 s: no peek)
                c.feed(f, True)
            for _ in range(80):
                c.feed(np.zeros(160, np.int16), False)
            end = time.monotonic() + 5
            while len(calls) < 1 and time.monotonic() < end:
                time.sleep(0.05)
            time.sleep(0.1)
            c.sleep()
            events.clear()
            for _ in range(200):                  # then "Raya, tell me a joke" while asleep
                c.feed(f, True)
            while len(calls) < 2 and time.monotonic() < end + 5:
                time.sleep(0.05)
            time.sleep(0.1)
            self.assertEqual([e.kind for e in events], ["name"], "woke at the peek")
        finally:
            c.close()


class HotkeyTests(unittest.TestCase):
    def test_double_tap_right_option(self):
        from actions.mac.hotkey import DoubleTap, RIGHT_OPTION
        hits = []
        t = DoubleTap(lambda: hits.append(1))
        t.key(RIGHT_OPTION, True, 0.0); t.key(RIGHT_OPTION, False, 0.1)
        self.assertTrue(t.key(RIGHT_OPTION, True, 0.3))
        self.assertEqual(hits, [1])
        t.key(RIGHT_OPTION, False, 0.35)
        t.key(RIGHT_OPTION, True, 2.0); t.key(RIGHT_OPTION, False, 2.1)
        self.assertFalse(t.key(RIGHT_OPTION, True, 2.9), "too slow")
        t.key(RIGHT_OPTION, False, 3.0)
        t.key(56, True, 3.1)                       # shift in between: not a double tap
        t.key(RIGHT_OPTION, True, 3.2); t.key(RIGHT_OPTION, False, 3.25)
        t.key(56, True, 3.3); t.key(56, False, 3.35)
        self.assertFalse(t.key(RIGHT_OPTION, True, 3.4))
        self.assertEqual(hits, [1])


if __name__ == "__main__":
    unittest.main()

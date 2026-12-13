import unittest
from unittest import mock

from google.genai import types

from core import brain


def _fresh_health():
    brain.health = brain.Health()


class ClassifyTests(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(brain.classify("429 RESOURCE_EXHAUSTED. You exceeded your current quota"), "quota")
        self.assertEqual(brain.classify("503 UNAVAILABLE"), "busy")
        self.assertEqual(brain.classify("504 DEADLINE_EXCEEDED"), "busy")
        self.assertEqual(brain.classify(TimeoutError("timed out")), "busy")
        self.assertEqual(brain.classify("401 Unauthorized"), "broken")
        self.assertEqual(brain.classify("404 model not found"), "broken")
        self.assertEqual(brain.classify("400 INVALID_ARGUMENT"), "bad_request")


class HealthTests(unittest.TestCase):
    def setUp(self):
        _fresh_health()

    def test_quota_rests_then_recovers(self):
        h = brain.health
        h.fail("gemini:a", "quota", now=100.0)
        self.assertAlmostEqual(h.resting("gemini:a", now=110.0), brain.QUOTA_REST_S - 10)
        self.assertEqual(h.resting("gemini:a", now=100.0 + brain.QUOTA_REST_S + 1), 0)
        h.ok("gemini:a", 1.0)
        self.assertEqual(h.resting("gemini:a", now=101.0), 0)

    def test_order_puts_resting_and_slow_models_last(self):
        a, b, c = (brain.Candidate("gemini", "a"), brain.Candidate("nvidia", "b"), brain.Candidate("gemini", "c"))
        brain.health.fail(a.key, "quota")
        brain.health.ok(b.key, 30.0)                 # slower than the agent's 20 s
        got = brain.order("agent", [a, b, c], lambda p: True)
        self.assertEqual([x.model for x in got], ["c", "b", "a"])

    def test_providers_without_a_key_are_skipped(self):
        a, b = brain.Candidate("gemini", "a"), brain.Candidate("nvidia", "b")
        got = brain.order("agent", [a, b], lambda p: p == "gemini")
        self.assertEqual([x.model for x in got], ["a"])


class TranslateTests(unittest.TestCase):
    def test_conversation_to_openai(self):
        png = b"\x89PNG fake"
        contents = [
            types.Content(role="user", parts=[types.Part(text="The person's request: open notes")]),
            types.Content(role="user", parts=[types.Part(text="Current screen: ..."),
                                              types.Part(inline_data=types.Blob(mime_type="image/png", data=png))]),
            types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(
                name="open_app", args={"name": "Notes"}))]),
            types.Content(role="user", parts=[
                types.Part(function_response=types.FunctionResponse(name="open_app", response={"result": "ok"})),
                types.Part(text="Screen after your action: ...")]),
        ]
        msgs = brain.to_openai(contents, system="be careful")
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "user", "assistant", "tool", "user"])
        self.assertEqual(msgs[2]["content"][1]["type"], "image_url")
        self.assertTrue(msgs[2]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))
        call = msgs[3]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "open_app")
        self.assertEqual(msgs[4]["tool_call_id"], call["id"], "the tool result answers that call")

    def test_tool_schemas_use_json_schema_types(self):
        t = brain.tools_to_openai([{"name": "click", "description": "d", "parameters": {
            "type": "OBJECT", "properties": {"x": {"type": "NUMBER"}, "ids": {"type": "ARRAY",
                                                                             "items": {"type": "INTEGER"}}}}}])
        p = t[0]["function"]["parameters"]
        self.assertEqual(p["type"], "object")
        self.assertEqual(p["properties"]["x"]["type"], "number")
        self.assertEqual(p["properties"]["ids"]["items"]["type"], "integer")

    def test_reply_from_openai(self):
        c = brain.from_openai({"content": "<think>hmm</think>Opening it.", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "click", "arguments": '{"element_id": 5}'}}]})
        self.assertEqual(c.role, "model")
        self.assertEqual(c.parts[0].text, "Opening it.")
        fc = c.parts[1].function_call
        self.assertEqual((fc.id, fc.name, dict(fc.args)), ("call_1", "click", {"element_id": 5}))
        self.assertTrue(c.parts[1].thought_signature, "Gemini accepts it back in history")


class GenerateTests(unittest.TestCase):
    def setUp(self):
        _fresh_health()

    def test_moves_to_nvidia_when_gemini_is_out_of_quota_and_stays_there(self):
        calls = []

        def gemini(model, *a):
            calls.append(model)
            raise RuntimeError("429 RESOURCE_EXHAUSTED")

        def nvidia(model, *a):
            calls.append(model)
            return brain.Reply(candidates=[brain._Cand(brain.from_openai({"content": "done"}))], model=model)

        cands = [brain.Candidate("gemini", "g1"), brain.Candidate("nvidia", "n1")]
        logs = []
        with mock.patch.dict(brain.PROVIDERS, {"gemini": gemini, "nvidia": nvidia}), \
                mock.patch.object(brain, "candidates", return_value=cands), \
                mock.patch.object(brain, "has_key", return_value=True):
            r1 = brain.generate("agent", "hi", log=logs.append)
            r2 = brain.generate("agent", "again", log=logs.append)
        self.assertEqual(r1.text, "done")
        self.assertEqual(r2.text, "done")
        self.assertEqual(calls, ["g1", "n1", "n1"], "the resting model isn't tried again at once")
        self.assertTrue(any("out of quota" in line for line in logs))

    def test_vision_jobs_skip_text_only_models(self):
        seen = []
        cands = [brain.Candidate("gemini", "text-only", vision=False), brain.Candidate("gemini", "sees")]

        def gemini(model, *a):
            seen.append(model)
            return brain.Reply(candidates=[brain._Cand(brain.from_openai({"content": "ok"}))])

        with mock.patch.dict(brain.PROVIDERS, {"gemini": gemini}), \
                mock.patch.object(brain, "candidates", return_value=cands), \
                mock.patch.object(brain, "has_key", return_value=True):
            brain.generate("agent", "x", vision=True, log=lambda *_: None)
        self.assertEqual(seen, ["sees"])

    def test_all_failing_raises_the_last_error(self):
        def bad(model, *a):
            raise RuntimeError("503 UNAVAILABLE")

        with mock.patch.dict(brain.PROVIDERS, {"gemini": bad, "nvidia": bad}), \
                mock.patch.object(brain, "candidates",
                                  return_value=[brain.Candidate("gemini", "a"), brain.Candidate("nvidia", "b")]), \
                mock.patch.object(brain, "has_key", return_value=True):
            with self.assertRaises(RuntimeError):
                brain.generate("agent", "x", log=lambda *_: None)


class NvidiaKeys(unittest.TestCase):
    CFG = {"nvidia_key_nemotron_super_vl": "k-vision", "nvidia_key_nemotron_lightning": "",
           "nvidia_key_inkling_2_small": "k-inkling", "nvidia_key_glm_5_3_flash": "k-vision",
           "nvidia_api_key": "k-old", "gemini_api_key": "g"}

    def setUp(self):
        brain._key_rest.clear()

    def test_a_model_uses_its_own_slot_first_then_the_others(self):
        keys = brain.nvidia_keys("thinkingmachines/inkling-2-small", self.CFG)
        self.assertEqual(keys, ["k-inkling", "k-vision", "k-old"])      # blanks and repeats dropped
        self.assertEqual(brain.nvidia_keys("nvidia/nemotron-3.5-super-vl-120b-a12b", self.CFG)[0], "k-vision")

    def test_no_nvidia_keys_means_nvidia_is_skipped(self):
        with mock.patch.object(brain, "_cfg", return_value={"nvidia_key_kimi_k3_1_pro": " ", "gemini_api_key": "g"}):
            self.assertFalse(brain.has_key("nvidia"))
        with mock.patch.object(brain, "_cfg", return_value=self.CFG):
            self.assertTrue(brain.has_key("nvidia"))

    def test_moves_to_the_next_key_when_one_is_out_of_quota(self):
        used = []

        class R:
            def __init__(self, code):
                self.status_code, self.text = code, "x"

            def json(self):
                return {"choices": [{"message": {"content": "hi"}}]}

        def post(url, json, timeout, headers):
            key = headers["Authorization"].split()[-1]
            used.append(key)
            return R(429 if key == "k-inkling" else 200)

        with mock.patch.object(brain, "_cfg", return_value=self.CFG), mock.patch("requests.post", post):
            r = brain._nvidia("thinkingmachines/inkling-2-small", "hello", "", None, 0.2, 10, False)
            self.assertEqual(r.text, "hi")
            self.assertEqual(used, ["k-inkling", "k-vision"])
            used.clear()
            brain._nvidia("thinkingmachines/inkling-2-small", "hello", "", None, 0.2, 10, False)
            self.assertEqual(used, ["k-vision"])                       # the tired key waits its turn

    def test_a_model_error_does_not_burn_through_every_key(self):
        used = []

        class R:
            status_code, text = 404, "model not found"

        def post(url, json, timeout, headers):
            used.append(1)
            return R()

        with mock.patch.object(brain, "_cfg", return_value=self.CFG), mock.patch("requests.post", post):
            with self.assertRaises(RuntimeError):
                brain._nvidia("z-ai/glm-5.3-flash", "hello", "", None, 0.2, 10, False)
        self.assertEqual(len(used), 1)


if __name__ == "__main__":
    unittest.main()

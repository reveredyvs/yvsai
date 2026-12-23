from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import reasoning as rz  # noqa: E402
from yvsai.core.client import ChatClient, Message, Stats  # noqa: E402


def body(**settings):
    return ChatClient("http://x/v1").chat_body(
        [Message("user", "hi")], {"think": "high", **settings}
    )


def hosted(**settings):
    return body(_hosted=True, _model_id="m", **settings)


class TheScaleSpellsOffAsNone(unittest.TestCase):
    """`none` is what OpenAI, DeepSeek, llama.cpp and the proxy all read as
    thinking off."""

    def setUp(self):
        rz.reset_steps()

    def test_none_is_the_floor_of_the_scale(self):
        self.assertEqual(rz.LEVELS[0], "none")
        self.assertNotIn("off", rz.LEVELS)

    def test_off_is_an_alias_of_none(self):
        self.assertEqual(rz.normalize("off"), "none")
        self.assertEqual(rz.normalize("none"), "none")
        self.assertEqual(rz.parse("off"), "none")

    def test_zero_and_false_still_mean_none(self):
        self.assertEqual(rz.normalize(0), "none")
        self.assertEqual(rz.normalize(False), "none")
        self.assertEqual(rz.normalize(None), "none")

    def test_the_setting_accepts_both_spellings(self):
        from yvsai.core.params import ALL

        for name in ("think", "advisor_effort"):
            with self.subTest(name=name):
                self.assertIn("none", ALL[name].choices or [])
                self.assertIn("off", ALL[name].choices or [])

    def test_the_tables_are_keyed_on_the_scale(self):
        for lvl in rz.LEVELS:
            with self.subTest(level=lvl):
                self.assertIn(lvl, rz.BUDGETS)
                self.assertIn(lvl, rz.EFFORT_NAME)
        self.assertEqual(rz.EFFORT_NAME["none"], "none")
        self.assertEqual(rz.BUDGETS["none"], 0)


class OffReachesEveryBackendAsNone(unittest.TestCase):
    def setUp(self):
        rz.reset_steps()

    def test_a_hosted_request_says_none(self):
        self.assertEqual(hosted(think="off")["reasoning_effort"], "none")
        self.assertEqual(hosted(think="none")["reasoning_effort"], "none")

    def test_a_local_request_says_none_and_flips_the_template(self):
        b = body(think="off")
        self.assertEqual(b["reasoning_effort"], "none")
        self.assertFalse(b["chat_template_kwargs"]["enable_thinking"])

    def test_a_level_still_travels_by_name(self):
        self.assertEqual(hosted(think="high")["reasoning_effort"], "high")
        self.assertEqual(body(think="high")["reasoning_effort"], "high")


class TheLocalBudgetUsesTheKeyTheServerReads(unittest.TestCase):
    """A test pinned the wrong key, so the suite was green through it."""

    def setUp(self):
        rz.reset_steps()

    def test_the_budget_is_sent_under_the_read_key(self):
        b = body(think="high")
        self.assertEqual(b["reasoning_budget_tokens"], rz.BUDGETS["high"])
        self.assertNotIn("reasoning_budget", b)

    def test_max_sends_no_budget(self):
        # -1 is "use the server's own flag" to llama.cpp; unlimited is
        # what leaving it out means, so nothing is sent.
        self.assertNotIn("reasoning_budget_tokens", body(think="max"))

    def test_none_sends_no_budget(self):
        self.assertNotIn("reasoning_budget_tokens", body(think="off"))

    def test_a_hosted_request_never_carries_it(self):
        self.assertNotIn("reasoning_budget_tokens", hosted(think="high"))
        self.assertNotIn("reasoning_budget", hosted(think="high"))


class MinusOneSendsNoCap(unittest.TestCase):
    """The derived cap existed because DeepSeek's default was 1024 and cut
    every reply."""

    def setUp(self):
        rz.reset_steps()

    def test_hosted_omits_it_like_local(self):
        self.assertNotIn("max_tokens", hosted(max_tokens=-1))
        self.assertNotIn("max_tokens", body(max_tokens=-1))

    def test_a_number_you_set_is_still_sent(self):
        self.assertEqual(hosted(max_tokens=4096)["max_tokens"], 4096)
        self.assertEqual(body(max_tokens=4096)["max_tokens"], 4096)

    def test_the_derived_cap_is_gone(self):
        from yvsai.core import client

        self.assertFalse(hasattr(client, "hosted_cap"))


class ARefusedLevelStepsOnceTowardTheMiddle(unittest.TestCase):
    """The step is toward the middle: none becomes minimal, max becomes xhigh."""

    ANTHROPIC = (
        '{"type":"error","error":{"type":"invalid_request_error","message":'
        '"\\"thinking.type.disabled\\" is not supported for this model. Use '
        '\\"thinking.type.adaptive\\" and \\"output_config.effort\\" to '
        'control thinking behavior."}}'
    )
    DEEPSEEK = (
        '{"error":{"message":"Failed to deserialize the JSON body into the '
        "target type: reasoning_effort: unknown variant `banana`, expected "
        "one of `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` "
        'at line 1 column 158","type":"invalid_request_error"}}'
    )
    OPENAI = (
        '{"error":{"message":"Unsupported value: \'none\' is not supported '
        "with this model. Supported values are: 'low', 'medium', and "
        '\'high\'.","type":"invalid_request_error","param":'
        '"reasoning_effort"}}'
    )

    ANTHROPIC_JSON = (
        '{"type":"error","error":{"type":"invalid_request_error","message":'
        '"To turn thinking off on this model, send \\"thinking\\": '
        '{\\"type\\": \\"between_tools\\"} instead of {\\"type\\": '
        '\\"disabled\\"}. The model does not think before responding."}}'
    )

    def setUp(self):
        rz.reset_steps()
        self.addCleanup(rz.reset_steps)

    def test_the_json_spelling_of_the_refusal_is_recognised_too(self):
        from yvsai.core import apierr

        self.assertTrue(apierr.refused_effort(self.ANTHROPIC_JSON))
        # As the classifier sees it after `_message_of` unwraps it.
        self.assertTrue(
            apierr.refused_effort(
                'To turn thinking off on this model, send "thinking": '
                '{"type": "between_tools"} instead of {"type": "disabled"}.'
            )
        )

    def test_the_three_bodies_are_recognised(self):
        from yvsai.core import apierr

        for name, text in (
            ("anthropic", self.ANTHROPIC),
            ("deepseek", self.DEEPSEEK),
            ("openai", self.OPENAI),
        ):
            with self.subTest(provider=name):
                self.assertTrue(apierr.refused_effort(text))

    def test_an_unrelated_400_is_not(self):
        from yvsai.core import apierr

        for text in (
            '{"error":{"message":"messages: invalid role \'tool\'"}}',
            '{"error":{"message":"thinking blocks must carry a signature"}}',
            "cannot restore tool alias mcp__x__read_file: no unique match",
            "",
        ):
            with self.subTest(body=text[:30]):
                self.assertFalse(apierr.refused_effort(text))

    def test_none_steps_up_to_minimal(self):
        self.assertEqual(rz.step("none", "k"), "minimal")
        self.assertEqual(rz.clamp("none", "k"), "minimal")
        self.assertEqual(rz.clamp("high", "k"), "high")

    def test_max_steps_down_to_xhigh(self):
        self.assertEqual(rz.step("max", "k"), "xhigh")
        self.assertEqual(rz.clamp("max", "k"), "xhigh")
        self.assertEqual(rz.clamp("low", "k"), "low")

    def test_a_second_refusal_keeps_stepping(self):
        rz.step("max", "k")
        self.assertEqual(rz.step("xhigh", "k"), "high")
        self.assertEqual(rz.clamp("max", "k"), "high")

    def test_endpoints_do_not_share_a_memory(self):
        rz.step("none", "a")
        self.assertEqual(rz.clamp("none", "b"), "none")

    def test_the_step_is_handed_back_once(self):
        rz.step("none", "k")
        self.assertEqual(rz.take_unsaid(), [("k", "none", "minimal")])
        self.assertEqual(rz.take_unsaid(), [])

    def _server(self, refuse: set[str], refusal: str):
        seen: list[dict] = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n))
                seen.append(req)
                if req.get("reasoning_effort") in refuse:
                    data = refusal.encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in (
                    {"choices": [{"delta": {"content": "ready"}, "index": 0}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ):
                    self.wfile.write(
                        b"data: " + json.dumps(c).encode() + b"\n\n"
                    )
                self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return ChatClient(f"http://127.0.0.1:{srv.server_port}/v1"), seen

    def test_the_request_is_asked_again_one_level_over(self):
        c, seen = self._server({"none"}, self.ANTHROPIC)
        st = {"think": "off", "_hosted": True, "_model_id": "fable"}
        text, stats, _calls = c.stream_chat([Message("user", "hi")], st)
        self.assertEqual(text, "ready")
        self.assertEqual(
            [r["reasoning_effort"] for r in seen], ["none", "minimal"]
        )
        self.assertEqual(stats.think, "minimal")
        self.assertEqual(stats.think_stepped, ("none", "minimal"))

    def test_and_the_endpoint_remembers(self):
        c, seen = self._server({"none"}, self.ANTHROPIC)
        st = {"think": "off", "_hosted": True, "_model_id": "fable"}
        c.stream_chat([Message("user", "hi")], st)
        c.stream_chat([Message("user", "again")], st)
        self.assertEqual(
            [r["reasoning_effort"] for r in seen],
            ["none", "minimal", "minimal"],
        )
        self.assertEqual(c.effort_level(st), "minimal")

    def test_a_refusal_of_the_stepped_level_surfaces(self):
        from yvsai.core import apierr

        c, seen = self._server({"minimal", "low"}, self.OPENAI)
        rz.step("none", c.effort_key({"_model_id": "m"}))
        st = {"think": "off", "_hosted": True, "_model_id": "m"}
        with self.assertRaises(apierr.ApiError):
            c.stream_chat([Message("user", "hi")], st)
        self.assertEqual(
            [r["reasoning_effort"] for r in seen], ["minimal", "low"]
        )


class ReasoningArrivesUnderEveryName(unittest.TestCase):
    """DeepSeek and llama.cpp stream `reasoning_content`; OpenRouter streams
    `reasoning` and `reasoning_details` in the same delta."""

    def test_reasoning_content_first(self):
        from yvsai.core.client import reasoning_delta

        self.assertEqual(reasoning_delta({"reasoning_content": "a"}), "a")
        self.assertEqual(
            reasoning_delta({"reasoning_content": "a", "reasoning": "b"}),
            "a",
        )

    def test_then_the_plain_field(self):
        from yvsai.core.client import reasoning_delta

        self.assertEqual(reasoning_delta({"reasoning": "b"}), "b")

    def test_then_the_typed_entries(self):
        from yvsai.core.client import reasoning_delta

        self.assertEqual(
            reasoning_delta(
                {
                    "reasoning_details": [
                        {"type": "reasoning.text", "text": "c"},
                        {"type": "reasoning.summary", "summary": "d"},
                        {"type": "reasoning.encrypted", "data": "zz"},
                    ]
                }
            ),
            "cd",
        )

    def test_nothing_reads_as_nothing(self):
        from yvsai.core.client import reasoning_delta

        self.assertEqual(reasoning_delta({}), "")
        self.assertEqual(reasoning_delta({"content": "x"}), "")
        self.assertEqual(reasoning_delta({"reasoning_details": "bad"}), "")

    def test_a_stream_under_the_plain_name_is_kept_and_counted(self):
        chunks = [
            {"choices": [{"delta": {"reasoning": "let me see"}, "index": 0}]},
            {"choices": [{"delta": {"content": "hi"}, "index": 0}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in chunks:
                    self.wfile.write(
                        b"data: " + json.dumps(c).encode() + b"\n\n"
                    )
                self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        self.addCleanup(srv.server_close)
        c = ChatClient(f"http://127.0.0.1:{srv.server_port}/v1")
        text, stats, _ = c.stream_chat(
            [Message("user", "hi")], {"_model_id": "m", "_hosted": True}
        )
        self.assertEqual(text, "hi")
        self.assertEqual(stats.reasoning_parts, ["let me see"])
        self.assertGreater(stats.reasoning_tokens, 0)
        self.assertGreater(stats.first_token_s, 0)


class ThinkingIsCountedFromUsage(unittest.TestCase):
    """The on-screen figure was the length of the streamed text over four."""

    def _absorb(self, chunk, start=0):
        st = Stats(reasoning_tokens=start)
        ChatClient._absorb_usage(chunk, st)
        return st

    def test_the_reported_count_replaces_the_estimate(self):
        st = self._absorb(
            {
                "usage": {
                    "completion_tokens": 300,
                    "completion_tokens_details": {"reasoning_tokens": 250},
                }
            },
            start=7,
        )
        self.assertEqual(st.reasoning_tokens, 250)
        self.assertTrue(st.reasoning_counted)

    def test_no_report_keeps_the_estimate(self):
        st = self._absorb({"usage": {"completion_tokens": 300}}, start=7)
        self.assertEqual(st.reasoning_tokens, 7)
        self.assertFalse(st.reasoning_counted)

    def test_the_summary_marks_an_estimate(self):
        st = Stats(reasoning_tokens=40, reasoning_s=1.0)
        self.assertIn("~40", st.summary())
        st.reasoning_counted = True
        self.assertIn("/40 tok", st.summary())
        self.assertNotIn("~40", st.summary())

    def test_a_merge_keeps_the_count_authoritative(self):
        a = Stats(reasoning_tokens=10, reasoning_counted=True)
        b = Stats(reasoning_tokens=5)
        a = a.merge(b)
        self.assertTrue(a.reasoning_counted)
        self.assertEqual(a.reasoning_tokens, 15)


class AProviderCarriesItsOwnLevel(unittest.TestCase):
    """One word means a different spend on every provider."""

    def setUp(self):
        from yvsai.backend.providers import Provider

        self.Provider = Provider
        rz.reset_steps()

    def test_it_is_saved_and_loaded(self):
        home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", home or "")
        from yvsai.backend import providers as P

        P.providers.items.clear()
        self.addCleanup(P.providers.items.clear)
        p = P.providers.add("ds", "https://api.deepseek.com/v1")
        p.think = "medium"
        P.providers.save()
        fresh = P.Providers()
        self.assertEqual(fresh.items["ds"].think, "medium")

    def test_the_provider_wins_over_the_global(self):
        p = self.Provider(name="ds", base_url="http://x/v1", think="medium")
        self.assertEqual(rz.effective({"think": "high"}, p), "medium")

    def test_no_own_level_falls_back(self):
        p = self.Provider(name="ds", base_url="http://x/v1")
        self.assertEqual(rz.effective({"think": "high"}, p), "high")
        self.assertEqual(rz.effective({"think": "high"}, None), "high")
        self.assertEqual(rz.effective({}, None), "none")

    def test_a_caller_s_override_wins_over_the_provider(self):
        p = self.Provider(name="ds", base_url="http://x/v1", think="medium")
        st = rz.turn_settings({"think": "high", "a": 1}, p, {"think": "off"})
        self.assertEqual(st["think"], "off")
        self.assertEqual(st["a"], 1)
        st = rz.turn_settings({"think": "high"}, p, None)
        self.assertEqual(st["think"], "medium")

    def test_chat_settings_does_not_apply_it(self):
        # The provider's level is applied where the TURN merges its
        # settings, never in chat_settings
        from yvsai.backend.providers import chat_settings

        p = self.Provider(name="ds", base_url="http://x/v1", think="high")
        self.assertEqual(chat_settings({"think": "off"}, p)["think"], "off")


class TheProviderSetVerbPinsTheLevel(unittest.TestCase):
    """`/provider set <name> think <level|clear>` writes the provider's own
    level; clear removes it and the endpoint follows the global dial."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        from yvsai.backend import providers as P
        from types import SimpleNamespace as NS
        from yvsai.ui import theme

        self.P = P
        P.providers.items.clear()
        self.addCleanup(P.providers.items.clear)
        if self._home is not None:
            self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", self._home)
        P.providers.add("ds", "https://api.deepseek.com/v1")
        self.app = NS(t=theme.get("fool"), _ctx_cache=None)

    def _run(self, arg):
        from yvsai.commands.model import cmd_provider

        cmd_provider(self.app, arg)

    def test_it_pins_a_level(self):
        self._run("set ds think medium")
        self.assertEqual(self.P.providers.items["ds"].think, "medium")

    def test_off_is_stored_as_none(self):
        self._run("set ds think off")
        self.assertEqual(self.P.providers.items["ds"].think, "none")

    def test_clear_removes_it(self):
        self._run("set ds think high")
        self._run("set ds think clear")
        self.assertEqual(self.P.providers.items["ds"].think, "")

    def test_a_bad_level_changes_nothing(self):
        self._run("set ds think medium")
        self._run("set ds think wobble")
        self.assertEqual(self.P.providers.items["ds"].think, "medium")

    def test_it_survives_a_reload(self):
        self._run("set ds think low")
        fresh = self.P.Providers()
        self.assertEqual(fresh.items["ds"].think, "low")


class TheStatusBarShowsTheEffectiveLevel(unittest.TestCase):
    def _label(self, settings, remote):
        from yvsai.ui import status

        class _Model:
            name = "DeepSeek-V4-Flash"

        stub = type("S", (), {})()
        stub.model = _Model()
        stub.remote = remote
        stub.settings = settings
        prev = status.permissions.approvals.session_mode
        status.permissions.approvals.session_mode = "manual"
        self.addCleanup(
            setattr, status.permissions.approvals, "session_mode", prev
        )
        return status.slate_label(stub)

    def test_a_provider_s_own_level_is_the_one_shown(self):
        from yvsai.backend.providers import Provider

        p = Provider(name="ds", base_url="http://x/v1", think="medium")
        p.model = "deepseek-flash"
        self.assertIn("(medium)", self._label({"think": "high"}, p))

    def test_none_shows_no_level(self):
        self.assertNotIn("(", self._label({"think": "none"}, None))
        self.assertNotIn("(", self._label({"think": "off"}, None))


class MechanicalCallsAskForNone(unittest.TestCase):
    """A summary, a title, an aside and the loop checker went out at `minimal`
    because off had no hosted spelling."""

    def test_no_program_call_asks_for_minimal(self):
        import inspect

        from yvsai import app
        from yvsai.core import loopdriver, session

        for mod in (app, loopdriver, session):
            with self.subTest(module=mod.__name__):
                self.assertNotIn('"think": "minimal"', inspect.getsource(mod))


class TheAdvisorDefaultsToHigh(unittest.TestCase):
    def test_the_default(self):
        from yvsai.core.params import ALL

        self.assertEqual(ALL["advisor_effort"].default, "high")

    def test_the_old_default_is_superseded_not_kept(self):
        from yvsai.store.settings import SUPERSEDED

        self.assertEqual(SUPERSEDED["advisor_effort"], ("xhigh", "high"))

    def test_the_session_fallback_agrees(self):
        import inspect

        from yvsai.core import session

        src = inspect.getsource(session.Session._advisor)
        self.assertNotIn('"xhigh"', src)


class ThinkExplainsWhatGoesOut(unittest.TestCase):
    def test_a_hosted_level_names_the_field_and_the_cap(self):
        said = rz.explain_hosted("high", cap=64000)
        self.assertIn("reasoning_effort=high", said)
        self.assertIn("no budget", said)
        self.assertIn("64,000", said)

    def test_no_cap_names_the_provider_s_default(self):
        said = rz.explain_hosted("high", cap=-1)
        self.assertIn("provider", said)
        self.assertNotIn("-1", said)

    def test_none_says_off(self):
        self.assertIn("off", rz.explain_hosted("none", cap=-1))
        self.assertIn("off", rz.explain("off", rz.Caps()))

    def test_a_provider_s_own_level_is_named(self):
        said = rz.explain_hosted("medium", cap=-1, owner="deepseek")
        self.assertIn("deepseek", said)


class TheTraceRecordsTheLevelAndTheSpend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in (
                    {
                        "choices": [
                            {"delta": {"reasoning_content": "hm"}, "index": 0}
                        ]
                    },
                    {"choices": [{"delta": {"content": "hello"}, "index": 0}]},
                    {
                        "choices": [{"delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "completion_tokens": 9,
                            "completion_tokens_details": {
                                "reasoning_tokens": 6
                            },
                        },
                    },
                ):
                    self.wfile.write(
                        b"data: " + json.dumps(c).encode() + b"\n\n"
                    )
                self.wfile.write(b"data: [DONE]\n\n")

        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_both_rows_carry_it(self):
        from yvsai.core import trace as T
        from yvsai.core.session import Session

        rows: list[tuple[str, dict]] = []
        orig = T.event
        T.event = lambda kind, **f: rows.append((kind, f))
        self.addCleanup(setattr, T, "event", orig)
        rz.reset_steps()

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.srv.server_port}/v1")
        s.srv.state.running = True
        s.settings["think"] = "medium"
        s._send("say hello")

        starts = [f for k, f in rows if k == "turn_start"]
        ends = [f for k, f in rows if k == "turn_end"]
        self.assertTrue(starts and ends)
        self.assertEqual(starts[0]["think"], "medium")
        self.assertEqual(ends[0]["think"], "medium")
        self.assertEqual(ends[0]["reasoning"], 6)
        self.assertTrue(ends[0]["reasoning_counted"])


if __name__ == "__main__":
    unittest.main()

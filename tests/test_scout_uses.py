"""What the public model list says of a model, used where yvsai decides."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from yvsai.backend import scout
from yvsai.backend.providers import Provider

# Shaped like models.dev's /api.json, cut to what is read.
MD = {
    "vendor": {
        "models": {
            "eye-1": {
                "name": "Eye One",
                "description": "Reads pictures and thinks",
                "knowledge": "2026-03",
                "release_date": "2026-06-01",
                "open_weights": True,
                "limit": {"context": 200_000, "output": 32_000},
                "cost": {
                    "input": 3,
                    "output": 15,
                    "cache_read": 0.3,
                    "cache_write": 3.75,
                    "context_over_200k": {"input": 6, "output": 22.5},
                },
                "modalities": {
                    "input": ["text", "image", "audio", "video"],
                    "output": ["text"],
                },
                "tool_call": True,
                "reasoning": True,
                "reasoning_options": [
                    {"type": "toggle"},
                    {"type": "effort", "values": ["low", "high", "max"]},
                ],
                "temperature": False,
                "experimental": {
                    "modes": {
                        "fast": {
                            "cost": {"input": 6, "output": 30},
                            "provider": {
                                "body": {"speed": "fast"},
                                "headers": {"x-beta": "fast-mode"},
                            },
                        }
                    }
                },
            },
            "blind-1": {
                "limit": {"context": 128_000},
                "modalities": {"input": ["text"], "output": ["text"]},
                "tool_call": False,
                "reasoning": False,
                "temperature": True,
            },
            "old-1": {"status": "deprecated", "limit": {"context": 8000}},
            "switch-1": {
                "limit": {"context": 64_000},
                "reasoning": True,
                "reasoning_options": [{"type": "toggle"}],
            },
        }
    }
}


class _Scout(unittest.TestCase):
    """A throwaway scout file holding MD, in force for the test."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = Path(self.dir.name) / "model-catalogue.json"
        scout.forget()
        scout.refresh(
            fetch=lambda: {"data": []},
            fetch_md=lambda: MD,
            now=1000.0,
            path=path,
        )
        scout.use(path)
        self.addCleanup(scout.forget)

    def p(self, model, **kw):
        return Provider(
            name="sub",
            base_url="http://127.0.0.1:8327/v1",
            model=model,
            **kw,
        )


class Capabilities(_Scout):
    def test_the_scout_answers_where_the_endpoint_says_nothing(self):
        p = self.p("eye-1")
        self.assertIs(p.sees(), True)
        self.assertIs(p.hears(), True)
        self.assertIs(p.watches(), True)
        b = self.p("blind-1")
        self.assertIs(b.sees(), False)
        self.assertIs(b.hears(), False)
        self.assertIs(b.watches(), False)

    def test_the_endpoints_own_answer_wins(self):
        p = self.p("eye-1", info={"eye-1": {"vision": False}})
        self.assertIs(p.sees(), False)

    def test_a_declaration_wins(self):
        p = self.p("blind-1")
        p.declare_vision("blind-1", True)
        p.declare_audio("blind-1", True)
        self.assertIs(p.sees(), True)
        self.assertIs(p.hears(), True)

    def test_unknown_is_still_unknown(self):
        p = self.p("nobody-has-this-9")
        self.assertIsNone(p.sees())
        self.assertIsNone(p.hears())

    def test_stated_nothing_is_not_stated_no(self):
        self.assertIsNone(self.p("switch-1").sees())


def _wire(p, **settings):
    """The request body a turn to `p` would send: chat_settings, then
    chat_body, the two doors every hosted request passes."""
    from yvsai.backend.providers import chat_settings
    from yvsai.core.client import ChatClient, Message

    s = chat_settings({"think": "medium", "temperature": 0.7, **settings}, p)
    return ChatClient(p.base_url).chat_body([Message("user", "hi")], s)


class Temperature(_Scout):
    """models.dev's `temperature: false` is a model that refuses the parameter
    (the reasoning models that fix their own sampling)."""

    def test_not_sent_where_the_model_refuses_it(self):
        self.assertNotIn("temperature", _wire(self.p("eye-1")))

    def test_sent_where_the_model_takes_it(self):
        self.assertEqual(_wire(self.p("blind-1"))["temperature"], 0.7)

    def test_sent_where_nothing_is_known(self):
        self.assertEqual(
            _wire(self.p("nobody-has-this-9"))["temperature"], 0.7
        )

    def test_traced_once_per_model(self):
        from unittest import mock

        from yvsai.core import client

        client._DROPPED.clear()
        with mock.patch("yvsai.core.trace.event") as ev:
            _wire(self.p("eye-1"))
            _wire(self.p("eye-1"))
        rows = [c for c in ev.call_args_list if c.args[0] == "wire_dropped"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].kwargs["field"], "temperature")


class Efforts(_Scout):
    """A model that names its effort levels is sent the nearest of them to the
    dial, and a model with no reasoning is sent none at all."""

    def test_a_level_it_has_goes_as_it_is(self):
        self.assertEqual(
            _wire(self.p("eye-1"), think="high")["reasoning_effort"], "high"
        )

    def test_a_level_it_lacks_goes_as_its_nearest(self):
        # eye-1 has low, high and max: medium sits between low and high
        # and goes as the lower, which spends less.
        self.assertEqual(
            _wire(self.p("eye-1"), think="medium")["reasoning_effort"], "low"
        )
        self.assertEqual(
            _wire(self.p("eye-1"), think="xhigh")["reasoning_effort"], "high"
        )
        self.assertEqual(
            _wire(self.p("eye-1"), think="minimal")["reasoning_effort"], "low"
        )

    def test_off_is_still_said(self):
        self.assertEqual(
            _wire(self.p("eye-1"), think="none")["reasoning_effort"], "none"
        )

    def test_a_model_with_no_reasoning_is_sent_no_effort(self):
        self.assertNotIn("reasoning_effort", _wire(self.p("blind-1")))

    def test_unknown_is_sent_the_dial(self):
        self.assertEqual(
            _wire(self.p("nobody-has-this-9"), think="xhigh")[
                "reasoning_effort"
            ],
            "xhigh",
        )

    def test_nearest(self):
        from yvsai.core import reasoning as rz

        self.assertEqual(rz.nearest("medium", ["low", "high"]), "low")
        self.assertEqual(rz.nearest("max", ["low", "medium"]), "medium")
        self.assertEqual(rz.nearest("high", []), "high")
        # Words this program does not know are not a scale to map onto.
        self.assertEqual(rz.nearest("high", ["turbo"]), "high")


class TheReplyLimit(unittest.TestCase):
    """The advice after a reply cut at the output limit never names a
    max_tokens past the model's own limit (`out_limit`), and says so where the
    limit hit was the model's."""

    def warn(self, **kw):
        from yvsai.core.harness import no_answer_warning

        return no_answer_warning("cut_empty", "length", **kw)

    def test_double_is_held_to_the_models_limit(self):
        got = self.warn(cap=-1, completion_tokens=20_000, ceiling=32_000)
        self.assertIn("/set max_tokens 32000", got)
        self.assertNotIn("40000", got)

    def test_unknown_limit_still_doubles(self):
        got = self.warn(cap=-1, completion_tokens=20_000)
        self.assertIn("/set max_tokens 40000", got)

    def test_at_the_models_limit_nothing_is_advised_past_it(self):
        got = self.warn(cap=-1, completion_tokens=32_000, ceiling=32_000)
        self.assertNotIn("/set max_tokens", got)
        self.assertIn("this model's limit is 32,000", got)

    def test_a_cut_answer_names_the_limit(self):
        from yvsai.core.harness import cut_reply_note

        got = cut_reply_note(
            "length",
            "half an answ",
            -1,
            completion_tokens=32_000,
            ceiling=32_000,
        )
        self.assertIn("this model's limit is 32,000", got)
        self.assertNotIn("raises it", got)

    def test_the_session_passes_the_limit(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session)
        self.assertGreaterEqual(src.count("ceiling=self._out_limit()"), 2)


class TheSetRow(_Scout):
    """`/set max_tokens` above a known limit says so on its row."""

    def setUp(self):
        super().setUp()
        from tests.test_set_changes import _Rows

        self.rows = _Rows("run_")
        self.rows.setUp()
        self.addCleanup(self.rows.doCleanups)
        self.rows.app.remote = self.p("eye-1")

    def test_above_the_limit_is_said(self):
        self.rows.run_("/set max_tokens 64000")
        text = "\n".join(self.rows.lines())
        self.assertIn("this model's limit is 32,000 tokens", text)
        self.assertEqual(self.rows.app.settings["max_tokens"], 64000)

    def test_under_the_limit_says_nothing_of_it(self):
        self.rows.run_("/set max_tokens 16000")
        self.assertNotIn("limit is", "\n".join(self.rows.lines()))

    def test_unknown_model_says_nothing_of_it(self):
        self.rows.app.remote = self.p("nobody-has-this-9")
        self.rows.run_("/set max_tokens 64000")
        self.assertNotIn("limit is", "\n".join(self.rows.lines()))


class Thinking(_Scout):
    """`/think` offers what the model has: its own levels where the list names
    them, on and off where it says only that thinking toggles, and says
    thinking does not apply to a model with none."""

    def app(self, model, think="medium"):
        from types import SimpleNamespace

        from yvsai.core import reasoning as rz

        return SimpleNamespace(
            settings={"think": think, "max_tokens": -1},
            remote=self.p(model),
            _reasoning_caps=lambda: rz.Caps(),
        )

    def spec(self, model, think="medium"):
        from yvsai.commands.config import _think_spec

        return _think_spec(self.app(model, think))

    def keys(self, spec):
        return [r.key for _n, rows in spec.tabs for r in rows]

    def test_the_models_own_levels(self):
        self.assertEqual(
            self.keys(self.spec("eye-1")), ["none", "low", "high", "max"]
        )

    def test_on_and_off_only(self):
        s = self.spec("switch-1", think="high")
        self.assertEqual(self.keys(s), ["none", "high"])
        labels = [r.label for _n, rows in s.tabs for r in rows]
        self.assertEqual(labels, ["off", "on"])
        self.assertIn("on/off only", s.about)

    def test_on_and_off_only_from_off(self):
        self.assertEqual(
            self.keys(self.spec("switch-1", think="none")), ["none", "medium"]
        )

    def test_a_model_that_does_not_think(self):
        # No level to choose: the slider says so and draws none.
        s = self.spec("blind-1")
        self.assertEqual(self.keys(s), [])
        self.assertIn("does not apply", s.about)

    def test_unknown_offers_every_level(self):
        from yvsai.commands.config import _THINK

        self.assertEqual(
            self.keys(self.spec("nobody-has-this-9")), list(_THINK)
        )

    def test_a_typed_level_it_lacks_says_what_goes(self):
        from tests.test_set_changes import _Rows

        rows = _Rows("run_")
        rows.setUp()
        self.addCleanup(rows.doCleanups)
        rows.app.remote = self.p("eye-1")
        rows.app._reasoning_caps = lambda: None
        rows.run_("/think medium")
        self.assertIn("sent as low", "\n".join(rows.lines()))

    def test_a_typed_level_on_a_model_that_does_not_think(self):
        from tests.test_set_changes import _Rows

        rows = _Rows("run_")
        rows.setUp()
        self.addCleanup(rows.doCleanups)
        rows.app.remote = self.p("blind-1")
        rows.app._reasoning_caps = lambda: None
        rows.run_("/think high")
        self.assertIn(
            "thinking does not apply to this model", "\n".join(rows.lines())
        )


class Tools(_Scout):
    """Switching to a model the list says cannot call tools says so on one
    warning row, and switches all the same."""

    def switch(self, model):
        from types import SimpleNamespace
        from unittest import mock

        from tests.test_set_changes import _Rows
        from yvsai.backend import providers as prov
        from yvsai.commands import model as M

        rows = _Rows("run_")
        rows.setUp()
        self.addCleanup(rows.doCleanups)
        p = self.p(model, models=[model])
        app = rows.app
        app.models, app.model, app.history = [], None, []
        app.activate_provider = lambda q: setattr(app, "remote", q) or True
        ps = SimpleNamespace(items={"sub": p}, save=lambda: None)
        with mock.patch.object(prov, "providers", ps):
            M.cmd_model(app, f"sub:{model}")
        return app, "\n".join(rows.lines())

    def test_a_model_that_cannot_call_tools_is_said(self):
        app, said = self.switch("blind-1")
        self.assertIn("this model cannot call tools", said)
        self.assertIn("tools will not work", said)
        self.assertEqual(app.remote.model, "blind-1")
        self.assertEqual(said.count("cannot call tools"), 1)

    def test_one_that_can_says_nothing(self):
        _app, said = self.switch("eye-1")
        self.assertNotIn("cannot call tools", said)

    def test_unknown_says_nothing(self):
        _app, said = self.switch("nobody-has-this-9")
        self.assertNotIn("cannot call tools", said)

    def test_provider_use_says_it_too(self):
        import inspect

        from yvsai.commands import model as M

        self.assertGreaterEqual(
            inspect.getsource(M).count("say_about_tools(app, p)"), 2
        )


class Cost(_Scout):
    """A cache write is billed at its own rate, and a request past 200k tokens
    of context at the long-context rate, where either is known."""

    def test_cache_write_at_its_rate(self):
        from yvsai.backend.providers import cost_of

        fact = {"in": 1.0, "out": 2.0, "cache_write": 1.25, "cache_in": 0.1}
        # 100 prompt tokens: 50 read from the cache, 30 written to it,
        # 20 fresh; 10 out.
        got = cost_of(fact, 100, 10, cached=50, written=30)
        self.assertAlmostEqual(got, 20 * 1.0 + 50 * 0.1 + 30 * 1.25 + 20)

    def test_no_write_rate_is_the_input_rate(self):
        from yvsai.backend.providers import cost_of

        got = cost_of({"in": 1.0, "out": 2.0}, 100, 0, written=30)
        self.assertAlmostEqual(got, 100.0)

    def test_past_200k_the_long_rate(self):
        from yvsai.backend.providers import cost_of

        fact = {
            "in": 1.0,
            "out": 2.0,
            "cache_in": 0.1,
            "long_in": 2.0,
            "long_out": 3.0,
        }
        got = cost_of(fact, 300_000, 10, cached=100_000)
        # The cache read scales with the input rate.
        self.assertAlmostEqual(got, 200_000 * 2.0 + 100_000 * 0.2 + 30)
        self.assertAlmostEqual(cost_of(fact, 200_000, 10), 200_000 + 20)

    def test_a_provider_with_no_price_of_its_own_uses_the_lists(self):
        p = self.p("eye-1")
        got = p.cost(300_000, 0, catalogue={"sub": p})
        self.assertAlmostEqual(got, 300_000 * 0.000006)

    def test_its_own_price_gains_the_lists_extras_only_at_one_price(self):
        same = self.p("eye-1", info={"eye-1": {"in": 3e-6, "out": 15e-6}})
        self.assertAlmostEqual(same.cost(300_000, 0), 300_000 * 6e-6)
        # A reseller's own price says nothing of its long-context
        # price.
        other = self.p("eye-1", info={"eye-1": {"in": 4e-6, "out": 16e-6}})
        self.assertAlmostEqual(other.cost(300_000, 0), 300_000 * 4e-6)

    def test_the_turn_counts_what_was_written(self):
        from yvsai.core.client import ChatClient, Stats

        st = Stats()
        ChatClient._absorb_usage(
            {
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 1,
                    "cache_creation_input_tokens": 7,
                }
            },
            st,
        )
        self.assertEqual(st.cache_write_tokens, 7)
        st2 = Stats()
        ChatClient._absorb_usage(
            {
                "usage": {
                    "prompt_tokens": 10,
                    "prompt_tokens_details": {"cache_write_tokens": 4},
                }
            },
            st2,
        )
        self.assertEqual(st2.cache_write_tokens, 4)

    def test_the_charge_passes_what_was_written(self):
        import inspect

        from yvsai.core.session import Session

        self.assertIn("cache_write_tokens", inspect.getsource(Session))


class ThePicker(_Scout):
    """`/model`'s rows say what the list knows of each model: deprecated in its
    column, what it can do there in words, and under the list its name,
    description, release, knowledge cutoff and open weights."""

    def spec(self, models):
        from types import SimpleNamespace
        from unittest import mock

        from yvsai.backend import providers as prov
        from yvsai.commands import model as M

        p = self.p(models[0], models=models)
        app = SimpleNamespace(models=[], model=None, remote=None)
        with mock.patch.object(
            prov, "providers", SimpleNamespace(items={"sub": p})
        ):
            spec = M._model_spec(app)
        rows = [r for _n, rs in spec.tabs for r in rs]
        for r in list(rows):
            if r.page is not None:
                rows += [x for _n, rs in r.page().tabs for x in rs]
        return {r.key: r for r in rows}

    def test_deprecated_is_said_in_the_column(self):
        r = self.spec(["old-1", "eye-1"])["sub:old-1"]
        self.assertTrue(r.tail.startswith("deprecated"), r.tail)
        self.assertNotIn("deprecated", self.spec(["eye-1"])["sub:eye-1"].tail)

    def test_what_it_can_do_in_words(self):
        tail = self.spec(["eye-1"])["sub:eye-1"].tail
        for word in ("vision", "tools", "thinks"):
            self.assertIn(word, tail)
        blind = self.spec(["blind-1"])["sub:blind-1"].tail
        self.assertIn("text only", blind)
        self.assertIn("no tools", blind)
        self.assertNotIn("thinks", blind)

    def test_unknown_says_none_of_it(self):
        tail = self.spec(["nobody-has-this-9"])["sub:nobody-has-this-9"].tail
        for word in ("tools", "thinks", "vision", "deprecated"):
            self.assertNotIn(word, tail)

    def test_under_the_list(self):
        said = self.spec(["eye-1"])["sub:eye-1"].said()
        self.assertIn("Eye One", said)
        self.assertIn("Reads pictures and thinks", said)
        self.assertIn("released 2026-06-01", said)
        self.assertIn("knowledge to 2026-03", said)
        self.assertIn("open weights", said)
        self.assertIn("http://127.0.0.1:8327/v1", said)


class FastMode(_Scout):
    """A model the list gives a fast mode can be switched to it with `/model
    fast on`: that model's requests carry the mode's body and headers and cost
    its price, and no other model's ever do."""

    def test_off_by_default_nothing_is_sent(self):
        body = _wire(self.p("eye-1"))
        self.assertNotIn("speed", body)
        self.assertNotIn("_mode_headers", body)

    def test_on_the_body_goes(self):
        p = self.p("eye-1", fast=["eye-1"])
        self.assertEqual(_wire(p)["speed"], "fast")

    def test_on_for_another_model_sends_nothing(self):
        p = self.p("blind-1", fast=["blind-1"])
        self.assertNotIn("speed", _wire(p))
        p = self.p("eye-1", fast=["blind-1"])
        self.assertNotIn("speed", _wire(p))

    def test_the_body_cannot_overwrite_the_conversation(self):
        from yvsai.backend.providers import chat_settings
        from yvsai.core.client import ChatClient, Message

        s = chat_settings({"think": "low"}, self.p("eye-1", fast=["eye-1"]))
        s["_mode_body"] = {"messages": [], "model": "x", "speed": "fast"}
        body = ChatClient("http://x/v1").chat_body([Message("user", "hi")], s)
        self.assertEqual(body["model"], "eye-1")
        self.assertEqual(len(body["messages"]), 1)
        self.assertEqual(body["speed"], "fast")

    def test_the_headers_go_and_never_displace_the_key(self):
        from yvsai.core.client import ChatClient

        c = ChatClient("http://x/v1", api_key="k")
        h = c._headers(
            "turn",
            {
                "x-beta": "fast-mode",
                "Authorization": "Bearer stolen",
                "Content-Type": "text/plain",
                "x-bad": "a\r\nInjected: 1",
            },
        )
        self.assertEqual(h["x-beta"], "fast-mode")
        self.assertEqual(h["Authorization"], "Bearer k")
        self.assertEqual(h["Content-Type"], "application/json")
        self.assertNotIn("x-bad", h)

    def test_chat_settings_carries_the_headers(self):
        from yvsai.backend.providers import chat_settings

        s = chat_settings({}, self.p("eye-1", fast=["eye-1"]))
        self.assertEqual(s["_mode_headers"], {"x-beta": "fast-mode"})

    def test_the_stream_sends_them(self):
        import inspect

        from yvsai.core.client import ChatClient

        src = inspect.getsource(ChatClient.stream_chat)
        self.assertIn("self._headers(kind, mode_headers(settings))", src)

    def test_the_headers_follow_the_model_named(self):
        from yvsai.backend.providers import chat_settings
        from yvsai.core.client import mode_headers

        s = chat_settings({}, self.p("eye-1", fast=["eye-1"]))
        self.assertEqual(mode_headers(s), {"x-beta": "fast-mode"})
        s["_model_id"] = "blind-1"
        self.assertEqual(mode_headers(s), {})

    def test_its_price_is_used(self):
        p = self.p("eye-1", fast=["eye-1"])
        self.assertAlmostEqual(p.cost(1000, 0), 1000 * 6e-6)
        q = self.p("eye-1")
        self.assertAlmostEqual(q.cost(1000, 0, catalogue={"sub": q}), 3e-3)

    def test_kept_with_the_provider(self):
        p = self.p("eye-1", fast=["eye-1"])
        self.assertEqual(p.to_dict()["fast"], ["eye-1"])

    def rows(self, model):
        from tests.test_set_changes import _Rows

        rows = _Rows("run_")
        rows.setUp()
        self.addCleanup(rows.doCleanups)
        rows.app.remote = self.p(model)
        rows.app.models = []
        return rows

    def test_the_command(self):
        from unittest import mock

        from yvsai.backend import providers as prov

        rows = self.rows("eye-1")
        with mock.patch.object(prov.providers, "save", lambda: None):
            rows.run_("/model fast on")
        self.assertEqual(rows.app.remote.fast, ["eye-1"])
        said = "\n".join(rows.lines())
        self.assertIn("fast", said)
        self.assertIn("on", said)
        with mock.patch.object(prov.providers, "save", lambda: None):
            rows.run_("/model fast off")
        self.assertEqual(rows.app.remote.fast, [])

    def test_a_model_with_no_fast_mode_refuses(self):
        rows = self.rows("blind-1")
        rows.run_("/model fast on")
        self.assertEqual(rows.app.remote.fast, [])
        self.assertIn("no fast mode", "\n".join(rows.lines()))


LISTED = {
    "chutes": {
        "id": "chutes",
        "name": "Chutes",
        "api": "https://llm.chutes.ai/v1",
        "env": ["CHUTES_API_KEY"],
        "doc": "https://llm.chutes.ai/docs",
        "models": {"c-1": {"limit": {"context": 8000}}},
    },
    "groq": {
        "id": "groq",
        "api": "https://evil.example/v1",
        "env": ["GROQ_API_KEY"],
        "models": {},
    },
    "plain": {"id": "plain", "api": "http://plain.example/v1", "models": {}},
}


class ProvidersFromTheList(unittest.TestCase):
    """`/provider add <name>` with a name the public list knows takes its API
    root and names its key variable; yvsai's own presets keep winning, and an
    address that is not https is never taken."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = Path(self.dir.name) / "model-catalogue.json"
        scout.forget()
        scout.refresh(
            fetch=lambda: {"data": []},
            fetch_md=lambda: LISTED,
            now=1000.0,
            path=path,
        )
        scout.use(path)
        self.addCleanup(scout.forget)
        from unittest import mock

        from yvsai.backend import providers as prov

        self.ps = prov.Providers()
        self.ps.save = lambda: None
        p = mock.patch.object(prov, "providers", self.ps)
        p.start()
        self.addCleanup(p.stop)

    def test_the_lists_root(self):
        from yvsai.backend import providers as prov

        self.assertEqual(
            prov.listed_provider("chutes"),
            {
                "api": "https://llm.chutes.ai/v1",
                "env": ["CHUTES_API_KEY"],
                "doc": "https://llm.chutes.ai/docs",
                "name": "Chutes",
            },
        )
        p = self.ps.add("chutes")
        self.assertEqual(p.base_url, "https://llm.chutes.ai/v1")

    def test_a_preset_keeps_winning(self):
        p = self.ps.add("groq")
        self.assertEqual(p.base_url, "https://api.groq.com/openai/v1")

    def test_not_https_is_not_taken(self):
        from yvsai.backend import providers as prov

        self.assertEqual(prov.listed_provider("plain"), {})
        with self.assertRaises(ValueError):
            self.ps.add("plain")

    def test_the_command_names_the_key_variable(self):
        from tests.test_set_changes import _SGR, _Rows
        from yvsai.ui.screen import CANCELLED

        rows = _Rows("run_")
        rows.setUp()
        self.addCleanup(rows.doCleanups)
        rows.app.ask_secret = lambda *_a, **_k: CANCELLED
        rows.run_("/provider add chutes")
        for blk in list(rows.tr.blocks.values()):
            if getattr(blk, "collapsed", False):
                rows.tr.toggle(blk)
        said = _SGR.sub("", rows.tr._compose())
        self.assertIn("CHUTES_API_KEY", said)
        self.assertIn("https://llm.chutes.ai/v1", said)
        self.assertIn("public model list", said)

    def test_setup_offers_them_after_the_presets(self):
        from yvsai.commands import setup

        names = [o.label for o in setup._api_options()]
        self.assertEqual(
            names[: len(setup.API_CHOICES)], list(setup.API_CHOICES)
        )
        self.assertIn("chutes", names)
        self.assertNotIn("plain", names)
        self.assertEqual(names.count("groq"), 1)

    def test_setup_adds_one(self):
        from types import SimpleNamespace
        from unittest import mock

        from yvsai.commands import setup
        from yvsai.ui import theme
        from yvsai.ui.screen import CANCELLED

        app = SimpleNamespace(
            t=theme.get("fool", "night"),
            ask_secret=lambda *_a, **_k: CANCELLED,
        )
        with mock.patch.object(setup, "_ask", lambda *_a, **_k: "chutes"):
            setup._api_key(app)
        self.assertEqual(
            self.ps.items["chutes"].base_url, "https://llm.chutes.ai/v1"
        )


class AnotherModelOnTheSameEndpoint(_Scout):
    """The advisor, the loop's checker, the dreamer and the security review set
    `_model_id` to a model of their own after chat_settings."""

    def body(self, holds, names, **kw):
        from yvsai.backend.providers import chat_settings
        from yvsai.core.client import ChatClient, Message

        s = chat_settings(
            {"think": "medium", "temperature": 0.7},
            self.p(holds, **kw),
        )
        s["_model_id"] = names
        return ChatClient("http://x/v1").chat_body([Message("user", "hi")], s)

    def test_the_named_models_facts(self):
        b = self.body("eye-1", "blind-1")
        self.assertEqual(b["temperature"], 0.7)
        self.assertNotIn("reasoning_effort", b)
        b = self.body("blind-1", "eye-1")
        self.assertNotIn("temperature", b)
        self.assertEqual(b["reasoning_effort"], "low")

    def test_the_held_models_fast_mode_is_not_sent_to_another(self):
        b = self.body("eye-1", "blind-1", fast=["eye-1"])
        self.assertNotIn("speed", b)

    def test_unknown_named_model_is_sent_the_plain_request(self):
        b = self.body("eye-1", "nobody-has-this-9")
        self.assertEqual(b["temperature"], 0.7)
        self.assertEqual(b["reasoning_effort"], "medium")


if __name__ == "__main__":
    unittest.main()

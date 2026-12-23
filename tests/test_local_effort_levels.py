"""A local model is asked at a level its own template takes."""

from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai.core import reasoning as rz  # noqa: E402
from yvsai.core.client import ChatClient, Message  # noqa: E402

QWEN = ["low", "high", "xhigh"]


def props(levels=QWEN, template="{{ reasoning_effort }}"):
    return {
        "chat_template": template,
        "chat_template_caps": {"reasoning_effort_levels": levels},
    }


class TheServerSaysItsLevels(unittest.TestCase):
    def test_read_off_props(self):
        caps = rz.Caps.from_props(props())
        self.assertEqual(caps.levels, ("low", "high", "xhigh"))
        self.assertTrue(caps.effort)

    def test_a_word_this_scale_does_not_know_is_left_out(self):
        caps = rz.Caps.from_props(props(["low", "ultra", 7, "high"]))
        self.assertEqual(caps.levels, ("low", "high"))

    def test_a_server_that_says_nothing_states_nothing(self):
        for p in (
            {},
            {"chat_template": "x"},
            {"chat_template_caps": None},
            {"chat_template_caps": {"reasoning_effort_levels": "low"}},
            {"chat_template_caps": {"reasoning_effort_levels": []}},
            None,
        ):
            self.assertEqual(rz.Caps.from_props(p).levels, (), p)

    def test_the_template_is_still_read(self):
        caps = rz.Caps.from_props({"chat_template": "… enable_thinking …"})
        self.assertTrue(caps.enable_thinking)
        self.assertFalse(caps.effort)


def body(settings):
    return ChatClient("http://x/v1").chat_body(
        [Message("user", "hi")], settings
    )


class TheRequestNamesOneOfThem(unittest.TestCase):
    def test_medium_goes_out_as_the_nearest(self):
        b = body({"think": "medium", "_local_efforts": QWEN})
        self.assertEqual(b["reasoning_effort"], "low")

    def test_a_level_it_has_goes_out_as_itself(self):
        b = body({"think": "high", "_local_efforts": QWEN})
        self.assertEqual(b["reasoning_effort"], "high")

    def test_off_is_always_said(self):
        b = body({"think": "none", "_local_efforts": QWEN})
        self.assertEqual(b["reasoning_effort"], "none")

    def test_with_none_stated_the_level_is_sent_as_it_was(self):
        self.assertEqual(
            body({"think": "medium"})["reasoning_effort"], "medium"
        )

    def test_a_hosted_request_never_reads_the_local_list(self):
        # The list stays in the settings after a switch to a hosted
        # model, whose own levels are the public list's.
        b = body(
            {
                "think": "medium",
                "_local_efforts": QWEN,
                "_hosted": True,
                "_model_id": "m",
            }
        )
        self.assertEqual(b["reasoning_effort"], "medium")

    def test_it_is_never_saved(self):
        from yvsai.store import settings as S

        self.assertIn("_local_efforts", S.TRANSIENT)


class TheLoadReadsThem(unittest.TestCase):
    def app(self, p):
        return NS(_caps=None, settings={}, srv=NS(props=lambda: p))

    def test_the_probe_puts_the_list_where_a_request_reads_it(self):
        from yvsai.app import Repl

        a = self.app(props())
        caps = Repl._reasoning_caps(a)
        self.assertEqual(caps.levels, tuple(QWEN))
        self.assertEqual(a.settings["_local_efforts"], QWEN)

    def test_and_takes_the_last_models_list_away(self):
        from yvsai.app import Repl

        a = self.app({"chat_template": "plain"})
        a.settings["_local_efforts"] = QWEN
        Repl._reasoning_caps(a)
        self.assertNotIn("_local_efforts", a.settings)

    def test_a_load_asks_again_once_the_server_is_up(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl.load)
        start = src.index("self.srv.start(")
        reset = src.index("self._caps = None")
        probe = src.index("self._reasoning_caps()")
        self.assertLess(start, reset)
        self.assertLess(reset, probe)


class ThinkOffersOnlyThose(unittest.TestCase):
    def app(self, levels=QWEN, remote=None):
        caps = rz.Caps(effort=True, levels=tuple(levels))
        return NS(
            remote=remote,
            settings={"think": "medium"},
            _reasoning_caps=lambda: caps,
        )

    def test_the_local_model_in_use_has_its_levels(self):
        from yvsai.commands import config as CFG

        self.assertEqual(CFG._think_fit(self.app()), ("levels", QWEN))

    def test_nothing_stated_offers_every_level_as_before(self):
        from yvsai.commands import config as CFG

        self.assertEqual(CFG._think_fit(self.app(levels=())), ("", []))

    def test_an_app_with_no_probe_states_nothing(self):
        from yvsai.commands import config as CFG

        self.assertEqual(
            CFG._think_fit(NS(remote=None, settings={})), ("", [])
        )

    def test_a_hosted_model_is_the_public_lists(self):
        from yvsai.commands import config as CFG

        remote = NS(facts=lambda _m="": {"efforts": ["low", "max"]})
        self.assertEqual(
            CFG._think_fit(self.app(remote=remote)),
            ("levels", ["low", "max"]),
        )


if __name__ == "__main__":
    unittest.main()

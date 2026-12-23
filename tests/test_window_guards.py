"""The three places a conversation meets a window too small for it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import Message  # noqa: E402


def _big(n=400) -> list[Message]:
    return [Message("user", "x" * 4000) for _ in range(n)]


class _Bare(unittest.TestCase):
    """A Repl with only what the method under test reaches for."""

    def _repl(self, history=(), window=32768):
        from yvsai.app import Repl
        from yvsai.ui import theme

        r = object.__new__(Repl)
        r.theme = theme.get(theme.DEFAULT)  # `t` is a property over it
        r.history = list(history)
        r.effective_ctx = lambda: window
        return r


class ASwitchWarnsAndDoesNotBlock(_Bare):
    def _said(self, history, window):
        from yvsai.ui import render

        said = []
        real = render.warn
        render.warn = lambda msg, *a, **k: said.append(msg)
        try:
            self._repl(history).warn_shrink(window)
        finally:
            render.warn = real
        return " ".join(said)

    def test_it_says_so_when_it_will_not_fit(self):
        out = self._said(_big(), 32768)
        self.assertIn("32,768", out)

    def test_it_is_quiet_when_it_fits(self):
        self.assertEqual(self._said(_big(3), 200000), "")

    def test_it_is_quiet_on_an_empty_conversation(self):
        self.assertEqual(self._said([], 8192), "")

    def test_an_unknown_window_says_nothing(self):
        """A provider that publishes no window is not a small one."""
        self.assertEqual(self._said(_big(), 0), "")

    def test_it_names_the_size_of_the_conversation_too(self):
        """'too big' without a number is not something you can act on."""
        out = self._said(_big(), 32768)
        self.assertRegex(out, r"\d{2,3},\d{3} tokens")


class ResumeIsRefusedRatherThanRepaired(_Bare):
    def _resume(self, msgs, window, saved_model="deepseek:v4"):
        from yvsai.commands import session as session_cmds
        from yvsai.store import settings as store
        from yvsai.ui import render

        out = []
        r = self._repl([], window)
        r._replay = lambda _m: out.append("REPLAYED")
        r.settings = {}
        real_load = store.load_conversation
        real_list = store.list_conversations
        errs, infos = [], []
        real_e, real_i, real_ok = render.error, render.info, render.ok
        store.load_conversation = lambda _n: (msgs, {}, saved_model)
        store.list_conversations = lambda: []
        render.error = lambda m, *a, **k: errs.append(m)
        render.info = lambda m, *a, **k: infos.append(m)
        render.ok = lambda m, *a, **k: None
        try:
            session_cmds.cmd_resume(r, "something")
        finally:
            store.load_conversation = real_load
            store.list_conversations = real_list
            render.error, render.info, render.ok = real_e, real_i, real_ok
        return r, out, " ".join(errs), " ".join(infos)

    def test_a_conversation_that_does_not_fit_is_not_loaded(self):
        r, replayed, err, _info = self._resume(_big(), 32768)
        self.assertEqual(r.history, [], "it loaded a conversation that 400s")
        self.assertEqual(replayed, [])
        self.assertIn("not resumed", err)

    def test_it_says_what_it_was_written_on(self):
        """The strongest suggestion there is: it fit there."""
        _r, _p, _err, info = self._resume(_big(), 32768, "deepseek:v4-pro")
        self.assertIn("deepseek:v4-pro", info)

    def test_it_names_somewhere_the_conversation_would_fit(self):
        from yvsai.backend import providers as prov

        big = prov.Provider(
            name="openrouter",
            base_url="https://x/v1",
            models=["big/1m"],
            info={"big/1m": {"ctx": 1000000}},
        )
        prov.providers.items["openrouter"] = big
        self.addCleanup(prov.providers.items.pop, "openrouter", None)
        _r, _p, _err, info = self._resume(_big(), 32768)
        self.assertIn("/model openrouter:big/1m", info)
        self.assertIn("1,000,000", info)

    def test_with_nowhere_to_go_it_does_not_say_switch(self):
        """Naming a door that is not there is worse than saying there is none:
        the only route left is compacting, so say that."""
        _r, _p, _err, info = self._resume(_big(), 32768)
        self.assertNotIn("switch, then", info)
        self.assertIn("/new", info)

    def test_one_that_fits_is_loaded_as_before(self):
        msgs = _big(3)
        r, replayed, err, _i = self._resume(msgs, 200000)
        self.assertEqual(len(r.history), len(msgs))
        self.assertEqual(replayed, ["REPLAYED"])
        self.assertEqual(err, "")

    def test_an_unknown_window_does_not_refuse(self):
        """Unknown is not 'too small', and refusing on it would make an
        endpoint that publishes nothing unusable for resuming at all."""
        r, _p, err, _i = self._resume(_big(), 0)
        self.assertEqual(err, "")
        self.assertTrue(r.history)


if __name__ == "__main__":
    unittest.main()

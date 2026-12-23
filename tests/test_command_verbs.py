from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.ui import theme  # noqa: E402


def _register(name, **kw):
    calls = []

    @commands.command(name, kw.pop("help", "a test command"), **kw)
    def handler(app, arg=""):
        calls.append(arg)

    return calls


class _Dispatch(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.addCleanup(self._unregister)

    def _unregister(self):
        for n in list(commands._REGISTRY):
            if n.startswith("zz"):
                cmd = commands._REGISTRY.pop(n)
                if n in commands._ORDER:
                    commands._ORDER.remove(n)
                for a in cmd.aliases:
                    commands._REGISTRY.pop(a, None)

    def out(self):
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def app(self, answer="once", screen=True):
        scr = NS(ask_approval=lambda *a, **k: answer) if screen else None
        return NS(t=theme.get("fool"), screen=scr)

    def go(self, app, line):
        from yvsai import app as A

        return A.Repl.cmd(app, line)


class TheTable(_Dispatch):
    def test_help_is_generated_from_the_verbs(self):
        _register(
            "zzperms",
            help="what may run without asking",
            verbs={"forget": "drop every remembered approval"},
        )
        cmd = commands.get("zzperms")
        self.assertEqual(cmd.help, "what may run without asking · forget")
        self.assertEqual(cmd.verb_names(), ("forget",))

    def test_choices_default_to_the_verbs(self):
        # Led by the bare form, because an acting command's picker is
        # the only keyboard route to it
        # (test_palette_view.ABareActionIsARow).
        _register("zzv", verbs={"on": "switch on", "off": "switch off"})
        items = commands.get("zzv").choices(None)
        self.assertEqual([i.value for i in items], ["", "on", "off"])
        self.assertEqual(items[0].label, "/zzv")
        self.assertEqual(items[1].hint, "switch on")

    def test_usage_is_gone(self):
        with self.assertRaises(TypeError):
            commands.command("zzu", "x", usage="/zzu")(
                lambda app, arg="": None
            )


class Dispatching(_Dispatch):
    def test_an_unknown_verb_is_one_error_for_every_command(self):
        calls = _register("zzmc", verbs={"on": "", "off": "", "reload": ""})
        self.go(self.app(), "/zzmc onn")
        self.assertEqual(calls, [])
        out = self.out()
        self.assertIn("✗", out)
        self.assertIn("onn: not a verb", out)
        self.assertIn("/zzmc on", out)

    def test_an_alias_reaches_the_handler_canonical(self):
        calls = _register(
            "zzrm",
            verbs={"rm": "remove one"},
            verb_aliases={"rm": ("remove", "del")},
        )
        self.go(self.app(), "/zzrm remove thing")
        self.assertEqual(calls, ["rm thing"])

    def test_free_text_is_never_a_verb_error(self):
        calls = _register("zzgoal", verbs={"clear": "drop it"}, free=True)
        self.go(self.app(), "/zzgoal ship the thing")
        self.assertEqual(calls, ["ship the thing"])

    def test_bare_form_runs(self):
        calls = _register("zzbare", verbs={"forget": ""})
        self.go(self.app(), "/zzbare")
        self.assertEqual(calls, [""])


class Confirming(_Dispatch):
    def test_a_confirm_verb_asks_and_a_no_does_nothing(self):
        calls = _register(
            "zzc", verbs={"forget": "all of it"}, confirm={"forget"}
        )
        self.go(self.app(answer="deny"), "/zzc forget")
        self.assertEqual(calls, [])
        self.assertIn("not done", self.out())

    def test_unanswered_is_a_no(self):
        from yvsai.tools.permissions import UNANSWERED

        calls = _register("zzc2", verbs={"forget": ""}, confirm={"forget"})
        self.go(self.app(answer=UNANSWERED), "/zzc2 forget")
        self.assertEqual(calls, [])

    def test_headless_refuses(self):
        calls = _register("zzc3", verbs={"forget": ""}, confirm={"forget"})
        self.go(self.app(screen=False), "/zzc3 forget")
        self.assertEqual(calls, [])
        self.assertIn("not done", self.out())

    def test_a_yes_runs_it_once(self):
        asked = []

        def ask(what, why, *a, **k):
            asked.append((what, why))
            return "once"

        app = NS(t=theme.get("fool"), screen=NS(ask_approval=ask))
        calls = _register(
            "zzc4", verbs={"forget": "drop every approval"}, confirm={"forget"}
        )
        self.go(app, "/zzc4 forget")
        self.assertEqual(calls, ["forget"])
        self.assertEqual(asked[0][0], "/zzc4 forget")
        self.assertIn("drop every approval", asked[0][1])

    def test_other_verbs_do_not_ask(self):
        asked = []
        app = NS(
            t=theme.get("fool"),
            screen=NS(ask_approval=lambda *a, **k: asked.append(a) or "once"),
        )
        calls = _register(
            "zzc5", verbs={"forget": "", "show": ""}, confirm={"forget"}
        )
        self.go(app, "/zzc5 show")
        self.assertEqual(calls, ["show"])
        self.assertEqual(asked, [])


class Flags(_Dispatch):
    def test_view_and_live_are_recorded(self):
        _register("zzf", verbs={"x": ""}, view=True, live=True)
        cmd = commands.get("zzf")
        self.assertTrue(cmd.view)
        self.assertTrue(cmd.live)


if __name__ == "__main__":
    unittest.main()

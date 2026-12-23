from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Cmd(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")

    def out(self) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def app(self, **kw):
        base = dict(
            t=self.t,
            screen=None,
            settings={"think": "off"},
            _scope="test-scope",
            _goal_scope=lambda: "session/test",
            remote=None,
            model="",
            client=None,
            pages_mem=None,
            pending_images=[],
            image_refusal=lambda: "",
            _submit=lambda *a, **k: None,
        )
        base.update(kw)
        return NS(**base)


class GoalShow(_Cmd):
    def test_show_shows_and_does_not_set(self):
        from yvsai.commands.goal import cmd_goal
        from yvsai.store import goals

        app = self.app()
        goals.set_goal(app._goal_scope(), "ship the thing", by="user")
        self.addCleanup(goals.clear, app._goal_scope())
        cmd_goal(app, "show")
        self.assertEqual(
            goals.current(app._goal_scope()).text, "ship the thing"
        )
        self.assertIn("ship the thing", self.out())


class NoReceiptForNothing(_Cmd):
    def test_provider_rm_of_a_missing_name_is_an_error(self):
        from yvsai.commands.model import cmd_provider

        cmd_provider(self.app(), "rm no-such-provider-xyz")
        self.assertNotIn("removed", self.out())
        self.assertIn("no provider", self.out())

    def test_lessons_approve_of_a_missing_id_is_an_error(self):
        from yvsai.commands.learning import cmd_lessons

        cmd_lessons(self.app(), "approve 999999")
        self.assertNotIn("pinned", self.out())
        self.assertIn("no such lesson", self.out())


class TyposAreErrors(_Cmd):
    def test_think_typo_changes_nothing(self):
        from yvsai.commands.config import cmd_think

        app = self.app(_reasoning_caps=lambda: NS(describe=lambda: "x"))
        cmd_think(app, "hihg")
        self.assertEqual(app.settings["think"], "off")
        # The scale opens at `none` now; `off` is a settable alias of
        # it.
        self.assertIn("none minimal low medium high xhigh max", self.out())
        self.assertIn("✗", self.out())

    def test_preset_typo_is_an_error(self):
        from yvsai.commands.config import cmd_preset

        cmd_preset(self.app(), "codign")
        self.assertIn("✗", self.out())
        self.assertIn("coding", self.out())

    def test_advisor_typo_is_an_error(self):
        from yvsai.commands.advisor import cmd_advisor

        cmd_advisor(self.app(), "onn")
        self.assertIn("✗", self.out())
        self.assertNotIn("advisor: off", self.out())

    def test_server_unknown_verb_is_an_error(self):
        from yvsai.commands.model import cmd_server

        srv = NS(
            state=NS(
                running=False,
                port=8080,
                pid=None,
                config_note="",
                port_note="",
                port_holder="",
            ),
            logfile="/tmp/x.log",
        )
        cmd_server(self.app(srv=srv), "statsu")
        self.assertIn("✗", self.out())
        self.assertNotIn("running=", self.out())

    def test_init_unknown_flag_is_an_error(self):
        from yvsai.commands.project import cmd_init

        cmd_init(self.app(), "forceps")
        self.assertIn("✗", self.out())
        self.assertIn("--force", self.out())


class SilentCommandsSpeak(_Cmd):
    def test_restart_without_a_model_says_so(self):
        from yvsai.commands.model import cmd_restart

        cmd_restart(self.app(model=""), "")
        self.assertIn("no local model", self.out())

    def test_bench_refuses_a_hosted_provider(self):
        from yvsai.commands.model import bench

        app = self.app(client=object(), remote=NS(name="stub"), _activity=None)
        bench(app, "")
        self.assertIn("local", self.out())
        self.assertNotIn("run 1", self.out())

    def test_img_bare_prints_usage(self):
        from yvsai.commands.session import cmd_img

        cmd_img(self.app(), "")
        self.assertIn("usage: /img", self.out())

    def test_remember_fallback_confirms(self):
        from yvsai.commands.learning import cmd_remember
        from yvsai.store import lessons

        self.addCleanup(setattr, lessons, "store", lessons.store)
        lessons.store = NS(remember=lambda text, scope="": NS(id=1))
        cmd_remember(self.app(), "tests run with make test")
        self.assertIn("remembered", self.out())


class ResumeOutOfRange(_Cmd):
    def test_index_past_the_end_names_the_count(self):
        from yvsai.commands.session import cmd_resume

        cmd_resume(self.app(), "99")
        out = self.out()
        self.assertNotIn("list index out of range", out)
        self.assertIn("no conversation 99", out)


class HelpKeysAreCurrent(unittest.TestCase):
    def test_ctrl_p_is_described_as_params(self):
        from yvsai.commands.system import HELP_KEYS

        text = " ".join(HELP_KEYS)
        self.assertNotIn("toggles the panel", text)
        self.assertIn("Ctrl+P", text)


if __name__ == "__main__":
    unittest.main()

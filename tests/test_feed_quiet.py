"""Two commands that wrote into the transcript when they meant not to."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Sink(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")

    def out(self) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())


class QqIsQuiet(_Sink):
    def test_the_typed_line_is_not_echoed(self):
        from yvsai.app import Repl

        started = []
        app = NS(
            t=self.t,
            timestamps=False,
            _qq=lambda arg: started.append(arg),
            _last_activity=0.0,
        )
        import threading

        Repl._submit(app, "/qq hi there")
        for th in threading.enumerate():
            if th is not threading.current_thread() and th.daemon:
                th.join(timeout=2)
        self.assertEqual(started, ["hi there"])
        self.assertNotIn("hi there", self.out())

    def test_bare_qq_reaches_the_command_that_opens_the_field(self):
        """Bare `/qq` went straight to `_qq("")`, the last answer, so the
        question field the picker pass gave it never opened in a real terminal.
        """
        from unittest import mock

        from yvsai.app import Repl
        from yvsai.commands import session as S

        seen = []
        app = NS(
            t=self.t,
            timestamps=False,
            _qq=lambda arg: seen.append(("qq", arg)),
            _last_activity=0.0,
        )
        with mock.patch.object(
            S, "cmd_qq", lambda a, arg="": seen.append(("cmd", arg))
        ):
            import yvsai.commands as C

            with mock.patch.object(
                C.get("qq"), "handler", lambda a, arg="": S.cmd_qq(a, arg)
            ):
                Repl._submit(app, "/qq")
        self.assertEqual(seen, [("cmd", "")])

    def test_the_panel_leads_with_the_question(self):
        from yvsai.app import Repl

        import types

        shown = []
        side = NS(stream_chat=lambda *a, **k: ("forty-two", None, []))
        app = NS(
            t=self.t,
            settings={},
            remote=None,
            _side_client=lambda: side,
            _qq_messages=lambda q, *a: [],
            _qq_head=lambda: {"system": "", "tools": None, "settings": {}},
            _interrupt=NS(is_set=lambda: False),
            screen=NS(
                show_aside=lambda title, text, **k: shown.append((title, text))
            ),
        )
        # The rest of /qq as the Repl has it: its constants and the
        # helper that puts the answer up.
        for k, v in vars(Repl).items():
            if k.startswith("QQ_"):
                setattr(app, k, v)
        app._qq_show = types.MethodType(Repl._qq_show, app)
        Repl._qq(app, "what is six by nine")
        # A panel saying it is answering, then the answer.
        self.assertEqual(len(shown), 2)
        self.assertIn("answering", shown[0][1])
        title, text = shown[-1]
        self.assertTrue(text.startswith("❯ what is six by nine"), text)
        self.assertIn("forty-two", text)
        self.assertEqual(self.out().strip(), "")


class InitIsQuiet(_Sink):
    def test_init_submits_its_brief_unechoed(self):
        import os
        import tempfile

        from yvsai.commands import load
        from yvsai.commands.project import cmd_init
        from yvsai.core import projectdoc

        load()
        sent = []
        app = NS(
            t=self.t,
            screen=None,
            _submit=lambda text, **kw: sent.append((text, kw)),
        )
        with tempfile.TemporaryDirectory() as d:
            was = os.getcwd()
            os.chdir(d)
            projectdoc.refresh()
            try:
                cmd_init(app, "")
            finally:
                os.chdir(was)
                projectdoc.refresh()
        self.assertEqual(len(sent), 1)
        text, kw = sent[0]
        self.assertIn("AGENTS.md", text)
        self.assertEqual(kw.get("echo"), False)

    def test_an_unechoed_text_is_drawn_never_and_forgotten_once(self):
        from yvsai.app import Repl

        app = NS(t=self.t, timestamps=False, _unechoed={"the brief"})
        Repl._echo_user(app, "the brief")
        self.assertNotIn("the brief", self.out())
        self.assertEqual(app._unechoed, set())
        Repl._echo_user(app, "hello")
        self.assertIn("hello", self.out())


if __name__ == "__main__":
    unittest.main()

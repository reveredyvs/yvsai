"""`/agent <type> <what to do>`: the user starts a subagent by its type."""

from __future__ import annotations

import inspect
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai.core import harness


def _app():
    sent = []
    app = NS(
        t=None,
        _agent_asks={},
        _submit=lambda text, telegram=False, echo=True: sent.append(
            (text, echo)
        ),
    )
    return app, sent


class TheCommand(unittest.TestCase):
    def run_cmd(self, arg):
        from yvsai.commands import agents as cmd

        app, sent = _app()
        said = []
        with (
            mock.patch.object(
                cmd.render, "error", lambda m, t: said.append(("e", m))
            ),
            mock.patch.object(
                cmd.render, "warn", lambda m, t: said.append(("w", m))
            ),
            mock.patch.object(cmd.render, "info", lambda *a, **k: None),
        ):
            cmd.cmd_agent(app, arg)
        return app, sent, said

    def test_a_type_and_a_task_go_to_the_model_as_the_persons_words(self):
        app, sent, said = self.run_cmd("reviewer check the auth change")
        self.assertEqual(sent, [("check the auth change", False)])
        self.assertEqual(
            app._agent_asks, {"check the auth change": "reviewer"}
        )
        self.assertEqual(said, [])

    def test_no_task_is_asked_for_and_nothing_is_sent(self):
        app, sent, said = self.run_cmd("reviewer")
        self.assertEqual(sent, [])
        self.assertTrue(said)
        self.assertIn("/agent reviewer", said[0][1])

    def test_an_unknown_type_names_the_types(self):
        app, sent, said = self.run_cmd("revewer check it")
        self.assertEqual(sent, [])
        self.assertEqual(said[0][0], "e")
        self.assertIn("reviewer", said[0][1])

    def test_bare_names_the_types(self):
        app, sent, said = self.run_cmd("")
        self.assertEqual(sent, [])
        self.assertIn("explorer", said[0][1])

    def test_it_is_registered_with_a_row_per_type(self):
        from yvsai import commands

        commands.load()
        c = commands.get("agent")
        self.assertIsNotNone(c)
        rows = c.choices(None)
        names = {getattr(r, "value", None) or r.label for r in rows}
        for t in ("general", "explorer", "reviewer", "researcher"):
            self.assertIn(t, names)
        self.assertTrue(all(getattr(r, "prompt", "") for r in rows))

    def test_the_line_is_not_told_twice(self):
        from yvsai.app import Repl

        self.assertIn("agent", Repl._UNTOLD_COMMANDS)


class TheNote(unittest.TestCase):
    def test_it_asks_for_the_spawn_of_that_type(self):
        note = harness.agent_asked_note("reviewer")
        self.assertIn("system_note", note)
        self.assertIn("subagent_spawn", note)
        self.assertIn('"reviewer"', note)
        self.assertIn("/agent", note)

    def test_it_is_this_programs_container(self):
        note = harness.agent_asked_note("reviewer")
        self.assertTrue(note.startswith("<system_note_"))
        self.assertIn('kind="agent_asked"', note)


class TheTurn(unittest.TestCase):
    def test_the_note_is_remembered_ahead_of_the_line_once(self):
        from yvsai.core.session import Session

        kept = []
        s = NS(_agent_asked="reviewer", _remember_turn=kept.append)
        Session._agent_ask_context(s)
        self.assertEqual(len(kept), 1)
        self.assertIn("reviewer", kept[0].content)
        self.assertEqual(s._agent_asked, "")
        Session._agent_ask_context(s)
        self.assertEqual(len(kept), 1)

    def test_send_asks_it_before_the_persons_message(self):
        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertLess(
            src.index("self._agent_ask_context()"),
            src.index('self._remember_turn(Message("user", content))'),
        )

    def test_the_line_takes_its_ask(self):
        from yvsai.app import Repl

        self.assertIn("_agent_asks", inspect.getsource(Repl._send_line))


if __name__ == "__main__":
    unittest.main()

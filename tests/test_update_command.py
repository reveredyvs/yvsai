"""`/update`: `yvsai update` from inside the app. The look is asked on the spot
and said as a rail row. `update.run` is stood in, so nothing here reaches npm.
"""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from yvsai import __version__, app as app_mod, commands
from yvsai.core import update
from yvsai.ui import render

commands.load()
Repl = app_mod.Repl


class Rig:
    def __init__(self, looked, installed=None):
        self.looked = looked
        self.installed = installed
        self.calls = []
        self.rows = []
        self.told = []
        self.done = threading.Event()
        self.app = SimpleNamespace(t=None)
        self.app._tell_update = self.tell

    def tell(self, out, asked=False):
        self.told.append((out, asked))
        self.done.set()

    def run(self, mode, have, **kw):
        self.calls.append((mode, kw.get("force")))
        return self.installed if mode == "auto" else self.looked

    def type(self, arg=""):
        with (
            mock.patch.object(update, "run", self.run),
            mock.patch.object(
                render,
                "notice_row",
                lambda verb, text, t, **kw: self.rows.append((verb, text)),
            ),
        ):
            commands.get("update").handler(self.app, arg)
            if self.installed is not None:
                self.done.wait(5)
        return self


class TheCommand(unittest.TestCase):
    def test_it_is_registered_with_check(self):
        c = commands.get("update")
        self.assertIsNotNone(c)
        self.assertIn("check", c.verbs)

    def test_check_says_and_installs_nothing(self):
        r = Rig(update.Outcome("available", "9.9.9", "npm i -g yvsagent"))
        r.type("check")
        self.assertEqual(r.calls, [("notify", True)])
        self.assertEqual(len(r.rows), 1)
        self.assertIn("9.9.9 is out", r.rows[0][1])
        self.assertEqual(r.told, [])

    def test_bare_installs_on_a_thread_and_tells_the_answer(self):
        r = Rig(
            update.Outcome("available", "9.9.9", "npm i -g yvsagent"),
            update.Outcome("installed", "9.9.9"),
        )
        r.type()
        self.assertEqual(r.calls, [("notify", True), ("auto", True)])
        self.assertIn("installing", r.rows[0][1])
        self.assertIn(f"{__version__} → 9.9.9", r.rows[0][1])
        self.assertEqual(
            r.told, [(update.Outcome("installed", "9.9.9"), True)]
        )

    def test_what_it_cannot_install_is_said_and_nothing_starts(self):
        for looked in (
            update.Outcome("current", __version__),
            update.Outcome("not-npm"),
            update.Outcome("unreachable"),
            update.Outcome("available", "9.9.9", "sudo npm i -g yvsagent"),
        ):
            r = Rig(looked)
            r.type()
            self.assertEqual(r.calls, [("notify", True)], looked)
            self.assertEqual(r.told, [], looked)
            self.assertEqual(len(r.rows), 1, looked)
        self.assertIn("sudo npm i -g yvsagent", r.rows[0][1])

    def test_the_model_is_never_told(self):
        self.assertIn("update", Repl._UNTOLD_COMMANDS)


class AskedIsAlwaysSaid(unittest.TestCase):
    def test_a_typed_answer_is_said_again(self):
        fake = SimpleNamespace(screen=None, _update_rows=[])
        out = update.Outcome("installed", "9.9.9")
        Repl._tell_update(fake, out)
        Repl._tell_update(fake, out)
        self.assertEqual(len(fake._update_rows), 1)
        Repl._tell_update(fake, out, asked=True)
        self.assertEqual(len(fake._update_rows), 2)


if __name__ == "__main__":
    unittest.main()

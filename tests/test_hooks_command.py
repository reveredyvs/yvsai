"""`/hooks`: see what is bound, and fire one by hand."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.commands import _REGISTRY  # noqa: E402
from yvsai.core import hooks  # noqa: E402


class _App:
    """Enough of a Repl for the command, and nothing else."""

    def __init__(self):
        from yvsai.ui import theme

        self.t = theme.get("fool")
        self.settings = {}
        self._hooks = dict(hooks.DEFAULT_HOOKS)
        self._can_play = True
        self.fired = []
        self.panels = []

    def _hook(self, event, **fields):
        self.fired.append(event)
        return None


class TheCommandIsRegistered(unittest.TestCase):
    def test_it_is_in_the_registry(self):
        commands.load()
        self.assertIn("hooks", _REGISTRY)

    def test_the_registry_holds_the_handler_and_not_a_helper(self):
        # A helper defined above a handler lands inside its decorator
        # and dispatch then calls that helper as (app, arg).
        commands.load()
        fn = _REGISTRY["hooks"].handler
        self.assertEqual(fn.__name__, "cmd_hooks")


class Listing(unittest.TestCase):
    def run_it(self, arg=""):
        commands.load()
        app = _App()
        rows = []
        import yvsai.commands as C

        real, C.show_panel = (
            C.show_panel,
            (lambda a, title, lines, **kw: rows.append((title, list(lines)))),
        )
        try:
            _REGISTRY["hooks"].handler(app, arg)
        finally:
            C.show_panel = real
        return app, rows

    def test_bare_shows_every_event(self):
        _, rows = self.run_it()
        body = "\n".join(rows[0][1])
        for event in hooks.EVENTS:
            self.assertIn(event, body)

    def test_it_says_what_is_bound_to_each(self):
        _, rows = self.run_it()
        body = "\n".join(rows[0][1])
        self.assertIn("settle", body)

    def test_bare_does_not_fire_anything(self):
        app, _ = self.run_it()
        self.assertEqual(app.fired, [])


class FiringByHand(unittest.TestCase):
    def fire(self, arg):
        commands.load()
        app = _App()
        import yvsai.commands as C

        real, C.show_panel = C.show_panel, (lambda *a, **kw: None)
        try:
            _REGISTRY["hooks"].handler(app, arg)
        finally:
            C.show_panel = real
        return app

    def test_test_fires_the_named_event(self):
        app = self.fire("test approval")
        self.assertEqual(app.fired, ["approval"])

    def test_test_with_no_event_fires_nothing(self):
        app = self.fire("test")
        self.assertEqual(app.fired, [])

    def test_an_unknown_event_fires_nothing(self):
        app = self.fire("test on_tuesday")
        self.assertEqual(app.fired, [])


class Reloading(unittest.TestCase):
    def test_reload_rereads_the_file(self):
        import json
        import tempfile

        from yvsai import paths

        commands.load()
        app = _App()
        app._hooks = {}
        d = Path(tempfile.mkdtemp())
        (d / "hooks.json").write_text(json.dumps({"ask": []}))
        real, paths.hooks_file = paths.hooks_file, lambda: d / "hooks.json"
        import yvsai.commands as C

        panel, C.show_panel = C.show_panel, (lambda *a, **kw: None)
        try:
            _REGISTRY["hooks"].handler(app, "reload")
        finally:
            paths.hooks_file = real
            C.show_panel = panel
        self.assertEqual(app._hooks["ask"], [])
        self.assertEqual(
            app._hooks["turn_end"], hooks.DEFAULT_HOOKS["turn_end"]
        )


if __name__ == "__main__":
    unittest.main()

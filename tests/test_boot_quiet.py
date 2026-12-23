"""Nothing is printed above the banner."""

from __future__ import annotations

import io
import re
import unittest

from yvsai.backend import providers as prov
from yvsai.core import subscription, trace
from yvsai.core.session import Session
from yvsai.ui import render

URL = "http://127.0.0.1:9/v1"


class NothingAboveTheBanner(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)
        items, active = dict(prov.providers.items), prov.providers.active

        def put_back():
            prov.providers.items.clear()
            prov.providers.items.update(items)
            prov.providers.active = active
            prov.providers.save()

        self.addCleanup(put_back)
        self.p = prov.Provider(
            name="quiet-stub",
            base_url=URL,
            model="m1",
            subscription_url=URL,
        )
        prov.providers.items[self.p.name] = self.p
        was = subscription.state
        self.addCleanup(setattr, subscription, "state", was)
        subscription.state = lambda base="": subscription.State(
            running=True, ours=False
        )
        self.events = []
        was_event = trace.event
        self.addCleanup(setattr, trace, "event", was_event)
        trace.event = lambda kind, **kw: self.events.append((kind, kw))

    def session(self, booting: bool) -> Session:
        s = Session()
        s._booting = booting
        s.warn_shrink = lambda window: None
        s.srv.stop = lambda: False
        s.srv.health = lambda timeout=1.0: True
        self.out.seek(0)
        self.out.truncate()
        return s

    def said(self) -> str:
        plain = re.sub(r"\033\[[0-9;]*m", "", self.out.getvalue())
        return re.sub(r"\s+", " ", plain)

    def test_at_boot_the_switch_says_nothing(self):
        s = self.session(booting=True)
        self.assertIs(s.activate_provider(self.p), True)
        self.assertNotIn("already running on this address", self.said())
        self.assertNotIn("holding VRAM", self.said())
        self.assertEqual(self.said().strip(), "")
        # Kept on record, where nobody has to read it at startup.
        noted = [
            kw.get("text", "") for k, kw in self.events if k == "boot_note"
        ]
        self.assertTrue(any("already running" in n for n in noted), noted)
        self.assertTrue(any("holding VRAM" in n for n in noted), noted)

    def test_typed_the_switch_still_explains_itself(self):
        s = self.session(booting=False)
        self.assertIs(s.activate_provider(self.p), True)
        self.assertIn("already running on this address", self.said())
        self.assertIn("holding VRAM", self.said())


class WhatBootMustSayIsSaidBelowIt(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)
        self.events = []
        was_event = trace.event
        self.addCleanup(setattr, trace, "event", was_event)
        trace.event = lambda kind, **kw: self.events.append((kind, kw))

    def test_a_held_line_waits_while_booting(self):
        s = Session()
        self.out.seek(0)
        self.out.truncate()
        s._booting = True
        s._boot_say(render.warn, "settings: dropped a value", held=True)
        self.assertEqual(self.out.getvalue(), "")
        self.assertEqual(
            s._boot_held, [(render.warn, "settings: dropped a value")]
        )

    def test_a_held_line_is_said_at_once_when_not_booting(self):
        s = Session()
        self.out.seek(0)
        self.out.truncate()
        s._booting = False
        s._boot_say(render.warn, "settings: dropped a value", held=True)
        self.assertIn("settings: dropped a value", self.out.getvalue())
        self.assertFalse(getattr(s, "_boot_held", []))

    def test_the_banner_says_what_was_held_under_its_box(self):
        from rich.console import Console

        from yvsai.app import Repl
        from yvsai.ui import theme

        class Stub:
            t = theme.get("fool")
            settings = {"temperature": 0.7}
            models: list = []
            pages_mem = None
            model = None
            remote = None
            _scope = "s"
            _session_id = None
            _gpu_line = ""
            _booting = True

        app = Stub()
        app._boot_held = [(render.warn, "hooks.json could not be read")]
        buf = io.StringIO()
        prev_console, prev_hook = render.console(), render._width_hook
        render._console = Console(file=buf, width=120, force_terminal=False)
        render.set_width_hook(lambda: 122)
        try:
            Repl.paint_banner(app)
        finally:
            render._console = prev_console
            render.set_width_hook(prev_hook)
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        said = [i for i, ln in enumerate(lines) if "hooks.json" in ln]
        self.assertEqual(len(said), 1, lines)
        self.assertGreaterEqual(said[0], 3, lines)
        self.assertIn("yvsai", lines[0])
        self.assertEqual(app._boot_held, [])


@unittest.skipUnless(
    __import__("importlib").util.find_spec("pyte"), "pyte is a dev extra"
)
class ARealBootPutsTheCapFirst(unittest.TestCase):
    """The real binary under a pty, with a hooks file it cannot read: the cap
    is row 0 and the warning sits under the box."""

    def test_the_cap_is_the_first_row(self):
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from pty_screen import Driver

        d = Driver(cols=110, rows=50)
        Path(d.home, "hooks.json").write_text("{not json")
        with d:
            d._pump(1.5)
            rows = d.snap()
        self.assertTrue(rows[0].startswith("◤"), rows[:3])
        bottom = next(i for i, r in enumerate(rows) if r.startswith("◣"))
        under = rows[bottom + 1 : bottom + 6]
        self.assertTrue(
            any("hooks.json could not be read" in r for r in under), under
        )


if __name__ == "__main__":
    unittest.main()

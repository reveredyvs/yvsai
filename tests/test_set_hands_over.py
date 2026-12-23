"""`/set` puts a setting another command owns in force through that command."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import commands
from yvsai.core.params import defaults
from yvsai.store import lessons
from yvsai.tools import permissions
from yvsai.tools.registry import registry
from yvsai.ui import render, theme

commands.load()


class _Set(unittest.TestCase):
    def setUp(self):
        self.app = NS(settings=dict(defaults()), t=theme.get("fool", "night"))
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        p = mock.patch(
            "yvsai.store.settings.save_settings", lambda *_a, **_k: None
        )
        p.start()
        self.addCleanup(p.stop)
        a = permissions.approvals
        was = (a.session_mode, a.session_yolo)
        self.addCleanup(
            lambda: (
                setattr(a, "session_mode", was[0]),
                setattr(a, "session_yolo", was[1]),
            )
        )
        mode = lessons.store.mode
        self.addCleanup(setattr, lessons.store, "mode", mode)
        tools = dict(registry.tools)

        def put_back():
            registry.tools.clear()
            registry.tools.update(tools)

        self.addCleanup(put_back)

    def set(self, line: str) -> None:
        commands.get("set").handler(self.app, line)


class TheAdvisor(_Set):
    def test_off_takes_the_tool_away_and_on_puts_it_back(self):
        self.set("advisor_enabled off")
        self.assertFalse(self.app.settings["advisor_enabled"])
        self.assertNotIn("advisor", registry.tools)
        self.set("advisor_enabled on")
        self.assertTrue(self.app.settings["advisor_enabled"])
        self.assertIn("advisor", registry.tools)


class TheMode(_Set):
    def test_the_session_runs_under_the_mode_set(self):
        permissions.approvals.session_mode = "yolo"
        permissions.approvals.session_yolo = True
        self.set("permission_mode plan")
        self.assertEqual(permissions.approvals.session_mode, "plan")
        self.assertFalse(permissions.approvals.session_yolo)
        self.assertEqual(self.app.settings["permission_mode"], "plan")

    def test_a_mode_that_is_not_one_changes_nothing(self):
        permissions.approvals.session_mode = "manual"
        self.set("permission_mode auto")
        self.assertEqual(permissions.approvals.session_mode, "manual")
        self.assertIn("must be one of", self.out.getvalue())


class TheLearning(_Set):
    def test_the_store_learns_the_way_the_setting_says(self):
        lessons.store.mode = "on"
        self.set("auto_learn ask")
        self.assertEqual(lessons.store.mode, "ask")
        self.assertEqual(self.app.settings["auto_learn"], "ask")


class AnEmptyText(_Set):
    def test_two_quotes_empty_a_text_parameter(self):
        self.app.settings["sandbox_read"] = "/etc /opt"
        with mock.patch("yvsai.core.sandbox.configure"):
            self.set('sandbox_read ""')
        self.assertEqual(self.app.settings["sandbox_read"], "")

    def test_and_are_refused_for_a_number(self):
        self.set('temperature ""')
        self.assertEqual(self.app.settings["temperature"], 0.6)

    def test_a_bare_name_is_still_a_usage_error(self):
        self.set("sandbox_read")
        self.assertIn("usage", self.out.getvalue())


if __name__ == "__main__":
    unittest.main()

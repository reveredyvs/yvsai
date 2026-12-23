"""The screen tools at the dispatch door's sandbox check."""

from __future__ import annotations

import tempfile
import unittest
from unittest import mock

from tests import replhooks
from yvsai.core import backend, sandbox
from yvsai.tools import permissions
from yvsai.tools import screen as screen_tools
from yvsai.tools.builtin import WriteFile
from yvsai.tools.registry import Registry

_MODES = ("workspace", "readonly")


class _Door(unittest.TestCase):
    def setUp(self):
        self.addCleanup(sandbox.configure, "off", "")
        self.reg = Registry()
        self.reg.tools_enabled = True
        for tool in (
            screen_tools.ScreenAct(),
            screen_tools.ScreenLook(),
            WriteFile(),
        ):
            self.reg.add_tool(tool)
        # The tool's own first answer, and one that touches no screen.
        p = mock.patch.object(backend, "is_local", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def dispatch(self, mode, name, args):
        sandbox.configure(mode, "")
        return self.reg.dispatch(name, args)


class AKeystrokeIsNotAPath(_Door):
    def test_the_slash_key_reaches_the_tool(self):
        for mode in _MODES:
            with self.subTest(mode=mode):
                out = self.dispatch(
                    mode, "screen_act", {"act": "key", "key": "/"}
                )
                self.assertEqual(out, screen_tools._REMOTE)

    def test_the_tilde_key_reaches_the_tool(self):
        for mode in _MODES:
            with self.subTest(mode=mode):
                out = self.dispatch(
                    mode, "screen_act", {"act": "key", "key": "~"}
                )
                self.assertEqual(out, screen_tools._REMOTE)

    def test_a_window_title_that_looks_like_a_path_reaches_the_look(self):
        for mode in _MODES:
            for title in ("/", "~", "/usr/share"):
                with self.subTest(mode=mode, title=title):
                    out = self.dispatch(mode, "screen_look", {"window": title})
                    self.assertEqual(out, screen_tools._REMOTE)


class TheDoorStillReadsPaths(_Door):
    """Controls: the set loosens the path reading for the two tools and nothing
    else."""

    def test_write_file_to_the_root_is_still_refused(self):
        for mode in _MODES:
            with self.subTest(mode=mode):
                out = self.dispatch(
                    mode, "write_file", {"path": "/", "content": "x"}
                )
                self.assertTrue(
                    out.startswith("BLOCKED: the sandbox does not allow"),
                    out,
                )

    def test_screen_open_is_not_in_the_set(self):
        self.assertNotIn("screen_open", permissions._NO_FILES)
        # And its path-shaped arguments are still read: a key that is
        # not content, standing for one added later.
        work = tempfile.mkdtemp()
        sandbox.configure("readonly", "")
        self.assertTrue(
            permissions.sandbox_refusal(
                "screen_open", {"where": "/tmp"}, cwd=work
            )
        )


class PunctuationIsNamedAsTheToolTakesIt(unittest.TestCase):
    """The `key` description names punctuation by its X name, and every name it
    prints is one the X layer resolves."""

    NAMES = ("slash", "minus", "period")

    def description(self):
        return screen_tools.ScreenAct.parameters["properties"]["key"][
            "description"
        ]

    def test_the_description_names_them(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                self.assertIn(name, self.description())

    def test_each_name_is_a_key_the_tool_accepts(self):
        from yvsai.core.screen import x11

        try:
            lib = x11._x11()
        except x11.Missing as e:
            self.skipTest(f"no libX11 here: {e}")
        for name in self.NAMES:
            with self.subTest(name=name):
                self.assertTrue(lib.XStringToKeysym(name.encode()))
        # Control: the character itself is no key name, which is why
        # the description has to say so.
        self.assertFalse(lib.XStringToKeysym(b"/"))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()

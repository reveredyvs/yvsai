"""Every registered command must be callable the way the dispatcher calls it."""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai import commands  # noqa: E402

commands.load()


def _registry():
    for attr in ("_REGISTRY", "REGISTRY"):
        if hasattr(commands, attr):
            return getattr(commands, attr)
    raise AssertionError("no command registry found")


class EveryCommandTakesAppAndArg(unittest.TestCase):
    def setUp(self):
        self.cmds = _registry()

    def test_there_are_commands(self):
        self.assertGreater(len(self.cmds), 10)

    def test_each_accepts_the_two_arguments_the_dispatcher_passes(self):
        """cmd(app, arg) is how every one of them is invoked."""
        for name, cmd in sorted(self.cmds.items()):
            with self.subTest(command=name):
                sig = inspect.signature(cmd.handler)
                try:
                    sig.bind(object(), "some argument")
                except TypeError as e:
                    self.fail(f"/{name} -> {cmd.handler.__name__}: {e}")

    def test_each_also_works_with_no_argument(self):
        for name, cmd in sorted(self.cmds.items()):
            with self.subTest(command=name):
                try:
                    inspect.signature(cmd.handler).bind(object())
                except TypeError as e:
                    self.fail(f"/{name} with no argument: {e}")

    def test_none_is_registered_to_a_private_helper(self):
        """The exact failure: a helper written above the decorator takes it."""
        for name, cmd in sorted(self.cmds.items()):
            with self.subTest(command=name):
                self.assertFalse(
                    cmd.handler.__name__.startswith("_"),
                    f"/{name} is wired to {cmd.handler.__name__}",
                )

    def test_context_specifically(self):
        self.assertEqual(self.cmds["context"].handler.__name__, "cmd_context")


if __name__ == "__main__":
    unittest.main()

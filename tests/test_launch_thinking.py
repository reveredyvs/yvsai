"""The thinking dial reaches the server it is a dial for."""

from __future__ import annotations

import unittest

from yvsai.backend.server import build_argv


class _Model:
    """The two attributes build_argv reads."""

    name = "m"
    path = "/models/m.gguf"
    mmproj = ""


def _argv(settings: dict) -> str:
    return " ".join(build_argv(_Model(), dict(settings)))


OFF = '{"enable_thinking":false}'


class ThinkingOffStillSaysSo(unittest.TestCase):
    """The control."""

    def test_off_disables_it_in_the_template(self):
        self.assertIn(OFF, _argv({"think": "off"}))

    def test_the_default_is_off(self):
        """No think key at all is the same as off."""
        self.assertIn(OFF, _argv({}))


class ThinkingOnDoesNotDisableItself(unittest.TestCase):
    def test_a_named_level_leaves_thinking_enabled(self):
        for level in ("minimal", "low", "medium", "high", "xhigh", "max"):
            self.assertNotIn(
                OFF,
                _argv({"think": level}),
                f"/think {level} still disabled thinking in the template",
            )

    def test_the_dead_key_is_not_consulted(self):
        """`reasoning` is not a parameter."""
        with_it = _argv({"think": "high", "reasoning": "off"})
        without = _argv({"think": "high"})
        self.assertEqual(with_it, without)

    def test_a_number_is_understood_as_a_level(self):
        """Think accepts a number as well as a name; the launch path has to run
        it through the same normaliser as everything else."""
        self.assertNotIn(OFF, _argv({"think": 8}))

    def test_jinja_is_always_passed(self):
        for v in ("off", "high"):
            self.assertIn("--jinja", _argv({"think": v}))


if __name__ == "__main__":
    unittest.main()

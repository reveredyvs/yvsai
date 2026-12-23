"""Repairing the arguments a small model actually emits."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.registry import repair_json_args  # noqa: E402


class SlipsAreRepaired(unittest.TestCase):
    def _round(self, raw):
        out = repair_json_args(raw)
        return None if out is None else json.loads(out)

    def test_nothing_at_all_is_an_empty_object(self):
        for raw in ("", "   ", "None", "null", "{}"):
            with self.subTest(raw=raw):
                self.assertEqual(self._round(raw), {})

    def test_a_trailing_comma(self):
        self.assertEqual(self._round('{"a": 1,}'), {"a": 1})
        self.assertEqual(self._round('{"a": [1, 2,],}'), {"a": [1, 2]})

    def test_a_literal_newline_inside_a_string(self):
        # llama.cpp emits raw control characters in string values;
        # strict JSON forbids them and the whole call is rejected for
        # it.
        got = self._round('{"command": "echo one\ntwo"}')
        self.assertEqual(got, {"command": "echo one\ntwo"})

    def test_a_literal_tab_inside_a_string(self):
        self.assertEqual(
            self._round('{"content": "a\tb"}'), {"content": "a\tb"}
        )

    def test_valid_arguments_are_returned_unharmed(self):
        raw = '{"path": "x.py", "content": "print(1)"}'
        self.assertEqual(self._round(raw), json.loads(raw))


class TruncationIsNotRepaired(unittest.TestCase):
    """The deviation, pinned."""

    def test_an_unterminated_string_is_refused(self):
        self.assertIsNone(repair_json_args('{"content": "def foo('))

    def test_an_unclosed_object_is_refused(self):
        self.assertIsNone(repair_json_args('{"path": "x.py"'))

    def test_an_unclosed_array_is_refused(self):
        self.assertIsNone(repair_json_args('{"xs": [1, 2'))

    def test_it_is_not_dispatched_either(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        target = Path(tmp.name) / "x"
        out = registry.dispatch(
            "write_file", f'{{"path": "{target}", "content'
        )
        self.assertNotIn("Wrote", out)
        self.assertFalse(target.exists())


class GarbageIsStillGarbage(unittest.TestCase):
    def test_prose_is_not_arguments(self):
        self.assertIsNone(repair_json_args("I will now write the file"))

    def test_the_repair_is_bounded(self):
        # A ladder that can loop is a hang, not a repair.
        self.assertIsNone(repair_json_args("{" * 5000))


if __name__ == "__main__":
    unittest.main()

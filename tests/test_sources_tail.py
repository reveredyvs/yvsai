"""A web result carries a request to cite it."""

from __future__ import annotations

import inspect
import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness  # noqa: E402


class TheNote(unittest.TestCase):
    def test_it_is_a_harness_container(self):
        self.assertTrue(
            harness.sources_note().strip().startswith("<system_note_")
        )

    def test_it_asks_for_a_section_with_a_worked_example(self):
        """A section is what the renderer can group by host, so the ask names
        one and shows one."""
        low = harness.sources_note().lower()
        self.assertIn("sources", low)
        self.assertIn("link", low)
        self.assertIn("https://", low)

    def test_it_is_short_enough_to_ride_on_a_result(self):
        self.assertLess(len(harness.sources_note()), 400)


class WhichToolsCarryIt(unittest.TestCase):
    def test_the_two_web_tools_do(self):
        self.assertTrue(harness.wants_sources("web_search"))
        self.assertTrue(harness.wants_sources("fetch"))

    def test_a_local_tool_does_not(self):
        for tool in ("bash", "read_file", "grep", "memory_read"):
            with self.subTest(tool=tool):
                self.assertFalse(harness.wants_sources(tool))


class TheLoopAppendsItAfterTheBoundary(unittest.TestCase):
    def test_the_turn_loop_appends_it_on_success(self):
        from yvsai.core import session

        src = inspect.getsource(session.Session._send)
        self.assertIn("wants_sources(", src)
        self.assertIn("sources_note()", src)
        # After the boundary, not before: the append must follow the
        # line that measures the tool's own output.
        self.assertLess(
            src.index("_raw = len(result)"), src.index("sources_note()")
        )


if __name__ == "__main__":
    unittest.main()

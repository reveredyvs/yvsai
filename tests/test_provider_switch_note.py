"""When the endpoint moves and no command said so."""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness as H  # noqa: E402
from yvsai.core import provenance as P  # noqa: E402

VENDORS = (
    "claude",
    "gpt",
    "qwen",
    "llama",
    "gemini",
    "openai",
    "anthropic",
    "mistral",
    "deepseek",
    "openrouter",
)


class TheNoteIsWellFormedAndAgnostic(unittest.TestCase):
    def test_it_is_one_note(self):
        note = H.provider_switched_note()
        self.assertEqual(len(P.NOTE_OPEN.findall(note)), 1)

    def test_it_reads_as_the_program(self):
        self.assertTrue(P.is_harness_text(H.provider_switched_note()))

    def test_it_names_no_model_or_vendor(self):
        low = H.provider_switched_note().lower()
        for v in VENDORS:
            self.assertNotIn(v, low, v)

    def test_it_says_the_endpoint_moved_not_the_model(self):
        # Truthful about what is observable. "different model" is a
        # verdict the program cannot support; "endpoint"/"provider" is
        # a fact.
        low = H.provider_switched_note().lower()
        self.assertNotIn("different model", low)
        self.assertTrue("endpoint" in low or "provider" in low)

    def test_it_points_at_where_the_name_is(self):
        # The name lives in the environment block; the note sends the
        # model there rather than repeating it (and going stale against
        # it).
        self.assertIn("environment", H.provider_switched_note().lower())


class ItIsWiredIntoTheSilentRoute(unittest.TestCase):
    def test_apply_move_emits_it_on_a_provider_switch(self):
        from yvsai import app

        src = inspect.getsource(app.Repl._apply_move)
        self.assertIn("provider_switched_note", src)

    def test_the_typed_routes_do_not_double_report(self):
        # command_note stays the only thing a typed switch appends; the
        # new note must not also be reached from _record_command, or
        # one event gets two notes
        from yvsai import app

        src = inspect.getsource(app.Repl._record_command)
        self.assertNotIn("provider_switched_note", src)


if __name__ == "__main__":
    unittest.main()

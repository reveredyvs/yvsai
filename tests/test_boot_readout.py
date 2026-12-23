"""Boot draws one banner, and says nothing the box already says."""

from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import harness  # noqa: E402


class LocalWarnings(unittest.TestCase):
    def test_a_hosted_setup_is_not_told_what_the_box_says(self):
        got = harness.local_warnings(
            binary_found=False, n_models=0, hosted=True
        )
        self.assertEqual(got, [])

    def test_no_hosted_fallback_still_warns_about_both(self):
        got = harness.local_warnings(
            binary_found=False, n_models=0, hosted=False
        )
        self.assertEqual(len(got), 2)
        self.assertIn("llama-server", got[0])
        self.assertIn(".gguf", got[1])

    def test_only_what_is_missing_is_named(self):
        got = harness.local_warnings(
            binary_found=True, n_models=0, hosted=False
        )
        self.assertEqual(len(got), 1)
        self.assertIn(".gguf", got[0])
        got = harness.local_warnings(
            binary_found=False, n_models=3, hosted=False
        )
        self.assertEqual(len(got), 1)
        self.assertIn("llama-server", got[0])

    def test_a_working_local_setup_says_nothing(self):
        self.assertEqual(
            harness.local_warnings(
                binary_found=True, n_models=2, hosted=False
            ),
            [],
        )


class OneBanner(unittest.TestCase):
    def test_boot_paints_only_at_its_exits(self):
        # The bare `R.banner(t)` on the missing-binary branch is the
        # duplicate.
        from yvsai.app import Repl

        src = inspect.getsource(Repl.boot)
        self.assertNotIn("R.banner(", src)
        self.assertNotIn("render.banner(", src)


if __name__ == "__main__":
    unittest.main()

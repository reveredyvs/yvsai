"""A result too large for the window, kept whole on disk."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.overflow import (  # noqa: E402
    LIMIT,
    excerpt,
    looks_failed,
    spill_note,
)


class TheEndThatMatters(unittest.TestCase):
    def test_success_keeps_the_head(self):
        text = "FIRST\n" + "x\n" * 40000 + "LAST"
        got = excerpt(text, failed=False, budget=200)
        self.assertIn("FIRST", got)
        self.assertNotIn("LAST", got)

    def test_failure_keeps_the_tail(self):
        text = "error: exit 1\n" + "x\n" * 40000 + "AssertionError here"
        got = excerpt(text, failed=True, budget=200)
        self.assertIn("AssertionError here", got)

    def test_failure_keeps_the_first_line_too(self):
        """A pure tail trades one lost end for another."""
        text = "error: exit 137\n" + "x\n" * 40000 + "Killed"
        got = excerpt(text, failed=True, budget=200)
        self.assertIn("exit 137", got)
        self.assertIn("Killed", got)

    def test_a_short_result_is_returned_untouched(self):
        self.assertEqual(excerpt("hello", failed=False, budget=200), "hello")
        self.assertEqual(excerpt("hello", failed=True, budget=200), "hello")

    def test_the_budget_is_respected(self):
        text = "y" * 100000
        for failed in (True, False):
            with self.subTest(failed=failed):
                self.assertLessEqual(len(excerpt(text, failed, 500)), 600)


class WhatCountsAsAFailure(unittest.TestCase):
    def test_the_shapes_this_program_produces(self):
        for text in (
            "error: exit 1\nboom",
            "BLOCKED: the user denied this, and had a reason.",
            "STOPPED: the user pressed Esc.",
            "error running grep: no such file",
        ):
            with self.subTest(text=text[:20]):
                self.assertTrue(looks_failed(text))

    def test_ordinary_output_is_not(self):
        for text in ("total 40\ndrwx", "", "the error was fixed in v2"):
            with self.subTest(text=text[:20]):
                self.assertFalse(looks_failed(text))

    def test_a_timestamp_prefix_does_not_hide_it(self):
        self.assertTrue(looks_failed("[08:24:03] error: exit 1"))


class TheNoteSaysWhatToDo(unittest.TestCase):
    def _note(self):
        # Stripped: these ride on the end of a result, so they open
        # with a newline, exactly as progress_note and budget_note do.
        return spill_note(
            "/home/x/.yvsai/logs/results/bash-12.txt", 47320
        ).strip()

    def test_it_is_bracketed(self):
        self.assertTrue(self._note().startswith("<system_note_"))

    def test_it_says_how_much_went(self):
        self.assertIn("47,320", self._note())

    def test_it_names_the_file(self):
        self.assertIn("bash-12.txt", self._note())

    def test_it_says_to_search_rather_than_read(self):
        low = self._note().lower()
        self.assertTrue(
            any(w in low for w in ("grep", "search", "sed", "tail"))
        )

    def test_it_is_short_enough_to_ride_on_a_result(self):
        self.assertLess(len(self._note()), 300)

    def test_it_says_who_is_speaking(self):
        """A nonce'd harness container, so it reads as the program and not as
        part of the truncated output."""
        self.assertTrue(self._note().startswith("<system_note_"))

    def test_it_does_not_explain_the_design(self):
        low = self._note().lower()
        for tell in ("because", "the reason", "this program is"):
            self.assertNotIn(tell, low)


class NothingIsLost(unittest.TestCase):
    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        from yvsai import paths

        importlib.reload(paths)
        self.addCleanup(self._restore, prev)

    def _restore(self, prev):
        import importlib

        from yvsai import paths

        importlib.reload(paths)

    def _apply(self, text, tool="bash"):
        from yvsai.core.overflow import apply

        return apply(tool, text)

    def test_a_small_result_is_unchanged_and_writes_nothing(self):
        from yvsai.core.overflow import results_dir

        self.assertEqual(self._apply("small"), "small")
        self.assertFalse(any(results_dir().glob("*.txt")))

    def test_a_large_result_is_written_whole(self):
        from yvsai.core.overflow import results_dir

        text = "L0\n" + "".join(f"line {i}\n" for i in range(20000))
        out = self._apply(text)
        files = list(results_dir().glob("*.txt"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_text(), text)

    def test_and_the_model_gets_the_path(self):
        text = "".join(f"line {i}\n" for i in range(20000))
        out = self._apply(text)
        self.assertIn(".txt", out)
        self.assertLess(len(out), LIMIT)

    def test_the_tool_name_is_in_the_filename(self):
        from yvsai.core.overflow import results_dir

        self._apply("z" * (LIMIT + 10), tool="grep")
        self.assertTrue(any("grep" in f.name for f in results_dir().glob("*")))

    def test_a_failure_is_still_recognisable_as_one(self):
        """call_outcome and the trace both read the first characters."""
        text = "error: exit 1\n" + "z" * (LIMIT + 10)
        self.assertTrue(self._apply(text).startswith("error"))

    def test_an_unwritable_directory_does_not_lose_the_turn(self):
        """Spilling is a convenience."""
        from yvsai.core import overflow

        real = overflow.results_dir
        overflow.results_dir = lambda: Path("/proc/nonexistent/nope")
        try:
            out = self._apply("z" * (LIMIT + 10))
        finally:
            overflow.results_dir = real
        self.assertTrue(out)
        self.assertLess(len(out), LIMIT + 10)


class TheDirectoryIsBounded(unittest.TestCase):
    def test_old_files_are_pruned(self):
        from yvsai.core.overflow import KEEP_FILES, prune

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(KEEP_FILES + 20):
                (root / f"r-{i:04d}.txt").write_text("x")
            prune(root, KEEP_FILES)
            self.assertEqual(len(list(root.glob("*.txt"))), KEEP_FILES)

    def test_the_newest_survive(self):
        from yvsai.core.overflow import prune

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(10):
                p = root / f"r-{i:04d}.txt"
                p.write_text("x")
            prune(root, 3)
            left = sorted(f.name for f in root.glob("*.txt"))
            self.assertEqual(left, ["r-0007.txt", "r-0008.txt", "r-0009.txt"])

    def test_pruning_a_missing_directory_is_not_an_error(self):
        from yvsai.core.overflow import prune

        prune(Path("/proc/nonexistent/nope"), 5)


class InstructionsAreNeverSpilled(unittest.TestCase):
    """A tool whose result IS the instruction must never spill."""

    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        from yvsai import paths

        importlib.reload(paths)
        self.addCleanup(lambda: importlib.reload(paths))

    def test_skill_load_never_spills(self):
        from yvsai.core.overflow import apply, results_dir

        text = "".join(f"step {i}\n" for i in range(20000))
        out = apply("skill_load", text)
        self.assertEqual(out, text)  # whole, not an excerpt
        self.assertFalse(any(results_dir().glob("*.txt")))

    def test_skill_list_never_spills(self):
        from yvsai.core.overflow import apply, results_dir

        text = "".join(f"skill {i}\n" for i in range(20000))
        out = apply("skill_list", text)
        self.assertEqual(out, text)
        self.assertFalse(any(results_dir().glob("*.txt")))

    def test_memory_view_never_spills(self):
        from yvsai.core.overflow import apply, results_dir

        text = "".join(f"note {i}\n" for i in range(20000))
        out = apply("memory_view", text)
        self.assertEqual(out, text)
        self.assertFalse(any(results_dir().glob("*.txt")))

    def test_bash_still_spills(self):
        """Reference data is different: the model can grep a build log."""
        from yvsai.core.overflow import apply, results_dir

        text = "".join(f"line {i}\n" for i in range(20000))
        out = apply("bash", text)
        self.assertNotEqual(out, text)
        self.assertTrue(any(results_dir().glob("*.txt")))

    def test_read_file_never_spills(self):
        """read_file is not an instruction, but it must not spill either, and
        for a reason of its own: its result is recoverable from the original
        path with `offset`, and read_file already caps its own output."""
        from yvsai.core.overflow import apply, results_dir

        text = "".join(f"{i}\tcontent line {i}\n" for i in range(20000))
        out = apply("read_file", text)
        self.assertEqual(out, text)
        self.assertFalse(any(results_dir().glob("*.txt")))


class SuccessIsQuieter(unittest.TestCase):
    """ "Success is silent, failures are verbose."."""

    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        from yvsai import paths

        importlib.reload(paths)
        self.addCleanup(lambda: importlib.reload(paths))

    def test_the_budgets_say_so(self):
        from yvsai.core.overflow import BUDGET, SUCCESS_BUDGET

        self.assertLess(SUCCESS_BUDGET, BUDGET)

    def test_a_passing_result_costs_less_than_a_failing_one(self):
        from yvsai.core.overflow import apply

        big = "".join(f"line {i}\n" for i in range(20000))
        passed = apply("bash", "running tests\n" + big)
        failed = apply("bash", "error: exit 1\n" + big)
        self.assertLess(len(passed), len(failed))

    def test_a_failure_still_gets_the_full_budget(self):
        """The point is not to spend less."""
        from yvsai.core.overflow import BUDGET, apply

        text = "error: exit 1\n" + "z" * (LIMIT * 2)
        got = apply("bash", text)
        self.assertGreater(len(got), BUDGET // 2)

    def test_a_result_that_fits_is_still_untouched(self):
        """The guard against this becoming a regression: success spends less
        only once a result was going to spill anyway."""
        from yvsai.core.overflow import apply

        text = "x" * (LIMIT - 100)
        self.assertEqual(apply("read_file", text), text)


class TheSpillNoteRidesOutsideTheEnvelope(unittest.TestCase):
    def test_spill_start_finds_the_appended_note(self):
        from yvsai.core import provenance as P
        from yvsai.core.overflow import spill_note, spill_start

        since = P.mark()
        excerpt = "a" * 40
        result = excerpt + spill_note("/tmp/x.txt", 5000)
        self.assertEqual(spill_start(result, since=since), len(excerpt))

    def test_one_made_before_the_round_is_not_the_boundary(self):
        """Shaped like the note is not the note: a page that printed one moved
        the boundary to it."""
        from yvsai.core import provenance as P
        from yvsai.core.overflow import spill_note, spill_start

        result = "a" * 40 + spill_note("/tmp/x.txt", 5000)
        self.assertIsNone(spill_start(result, since=P.mark()))
        self.assertIsNone(spill_start(result, since=None))

    def test_a_result_with_no_spill_note_has_no_start(self):
        from yvsai.core.overflow import spill_start

        self.assertIsNone(spill_start("just some output", since=0))

    def test_a_forged_spill_in_the_output_is_not_mistaken_for_it(self):
        # A tool result whose CONTENT contains the words but not a real
        # appended note
        from yvsai.core.overflow import spill_start

        self.assertIsNone(
            spill_start(
                "the log said 5,000 more characters in /tmp/x.txt", since=0
            )
        )

    def test_placed_outside_the_note_is_not_defanged(self):
        # The end-to-end shape: excerpt wrapped, note outside, run
        # through the real wire door.
        from yvsai.core import provenance as P
        from yvsai.core.overflow import spill_note, spill_start

        since = P.mark()
        result = "a" * 40 + spill_note("/tmp/x.txt", 5000)
        cut = spill_start(result, since=since)
        body = P.wrap("bash", result[:cut])
        extra = result[cut:]
        wire = P.stamp_content(body + extra, "user")
        self.assertNotIn("<\\system_note_", wire)
        self.assertIn("grep or sed", wire)
        self.assertIn(P.INTERNAL_BRIEF, wire)


class TheWireDoorKeepsTheSpillOutside(unittest.TestCase):
    def test_send_uses_spill_start_for_the_raw_boundary(self):
        import inspect

        from yvsai import app

        self.assertIn("spill_start", inspect.getsource(app.Repl._send))


if __name__ == "__main__":
    unittest.main()

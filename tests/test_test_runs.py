from __future__ import annotations

import re
import unittest

from tests import SLACK
from yvsai.core import testrun
from yvsai.ui import fog, render

ANSI = re.compile(r"\x1b\[[0-9;]*m")

UNITTEST_FAIL = """\
..F.s.
======================================================================
FAIL: test_two (tests.test_roster.TheClaim.test_two)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/x/tests/test_roster.py", line 10, in test_two
    self.assertEqual(1, 2)
AssertionError: 1 != 2

======================================================================
ERROR: test_three (tests.test_roster.TheRow.test_three)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/x/tests/test_roster.py", line 20, in test_three
    boom()
NameError: name 'boom' is not defined

----------------------------------------------------------------------
Ran 6 tests in 6.204s

FAILED (failures=1, errors=1, skipped=1)
"""

UNITTEST_OK_VERBOSE = """\
test_one (tests.test_roster.TheClaim.test_one) ... ok
test_two (tests.test_roster.TheClaim.test_two)
The second claim holds. ... ok
test_skip (tests.test_roster.TheClaim.test_skip) ... skipped 'no x'

----------------------------------------------------------------------
Ran 3 tests in 0.412s

OK (skipped=1)
"""

PYTEST = """\
tests/test_a.py::test_one PASSED                                   [ 33%]
tests/test_a.py::test_two FAILED                                   [ 66%]
tests/test_a.py::test_three PASSED                                 [100%]

=================================== FAILURES ===================================
___________________________________ test_two ___________________________________
    def test_two():
>       assert 1 == 2
E       assert 1 == 2
=========================== short test summary info ============================
FAILED tests/test_a.py::test_two - assert 1 == 2
========================= 1 failed, 2 passed in 0.05s ==========================
"""


class TheRunnersOwnWords(unittest.TestCase):
    def test_unittest_counts_and_names_its_failures(self):
        r = testrun.parse(UNITTEST_FAIL)
        self.assertEqual(r["runner"], "unittest")
        self.assertEqual((r["passed"], r["failed"], r["skipped"]), (3, 2, 1))
        self.assertEqual(r["time"], "6.2s")
        names = [f[0] for f in r["failures"]]
        self.assertEqual(names, ["TheClaim.test_two", "TheRow.test_three"])
        self.assertEqual(r["failures"][0][1], "AssertionError: 1 != 2")

    def test_skipped_is_not_passed(self):
        r = testrun.parse(UNITTEST_OK_VERBOSE)
        self.assertEqual((r["passed"], r["failed"], r["skipped"]), (2, 0, 1))

    def test_a_verbose_run_names_its_passes(self):
        r = testrun.parse(UNITTEST_OK_VERBOSE)
        self.assertEqual(
            [p[0] for p in r["passes"]],
            ["TheClaim.test_one", "TheClaim.test_two"],
        )

    def test_pytest_reads_its_summary_and_its_short_report(self):
        r = testrun.parse(PYTEST)
        self.assertEqual(r["runner"], "pytest")
        self.assertEqual((r["passed"], r["failed"]), (2, 1))
        self.assertEqual(r["time"], "0.05s")
        self.assertEqual(
            r["failures"], [("test_a.py::test_two", "assert 1 == 2")]
        )
        self.assertEqual(len(r["passes"]), 2)

    def test_pytest_quiet_has_no_rule_round_its_summary(self):
        r = testrun.parse("..\n2 passed, 1 skipped in 1.50s\n")
        self.assertEqual((r["passed"], r["skipped"]), (2, 1))

    def test_two_summaries_are_not_one_run(self):
        self.assertIsNone(testrun.parse(UNITTEST_OK_VERBOSE * 2))

    def test_a_summary_with_no_verdict_is_not_a_run(self):
        cut = UNITTEST_OK_VERBOSE.replace("OK (skipped=1)\n", "")
        self.assertIsNone(testrun.parse(cut))

    def test_output_that_is_not_a_runners_is_nothing(self):
        for text in ("", "OK\n", "total 12\n-rw-r--r-- 1 a b"):
            self.assertIsNone(testrun.parse(text))

    def test_blank_lines_are_read_once(self):
        import time

        for out in ("\n" * 20_000, " \n" * 10_000, "=\n" * 10_000):
            t0 = time.thread_time()
            testrun.parse(out)
            self.assertLess(time.thread_time() - t0, 0.2 * SLACK)

    def test_colour_codes_do_not_hide_the_summary(self):
        coloured = "\x1b[32m3 passed\x1b[0m in 0.10s\n"
        self.assertEqual(testrun.parse(coloured)["passed"], 3)


class TheCommandsView(unittest.TestCase):
    def view(self, command, result):
        from yvsai.tools.builtin import Command

        return Command().view({"command": command}, result)

    def test_a_test_command_carries_its_run(self):
        v = self.view("make test T=tests.test_roster", UNITTEST_OK_VERBOSE)
        self.assertEqual(v["kind"], "exit")
        self.assertEqual(v["tests"]["passed"], 2)

    def test_a_command_that_is_not_a_test_is_not_asked(self):
        v = self.view("cat old.log", UNITTEST_OK_VERBOSE)
        self.assertNotIn("tests", v)

    def test_the_names_kept_are_bounded(self):
        many = "".join(
            f"FAIL: test_{i} (tests.m.C.test_{i})\n" for i in range(80)
        )
        out = many + "\nRan 80 tests in 1.0s\n\nFAILED (failures=80)\n"
        tests = self.view("python -m unittest", out)["tests"]
        self.assertEqual(tests["failed"], 80)
        self.assertLessEqual(len(tests["failures"]), testrun.KEEP)


class TheRow(unittest.TestCase):
    def view(self, tests, code=0):
        return {
            "kind": "exit",
            "code": code,
            "lines": 9,
            "tail": ["OK"],
            "tests": tests,
        }

    def run_of(self, text):
        return testrun.parse(text)

    def test_the_result_column_says_passed_and_failed(self):
        v = self.view(self.run_of(UNITTEST_OK_VERBOSE))
        for cols in (80, 100, 120):
            with self.subTest(cols=cols):
                s = render._summary_for(v, cols)
                self.assertTrue(s.startswith("2 passed · 0 failed"), s)
                self.assertLessEqual(
                    render.visible_len(s), fog.fields(cols)[1]
                )

    def test_a_narrow_column_keeps_what_failed(self):
        v = self.view(self.run_of(UNITTEST_FAIL), code=1)
        s = render._summary_for(v, 60)
        self.assertLessEqual(render.visible_len(s), fog.fields(60)[1])
        self.assertIn("2 failed", s)

    def test_a_failing_exit_with_nothing_failed_says_the_exit(self):
        v = self.view(self.run_of(UNITTEST_OK_VERBOSE), code=1)
        self.assertIn("exit 1", render._summary_for(v, 100))

    def test_the_fold_lists_failures_first_then_passes(self):
        v = self.view(self.run_of(UNITTEST_FAIL), code=1)
        body = [t for _m, t in render._body_for(v, 80)]
        self.assertIn("3 passed · 2 failed · 1 skipped · 6.2s", body[0])
        self.assertTrue(body[1].startswith("✗ TheClaim.test_two"), body)
        self.assertIn("AssertionError: 1 != 2", body[1])
        self.assertTrue(body[2].startswith("✗ TheRow.test_three"), body)

    def test_named_passes_end_in_a_count_of_the_rest(self):
        text = "".join(
            f"test_{i} (tests.m.C.test_{i}) ... ok\n" for i in range(41)
        )
        text += "\nRan 41 tests in 6.2s\n\nOK\n"
        v = self.view(self.run_of(text))
        body = [t for _m, t in render._body_for(v, 80)]
        self.assertTrue(body[1].startswith("✓ C.test_0"), body)
        self.assertEqual(body[-1], "… 38 more passed")
        self.assertEqual(render._cut_note(v, render._body_cap(v)), "")


class TheBand(unittest.TestCase):
    """A lone test run is its own row, under its own verb."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        render.set_width_hook(lambda: 100)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        render._prev_group = None

    def bash(self, command, result, ok=True):
        from yvsai.tools.builtin import Command

        view = Command().view({"command": command}, result)
        render.tool_start("Bash", command, self.t)
        render.tool_block(
            "Bash",
            command,
            result,
            self.t,
            ok=ok,
            header_printed=True,
            view=view,
        )

    def heads(self):
        return [
            ANSI.sub("", b.summary) for _a, b in sorted(self.tr.blocks.items())
        ]

    def test_the_row_reads_tests(self):
        self.bash("make test T=tests.test_roster", UNITTEST_OK_VERBOSE)
        (head,) = self.heads()
        self.assertIn("Tests", head)
        self.assertIn("2 passed · 0 failed", head)

    def test_the_next_command_is_a_row_of_its_own(self):
        self.bash("make test", UNITTEST_OK_VERBOSE)
        self.bash("ls", "a\nb\n")
        heads = self.heads()
        self.assertEqual(len(heads), 2, heads)
        self.assertIn("Bash", heads[1])

    def test_a_run_inside_a_batch_stays_in_it(self):
        self.bash("ls", "a\n")
        self.bash("make test", UNITTEST_OK_VERBOSE)
        heads = self.heads()
        self.assertEqual(len(heads), 1, heads)
        self.assertIn("Bash", heads[0])


if __name__ == "__main__":
    unittest.main()

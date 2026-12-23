from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import fog, theme  # noqa: E402
from yvsai.ui.render import visible_len  # noqa: E402

T = theme.get("fool")

MULTI = (
    'python3 -c "import PIL; print(PIL.__version__)" \\\n'
    '  2>/dev/null || echo "(no PIL)"\n'
    "for f in a b; do\n"
    '  echo "File: $f"\n'
    "done"
)


class ARowIsOneLine(unittest.TestCase):
    def test_a_newline_in_the_argument_never_leaves_the_row(self):
        row = fog.Row("⧫", "Bash", "a\nb\r\nc\td", "exit 0")
        for cols in (50, 60, 80, 120):
            line = fog.plain(row, cols)
            self.assertNotIn("\n", line)
            self.assertNotIn("\r", line)
            self.assertNotIn("\t", line)
            self.assertEqual(visible_len(line), cols)
            self.assertIn("a b c d", line)

    def test_the_markup_form_agrees(self):
        row = fog.Row("⧫", "Bash", "a\nb", "exit 0")
        self.assertNotIn("\n", fog.markup(row, T, 80))


class AMultiLineCommand(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.builtin import Command

        self.tool = Command()

    def test_the_view_counts_the_lines_it_was_given(self):
        v = self.tool.view({"command": MULTI}, "(no PIL)\nFile: a\nFile: b")
        self.assertEqual(v["lines_in"], 5)
        self.assertEqual(v["command"], MULTI)

    def test_a_one_liner_counts_one(self):
        v = self.tool.view({"command": "seq 1 3"}, "1\n2\n3")
        self.assertEqual(v["lines_in"], 1)

    def test_the_summary_leads_with_the_count(self):
        from yvsai.ui.render import _summary_for

        v = self.tool.view({"command": MULTI}, "(no PIL)\nFile: a\nFile: b")
        self.assertEqual(_summary_for(v, 120), "5 lines · exit 0")
        self.assertEqual(_summary_for(v, 80), "5 lines · exit 0")

    def test_at_sixty_columns_the_count_is_shed_not_elided(self):
        # `5 lines · exit 0` is sixteen cells and the result field at
        # sixty columns is fifteen
        from yvsai.ui.render import _summary_for

        v = self.tool.view({"command": MULTI}, "ok")
        self.assertEqual(_summary_for(v, 60), "exit 0")

    def test_a_one_liner_keeps_its_summary(self):
        from yvsai.ui.render import _summary_for

        v = self.tool.view({"command": "seq 1 3"}, "1\n2\n3")
        self.assertEqual(_summary_for(v, 120), "exit 0 · 3 lines")

    def test_the_body_opens_with_the_command_over_a_rule(self):
        from yvsai.ui.render import _body_for

        v = self.tool.view({"command": MULTI}, "(no PIL)\nFile: a\nFile: b")
        rows = _body_for(v, 80)
        texts = [t for _m, t in rows]
        self.assertEqual(texts[:5], MULTI.splitlines())
        self.assertTrue(rows[5][1].startswith("─"), rows[5])
        self.assertEqual(texts[6:], ["File: b"])  # the tail, as before

    def test_a_one_liner_has_no_command_block(self):
        from yvsai.ui.render import _body_for

        v = self.tool.view({"command": "seq 1 3"}, "1\n2\n3")
        self.assertEqual([t for _m, t in _body_for(v, 80)], ["3"])

    def test_the_body_rows_keep_the_whole_command_and_the_tail(self):
        # The per-kind cap is for the OUTPUT.
        from yvsai.ui.render import _body_rows

        out = "\n".join(f"line {i}" for i in range(1, 11))
        v = self.tool.view({"command": MULTI}, "error: exit 1\n" + out)
        rows = _body_rows(T, v, False, "", 120)
        joined = "\n".join(rows)
        self.assertIn("done", joined)
        self.assertIn("line 10", joined)
        self.assertIn("line 5", joined)


class AFailureRowNamesTheCall(unittest.TestCase):
    """One failure among four read `┆ ✗ failed`."""

    def _batch(self, calls):
        b = fog.Batch(verb="Bash", arg=calls[0][0])
        for arg, ok, summary in calls:
            b.arg = arg
            b.add(ok=ok, summary=summary)
        return b

    def test_the_row_carries_the_argument_and_its_result(self):
        b = self._batch(
            [
                ("seq 1 40", True, "exit 0"),
                ("ls /nonexistent-dir-xyz", False, "exit 2"),
                ("pwd", True, "exit 0"),
            ]
        )
        fails = [r for r in b.rows() if r.mark == "✗" and r.verb == ""]
        self.assertEqual(len(fails), 1, b.rows())
        self.assertEqual(fails[0].arg, "ls /nonexistent-dir-xyz")
        self.assertEqual(fails[0].result, "exit 2")

    def test_an_exact_repeat_is_counted(self):
        b = self._batch(
            [("curl https://x.test/a", False, "HTTP 404")] * 3
            + [("pwd", True, "exit 0")]
        )
        fails = [r for r in b.rows() if r.mark == "✗" and r.verb == ""]
        self.assertEqual(len(fails), 1)
        self.assertEqual(fails[0].arg, "curl https://x.test/a")
        self.assertEqual(fails[0].result, "HTTP 404  ×3")

    def test_two_calls_with_one_failure_text_are_two_rows(self):
        b = self._batch(
            [
                ("curl https://x.test/a", False, "HTTP 404"),
                ("curl https://x.test/b", False, "HTTP 404"),
                ("pwd", True, "exit 0"),
            ]
        )
        fails = [r for r in b.rows() if r.mark == "✗" and r.verb == ""]
        self.assertEqual(
            [r.arg for r in fails],
            [
                "curl https://x.test/a",
                "curl https://x.test/b",
            ],
        )


SENTENCE = (
    "Check the imaging library first, then the project file, and only "
    "then the long listing that the admin asked about."
)


class ProseCropsAtTheTail(unittest.TestCase):
    """Middle-eliding is for identifiers, whose ends both carry meaning."""

    def test_a_prose_row_keeps_its_opening(self):
        row = fog.Row("✵", "Think", SENTENCE, "1.3s ⋯", prose=True)
        line = fog.plain(row, 60)
        self.assertIn("Check the imaging library", line)
        self.assertIn("…", line)
        self.assertNotIn("asked about", line)
        self.assertIsNone(re.search(r"\S…\S", line), line)

    def test_prose_is_off_by_default(self):
        row = fog.Row("⧫", "Read", "/home/sam/" + "a" * 80 + "/x.toml")
        line = fog.plain(row, 60)
        self.assertIn("/x.toml", line)  # the tail survives an identifier

    def test_the_think_row_is_prose(self):
        from yvsai.ui.render import think_row

        line = think_row([SENTENCE], 1.3, T, 60)
        self.assertIsNone(re.search(r"\S…\S", line), line)
        self.assertIn("Check the imaging library", line)


class _Band(unittest.TestCase):
    """A transcript to draw into, at a width the test picks."""

    def setUp(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.render = render
        self.tr = Transcript()
        prev = render._width_hook, render._transcript, render._sink
        self.addCleanup(render.set_width_hook, prev[0])
        self.addCleanup(render.set_transcript, prev[1])
        self.addCleanup(render.set_sink, prev[2])
        self.addCleanup(setattr, render, "_fog_calls", render._fog_calls)
        self.addCleanup(setattr, render, "_fog_fails", render._fog_fails)
        self.addCleanup(
            setattr, render, "_fog_denied", getattr(render, "_fog_denied", 0)
        )
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        self.addCleanup(render.hold_live, "")
        self.addCleanup(setattr, render, "_live", render._live)
        self.addCleanup(setattr, render, "_batch", render._batch)
        self.addCleanup(
            setattr, render, "_after_call", list(render._after_call)
        )

    def _footer(self, cols, calls, fails=0, denied=0, el=1.6, tok=230):
        from types import SimpleNamespace as NS

        self.render.set_width_hook(lambda: cols)
        self.render._fog_calls = calls
        self.render._fog_fails = fails
        self.render._fog_denied = denied
        self.render.turn_footer(T, NS(elapsed_s=el, completion_tokens=tok))
        rows = [ln for ln in self.tr.lines if "Turn" in ln]
        self.assertTrue(rows, self.tr.lines[-3:])
        return re.sub(r"\x1b\[[0-9;]*m", "", rows[-1])


class TheFooterShedsFields(_Band):
    def test_wide_carries_everything(self):
        line = self._footer(120, 5, fails=1)
        for bit in ("5 calls", "1 ✗", "1.6s", "230 tok"):
            self.assertIn(bit, line)

    def test_narrow_drops_tokens_first_and_never_elides(self):
        line = self._footer(60, 5, fails=1)
        self.assertIn("5 calls", line)
        self.assertIn("1 ✗", line)
        self.assertNotIn("…", line)
        self.assertNotIn("tok", line)

    def test_the_counts_survive_any_width(self):
        line = self._footer(50, 12, fails=3, tok=123456)
        self.assertIn("12 calls", line)
        self.assertIn("3 ✗", line)
        self.assertNotIn("…", line)


class ADenialIsNotAFailure(_Band):
    def test_the_footer_counts_it_apart(self):
        line = self._footer(120, 2, fails=0, denied=1)
        self.assertIn("1 denied", line)
        self.assertNotIn("✗", line)

    def test_the_batch_head_counts_it_apart(self):
        b = fog.Batch(verb="Bash", arg="rm -rf build")
        b.add(ok=True, summary="exit 0")
        b.add(ok=False, summary="denied", denied=True)
        b.add(ok=False, summary="exit 2")
        head = b.rows()[0]
        self.assertIn("3 calls", head.result)
        self.assertIn("1 ✓", head.result)
        self.assertIn("1 ✗", head.result)
        self.assertIn("1 denied", head.result)


class ANoticeRidesTheRailAndClosesTheBatch(_Band):
    def _flush(self, *pending):
        from yvsai.core.session import Session

        class Stub:
            t = T
            _pending_lessons = list(pending)
            _flush_lessons = Session._flush_lessons

        self.render.set_width_hook(lambda: 100)
        self.render._batch = {"verb": "Bash"}
        Stub()._flush_lessons()
        return [
            re.sub(r"\x1b\[[0-9;]*m", "", ln)
            for ln in self.tr.lines
            if ln.strip()
        ]

    def _res(self, kind, status, lesson, confirms=1, id=0):
        return {
            "kind": kind,
            "status": status,
            "lesson": lesson,
            "confirms": confirms,
            "id": id,
        }

    def test_a_candidate_is_silent(self):
        rows = self._flush(self._res("project", "pending", "make test"))
        self.assertEqual(rows, [])

    def test_a_promoted_lesson_is_a_rail_row(self):
        rows = self._flush(self._res("project", "active", "make test"))
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("┆", rows[0])
        self.assertIn("Learn", rows[0])
        self.assertIn("make test", rows[0])
        self.assertIsNone(self.render._batch)

    def test_one_awaiting_approval_says_how(self):
        rows = self._flush(self._res("project", "awaiting", "use rg", id=3))
        self.assertIn("/lessons approve 3", rows[0])

    def test_a_memory_write_names_memory(self):
        rows = self._flush(
            self._res("memory/write", "active", "project: cuda-version")
        )
        self.assertIn("Memory", rows[0])
        self.assertIn("cuda-version", rows[0])

    def test_a_staged_page_says_how(self):
        rows = self._flush(
            self._res("memory/staged", "staged_memory", "feedback: x")
        )
        self.assertIn("Memory", rows[0])
        self.assertIn("/memory approve", rows[0])

    def test_a_queued_sudo_request_is_a_warning_row(self):
        rows = self._flush(
            self._res("sudo/queued", "pending", "apt install x  —  why")
        )
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("⚠", rows[0])
        self.assertIn("Sudo", rows[0])

    def test_the_queue_is_drained(self):
        from yvsai.core.session import Session

        class Stub:
            t = T
            _pending_lessons = [self._res("project", "pending", "x")]
            _flush_lessons = Session._flush_lessons

        st = Stub()
        st._flush_lessons()
        self.assertEqual(st._pending_lessons, [])


class AWaitingCallSaysSo(_Band):
    """While a card holds it, the row says `waiting`; released, the clock is
    back."""

    def _live(self):

        self.render.set_width_hook(lambda: 100)
        self.render.tool_start("Bash", "ls", T)
        self.assertIsNotNone(self.render._live)

    def _row(self):
        return re.sub(
            r"\x1b\[[0-9;]*m", "", self.tr.lines[self.render._live["idx"]]
        )

    def test_held_it_reads_waiting(self):
        self._live()
        self.render.hold_live("waiting")
        self.render.pulse_live_tool()
        self.assertIn("waiting", self._row())

    def test_released_it_counts_again(self):
        self._live()
        self.render.hold_live("waiting")
        self.render.pulse_live_tool()
        self.render.hold_live("")
        self.render.pulse_live_tool()
        self.assertNotIn("waiting", self._row())

    def test_a_call_that_just_started_is_not_the_one_waiting(self):
        # A child's card can be up on the watcher thread while this
        # conversation starts its own next call.
        self._live()
        self.render.hold_live("waiting")
        self.render.tool_start("Bash", "pwd", T)
        self.render.pulse_live_tool()
        self.assertNotIn("waiting", self._row())


class ABatchHeadShedsItsSuccessCount(unittest.TestCase):
    """At sixty columns the head's result `4 calls · 3 ✓ 1 ✗ ⋯` was
    middle-elided to `4 call… 1 ✗ ⋯`."""

    def test_narrow_keeps_calls_and_failures(self):
        row = fog.Row("✗", "Bash", "make test", "4 calls · 3 ✓  1 ✗ ⋯")
        line = fog.plain(row, 60)
        self.assertNotIn("…", line)
        self.assertIn("4 calls", line)
        self.assertIn("1 ✗", line)
        self.assertIn("⋯", line)

    def test_wide_keeps_everything(self):
        row = fog.Row("✗", "Bash", "make test", "4 calls · 3 ✓  1 ✗ ⋯")
        self.assertIn("3 ✓", fog.plain(row, 120))


class AFailedCommandKeepsItsExitCode(_Band):
    def test_the_row_reads_the_code_and_the_fold_the_tail(self):
        from yvsai.tools.builtin import Command

        self.render.set_width_hook(lambda: 100)
        self.render.tool_start("Bash", "ls /nope", T)
        result = "error: exit 2\nls: cannot access '/nope': No such file"
        view = Command().view({"command": "ls /nope"}, result)
        self.render.tool_block(
            "Bash",
            "ls /nope",
            result,
            T,
            ok=False,
            header_printed=True,
            view=view,
        )
        rows = [
            re.sub(r"\x1b\[[0-9;]*m", "", ln)
            for ln in self.tr._compose().splitlines()
            if ln.strip()
        ]
        head = [r for r in rows if "Bash" in r][-1]
        self.assertIn("exit 2", head)
        self.assertNotIn("failed", head)


class TheHeaderIsTheFirstLine(unittest.TestCase):
    def test_bash(self):
        from yvsai.core.session import _header

        self.assertEqual(
            _header("bash", {"command": MULTI}),
            'python3 -c "import PIL; print(PIL.__version__)" \\',
        )

    def test_a_leading_blank_line_is_skipped(self):
        from yvsai.core.session import _short_args

        self.assertEqual(_short_args({"command": "\n\nls -la\npwd"}), "ls -la")


if __name__ == "__main__":
    unittest.main()

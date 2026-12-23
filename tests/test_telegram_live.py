"""The live line and the footer (`core/telegram/live.py`): what a phone turn
shows while it works, what its answer ends with, and the rate the line is sent
at.
"""

import unittest

from yvsai.core.telegram import live


def _call(turn, kind, tool, ok=True, doing="Doing it", denied=False):
    turn.on_call(doing, kind, tool)
    turn.on_land(ok, denied=denied)


class TheFooterCounts(unittest.TestCase):
    def test_reads_commands_an_edit_and_a_failure(self):
        t = live.Turn(started=100.0)
        for _ in range(5):
            _call(t, "read", "read_file")
        _call(t, "command", "bash")
        _call(t, "command", "bash")
        _call(t, "command", "bash", ok=False)
        _call(t, None, "edit_file")
        self.assertEqual(
            t.footer(172.0),
            "1m 12s · read 5 files · ran 3 commands · edited 1 · 1 failed",
        )

    def test_one_read_is_one_file(self):
        t = live.Turn(started=0.0)
        _call(t, "read", "read_file")
        self.assertEqual(t.footer(5.0), "5s · read 1 file")

    def test_the_other_kinds(self):
        t = live.Turn(started=0.0)
        _call(t, "search", "grep")
        _call(t, "list", "list_dir")
        _call(t, "memsearch", "memory_search")
        _call(t, "silent", "todo")
        _call(t, "mcp:notes", "notes__find")
        _call(t, "mcp:notes", "notes__find")
        _call(t, None, "write_file")
        _call(t, None, "fetch", ok=False, denied=True)
        self.assertEqual(
            t.footer(3700.0),
            "1h 1m · searched 1 pattern · listed 1 directory · "
            "searched memories · called notes 2 times · wrote 1 · "
            "called fetch 1 time · 1 denied",
        )

    def test_nothing_ran(self):
        self.assertEqual(live.Turn(started=0.0).footer(9.0), "9s")


class TheLine(unittest.TestCase):
    def test_before_the_first_call_it_is_empty(self):
        # Telegram draws "Thinking…" for an empty draft itself.
        t = live.Turn(started=0.0)
        self.assertEqual(t.text(3.0), "")
        t.on_think()
        self.assertEqual(t.text(4.0), "")

    def test_the_doing_then_the_counts_and_the_clock(self):
        t = live.Turn(started=0.0)
        _call(t, "read", "read_file")
        t.on_call(
            "Running the suite to see which tests fail", "command", "bash"
        )
        self.assertEqual(
            t.text(42.0),
            "Running the suite to see which tests fail\n"
            "read 1 file · ran 1 command · 0:42",
        )

    def test_a_thought_after_a_call(self):
        t = live.Turn(started=0.0)
        _call(t, "read", "read_file")
        t.on_think()
        self.assertEqual(t.text(65.0), "Thinking…\nread 1 file · 1:05")

    def test_a_call_with_no_doing_names_its_tool(self):
        t = live.Turn(started=0.0)
        t.on_call("", None, "present_file")
        self.assertTrue(t.text(1.0).startswith("Using present_file\n"))


class PaceKeepsTheRate(unittest.TestCase):
    def test_a_change_waits_a_second(self):
        p = live.Pace(min_gap=1.0, resend=25.0)
        self.assertTrue(p.due("a", 0.0))
        self.assertFalse(p.due("b", 0.4))
        self.assertTrue(p.due("b", 1.1))

    def test_unchanged_is_sent_again_at_25(self):
        p = live.Pace(min_gap=1.0, resend=25.0)
        self.assertTrue(p.due("a", 0.0))
        self.assertFalse(p.due("a", 24.0))
        self.assertTrue(p.due("a", 25.1))

    def test_backoff_holds_it(self):
        p = live.Pace(min_gap=1.0, resend=25.0)
        self.assertTrue(p.due("a", 0.0))
        p.backoff(5, now=0.5)
        self.assertFalse(p.due("b", 3.0))
        self.assertFalse(p.due("b", 5.4))
        # The send the 429 refused never landed: the same text is due.
        self.assertTrue(p.due("a", 5.6))

    def test_backoff_from_the_last_time_it_was_asked(self):
        p = live.Pace()
        self.assertTrue(p.due("a", 10.0))
        p.backoff(2)
        self.assertFalse(p.due("b", 11.5))
        self.assertTrue(p.due("b", 12.1))


if __name__ == "__main__":
    unittest.main()

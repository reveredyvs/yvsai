"""`!cmd` runs a shell command, which is what it says it does."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.shellkb import SHELL  # noqa: E402
from yvsai.tools import sudo as sudo_mod  # noqa: E402
from yvsai.tools.builtin import run_interruptible  # noqa: E402


def run(line: str) -> str:
    """What `!line` now does, as Repl.shell does it."""
    cmd, env = sudo_mod.rewrite_line(line)
    return run_interruptible([SHELL, "-c", cmd], timeout=20, env=env).stdout


class TheShellIsAShell(unittest.TestCase):
    def test_a_pipe_is_a_pipe(self):
        self.assertEqual(run("echo one | tr a-z A-Z").strip(), "ONE")

    def test_head_actually_truncates(self):
        self.assertEqual(
            run("printf 'a\\nb\\nc\\n' | head -2").split(), ["a", "b"]
        )

    def test_and_and_runs_both(self):
        self.assertEqual(run("echo a && echo b").split(), ["a", "b"])

    def test_a_redirect_redirects(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            run(f"echo written > {d}/f.txt")
            self.assertEqual(
                (Path(d) / "f.txt").read_text().strip(), "written"
            )

    def test_a_variable_expands(self):
        self.assertEqual(run("X=7; echo $X").strip(), "7")

    def test_quoted_text_is_still_one_argument(self):
        self.assertEqual(run("echo 'a  b'").rstrip("\n"), "a  b")


class SudoStillGetsItsFlags(unittest.TestCase):
    def test_the_flags_go_in_after_sudo(self):
        line, env = sudo_mod.rewrite_line("sudo apt update")
        self.assertEqual(line, "sudo -k -A apt update")
        self.assertIn("SUDO_ASKPASS", env)

    def test_a_pipe_after_sudo_survives(self):
        """The reason this is not done through an argv: shlex.join would quote
        the pipe and it would stop being one."""
        line, _ = sudo_mod.rewrite_line("sudo cat /etc/hosts | grep local")
        self.assertEqual(line, "sudo -k -A cat /etc/hosts | grep local")

    def test_flags_already_there_are_not_repeated(self):
        line, _ = sudo_mod.rewrite_line("sudo -k -A id")
        self.assertEqual(line, "sudo -k -A id")

    def test_a_line_that_is_not_sudo_is_untouched(self):
        line, env = sudo_mod.rewrite_line("echo sudo is a word here")
        self.assertEqual(line, "echo sudo is a word here")
        self.assertEqual(env, {})

    def test_a_command_merely_containing_sudo_is_untouched(self):
        # Command position, not a word
        line, _ = sudo_mod.rewrite_line("git commit -m 'fix sudo path'")
        self.assertEqual(line, "git commit -m 'fix sudo path'")


if __name__ == "__main__":
    unittest.main()


class TheOutputIsOnScreen(unittest.TestCase):
    """A `!` command's output is drawn under its row, open."""

    def setUp(self):
        import re

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        self.render = render
        prev = render._width_hook, render._transcript, render._sink
        self.addCleanup(self._restore, prev)
        self.tr = Transcript()
        render.set_width_hook(lambda: 100)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.T = theme.get("fool")
        self.ansi = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")

    def _restore(self, prev):
        hook, tr, sink = prev
        self.render.set_width_hook(hook)
        self.render.set_transcript(tr)
        self.render.set_sink(sink)
        self.render.end_batch()

    def run_bang(self, line: str) -> str:
        from types import SimpleNamespace as NS

        from yvsai.app import Repl

        app = NS(
            t=self.T,
            _remember_turn=lambda m: None,
            _shell_summary=Repl._shell_summary,
            _shell_view=Repl._shell_view,
        )
        Repl.shell(app, line)
        return "\n".join(
            ln.rstrip()
            for ln in self.ansi.sub("", self.tr._compose()).split("\n")
            if ln.strip()
        )

    def body(self, shown: str) -> str:
        """What is drawn under the row: the command is on the row, so a word it
        holds proves nothing there."""
        return "\n".join(shown.splitlines()[1:])

    def test_the_output_shows_under_the_row(self):
        shown = self.run_bang("printf '%s\\n' al''pha be''ta")
        self.assertIn("exit 0", shown.splitlines()[0])
        self.assertIn("alpha", self.body(shown))
        self.assertIn("beta", self.body(shown))

    def test_a_failure_says_its_status_and_shows_its_tail(self):
        shown = self.run_bang("printf 'o%sps\\n' o; false")
        self.assertIn("exit 1", shown.splitlines()[0])
        self.assertIn("oops", self.body(shown))

    def test_nothing_printed_opens_no_body(self):
        shown = self.run_bang("true")
        self.assertIn("Shell", shown)
        self.assertEqual(len(shown.splitlines()), 1, shown)


class WhichMarkWakesTheModel(unittest.TestCase):
    """`!cmd` runs and gives the model a turn to read it; `!!cmd` runs and is
    recorded for its next turn."""

    def ran(self, line: str) -> list:
        from types import SimpleNamespace as NS

        from yvsai.app import Repl

        calls = []
        app = NS(
            t=None,
            timestamps=False,
            shell=lambda cmd, wake=False: calls.append((cmd, wake)),
        )
        from unittest import mock

        with mock.patch("yvsai.app.render.user_line"):
            Repl._run_bang(app, line)
        return calls

    def test_one_mark_wakes_the_model(self):
        self.assertEqual(self.ran("!ls -la"), [("ls -la", True)])

    def test_two_marks_do_not(self):
        self.assertEqual(self.ran("!!ls -la"), [("ls -la", False)])

"""Grep honours a directory-component glob relative to the search root."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.tools.builtin import Grep


class DirGlob(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="yvsai-grepglob-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        (self.d / "web/static/js/views").mkdir(parents=True)
        (self.d / "web/static/js/views/browse.js").write_text(
            "function browse(){ return 1 }\n"
        )
        (self.d / "web/static/js/other.js").write_text("const x = 2\n")
        self.root = str(self.d / "web/static/js")
        self.g = Grep()

    def test_dir_glob_finds_the_file_under_that_dir(self):
        out = self.g.run(pattern="browse", path=self.root, glob="views/*.js")
        self.assertIn("browse.js", out)

    def test_dir_glob_excludes_files_outside_that_dir(self):
        # a match for 'x' exists in other.js but not under views/
        out = self.g.run(pattern="const", path=self.root, glob="views/*.js")
        self.assertNotIn("other.js", out)

    def test_unanchored_glob_still_matches_at_any_depth(self):
        out = self.g.run(pattern="browse", path=self.root, glob="*.js")
        self.assertIn("browse.js", out)

    def test_dir_glob_in_files_mode(self):
        out = self.g.run(
            pattern="browse",
            path=self.root,
            glob="views/*.js",
            output_mode="files_with_matches",
        )
        self.assertIn("browse.js", out)


class APipeNamedAsThePath(unittest.TestCase):
    """A directory was never affected: both walks skip what is not a regular
    file."""

    def setUp(self):
        import os

        self.d = Path(tempfile.mkdtemp(prefix="yvsai-greppipe-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.pipe = self.d / "pipe.txt"
        os.mkfifo(self.pipe)
        (self.d / "real.txt").write_text("needle here\n")
        self.g = Grep()

    def bounded(self, fn, wall=4.0):
        import threading

        box = {}
        t = threading.Thread(
            target=lambda: box.setdefault("out", fn()), daemon=True
        )
        t.start()
        t.join(wall)
        if t.is_alive():
            from yvsai.tools import builtin

            builtin.abort_walks()
            self.addCleanup(builtin.resume_walks)
            t.join(5)
            self.fail("grep parked on a pipe")
        return box["out"]

    def test_it_is_refused_and_not_opened(self):
        out = self.bounded(
            lambda: self.g.run(pattern="needle", path=str(self.pipe))
        )
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("not a regular file", out)

    def test_and_the_same_without_ripgrep(self):
        from unittest import mock

        with mock.patch.object(shutil, "which", lambda *_a, **_k: None):
            out = self.bounded(
                lambda: self.g.run(pattern="needle", path=str(self.pipe))
            )
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("not a regular file", out)

    def test_the_control_a_pipe_inside_a_searched_folder_is_passed_by(self):
        from unittest import mock

        for rg in (True, False):
            with self.subTest(rg=rg):
                which = shutil.which if rg else (lambda *_a, **_k: None)
                with mock.patch.object(shutil, "which", which):
                    out = self.bounded(
                        lambda: self.g.run(pattern="needle", path=str(self.d))
                    )
                self.assertIn("real.txt", out)
                self.assertNotIn("pipe.txt", out)


if __name__ == "__main__":
    unittest.main()


class APatternRipgrepRefusesIsNotAbsence(unittest.TestCase):
    """Rg's exit code was never read, so "it failed" and "it found nothing"
    were the same answer."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="yvsai-grepbad-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        (self.d / "a.txt").write_text("foobar\nplain line\n")
        self.g = Grep()

    def test_an_unclosed_group_is_reported_as_a_bad_expression(self):
        out = self.g.run(pattern="(unclosed", path=str(self.d))
        self.assertIn("error", out.lower())
        self.assertNotIn("no matches", out.lower())

    def test_a_lookahead_rg_cannot_do_is_run_by_python_instead(self):
        """The payoff for falling through rather than surfacing rg's error: a
        pattern that is valid where it lands still works."""
        out = self.g.run(pattern="foo(?=bar)", path=str(self.d))
        self.assertIn("a.txt", out)

    def test_a_pattern_that_is_genuinely_absent_still_says_no_matches(self):
        out = self.g.run(pattern="nowhere_at_all", path=str(self.d))
        self.assertIn("no matches", out.lower())


class EscBreaksTheWalk(unittest.TestCase):
    """The one site where a flag is the right instrument."""

    def setUp(self):
        from yvsai.tools import builtin

        self.b = builtin
        builtin.resume_walks()
        self.addCleanup(builtin.resume_walks)
        self.d = Path(tempfile.mkdtemp(prefix="yvsai-walkstop-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        for i in range(50):
            (self.d / f"f{i:03d}.txt").write_text("needle\n")

    def test_the_walk_stops_yielding(self):
        seen = []
        for i, path in enumerate(self.b.walk_files(self.d)):
            seen.append(path)
            if i == 2:
                self.b.abort_walks()
        self.assertLess(len(seen), 50, "it walked the whole tree after a stop")

    def test_a_walk_nobody_stopped_still_finishes(self):
        """The control, and the one that matters: a walk that stopped on
        anything but the flag would pass the test above and break every search
        in the program."""
        self.assertEqual(len(list(self.b.walk_files(self.d))), 50)

    def test_grep_says_it_stopped_rather_than_no_matches(self):
        """A stop is not an absence."""
        self.b.abort_walks()
        out = Grep().run(pattern="needle", path=str(self.d))
        self.assertNotIn("no matches", out)
        self.assertIn("stopped", out)

    def test_glob_says_the_same(self):
        self.b.abort_walks()
        out = self.b.Glob().run(pattern="*.txt", path=str(self.d))
        self.assertNotIn("nothing", out.lower())
        self.assertIn("stopped", out)

    def test_the_key_is_wired_to_it(self):
        import inspect

        from yvsai.app import Repl

        stop = inspect.getsource(Repl._on_interrupt)
        self.assertIn("abort_walks()", stop)
        start = inspect.getsource(Repl._submit)
        self.assertIn("resume_walks()", start)

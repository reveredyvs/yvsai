"""A search that answers about the whole tree, not about its first file."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.builtin import Grep, spread  # noqa: E402


def _lines(spec):
    out = []
    for path, n in spec.items():
        for i in range(1, n + 1):
            out.append(f"{path}:{i}:match {i}")
    return out


class EveryMatchingFileIsRepresented(unittest.TestCase):
    def test_the_budget_is_shared_not_taken_by_the_first_file(self):
        kept, _dropped, files = spread(
            _lines({"a.txt": 150, "b.txt": 150, "c.txt": 150}), 30
        )
        seen = {ln.split(":", 1)[0] for ln in kept}
        self.assertEqual(seen, {"a.txt", "b.txt", "c.txt"})

    def test_it_is_shared_evenly(self):
        kept, _d, _f = spread(
            _lines({"a.txt": 150, "b.txt": 150, "c.txt": 150}), 30
        )
        counts = {}
        for ln in kept:
            counts[ln.split(":", 1)[0]] = (
                counts.get(ln.split(":", 1)[0], 0) + 1
            )
        self.assertEqual(sorted(counts.values()), [10, 10, 10])

    def test_a_file_with_few_matches_keeps_all_of_them(self):
        """Spreading must not starve a small file to be fair to a big one."""
        kept, _d, _f = spread(_lines({"big.txt": 500, "small.txt": 2}), 20)
        small = [ln for ln in kept if ln.startswith("small")]
        self.assertEqual(len(small), 2)

    def test_leftover_budget_goes_to_the_files_that_have_more(self):
        kept, _d, _f = spread(_lines({"big.txt": 500, "small.txt": 2}), 20)
        self.assertEqual(len(kept), 20)

    def test_order_within_a_file_is_preserved(self):
        kept, _d, _f = spread(_lines({"a.txt": 10}), 5)
        nums = [int(ln.split(":")[1]) for ln in kept]
        self.assertEqual(nums, sorted(nums))

    def test_everything_fits_means_nothing_is_dropped(self):
        lines = _lines({"a.txt": 3, "b.txt": 4})
        kept, dropped, files = spread(lines, 100)
        self.assertEqual(kept, lines)
        self.assertEqual(dropped, 0)
        self.assertEqual(files, 2)

    def test_it_counts_what_it_dropped_and_from_how_many_files(self):
        _k, dropped, files = spread(
            _lines({"a.txt": 150, "b.txt": 150, "c.txt": 150}), 30
        )
        self.assertEqual(dropped, 420)
        self.assertEqual(files, 3)


class ItSurvivesTheOutputItIsGiven(unittest.TestCase):
    def test_an_empty_result(self):
        self.assertEqual(spread([], 100), ([], 0, 0))

    def test_lines_with_no_path_are_kept_not_dropped(self):
        """Context lines and rg separators do not carry `path:line:`."""
        kept, _d, _f = spread(["--", "no colon here"], 100)
        self.assertEqual(len(kept), 2)

    def test_a_windows_style_path_is_not_split_on_its_drive_letter(self):
        kept, _d, files = spread(["C:/x/a.txt:3:hit", "C:/x/a.txt:9:hit"], 100)
        self.assertEqual(files, 1)
        self.assertEqual(len(kept), 2)


class TheSkipListIsTheRealOne(unittest.TestCase):
    def test_rg_is_told_about_every_skipped_directory(self):
        import inspect

        from yvsai.tools.builtin import SKIP_DIRS, Grep

        src = inspect.getsource(Grep.run)
        self.assertIn("SKIP_DIRS", src, "the rg path hardcoded five of them")
        self.assertGreater(len(SKIP_DIRS), 5)

    def test_the_python_fallback_filters_too(self):
        import inspect

        from yvsai.tools.builtin import Grep

        src = inspect.getsource(Grep.run)
        self.assertIn("walk_files", src)
        self.assertNotIn("root.rglob(", src)


if __name__ == "__main__":
    unittest.main()


class ASkipListSaysWhereNotToDescend(unittest.TestCase):
    def _globs(self, root: str) -> list[str]:
        from yvsai.tools.builtin import skip_globs

        return skip_globs(root)

    def test_an_ordinary_root_still_excludes_everything(self):
        from yvsai.tools.builtin import SKIP_DIRS

        self.assertEqual(len(self._globs("/home/u/proj")), len(SKIP_DIRS))

    def test_a_root_inside_a_skipped_directory_does_not_exclude_itself(self):
        globs = self._globs("/home/u/proj/.worktrees/thing")
        self.assertNotIn("!**/.worktrees/**", globs)

    def test_but_it_still_excludes_the_others(self):
        globs = self._globs("/home/u/proj/.worktrees/thing")
        self.assertIn("!**/node_modules/**", globs)
        self.assertIn("!**/.git/**", globs)

    def test_a_root_named_build_can_be_searched(self):
        """`build` is on the list and is also a perfectly good place to point a
        search at."""
        self.assertNotIn("!**/build/**", self._globs("/srv/build"))

    def test_several_skipped_components_are_all_spared(self):
        globs = self._globs("/home/u/.venv/lib/node_modules/pkg")
        self.assertNotIn("!**/.venv/**", globs)
        self.assertNotIn("!**/node_modules/**", globs)

    def test_it_finds_what_bash_finds(self):
        """The reported failure, end to end."""
        import subprocess
        import tempfile
        from pathlib import Path

        from yvsai.tools.builtin import Grep

        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / ".worktrees" / "proj"
            root.mkdir(parents=True)
            (root / "detect.py").write_text(
                "def same_domain(a, b):\n    ...\n"
            )
            plain = subprocess.run(
                ["grep", "-rn", "same_domain", str(root)],
                capture_output=True,
                text=True,
            ).stdout
            self.assertIn("same_domain", plain, "grep itself found nothing")
            out = Grep().run(pattern="same_domain", path=str(root))
            self.assertIn("same_domain", out, f"the tool disagreed: {out!r}")


class OutputModes(unittest.TestCase):
    """Grep should be able to say *where* and *how many* without dumping every
    match."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = Grep()
        self.root = self.tmp.name
        for name, text in {
            "a.py": "def foo():\n    return 1\n",
            "b.py": "def bar():\n    return foo()\n",
            "c.txt": "no match here\n",
        }.items():
            with open(os.path.join(self.root, name), "w") as fh:
                fh.write(text)

    def test_files_with_matches_lists_only_filenames(self):
        out = self.tool.run(
            pattern="foo", path=self.root, output_mode="files_with_matches"
        )
        lines = [ln for ln in out.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2)  # a.py and b.py
        self.assertTrue(all(ln.endswith(".py") for ln in lines))
        self.assertNotIn(":", lines[0])  # no line numbers

    def test_count_mode_reports_matches_per_file(self):
        out = self.tool.run(
            pattern="return", path=self.root, output_mode="count"
        )
        self.assertIn("a.py:1", out)
        self.assertIn("b.py:1", out)
        self.assertNotIn("c.txt", out)  # zero matches omitted

    def test_content_mode_is_the_default(self):
        out = self.tool.run(pattern="foo", path=self.root)
        self.assertIn("a.py:1:def foo", out)  # path:line:content


class LiteralAndColumns(unittest.TestCase):
    """Literal mode treats the pattern as a fixed string (no regex), and long
    lines are truncated with an explicit signal rather than silently."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = Grep()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "x.py"), "w") as fh:
            fh.write("a.b.c\n")  # '.' is a regex wildcard

    def test_literal_mode_matches_the_dot_as_a_literal(self):
        # 'a.b.c' as a regex matches 'axbxc' too; as literal it must
        # not.
        with open(os.path.join(self.root, "y.py"), "w") as fh:
            fh.write("axbxc\n")
        out = self.tool.run(pattern="a.b.c", path=self.root, literal=True)
        self.assertIn("x.py", out)
        self.assertNotIn("y.py", out)

    def test_regex_mode_still_treats_dot_as_wildcard(self):
        out = self.tool.run(pattern="a.b.c", path=self.root, literal=False)
        self.assertIn("x.py", out)

    def test_long_lines_are_truncated_with_a_signal(self):
        long = "x" * 2000 + "END"
        with open(os.path.join(self.root, "long.py"), "w") as fh:
            fh.write(long + "\n")
        out = self.tool.run(pattern="END", path=self.root)
        self.assertIn("truncated", out)
        # The matched line (after the path:line: prefix) is cut to
        # ~500.
        line = out.splitlines()[0]
        content = line.split(":", 2)[2]
        self.assertLessEqual(len(content), 501)
        self.assertGreater(len(content), 480)


class CountIsNotCappedByPerFile(unittest.TestCase):
    """`rg -c` counts matching lines up to the `-m` cap."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = Grep()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "big.py"), "w") as fh:
            for i in range(300):
                fh.write(f"match {i}\n")

    def test_count_reports_the_true_total_over_the_per_file_cap(self):
        out = self.tool.run(
            pattern="match", path=self.root, output_mode="count"
        )
        self.assertIn("big.py:300", out)


class FallbackTruncatesLongLines(unittest.TestCase):
    """The pure-Python path (no ripgrep) must truncate long lines with the same
    explicit signal as the rg path."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = Grep()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "long.py"), "w") as fh:
            fh.write("x" * 2000 + "END\n")

    def test_the_fallback_signals_truncation(self):
        import shutil

        real_which = shutil.which
        shutil.which = lambda *a, **k: None  # force the pure-python path
        try:
            out = self.tool.run(pattern="END", path=self.root)
        finally:
            shutil.which = real_which
        self.assertIn("truncated", out)

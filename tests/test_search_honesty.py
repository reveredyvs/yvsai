"""What grep and glob do not find, and whether they admit it."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

HAVE_RG = bool(__import__("shutil").which("rg"))


def tree() -> str:
    """One tree with a needle in six places, five of them findable."""
    d = tempfile.mkdtemp()
    p = Path(d)
    subprocess.run(["git", "init", "-q", d], check=False)
    (p / "sub").mkdir()
    (p / "node_modules").mkdir()
    (p / "plain.txt").write_text("NEEDLE here\n")
    (p / ".hidden.txt").write_text("NEEDLE hidden\n")
    (p / "secret.log").write_text("NEEDLE ignored\n")
    (p / "sub" / "deep.txt").write_text("NEEDLE nested\n")
    (p / "node_modules" / "pkg.txt").write_text("NEEDLE vendored\n")
    (p / "bin.dat").write_bytes(b"NEEDLE\x00binary")
    (p / ".gitignore").write_text("*.log\n")
    return d


def run_grep(path: str, engine: str) -> set[str]:
    """The tool, forced onto one engine."""
    import shutil

    import yvsai.tools.builtin as B

    real = shutil.which
    if engine == "python":
        shutil.which = lambda n, *a, **k: None
    try:
        out = B.Grep().run(pattern="NEEDLE", path=path)
    finally:
        shutil.which = real
    return {
        ln.split(":")[0].rsplit("/", 1)[-1]
        for ln in out.splitlines()
        if "/" in ln
    }


class BothEnginesAgree(unittest.TestCase):
    """The bug: `shutil.which("rg")` chose between two different tools."""

    def setUp(self):
        self.d = tree()

    def test_the_python_fallback_finds_all_five(self):
        got = run_grep(self.d, "python")
        self.assertEqual(
            got,
            {"plain.txt", ".hidden.txt", "secret.log", "deep.txt", "bin.dat"},
            got,
        )

    @unittest.skipUnless(HAVE_RG, "ripgrep not installed")
    def test_ripgrep_finds_the_same_five(self):
        self.assertEqual(run_grep(self.d, "rg"), run_grep(self.d, "python"))

    def test_the_vendored_copy_is_skipped_by_both(self):
        # The control.
        for engine in ("python", "rg") if HAVE_RG else ("python",):
            with self.subTest(engine=engine):
                self.assertNotIn("pkg.txt", run_grep(self.d, engine))

    def test_a_gitignored_file_is_findable(self):
        for engine in ("python", "rg") if HAVE_RG else ("python",):
            with self.subTest(engine=engine):
                self.assertIn("secret.log", run_grep(self.d, engine))


class ABinaryMatchIsNamedNotPasted(unittest.TestCase):
    """Rg skipped it silently; the fallback printed its bytes."""

    def setUp(self):
        self.d = tree()

    def _out(self, engine: str) -> str:
        import shutil

        import yvsai.tools.builtin as B

        real = shutil.which
        if engine == "python":
            shutil.which = lambda n, *a, **k: None
        try:
            return B.Grep().run(pattern="NEEDLE", path=self.d)
        finally:
            shutil.which = real

    def test_the_file_is_named(self):
        for engine in ("python", "rg") if HAVE_RG else ("python",):
            with self.subTest(engine=engine):
                self.assertIn("bin.dat", self._out(engine))

    def test_the_bytes_are_not_in_the_output(self):
        for engine in ("python", "rg") if HAVE_RG else ("python",):
            with self.subTest(engine=engine):
                self.assertNotIn("\x00", self._out(engine))

    def test_binary_is_decided_by_content_not_by_suffix(self):
        # .dat is in no suffix list. The fallback read it as text and
        # matched; rg skipped it.
        from yvsai.tools.builtin import _is_binary

        p = Path(self.d)
        self.assertTrue(_is_binary(p / "bin.dat"))
        self.assertFalse(_is_binary(p / "plain.txt"))


class GlobDoesNotOverstateItsCount(unittest.TestCase):
    """ "4000 matches" for 4,200 files, with a straight face."""

    @classmethod
    def setUpClass(cls):
        from yvsai.tools.builtin import WALK_CAP

        cls.d = tempfile.mkdtemp()
        for i in range(WALK_CAP + 200):
            (Path(cls.d) / f"f{i}.txt").write_text("x")

    def test_the_count_is_marked_as_a_floor(self):
        from yvsai.tools.builtin import Glob

        head = Glob().run(pattern="*.txt", path=self.d).splitlines()[0]
        self.assertIn("+", head)
        self.assertIn("floor", head)

    def test_a_small_result_is_not_marked(self):
        # The control. Marking every count would be the same lie
        # inverted, and would make the mark mean nothing.
        from yvsai.tools.builtin import Glob

        d = tempfile.mkdtemp()
        (Path(d) / "one.txt").write_text("x")
        head = Glob().run(pattern="*.txt", path=d).splitlines()[0]
        self.assertNotIn("+", head)
        self.assertNotIn("floor", head)

    def test_the_cap_is_one_constant(self):
        import inspect

        from yvsai.tools import builtin as B

        self.assertIn("WALK_CAP", inspect.getsource(B.Glob.run))
        self.assertEqual(
            inspect.signature(B.walk_files).parameters["cap"].default,
            B.WALK_CAP,
        )


class GlobTakesTheArgumentsGrepAlreadyHad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        for n in ("Upper.PY", ".hidden.py", "a.py", "b.py", "c.py"):
            (Path(cls.d) / n).write_text("x")

    def run_glob(self, **kw) -> str:
        from yvsai.tools.builtin import Glob

        return Glob().run(path=self.d, **kw)

    def test_ignore_case_finds_the_shouted_suffix(self):
        self.assertIn(
            "Upper.PY", self.run_glob(pattern="*.py", ignore_case=True)
        )

    def test_case_still_matters_by_default(self):
        # The control.
        self.assertNotIn("Upper.PY", self.run_glob(pattern="*.py"))

    def test_a_hidden_file_never_needed_a_dot(self):
        self.assertIn(".hidden.py", self.run_glob(pattern="*.py"))

    def test_limit_shows_more(self):
        from yvsai.tools.builtin import GLOB_SHOWN

        rows = self.run_glob(pattern="*.py", limit=GLOB_SHOWN + 2)
        self.assertGreaterEqual(
            len([r for r in rows.splitlines() if "/" in r]), 4
        )

    def test_limit_is_bounded(self):
        from yvsai.tools.builtin import MAX_MATCHES, Glob
        import inspect

        src = inspect.getsource(Glob.run)
        self.assertIn("min(MAX_MATCHES", src)
        self.assertGreater(MAX_MATCHES, 0)


class ASymlinkedFileIsFound(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = Path(self.d)
        (p / "real").mkdir()
        (p / "real" / "target.txt").write_text("hi")
        os.symlink("real/target.txt", p / "link.txt")
        os.symlink("real", p / "linkdir")

    def test_the_symlinked_file_is_listed(self):
        from yvsai.tools.builtin import Glob

        self.assertIn("link.txt", Glob().run(pattern="*.txt", path=self.d))

    def test_the_symlinked_directory_is_not_descended(self):
        # The real limit, and the reason: a symlink loop is an infinite
        # walk. `linkdir/target.txt` must not appear beside the two.
        from yvsai.tools.builtin import Glob

        out = Glob().run(pattern="*.txt", path=self.d)
        self.assertNotIn("linkdir/", out)


if __name__ == "__main__":
    unittest.main()

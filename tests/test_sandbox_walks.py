"""A search that starts above a hidden place does not walk into it."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from yvsai import paths
from yvsai.core import sandbox
from yvsai.tools import builtin

HAVE_RG = shutil.which("rg") is not None


class _Tree(unittest.TestCase):
    """A working folder holding a hidden dot-directory, a hidden plain one, a
    hidden file, this program's state directory and one ordinary file."""

    def setUp(self):
        was = (
            sandbox.mode,
            sandbox.extra_roots,
            sandbox.delegation,
            sandbox.hide,
            sandbox.extra_reads,
        )
        self.addCleanup(
            lambda: sandbox.configure(*was[:3], secrets=was[3], read=was[4])
        )
        self.addCleanup(
            os.environ.__setitem__, "YVSAI_HOME", os.environ["YVSAI_HOME"]
        )
        self.work = Path(tempfile.mkdtemp(prefix="walks-")).resolve()
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)
        (self.work / ".ssh").mkdir()
        (self.work / ".ssh" / "id").write_text("TOPSECRET-dotdir\n")
        (self.work / "vault").mkdir()
        (self.work / "vault" / "pem").write_text("TOPSECRET-plaindir\n")
        (self.work / ".netrc").write_text("TOPSECRET-file\n")
        (self.work / "notes.txt").write_text("TOPSECRET-open\n")
        self.home = self.work / "state"
        self.home.mkdir()
        os.environ["YVSAI_HOME"] = str(self.home)
        paths.keys_file().write_text("TOPSECRET-keys\n")
        (self.home / "yvsai.db").write_text("TOPSECRET-db\n")
        self.hide = f"{self.work}/.ssh {self.work}/vault {self.work}/.netrc"

    def fence(self, mode="workspace"):
        sandbox.configure(mode, "", "deny", secrets=self.hide, read="")

    def grep(self, rg: bool, **kw):
        if rg and not HAVE_RG:
            self.skipTest("no ripgrep on this machine")
        real = shutil.which
        which = (
            real
            if rg
            else (lambda n, *a, **k: None if n == "rg" else real(n, *a, **k))
        )
        with mock.patch.object(builtin.shutil, "which", which):
            return builtin.Grep().run(
                pattern="TOPSECRET", path=str(self.work), **kw
            )

    HIDDEN = ("dotdir", "plaindir", "TOPSECRET-file", "keys", "TOPSECRET-db")


class GrepDoesNotWalkIn(_Tree):
    def check(self, out):
        self.assertIn("TOPSECRET-open", out)
        for word in self.HIDDEN:
            self.assertNotIn(word, out)

    def test_with_ripgrep(self):
        self.fence()
        self.check(self.grep(rg=True))

    def test_with_the_python_walk(self):
        self.fence()
        self.check(self.grep(rg=False))

    def test_listing_files_names_none_of_them(self):
        self.fence()
        for rg in (True, False):
            with self.subTest(rg=rg):
                out = self.grep(rg=rg, output_mode="files_with_matches")
                self.assertIn("notes.txt", out)
                for name in ("id", "pem", ".netrc", "keys.json", "yvsai.db"):
                    self.assertNotIn(f"/{name}", out)

    def test_the_control_with_the_fence_off_it_finds_them(self):
        """What makes the two tests above mean something: the same search,
        unfenced, does print the hidden files."""
        sandbox.configure("off", "", "deny", secrets=self.hide, read="")
        out = self.grep(rg=True)
        self.assertIn("TOPSECRET-file", out)
        self.assertIn("TOPSECRET-plaindir", out)

    def test_under_readonly_the_hidden_and_the_keys_stay_out(self):
        """`readonly` reads the disk, and the namespace still masks
        `sandbox_hide` and the key store there; the search does too."""
        self.fence("readonly")
        for rg in (True, False):
            with self.subTest(rg=rg):
                out = self.grep(rg=rg)
                self.assertIn("TOPSECRET-open", out)
                for word in ("dotdir", "plaindir", "TOPSECRET-file", "keys"):
                    self.assertNotIn(word, out)

    def test_a_hidden_name_that_reads_as_a_glob_is_still_kept_out(self):
        """Ripgrep is told with globs, and `va[u]lt` as a glob means `vault`:
        escaped, it means the folder called that."""
        odd = self.work / "va[u]lt*"
        odd.mkdir()
        (odd / "pem").write_text("TOPSECRET-oddname\n")
        self.hide += f" '{odd}'"
        self.fence()
        for rg in (True, False):
            with self.subTest(rg=rg):
                out = self.grep(rg=rg)
                self.assertNotIn("oddname", out)
                self.assertNotIn("plaindir", out)
                self.assertIn("TOPSECRET-open", out)

    def test_a_link_to_a_file_outside_is_not_read_through(self):
        """The Python walk lists a link among the files and `open` follows it;
        `read_file` of the same link is refused by the door, and ripgrep never
        follows one."""
        outside = Path(tempfile.mkdtemp(prefix="walks-out-")).resolve()
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        (outside / "far").write_text("TOPSECRET-outside\n")
        os.symlink(outside / "far", self.work / "near")
        self.fence()
        self.assertFalse(sandbox.readable(str(self.work / "near")))
        for rg in (True, False):
            with self.subTest(rg=rg):
                self.assertNotIn("outside", self.grep(rg=rg))

    def test_a_link_to_a_file_inside_is_still_read(self):
        """The control for the one above."""
        os.symlink(self.work / "notes.txt", self.work / "alias.txt")
        self.fence()
        self.assertIn("alias.txt", self.grep(rg=False))


class GlobDoesNotListWhatIsInside(_Tree):
    def glob(self, pattern):
        return builtin.Glob().run(pattern=pattern, path=str(self.work))

    def test_a_hidden_folders_contents_are_not_listed(self):
        self.fence()
        out = self.glob("**/*")
        self.assertIn("notes.txt", out)
        self.assertNotIn("pem", out)
        self.assertNotIn("keys.json", out)
        self.assertNotIn("yvsai.db", out)

    def test_the_control_unfenced_it_lists_them(self):
        sandbox.configure("off", "", "deny", secrets=self.hide, read="")
        self.assertIn("pem", self.glob("**/*"))


class TheGuardCostsNothingWhereNothingIsHidden(_Tree):
    def test_a_folder_holding_nothing_withheld_has_no_guard(self):
        self.fence()
        plain = self.work / "src"
        plain.mkdir()
        self.assertEqual(sandbox.walk_guard(str(plain)), ())

    def test_off_has_none(self):
        sandbox.configure("off", "", "deny", secrets=self.hide, read="")
        self.assertEqual(sandbox.walk_guard(str(self.work)), ())

    def test_it_names_what_is_under_the_folder_and_nothing_else(self):
        self.fence()
        got = set(sandbox.walk_guard(str(self.work)))
        self.assertEqual(
            got,
            {
                str(self.work / ".ssh"),
                str(self.work / "vault"),
                str(self.work / ".netrc"),
                str(self.home),
            },
        )


if __name__ == "__main__":
    unittest.main()

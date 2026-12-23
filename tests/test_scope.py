"""The one project-scope resolver, env-carried like the session."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths


class CurrentScope(unittest.TestCase):
    def setUp(self):
        self._prev = os.environ.get("YVSAI_SCOPE")
        self.addCleanup(self._restore)

    def _restore(self):
        if self._prev is None:
            os.environ.pop("YVSAI_SCOPE", None)
        else:
            os.environ["YVSAI_SCOPE"] = self._prev

    def test_unset_scope_is_global(self):
        os.environ.pop("YVSAI_SCOPE", None)
        self.assertEqual(paths.current_scope(), "global")

    def test_set_and_read(self):
        paths.set_current_scope("github.com/you/repo")
        self.assertEqual(paths.current_scope(), "github.com/you/repo")

    def test_set_empty_clears_to_global(self):
        paths.set_current_scope("x")
        paths.set_current_scope("")
        self.assertEqual(paths.current_scope(), "global")


class ProjectRootDir(unittest.TestCase):
    def setUp(self):
        sandbox_home(self, Path(tempfile.mkdtemp(prefix="yvsai-scope-")))
        self._prev = os.environ.get("YVSAI_SCOPE")
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_SCOPE", self._prev)
                if self._prev is not None
                else os.environ.pop("YVSAI_SCOPE", None)
            )
        )

    def test_root_is_under_home_projects_keyed_by_scope(self):
        paths.set_current_scope("github.com/you/repo")
        self.assertEqual(
            paths.project_root_dir(),
            paths.home() / "projects" / "github.com-you-repo",
        )

    def test_global_scope_has_its_own_bucket(self):
        paths.set_current_scope("")
        self.assertEqual(
            paths.project_root_dir(), paths.home() / "projects" / "global"
        )


class ResolveScope(unittest.TestCase):
    def test_a_git_remote_becomes_the_key(self):
        d = tempfile.mkdtemp(prefix="yvsai-git-")
        subprocess.run(["git", "-C", d, "init", "-q"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                d,
                "remote",
                "add",
                "origin",
                "https://github.com/you/repo.git",
            ],
            check=True,
        )
        self.assertEqual(paths.resolve_scope(Path(d)), "github.com/you/repo")

    def test_a_non_git_dir_is_its_own_directory(self):
        # Was 'global': every folder without a repo shared one bucket,
        # so a new folder's /resume listed unrelated work and its
        # memory bled across.
        d = tempfile.mkdtemp(prefix="yvsai-nogit-")
        self.assertEqual(paths.resolve_scope(Path(d)), str(Path(d).resolve()))

    def test_two_non_git_dirs_are_different_scopes(self):
        a = tempfile.mkdtemp(prefix="yvsai-a-")
        b = tempfile.mkdtemp(prefix="yvsai-b-")
        self.assertNotEqual(
            paths.resolve_scope(Path(a)), paths.resolve_scope(Path(b))
        )


class McpDataDir(unittest.TestCase):
    def setUp(self):
        sandbox_home(self, Path(tempfile.mkdtemp(prefix="yvsai-mcp-")))
        self._psc = os.environ.get("YVSAI_SCOPE")
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_SCOPE", self._psc)
                if self._psc is not None
                else os.environ.pop("YVSAI_SCOPE", None)
            )
        )
        paths.set_current_scope("github.com/you/repo")

    def test_global_by_default_under_home_mcp(self):
        self.assertEqual(
            paths.mcp_data_dir("newsfetch"), paths.home() / "mcp" / "newsfetch"
        )

    def test_scoped_form_under_the_project(self):
        self.assertEqual(
            paths.mcp_data_dir("thing", scoped=True),
            paths.project_root_dir() / "mcp" / "thing",
        )

    def test_a_bad_name_cannot_escape_the_mcp_dir(self):
        # the real property: no path traversal
        d = paths.mcp_data_dir("../../evil")
        self.assertEqual(d.resolve().parent, (paths.home() / "mcp").resolve())


class ThereIsExactlyOneResolver(unittest.TestCase):
    """`resolve_scope` says "the one resolver" and now something checks."""

    SRC = Path(__file__).resolve().parents[1] / "src"

    def test_only_paths_asks_git_for_the_remote(self):
        # Asked as an argv, the shape a call to git takes.
        asks = re.compile(r"""["']remote["']\s*,\s*["']get-url["']""")
        guilty = sorted(
            str(f.relative_to(self.SRC))
            for f in (self.SRC / "yvsai").rglob("*.py")
            if asks.search(f.read_text())
        )
        self.assertEqual(guilty, ["yvsai/paths.py"])

    def test_the_lessons_store_has_no_scope_resolver_of_its_own(self):
        from yvsai.store import lessons

        self.assertFalse(hasattr(lessons, "project_scope"))


if __name__ == "__main__":
    unittest.main()

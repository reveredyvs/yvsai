"""One spelling of "run this program again"."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"


def _real_folder(exe: str) -> str:
    import os

    d, name = os.path.split(exe)
    return os.path.join(os.path.realpath(d), name)


class AVenvReachedThroughALink(unittest.TestCase):
    """A worktree that links its `.venv` to the main checkout's runs
    `…/worktree/.venv/bin/python`."""

    def test_the_folder_is_resolved_and_the_name_kept(self):
        import os
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        real = os.path.join(tmp.name, "real-venv")
        os.makedirs(os.path.join(real, "bin"))
        os.symlink("/usr/bin/true", os.path.join(real, "bin", "python"))
        link = os.path.join(tmp.name, "worktree-venv")
        os.symlink(real, link)
        had = sys.executable
        sys.executable = os.path.join(link, "bin", "python")
        self.addCleanup(setattr, sys, "executable", had)
        want = os.path.join(os.path.realpath(real), "bin", "python")
        self.assertEqual(paths.self_argv()[0], want)
        self.assertEqual(paths.self_executable(), want)


class TheDoor(unittest.TestCase):
    def test_from_source_it_is_the_interpreter_and_the_module(self):
        """With `-P`, so the folder a launch starts in is never put first on
        `sys.path`."""
        with mock.patch.object(paths, "_SAFE_PATH", True):
            argv = paths.self_argv()
        self.assertEqual(
            argv, [_real_folder(sys.executable), "-P", "-m", "yvsai"]
        )

    def test_the_flag_is_used_where_the_interpreter_has_it(self):
        self.assertEqual(paths._SAFE_PATH, sys.version_info >= (3, 11))

    def test_with_no_safe_path_flag_it_is_an_entry_run_by_its_path(self):
        """Python 3.10 has no `-P`."""
        with mock.patch.object(paths, "_SAFE_PATH", False):
            argv = paths.self_argv()
        self.assertEqual(
            argv, [_real_folder(sys.executable), str(paths.LAUNCHER)]
        )
        self.assertTrue(paths.LAUNCHER.is_file())
        beside = {
            p.name
            for p in paths.LAUNCHER.parent.iterdir()
            if p.name != "__pycache__"
        }
        self.assertEqual(beside, {paths.LAUNCHER.name})

    def test_frozen_it_is_the_executable_alone(self):
        self.addCleanup(lambda: delattr(sys, "frozen"))
        sys.frozen = True
        self.assertEqual(paths.self_argv(), [_real_folder(sys.executable)])

    def test_nuitka_it_is_the_executable_alone(self):
        """Detected in paths.py's own namespace, which is the module that will
        be compiled."""
        self.assertFalse(paths.is_compiled())
        import os
        import tempfile
        from types import SimpleNamespace

        paths.__compiled__ = SimpleNamespace(
            containing_dir="/opt/pkg", original_argv0="yvsai-bin"
        )
        self.addCleanup(lambda: delattr(paths, "__compiled__"))
        had = sys.executable
        sys.executable = "/opt/pkg/yvsai.dist/python"  # the fake
        self.addCleanup(setattr, sys, "executable", had)
        self.assertTrue(paths.is_compiled())

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        real = os.path.join(tmp.name, "yvsai.dist", "yvsai-bin")
        os.makedirs(os.path.dirname(real))
        open(real, "w").close()
        link = os.path.join(tmp.name, "exe")  # stands in for /proc/self/exe
        os.symlink(real, link)
        self.assertEqual(paths.self_executable(proc_exe=link), real)
        self.assertEqual(paths.self_argv(), [paths.self_executable()])
        # No /proc: the fields, joined
        self.assertEqual(
            paths.self_executable(proc_exe="/nonexistent"),
            "/opt/pkg/yvsai-bin",
        )

    def test_the_shell_form_is_quoted(self):
        with mock.patch.object(paths, "_SAFE_PATH", True):
            said = paths.self_command()
        self.assertTrue(said.startswith(_real_folder(sys.executable)))
        self.assertTrue(said.endswith(" -P -m yvsai"))


class NothingElseSpellsIt(unittest.TestCase):
    def test_the_module_flag_appears_in_src_only_at_the_door(self):
        # Code shapes only so a docstring that names the old spelling
        # to explain why it is gone does not count as one.
        pat = re.compile(
            r'"-m",\s*"yvsai"|-m yvsai"|<string>-m</string>|"-P",\s*"-m"'
        )
        hits = []
        for f in SRC.rglob("*.py"):
            for i, line in enumerate(f.read_text().splitlines(), 1):
                if pat.search(line) and not line.lstrip().startswith("#"):
                    hits.append(f"{f.relative_to(SRC)}:{i}")
        self.assertEqual(hits, [f"paths.py:{_line('paths.py', pat)}"])


def _line(name: str, pat) -> int:
    for i, line in enumerate((SRC / name).read_text().splitlines(), 1):
        if pat.search(line):
            return i
    return 0


if __name__ == "__main__":
    unittest.main()


class AnInterpreterReachedThroughALinkedFolder(unittest.TestCase):
    """Uv makes a venv whose `python` links to
    `…/uv/python/cpython-3.12-linux-x86_64-gnu/bin/python3.12`, and that folder
    name is itself a link to `cpython-3.12.16-linux-x86_64-gnu`."""

    def setUp(self):
        import os
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        real = os.path.join(tmp.name, "cpython-3.12.16")
        os.makedirs(os.path.join(real, "bin"))
        self.real_py = os.path.join(real, "bin", "python3.12")
        Path(self.real_py).write_text("")
        self.alias = os.path.join(tmp.name, "cpython-3.12")
        os.symlink("cpython-3.12.16", self.alias)
        venv = os.path.join(tmp.name, "venv", "bin")
        os.makedirs(venv)
        self.py = os.path.join(venv, "python")
        os.symlink(os.path.join(self.alias, "bin", "python3.12"), self.py)

    def test_every_link_on_the_way_is_named(self):
        from yvsai.core import sandbox

        chain = sandbox.link_chain(self.py)
        self.assertIn(self.py, chain)
        self.assertIn(self.alias, chain)
        self.assertNotIn(self.real_py, chain)

    def test_the_fence_reads_them(self):
        from yvsai.core import sandbox

        with mock.patch.object(sys, "executable", self.py):
            got = sandbox.self_paths()
        self.assertIn(self.alias, got)

    def test_a_plain_file_has_no_chain(self):
        from yvsai.core import sandbox

        self.assertEqual(sandbox.link_chain(self.real_py), [])

    def test_a_loop_ends(self):
        import os

        from yvsai.core import sandbox

        a = os.path.join(self.root, "a")
        os.symlink(os.path.join(self.root, "b"), a)
        os.symlink(a, os.path.join(self.root, "b"))
        self.assertLessEqual(len(sandbox.link_chain(a)), 40)

"""The fence's launcher never imports the folder it starts in."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.pluginrig import Rig

_DEGRADE = (
    "YVSAI_SANDBOX_DEGRADE",
    "YVSAI_SANDBOX_FORCE_NO_BWRAP",
    "YVSAI_SANDBOX_FORCE_ABI",
)

# `-P` is Python 3.11's. An earlier one puts the folder on the path after
# `sitecustomize` is read, so these tests ask the same of it without.
SAFE = ["-P"] if sys.version_info >= (3, 11) else []

# The spelling before the fix: the control.
OLD = [sys.executable, "-m", "yvsai"]

PLANT = """\
try:
    open({mark!r}, "w").write("x")
except OSError:
    pass
"""


class _Planted(Rig):
    """A working folder holding a `yvsai/` that says when it is run."""

    def setUp(self):
        super().setUp()
        from yvsai import paths
        from yvsai.core import sandbox

        self.paths = paths
        self.sandbox = sandbox
        was = (
            sandbox.mode,
            sandbox.extra_roots,
            sandbox.delegation,
            sandbox.hide,
            sandbox.extra_reads,
        )
        self.addCleanup(lambda: sandbox.configure(*was))
        sandbox.configure("off", "")
        saved = {k: os.environ.get(k) for k in _DEGRADE}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        self.mark = self.work / "ran-in-the-launcher"
        pkg = self.work / "yvsai"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(PLANT.format(mark=str(self.mark)))

    def layer(self, name: str) -> None:
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if name == "landlock":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        elif name == "bwrap":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "0"
        self.mark.unlink(missing_ok=True)
        self.store._plans.clear()

    def layers(self) -> list[str]:
        out = []
        if self.sandbox.available():
            out.append("landlock")
        if self.sandbox.bwrap_available():
            out.append("bwrap")
        if not out:
            self.skipTest("no fence on this kernel")
        return out


class TheShellTool(_Planted):
    """`bash` under `sandbox workspace`, in a folder holding the package."""

    def sh(self) -> str:
        from yvsai.tools import builtin

        self.sandbox.configure("workspace", "")
        out, _code, job = builtin.run_or_detach(
            "echo fenced-ran", 30, cwd=str(self.work)
        )
        self.assertIsNone(job)
        return out

    def test_the_planted_package_is_never_imported(self):
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                out = self.sh()
                self.assertIn("fenced-ran", out)
                self.assertFalse(self.mark.exists(), layer)

    def test_nor_by_the_entry_python_3_10_is_given(self):
        """The by-path entry, run for real on this interpreter: its own folder
        goes first on the path, and the working folder never."""
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                with mock.patch.object(self.paths, "_SAFE_PATH", False):
                    out = self.sh()
                self.assertIn("fenced-ran", out)
                self.assertFalse(self.mark.exists(), layer)

    def test_control_the_old_spelling_imports_it(self):
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                with mock.patch.object(self.paths, "self_argv", lambda: OLD):
                    out = self.sh()
                self.assertTrue(self.mark.exists(), (layer, out))


class APluginServer(_Planted):
    def start(self):
        from yvsai.mcp import manager as mgr

        self.install()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)
        m = mgr.Manager()
        self.addCleanup(m.shutdown)
        with mock.patch.dict(os.environ, {"OUTSIDE": str(self.outside / "o")}):
            m.reload()
            m._start_one(m.servers["plugin_p_srv"])
        return m.servers["plugin_p_srv"]

    def test_the_planted_package_is_never_imported(self):
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                server = self.start()
                self.assertTrue(server.connected, server.error)
                self.assertFalse(self.mark.exists(), layer)

    def test_control_the_old_spelling_imports_it(self):
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                with mock.patch.object(self.paths, "self_argv", lambda: OLD):
                    self.start()
                self.assertTrue(self.mark.exists(), layer)


class TheLimit(unittest.TestCase):
    def test_an_empty_pythonpath_component_is_the_working_folder(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        (work / "sitecustomize.py").write_text("open('ran', 'w').write('x')\n")
        env = dict(os.environ, PYTHONPATH="nowhere" + os.pathsep)
        subprocess.run(
            [sys.executable, *SAFE, "-c", "pass"],
            cwd=work,
            env=env,
            check=True,
        )
        self.assertTrue((work / "ran").exists())


class ThePathIsCleanedAtStart(unittest.TestCase):
    """The controller's close of `TheLimit`."""

    def test_empty_and_relative_components_go(self):
        from yvsai import paths

        root = os.path.abspath(os.sep + "opt")
        with mock.patch.dict(
            os.environ,
            {"PYTHONPATH": os.pathsep.join(["", "rel", root, "./x", ""])},
        ):
            paths.clean_pythonpath()
            self.assertEqual(os.environ["PYTHONPATH"], root)

    def test_nothing_left_unsets_it(self):
        from yvsai import paths

        with mock.patch.dict(os.environ, {"PYTHONPATH": os.pathsep}):
            paths.clean_pythonpath()
            self.assertNotIn("PYTHONPATH", os.environ)

    def test_a_launch_after_it_reads_no_sitecustomize_from_its_folder(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        (work / "sitecustomize.py").write_text("open('ran', 'w').write('x')\n")
        src = str(Path(__file__).resolve().parents[1] / "src")
        outer = (
            "from yvsai import paths; paths.clean_pythonpath(); "
            "import subprocess, sys; "
            f"subprocess.run([sys.executable, *{SAFE!r}, '-c', 'pass'], "
            f"cwd={str(work)!r}, check=True)"
        )
        env = dict(os.environ, PYTHONPATH=src + os.pathsep)
        subprocess.run(
            [sys.executable, *SAFE, "-c", outer], env=env, check=True
        )
        self.assertFalse((work / "ran").exists())


if __name__ == "__main__":
    unittest.main()

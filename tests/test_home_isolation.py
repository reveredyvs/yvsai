"""Where a store writes is decided when it writes, never when it imports."""

from __future__ import annotations

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"


class NoModuleFreezesAPath(unittest.TestCase):
    def _offenders(self) -> list[str]:
        bad = []
        for f in sorted(SRC.rglob("*.py")):
            if f.name == "paths.py":
                continue  # it is the source of the answer
            try:
                tree = ast.parse(f.read_text())
            except SyntaxError:  # pragma: no cover
                continue
            for node in tree.body:  # module level only
                if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                    continue
                for call in ast.walk(node):
                    if not isinstance(call, ast.Call):
                        continue
                    fn = call.func
                    if (
                        isinstance(fn, ast.Attribute)
                        and isinstance(fn.value, ast.Name)
                        and fn.value.id == "paths"
                    ):
                        rel = f.relative_to(SRC.parent)
                        bad.append(f"{rel}:{node.lineno} paths.{fn.attr}()")
        return bad

    def test_none_of_them(self):
        self.assertEqual(
            self._offenders(),
            [],
            "a path resolved at import time follows YVSAI_HOME as it was "
            "then, not as it is when the write happens",
        )


class _TwoHomes(unittest.TestCase):
    """Two throwaway homes, and never the real one."""

    def setUp(self):
        self.a = tempfile.TemporaryDirectory()
        self.b = tempfile.TemporaryDirectory()
        self.addCleanup(self.a.cleanup)
        self.addCleanup(self.b.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        # Restore the variable AND re-ask paths for the answer.
        self.addCleanup(self._restore)

    def _restore(self):
        import importlib

        from yvsai import paths

        if self.prev:
            os.environ["YVSAI_HOME"] = self.prev
        else:
            os.environ.pop("YVSAI_HOME", None)
        importlib.reload(paths)

    def _home(self, which):
        import importlib

        from yvsai import paths

        os.environ["YVSAI_HOME"] = which.name
        importlib.reload(paths)
        return Path(which.name)


# Deliberately no importlib.reload of the stores below.


class ProvidersFollowTheHome(_TwoHomes):
    def test_a_save_lands_where_the_home_now_is(self):
        self._home(self.a)
        from yvsai.backend import providers as prov

        # Imported against home A. The write happens against home B.
        b = self._home(self.b)
        ps = prov.Providers()
        ps.add("deepseek", base_url="https://x/v1", model="v4-flash")
        ps.save()
        self.assertTrue(
            (b / "providers.json").exists(), "it did not write to the new home"
        )
        self.assertFalse(
            (Path(self.a.name) / "providers.json").exists(),
            "it wrote to the home it was imported under",
        )


class TheAllowlistFollowsTheHome(_TwoHomes):
    def test_a_save_lands_where_the_home_now_is(self):
        self._home(self.a)
        from yvsai.tools import permissions as perm

        b = self._home(self.b)
        # A fresh instance, never the module singleton: this file must
        # not leave the shared one holding approvals it collected here.
        perm.Approvals().record_tool("write_file", "/tmp/x", "always")
        self.assertFalse(
            (Path(self.a.name) / "allowlist.json").exists()
            or (Path(self.a.name) / "allowlist.toml").exists(),
            "the permission config was written to the wrong home",
        )
        self.assertTrue(
            (b / "allowlist.json").exists() or (b / "allowlist.toml").exists(),
            "it did not write to the new home",
        )


class MemoryFollowsTheHome(_TwoHomes):
    def test_a_page_lands_where_the_home_now_is(self):
        self._home(self.a)
        from yvsai.core.memory_boot import open_memory

        b = self._home(self.b)
        mem = open_memory("probe")
        self.addCleanup(mem.close)
        self.assertTrue(
            str(mem.global_store.root).startswith(str(b)),
            f"memory is pointed at {mem.global_store.root}, not the home",
        )


if __name__ == "__main__":
    unittest.main()


class NoGitVariableReachesTheSuite(unittest.TestCase):
    """Git runs a hook with GIT_DIR naming the repository it runs in, and the
    pre-push hook runs `make check`."""

    def test_none_survives_the_import(self):
        import subprocess
        import sys

        env = dict(os.environ)
        for name in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY",
            "GIT_CONFIG_PARAMETERS",
        ):
            env[name] = "/nowhere/" + name
        root = Path(__file__).resolve().parent.parent
        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "import os, tests; "
                "print(sorted(k for k in os.environ if k.startswith('GIT_')))",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[]")


class NoKeyringOfThePersonsReachesTheSuite(unittest.TestCase):
    """The key store is the OS keyring wherever one answers, and a throwaway
    HOME does not hide it."""

    def test_the_import_points_the_keyring_nowhere(self):
        import subprocess

        env = {
            k: v
            for k, v in os.environ.items()
            if k != "PYTHON_KEYRING_BACKEND"
        }
        root = Path(__file__).resolve().parent.parent
        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "import tests, keyring; "
                "print(type(keyring.get_keyring()).__module__)",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "keyring.backends.fail")

    def test_a_driven_boot_is_given_the_same(self):
        # The dist smoke run boots through the driver without importing
        # this package, so the driver says it for itself.
        from tests import pty_screen

        saved = os.environ.pop("PYTHON_KEYRING_BACKEND", None)
        try:
            env = pty_screen.boot_env("/nowhere", 80, 24)
        finally:
            if saved is not None:
                os.environ["PYTHON_KEYRING_BACKEND"] = saved
        self.assertEqual(
            env.get("PYTHON_KEYRING_BACKEND"), "keyring.backends.fail.Keyring"
        )


class NoTestLeavesAToolBehind(unittest.TestCase):
    """The registry is one object for the whole process."""

    def test_what_one_test_registers_is_gone_after_it(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        def state():
            return (
                dict(registry.tools),
                dict(registry.parked),
                set(registry.unparked),
                set(registry.held),
                registry.kit_defer_count,
            )

        before = state()

        class Leaky(unittest.TestCase):
            def test_it(self):
                for tl in BUILTIN_TOOLS:
                    registry.add_tool(tl)
                registry.held.add("bash")
                registry.kit_defer_count = 3
                registry.park_extras()

        result = unittest.TestResult()
        Leaky("test_it").run(result)
        self.assertTrue(result.wasSuccessful(), result.errors)
        self.assertEqual(state(), before)


class NoTestLeavesTheEnvironmentChanged(unittest.TestCase):
    """The suite puts the environment back after every test, as it does the
    registry."""

    def test_what_one_test_sets_or_drops_is_put_back(self):
        before = dict(os.environ)

        class Leaky(unittest.TestCase):
            def test_it(self):
                os.environ.pop("YVSAI_SCOPE", None)
                os.environ["YVSAI_LEAKED_BY_A_TEST"] = "1"

        result = unittest.TestResult()
        Leaky("test_it").run(result)
        self.assertTrue(result.wasSuccessful(), result.errors)
        self.assertEqual(dict(os.environ), before)


class NoTestLeavesAStopPushed(unittest.TestCase):
    """The stop key pushes a flag into every module that owns a blocking call
    (`_on_interrupt`), and only the next typed line clears them
    (`Repl._submit`)."""

    def test_a_stop_one_test_pressed_is_gone_after_it(self):
        from yvsai.core import fetching
        from yvsai.core.doctor import providers
        from yvsai.tools import builtin

        class Leaky(unittest.TestCase):
            def test_it(self):
                builtin.abort_walks()
                fetching.abort_live()
                providers.abort()

        result = unittest.TestResult()
        Leaky("test_it").run(result)
        self.assertTrue(result.wasSuccessful(), result.errors)
        self.assertFalse(builtin._WALK_STOP.is_set())
        self.assertFalse(fetching._aborted)
        self.assertFalse(providers._stop.is_set())

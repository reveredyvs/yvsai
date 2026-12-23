"""Two commands that raised on their first line, silently, for a while."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class TheDeadAttributeIsGone(unittest.TestCase):
    def test_nothing_reaches_for_app_memory(self):
        bad = []
        for py in (ROOT / "src").rglob("*.py"):
            for i, line in enumerate(py.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if "app.memory" in line or "self.memory." in line:
                    bad.append(f"{py.relative_to(ROOT)}:{i}: {line.strip()}")
        self.assertEqual(bad, [], "the pages memory replaced this")

    def test_the_pages_memory_is_what_exists(self):
        # The control: proving the name is absent is worth nothing if
        # the replacement is absent too.
        from yvsai.core.memory_boot import Memory

        for m in ("snapshot", "live_slugs"):
            self.assertTrue(hasattr(Memory, m), m)


class TurningToolsOnWorks(unittest.TestCase):
    def app(self):
        import os
        import tempfile

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        from yvsai.ui import theme

        class App:
            t = theme.get(theme.DEFAULT)

            def install_approval_hook(self):
                pass

        # Deliberately has no `memory` attribute
        self.assertFalse(hasattr(App, "memory"))
        return App()

    def run_tools(self, arg):
        import io

        from yvsai.ui import render

        buf = io.StringIO()
        prev = render._sink
        render.set_sink(buf)
        self.addCleanup(render.set_sink, prev)
        from yvsai.commands.tools import cmd_tools

        cmd_tools(self.app(), arg)
        return buf.getvalue()

    def test_on_turns_them_on(self):
        from yvsai.tools.registry import registry

        self.addCleanup(
            setattr, registry, "tools_enabled", registry.tools_enabled
        )
        self.run_tools("on")
        self.assertTrue(registry.tools_enabled)

    def test_off_turns_them_off(self):
        from yvsai.tools.registry import registry

        self.addCleanup(
            setattr, registry, "tools_enabled", registry.tools_enabled
        )
        self.run_tools("on")
        self.run_tools("off")
        self.assertFalse(registry.tools_enabled)

    def test_it_registers_nothing_itself(self):
        # boot() owns the registry. Re-registering here is what put a
        # stale subset on this path.
        import inspect

        from yvsai.commands import tools as T

        self.assertNotIn("add_tool", inspect.getsource(T.cmd_tools))


if __name__ == "__main__":
    unittest.main()


class ParametersAreReadable(unittest.TestCase):
    """Two rows nobody could tell apart."""

    def lines(self, settings=None):
        import tempfile

        from yvsai.ui import render

        prev = render._width_hook
        render.set_width_hook(lambda: 110)
        self.addCleanup(render.set_width_hook, prev)
        os_home = tempfile.mkdtemp()
        import os

        os.environ.setdefault("YVSAI_HOME", os_home)
        from yvsai.app import Repl
        from yvsai.ui import status

        r = Repl.__new__(Repl)
        r.settings = dict(settings or {})
        return status.param_lines(r)

    def test_no_name_is_truncated(self):
        for ln in self.lines():
            name = ln.strip().lstrip("* ").split(" ")[0]
            self.assertNotIn("…", name, ln)

    def test_names_that_share_a_prefix_stay_distinct(self):
        names = {
            ln.strip().lstrip("* ").split(" ")[0]
            for ln in self.lines()
            if ln.strip() and not ln.strip().startswith("*")
        }
        near = sorted(n for n in names if n.startswith("advisor"))
        self.assertGreater(len(near), 1, "no shared-prefix pair to check")
        self.assertEqual(len(near), len(set(near)))

    def test_a_changed_value_is_marked_by_a_shape(self):
        from yvsai.ui import status

        plain = self.lines()
        changed = self.lines({"temperature": 1.9})
        rows = [ln for ln in changed if ln.lstrip().startswith(status.CHANGED)]
        self.assertGreater(
            len(rows),
            len(
                [ln for ln in plain if ln.lstrip().startswith(status.CHANGED)]
            ),
        )
        self.assertTrue(any("temperature" in ln for ln in rows))

    def test_the_mark_is_explained(self):
        # A shape nobody can look up is a decoration.
        self.assertTrue(
            any("differs from the default" in ln for ln in self.lines())
        )

    def test_a_long_value_elides_from_the_middle(self):
        # A path differs at both ends: the subscription command line is
        # a binary and a config file, and cropping either end loses the
        # half that says which.
        long = "/home/sam/CLIProxyAPI/bin/cli-proxy-api -config " + "x" * 300
        rows = [
            ln
            for ln in self.lines({"subscription_cmd": long})
            if "cli-proxy-api" in ln
        ]
        if rows:
            self.assertIn("…", rows[0])
            self.assertTrue(rows[0].rstrip().endswith("x"), rows[0][-20:])


class MaxWithADefaultTakesOneIterable(unittest.TestCase):
    def test_no_call_in_the_tree_does_it(self):
        import ast

        bad = []
        for py in (ROOT / "src").rglob("*.py"):
            tree = ast.parse(py.read_text())
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                if not (isinstance(fn, ast.Name) and fn.id in ("max", "min")):
                    continue
                has_default = any(k.arg == "default" for k in node.keywords)
                if has_default and len(node.args) > 1:
                    bad.append(
                        f"{py.relative_to(ROOT)}:{node.lineno}: "
                        f"{fn.id}() with {len(node.args)} positional args "
                        f"and default="
                    )
        self.assertEqual(bad, [])

    def test_the_walk_would_notice(self):
        # The control. A test that scans for a pattern is worth nothing
        # if the scan cannot see the pattern.
        import ast

        tree = ast.parse("max((a for a in b), (c for c in d), default=8)")
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.Call))
        self.assertEqual(len(node.args), 2)
        self.assertTrue(any(k.arg == "default" for k in node.keywords))


class ABrokenViewCostsOnlyItsOwnTab(unittest.TestCase):
    """A tabbed panel builds every view up front."""

    def test_the_error_becomes_a_row(self):
        import yvsai.commands as C

        def boom():
            raise ValueError("nope")

        rows = C.capture(boom)
        self.assertTrue(any("nope" in r for r in rows))
        self.assertTrue(any("ValueError" in r for r in rows))

    def test_what_it_printed_first_is_kept(self):
        import yvsai.commands as C
        from yvsai.ui import render

        def half():
            render.console().print("first line")
            raise RuntimeError("stopped here")

        rows = C.capture(half)
        self.assertTrue(any("first line" in r for r in rows))
        self.assertTrue(any("stopped here" in r for r in rows))

    def test_a_working_view_gains_nothing(self):
        import yvsai.commands as C
        from yvsai.ui import render

        rows = C.capture(lambda: render.console().print("fine"))
        self.assertEqual([r for r in rows if r.strip()], ["fine"])


class TheFlatStoreIsGone(unittest.TestCase):
    """Store/memory.py (540 lines), tools/memory_tool.py (210) and the
    migration in memory_boot were unreachable from the program."""

    def test_the_modules_do_not_exist(self):
        import importlib.util

        for mod in ("yvsai.store.memory", "yvsai.tools.memory_tool"):
            with self.subTest(module=mod):
                self.assertIsNone(importlib.util.find_spec(mod))

    def test_nor_the_migration(self):
        from yvsai.core import memory_boot

        self.assertFalse(hasattr(memory_boot, "migrate_flat_to_pages"))

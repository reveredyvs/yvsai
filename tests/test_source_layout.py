"""The shape of the source tree, pinned so it cannot quietly drift back."""

from __future__ import annotations

import ast
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "yvsai"


def _sources():
    """Every .py this project wrote."""
    return [
        f
        for f in sorted(SRC.rglob("*.py"))
        if "data/skills" not in f.relative_to(SRC).as_posix()
    ]


def _module_defs(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}


class TheUnrelatedProjectsStayOutOfTheRepo(unittest.TestCase):
    """Their source was removed from tracking; a bare `git add -A` at the root
    is what put them (and worse) back before, so the guard is that git tracks
    none of it."""

    def test_neither_project_is_tracked(self):
        for name in ("newsfetch", "weatherwatch"):
            with self.subTest(project=name):
                out = subprocess.run(
                    ["git", "ls-files", name],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    out.stdout.strip(),
                    "",
                    f"{name}/ is tracked again — a git add -A regression",
                )


class ThePerTurnLogicStaysInCoreHarness(unittest.TestCase):
    """The `*_note` builders and outcome predicates live in core/harness.py."""

    def test_harness_holds_the_moved_functions(self):
        harness = _module_defs(SRC / "core" / "harness.py")
        for name in (
            "call_outcome",
            "cut_reply_note",
            "progress_note",
            "no_answer_next_step",
            "repeat_key",
            "status_fields",
            "truncation_note",
        ):
            with self.subTest(fn=name):
                self.assertIn(name, harness, f"{name} left core/harness.py")

    def test_app_defines_no_note_builders_at_module_scope(self):
        # The tell that app.py is growing the harness back. It may
        # IMPORT the *_note names Repl drives; it may not DEFINE one.
        app = _module_defs(SRC / "app.py")
        strays = sorted(n for n in app if n.endswith("_note"))
        self.assertEqual(
            strays,
            [],
            f"a *_note builder is defined in app.py again: {strays}",
        )


class TelegramAndCronArePackagesNotFlatFiles(unittest.TestCase):
    """Ten prefix-named files became two packages."""

    def test_the_packages_exist(self):
        for pkg, mods in (
            ("telegram", ("api", "bridge", "cards", "client", "glue", "ui")),
            ("cron", ("schedule", "run", "tick", "export")),
        ):
            with self.subTest(package=pkg):
                self.assertTrue(
                    (SRC / "core" / pkg / "__init__.py").is_file(),
                    f"core/{pkg}/ is not a package",
                )
                for m in mods:
                    self.assertTrue(
                        (SRC / "core" / pkg / f"{m}.py").is_file(),
                        f"core/{pkg}/{m}.py is missing",
                    )

    def test_no_flat_prefixed_file_survived(self):
        flat = [
            "tgapi.py",
            "tgbridge.py",
            "tgcard.py",
            "tginstances.py",
            "tgui.py",
            "telegram.py",
            "cron.py",
            "cron_run.py",
            "cron_tick.py",
            "cron_export.py",
        ]
        for name in flat:
            with self.subTest(file=name):
                self.assertFalse(
                    (SRC / "core" / name).exists(),
                    f"core/{name} is back — the flat file returned",
                )


class NothingIsLeftBehindWhenAnImplementationIsReplaced(unittest.TestCase):
    """A superseded function that nobody deleted is worse than a bug."""

    def _seen(self):
        import subprocess as _sp
        from collections import Counter

        return Counter(
            _sp.run(
                # This file names the orphans it found, in
                # prose, which would make every one of them
                # look referenced.
                [
                    "grep",
                    "-rhoE",
                    "--exclude=test_source_layout.py",
                    # The vendored skill scripts are not
                    # this tree; a name they happen to use
                    # is not a caller of ours.
                    "--exclude-dir=skills",
                    r"[A-Za-z_][A-Za-z0-9_]*",
                    str(SRC),
                    str(ROOT / "tests"),
                    str(ROOT / "tools"),
                ],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.split()
        )

    def test_every_module_level_function_has_a_caller(self):
        seen = self._seen()
        orphans = []
        for f in _sources():
            for n in ast.parse(f.read_text()).body:
                if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if n.decorator_list or n.name.startswith("__"):
                    continue
                # One occurrence in the whole tree is the `def`
                # itself.
                if seen[n.name] <= 1:
                    orphans.append(f"{f.relative_to(SRC)}:{n.lineno} {n.name}")
        self.assertEqual(
            orphans,
            [],
            "module-level functions nothing names — delete them, or the "
            "next reader has to work out which implementation is live",
        )

    def test_every_module_level_constant_is_read(self):
        """The same rule, and the same four ways of getting it wrong."""
        seen = self._seen()
        orphans = []
        for f in _sources():
            for n in ast.parse(f.read_text()).body:
                if isinstance(n, ast.Assign):
                    names = [
                        x.id for x in n.targets if isinstance(x, ast.Name)
                    ]
                elif isinstance(n, ast.AnnAssign) and isinstance(
                    n.target, ast.Name
                ):
                    names = [n.target.id]
                else:
                    continue
                for name in names:
                    if name.isupper() and seen[name] <= 1:
                        orphans.append(
                            f"{f.relative_to(SRC)}:{n.lineno} {name}"
                        )
        self.assertEqual(orphans, [], "constants nothing reads")

    # Methods some OTHER library calls by name. Each is a protocol this
    # code implements rather than an entry point this code reaches.
    PROTOCOL_METHODS = {
        # prompt_toolkit Processor, the composer's shell-mode
        # `_HideMark`
        "apply_transformation",
        "get_children",  # prompt_toolkit Container, the toasts' stack
        "get_completions",  # prompt_toolkit.Completer
        "get_key_bindings",  # prompt_toolkit UIControl, the shell pane
        "http_open",  # urllib.request.HTTPHandler
        "https_open",  # urllib.request.HTTPSHandler
        "redirect_request",  # urllib.request.HTTPRedirectHandler
        "visit_BinOp",  # ast.NodeVisitor
        "visit_Constant",  # ast.NodeTransformer, compute's _Symbolise
        # pyte.Screen, which the shell pane subclasses: pyte calls it
        # to answer a program's own queries (cursor position,
        # attributes).
        "write_process_input",
    }

    def test_every_method_has_a_caller(self):
        """`MemoryStore.all_entries` said "for /memory" and /memory had moved
        to `pages_mem`."""
        seen = self._seen()
        orphans = []
        for f in _sources():
            tree = ast.parse(f.read_text())
            for cls in [
                n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
            ]:
                for m in cls.body:
                    if not isinstance(
                        m, (ast.FunctionDef, ast.AsyncFunctionDef)
                    ):
                        continue
                    if m.decorator_list or m.name.startswith("__"):
                        continue
                    if m.name in self.PROTOCOL_METHODS:
                        continue
                    if seen[m.name] <= 1:
                        orphans.append(
                            f"{f.relative_to(SRC)}:{m.lineno} "
                            f"{cls.name}.{m.name}"
                        )
        self.assertEqual(orphans, [], "methods nothing names")


class AProcessGlobalSetInATestIsPutBack(unittest.TestCase):
    """`agents.set_self()` says which agent this PROCESS is."""

    # An addCleanup whose FIRST argument is the setter.
    _RESTORES = re.compile(r"add(?:Class)?Cleanup\(\s*[\w.]*set_self\b")

    def test_every_setter_has_a_matching_cleanup(self):
        bad = [
            f.name
            for f in sorted((ROOT / "tests").glob("*.py"))
            # This file names the setter in its own prose and its
            # own pattern.
            if f.name != Path(__file__).name
            and "set_self(" in (text := f.read_text())
            and not self._RESTORES.search(text)
        ]
        self.assertEqual(
            bad,
            [],
            "set_self with no addCleanup — the next module to read "
            "agents.me() believes it is a child",
        )


if __name__ == "__main__":
    unittest.main()

"""What the program imports is what the package says it needs."""

from __future__ import annotations

import ast
import re
import sys
import unittest
from importlib import metadata
from pathlib import Path

try:
    import tomllib
except ImportError:  # the 3.10 floor, where tomli is a declared dependency
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "yvsai"

_FAILS_TO_IMPORT = {"ImportError", "ModuleNotFoundError", "Exception"}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def declared() -> dict[str, str]:
    """Normalised distribution name -> the requirement as written."""
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "dependencies"
    ]
    out = {}
    for req in deps:
        name = re.match(r"[A-Za-z0-9_.\-]+", req).group(0)
        out[_norm(name)] = req
    return out


def _guarded(tree: ast.AST) -> set[int]:
    """Ids of the import nodes that sit in a `try` which survives them."""
    safe: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        caught = set()
        for h in node.handlers:
            if h.type is None:
                caught.add("Exception")
            for n in ast.walk(h.type) if h.type is not None else ():
                if isinstance(n, ast.Name):
                    caught.add(n.id)
        if not caught & _FAILS_TO_IMPORT:
            continue
        for stmt in node.body:
            for n in ast.walk(stmt):
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    safe.add(id(n))
    return safe


def required_imports() -> dict[str, list[str]]:
    """Third-party top-level module -> the files that import it unguarded."""
    std = set(sys.stdlib_module_names)
    out: dict[str, list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC)
        if rel.parts[0] == "data":
            continue
        tree = ast.parse(path.read_text())
        safe = _guarded(tree)
        for node in ast.walk(tree):
            if id(node) in safe:
                continue
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                if top and top not in std and top != "yvsai":
                    out.setdefault(top, []).append(str(rel))
    return out


def provided() -> dict[str, list[str]]:
    """Top-level module -> the distributions that carry it."""
    out = {k: list(v) for k, v in metadata.packages_distributions().items()}
    # Python 3.10 reads only top_level.txt, which some wheels leave out.
    for dist in metadata.distributions():
        for f in dist.files or ():
            if f.name == "__init__.py" and len(f.parts) == 2:
                out.setdefault(f.parts[0], []).append(dist.metadata["Name"])
    return out


class EveryImportIsDeclared(unittest.TestCase):
    def test_a_library_the_program_imports_is_one_it_asks_for(self):
        have = declared()
        provides = provided()
        missing = []
        for module, files in sorted(required_imports().items()):
            # The installed metadata is what maps `bs4` to
            # `beautifulsoup4`.
            dists = {_norm(d) for d in provides.get(module, [])}
            dists = dists or {_norm(module)}
            if not dists & set(have):
                missing.append(
                    f"{module} (from {sorted(dists)})"
                    f" — imported by {sorted(set(files))}"
                )
        self.assertEqual(missing, [], "imported and not declared")

    def test_the_walk_really_sees_the_imports(self):
        # The control.
        seen = required_imports()
        for module in ("prompt_toolkit", "rich", "markdownify"):
            self.assertIn(module, seen)
        self.assertNotIn("numpy", seen, "an optional import was required")

    def test_what_is_used_directly_is_pinned_exactly(self):
        # The fetch path's own rule, from the comment over the trio: no
        # ranges.
        req = declared().get("beautifulsoup4", "")
        self.assertRegex(req, r"^beautifulsoup4==\d", req or "not declared")


if __name__ == "__main__":
    unittest.main()

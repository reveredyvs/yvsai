"""Every gated tool goes through the door that knows about /yolo."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

TOOLS = Path(__file__).resolve().parents[1] / "src" / "yvsai" / "tools"

# The two doors that know about yolo. `check_tool` is the general one;
# `permissions.check` is bash's.
DOORS = ("check_tool", "check")


def _calls_hook(node: ast.AST) -> bool:
    """Does this function ask its approval_hook to gate something?"""
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        fn = sub.func
        if isinstance(fn, ast.Attribute) and fn.attr == "approval_hook":
            return True
        if isinstance(fn, ast.Name) and fn.id == "approval_hook":
            return True
    return False


def _consults_a_door(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = sub.func
            name = (
                fn.attr
                if isinstance(fn, ast.Attribute)
                else getattr(fn, "id", "")
            )
            if name in DOORS:
                return True
    return False


def gates() -> list[tuple[str, str, bool]]:
    """(file, function, asks-a-door) for every function that gates."""
    out = []
    for path in sorted(TOOLS.glob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _calls_hook(node):
                out.append((path.name, node.name, _consults_a_door(node)))
    return out


YOLO_EXEMPT = {("agent.py", "run")}


class EveryGateAsksAboutYolo(unittest.TestCase):
    def test_there_are_gates_to_check(self):
        """A walk that finds nothing passes for the worst reason."""
        self.assertTrue(gates(), "found no gated tools at all")

    def test_none_of_them_bypass_it(self):
        bad = [
            f"{f}:{fn}"
            for f, fn, ok in gates()
            if not ok and (f, fn) not in YOLO_EXEMPT
        ]
        self.assertEqual(
            bad,
            [],
            "these ask for approval without consulting approvals first, so "
            "/yolo cannot reach them: " + ", ".join(bad),
        )

    def test_the_one_that_was_broken_is_covered(self):
        """A control."""
        found = {(f, fn) for f, fn, _ in gates()}
        self.assertIn(("search.py", "run"), found)


if __name__ == "__main__":
    unittest.main()

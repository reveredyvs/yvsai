"""A handler accepts no verb its table does not declare."""

from __future__ import annotations

import ast
import inspect
import sys
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402

commands.load()

# Names a handler binds its first word to. Comparisons against anything else
# are data, not verbs.
_VERB_NAMES = {"verb", "sub", "want", "word", "first", "v"}
# Literals that are never verbs: the bare form, or a boolean spelling the
# dispatcher folds through an alias.
_NOT_VERBS = {""}


def _literals_compared(fn) -> set[str]:
    try:
        src = textwrap.dedent(inspect.getsource(fn))
    except (OSError, TypeError):
        return set()
    tree = ast.parse(src)
    out: set[str] = set()

    def is_verb_name(node) -> bool:
        return isinstance(node, ast.Name) and node.id in _VERB_NAMES

    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or not is_verb_name(node.left):
            continue
        for op, right in zip(node.ops, node.comparators, strict=True):
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(
                right, ast.Constant
            ):
                if isinstance(right.value, str):
                    out.add(right.value)
            elif isinstance(op, (ast.In, ast.NotIn)) and isinstance(
                right, (ast.Tuple, ast.List, ast.Set)
            ):
                for el in right.elts:
                    if isinstance(el, ast.Constant) and isinstance(
                        el.value, str
                    ):
                        out.add(el.value)
    return out


class EveryVerbIsDeclared(unittest.TestCase):
    def test_handlers_compare_only_against_declared_verbs(self):
        checked = 0
        for cmd in commands.all_commands():
            if not cmd.verbs:
                continue
            declared = set(cmd.verbs)
            for others in cmd.verb_aliases.values():
                declared.update(others)
            found = _literals_compared(cmd.handler) - _NOT_VERBS
            if not found:
                continue
            checked += 1
            with self.subTest(command=cmd.name):
                self.assertLessEqual(
                    found,
                    declared,
                    f"/{cmd.name} accepts {sorted(found - declared)} "
                    f"which the table does not declare",
                )
        self.assertGreater(checked, 10, "the scan found nothing to check")

    def test_every_table_command_has_a_generated_help_line(self):
        for cmd in commands.all_commands():
            if cmd.verbs:
                with self.subTest(command=cmd.name):
                    for v in cmd.verbs:
                        self.assertIn(f"· {v}", cmd.help)


if __name__ == "__main__":
    unittest.main()

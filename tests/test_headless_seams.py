"""Every no-op on `Session` still fits the call `Repl` answers."""

from __future__ import annotations

import ast
import inspect
import sys
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.app import Repl  # noqa: E402
from yvsai.core.session import Session  # noqa: E402


def _is_noop(fn: ast.FunctionDef) -> bool:
    """A body that does nothing: `pass`, or `return` with no value."""
    body = list(fn.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1:
        return False
    only = body[0]
    if isinstance(only, ast.Pass):
        return True
    return isinstance(only, ast.Return) and (
        only.value is None
        or (isinstance(only.value, ast.Constant) and only.value.value is None)
    )


def _seams() -> dict[str, ast.FunctionDef]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(Session)))
    cls = tree.body[0]
    assert isinstance(cls, ast.ClassDef)
    return {
        n.name: n
        for n in cls.body
        if isinstance(n, ast.FunctionDef) and _is_noop(n)
    }


class TheSeamsAreFound(unittest.TestCase):
    def test_there_are_some(self):
        # The control, and it is not idle: `_is_noop` walks an AST, and
        # a pattern that matched nothing would make every test below
        # pass over an empty set.
        self.assertGreaterEqual(len(_seams()), 5, sorted(_seams()))

    def test_paint_thinking_is_one_of_them(self):
        self.assertIn("_paint_thinking", _seams())


class EverySeamMatchesItsOverride(unittest.TestCase):
    def test_repl_overrides_each(self):
        """A no-op nothing replaces is either dead or a silent hole."""
        missing = [name for name in _seams() if name not in vars(Repl)]
        self.assertEqual(
            missing,
            [],
            f"Session defines these as no-ops and Repl never replaces "
            f"them: {missing}",
        )

    def test_the_signatures_agree(self):
        bad = []
        for name in sorted(_seams()):
            base = getattr(Session, name, None)
            over = vars(Repl).get(name)
            if base is None or over is None:
                continue
            if inspect.signature(base) != inspect.signature(over):
                bad.append(
                    f"{name}: Session{inspect.signature(base)} != "
                    f"Repl{inspect.signature(over)}"
                )
        self.assertEqual(
            bad,
            [],
            "the turn loop calls one of these with the other's arguments:\n"
            + "\n".join(bad),
        )


if __name__ == "__main__":
    unittest.main()

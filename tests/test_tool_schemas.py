"""A tool's schema has to permit the calls its code implements."""

from __future__ import annotations

import ast
import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _tools():
    """Every Tool subclass with a name, however it is registered."""
    import yvsai.tools.agent  # noqa: F401
    import yvsai.tools.ask  # noqa: F401
    import yvsai.tools.builtin  # noqa: F401
    import yvsai.tools.fetch  # noqa: F401
    import yvsai.tools.job_tools  # noqa: F401
    import yvsai.tools.recall  # noqa: F401
    import yvsai.tools.skill_tools  # noqa: F401
    import yvsai.tools.sudo_tool  # noqa: F401
    import yvsai.tools.todo  # noqa: F401
    from yvsai.tools.registry import Tool

    def walk(c):
        for s in c.__subclasses__():
            yield s
            yield from walk(s)

    seen = {}
    for cls in walk(Tool):
        if name := getattr(cls, "name", ""):
            seen[name] = cls
    return seen


def _schema(cls):
    s = getattr(cls, "parameters", None) or {}
    return (s.get("properties") or {}), list(s.get("required") or [])


class RequiredNamesRealParameters(unittest.TestCase):
    def test_every_required_key_is_declared(self):
        """A required name absent from properties is required of nobody: the
        model is never shown it, and the check refuses every call."""
        for name, cls in sorted(_tools().items()):
            props, req = _schema(cls)
            with self.subTest(tool=name):
                self.assertEqual(
                    [r for r in req if r not in props],
                    [],
                    "required names a parameter the model is never shown",
                )


class RequiredDoesNotForbidWhatRunAccepts(unittest.TestCase):
    """The bug this file exists for."""

    def _blocked(self, cls):
        props, req = _schema(cls)
        req = set(req)
        try:
            tree = ast.parse(inspect.getsource(cls.run).lstrip())
        except (OSError, SyntaxError, TypeError):  # pragma: no cover
            return []
        # Where each required name is first mentioned. One used only
        # after the branch is one the branch does not need.
        first: dict[str, int] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id in req:
                first[n.id] = min(first.get(n.id, 1 << 30), n.lineno)
        out = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            test = node.test
            alt = test.id if isinstance(test, ast.Name) else None
            if alt is None or alt not in props or alt in req:
                continue
            if not any(isinstance(x, ast.Return) for x in node.body):
                continue
            unreached = sorted(
                r for r in req if first.get(r, 1 << 30) > node.lineno
            )
            if unreached:
                out.append((alt, unreached))
        return out

    def test_no_alternative_form_is_unreachable(self):
        for name, cls in sorted(_tools().items()):
            with self.subTest(tool=name):
                self.assertEqual(
                    self._blocked(cls),
                    [],
                    "this parameter is a complete alternative, and required "
                    "demands parameters it never uses — every call using it "
                    "is refused before run() sees it",
                )


class NoParameterIsAdvertisedAndInert(unittest.TestCase):
    """A declared parameter the code never reads is a promise in the prompt."""

    def _forwards_kw(self, cls) -> bool:
        try:
            src = inspect.getsource(cls.run)
        except (OSError, TypeError):  # pragma: no cover
            return True
        return "(kw)" in src or "**kw)" in src or "(**kw" in src

    def test_every_parameter_is_read_somewhere(self):
        for name, cls in sorted(_tools().items()):
            props, _req = _schema(cls)
            if self._forwards_kw(cls):
                continue
            try:
                src = inspect.getsource(cls.run)
            except (OSError, TypeError):  # pragma: no cover
                continue
            with self.subTest(tool=name):
                self.assertEqual(
                    [k for k in sorted(props) if k not in src],
                    [],
                    "declared to the model and never read",
                )


if __name__ == "__main__":
    unittest.main()


class TheBatchFormActuallyDispatches(unittest.TestCase):
    """End to end, because the whole bug lived between the two layers."""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Path(self.tmp.name) / "x.py"
        self.f.write_text("import a\nvalue = 1\n")
        from yvsai.tools import builtin

        # Read-before-write: the guard is not what is under test here.
        builtin.state.record(self.f)

    def _run(self, **kw):
        from yvsai.tools.builtin import EditFile

        return EditFile().run(path=str(self.f), **kw)

    def test_several_edits_in_one_call_are_applied(self):
        out = self._run(
            edits=[
                {"old": "import a", "new": "import a, b"},
                {"old": "value = 1", "new": "value = 2"},
            ]
        )
        self.assertNotIn("error", out.lower()[:20])
        body = self.f.read_text()
        self.assertIn("import a, b", body)
        self.assertIn("value = 2", body)

    def test_the_registry_no_longer_refuses_it(self):
        from yvsai.tools.builtin import EditFile
        from yvsai.tools.registry import _missing

        self.assertEqual(
            _missing(EditFile(), {"path": str(self.f), "edits": [{}]}), ""
        )

    def test_one_replacement_still_works(self):
        self._run(old_string="value = 1", new_string="value = 9")
        self.assertIn("value = 9", self.f.read_text())

    def test_neither_form_names_both(self):
        out = self._run()
        self.assertIn("old_string", out)
        self.assertIn("edits", out)

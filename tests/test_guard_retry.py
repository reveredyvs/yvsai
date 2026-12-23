"""Doing what a refusal told you to do is not a repeat."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import guard_path


class TheRefusalNamesTheFile(unittest.TestCase):
    def test_never_read(self):
        self.assertEqual(
            guard_path(
                "error: you have not read /tmp/a/engine.py in this session. "
                "Read it first — editing a file you have not seen overwrites "
                "work blindly."
            ),
            "/tmp/a/engine.py",
        )

    def test_changed_on_disk(self):
        self.assertEqual(
            guard_path(
                "error: /tmp/a/engine.py changed on disk since you read it "
                "(100 -> 200 bytes). Read it again before editing, or your "
                "change will clobber that edit."
            ),
            "/tmp/a/engine.py",
        )

    def test_a_stamped_result_still_parses(self):
        """Tool results carry a time span; the path is still in there."""
        self.assertEqual(
            guard_path(
                "[08:24:03 → 08:24:04, 1.3s] error: you have not read "
                "/tmp/a/x.py in this session. Read it first — editing a file "
                "you have not seen overwrites work blindly."
            ),
            "/tmp/a/x.py",
        )

    def test_a_path_with_spaces(self):
        self.assertEqual(
            guard_path(
                "error: you have not read /tmp/my notes/a b.py in this "
                "session. Read it first — editing a file you have not seen "
                "overwrites work blindly."
            ),
            "/tmp/my notes/a b.py",
        )

    def test_any_other_error_names_nothing(self):
        for other in (
            "error: old_string not found. It must match the file byte for byte",
            "error: no such file: /tmp/x",
            "BLOCKED: the user denied this, and had a reason.",
            "",
        ):
            with self.subTest(other=other[:30]):
                self.assertEqual(guard_path(other), "")

    def test_a_success_names_nothing(self):
        self.assertEqual(guard_path("wrote 40 lines to /tmp/a/x.py"), "")


class ReadingItClearsTheCount(unittest.TestCase):
    """The wiring, driven through the real guard."""

    def setUp(self):
        from yvsai.tools import builtin

        self.b = builtin
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Path(self.tmp.name) / "engine.py"
        self.f.write_text("value = 1\n")
        builtin.state.forget(self.f)

    def _clear(self, seen, guarded):
        from yvsai.core.harness import clear_satisfied

        return clear_satisfied(seen, guarded)

    def test_an_unread_file_leaves_the_count_alone(self):
        seen = {"k": 1}
        self._clear(seen, {"k": str(self.f)})
        self.assertEqual(
            seen["k"], 1, "nothing was read; it is still a repeat"
        )

    def test_reading_it_clears_the_count(self):
        self.b.state.record(self.f)
        seen, guarded = {"k": 1}, {"k": str(self.f)}
        self._clear(seen, guarded)
        self.assertNotIn("k", seen)
        self.assertNotIn("k", guarded, "the note is spent, not kept")

    def test_a_file_that_changed_again_is_still_blocked(self):
        """Read, then something else wrote it."""
        self.b.state.record(self.f)
        self.f.write_text("value = 1\nvalue2 = 2\n")
        seen = {"k": 1}
        self._clear(seen, {"k": str(self.f)})
        self.assertEqual(seen["k"], 1)

    def test_other_calls_are_untouched(self):
        self.b.state.record(self.f)
        seen = {"k": 1, "elsewhere": 2}
        self._clear(seen, {"k": str(self.f)})
        self.assertEqual(seen["elsewhere"], 2)

    def test_a_vanished_file_does_not_clear_it(self):
        self.b.state.record(self.f)
        self.f.unlink()
        seen = {"k": 1}
        self._clear(seen, {"k": str(self.f)})
        self.assertEqual(seen["k"], 1)

    def test_it_never_raises_on_a_nonsense_path(self):
        seen = {"k": 1}
        self._clear(seen, {"k": "\x00not a path"})
        self.assertEqual(seen["k"], 1)


class TheLoopStillCatchesARealLoop(unittest.TestCase):
    def test_a_model_that_never_reads_is_still_stopped(self):
        """Charged, not exempted."""
        from yvsai.core.harness import call_outcome, clear_satisfied

        seen, guarded = {"k": 1}, {"k": "/tmp/never-read-this-file.py"}
        clear_satisfied(seen, guarded)
        kind, _said, _c = call_outcome(
            "tool_calls", "write_file", {"path": "x"}, seen.get("k", 0)
        )
        self.assertEqual(kind, "repeat")


if __name__ == "__main__":
    unittest.main()


class TheLoopClearsBeforeItJudges(unittest.TestCase):
    """Order, not presence."""

    def _loop(self) -> str:
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl._send)
        at = src.index("\n        while calls")
        assert "clear_satisfied" in src, (
            "_send no longer mentions clear_satisfied at all — this test is "
            "checking where it sits inside the loop, so a rename makes the "
            "assertions below pass over the wrong thing."
        )
        return src[at:]

    def test_it_is_called_at_all(self):
        self.assertIn("clear_satisfied(", self._loop())

    def test_it_is_called_before_the_verdict(self):
        body = self._loop()
        self.assertLess(
            body.index("clear_satisfied("),
            body.index("call_outcome("),
            "the count is cleared after the call has already been refused",
        )

    def test_the_path_is_remembered_when_the_guard_fires(self):
        self.assertIn("charge_failure(", self._loop())

    def test_it_is_remembered_beside_the_charge_not_instead_of_it(self):
        """Exempting these would let a model that never reads retry for ever."""
        from yvsai.core.harness import charge_failure

        seen, guarded = {}, {}
        charge_failure(
            seen,
            guarded,
            "k",
            "write_file",
            {},
            "error: you have not read /tmp/a/x.py in this session. Read it "
            "first — editing a file you have not seen overwrites work "
            "blindly.",
        )
        self.assertEqual(seen, {"k": 1})
        self.assertEqual(guarded, {"k": "/tmp/a/x.py"})

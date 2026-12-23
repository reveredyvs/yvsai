"""What a tool tells the screen, as well as what it tells the model."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import registry  # noqa: E402
from yvsai.tools.registry import Tool  # noqa: E402


class Quiet(Tool):
    name = "quiet"
    description = "says nothing about itself"
    parameters = {"type": "object", "properties": {}}

    def run(self, **kw) -> str:
        return "plain text result"


class Talkative(Tool):
    name = "talkative"
    description = "describes its own result"
    parameters = {"type": "object", "properties": {}}

    def run(self, **kw) -> str:
        return "3 matches in 2 files"

    def view(self, args: dict, result: str) -> dict:
        return {"kind": "matches", "total": 3, "files": ["a.py", "b.py"]}


class TheDefault(unittest.TestCase):
    def test_a_tool_describes_nothing_unless_it_says_otherwise(self):
        # Twenty-odd tools will never implement this. Requiring them to
        # would mean the scheme does not get applied at all.
        self.assertIsNone(Quiet().view({}, "anything"))


class TheContract(unittest.TestCase):
    def setUp(self):
        self.reg = registry.Registry()
        self.reg.add_tool(Quiet())
        self.reg.add_tool(Talkative())

    def test_dispatch_still_returns_a_string(self):
        # The control.
        out = self.reg.dispatch("quiet", {})
        self.assertIsInstance(out, str)
        self.assertEqual(out, "plain text result")

    def test_dispatch_view_carries_both(self):
        text, view = self.reg.dispatch_view("talkative", {})
        self.assertEqual(text, "3 matches in 2 files")
        self.assertEqual(view["kind"], "matches")
        self.assertEqual(view["total"], 3)

    def test_a_quiet_tool_yields_no_view(self):
        text, view = self.reg.dispatch_view("quiet", {})
        self.assertEqual(text, "plain text result")
        self.assertIsNone(view)

    def test_the_two_agree_on_the_text(self):
        # If they ever diverge, the model and the screen are looking at
        # different results.
        for name in ("quiet", "talkative"):
            with self.subTest(tool=name):
                self.assertEqual(
                    self.reg.dispatch(name, {}),
                    self.reg.dispatch_view(name, {})[0],
                )

    def test_an_unknown_tool_still_errors_the_same_way(self):
        text, view = self.reg.dispatch_view("nosuch", {})
        self.assertIn("no tool named", text)
        self.assertIsNone(view)

    def test_a_view_that_raises_costs_the_view_and_not_the_result(self):
        # Chrome must never take a turn down. The model's answer is the
        # part that matters; the drawing is not.
        class Broken(Tool):
            name = "broken"
            description = "x"
            parameters = {"type": "object", "properties": {}}

            def run(self, **kw) -> str:
                return "the real result"

            def view(self, args, result):
                raise RuntimeError("view exploded")

        self.reg.add_tool(Broken())
        text, view = self.reg.dispatch_view("broken", {})
        self.assertEqual(text, "the real result")
        self.assertIsNone(view)


if __name__ == "__main__":
    unittest.main()


class EditFileDescribesItsDiff(unittest.TestCase):
    """Derived from the arguments, never from the result text."""

    def edit(self, old: str, new: str, path: str = "app.py") -> dict:
        from yvsai.tools.builtin import EditFile

        return EditFile().view(
            {"path": path, "old_string": old, "new_string": new},
            "1 replacement",
        )

    def test_it_counts_the_lines_added_and_removed(self):
        v = self.edit("a\nb", "a\nB\nc")
        self.assertEqual(v["kind"], "diff")
        self.assertEqual((v["adds"], v["dels"]), (2, 1))

    def test_a_pure_insertion_removes_nothing(self):
        v = self.edit("x", "x\ny")
        self.assertEqual(v["dels"], 0)
        self.assertEqual(v["adds"], 1)

    def test_a_pure_deletion_adds_nothing(self):
        v = self.edit("x\ny", "x")
        self.assertEqual(v["adds"], 0)
        self.assertEqual(v["dels"], 1)

    def test_it_carries_the_path(self):
        self.assertEqual(self.edit("a", "b", "src/x.py")["path"], "src/x.py")

    def test_it_carries_the_changed_lines_marked(self):
        # (marker, line number, text).
        v = self.edit("keep\nold", "keep\nnew")
        marks = [(m, t) for m, _n, t in v["lines"]]
        self.assertIn(("-", "old"), marks)
        self.assertIn(("+", "new"), marks)
        self.assertIn((" ", "keep"), marks)

    def test_an_unchanged_edit_is_not_a_diff(self):
        # Replacing something with itself changed nothing, and a +0 −0
        # diffstat on screen is noise pretending to be work.
        self.assertIsNone(self.edit("same", "same"))

    def test_a_failed_edit_describes_nothing(self):
        # The result is an error string, not a diff. Drawing a diffstat
        # over a failure is the worst possible reading of it.
        from yvsai.tools.builtin import EditFile

        v = EditFile().view(
            {"path": "x.py", "old_string": "a", "new_string": "b"},
            "error: no such file: x.py",
        )
        self.assertIsNone(v)


class EveryToolDescribesItself(unittest.TestCase):
    """The rest of them."""

    def view(self, cls, args, result):
        from yvsai.tools import builtin

        return getattr(builtin, cls)().view(args, result)

    # -- bash -------------------------------------------------------------

    def test_bash_reports_a_clean_exit(self):
        v = self.view("Command", {"command": "make check"}, "OK\n1139 tests")
        self.assertEqual(v["kind"], "exit")
        self.assertEqual(v["code"], 0)

    def test_bash_reports_the_failing_code(self):
        v = self.view(
            "Command",
            {"command": "pytest"},
            "error: exit 2\nE  boom\nFAILED x",
        )
        self.assertEqual(v["code"], 2)

    def test_bash_keeps_the_tail_not_the_head(self):
        body = "\n".join(f"line {i}" for i in range(40))
        v = self.view("Command", {"command": "x"}, f"error: exit 1\n{body}")
        self.assertIn(("line 39"), v["tail"][-1])
        self.assertNotIn("line 0", " ".join(v["tail"]))

    def test_bash_counts_its_output(self):
        v = self.view("Command", {"command": "x"}, "a\nb\nc")
        self.assertEqual(v["lines"], 3)

    # -- grep -------------------------------------------------------------

    def test_grep_counts_matches_and_files(self):
        out = "a/x.py:1:def f():\na/x.py:9:f()\nb/y.py:3:f()"
        v = self.view("Grep", {"pattern": "f"}, out)
        self.assertEqual(v["kind"], "matches")
        self.assertEqual(v["total"], 3)
        self.assertEqual(len({f[0] for f in v["files"]}), 2)

    def test_grep_keeps_the_line_number(self):
        v = self.view("Grep", {"pattern": "f"}, "a/x.py:42:f()")
        self.assertEqual(v["files"][0][1], 42)

    def test_grep_with_no_hits_says_none(self):
        v = self.view("Grep", {"pattern": "zzz"}, "no matches")
        self.assertEqual(v["total"], 0)

    # -- the counting tools -----------------------------------------------

    def test_glob_counts_files(self):
        out = "2 matches for '*.py'\n/a/b.py  (18 B)\n/a/c.py  (32 B)"
        v = self.view("Glob", {"pattern": "*.py"}, out)
        self.assertEqual(v["kind"], "count")
        self.assertIn("2", v["summary"])

    def test_read_file_counts_lines(self):
        v = self.view("ReadFile", {"path": "a.py"}, "a.py  (240 lines)\n1\tx")
        self.assertEqual(v["kind"], "count")
        self.assertIn("240", v["summary"])

    def test_read_file_says_what_it_actually_read(self):
        v = self.view(
            "ReadFile",
            {"path": "a.py"},
            "a.py  (1744 lines, showing 1-400)\n1\tx",
        )
        self.assertIn("1744", v["summary"])
        self.assertIn("400", v["summary"])
        self.assertNotIn("403", v["summary"])

    def test_a_whole_file_is_a_count_and_not_a_range(self):
        # The control. A range on a file that arrived complete is noise
        # dressed as precision.
        v = self.view("ReadFile", {"path": "a.py"}, "a.py  (240 lines)\n1\tx")
        self.assertIn("240", v["summary"])
        self.assertNotIn("-", v["short"])

    def test_list_dir_counts_both(self):
        out = "/d  (2 dirs, 5 files)\n  a.py  (1 B)"
        v = self.view("ListDir", {"path": "/d"}, out)
        self.assertIn("5", v["summary"])

    def test_write_file_says_how_much_it_wrote(self):
        v = self.view(
            "WriteFile", {"path": "x.py", "content": "a\nb\nc"}, "wrote x.py"
        )
        self.assertEqual(v["kind"], "count")
        self.assertIn("3", v["summary"])

    def test_compute_shows_the_answer(self):
        v = self.view("Compute", {"expression": "1+1"}, "2")
        self.assertEqual(v["kind"], "text")
        self.assertEqual(v["summary"], "2")

    # -- the shared rule --------------------------------------------------

    def test_no_tool_describes_an_error_as_success(self):
        # A summary drawn over a failure is the worst available reading
        # of it. bash is the exception: its errors ARE exit codes.
        for cls, args in (
            ("Grep", {"pattern": "x"}),
            ("Glob", {"pattern": "x"}),
            ("ReadFile", {"path": "x"}),
            ("ListDir", {"path": "x"}),
            ("WriteFile", {"path": "x", "content": ""}),
            ("Compute", {"expression": "1/0"}),
        ):
            with self.subTest(tool=cls):
                v = self.view(cls, args, "error: no such file: x")
                self.assertTrue(v is None or v.get("failure") is True, v)


class ParallelCallsStillDescribeThemselves(unittest.TestCase):
    """The batch path skipped view() for every call in it."""

    def setUp(self):
        # _prefetch reaches the module-level registry, which is
        # populated when a Repl is built rather than at import.
        from yvsai.tools.builtin import ReadFile
        from yvsai.tools.registry import registry as live

        self.live = live
        self.had = "read_file" in live.tools
        if not self.had:
            live.add_tool(ReadFile())
            self.addCleanup(live.tools.pop, "read_file", None)

    def repl(self):
        # Only the method under test. Constructing a whole Repl would
        # boot memory, lessons and the command table for nothing.
        from yvsai.app import Repl

        return object.__new__(Repl)

    def calls(self, *paths):
        return [
            {
                "id": f"c{i}",
                "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": p}),
                },
            }
            for i, p in enumerate(paths)
        ]

    def test_a_batch_of_reads_keeps_every_view(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.py", Path(d) / "b.py"
            a.write_text("x = 1\ny = 2\n")
            b.write_text("z = 3\n")
            r = self.repl()
            r._prefetch(self.calls(str(a), str(b)))
            self.assertEqual(len(r._prefetched), 2)
            for cid, cached in r._prefetched.items():
                with self.subTest(call=cid):
                    _text, view = cached
                    self.assertIsNotNone(view, "a parallel call lost its view")
                    self.assertEqual(view["kind"], "count")

    def test_the_text_is_still_the_text(self):
        # The control: caching a pair must not change what the model
        # gets.
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            a = Path(d) / "a.py"
            a.write_text("x = 1\n")
            r = self.repl()
            r._prefetch(self.calls(str(a), str(a)))
            text, _view = next(iter(r._prefetched.values()))
            self.assertIn("x = 1", text)


class TheDiffReadsAsASwap(unittest.TestCase):
    """A replace showed all its removals, then ran out of room."""

    def edit(self, old: str, new: str, path: str = "a.py"):
        from yvsai.tools.builtin import EditFile

        return EditFile().view(
            {"path": path, "old_string": old, "new_string": new}, "ok"
        )

    def rows(self, view):
        return view.get("lines") or []

    def test_a_swap_shows_both_sides(self):
        old = "\n".join(f"old {i}" for i in range(8))
        new = "\n".join(f"new {i}" for i in range(8))
        v = self.edit(old, new)
        self.assertEqual((v["adds"], v["dels"]), (8, 8))
        body = [r for r in self.rows(v)][:15]
        self.assertTrue(
            any(r[0] == "+" for r in body), "no additions survived the cap"
        )
        self.assertTrue(any(r[0] == "-" for r in body))

    def test_a_hunk_keeps_its_removals_beside_its_additions(self):
        # Two separate changes with untouched code between them.
        old = "\n".join(["a", "OLD1", "b", "c", "d", "e", "OLD2", "f"])
        new = "\n".join(["a", "NEW1", "b", "c", "d", "e", "NEW2", "f"])
        v = self.edit(old, new)
        # `r[0] in "+-"` would be True for the "" that separates hunks:
        # an empty string is a substring of everything. Membership in a
        # tuple, not in a string.
        marks = "".join(r[0] for r in self.rows(v) if r[0] in ("+", "-"))
        self.assertEqual(marks, "-+-+", f"hunks are not paired: {marks}")

    def test_every_row_carries_its_line_number(self):
        v = self.edit("x = 1", "x = 2")
        for row in self.rows(v):
            with self.subTest(row=row):
                self.assertEqual(len(row), 3, "a row lost its line number")
                self.assertIsInstance(row[1], int)

    def test_the_numbers_are_the_files_own(self):
        # Counted from where old_string sits in the file, not from 1
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.py"
            p.write_text("\n".join(f"line {i}" for i in range(1, 21)))
            v = self.edit("line 10", "line ten", path=str(p))
            self.assertEqual([r[1] for r in self.rows(v) if r[0] == "-"], [10])

    def test_context_is_bounded_at_two_either_side(self):
        old = "\n".join([f"c{i}" for i in range(10)] + ["OLD"])
        new = "\n".join([f"c{i}" for i in range(10)] + ["NEW"])
        v = self.edit(old, new)
        ctx = [r for r in self.rows(v) if r[0] == " "]
        self.assertLessEqual(len(ctx), 4, "context ran away with the body")

    def test_the_whole_body_stays_under_fifteen_rows(self):
        old = "\n".join(f"old {i}" for i in range(60))
        new = "\n".join(f"new {i}" for i in range(60))
        v = self.edit(old, new)
        self.assertLess(len(self.rows(v)), 15)

    def test_a_dropped_hunk_is_counted(self):
        # Spaced well beyond CONTEXT so these are genuinely separate
        # hunks.
        old = "\n".join(
            (f"OLD{i}" if i % 10 == 0 else f"keep {i}") for i in range(60)
        )
        new = "\n".join(
            (f"NEW{i}" if i % 10 == 0 else f"keep {i}") for i in range(60)
        )
        v = self.edit(old, new)
        self.assertGreater(v.get("hunks_cut", 0), 0)

    def test_a_small_edit_cuts_no_hunks(self):
        # The control: "… 1 more hunk" on a diff that showed everything
        # is the same lie as a silent cut, pointing the other way.
        v = self.edit("x = 1", "x = 2")
        self.assertEqual(v.get("hunks_cut", 0), 0)

    def test_a_trimmed_hunk_is_counted_too(self):
        old = "\n".join(f"old {i}" for i in range(8))
        new = "\n".join(f"new {i}" for i in range(8))
        v = self.edit(old, new)
        self.assertGreater(v.get("rows_cut", 0), 0)

    def test_a_hunk_with_no_room_left_is_dropped_whole(self):
        old = "\n".join(
            (f"OLD{i}" if i % 10 == 0 else f"keep {i}") for i in range(60)
        )
        new = "\n".join(
            (f"NEW{i}" if i % 10 == 0 else f"keep {i}") for i in range(60)
        )
        v = self.edit(old, new)
        shown = [r for r in v["lines"] if r[0] in ("+", "-")]
        self.assertEqual(
            len(shown) % 2, 0, "a change lost one of its two halves"
        )
        for i in range(0, len(shown), 2):
            self.assertEqual(
                (shown[i][0], shown[i + 1][0]),
                ("-", "+"),
                "a removal is not beside its addition",
            )


class TheSummaryIsTheQuestionTheToolRaises(unittest.TestCase):
    """What each of these says, once it stops saying the same thing."""

    def view(self, cls, args, result):
        from yvsai.tools import builtin

        return getattr(builtin, cls)().view(args, result)

    def test_a_write_says_it_made_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "spec.md"
            p.write_text("a\nb\nc\n")
            v = self.view(
                "WriteFile", {"path": str(p), "content": "a\nb\nc\n"}, "ok"
            )
            self.assertIn("new", v["summary"])

    def test_an_append_says_what_the_file_now_holds(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "spec.md"
            p.write_text("\n".join(str(i) for i in range(320)))
            v = self.view(
                "WriteFile",
                {"path": str(p), "content": "a\nb\n", "append": True},
                "ok",
            )
            self.assertIn("320", v["summary"])
            self.assertIn("2", v["summary"])

    def test_a_write_shows_a_little_of_what_it_wrote(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "spec.md"
            p.write_text("first\nsecond\nthird\nfourth\n")
            v = self.view(
                "WriteFile",
                {"path": str(p), "content": "first\nsecond\nthird\nfourth\n"},
                "ok",
            )
            self.assertIn("first", " ".join(v["items"]))
            # The first lines it shows open under its row, six at
            # most (`render.BRIEF_ROWS`), with the count of the
            # rest.
            self.assertLessEqual(len(v["items"]), 6)
            self.assertEqual(v["items_total"], 4)
            self.assertEqual(v["start"], 1)

    def test_a_read_does_not_report_kilobytes(self):
        v = self.view("ReadFile", {"path": "a.py"}, "a.py  (240 lines)\n1\tx")
        self.assertNotIn("kB", v["summary"])

    def test_a_command_that_worked_shows_one_line(self):
        out = "\n".join(f"step {i}" for i in range(40)) + "\n1293 passed"
        v = self.view("Command", {"command": "make check"}, out)
        self.assertEqual(v["code"], 0)
        self.assertEqual(len(v["tail"]), 1)
        self.assertIn("1293 passed", v["tail"][0])

    def test_a_command_that_failed_still_shows_its_tail(self):
        # The control. A failure is where the several lines earn their
        # room.
        body = "\n".join(f"step {i}" for i in range(40))
        v = self.view("Command", {"command": "x"}, f"error: exit 1\n{body}")
        self.assertGreater(len(v["tail"]), 1)

    def test_a_command_with_no_output_shows_nothing(self):
        v = self.view("Command", {"command": "git add -A"}, "")
        self.assertEqual(v["tail"], [])

    def test_a_listing_puts_its_names_in_a_column(self):
        out = "3 matches for '*.py'\n/a/b.py  (18 B)\n/a/c.py  (32 B)\n/a/d.py  (9 B)"
        v = self.view("Glob", {"pattern": "*.py"}, out)
        self.assertGreaterEqual(len(v["items"]), 3)
        for item in v["items"]:
            self.assertNotIn("  ", item, "names are crammed onto one row")


class EveryToolIsAccountedFor(unittest.TestCase):
    """A new tool must either describe itself or say it does not."""

    # Deliberately quiet. Add a name only when the generic rendering is
    # genuinely the right answer for it, and say why.
    NO_VIEW_ON_PURPOSE: dict[str, str] = {}

    def tools(self):
        import importlib
        import inspect
        import pkgutil

        import yvsai.tools as pkg
        from yvsai.tools.registry import Tool

        out = {}
        for m in pkgutil.iter_modules(pkg.__path__):
            mod = importlib.import_module(f"yvsai.tools.{m.name}")
            for obj in vars(mod).values():
                if not inspect.isclass(obj):
                    continue
                if obj.__module__ != mod.__name__:
                    continue
                name = getattr(obj, "name", None)
                if not isinstance(name, str) or name == "unnamed":
                    continue
                if not (issubclass(obj, Tool) or hasattr(obj, "run")):
                    continue
                out.setdefault(name, obj)
        return out

    def describes(self, cls) -> bool:
        """Does anything but the base class answer for this tool?"""
        from yvsai.tools.registry import Tool

        return any("view" in vars(k) for k in cls.__mro__ if k is not Tool)

    def test_the_walk_finds_the_tools(self):
        # The control. A broken walk would make every assertion below
        # pass by finding nothing at all.
        found = self.tools()
        self.assertGreater(len(found), 20)
        for expected in ("bash", "read_file", "grep", "ask_user"):
            self.assertIn(expected, found)

    def test_every_tool_describes_itself_or_is_listed(self):
        for name, cls in sorted(self.tools().items()):
            with self.subTest(tool=name):
                describes = self.describes(cls)
                self.assertTrue(
                    describes or name in self.NO_VIEW_ON_PURPOSE,
                    f"{name} has no view() and is not in "
                    f"NO_VIEW_ON_PURPOSE — either give it one or say "
                    f"there why the generic rendering is right for it",
                )

    def test_the_exemption_list_has_no_dead_entries(self):
        # An exemption for a tool that has since grown a view() is a
        # note that has stopped being true, which is how a list like
        # this rots.
        found = self.tools()
        for name in self.NO_VIEW_ON_PURPOSE:
            with self.subTest(tool=name):
                self.assertIn(name, found, "exempts a tool that is gone")
                cls = found[name]
                self.assertFalse(
                    self.describes(cls),
                    f"{name} describes itself now; drop the exemption",
                )

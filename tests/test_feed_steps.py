"""The feed in steps: a step's reads, searches and listings fold into one row
that says what the model is doing.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render, steps, theme  # noqa: E402
from yvsai.ui.render import visible_len  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402

_SGR = re.compile(r"\x1b\[[0-9;]*m")


def _plain(s: str) -> str:
    return _SGR.sub("", s)


class _Feed(unittest.TestCase):
    MODE = "steps"
    # Under the console's own width outside a screen (78), which crops.
    COLS = 72

    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: self.COLS)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        steps.reset()
        steps.set_mode_reader(lambda: self.MODE)
        self.addCleanup(self.restore)
        self.t = theme.get("fool")
        render.user_line("go", self.t)

    def restore(self):
        hook, tr, sink = self.prev
        steps.reset()
        steps.set_mode_reader(lambda: "calls")
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def call(self, fn, display, header, args, doing="", ok=True, view=None):
        steps.note_call(fn, args, doing or "", bool(doing))
        render.tool_start(display, header, self.t)
        render.tool_block(
            display,
            header,
            "result",
            self.t,
            ok=ok,
            elapsed="0.1s",
            header_printed=True,
            view=view,
        )

    def read(self, path, doing="Checking how overrides are read", ok=True):
        self.call(
            "read_file",
            "Read",
            path,
            {"path": path},
            doing,
            ok,
            {"kind": "text", "summary": "1-120"},
        )

    def grep(self, pat, doing="Checking how overrides are read", ok=True):
        self.call("grep", "Grep", f'"{pat}"', {"pattern": pat}, doing, ok)

    def screen(self) -> str:
        return _plain(self.tr._compose())

    def steps_(self):
        return [b for b in self.tr.blocks.values() if b.kind == "step"]


class WhatFolds(unittest.TestCase):
    def test_the_file_tools(self):
        self.assertEqual(steps.classify("read_file", {}), "read")
        self.assertEqual(steps.classify("grep", {}), "search")
        self.assertEqual(steps.classify("glob", {}), "search")
        self.assertEqual(steps.classify("list_dir", {}), "list")

    def test_edits_writes_and_the_rest_keep_their_rows(self):
        for fn in (
            "edit_file",
            "write_file",
            "fetch",
            "web_search",
            "subagent_spawn",
            "subagent_wait",
            "memory_write",
            "present_file",
            "ask_user",
        ):
            self.assertIsNone(steps.classify(fn, {}), fn)

    def test_a_shell_command_folds_only_when_it_only_reads(self):
        reads = {
            "cat a.py": "read",
            "head -n 5 a.py | wc -l": "read",
            "grep -rn foo src/": "search",
            "rg foo | head": "search",
            "ls -la": "list",
            "tree src && du -sh .": "list",
            "find . -name '*.py'": "search",
            "cat a 2>/dev/null": "read",
        }
        for cmd, kind in reads.items():
            self.assertEqual(
                steps.classify("bash", {"command": cmd}), kind, cmd
            )
        for cmd in (
            "make test",
            "cat > f <<EOF",
            "echo hi > out.txt",
            "sort -o out a",
            "find . -delete",
            "find . -exec rm {} ;",
            "cat $(ls)",
            "ls; rm -rf build",
            "git status",
            "python3 -c 'print(1)'",
        ):
            self.assertEqual(
                steps.classify("bash", {"command": cmd}), "command", cmd
            )

    def test_a_background_command_keeps_its_row(self):
        args = {"command": "cat a", "background": True}
        self.assertIsNone(steps.classify("bash", args))

    def test_an_mcp_call_folds_by_its_server(self):
        self.assertEqual(steps.classify("notes__get_page", {}), "mcp:notes")

    def test_the_todo_is_absorbed_and_memory_reads_counted(self):
        self.assertEqual(steps.classify("todo", {}), "silent")
        self.assertEqual(steps.classify("memory_read", {}), "memread")
        self.assertEqual(steps.classify("memory_search", {}), "memsearch")


class AStep(_Feed):
    def test_reads_and_a_search_are_one_finished_row(self):
        self.read("core/settings.py")
        self.read("core/config.py")
        self.grep("override")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.assertTrue(blk.collapsed)
        head = _plain(blk.summary)
        self.assertIn("⧫ Read 2 files · searched 1 pattern", head)
        self.assertTrue(head.rstrip().endswith("⋯"))
        # No description on the finished row.
        self.assertNotIn("Checking", head)
        # The calls are off the buffer: one row on screen for three.
        self.assertNotIn("core/settings.py", self.screen())

    def test_the_live_row_says_what_and_the_call_in_flight(self):
        self.read("core/settings.py")
        steps.note_call(
            "grep", {"pattern": "x"}, "Checking how overrides are read", True
        )
        render.tool_start("Grep", '"override" in core/', self.t)
        (blk,) = self.steps_()
        first, second = _plain(blk.summary).split("\n")
        self.assertIn(steps.SPIN[0], first)
        self.assertIn("Checking how overrides are read", first)
        self.assertIn('↳ Grep "override" in core/', second)
        self.assertIn("1 read", second)
        self.assertEqual(visible_len(first), render.width())
        self.assertEqual(visible_len(second), render.width())
        self.assertNotIn("◍", self.screen())

    def test_it_ticks_in_the_accent(self):
        self.read("a.py")
        (blk,) = self.steps_()
        before = blk.summary
        render.pulse_live_tool()
        self.assertNotEqual(before, blk.summary)
        self.assertIn(steps.SPIN[1], _plain(blk.summary))

    def test_after_a_call_lands_the_row_says_the_model_is_working(self):
        self.read("game/index.html")
        (blk,) = self.steps_()
        first, second = _plain(blk.summary).split("\n")
        self.assertIn("Checking how overrides are read", first)
        self.assertNotIn("index.html", second)
        self.assertIn("↳ working on the next step", second)
        self.assertNotIn("waiting for the model", second)
        self.assertIn("1 read", second)
        self.assertEqual(visible_len(second), render.width())

    def test_the_wait_counts_its_own_seconds(self):
        from unittest import mock

        self.read("a.py")
        (blk,) = self.steps_()
        later = steps.time.monotonic() + 41.4
        with mock.patch.object(steps.time, "monotonic", lambda: later):
            render.pulse_live_tool()
        second = _plain(blk.summary).split("\n")[1]
        self.assertIn("↳ working on the next step · 41s", second)
        self.assertEqual(visible_len(second), render.width())

    def test_a_thought_starting_keeps_the_step_and_says_thinking(self):
        self.read("a.py")
        (blk,) = self.steps_()
        self.assertTrue(steps.thinking())
        self.assertIn("\n", blk.summary)  # still live
        second = _plain(blk.summary).split("\n")[1]
        self.assertIn("↳ thinking", second)
        self.assertNotIn("working on the next step", second)

    def test_past_fifteen_seconds_it_is_almost_done(self):
        self.read("a.py")
        (blk,) = self.steps_()
        steps.thinking()
        later = steps.time.monotonic() + 18.2
        with mock.patch.object(steps.time, "monotonic", lambda: later):
            render.pulse_live_tool()
        second = _plain(blk.summary).split("\n")[1]
        self.assertIn("↳ almost done thinking · 18s", second)
        self.assertEqual(visible_len(second), render.width())

    def test_under_fifteen_seconds_it_is_thinking(self):
        self.read("a.py")
        (blk,) = self.steps_()
        steps.thinking()
        later = steps.time.monotonic() + 14.0
        with mock.patch.object(steps.time, "monotonic", lambda: later):
            render.pulse_live_tool()
        second = _plain(blk.summary).split("\n")[1]
        self.assertIn("↳ thinking · 14s", second)

    def test_a_thought_with_no_step_open_is_nothing(self):
        self.assertFalse(steps.thinking())
        self.assertEqual(self.steps_(), [])

    def test_the_next_call_is_named_again(self):
        self.read("a.py")
        steps.note_call(
            "grep", {"pattern": "x"}, "Checking how overrides are read", True
        )
        render.tool_start("Grep", '"override" in core/', self.t)
        (blk,) = self.steps_()
        second = _plain(blk.summary).split("\n")[1]
        self.assertIn('↳ Grep "override" in core/', second)
        self.assertNotIn("waiting", second)

    def test_opened_it_shows_todays_rows_indented_and_each_folds(self):
        self.read("core/settings.py")
        self.grep("override")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.tr.toggle(blk)
        rows = self.screen().splitlines()
        head = next(r for r in rows if "Read 1 file" in r)
        self.assertIn("⌄", head)
        kids = [r for r in rows if "core/settings.py" in r or "override" in r]
        self.assertEqual(len(kids), 2)
        for r in kids:
            self.assertTrue(r.startswith("  ┆    "), r)
            self.assertEqual(visible_len(r), render.width())
        # A row of the step keeps its own fold: a click on it reaches
        # it.
        line = rows.index(kids[0])
        child = self.tr.block_at_line(line)
        self.assertIsNotNone(child)
        self.assertEqual(child.kind, "call")
        self.assertIs(child.parent, blk)
        self.tr.toggle(child)
        self.assertFalse(child.collapsed)
        self.assertGreater(len(self.screen().splitlines()), len(rows))

    def test_a_failure_is_counted_and_drawn_first(self):
        self.read("a.py")
        self.read("b.py", ok=False)
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        head = _plain(blk.summary)
        self.assertIn("1 ✗", head)
        self.tr.toggle(blk)
        body = [_plain(x) for x in blk.lines]
        self.assertIn("b.py", body[0])
        self.assertIn("✗", body[0])

    def test_a_narrow_row_sheds_whole_counts(self):
        row = steps.StepRow(
            live=False,
            counts={"read": 3, "search": 1, "list": 1},
            fails=1,
            calls=5,
            secs=4,
        )
        for cols in (40, 50, 62):
            text = _plain(
                render._render_to_line(steps.markup(row, self.t, cols))
            )
            self.assertEqual(visible_len(text), cols, text)
            self.assertNotRegex(text, r"\d…", text)  # never `listed 1…`
            self.assertIn("1 ✗", text)
            self.assertIn("4s ⋯", text)
            self.assertIn("Read 3 files", text)

    def test_the_failure_is_in_the_error_tone(self):
        self.read("b.py", ok=False)
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        markup = steps.markup(
            steps.StepRow(live=False, counts={"read": 1}, fails=1, calls=1),
            self.t,
            self.COLS,
        )
        self.assertIn(f"[{self.t.error}]1 ✗[/]", markup)
        self.assertIn("✗", _plain(blk.summary))


class WhereAStepEnds(_Feed):
    def test_an_edit_keeps_its_row_and_ends_the_fold(self):
        self.read("a.py")
        self.call("edit_file", "Update", "a.py", {"path": "a.py"}, "Fixing")
        self.read("a.py")
        render.turn_footer(self.t, None)
        self.assertEqual(len(self.steps_()), 2)
        self.assertIn("Update  a.py", self.screen())

    def test_a_command_folds_into_the_step(self):
        self.read("a.py")
        self.call(
            "bash", "Bash", "make test", {"command": "make test"}, "Testing"
        )
        render.turn_footer(self.t, None)
        self.assertEqual(len(self.steps_()), 1)
        self.assertNotIn("Bash    make test", self.screen())
        self.assertIn("ran 1 command", self.screen().lower())

    def test_the_done_row_counts_commands_first_and_denials(self):
        row = steps.StepRow(
            live=False,
            counts={"command": 10, "list": 3},
            denied=1,
            calls=14,
            secs=14,
        )
        text = row.line(self.t, 100)
        self.assertIn("Ran 10 commands · listed 3 directories", text)
        self.assertIn("1 denied", text)

    def test_a_new_description_updates_the_step_and_keeps_counting(self):
        steps.new_round()
        self.read("a.py", doing="Reading the settings")
        steps.new_round()
        self.read("b.py", doing="Reading the settings")
        steps.new_round()
        self.read("c.py", doing="Checking the tests")
        render.turn_footer(self.t, None)
        (a,) = self.steps_()
        self.assertIn("Read 3 files", _plain(a.summary))

    def test_calls_of_one_round_are_one_step_showing_the_latest(self):
        steps.new_round()
        self.read("a.py", doing="Reading the settings")
        self.read("b.py", doing="Checking the tests")
        (blk,) = self.steps_()
        self.assertIn("Checking the tests", _plain(blk.summary))
        render.turn_footer(self.t, None)
        self.assertIn("Read 2 files", _plain(blk.summary))

    def test_a_call_without_a_description_stays_in_the_step(self):
        steps.new_round()
        self.read("a.py", doing="Reading the settings")
        steps.new_round()
        self.read("b.py", doing="")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.assertIn("Read 2 files", _plain(blk.summary))

    def test_prose_to_the_person_ends_it(self):
        self.read("a.py")
        render.assistant_open(self.t)
        render.w("Here is what I found.\n")
        self.read("b.py")
        render.turn_footer(self.t, None)
        self.assertEqual(len(self.steps_()), 2)

    def test_the_turns_end_closes_it(self):
        self.read("a.py")
        (blk,) = self.steps_()
        self.assertIn("\n", blk.summary)  # live: two rows
        render.turn_footer(self.t, None)
        self.assertNotIn("\n", blk.summary)


class AThoughtFoldsIntoTheStepItIsIn(_Feed):
    """A thought while a step runs is the step's: its Think row goes into the
    step's fold, and the calls after it carry on in the same step."""

    def think(self, started=True):
        took = steps.thinking() if started else False
        start = self.tr.mark()
        blk = self.tr.add_block("reasoning", ["  I should look."], "✵ Think")
        self.assertEqual(blk.anchor, start)
        steps.thought(blk.anchor)
        return took, blk

    def test_a_thought_before_the_first_call_stays_on_the_feed(self):
        took, think = self.think()
        self.assertFalse(took)
        self.read("a.py")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.assertIsNot(think.parent, blk)
        self.assertIn("Think", self.screen())

    def test_a_thought_between_calls_folds_into_the_step(self):
        self.read("a.py")
        took, think = self.think()
        self.assertTrue(took)
        self.read("b.py")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.assertIs(think.parent, blk)
        self.assertIn("Read 2 files", _plain(blk.summary))
        self.assertNotIn("Think", self.screen())  # folded
        self.tr.toggle(blk)
        self.assertIn("Think", self.screen())  # in the step's fold

    def test_after_the_thought_it_is_working_on_the_next_step(self):
        self.read("a.py")
        self.think()
        (blk,) = self.steps_()
        second = _plain(blk.summary).split("\n")[1]
        self.assertIn("working on the next step", second)
        self.assertNotIn("thinking", second)

    def test_calls_with_nothing_between_are_still_one_step(self):
        self.read("a.py")
        self.read("b.py")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.assertIn("Read 2 files", _plain(blk.summary))


class WhenTheWindowMoves(_Feed):
    def test_a_step_is_drawn_again_at_the_new_width(self):
        self.read("core/settings.py")
        render.turn_footer(self.t, None)
        (blk,) = self.steps_()
        self.tr.toggle(blk)
        for cols in (60, 76):
            self.COLS = cols
            render.set_width_hook(lambda c=cols + 2: c)
            render.resized()
            self.tr.rebake(
                cols,
                lambda row, c: render.rebake_row(row, self.t, c),
                lambda src, c, kind: render.rebake_body(src, self.t, c, kind),
            )
            for r in self.screen().splitlines():
                if "┆" in r:
                    self.assertEqual(visible_len(r), cols, r)


class TheOldFeed(_Feed):
    MODE = "calls"

    def test_calls_is_todays_feed_byte_for_byte(self):
        self.read("core/settings.py")
        self.grep("override")
        render.turn_footer(self.t, None)
        got = self.tr._compose()
        self.assertEqual(self.steps_(), [])
        # The same calls drawn with nothing noted are today's feed.
        tr2 = Transcript()
        render.set_transcript(tr2)
        render.set_sink(tr2)
        render.end_batch()
        steps.reset()
        render.user_line("go", self.t)
        for _fn, disp, head, view in (
            (
                "read_file",
                "Read",
                "core/settings.py",
                {"kind": "text", "summary": "1-120"},
            ),
            ("grep", "Grep", '"override"', None),
        ):
            render.tool_start(disp, head, self.t)
            render.tool_block(
                disp,
                head,
                "result",
                self.t,
                ok=True,
                elapsed="0.1s",
                header_printed=True,
                view=view,
            )
        render.turn_footer(self.t, None)
        self.assertEqual(
            _SGR.sub("", got).split("\n")[1:],
            _SGR.sub("", tr2._compose()).split("\n")[1:],
        )


class TheReplay(_Feed):
    def test_a_replayed_call_with_no_live_row_folds_too(self):
        steps.new_round()
        for path in ("a.py", "b.py"):
            steps.note_call("read_file", {"path": path}, "Reading", True)
            render.tool_block("Read", path, "result", self.t, ok=True)
        steps.boundary()
        (blk,) = self.steps_()
        self.assertIn("Read 2 files", _plain(blk.summary))


class TheDescription(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.registry import Registry, Tool

        class Echo(Tool):
            name = "echo"
            description = "Echo."
            parameters = {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            }
            got: dict = {}

            def run(self, **kw):
                Echo.got = dict(kw)
                return "ok"

        class Own(Echo):
            name = "own"
            parameters = {
                "type": "object",
                "properties": {"doing": {"type": "string"}},
            }

        self.Echo = Echo
        self.reg = Registry()
        self.reg.tools_enabled = True
        self.reg.add_tool(Echo())
        self.reg.add_tool(Own())

    def test_every_schema_the_model_sees_asks_for_it(self):
        for s in self.reg.tool_schemas() or []:
            params = s["function"]["parameters"]
            self.assertIn("doing", params["properties"])
            if s["function"]["name"] != "own":
                self.assertTrue(params["properties"]["doing"]["description"])
        echo = next(
            s
            for s in self.reg.tool_schemas()
            if s["function"]["name"] == "echo"
        )
        self.assertIn("doing", echo["function"]["parameters"]["required"])
        # The tool's own declaration is untouched.
        self.assertNotIn("doing", self.Echo.parameters["properties"])

    def test_it_is_taken_off_before_the_tool_runs(self):
        raw = json.dumps({"text": "hi", "doing": "Saying hello"})
        self.assertEqual(self.reg.dispatch("echo", raw), "ok")
        self.assertEqual(self.Echo.got, {"text": "hi"})
        args, _ = self.reg.arguments("echo", raw)
        self.assertNotIn("doing", args)
        self.assertEqual(self.reg.doing_of("echo", raw), "Saying hello")

    def test_inside_an_envelope_too(self):
        raw = json.dumps({"arguments": {"text": "x"}, "doing": "Echoing"})
        self.assertEqual(self.reg.dispatch("echo", raw), "ok")
        self.assertEqual(self.Echo.got, {"text": "x"})
        self.assertEqual(self.reg.doing_of("echo", raw), "Echoing")

    def test_a_tool_that_owns_the_name_keeps_it(self):
        raw = json.dumps({"doing": "mine"})
        self.reg.dispatch("own", raw)
        self.assertEqual(self.Echo.got, {"doing": "mine"})
        self.assertEqual(self.reg.doing_of("own", raw), "")

    def test_missing_is_never_refused_and_is_filled(self):
        self.assertEqual(self.reg.dispatch("echo", '{"text": "a"}'), "ok")
        self.assertEqual(self.reg.doing_of("echo", '{"text": "a"}'), "")
        self.assertEqual(
            steps.filled("Read", "core/x.py"), "Reading core/x.py"
        )
        self.assertTrue(steps.filled("Bash", "make").startswith("Running"))

    def test_rewording_it_moves_no_key(self):
        from yvsai.core import harness, session

        a = {"path": "a.py", "doing": "One thing"}
        b = {"path": "a.py", "doing": "Another"}
        self.assertEqual(
            session._target("read_file", a), session._target("read_file", b)
        )
        self.assertEqual(
            session._target("read_file", a),
            session._target("read_file", {"path": "a.py"}),
        )
        self.assertEqual(
            harness.repeat_key("read_file", json.dumps(a)),
            harness.repeat_key("read_file", json.dumps(b)),
        )
        self.assertNotIn("One", session._header("read_file", json.dumps(a)))


class TheSetting(unittest.TestCase):
    def test_steps_by_default(self):
        from yvsai.core.params import ALL

        p = ALL["feed"]
        self.assertEqual(p.default, "steps")
        self.assertEqual(tuple(p.choices), ("steps", "calls"))

    def test_the_harness_tells_the_model(self):
        from yvsai.core.params import HARNESS

        self.assertIn("Every call takes doing", HARNESS)

    def test_the_glyphs_have_ascii_forms(self):
        from yvsai.ui import caps

        uni = {u for u, _a in caps.MARKS.values()}
        for ch in (*steps.SPIN, steps.CALL_MARK, steps.OPEN_MARK):
            self.assertIn(ch, uni, ch)


class TheCard(unittest.TestCase):
    """The model's description is its reason on the approval card, a row of its
    own, never part of the command the card asks about."""

    def setUp(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Screen

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.width = lambda: 80
        self.screen.height = lambda: 24

    def card(self, **extra):
        self.screen._appr = {
            "command": "cat a.py",
            "description": "",
            "asker": None,
            "labels": {},
            **extra,
        }
        self.screen._appr_off = 0
        return "".join(t for _c, t in self.screen._approval_fragments())

    def test_the_card_says_the_models_reason(self):
        text = self.card(reason="Checking how overrides are read")
        self.assertIn("model's reason: Checking how overrides are read", text)
        self.assertNotIn("Checking", text.split("\n")[1])  # not the command
        self.assertEqual(self.screen._approval_height(), text.count("\n") + 1)

    def test_a_card_with_none_is_as_it_was(self):
        text = self.card()
        self.assertNotIn("model's reason", text)
        self.assertEqual(self.screen._approval_height(), text.count("\n") + 1)

    def test_ask_approval_puts_it_on_the_card(self):
        import inspect

        sig = inspect.signature(self.screen.ask_approval)
        self.assertIn("reason", sig.parameters)


if __name__ == "__main__":
    unittest.main()

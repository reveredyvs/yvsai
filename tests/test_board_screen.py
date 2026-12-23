"""The agent board on a real screen: what a user sees and the keys they press."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from tests import sandbox_home


def grid(sc, cols, rows) -> list[str]:
    ps, mh = PScreen(), MouseHandlers()

    async def draw():
        with set_app(sc.app):
            sc.app.layout.container.write_to_screen(
                ps, mh, WritePosition(0, 0, cols, rows), "", False, None
            )
            ps.draw_all_floats()

    asyncio.run(draw())
    return [
        "".join(ps.data_buffer[y][x].char for x in range(cols)).rstrip()
        for y in range(rows)
    ]


class _Board(unittest.TestCase):
    COLS, ROWS = 80, 24

    def setUp(self):
        import importlib

        from yvsai import paths

        home = Path(tempfile.mkdtemp(prefix="yvsai-boardsc-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        importlib.reload(paths)
        from yvsai import commands as C
        from yvsai.core import agents, roster
        from yvsai.ui import board, render, theme

        C.load()
        from yvsai.ui.screen import Screen, Transcript

        self.a, self.ro, self.board = agents, roster, board
        self.addCleanup(agents.set_self, agents.me())
        self.addCleanup(roster.resign)
        self.root = agents.create(goal="root", depth=0, parent_pid=os.getpid())
        agents.set_self(self.root)
        self.cwd = str(home / "work")
        os.makedirs(self.cwd)
        prev = os.getcwd()
        os.chdir(self.cwd)
        self.addCleanup(os.chdir, prev)

        self.out = io.StringIO()
        self.size = Size(rows=self.ROWS, columns=self.COLS)
        vt = Vt100_Output(self.out, lambda: self.size, term="xterm")
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.interrupted = []
        self.submitted = []
        self.sc = Screen(
            theme.get("fool", "night"),
            str(home / "h"),
            self.tr,
            on_interrupt=lambda: self.interrupted.append(1),
            on_submit=self.submitted.append,
        )
        self.sc.width = lambda: self.size.columns
        self.sc.height = lambda: self.size.rows
        prevw = render._width_hook
        render.set_width_hook(lambda: self.size.columns)
        self.addCleanup(render.set_width_hook, prevw)
        self.tr.write("the transcript\n")

        sc = self.sc

        class App:
            screen = sc
            t = theme.get("fool", "night")
            _booting = False

        self.app = App()

    # -- the tree --------------------------------------------------------

    def kid(self, name, parent=None, depth=1, **status):
        spec = self.a.create(
            goal=f"{name}'s goal",
            name=name,
            parent=(parent or self.root).id,
            depth=depth,
            parent_pid=os.getpid(),
            role=f"a senior {name}",
            done_when=f"{name} is done",
            origin="alpha-polaris",
        )
        if status:
            self.a.write_status(spec.id, **status)
        return spec

    def team(self):
        self.asker = self.kid("tests", state="working", pid=os.getpid())
        self.a.ask_approval(self.asker.id, "bash", "rm -rf build/")
        self.busy = self.kid("reviewer", state="working", pid=os.getpid())
        self.asleep = self.kid("summariser", state="waiting", saved=True)
        self.gone = self.kid("docs-sweep", state="finished", files=["a.md"])

    # -- driving ---------------------------------------------------------

    def open(self):
        from yvsai import app as A

        A.Repl.cmd(self.app, "/agents")
        return self.board.current(self.sc)

    def rows(self, cols=None, rows=None):
        return grid(self.sc, cols or self.COLS, rows or self.ROWS)

    def press(self, *keys):
        kb = self.sc.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys(keys) if b.filter()]
        self.assertTrue(matches, f"nothing is bound to {keys}")
        sc = self.sc

        class _Event:
            app = sc.app
            current_buffer = sc.input.buffer
            data = ""

        matches[-1].call(_Event())

    def row_of(self, rows, needle):
        for i, r in enumerate(rows):
            if needle in r:
                return i
        self.fail(f"{needle!r} is not on screen:\n" + "\n".join(rows))


class BareAgentsOpensTheBoard(_Board):
    def test_it_stands_in_for_the_transcript_and_writes_nothing(self):
        self.team()
        before = list(self.tr.lines)
        b = self.open()
        self.assertIsNotNone(b)
        self.assertIn(b, self.sc.slots["over"])
        rows = self.rows()
        self.assertFalse(any("the transcript" in r for r in rows))
        self.row_of(rows, "Needs you")
        for name in ("tests", "reviewer", "summariser", "docs-sweep"):
            self.row_of(rows, name)
        self.assertEqual(self.tr.lines, before, "it wrote into the feed")

    def test_the_groups_read_in_the_order_of_what_they_ask(self):
        self.team()
        self.open()
        rows = self.rows()
        at = [
            self.row_of(rows, w)
            for w in ("Needs you", "Working", "Waiting", "Done")
        ]
        self.assertEqual(at, sorted(at))
        self.assertLess(self.row_of(rows, "approve: bash"), at[1])

    def test_the_rule_says_how_many_and_how_many_need_you(self):
        self.team()
        self.open()
        top = self.rows()[0]
        self.assertIn("agents", top)
        self.assertIn("4", top)
        self.assertIn("1 needs you", top)

    def test_an_empty_board_says_what_would_be_on_it(self):
        self.open()
        self.row_of(self.rows(), "no agents")

    def test_the_old_listing_is_a_verb(self):
        from yvsai import app as A

        self.team()
        A.Repl.cmd(self.app, "/agents list")
        self.assertIsNotNone(self.sc._aside)
        self.assertEqual(self.sc.slots["over"], [])


class ItFitsAnyWindow(_Board):
    def check(self, cols, rows):
        self.size = Size(rows=rows, columns=cols)
        self.team()
        self.open()
        got = self.rows(cols, rows)
        top = next(i for i, r in enumerate(got) if "agents" in r)
        self.assertTrue(got[top].startswith("◤"), got[top])
        self.assertTrue(got[top].endswith("◥"), got[top])
        # The composer is still there under it.
        self.assertTrue(any(r.startswith("◤") for r in got[top + 1 :]))
        for name in ("tests", "reviewer", "summariser", "docs-sweep"):
            self.assertEqual(sum(name in r for r in got[:-4]) >= 1, True, name)
        return got

    def test_80_by_24_is_one_column_with_the_brief_under_the_list(self):
        got = self.check(80, 24)
        self.assertFalse(any("│ " in r and "role" in r for r in got))
        self.assertGreater(
            self.row_of(got, "role"), self.row_of(got, "docs-sweep")
        )

    def test_120_columns_is_two_panes(self):
        got = self.check(120, 30)
        r = self.row_of(got, "role")
        self.assertIn("│", got[r])
        self.assertLess(got[r].index("│"), got[r].index("role"))

    def test_60_columns_still_draws(self):
        self.check(60, 24)

    def test_a_long_goal_is_cropped_never_wrapped_into_the_list(self):
        self.kid(
            "verbose",
            state="working",
            pid=os.getpid(),
        )
        spec = self.a.read_spec(
            next(s.id for s in self.a.roster() if s.name == "verbose")
        )
        with open(self.a.trace_file(spec.id), "a") as f:
            f.write(
                json.dumps(
                    {
                        "kind": "tool_run",
                        "tool": "bash",
                        "args": {"command": "echo " + "word " * 80},
                    }
                )
                + "\n"
            )
        self.open()
        got = self.rows()
        # One row of the list carries the call, cut with an ellipsis;
        # none of it spilled onto a row of its own.
        listed = got[: self.row_of(got, "── verbose")]
        hits = [r for r in listed if "echo word" in r]
        self.assertEqual(len(hits), 1, "\n".join(got))
        self.assertIn("…", hits[0])
        self.assertFalse(any(r.lstrip().startswith("word") for r in got))


class TheKeys(_Board):
    def test_down_selects_the_next_and_the_brief_follows(self):
        self.team()
        self.open()
        self.row_of(self.rows(), "a senior tests")
        self.press(Keys.Down)
        self.row_of(self.rows(), "a senior reviewer")
        self.press(Keys.Up)
        self.row_of(self.rows(), "a senior tests")

    def test_the_selection_follows_the_agent_when_the_rows_regroup(self):
        self.team()
        b = self.open()
        self.press(Keys.Down)  # reviewer
        self.assertEqual(b.selected().name, "reviewer")
        # Another agent comes to need you and the rows move under it.
        self.a.ask_approval(self.asleep.id, "bash", "make")
        b.refresh(force=True)
        self.assertEqual(b.selected().name, "reviewer")

    def test_arrows_go_to_the_board_with_text_typed(self):
        # No empty-composer clause: a half-typed line must not walk the
        # history under the board.
        self.team()
        b = self.open()
        self.sc.input.buffer.text = "half a thought"
        self.press(Keys.Down)
        self.assertEqual(b.selected().name, "reviewer")

    def test_a_card_over_the_board_takes_the_arrows(self):
        self.team()
        b = self.open()
        self.sc._appr = {"command": "x", "sel": 0, "off": 0}
        self.addCleanup(setattr, self.sc, "_appr", None)
        self.press(Keys.Down)
        self.assertEqual(b.selected().name, "tests")

    def test_the_status_line_says_the_boards_keys(self):
        from yvsai.ui.keymap import Ctx

        self.team()
        self.open()
        self.assertIs(self.sc.context(), Ctx.BOARD)
        line = self.rows()[-1]
        for word in ("esc", "back", "step in"):
            self.assertIn(word, line)


class SteppingIn(_Board):
    def saved(self):
        from yvsai.core import agent_state

        self.team()
        agent_state.state_file(self.asleep.id).write_text(
            json.dumps(
                {
                    "version": agent_state.VERSION,
                    "history": [
                        {"role": "system", "content": "SYSTEM PROMPT"},
                        {
                            "role": "user",
                            "content": '<agent_message_ab12 from="root">'
                            "summarise the \x1b[31mlog\x1b[0m"
                            "</agent_message_ab12>",
                        },
                        {
                            "role": "assistant",
                            "content": "Reading it now.",
                            "reasoning": "PRIVATE WORKING",
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": json.dumps(
                                            {"path": "build.log"}
                                        ),
                                    },
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "name": "read_file",
                            "content": "line one of the log\nline two",
                        },
                        {"role": "assistant", "content": "The build passed."},
                    ],
                }
            )
        )

    def step_into(self, name):
        b = self.open()
        while b.selected().name != name:
            self.press(Keys.Down)
        self.press(Keys.ControlM)
        deadline = time.time() + 5
        while b.inside is not None and b.inside.lines is None:
            if time.time() > deadline:
                self.fail("the conversation never arrived")
            time.sleep(0.01)
        return b

    def test_enter_opens_a_saved_agents_conversation(self):
        self.saved()
        self.step_into("summariser")
        rows = self.rows(120, 30)
        for said in (
            "summarise the log",
            "Reading it now",
            "build.log",
            "The build passed",
        ):
            self.row_of(rows, said)
        screen = "\n".join(rows)
        self.assertNotIn("SYSTEM PROMPT", screen)
        self.assertNotIn("PRIVATE WORKING", screen)
        self.assertNotIn("<agent_message", screen)
        self.assertNotIn("^[", screen)
        self.assertNotIn("[31m", screen)

    def test_it_says_how_to_message_it_and_invents_no_route(self):
        self.saved()
        self.step_into("summariser")
        screen = " ".join(self.rows(120, 30))
        self.assertIn("ask the model", screen)
        self.assertIn("subagent_message", screen)

    def test_esc_steps_back_then_closes_and_never_stops_the_turn(self):
        self.saved()
        self.sc.busy = True
        self.addCleanup(setattr, self.sc, "busy", False)
        b = self.step_into("summariser")
        self.press(Keys.Escape)
        self.assertIsNone(b.inside)
        self.assertIn(b, self.sc.slots["over"])
        self.press(Keys.Escape)
        self.assertEqual(self.sc.slots["over"], [])
        self.assertEqual(self.interrupted, [])
        self.row_of(self.rows(), "the transcript")

    def test_enter_with_text_typed_sends_the_text(self):
        self.team()
        b = self.open()
        self.sc.input.buffer.text = "tell reviewer to stop"
        self.press(Keys.ControlM)
        self.assertIsNone(b.inside)
        self.assertEqual(self.submitted, ["tell reviewer to stop"])

    def test_an_agent_with_no_saved_state_shows_its_calls_and_report(self):
        self.team()
        with open(self.a.trace_file(self.gone.id), "a") as f:
            f.write(
                json.dumps(
                    {
                        "kind": "tool_run",
                        "tool": "write_file",
                        "args": {"path": "a.md"},
                    }
                )
                + "\n"
            )
        self.a.result_file(self.gone.id).write_text("# goal\n\nWrote a.md.")
        self.step_into("docs-sweep")
        rows = self.rows(120, 30)
        self.row_of(rows, "a.md")
        self.row_of(rows, "Wrote a.md.")
        self.row_of(rows, "has ended")

    def test_a_report_written_after_the_save_is_shown(self):
        # Woken, then finished: the saved conversation is the old one
        # and the report is newer than it.
        self.saved()
        from yvsai.core import agent_state

        past = time.time() - 60
        os.utime(agent_state.state_file(self.asleep.id), (past, past))
        self.a.result_file(self.asleep.id).write_text("# g\n\nAll summarised.")
        self.step_into("summariser")
        self.row_of(self.rows(120, 30), "All summarised.")

    def test_a_long_conversation_is_wrapped_once_not_per_frame(self):
        self.saved()
        b = self.step_into("summariser")
        self.rows(120, 30)
        calls = []
        real = self.board._wrap
        self.board._wrap = lambda *a: calls.append(1) or real(*a)
        self.addCleanup(setattr, self.board, "_wrap", real)
        self.rows(120, 30)
        self.rows(120, 30)
        self.assertEqual(calls, [], "the conversation was wrapped again")
        self.assertIsNotNone(b.inside)

    def test_an_arrow_before_the_conversation_lands_changes_nothing(self):
        self.saved()
        b = self.open()
        while b.selected().name != "summariser":
            self.press(Keys.Down)
        gate = __import__("threading").Event()
        real = self.board.agentboard.conversation
        self.board.agentboard.conversation = lambda e: gate.wait(5) and real(e)
        self.addCleanup(setattr, self.board.agentboard, "conversation", real)
        self.press(Keys.ControlM)
        self.press(Keys.Up)
        gate.set()
        deadline = time.time() + 5
        while b.inside.lines is None and time.time() < deadline:
            time.sleep(0.01)
        self.assertIsNone(b.inside.off, "the arrow moved a page not there")

    def test_a_peer_terminal_shows_its_row_in_full(self):
        self.ro.claim(
            cwd=self.cwd,
            uuid="b",
            pid=os.getppid(),
            name="bravo-sirius",
            goal="tidy the theme",
            busy_since=time.time(),
        )
        self.step_into("bravo-sirius")
        rows = self.rows(120, 30)
        self.assertRegex("\n".join(rows), rf"pid +{os.getppid()}")
        self.row_of(rows, "peer_message")


class OtherViewsComeFirst(_Board):
    def test_a_panel_over_the_board_closes_first(self):
        self.team()
        b = self.open()
        self.sc.show_aside("note", "a panel")
        self.press(Keys.Escape)
        self.assertIsNone(self.sc._aside)
        self.assertIn(b, self.sc.slots["over"])

    def test_the_palette_over_the_board_closes_first(self):
        self.team()
        b = self.open()
        self.sc.input.buffer.text = "/ag"
        self.press(Keys.Escape)
        self.assertEqual(self.sc.input.buffer.text, "")
        self.assertIn(b, self.sc.slots["over"])

    def test_control_c_closes_the_board_and_does_not_quit(self):
        self.team()
        self.open()
        exited = []
        self.sc.app.exit = lambda *a, **k: exited.append(1)
        self.press(Keys.ControlC)
        self.assertEqual(self.sc.slots["over"], [])
        self.assertEqual(exited, [])


class FindIsTheTranscripts(_Board):
    """^F finds in the conversation, and the board stands in for it."""

    def test_ctrl_f_under_the_board_does_nothing(self):
        from yvsai.ui import keymap

        for n in range(60):
            self.tr.write(f"row {n} the needle\n")
        self.team()
        b = self.open()
        self.sc.body.vertical_scroll = 7
        follow = self.sc._follow
        self.press(Keys.ControlF)
        self.assertFalse(self.sc.find.is_open)
        self.assertIs(self.sc.context(), keymap.Ctx.BOARD)
        self.assertEqual(self.sc.body.vertical_scroll, 7)
        self.assertEqual(self.sc._follow, follow)
        self.assertIn(b, self.sc.slots["over"], "it closed the board")
        # And nothing says it would: the board's footer offers no ^F.
        self.assertNotIn(
            "^F", [k.key for k in keymap.footer(keymap.Ctx.BOARD)]
        )

    def test_once_it_closes_ctrl_f_finds_again(self):
        self.tr.write("the needle\n")
        self.open()
        self.press(Keys.Escape)
        self.assertEqual(self.sc.slots["over"], [])
        self.press(Keys.ControlF)
        self.assertTrue(self.sc.find.is_open)


class Refreshing(_Board):
    def test_nothing_is_read_on_a_frame(self):
        self.team()
        b = self.open()

        def boom():
            raise AssertionError("read on a frame")

        b.reader.read = boom
        for _ in range(3):
            self.rows()

    def test_a_tick_reads_at_most_once_a_second_and_the_last_always(self):
        self.team()
        b = self.open()
        reads = []
        real = b.reader.read
        b.reader.read = lambda: reads.append(1) or real()
        clock = [1000.0]
        self.board._now = lambda: clock[0]
        self.addCleanup(setattr, self.board, "_now", time.monotonic)
        b._read_at = clock[0]
        self.board.tick(self.sc)
        self.assertEqual(reads, [])
        clock[0] += 1.1
        self.board.tick(self.sc)
        self.assertEqual(reads, [1])
        self.board.tick(self.sc, force=True)
        self.assertEqual(reads, [1, 1])

    def test_with_no_board_up_a_tick_reads_nothing(self):
        self.team()
        self.board.tick(self.sc, force=True)  # must not raise or open one
        self.assertEqual(self.sc.slots["over"], [])

    def test_the_agent_watcher_ticks_it_at_each_pass_and_as_it_ends(self):
        from yvsai.core.session import Session

        ticks = []

        class Stub:
            _agent_watch = None

            def _agents_ticked(self, force=False):
                ticks.append(force)

            def _count_agents(self):
                return 0

            _worker = None

        s = Stub()
        Session.watch_agents(s)
        s._agent_watch.join(5)
        self.assertEqual(ticks[0], False)
        self.assertEqual(ticks[-1], True)

    def test_needs_you_is_drawn_before_the_card_holds_the_pass(self):
        # The card blocks the watcher's pass for up to five minutes,
        # and the second's floor may have skipped this pass's first
        # read.
        from yvsai.core.session import Session

        ticks, seen_at_ask = [], []
        kid = self.kid("asks", state="working", pid=os.getpid())
        self.a.ask_approval(kid.id, "bash", "make")

        class Stub:
            _agent_watch = None
            _worker = None

            def _agents_ticked(self, force=False):
                ticks.append(force)

            def _count_agents(self):
                return 0

            def _schedule_blocking(self, fn):
                return fn()

            def _agent_approval(self, req):
                seen_at_ask.append(list(ticks))
                return "once"

        s = Stub()
        Session.watch_agents(s)
        s._agent_watch.join(5)
        self.assertIn(True, seen_at_ask[0])

    def test_a_board_fault_does_not_end_the_watcher_s_approvals(self):
        from yvsai.core.session import Session

        asked = []
        kid = self.kid("asks", state="working", pid=os.getpid())
        self.a.ask_approval(kid.id, "bash", "make")

        class Stub:
            _agent_watch = None
            _worker = None

            def _agents_ticked(self, force=False):
                raise RuntimeError("the board broke")

            def _count_agents(self):
                return 0

            def _schedule_blocking(self, fn):
                return fn()

            def _agent_approval(self, req):
                asked.append(req["id"])
                return "once"

        s = Stub()
        Session.watch_agents(s)
        s._agent_watch.join(5)
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()

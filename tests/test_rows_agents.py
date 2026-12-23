"""The agent tools' rows read as words."""

from __future__ import annotations

import json
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _keep_registry(test) -> None:
    import copy

    from yvsai.tools.registry import registry

    fields = ("tools", "parked", "unparked", "held", "denied")
    saved = {f: copy.copy(getattr(registry, f)) for f in fields}
    flag = registry.read_untrusted

    def put_back():
        for f, v in saved.items():
            cur = getattr(registry, f)
            cur.clear()
            cur.update(v)
        registry.read_untrusted = flag

    test.addCleanup(put_back)


class _AliasStub(BaseHTTPRequestHandler):
    """The gateway refusing a tool name it never allocated, mid-stream, then a
    plain answer once the model has been told."""

    bodies: list[dict] = []

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        _AliasStub.bodies.append(json.loads(self.rfile.read(n) or b"{}"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if len(_AliasStub.bodies) == 1:
            self.wfile.write(
                _sse(
                    [
                        {
                            "error": {
                                "message": (
                                    "cannot restore tool name from "
                                    "response: alias mcp__vsrv__"
                                    "no_such_tool has no unique "
                                    "request-local match"
                                )
                            }
                        }
                    ]
                )
            )
            return
        self.wfile.write(
            _sse(
                [
                    {"choices": [{"delta": {"content": "ok"}, "index": 0}]},
                    {
                        "choices": [
                            {"delta": {}, "finish_reason": "stop", "index": 0}
                        ],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 1},
                    },
                ]
            )
        )

    def log_message(self, *a):
        """Silence."""


class ThePlumbingLineIsTheTraces(unittest.TestCase):
    def setUp(self):
        _keep_registry(self)
        _AliasStub.bodies = []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _AliasStub)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def _send(self):
        import io

        from yvsai.core import trace
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        buf = io.StringIO()
        render.set_sink(buf)
        self.addCleanup(render.set_sink, None)
        seen: list[tuple[str, dict]] = []
        real = trace.event

        def rec(kind, **fields):
            seen.append((kind, fields))
            return real(kind, **fields)

        s = Session()
        s.client = ChatClient(
            f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        )
        s.srv.state.running = True
        with mock.patch.object(trace, "event", rec):
            s._send("go")
        screen = re.sub(r"\033\[[0-9;]*m", "", buf.getvalue())
        return screen, seen

    def test_the_screen_does_not_say_it(self):
        screen, _ = self._send()
        self.assertNotIn("before it was loaded", screen)
        self.assertNotIn("telling the model", screen)

    def test_the_trace_does(self):
        _, seen = self._send()
        kinds = [k for k, f in seen if k == "tool_unreached"]
        self.assertEqual(kinds, ["tool_unreached"])
        (fields,) = [f for k, f in seen if k == "tool_unreached"]
        self.assertEqual(fields.get("tool"), "no_such_tool")

    def test_the_model_is_still_told(self):
        """The control: the second request carries dispatch's answer, so the
        line went and the remedy did not."""
        self._send()
        self.assertEqual(len(_AliasStub.bodies), 2)
        again = json.dumps(_AliasStub.bodies[1]["messages"])
        self.assertIn("no_such_tool", again)
        self.assertIn("unreached_fix", again)


class ASpawnRowCropsAtItsTail(unittest.TestCase):
    """`gold-price · researcher · find today's gold price…` is a name, a kind
    and a sentence."""

    ARGS = {
        "name": "gold-price",
        "type": "researcher",
        "goal": "find today's gold price in US dollars per troy ounce "
        "from two independent sources",
    }

    def arg(self, cols):
        from yvsai.core import session as S
        from yvsai.tools.agent import AgentSpawn
        from yvsai.ui import fog

        head = S._first_line(AgentSpawn().row(self.ARGS))
        self.assertIsInstance(head, fog.Prose)
        line = fog.plain(fog.Row(mark="⧫", verb="Spawn", arg=head), cols)
        return line[len(fog.GUTTER) + 2 + fog.VERB_W + 1 :].rstrip()

    def test_the_name_leads_and_the_tail_is_cut(self):
        for cols in (60, 80, 100, 120):
            with self.subTest(cols=cols):
                got = self.arg(cols)
                self.assertTrue(got.startswith("gold-price · researcher"), got)
                self.assertEqual(got.count("…"), 1, got)
                self.assertTrue(got.endswith("…"), got)

    def test_with_room_the_sentence_starts(self):
        self.assertTrue(
            self.arg(100).startswith("gold-price · researcher · find today's")
        )

    def test_it_is_cut_on_a_word(self):
        got = self.arg(100)
        self.assertIn(got[: -len("…")].split()[-1], self.ARGS["goal"].split())

    def test_a_path_still_keeps_both_ends(self):
        """The control: a plain argument is an identifier, and its tail is the
        part that tells two rows apart."""
        from yvsai.ui import fog

        path = "/home/sam/projects/" + "deep/" * 20 + "chart-q3.png"
        line = fog.plain(fog.Row(mark="⧫", verb="Read", arg=path), 80)
        self.assertTrue(line.rstrip().endswith("chart-q3.png"), line)


# Every spawn carries the four parts the brief requires.
BRIEF = {
    "role": "a senior analyst who checks two sources",
    "done_when": "two sources agree",
    "report": "the price and both sources",
}
GOAL = "find today's gold price in US dollars per troy ounce"


class _Agents(unittest.TestCase):
    """A root with two children, drawn into a real transcript at 100 columns:
    the turn loop's three steps and nothing else."""

    COLS = 100

    def setUp(self):
        import importlib
        import os
        import tempfile

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.core import agents

        importlib.reload(agents)
        from yvsai.tools import agent as agent_tools

        importlib.reload(agent_tools)
        self.a, self.T = agents, agent_tools
        agents.launch = lambda spec, relaunch=False: agents.write_status(
            spec.id, state="working"
        )
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)
        self.kid = agents.create(
            goal="gold", name="gold-price", parent=self.root.id, depth=1
        )
        self.fx = agents.create(
            goal="fx", name="fx-rates", parent=self.root.id, depth=1
        )
        for k in (self.kid, self.fx):
            agents.write_status(k.id, state="working")
        self.addCleanup(
            setattr, agent_tools.AgentWait, "poll", agent_tools.AgentWait.poll
        )
        agent_tools.AgentWait.poll = 0.02

        from yvsai.tools.registry import registry
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        self.reg = registry
        _keep_registry(self)
        for tl in agent_tools.agent_tools(0):
            registry.add_tool(tl)
        self.R, self.t = render, theme.get("fool")
        self.tr = Transcript()
        saved = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: self.COLS)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.addCleanup(self._restore, saved)

    def _restore(self, saved):
        hook, tr, sink = saved
        self.R.set_width_hook(hook)
        self.R.set_transcript(tr)
        self.R.set_sink(sink)
        self.R.end_batch()

    def report(self, who, text="two sources agree at 3,652", **meta):
        self.a.send(who.id, self.root.id, text, meta=meta or None)

    def call(self, _tool, **args):
        """One call, drawn the way `_turn` draws it."""
        from yvsai.core import session as S

        head = S._header(_tool, args)
        self.R.tool_start(S._display(_tool), head, self.t)
        result, view = self.reg.dispatch_view(_tool, args)
        failed = result.lower().startswith("error")
        self.R.tool_block(
            S._display(_tool),
            head,
            S._shown(_tool, result),
            self.t,
            ok=not failed,
            header_printed=True,
            view=view if not failed else None,
        )
        return result

    def rows(self):
        plain = re.sub(r"\x1b\[[0-9;]*m", "", self.tr._compose())
        return [ln.rstrip() for ln in plain.splitlines() if ln.strip()]

    def row(self, verb):
        hits = [r for r in self.rows() if f" {verb} " in r[:16]]
        self.assertTrue(hits, f"no {verb} row in {self.rows()}")
        return hits[-1]

    def assertWords(self, row):
        for bad in ("[", "]", "{", "}", "=", "'gold", "True", "None"):
            self.assertNotIn(bad, row)
        self.assertNotIn(" done", row)


class TheSpawnRow(_Agents):
    def test_it_names_the_agent_its_kind_and_its_goal(self):
        self.call(
            "subagent_spawn",
            **BRIEF,
            name="silver",
            type="researcher",
            goal=GOAL,
        )
        row = self.row("Spawn")
        self.assertIn("silver · researcher · find today's", row)
        self.assertTrue(row.endswith("started"), row)
        self.assertWords(row)

    def test_a_name_left_out_is_the_one_it_will_get(self):
        self.call("subagent_spawn", **BRIEF, goal=GOAL)
        row = self.row("Spawn")
        self.assertIn("find-today-gold · general · find", row)

    def test_a_name_taken_says_the_one_it_got(self):
        """`derive_name` makes a taken name unique in `run()`, after the row
        was drawn; the result column says what it became."""
        self.call("subagent_spawn", **BRIEF, name="gold-price", goal=GOAL)
        self.assertTrue(
            self.row("Spawn").endswith("started as gold-price-2"),
            self.row("Spawn"),
        )

    def test_a_taken_name_is_the_widest_form_that_fits(self):
        """The result column is 24 cells at 100 and 15 at 60, and `started as
        gold-price-2` is 23."""
        for cols in (80, 60):
            with self.subTest(cols=cols):
                self.COLS = cols
                self.call(
                    "subagent_spawn", **BRIEF, name="fx-rates", goal=GOAL
                )
                row = self.row("Spawn")
                self.assertRegex(row, r" as fx-rates-\d$")
                self.assertNotIn("…", row[-16:])

    def test_a_long_taken_name_is_never_cut(self):
        """Past what the column holds the result says `started`, whole, and the
        fold names what it became."""
        self.a.create(
            goal="x",
            name="exchange-rates-europe",
            parent=self.root.id,
            depth=1,
        )
        self.call(
            "subagent_spawn",
            **BRIEF,
            name="exchange-rates-europe",
            goal=GOAL,
        )
        row = self.row("Spawn")
        self.assertTrue(row.endswith("started"), row)
        self.assertNotIn("…", row[-24:])
        blk = self.tr.blocks[max(self.tr.blocks)]
        body = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(blk.lines))
        self.assertIn(
            "named exchange-rates-europe-2 — exchange-rates-europe was taken",
            body,
        )

    def test_the_fold_holds_the_brief(self):
        self.call(
            "subagent_spawn",
            **BRIEF,
            name="silver",
            type="researcher",
            goal=GOAL,
        )
        blk = self.tr.blocks[max(self.tr.blocks)]
        body = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(blk.lines))
        self.assertIn("two sources agree", body)


class TheWaitRow(_Agents):
    def test_one_named_agent_reported(self):
        self.report(self.kid, status="partial")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        row = self.row("Wait")
        self.assertIn("gold-price", row)
        self.assertTrue(row.endswith("reported"), row)
        self.assertWords(row)

    def test_names_are_joined_and_counted(self):
        from yvsai.core import session as S

        self.assertEqual(
            S._header("subagent_wait", {"names": ["a", "b", "c", "d", "e"]}),
            "a, b, c +2",
        )

    def test_all_of_them(self):
        from yvsai.core import session as S

        self.assertEqual(S._header("subagent_wait", {}), "every subagent")

    def test_a_string_of_names_is_one_name(self):
        """The schema asks for an array and a model can send a string; the row
        is drawn before the schema is checked, and iterating the string spelled
        it out: `g, o, l +7`."""
        self.call("subagent_wait", names="gold-price", timeout=1)
        row = self.row("Wait")
        self.assertIn("Wait    gold-price", row)
        self.assertNotIn("g, o", row)

    def test_names_of_another_shape_are_words(self):
        from yvsai.core import session as S

        for odd in ([{"x": 1}], {"a": 1}, 3, [None, "gold-price"]):
            with self.subTest(names=odd):
                row = S._header("subagent_wait", {"names": odd})
                for bad in ("{", "'", "[", "None"):
                    self.assertNotIn(bad, row)

    def test_two_of_three_reported(self):
        third = self.a.create(
            goal="news", name="news", parent=self.root.id, depth=1
        )
        self.a.write_status(third.id, state="working")
        self.report(self.kid)
        self.report(self.fx)
        self.call("subagent_wait", first=True, timeout=5)
        self.assertTrue(
            self.row("Wait").endswith("2 of 3 reported"), self.row("Wait")
        )

    def test_a_timeout_says_who_is_still_running(self):
        self.report(self.kid)
        self.call("subagent_wait", timeout=1)
        self.assertTrue(
            self.row("Wait").endswith("timed out · 1 running"),
            self.row("Wait"),
        )

    def test_an_agent_that_ended_without_a_report_says_so(self):
        self.a.write_status(self.kid.id, state="finished")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.assertTrue(
            self.row("Wait").endswith("ended without a report"),
            self.row("Wait"),
        )

    def test_a_result_it_cannot_read_says_nothing_rather_than_zero(self):
        """The phone's summary asks `view()` of whatever result it holds; a
        wait whose sentences are not there is not `0 reported`."""
        view = self.T.AgentWait().view({}, "something this tool never said")
        self.assertIsNone(view)

    def test_two_reports_from_one_agent_are_one_agent(self):
        self.report(self.kid, "first")
        self.report(self.kid, "second")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.assertTrue(self.row("Wait").endswith("reported"))


class TheReportRow(_Agents):
    """`┆ ◈ Report gold-price · partial · two sources di… 24 lines ⋯`, under
    the Wait that took it."""

    TEXT = "Two sources disagree by eleven dollars.\n" + "\n".join(
        f"line {i}" for i in range(23)
    )

    def test_a_wait_draws_one_per_report(self):
        self.report(self.kid, self.TEXT, status="partial", calls=7)
        self.report(self.fx, "rates are in", status="done")
        self.call("subagent_wait", timeout=5)
        reps = [r for r in self.rows() if " Report " in r[:16]]
        self.assertEqual(len(reps), 2, self.rows())
        gold = next(r for r in reps if "gold-price" in r)
        self.assertIn("◈ Report", gold)
        self.assertIn("gold-price · partial · Two sources", gold)
        self.assertTrue(gold.endswith("24 lines ⋯"), gold)
        self.assertNotIn(" lines ⋯", self.row("Wait"))

    def test_no_bare_lines_row_is_left(self):
        self.report(self.kid, self.TEXT, status="done")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        for r in self.rows():
            self.assertFalse(
                re.match(r"^\s*┆ \d+ lines ⋯$", r), f"bare row: {r!r}"
            )

    def test_the_status_is_the_runtimes_not_the_texts(self):
        """A report that SAYS `status="done"` in its words is still the failure
        the runtime recorded."""
        self.report(self.kid, 'all good, status="done"', status="failed")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        rep = next(r for r in self.rows() if " Report " in r[:16])
        self.assertIn("gold-price · failed", rep)
        self.assertIn("✗ Report", rep)

    def test_the_fold_holds_the_report_and_what_was_observed(self):
        self.report(
            self.kid,
            self.TEXT,
            status="partial",
            calls=7,
            elapsed="3m12s",
            files=2,
        )
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        blk = self.tr.blocks[max(self.tr.blocks)]
        body = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(blk.lines))
        self.assertIn("7 calls · 3m12s · 2 files", body)
        self.assertIn("line 22", body)
        self.assertNotIn("agent_message", body)
        self.assertNotIn("not from the user", body)

    def test_ctrl_o_opens_it(self):
        self.report(self.kid, self.TEXT, status="done")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        before = "\n".join(self.rows())
        self.assertTrue(self.tr.toggle_folds(("call", "output", "result")))
        self.assertIn("line 22", "\n".join(self.rows()))
        self.assertNotIn("line 22", before)

    def test_a_click_on_its_row_opens_it(self):
        """The row a click lands on, by the hit-test `_on_mouse` asks."""
        self.report(self.kid, self.TEXT, status="done")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.call("subagent_status")
        plain = re.sub(r"\x1b\[[0-9;]*m", "", self.tr._compose())
        at = next(
            i
            for i, ln in enumerate(plain.split("\n"))
            if " Report " in ln[:16]
        )
        blk = self.tr.block_at_line(at)
        self.assertIsNotNone(blk)
        self.tr.toggle(blk)
        self.assertIn("line 22", "\n".join(self.rows()))

    def test_an_escape_in_a_report_never_reaches_the_terminal(self):
        self.report(
            self.kid, "\x1b]0;owned\x07look \x1b[31mred", status="done"
        )
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.tr.toggle_folds(("call", "output", "result"))
        raw = self.tr._compose()
        self.assertNotIn("\x1b]0;", raw)
        self.assertNotIn("\x1b[31m", raw)

    def test_it_redraws_when_the_window_moves(self):
        self.report(self.kid, "word " * 60, status="done")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.tr.toggle_folds(("call", "output", "result"))
        self.R.set_width_hook(lambda: 60)
        self.tr.rebake(
            60,
            lambda row, cols: self.R.rebake_row(row, self.t, cols),
            lambda src, cols, kind: self.R.rebake_body(
                src, self.t, cols, kind
            ),
        )
        from yvsai.ui.render import visible_len

        for r in self.rows():
            self.assertLessEqual(visible_len(r), 60, r)

    def test_a_drained_report_draws_the_same_row(self):
        """The other door: a report taken at the top of a turn."""
        from yvsai.app import Repl

        r = object.__new__(Repl)
        r.theme = self.t
        r._report_row(
            {
                "from": self.kid.id,
                "text": self.TEXT,
                "meta": {"status": "partial", "calls": 7},
            }
        )
        rep = self.row("Report")
        self.assertIn("gold-price · partial · Two sources", rep)
        self.assertTrue(rep.endswith("24 lines ⋯"), rep)

    def test_the_childs_partial_note_is_not_the_lead(self):
        """`child._report` opens a partial result with its own bracketed note,
        which says what the status column already says; the lead is the first
        words after it."""
        note = (
            "[not fully done — the goal was not met after the review "
            "pushbacks ran out. Treat this as a partial result.]"
        )
        self.report(self.kid, f"{note}\n\nSpot is 3,652.", status="partial")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        rep = self.row("Report")
        self.assertIn("gold-price · partial · Spot is 3,652.", rep)
        self.assertNotIn("[", rep)

    def test_a_blocked_question_is_the_lead_unbracketed(self):
        note = (
            "[blocked — I need an answer from you to continue: which "
            "currency?. I am holding my context; reply and I will pick up "
            "where I left off.]"
        )
        self.report(self.kid, note, status="blocked")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        rep = self.row("Report")
        self.assertIn("gold-price · blocked · blocked — I need an answer", rep)
        self.assertNotIn("[", rep)

    def test_a_bracket_the_agent_wrote_is_its_words(self):
        """The control: only the child's own shapes are read as notes."""
        self.report(self.kid, "[TODO] fix the parser", status="done")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.assertIn("· done · [TODO] fix the parser", self.row("Report"))

    def test_it_is_not_a_call_of_the_turn(self):
        from yvsai.core.client import Stats

        self.R.user_line("go", self.t, False)
        self.report(self.kid, "x", status="done")
        self.call("subagent_wait", names=["gold-price"], timeout=5)
        self.R.turn_footer(self.t, Stats(elapsed_s=1.0, completion_tokens=9))
        foot = [r for r in self.rows() if " Turn " in r[:16]]
        self.assertIn("1 call ", foot[-1] + " ")


class AKeptBodyHasARow(_Agents):
    def draw(self, result, **view):
        from yvsai.tools.registry import mcp_view

        v = dict(mcp_view(result), **view)
        self.R.tool_start("Browser", "Submit button · e12", self.t)
        self.R.tool_block(
            "Browser",
            "Submit button · e12",
            result,
            self.t,
            ok=True,
            header_printed=True,
            view=v,
        )

    def test_an_mcp_reply_is_its_own_row(self):
        text = "Clicked the Submit button.\n" + "\n".join(
            f"line {i}" for i in range(11)
        )
        self.draw(text)
        kept = self.row("Reply")
        self.assertIn("◈ Reply   Clicked the Submit button.", kept)
        self.assertTrue(kept.endswith("12 lines ⋯"), kept)
        for r in self.rows():
            self.assertFalse(re.match(r"^\s*┆ \d+ lines ⋯$", r), r)

    def test_a_reply_that_is_data_names_no_data(self):
        """A server's JSON is not words: the row says what it is and how much,
        never its first brackets."""
        self.draw('{"results": [{"title": "a"}, {"title": "b"}]}')
        kept = self.row("Reply")
        self.assertNotIn("{", kept)
        self.assertNotIn('"', kept)

    def test_the_view_names_the_verb_and_the_subject(self):
        self.draw("Three concerns.\n- one", kept_verb="Advice")
        self.assertIn("◈ Advice", self.row("Advice"))
        self.draw("whatever", kept_verb="Page", kept_arg="the page head")
        self.assertIn("◈ Page    the page head", self.row("Page"))

    def test_it_opens_and_holds_no_escape(self):
        self.draw("\x1b]0;owned\x07look\n\x1b[31mred\nline 3")
        self.assertTrue(self.tr.toggle_folds(("call", "output", "result")))
        raw = self.tr._compose()
        self.assertIn("line 3", raw)
        self.assertNotIn("\x1b]0;", raw)
        self.assertNotIn("\x1b[31m", raw)


class TheOtherAgentRows(_Agents):
    def test_message(self):
        self.call(
            "subagent_message", to="gold-price", text="use the spot price"
        )
        row = self.row("Message")
        self.assertIn("gold-price · use the spot price", row)
        self.assertTrue(row.endswith("delivered"), row)
        self.assertWords(row)

    def test_status_of_one_says_its_state(self):
        self.call("subagent_status", agent_id="gold-price", steps=0)
        row = self.row("Status")
        self.assertIn("gold-price", row)
        self.assertTrue(row.endswith("working"), row)
        self.assertWords(row)

    def test_status_of_all(self):
        self.call("subagent_status")
        row = self.row("Status")
        self.assertIn("every subagent", row)
        self.assertTrue(row.endswith("2 subagents"), row)

    def test_kill(self):
        self.call("subagent_kill", agent_id="gold-price")
        row = self.row("Kill")
        self.assertIn("gold-price", row)
        self.assertIn("stopped", row)
        self.assertWords(row)

    def test_finish(self):
        self.a.write_status(self.kid.id, state="waiting")
        self.call("subagent_finish", agent_id="gold-price")
        row = self.row("Finish")
        self.assertIn("gold-price", row)
        self.assertTrue(row.endswith("finished"), row)

    def test_finish_of_one_already_ended(self):
        self.a.write_status(self.kid.id, state="finished")
        self.call("subagent_finish", agent_id="gold-price")
        self.assertTrue(
            self.row("Finish").endswith("already finished"), self.row("Finish")
        )

    def test_who_counts_agents_not_lines(self):
        """The last line of its result is the machine's load, which the count
        took for a third agent."""
        self.call("subagent_who")
        self.assertTrue(self.row("Who").endswith("2 agents"), self.row("Who"))

    def test_a_parked_tool_called_by_name_keeps_its_verb(self):
        """Called before `tool_search` loaded it, the call is refused and its
        row drew the wire name cut at the verb's width, `Subagen`."""
        self.reg.parked["subagent_who"] = self.reg.tools.pop("subagent_who")
        self.call("subagent_who")
        rows = [r for r in self.rows() if "✗" in r[:8]]
        self.assertTrue(rows, self.rows())
        self.assertIn("✗ Who ", rows[-1])

    def test_inbox_with_nothing_in_it(self):
        self.call("subagent_inbox")
        self.assertTrue(
            self.row("Inbox").endswith("no messages"), self.row("Inbox")
        )


class _ToolStub(BaseHTTPRequestHandler):
    """`tool_search` with the names in `ask`, then a plain answer."""

    ask: list = []
    n = 0

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _ToolStub.n += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if _ToolStub.n == 1:
            call = {
                "index": 0,
                "id": "c1",
                "function": {
                    "name": "tool_search",
                    "arguments": json.dumps({"names": _ToolStub.ask}),
                },
            }
            delta = {"tool_calls": [call]}
            done = {"delta": {}, "finish_reason": "tool_calls", "index": 0}
            self.wfile.write(
                _sse(
                    [
                        {"choices": [{"delta": delta, "index": 0}]},
                        {"choices": [done]},
                    ]
                )
            )
            return
        stop = {"delta": {}, "finish_reason": "stop", "index": 0}
        self.wfile.write(
            _sse(
                [
                    {"choices": [{"delta": {"content": "ok"}, "index": 0}]},
                    {"choices": [stop]},
                ]
            )
        )

    def log_message(self, *a):
        """Silence."""


class TheToolsRow(unittest.TestCase):
    """Through a real turn, because a miss is an error and the loop drops a
    failed call's view unless the view says it read the failure."""

    def setUp(self):
        from yvsai.mcp.manager import Manager
        from yvsai.tools import registry as R

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_kit_deferral import _populate

        self.reg = R.registry
        _keep_registry(self)
        self.reg.tools.clear()
        self.reg.parked.clear()
        _populate(self.reg)
        Manager().attach(self.reg)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _ToolStub)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def _restore(self, saved):
        from yvsai.ui import render

        hook, tr, sink = saved
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def row(self, *names, raw=None):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        from yvsai.ui.screen import Transcript

        _ToolStub.ask = list(names) if raw is None else raw
        _ToolStub.n = 0
        tr = Transcript()
        saved = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 100)
        render.set_transcript(tr)
        render.set_sink(tr)
        render.end_batch()
        self.addCleanup(self._restore, saved)
        s = Session()
        s.client = ChatClient(
            f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        )
        s.srv.state.running = True
        s._send("go")
        plain = re.sub(r"\033\[[0-9;]*m", "", tr._compose())
        rows = [r.rstrip() for r in plain.splitlines() if " Tools " in r]
        self.assertTrue(rows, plain)
        return rows[-1]

    def test_one_loaded(self):
        row = self.row("scratch_write")
        self.assertIn("Tools   scratch_write", row)
        self.assertTrue(row.endswith("loaded"), row)

    def test_three_loaded(self):
        row = self.row("scratch_write", "scratch_read", "cron_list")
        self.assertIn("scratch_write, scratch_read, cron_list", row)
        self.assertTrue(row.endswith("loaded 3"), row)

    def test_already_loaded(self):
        self.row("scratch_write")
        self.assertTrue(self.row("scratch_write").endswith("already loaded"))

    def test_not_found_is_said_and_marked(self):
        row = self.row("no_such_tool")
        self.assertIn("✗ Tools", row)
        self.assertTrue(row.endswith("not found"), row)

    def test_names_past_three_are_counted(self):
        from yvsai.core import session as S

        self.assertEqual(
            S._header("tool_search", {"names": list("abcde")}), "a, b, c +2"
        )

    def test_a_string_of_names_is_one_name(self):
        """`{"names": "screen_open"}` drew `s, c, r +8`: the schema asks for an
        array, a model can send a string, and the row is drawn before the
        schema is checked."""
        row = self.row(raw="scratch_write")
        self.assertIn("Tools   scratch_write", row)
        self.assertNotIn("s, c", row)

    def test_names_of_another_shape_are_words(self):
        """No row of its own, and not `header()` either, which is the key and
        draws a list of objects as Python wrote it: the readable fallback."""
        from yvsai.core import session as S

        for odd in ([{"x": 1}], {"a": 1}, 3, [None, "cron_list"]):
            with self.subTest(names=odd):
                row = S._header("tool_search", {"names": odd})
                for bad in ("{", "'", "[", "None"):
                    self.assertNotIn(bad, row)

    def test_the_key_is_unchanged(self):
        """`header()` stays the approval key under `approve_reads`."""
        from yvsai.core import session as S

        self.assertEqual(
            S._target("tool_search", {"names": list("abcde")}), "a, b, c, d, e"
        )


def _agent_feed():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from pty_screen import FeedHandler

    class Feed(FeedHandler):
        def rounds(self):
            # Nothing a child is sent says "do the task", so the
            # child's own requests are answered "pong" and it
            # reports that.
            return [
                (
                    "A researcher for the price, so this turn stays free.",
                    "subagent_spawn",
                    dict(
                        BRIEF, name="gold-price", type="researcher", goal=GOAL
                    ),
                ),
                (
                    "Wait for it rather than poll.",
                    "subagent_wait",
                    {"names": ["gold-price"], "timeout": 60},
                ),
                (
                    "The finish tool is parked; load it.",
                    "tool_search",
                    {"names": ["subagent_finish"]},
                ),
                (
                    "Its report is in; let it go.",
                    "subagent_finish",
                    {"agent_id": "gold-price"},
                ),
            ]

        def final(self):
            return "Every agent row is on the screen now."

    return Feed


class TheRowsOnAScreen(unittest.TestCase):
    """The five rows read off the pyte grid of the real binary, a real child
    spawned and reporting, at 80 and at 120 columns."""

    def frame(self, cols):
        Feed = _agent_feed()
        from pty_screen import HAVE_PYTE, Driver

        if not HAVE_PYTE:
            self.skipTest("pyte is a pinned dev dependency")
        with Driver(cols=cols, rows=44, handler=Feed) as d:
            frames = d.run(
                [("turn", b"do the task\r", 90.0, "agent row is on the")]
            )
        return frames["turn"]

    def check(self, cols):
        from yvsai.ui.render import visible_len

        # The screen draws a rail down its right edge; a row is what
        # sits left of it.
        rows = [re.sub(r"\s+┆$", "", r) for r in self.frame(cols)]
        shown = "\n".join(rows)

        def row(verb):
            hits = [r for r in rows if f" {verb} " in r[:16]]
            self.assertTrue(hits, f"no {verb} row at {cols}:\n{shown}")
            return hits[-1]

        for r in rows:
            self.assertLessEqual(visible_len(r), cols, r)
        spawn = row("Spawn")
        self.assertIn("gold-price · researcher", spawn)
        self.assertTrue(spawn.endswith("started"), spawn)
        wait = row("Wait")
        self.assertIn("gold-price", wait)
        self.assertTrue(wait.endswith("reported"), wait)
        report = row("Report")
        # The stub answers "pong", so the child's review runs out and
        # it reports a partial result; the status is the runtime's.
        self.assertRegex(report, r"◈ Report  gold-price · (done|partial) · ")
        self.assertRegex(report, r"\d+ lines? ⋯$")
        tools = row("Tools")
        self.assertIn("subagent_finish", tools)
        self.assertTrue(tools.endswith("loaded"), tools)
        finish = row("Finish")
        self.assertIn("gold-price", finish)
        # The child may still be saving itself when the finish lands:
        # either is the runtime's word for what happened.
        self.assertRegex(finish, r"(finished|after its turn)$")
        for r in (spawn, wait, report, tools, finish):
            self.assertWords(r)
        self.assertFalse(
            [r for r in rows if re.match(r"^\s*┆ \d+ lines ⋯$", r)], shown
        )

    def assertWords(self, row):
        for bad in ("[", "]", "{", "}", "=", "True", "None", " done "):
            self.assertNotIn(bad, row.replace("· done ·", ""))

    def test_at_80_columns(self):
        self.check(80)

    def test_at_120_columns(self):
        self.check(120)


if __name__ == "__main__":
    unittest.main()

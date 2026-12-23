"""Workflow runs beside the conversation: the side column's Workflows section,
each run's agents under it and nowhere else, and the count under the composer.
"""

from __future__ import annotations

import time
import unittest
from unittest import mock

from tests.test_sidebar import _Grid, _snap
from yvsai.ui import render, sidebar


def flows(now=None):
    now = now or time.time()
    return [
        sidebar.Flow(
            "review-changes",
            "running",
            phase="Verify",
            phases=["Scope", "Review", "Verify", "Report"],
            seen=["Scope", "Review", "Verify"],
            done=4,
            running=2,
            started=now - 90,
            agents=[
                sidebar.FlowAgent(
                    "review: security", "finished", "", "Review"
                ),
                sidebar.FlowAgent("verify F2", "working", "", "Verify"),
                sidebar.FlowAgent("verify F3", "starting", "", "Verify"),
            ],
        ),
        sidebar.Flow(
            "map", "done", done=7, started=now - 400, ended=now - 100
        ),
        sidebar.Flow("fix-tests", "failed", started=now - 50, ended=now - 10),
    ]


class TheSection(_Grid):
    rows = 50

    def setUp(self):
        super().setUp()
        self.side = sidebar.Sidebar()
        self.side.attach(self.sc)
        self.w = self.side.width(self.cols)

    def shown(self, snap) -> list[str]:
        self.side.show(snap)
        return self.column(self.grid(), self.w)

    def test_every_run_with_its_time_or_how_it_ended(self):
        col = self.shown(_snap(flows=flows()))
        flat = "\n".join(col)
        self.assertIn("Workflows  1 running", flat)
        row = next(r for r in col if "review-changes" in r)
        self.assertIn("review-changes  1m30s", row)
        self.assertIn("⧫ map  done · 5m", flat)
        self.assertIn("✗ fix-tests  failed · 40s", flat)

    def test_a_runs_track_and_its_phases_agents_hang_under_it(self):
        col = self.shown(_snap(flows=flows()))
        at = next(i for i, r in enumerate(col) if "review-changes" in r)
        self.assertIn("Verify ◍ › Report ○", col[at + 1])
        self.assertIn("◍ F2  ○ F3", col[at + 2])
        self.assertNotIn("security", "\n".join(col))

    def test_it_sits_after_the_agents_and_before_the_window(self):
        flat = "\n".join(self.shown(_snap(flows=flows())))
        self.assertLess(flat.index("Agents"), flat.index("Workflows"))
        self.assertLess(flat.index("Workflows"), flat.index("Window"))

    def test_no_run_draws_no_section(self):
        flat = "\n".join(self.shown(_snap(flows=[])))
        self.assertNotIn("Workflows", flat)

    def test_every_row_crops_in_cells(self):
        long = sidebar.Flow(
            "w" * 80,
            "running",
            phase="P" * 80,
            phases=["Q" * 50, "P" * 80, "R" * 30],
            seen=["Q" * 50, "P" * 80],
            agents=[
                sidebar.FlowAgent("界" * 40, "working", "", "P" * 80),
                sidebar.FlowAgent("x" * 90, "starting", "", "P" * 80),
            ],
        )
        side = sidebar.Sidebar()
        side.screen = self.sc
        side.show(_snap(flows=[long]))
        for line in side.lines(30, 60):
            text = "".join(t for _s, t in line)
            self.assertEqual(render.visible_len(text), 30, text)


class TheStrip(_Grid):
    cols = 96

    def test_the_strip_counts_running_runs(self):
        side = sidebar.Sidebar()
        side.attach(self.sc)
        side.show(_snap(flows=flows()))
        flat = "\n".join(self.column(self.grid(), sidebar.STRIP_W))
        self.assertIn("⇶ 1", flat)

    def test_nothing_running_is_no_mark(self):
        side = sidebar.Sidebar()
        side.attach(self.sc)
        side.show(_snap(flows=flows()[1:]))
        flat = "\n".join(self.column(self.grid(), sidebar.STRIP_W))
        self.assertNotIn("⇶", flat)


class TheSnapshot(unittest.TestCase):
    """`collect` reads the registry on an event; the frame never does."""

    def setUp(self):
        from yvsai.core import workflow_runs

        self.wr = workflow_runs
        workflow_runs.forget_all()
        self.addCleanup(workflow_runs.forget_all)

    def run_of(self, rid, name, state="running", agents=(), phases=()):
        r = self.wr.Run(
            rid,
            name,
            "shipped",
            state=state,
            phase="Search",
            phases=list(phases),
            seen=["Search"],
        )
        r.agents = list(agents)
        with self.wr._lock:
            self.wr._runs[rid] = r
        return r

    def states(self, **states):
        from yvsai.core import agents

        read = []

        def status(i):
            read.append(i)
            return {"state": states[i]}

        patch = mock.patch.object(agents, "read_status", side_effect=status)
        return patch, read

    def test_a_runs_current_phase_agents_are_read_with_their_states(self):
        self.run_of(
            "w00000001",
            "deep-research",
            phases=["Plan", "Search", "Write"],
            agents=[
                ("a1", "plan", "Plan"),
                ("a2", "search 1", "Search"),
                ("a4", "search 2", "Search"),
            ],
        )
        self.run_of(
            "w00000002", "map", state="done", agents=[("a3", "scan", "")]
        )
        patch, read = self.states(
            a1="finished", a2="working", a3="finished", a4="finished"
        )
        with patch, mock.patch.object(self.wr, "_step") as step:
            got = sidebar._flows()
        self.assertEqual([f.name for f in got], ["deep-research", "map"])
        self.assertEqual(got[0].phases, ["Plan", "Search", "Write"])
        self.assertEqual(got[0].seen, ["Search"])
        self.assertEqual(
            [(a.label, a.state, a.phase) for a in got[0].agents],
            [
                ("search 1", "working", "Search"),
                ("search 2", "finished", "Search"),
            ],
        )
        self.assertEqual(got[1].agents, [])
        # Another phase's agent and an ended run's are never read, and
        # no trace is read for a step the cells do not draw.
        self.assertEqual(sorted(read), ["a2", "a4"])
        step.assert_not_called()

    def test_a_run_with_no_track_reads_every_agent(self):
        self.run_of(
            "w00000001",
            "scout",
            agents=[("a1", "cpu", ""), ("a2", "disk", "Search")],
        )
        patch, _read = self.states(a1="working", a2="working")
        with patch:
            got = sidebar._flows()
        self.assertEqual([a.label for a in got[0].agents], ["cpu", "disk"])

    def test_past_the_read_limit_the_rest_are_counted(self):
        n = sidebar.FLOW_AGENTS_READ + 5
        self.run_of(
            "w00000001",
            "scout",
            agents=[(f"a{i}", f"part {i}", "") for i in range(n)],
        )
        patch, read = self.states(**{f"a{i}": "working" for i in range(n)})
        with patch:
            got = sidebar._flows()
        self.assertEqual(got[0].more, 5)
        self.assertEqual(len(read), sidebar.FLOW_AGENTS_READ)
        # The newest spawned are the ones read: the ones still at work.
        self.assertEqual(got[0].agents[-1].label, f"part {n - 1}")

    def test_a_runs_agents_are_left_out_of_the_agents_tree(self):
        from yvsai.core import agents, roster

        def spec(i, parent):
            return agents.Spec(
                id=i, name=i, parent=parent, goal="g", created=time.time()
            )

        self.run_of("w00000001", "map", agents=[("flow-1", "scan", "")])
        root = spec("root", None)
        family = [
            spec("mine", "root"),
            spec("flow-1", "root"),
            spec("under", "flow-1"),
        ]
        with (
            mock.patch.object(agents, "me", return_value=root),
            mock.patch.object(agents, "descendants", return_value=family),
            mock.patch.object(
                agents, "read_status", return_value={"state": "working"}
            ),
            mock.patch.object(roster, "mine", return_value=None),
        ):
            _me, kids = sidebar._agents()
        self.assertEqual([k.name for k in kids], ["mine"])

    def test_a_spawn_is_tracked_with_its_label(self):
        run = self.run_of("w00000003", "x")

        class Host:
            def _spawn(self, me, prompt, opts, report):
                return "agent-7"

        host = Host()
        seen = []
        prev = self.wr.on_change
        self.addCleanup(setattr, self.wr, "on_change", prev)
        self.wr.on_change = lambda: seen.append(1)
        self.wr._track(run, host)
        self.assertEqual(
            host._spawn(None, "first line\nmore", {}, ""), "agent-7"
        )
        run.event("phase", "Check")
        host._spawn(None, "p", {"label": "scan"}, "")
        self.assertEqual(
            run.agents,
            [
                ("agent-7", "first line", "Search"),
                ("agent-7", "scan", "Check"),
            ],
        )
        self.assertEqual(self.wr.agent_ids(), {"agent-7"})
        got = self.wr.runs()[0]
        self.assertEqual(
            got["agents"][1],
            {"id": "agent-7", "label": "scan", "phase": "Check"},
        )
        self.assertEqual(got["seen"], ["Search", "Check"])
        self.assertTrue(seen)

    def test_a_phase_reached_twice_is_seen_once(self):
        run = self.run_of("w00000004", "x")
        for p in ("Check", "Fix", "Check", ""):
            run.event("phase", p)
        self.assertEqual(run.seen, ["Search", "Check", "Fix"])
        self.assertEqual(run.phase, "")

    def test_a_run_keeps_the_phases_its_script_declares(self):
        from yvsai.core import workflow_sources

        src = workflow_sources.Source(
            "x",
            "inline",
            "export const meta = {};",
            meta={"phases": ["Scan", {"title": "Verify"}, "Report"]},
        )
        self.assertEqual(self.wr._declared(src), ["Scan", "Verify", "Report"])
        self.assertEqual(self.wr._declared(object()), [])


class TheCount(unittest.TestCase):
    def fields(self, n):
        from yvsai.core.harness import status_fields

        out = status_fields(
            model="",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
            workflows=n,
        )
        return "".join(t for _c, t in out)

    def test_it_counts_live_runs_and_says_nothing_for_none(self):
        self.assertNotIn("workflow", self.fields(0))
        self.assertIn("⇶ 1 workflow", self.fields(1))
        self.assertNotIn("workflows", self.fields(1))
        self.assertIn("⇶ 2 workflows", self.fields(2))

    def test_it_drops_before_the_context_when_the_line_is_short(self):
        from yvsai.core.harness import status_fields

        out = status_fields(
            model="",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
            workflows=3,
            budget=12,
        )
        text = "".join(t for _c, t in out)
        self.assertNotIn("workflow", text)
        self.assertIn("32k", text)

    def test_the_toolbar_reads_the_registry(self):
        from yvsai.core import workflow_runs
        from yvsai.ui import status

        app = mock.MagicMock()
        app.remote = None
        app.effective_ctx.return_value = 32000
        app.settings = {"ctx": 32000}
        app.ctx_pct.return_value = 5
        app.todo.open_count.return_value = 0
        app._background_label = ""
        app._dream_elsewhere = ""
        app._peers_here = False
        app.screen.width.return_value = 200
        # The count is the line's while the side column is hidden;
        # shown, the column carries it.
        app.screen.side.state.return_value = "hidden"
        with (
            mock.patch.object(workflow_runs, "running", return_value=2),
            mock.patch.object(status.parent, "agents_running", return_value=0),
        ):
            text = "".join(t for _c, t in status.toolbar(app))
        self.assertIn("2 workflows", text)


class TheRedraw(unittest.TestCase):
    """A run that moves redraws the column, coalesced: a burst of agent events
    is one collect, and the last one is never lost."""

    def test_a_burst_is_one_refresh_after_it(self):
        from yvsai.core import background, workflow_runs

        done = []

        class App:
            def _schedule(self, fn):
                fn()

            def _side_refresh(self, throttle=False):
                done.append(throttle)

        prev = (
            workflow_runs.on_change,
            workflow_runs.on_finished,
            workflow_runs.BACKGROUND,
        )

        def restore():
            (
                workflow_runs.on_change,
                workflow_runs.on_finished,
                workflow_runs.BACKGROUND,
            ) = prev

        self.addCleanup(restore)
        with mock.patch.object(background, "SIDE_SETTLE", 0.05):
            background.watch_workflows(App())
            for _ in range(20):
                workflow_runs.changed()
            time.sleep(0.3)
        self.assertEqual(done, [False])


class TheGlyph(unittest.TestCase):
    def test_the_mark_has_an_ascii_form_and_one_cell(self):
        from rich.cells import cell_len

        from yvsai.ui import caps

        self.assertEqual(cell_len("⇶"), 1)
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        self.assertEqual(caps.asciify("⇶"), ">")


if __name__ == "__main__":
    unittest.main()

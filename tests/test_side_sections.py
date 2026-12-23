from __future__ import annotations

import time
import unittest.mock
import unittest

from yvsai.core import tree_trace
from yvsai.core.session_files import FileChange
from yvsai.ui import render, sidebar, theme


class _Sc:
    def __init__(self):
        self.theme = theme.get("fool", "night")

    def width(self):
        return 140

    def body_width(self):
        return 100

    def invalidate(self):
        pass


def _everything(**kw) -> sidebar.Snapshot:
    now = time.time()
    snap = dict(
        goal=sidebar.Goal("ship it", checks=2, passed=1),
        todos=[sidebar.Todo("doing", "draw")],
        me="alpha-polaris",
        agents=[
            sidebar.Agent(
                "scout",
                "working",
                now - 60,
                1,
                id="a1",
                doing="Reading the sidebar to find its sections",
                calls=18,
                tokens=41_000,
            ),
        ],
        flows_available=["review-changes", "map", "fix-tests"],
        files=(
            [
                FileChange("/w/src/ui/sidebar.py", "you", now, 200, 12, ""),
                FileChange(
                    "/w/src/new.py", "agent scout", now - 5, 14, 0, "new"
                ),
                FileChange(
                    "/w/old.txt", "you", now - 9, None, None, "deleted"
                ),
            ],
            3,
            214,
            12,
        ),
        window=sidebar.WindowFacts(
            used=77_000,
            window=1_000_000,
            compact_at=80,
            cache_pct=92,
            talk=54_000,
            tools=14_000,
            prompt=9_000,
            last_delta=6_000,
        ),
        fog=(8, 77_000, 1_000_000),
        kit=sidebar.Kit(
            servers=[
                sidebar.Server("context7", True, tools=2),
                sidebar.Server("notes", False, "sign in"),
            ],
            skills_total=24,
            skills_used=["test-driven-development", "brainstorming"],
            plugins=[
                sidebar.KitPlugin("caveman", hooks=2, monitors=1),
                sidebar.KitPlugin("rea", problem="npm install failed"),
            ],
        ),
        unasked=sidebar.Unasked(
            rows=[],
            total=12,
            acts=9,
            reads=3,
            by_route=[("yolo", 10), ("session", 2)],
        ),
        memory=(["sidebar-notes", "tdd-rule"], ["side-column"]),
        git=(3, 2, 0),
        jobs=[sidebar.Job("make test", now - 42)],
        here=[sidebar.Peer("bravo-vega", True, "/w/src/ui/theme.py")],
        nxt=[sidebar.Upcoming("nightly", now + 7200 + 30)],
        last_turn=sidebar.LastTurn(calls=18, seconds=161, tokens=93_000),
        busy=False,
    )
    snap.update(kw)
    return sidebar.Snapshot(**snap)


class _Col(unittest.TestCase):
    width = 40
    height = 120

    def setUp(self):
        self.side = sidebar.Sidebar()
        self.side.screen = _Sc()

    def rows(self, snap, height=None):
        self.side.show(snap)
        lines = self.side.lines(self.width, height or self.height)
        return ["".join(t for _s, t in ln) for ln in lines]

    def text(self, snap, height=None):
        return "\n".join(self.rows(snap, height))


class TheOrder(_Col):
    def test_every_section_in_revs_order(self):
        col = self.text(_everything())
        heads = [
            "Goal",
            "Todo",
            "Agents",
            "Workflows",
            "Files",
            "Window",
            "Kit",
            "Unasked",
            "Memory",
            "Git",
            "Jobs",
            "Here",
            "Next",
        ]
        at = [col.index(h) for h in heads]
        self.assertEqual(at, sorted(at), col)

    def test_the_old_names_are_gone(self):
        col = self.text(_everything())
        self.assertNotIn("Fog", col)
        self.assertNotIn("Servers", col)

    def test_nothing_new_known_draws_none_of_the_new_sections(self):
        col = self.text(sidebar.Snapshot())
        for h in (
            "Files",
            "Window",
            "Kit",
            "Unasked",
            "Memory",
            "Git",
            "Here",
            "Next",
            "last turn",
        ):
            self.assertNotIn(h, col)

    def test_every_row_is_the_width(self):
        self.side.show(_everything())
        for ln in self.side.lines(self.width, self.height):
            self.assertEqual(
                sum(render.visible_len(t) for _s, t in ln), self.width
            )


class TheAgents(_Col):
    def test_a_working_agent_says_what_it_is_doing_and_has_spent(self):
        col = self.text(_everything())
        self.assertIn("18 calls · 41k", col)
        self.assertIn("Reading the sidebar", col)

    def test_an_agent_with_nothing_read_yet_says_nothing_more(self):
        a = sidebar.Agent("scout", "working", time.time(), 1)
        col = self.text(_everything(agents=[a]))
        self.assertNotIn("calls", col.split("Workflows")[0])


class TheWorkflows(_Col):
    def test_idle_says_what_is_available(self):
        col = self.text(_everything())
        self.assertIn("3 available", col)
        self.assertIn("review-changes", col)

    def test_none_available_and_none_running_draws_nothing(self):
        col = self.text(_everything(flows_available=[]))
        self.assertNotIn("Workflows", col)


class TheFiles(_Col):
    def test_head_counts_and_each_file_its_lines(self):
        col = self.text(_everything())
        self.assertIn("Files  3 · +214 −12", col)
        self.assertIn("sidebar.py", col)
        self.assertIn("+200 −12", col)
        self.assertIn("new", col)
        self.assertIn("deleted", col)

    def test_more_than_drawn_is_counted(self):
        rows = [
            FileChange(f"/w/f{i}.py", "you", 0, 1, 0, "") for i in range(8)
        ]
        col = self.text(_everything(files=(rows, 11, 8, 0)))
        self.assertIn("+3 more", col)


class TheWindow(_Col):
    def test_head_is_tokens_and_cache_never_the_percent(self):
        col = self.text(_everything())
        self.assertIn("Window  77k of 1M · cache 92%", col)
        self.assertNotIn("8%", col.split("Kit")[0].split("Window")[1])

    def test_the_bar_marks_where_it_compacts(self):
        col = self.text(_everything())
        bar = next(r for r in col.splitlines() if "┊" in r)
        self.assertIn("█", bar)

    def test_what_fills_it_and_when_it_compacts(self):
        col = self.text(_everything())
        self.assertIn("talk 54k · tools 14k · prompt 9k", col)
        self.assertIn("compacts at 800k · last turn +6k", col)

    def test_before_the_worker_has_run_the_fog_stands_in(self):
        col = self.text(_everything(window=None, fog=(48, 31_000, 64_000)))
        self.assertIn("Window  31k of 64k", col)
        self.assertIn("█", col)


class TheKit(_Col):
    def test_servers_skills_and_plugins(self):
        col = self.text(_everything())
        self.assertIn("✓ context7", col)
        self.assertIn("notes  sign in: /mcp login", col)
        self.assertIn("24 skills", col)
        self.assertIn("used test-driven", col)
        self.assertIn("2 plugins", col)
        self.assertIn("rea  npm install failed", col)

    def test_servers_alone_before_kit_is_collected(self):
        snap = _everything(
            kit=None, servers=[sidebar.Server("context7", True)]
        )
        col = self.text(snap)
        self.assertIn("Kit", col)
        self.assertIn("✓ context7", col)


class TheUnasked(_Col):
    def test_counts_by_route_and_acts_apart(self):
        col = self.text(_everything())
        self.assertIn("12 calls ran unasked", col)
        self.assertIn("9 acts · 3 reads", col)
        self.assertIn("yolo 10", col)
        self.assertIn("this session 2", col)

    def test_zero_draws_nothing(self):
        self.assertNotIn("Unasked", self.text(_everything(unasked=None)))


class TheRest(_Col):
    def test_memory(self):
        col = self.text(_everything())
        self.assertIn("recalled 2 · saved 1", col)
        self.assertIn("sidebar-notes", col)

    def test_git(self):
        col = self.text(_everything())
        self.assertIn("3 uncommitted · ↑2 ↓0", col)
        self.assertIn("clean", self.text(_everything(git=(0, 0, 0))))
        self.assertNotIn("Git", self.text(_everything(git=None)))

    def test_here(self):
        col = self.text(_everything())
        self.assertIn("bravo-vega", col)
        self.assertIn("working", col)
        self.assertIn("theme.py", col)

    def test_next(self):
        col = self.text(_everything())
        self.assertIn("nightly", col)
        self.assertIn("in 2h", col)

    def test_the_last_turn_only_while_nothing_runs(self):
        self.assertIn("18 calls · 2m41s", self.text(_everything()))
        self.assertNotIn("2m41s", self.text(_everything(busy=True)))


class TheHeight(_Col):
    def test_short_it_sheds_and_every_one_row_head_stays(self):
        col = self.text(_everything(), height=40)
        for h in ("Unasked", "Memory", "Git", "Here", "Next"):
            self.assertIn(h, col)
        self.assertEqual(len(self.rows(_everything(), 40)), 40)


class TheTreeCountsAcrossItsCap(unittest.TestCase):
    def test_acts_and_routes_are_counted_past_the_kept_rows(self):
        import json
        import tempfile
        from pathlib import Path

        p = Path(tempfile.mkdtemp()) / "t.jsonl"
        n = tree_trace.UNASKED_MAX + 10
        p.write_text(
            "".join(
                json.dumps(
                    {
                        "kind": "tool_route",
                        "route": "yolo",
                        "acts": True,
                        "tool": "bash",
                    }
                )
                + "\n"
                for _ in range(n)
            )
        )
        tree = tree_trace.TreeTrace(lambda: [("", "you", p)])
        tree.poll()
        u = sidebar._unasked(tree)
        self.assertEqual((u.total, u.acts, u.reads), (n, n, 0))
        self.assertEqual(u.by_route, [("yolo", n)])


if __name__ == "__main__":
    unittest.main()


class TheWorker(unittest.TestCase):
    """The slow facts are read on a thread of the column's own and merged into
    the snapshot it shows; a frame never waits for one."""

    def setUp(self):
        self.side = sidebar.Sidebar()
        self.side.screen = _Sc()

    def test_merge_puts_each_slow_fact_in_place(self):
        snap = sidebar.Snapshot(
            agents=[sidebar.Agent("scout", "working", 0, 1, id="a1")]
        )
        tally = tree_trace.AgentTally(
            calls=4, tokens=9000, last_doing="Reading the column"
        )
        slow = {
            "git": (1, 0, 0),
            "tally": {"a1": tally},
            "last_turn": sidebar.LastTurn(3, 10, 0),
        }
        got = sidebar.merge(snap, slow)
        self.assertEqual(got.git, (1, 0, 0))
        a = got.agents[0]
        self.assertEqual(
            (a.calls, a.tokens, a.doing), (4, 9000, "Reading the column")
        )
        self.assertEqual(got.last_turn.calls, 3)

    def test_refresh_shows_at_once_and_the_slow_part_lands_after(self):
        import threading

        gate = threading.Event()
        calls = []

        def slow(app, tree):
            calls.append(1)
            gate.wait(5)
            return {"git": (7, 0, 0)}

        with (
            unittest.mock.patch.object(sidebar, "slow_facts", slow),
            unittest.mock.patch.object(
                sidebar, "collect", lambda app: sidebar.Snapshot()
            ),
        ):
            self.side.refresh(object())
            self.assertIsNone(self.side.snap.git, "the frame did not wait")
            self.side.refresh(object())  # one worker at a time
            gate.set()
            self.side.join(5)
        self.assertEqual(self.side.snap.git, (7, 0, 0))
        self.assertLessEqual(len(calls), 2)

    def test_a_new_conversation_forgets_the_trees_tallies(self):
        from yvsai.core import side_facts

        tree = self.side.tree
        tree.unasked_total = 5
        side_facts.reset()
        with (
            unittest.mock.patch.object(
                sidebar, "slow_facts", lambda app, tr: {}
            ),
            unittest.mock.patch.object(
                sidebar, "collect", lambda app: sidebar.Snapshot()
            ),
        ):
            self.side.refresh(object())
            self.side.join(5)
        self.assertEqual(tree.unasked_total, 0)


class TheFactsAreRecorded(unittest.TestCase):
    """What the Memory and Kit sections read is recorded where it happens: a
    recall, a save, a skill loaded; and forgotten at a new conversation."""

    def setUp(self):
        from yvsai.core import side_facts

        self.sf = side_facts
        side_facts.reset()

    def test_newest_first_once_each(self):
        self.sf.recalled({"b", "a"})
        self.sf.saved("x")
        self.sf.skill("tdd")
        self.sf.skill("map")
        self.sf.skill("tdd")
        rec, saved, skills = self.sf.snapshot()
        self.assertEqual(
            (rec, saved, skills), (["b", "a"], ["x"], ["tdd", "map"])
        )
        g = self.sf.generation
        self.sf.reset()
        self.assertEqual(self.sf.snapshot(), ([], [], []))
        self.assertEqual(self.sf.generation, g + 1)

    def _src(self, rel):
        from pathlib import Path

        return (
            Path(__file__).resolve().parents[1] / "src/yvsai" / rel
        ).read_text()

    def test_each_door_records(self):
        s = self._src("core/session.py")
        rec = s[s.index("    def _recalled(") :]
        self.assertIn("side_facts.recalled(", rec[: rec.index("\n    def ")])
        pw = s[s.index("    def _page_written(") :]
        self.assertIn("side_facts.saved(", pw[: pw.index("\n    def ")])
        self.assertEqual(s.count("side_facts.skill("), 1)
        self.assertIn("side_facts.skill(", self._src("tools/skill_tools.py"))
        self.assertEqual(
            self._src("commands/session.py").count("side_facts.reset()"), 2
        )

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from tests.pluginrig import Rig


def _session():
    from yvsai.core.client import Stats
    from yvsai.core.session import Session

    s = Session()
    s.settings = {**s.settings, "pages_memory": False, "embeddings": False}
    s.srv.state.running = True
    s._session_id = None
    s.embeddings = None
    return s, Stats


class _Home(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home


class TheRoundCap(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import Tool, registry

        ran = self.ran = []

        class Count(Tool):
            name = "count_probe"
            description = "Counts."
            read_only = True

            def run(inner, n: int = 0, **kw):
                ran.append(n)
                return f"counted {n}"

        registry.add_tool(Count())
        self.addCleanup(registry.remove_tool, "count_probe")

    def turn(self, cap: int):
        s, Stats = _session()
        asked = []

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") != "turn":
                    return "", Stats(), []
                asked.append(1)
                if len(asked) > 6:
                    return "gave up", Stats(), []
                call = {
                    "id": f"c{len(asked)}",
                    "type": "function",
                    "function": {
                        "name": "count_probe",
                        "arguments": f'{{"n": {len(asked)}}}',
                    },
                }
                return f"step {len(asked)}", Stats(), [call]

        s.client = Client()
        s._round_cap = cap
        s._send("count")
        return s, asked

    def test_a_cap_stops_the_turn_after_that_many_rounds(self):
        s, asked = self.turn(2)
        self.assertEqual(self.ran, [1, 2])
        self.assertEqual(len(asked), 3)
        self.assertTrue(s._round_capped)

    def test_what_it_had_said_is_kept_and_no_call_is_left_unanswered(self):
        s, _ = self.turn(2)
        last = s.history[-1]
        self.assertEqual(last.role, "assistant")
        self.assertEqual(last.content, "step 3")
        self.assertFalse(last.tool_calls)

    def test_no_cap_runs_as_it_always_did(self):
        s, asked = self.turn(0)
        self.assertEqual(len(self.ran), 6)
        self.assertFalse(s._round_capped)


class TheCompactWindow(_Home):
    def test_it_compacts_at_its_line_of_that_window(self):
        s, _ = _session()
        s._compact_window = 100_000
        with (
            mock.patch.object(s, "ctx_used", lambda: 81_000),
            mock.patch.object(s, "ctx_pct", lambda: 8),
            mock.patch.object(s, "do_compact", return_value=True) as done,
        ):
            s.maybe_autocompact()
        done.assert_called_once()

    def test_under_it_nothing_compacts(self):
        s, _ = _session()
        s._compact_window = 100_000
        with (
            mock.patch.object(s, "ctx_used", lambda: 50_000),
            mock.patch.object(s, "ctx_pct", lambda: 5),
            mock.patch.object(s, "do_compact", return_value=True) as done,
        ):
            s.maybe_autocompact()
        done.assert_not_called()

    def test_with_none_set_it_is_the_whole_window(self):
        s, _ = _session()
        with (
            mock.patch.object(s, "ctx_used", lambda: 81_000),
            mock.patch.object(s, "ctx_pct", lambda: 8),
            mock.patch.object(s, "do_compact", return_value=True) as done,
        ):
            s.maybe_autocompact()
        done.assert_not_called()


FIELDS = """---
description: works capped
maxTurns: 4
autoCompactWindow: 150000
skills: a
---
You work.
"""


class TheTypeReachesTheChild(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)

    def test_its_cap_and_window_are_set_on_the_childs_session(self):
        from yvsai.core import agents, child

        self.install(extra={"agents/c.md": FIELDS})

        class Repl:
            settings = {}

        repl = Repl()
        spec = agents.Spec(id="c7", goal="g", depth=1, agent_type="p:c")
        child._apply_type(repl, spec)
        self.assertEqual(repl._round_cap, 4)
        self.assertEqual(repl._compact_window, 150_000)

    def test_a_capped_report_says_why_it_is_partial(self):
        from yvsai.core import agents, child

        class R:
            history = []
            _last_api_error = None

            class todo:
                items = []

        spec = agents.create(goal="g", parent=None, depth=0)
        note = child._report(R(), spec, "half of it", done=False, capped=4)
        self.assertIn("4 tool rounds", note)
        self.assertIn("partial", note)
        self.assertNotIn("pushbacks", note)


class TheSkillsItStartsWith(Rig):
    """A bare name is the plugin's own skill first, then any skill of that
    name."""

    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types, skills

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        index = skills.SkillIndex(
            self.home / "skills", extra=skills.plugin_entries
        )
        patch = mock.patch.object(skills, "index", index)
        patch.start()
        self.addCleanup(patch.stop)

    def preloaded(self, names: str):
        from yvsai.core import agents, child

        self.install(
            extra={
                "agents/s.md": (
                    f"---\ndescription: starts loaded\nskills: {names}\n"
                    "---\nYou work.\n"
                )
            }
        )
        from yvsai.store import agent_types

        agent_types.reload()

        class Repl:
            history = []

            def _remember_turn(inner, m):
                inner.history.append(m)

        repl = Repl()
        repl.history = []
        spec = agents.Spec(id="c6", goal="g", depth=1, agent_type="p:s")
        child._preload_skills(repl, spec)
        return repl.history

    def test_its_plugins_skill_is_in_the_history_before_the_first_request(
        self,
    ):
        from yvsai.core import compaction

        (msg,) = self.preloaded("a")
        self.assertEqual(msg.role, "user")
        self.assertIn("Do the thing", msg.content)
        self.assertIn("p:a", msg.content)
        # Kept whole by a compaction, as a typed skill is.
        self.assertTrue(compaction.is_protected(msg))

    def test_a_name_that_is_no_skill_loads_nothing(self):
        self.assertEqual(self.preloaded("nothing-here"), [])

    def test_each_is_loaded_once(self):
        self.assertEqual(len(self.preloaded("a, p:a")), 1)


class TheWorktree(Rig):
    """`isolation: worktree`: the child works in a git worktree of its own,
    made under this program's state, with the repository's hooks never run."""

    def setUp(self):
        super().setUp()
        import subprocess

        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        env = {
            **{
                k: v for k, v in os.environ.items() if not k.startswith("GIT_")
            },
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(self.tmp),
        }
        self.env = env

        def git(*args):
            subprocess.run(
                ["git", *args],
                cwd=self.repo,
                env=env,
                check=True,
                capture_output=True,
            )

        git("init", "-q")
        (self.repo / "a.txt").write_text("tracked\n")
        git("add", "a.txt")
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "one",
        )
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {self.tmp}/hook-ran\n")
        hook.chmod(0o755)

    def spawn(self, cwd):
        from yvsai.core import agents
        from yvsai.tools import agent as agent_tools

        self.install(
            extra={
                "agents/iso.md": (
                    "---\ndescription: works apart\nisolation: worktree\n"
                    "---\nYou work apart.\n"
                )
            }
        )
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(agents.create(goal="root", depth=0))
        launched = []
        patch = mock.patch.object(
            agents,
            "launch",
            lambda spec: (
                launched.append(spec.id)
                or agents.write_status(spec.id, state="idle")
            ),
        )
        patch.start()
        self.addCleanup(patch.stop)
        was = os.getcwd()
        os.chdir(cwd)
        self.addCleanup(os.chdir, was)
        out = agent_tools.AgentSpawn().run(
            role="a careful builder",
            goal="build it apart",
            done_when="it builds",
            report="what changed",
            type="p:iso",
        )
        self.assertTrue(launched, out)
        return agents.read_spec(launched[-1]), out

    def test_it_works_in_a_worktree_outside_the_working_folder(self):
        from pathlib import Path

        spec, out = self.spawn(self.repo)
        where = Path(spec.scope)
        self.assertTrue((where / "a.txt").is_file())
        self.assertTrue((where / ".git").is_file())
        self.assertNotIn(self.repo, where.parents)
        self.assertIn(self.paths.project_root_dir(), where.parents)
        self.assertIn(str(where), out)

    def test_the_repositorys_hooks_do_not_run(self):
        self.spawn(self.repo)
        self.assertFalse((self.tmp / "hook-ran").exists())

    def test_with_no_repository_it_says_so_and_runs_here(self):
        spec, out = self.spawn(self.work)
        self.assertEqual(spec.scope, "")
        self.assertIn("worktree", out)
        self.assertIn("not a git repository", out)

    def test_the_child_may_write_in_its_worktree(self):
        from yvsai.tools import permissions

        spec, _ = self.spawn(self.repo)
        self.assertIsNone(
            permissions.writing_here_is_hardline(f"{spec.scope}/new.txt")
        )


class TheColour(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.core import agents
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.install(
            extra={
                "agents/hue.md": (
                    "---\ndescription: d\ncolor: purple\n---\nYou work.\n"
                )
            }
        )
        agent_types.reload()
        self.agents = agents
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)

    def entry(self, kind: str):
        from yvsai.core import agentboard

        spec = self.agents.create(
            goal="g", parent=self.root.id, depth=1, agent_type=kind
        )
        self.agents.write_status(spec.id, state="working", pid=os.getpid())
        reader = agentboard.Reader(str(self.work))
        return next(e for e in reader.read() if e.id == spec.id)

    def test_the_reader_carries_its_colour(self):
        self.assertEqual(self.entry("p:hue").color, "purple")
        self.assertEqual(self.entry("general").color, "")

    def test_its_name_is_drawn_in_that_colour_on_the_board(self):
        from yvsai.ui import board
        from yvsai.ui.theme import Theme

        class Screen:
            theme = Theme("t")

        b = board.Board(Screen(), cwd=str(self.work))
        e = self.entry("p:hue")
        # The name is the row's sixth fragment: the gutter, the
        # pointer, a space, the state's mark and a space come before
        # it.
        style, text = b._entry_row(e, 80, 14)[5]
        self.assertEqual(text.strip(), e.name)
        self.assertIn(Screen.theme.syn_kw, style)
        style, _ = b._entry_row(self.entry("general"), 80, 14)[5]
        self.assertNotIn(Screen.theme.syn_kw, style)


class TheBackgroundAgent(Rig):
    """The wait returns at once and says where the report will come; a report
    already in is still taken."""

    def setUp(self):
        super().setUp()
        from yvsai.core import agents
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.install(
            extra={
                "agents/bg.md": (
                    "---\ndescription: runs behind\nbackground: true\n"
                    "---\nYou run.\n"
                )
            }
        )
        agent_types.reload()
        self.agents = agents
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)

    def child(self, kind: str):
        spec = self.agents.create(
            goal="g", parent=self.root.id, depth=1, agent_type=kind
        )
        self.agents.write_status(spec.id, state="working", pid=os.getpid())
        return spec

    def test_the_wait_does_not_hold_for_it(self):
        import time

        from yvsai.tools import agent as agent_tools

        spec = self.child("p:bg")
        t0 = time.time()
        out = agent_tools.AgentWait().run(names=[spec.id], timeout=30)
        self.assertLess(time.time() - t0, 5)
        self.assertIn("background", out)
        self.assertNotIn("still running", out)

    def test_a_report_already_in_is_taken(self):
        from yvsai.tools import agent as agent_tools

        spec = self.child("p:bg")
        self.agents.send(spec.id, self.root.id, "FOUND-IT")
        out = agent_tools.AgentWait().run(names=[spec.id], timeout=30)
        self.assertIn("FOUND-IT", out)

    def test_waiting_for_all_holds_only_for_the_others(self):
        from yvsai.tools import agent as agent_tools

        self.child("p:bg")
        ordinary = self.child("general")
        out = agent_tools.AgentWait().run(timeout=1)
        self.assertIn("background", out)
        tail = out.split("still running")[1]
        self.assertIn(ordinary.name or ordinary.id, tail)

"""Real fires: `yvsai --cron <name>` as a process, against a scripted stub."""

from __future__ import annotations

import os
from pathlib import Path
import unittest

from tests.cronfire import Fire


class _Fire(unittest.TestCase):
    script: list = [("text", "VERDICT: ok")]
    task: dict = {}

    @classmethod
    def setUpClass(cls):
        cls.fire = Fire(cls.script)
        cls.fire.run(**cls.task)

    @classmethod
    def tearDownClass(cls):
        cls.fire.close()


class AManualTaskReachingAGateIsNotACrash(_Fire):
    """Every `manual` task died at its first gated call."""

    script = [
        ("call", "write_file", {"path": "x.txt", "content": "hi"}),
        ("text", "could not write it\nVERDICT: changed"),
    ]
    task = {"mode": "manual"}

    def test_the_run_concludes_without_a_type_error(self):
        c = self.fire.concluded
        self.assertNotIn("TypeError", c.get("error", ""), self.fire.stderr)
        self.assertEqual(c.get("result"), "changed", c)

    def test_the_gated_call_was_told_nobody_answered(self):
        self.assertTrue("nobody answered" in self.fire.wire())

    def test_nothing_was_written(self):
        self.assertFalse(os.path.exists(os.path.join(self.fire.work, "x.txt")))


class AChildsPromptTakesTheSameArguments(unittest.TestCase):
    """The same two-argument lambda stood in for a child's prompt, so a child
    in manual mode died at its first gated non-shell call too."""

    def test_the_child_prompt_accepts_the_tool_the_loop_passes(self):
        from types import SimpleNamespace as NS
        from unittest import mock

        from yvsai.core import child

        asked = []
        repl = NS(
            pages_mem=None,
            todo=None,
            _view_media=lambda *a, **k: None,
            _goal_scope=lambda: "s",
            _advisor=lambda *a, **k: "",
        )
        spec = NS(id="c1", depth=1, access="write")
        with (
            mock.patch.object(
                child.agents,
                "approval_hook_for",
                lambda *a, **k: lambda c, d: asked.append((c, d)) or "once",
            ),
            mock.patch.object(child, "_make_plan_gate", lambda r: None),
            mock.patch("yvsai.tools.todo.TodoTool", lambda t: NS(name="todo")),
            mock.patch("yvsai.tools.registry.registry.add_tool"),
        ):
            child._register(repl, spec)
        self.assertEqual(
            repl.approval_prompt("write_file(x)", "why", tool="write_file"),
            "once",
        )
        self.assertEqual(asked, [("write_file(x)", "why")])


if __name__ == "__main__":
    unittest.main()


class AFiredRunIsNotThePersonSpeaking(_Fire):
    """A fired run's first message is the fire note plus the brief, and the
    turn loop read it as the user's words."""

    script = [("text", "done\nVERDICT: ok")]
    task = {"brief": "Always use pnpm, never npm, in this repo."}

    def pages(self):
        """Every memory page on disk."""
        out = []
        for root, _dirs, files in os.walk(self.fire.home):
            if root.rstrip("/").endswith(os.path.join("memory", "pages")):
                out += [f for f in files if f.endswith(".md")]
        return out

    def test_the_brief_is_not_saved_as_a_memory_page(self):
        self.assertEqual(self.pages(), [])

    def test_the_run_still_concluded(self):
        self.assertEqual(self.fire.concluded.get("result"), "ok")

    def test_it_has_no_one_to_message_and_nothing_to_spawn(self):
        """A run with no terminal and no parent: `subagent_spawn` answered "no
        agent identity."""
        names = {
            t["function"]["name"]
            for body in self.fire.seen
            for t in body.get("tools", [])
        }
        self.assertIn("read_file", names)
        for gone in ("peer_message", "subagent_spawn", "subagent_message"):
            self.assertNotIn(gone, names)


class AChildsBriefIsNotThePersonSpeakingEither(unittest.TestCase):
    """The same capture ran on a subagent's goal so "always rebase, never
    merge" in a brief became the user's feedback page."""

    def test_a_child_captures_nothing(self):
        from types import SimpleNamespace as NS

        from yvsai.core.session import Session

        class Boom:
            def __getattr__(self, name):
                raise AssertionError(f"memory was touched: {name}")

        me = NS(_is_child=True, pages_mem=Boom(), _scope="s")
        Session.propose_rule_from_text(me, "Always rebase, never merge.")


class AnOutageIsAFailure(_Fire):
    """A provider answering 503 for the whole wall was recorded as `changed`,
    error empty, exit 0, and the phone got "◆ changed (no answer)": an outage
    reported as a finding."""

    script = [("status", 503)]
    task = {"max_wall": 6}

    def test_it_is_recorded_as_failed_with_the_cause(self):
        c = self.fire.concluded
        self.assertEqual(c.get("result"), "failed", c)
        self.assertIn("no answer", c.get("error", ""))
        # The cause, not just the absence: the wall ends a retry by the
        # same flag Esc does, and the session forgets an error then.
        self.assertIn("overloaded", c.get("error", ""))

    def test_the_exit_code_says_so(self):
        from yvsai.core.cron import run

        self.assertEqual(self.fire.code, run.EXIT_FAILED)


class TextWithoutAVerdictIsStillChanged(_Fire):
    """The control."""

    script = [("text", "still looking at it")]
    task = {"max_wall": 4}

    def test_it_is_changed(self):
        self.assertEqual(self.fire.concluded.get("result"), "changed")


class AOneShotIsDoneOnceItHasRun(_Fire):
    script = [("text", "done\nVERDICT: ok")]
    task = {"schedule": "30m"}

    def test_it_concluded(self):
        self.assertEqual(self.fire.concluded.get("result"), "ok")

    def test_it_is_off_afterwards(self):
        self.assertIsNotNone(self.fire.after)
        self.assertFalse(self.fire.after.enabled)


class AStartWithNothingDueRunsNothing(_Fire):
    task = {"schedule": "every 2h", "claim": False}

    def test_it_is_skipped_as_not_due(self):
        from yvsai.core.cron import run

        self.assertEqual(self.fire.code, run.EXIT_SKIPPED, self.fire.stderr)
        top = self.fire.records[0]
        self.assertEqual(
            (top.get("event"), top.get("reason")), ("skipped", "not_due")
        )

    def test_the_model_was_never_asked(self):
        self.assertEqual(self.fire.seen, [])


class TheRunSaysWhichSlotItWasFor(_Fire):
    def test_fired_and_concluded_carry_it(self):
        rows = {r.get("event"): r for r in self.fire.records}
        self.assertEqual(rows["fired"].get("for"), self.fire.slot)
        self.assertEqual(rows["concluded"].get("for"), self.fire.slot)


# A fired run carries the child's plan gate
_PLAN = ("call", "todo", {"items": [{"text": "run it", "state": "doing"}]})


def _pattern(marker: str) -> str:
    r"""`sleep 41.37` as `[s]leep 41\.37`: matches the command and not a
    command line that merely QUOTES the pattern."""
    return f"[{marker[0]}]{marker[1:]}".replace(".", "\\.")


def _alive(marker: str) -> bool:
    import subprocess

    out = subprocess.run(
        ["pgrep", "-f", _pattern(marker)], capture_output=True, text=True
    )
    return bool(out.stdout.strip())


def _reap(marker: str) -> None:
    import subprocess

    subprocess.run(["pkill", "-f", _pattern(marker)], capture_output=True)


class TheWallStopsWhatIsRunning(_Fire):
    """`max_wall` set the interrupt flag and nothing else."""

    script = [
        _PLAN,
        ("call", "bash", {"command": "sleep 41.37"}),
        ("text", "stopped\nVERDICT: changed"),
    ]
    task = {"max_wall": 3}

    @classmethod
    def setUpClass(cls):
        import time

        t0 = time.monotonic()
        super().setUpClass()
        cls.took = time.monotonic() - t0

    @classmethod
    def tearDownClass(cls):
        _reap("sleep 41.37")
        super().tearDownClass()

    def test_the_run_ends_near_its_wall(self):
        # The wall, the stop, the verdict nudges, delivery: well under
        # the sleep's 41 s, and nowhere near the tool's 60 s timeout.
        self.assertLess(self.took, 25, self.fire.concluded)

    def test_the_command_is_gone(self):
        self.assertFalse(_alive("sleep 41.37"))


class AJobARunStartedEndsWithIt(_Fire):
    """A background job is the conversation's, and a fired run is a
    conversation that ends when the run does."""

    script = [
        _PLAN,
        ("call", "bash", {"command": "sleep 307.13", "background": True}),
        ("text", "started it\nVERDICT: ok"),
    ]

    @classmethod
    def tearDownClass(cls):
        _reap("sleep 307.13")
        super().tearDownClass()

    def test_it_was_started(self):
        # The job's own line, not the word: every request's tool
        # descriptions say "job" somewhere.
        self.assertTrue("job_kill(1)" in self.fire.wire())

    def test_it_is_not_running_after_the_run(self):
        self.assertFalse(_alive("sleep 307.13"))


class AnOSTimerStartRunsTheDueSlotOnce(_Fire):
    """The exported-timer path end to end: no claim, no force, a slot due now."""

    task = {"schedule": "every 1h", "claim": False}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.first = (cls.fire.code, list(cls.fire.records))
        cls.fire.run(**cls.task)

    def test_the_first_start_ran_it_for_its_slot(self):
        from yvsai.core.cron import run

        code, rows = self.first
        self.assertEqual(code, run.EXIT_OK, self.fire.stderr)
        fired = next(r for r in rows if r.get("event") == "fired")
        task = self.fire.after
        self.assertEqual(fired.get("for"), task.created_at + 3600)

    def test_the_second_start_runs_nothing(self):
        from yvsai.core.cron import run

        self.assertEqual(self.fire.code, run.EXIT_SKIPPED, self.fire.stderr)
        top = self.fire.records[0]
        self.assertEqual(
            (top.get("event"), top.get("reason")), ("skipped", "not_due")
        )


class AnExactMomentRunsOnceAndIsDone(_Fire):
    """The real binary, unclaimed, as an OS timer would start it: an `at` task
    whose moment has just come runs for that moment, turns itself off, and a
    second start runs nothing."""

    @classmethod
    def setUpClass(cls):
        import time
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from yvsai.store import cron as store

        cls.when = (int(time.time()) // 60 - 1) * 60
        said = datetime.fromtimestamp(cls.when, ZoneInfo(store.local_zone()))
        cls.task = {
            "schedule": f"at {said:%Y-%m-%d %H:%M}",
            "claim": False,
        }
        super().setUpClass()
        cls.first = (cls.fire.code, list(cls.fire.records))
        cls.fire.run(**cls.task)

    def test_the_first_start_ran_it_for_its_moment(self):
        from yvsai.core.cron import run

        code, rows = self.first
        self.assertEqual(code, run.EXIT_OK, self.fire.stderr)
        fired = next(r for r in rows if r.get("event") == "fired")
        self.assertEqual(fired.get("for"), float(self.when))

    def test_it_turned_itself_off(self):
        self.assertFalse(self.fire.after.enabled)

    def test_the_second_start_runs_nothing(self):
        from yvsai.core.cron import run

        self.assertEqual(self.fire.code, run.EXIT_SKIPPED, self.fire.stderr)
        top = self.fire.records[0]
        self.assertEqual(
            (top.get("event"), top.get("reason")), ("skipped", "disabled")
        )


class TryingAMomentEarlyDoesNotCancelIt(_Fire):
    """`/cron run` on an `at` task days ahead, to check its brief."""

    script = [("text", "done\nVERDICT: ok")]

    @classmethod
    def setUpClass(cls):
        import time
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from yvsai.store import cron as store

        when = datetime.fromtimestamp(
            time.time() + 2 * 86400, ZoneInfo(store.local_zone())
        )
        cls.task = {
            "schedule": f"at {when:%Y-%m-%d} 09:00",
            "claim": False,
            "force": True,
        }
        super().setUpClass()

    def test_it_ran(self):
        self.assertEqual(self.fire.concluded.get("result"), "ok")

    def test_it_is_still_on_for_its_moment(self):
        import time

        from yvsai.core.cron import run

        self.assertTrue(self.fire.after.enabled)
        self.assertIsNone(run.ready(self.fire.after, time.time()))


class ARunSaysWhereItRanAndWhatItDid(_Fire):
    """The next terminal anywhere tells the user what a run did."""

    script = [
        _PLAN,
        ("call", "bash", {"command": "echo checked"}),
        ("text", "two deps are out of date\nVERDICT: changed"),
    ]

    def test_it_counts_its_tool_calls_by_tool(self):
        c = self.fire.concluded
        self.assertEqual(c.get("calls"), 2, c)
        self.assertEqual(c.get("tools"), {"todo": 1, "bash": 1}, c)

    def test_it_names_its_folder_and_project(self):
        c = self.fire.concluded
        self.assertEqual(c.get("cwd"), self.fire.work, c)
        self.assertTrue(c.get("scope"), c)

    def test_it_is_queued_for_the_next_terminal(self):
        import json

        q = Path(self.fire.home) / "cron-unheard"
        entries = [json.loads(f.read_text()) for f in q.glob("*.json")]
        self.assertEqual(len(entries), 1, entries)
        self.assertEqual(entries[0]["folder"], self.fire.work)
        self.assertEqual(entries[0]["row"].get("calls"), 2)


class AFencedRunIsQueuedAndTakesNothing(_Fire):
    """The entry is written by the run's own process, so a fenced run must
    still be able to write it."""

    script = [("text", "nothing new\nVERDICT: changed")]
    task = {"sandbox": "workspace"}

    @classmethod
    def setUpClass(cls):
        import json

        from tests.cronfire import Fire

        cls.fire = Fire(cls.script)
        q = Path(cls.fire.home) / "cron-unheard"
        q.mkdir(parents=True)
        cls.waiting = q / ("0" * 24 + ".json")
        cls.waiting.write_text(
            json.dumps(
                {
                    "scope": "elsewhere",
                    "folder": "/elsewhere",
                    "task": "other",
                    "row": {"event": "concluded", "run": "x"},
                    "posted": 1.0,
                }
            )
        )
        cls.fire.run(**cls.task)

    def test_the_fenced_run_is_queued(self):
        q = Path(self.fire.home) / "cron-unheard"
        mine = [f for f in q.glob("*.json") if f != self.waiting]
        self.assertEqual(len(mine), 1, self.fire.stderr)

    def test_the_waiting_entry_is_still_there(self):
        self.assertTrue(self.waiting.exists())

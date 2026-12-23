"""`screen_open(end=…)`: the model can end a program it started."""

from __future__ import annotations

import os
import re
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests import test_screen_act as acting
from tests.test_screen_open import Hook, keep_approvals, mode, restore_hooks
from yvsai.core import backend
from yvsai.core.compaction import est_tokens
from yvsai.core.screen import consent, private, x11
from yvsai.tools import screen as screen_tool
from yvsai.tools.permissions import BY_YOLO, DENIAL_MESSAGE
from yvsai.tools.screen import ScreenOpen, _ScreenTool


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


# One screen that has drawn: every pixel its own colour.
DRAWN = (16, 16, bytes(i % 251 for i in range(16 * 16 * 3)))


class Programs:
    """A screen as the tool reads one, whose programs end as chosen."""

    ending = False
    _ending = False
    state = "fenced"

    def __init__(self, left=(0,), exits=(), running=True):
        self.alive = self.started_once = running
        self.display = self
        self.left = list(left)
        self.exits = list(exits)
        self.ends: list[tuple[int, str]] = []
        self.spawned: list = []
        self.logs: dict[int, Path] = {}
        # The program's own window: its pid is the one `spawn` gives.
        self.wins = [[], [x11.Window(2, "up", 0, 0, 10, 10, 5)]]

    def start(self):
        self.alive = self.started_once = True

    def stop(self):
        self.alive = False

    def capture(self):
        return DRAWN

    def windows(self):
        return self.wins.pop(0) if len(self.wins) > 1 else self.wins[0]

    def spawn(self, argv, cwd):
        self.spawned.append(list(argv))
        self.logs[5] = Path("/logs/5.log")
        return 5

    def log(self, pid):
        try:
            return self.logs[pid]
        except KeyError:
            raise KeyError(
                f"no program {pid} was started on this screen"
            ) from None

    def end(self, pid, how):
        self.log(pid)
        self.ends.append((pid, how))
        n = self.left.pop(0) if len(self.left) > 1 else self.left[0]
        if not n and how != "ask":
            # Gone: the X server closes its windows.
            self.wins = [[]]
        return [pid + i for i in range(n)]

    def exited(self):
        return self.exits.pop(0) if self.exits else []


class _Ending(unittest.TestCase):
    def setUp(self):
        restore_hooks(self)
        keep_approvals(self)
        mode("yolo")
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        for p in (
            mock.patch.object(backend, "is_local", return_value=True),
            mock.patch.object(consent, "refusal", return_value=None),
            mock.patch.object(consent, "protected", return_value=False),
            mock.patch.object(screen_tool, "_POLL", 0.01),
            mock.patch.object(screen_tool, "_OPEN_WAIT", 0.3),
            mock.patch.object(screen_tool, "_END_TERM", 0.1),
            mock.patch.object(screen_tool, "_END_KILL", 0.1),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.opener = ScreenOpen()
        self.hook = Hook("once")
        self.opener.approval_hook = self.hook

    def use(self, s: Programs) -> Programs:
        p = mock.patch.object(private, "_current", s)
        p.start()
        self.addCleanup(p.stop)
        return s

    def started(self, **kw) -> Programs:
        """A screen with one program on it, started by the tool as pid 5 from
        the command `sleep 100`."""
        s = self.use(Programs(**kw))
        out = self.opener.run(command="sleep 100")
        self.assertIn("(pid 5)", out)
        return s


class EndingAProgram(_Ending):
    def test_it_is_asked_to_go_and_said_ended_once_nobody_is_left(self):
        s = self.started(left=[1, 1, 1, 0])
        s.exits = [[(5, -15, "")]]
        out = self.opener.run(end=5)
        self.assertEqual(
            s.ends, [(5, "ask"), (5, "term"), (5, "ask"), (5, "ask")]
        )
        self.assertTrue(out.startswith("ended program 5 (code -15)"), out)
        self.assertIn("/logs/5.log", out)

    def test_one_that_will_not_go_is_killed_and_that_is_said(self):
        s = self.started(left=[2])
        real = s.end

        def end(pid, how):
            if how == "kill":
                s.left = [0]
                s.ends.append((pid, how))
                return [pid, pid + 1]
            return real(pid, how)

        s.end = end
        out = self.opener.run(end=5)
        self.assertIn((5, "kill"), s.ends)
        self.assertLess(s.ends.index((5, "term")), s.ends.index((5, "kill")))
        self.assertTrue(out.startswith("ended program 5"), out)
        self.assertIn("killed", out)

    def test_one_that_outlives_both_is_an_error_and_not_ended(self):
        s = self.started(left=[1])
        out = self.opener.run(end=5)
        self.assertIn((5, "kill"), s.ends)
        self.assertTrue(out.startswith("error:"), out)
        self.assertNotIn("ended program", out)

    def test_its_own_exit_is_said_here_once_and_others_ride_along(self):
        s = self.started(left=[1, 0])
        s.exits = [[(5, -15, "bye"), (9, 3, "other one")]]
        s.logs[9] = Path("/logs/9.log")
        out = self.opener.run(end=5)
        self.assertEqual(out.count("code -15"), 1)
        self.assertNotIn("program 5 exited", out)
        self.assertIn("program 9 exited with code 3", out)

    def test_the_windows_are_counted_once_its_own_have_gone(self):
        s = self.started(left=[1, 0])
        out = self.opener.run(end=5)
        self.assertIn("0 windows are on the screen now", out)
        self.assertNotIn("still listed", out)

        s = self.started(left=[1, 0])
        real = s.end

        def end(pid, how):
            wins = s.wins
            alive = real(pid, how)
            s.wins = wins
            return alive

        s.end = end
        out = self.opener.run(end=5)
        self.assertIn("1 window is on the screen now", out)
        self.assertIn("still listed", out)

    def test_one_that_has_already_ended_is_said_so_and_nothing_is_sent(self):
        s = self.started(left=[0])
        s.exits = [[(5, 0, "done")]]
        mode("manual")
        out = self.opener.run(end=5)
        self.assertTrue(out.startswith("program 5 had already ended"), out)
        self.assertIn("code 0", out)
        self.assertEqual(s.ends, [(5, "ask")])
        self.assertEqual(self.hook.asked, [])
        self.assertIs(self.opener.prompt_answered, False)

    def test_a_pid_it_never_started_is_refused_and_nothing_is_signalled(self):
        s = self.started()
        out = self.opener.run(end=77)
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("77", out)
        self.assertEqual(s.ends, [])

    def test_end_is_a_whole_number_and_goes_with_no_command(self):
        s = self.started()
        for kw in (
            {"end": "five"},
            {"end": True},
            {"end": 0},
            {"end": 5, "command": "xeyes"},
        ):
            with self.subTest(kw):
                out = self.opener.run(**kw)
                self.assertTrue(out.startswith("error:"), out)
        self.assertEqual(s.ends, [])
        self.assertEqual(len(s.spawned), 1)

    def test_with_no_screen_there_is_nothing_to_end(self):
        s = self.use(Programs(running=False))
        s.started_once = False
        out = self.opener.run(end=5)
        self.assertEqual(out, screen_tool._NOT_RUNNING)

    def test_a_screen_that_is_lost_while_ending_says_so(self):
        s = self.started()

        def end(pid, how):
            s.alive = False
            raise RuntimeError("the private screen is not running")

        s.end = end
        out = self.opener.run(end=5)
        self.assertEqual(out.splitlines()[0], screen_tool._STOPPED)


class TheGate(_Ending):
    def test_under_yolo_it_runs_and_no_card_is_put(self):
        s = self.started(left=[1, 0])
        self.opener.run(end=5)
        self.assertEqual(self.hook.asked, [])
        self.assertIs(self.opener.prompt_answered, False)
        self.assertTrue(s.ends)

    def test_in_manual_the_card_names_the_command_that_started_it(self):
        s = self.started(left=[1])
        mode("manual")
        self.hook.answer = "deny"
        out = self.opener.run(end=5)
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sleep 100", card)
        self.assertIn("5", card)
        self.assertEqual(s.ends, [(5, "ask")])
        self.assertIs(self.opener.prompt_answered, False)

    def test_approved_it_ends_and_says_it_was_approved(self):
        s = self.started(left=[1, 0])
        mode("manual")
        out = self.opener.run(end=5)
        self.assertTrue(out.startswith("ended program 5"), out)
        self.assertIs(self.opener.prompt_answered, True)
        self.assertEqual(s.ends[:2], [(5, "ask"), (5, "term")])

    def test_an_always_is_never_stored_for_it(self):
        self.started(left=[1])
        mode("manual")
        self.hook.answer = "always"
        self.opener.run(end=5)
        self.opener.run(end=5)
        self.assertEqual(len(self.hook.asked), 2)

    def test_the_card_says_its_answer_is_never_kept(self):
        """The card offers "always" like any other, and a pid is used again:
        the card says so before it is answered."""
        self.started(left=[1])
        mode("manual")
        self.hook.answer = "deny"
        self.opener.run(end=5)
        ((card, _),) = self.hook.asked
        self.assertIn("an answer is never kept", card)

    def test_with_nobody_to_ask_it_is_refused(self):
        s = self.started(left=[1])
        mode("manual")
        self.opener.approval_hook = None
        out = self.opener.run(end=5)
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertEqual(s.ends, [(5, "ask")])

    def test_plan_mode_refuses_it(self):
        s = self.started()
        mode("plan")
        out = self.opener.run(end=5)
        self.assertEqual(s.ends, [])
        self.assertNotIn("ended program", out)
        self.assertEqual(self.opener.permit_probe({"end": 5}), ("", False))

    def test_the_probe_promises_a_card_exactly_where_one_is_put(self):
        s = self.started(left=[1])
        self.assertEqual(
            self.opener.permit_probe({"end": 5}), (BY_YOLO, False)
        )
        self.assertEqual(self.opener.permit_probe({"end": 77}), ("", False))
        self.assertEqual(self.opener.permit_probe({"end": "x"}), ("", False))
        mode("manual")
        self.assertEqual(self.opener.permit_probe({"end": 5}), ("", True))
        self.opener.approval_hook = None
        self.assertEqual(self.opener.permit_probe({"end": 5}), ("", False))
        # It asks who is running and signals nobody.
        self.assertEqual({how for _pid, how in s.ends}, {"ask"})

    def test_the_probe_promises_nothing_for_one_that_has_ended(self):
        s = self.started(left=[0])
        self.assertEqual(self.opener.permit_probe({"end": 5}), ("", False))
        mode("manual")
        self.assertEqual(self.opener.permit_probe({"end": 5}), ("", False))
        self.opener.run(end=5)
        self.assertEqual(self.hook.asked, [])

        def gone(pid, how):
            raise RuntimeError("the private screen is not running")

        s.end = gone
        self.assertEqual(self.opener.permit_probe({"end": 5}), ("", False))


class WhatTheModelIsTold(unittest.TestCase):
    def test_end_is_described_and_a_command_is_no_longer_required(self):
        params = ScreenOpen.parameters
        self.assertIn("end", params["properties"])
        self.assertTrue(params["properties"]["end"]["description"].strip())
        self.assertNotIn("command", params.get("required", []))
        self.assertIn("end", ScreenOpen.description)

    def test_a_look_at_a_silent_program_names_the_way_out(self):
        """Where the model learns a program is not answering is the look, and
        the tool's description is a long way from there."""
        from dataclasses import replace

        from tests.test_screen_tree import node, snap
        from yvsai.core.screen import tree

        quiet = tree.render(snap(node(1)), [], [])
        self.assertNotIn("screen_open", quiet)
        for n in (1, 2):
            out = tree.render(replace(snap(node(1)), unanswered=n), [], [])
            last = out.splitlines()[-1]
            self.assertIn("not listed in full.", last)
            self.assertIn("screen_open", last)
            self.assertIn("end", last)
            self.assertEqual(out.count("screen_open"), 1)

    def test_it_costs_little(self):
        # The word, not the letters: "renderer" holds them too.
        said = [
            s
            for s in ScreenOpen.description.split(". ")
            if re.search(r"\bend\b", s)
        ]
        cost = est_tokens(". ".join(said)) + est_tokens(
            ScreenOpen.parameters["properties"]["end"]["description"]
        )
        self.assertLessEqual(cost, 60, cost)


class OnARealScreen(acting._Live):
    """The supervisor's half, on a fenced screen."""

    def alive(self, pid) -> int:
        return len(self.s.end(pid, "ask"))

    def gone(self, pid) -> bool:
        return bool(screenrig.wait_for(lambda: self.alive(pid) == 0, 10))

    def test_a_program_asked_to_go_goes_and_its_exit_is_reported(self):
        s = self.start()
        pid = s.spawn(["sleep", "300"], cwd=str(acting.work_dir()))
        self.assertEqual(self.alive(pid), 1)
        s.end(pid, "term")
        self.assertTrue(self.gone(pid))
        exits = screenrig.wait_for(lambda: s.exited(), 5)
        self.assertEqual([(e[0], e[1]) for e in exits], [(pid, -15)])

    def test_one_that_ignores_the_request_is_killed_with_its_children(self):
        s = self.start()
        pid = s.spawn(
            ["bash", "-c", "trap '' TERM; sleep 300 & sleep 300"],
            cwd=str(acting.work_dir()),
        )
        self.assertTrue(screenrig.wait_for(lambda: self.alive(pid) == 3, 5))
        s.end(pid, "term")
        self.assertFalse(screenrig.wait_for(lambda: self.alive(pid) == 0, 1))
        s.end(pid, "kill")
        self.assertTrue(self.gone(pid))

    def test_what_a_launcher_left_behind_is_reached_through_its_pid(self):
        s = self.start()
        pid = s.spawn(
            ["bash", "-c", "sleep 300 & exit 0"], cwd=str(acting.work_dir())
        )
        exits = screenrig.wait_for(lambda: s.exited(), 5)
        self.assertEqual([(e[0], e[1]) for e in exits], [(pid, 0)])
        self.assertEqual(self.alive(pid), 1)
        s.end(pid, "term")
        self.assertTrue(self.gone(pid))

    def test_a_program_whose_first_thread_has_gone_is_still_running(self):
        """Its line in /proc says zombie while its other threads run: counted
        gone, a GTK program was "ended" with its window up."""
        s = self.start()
        w = acting.work_dir()
        (w / "threads.py").write_text(
            "import ctypes, threading, time\n"
            "threading.Thread(target=lambda: time.sleep(300)).start()\n"
            "print('main thread leaving', flush=True)\n"
            "ctypes.CDLL(None).pthread_exit(None)\n"
        )
        pid = s.spawn(
            ["/usr/bin/python3", "-I", str(w / "threads.py")], str(w)
        )
        self.assertTrue(
            screenrig.wait_for(lambda: "leaving" in s.log(pid).read_text(), 5)
        )
        for _ in range(5):
            self.assertEqual(self.alive(pid), 1)
            time.sleep(0.1)
        s.end(pid, "kill")
        self.assertTrue(self.gone(pid))

    def test_only_a_program_this_screen_started_can_be_named(self):
        s = self.start()
        for stranger in (1, os.getpid(), 999_999):
            with self.subTest(stranger):
                with self.assertRaises(KeyError):
                    s.end(stranger, "kill")
        with self.assertRaises(ValueError):
            pid = s.spawn(["sleep", "300"], cwd=str(acting.work_dir()))
            s.end(pid, "hup")

    def test_the_tool_kills_one_that_ignores_the_request(self):
        s = self.start()
        acting.mode("yolo")
        pid = s.spawn(
            ["bash", "-c", "trap '' TERM; sleep 300 & wait"],
            cwd=str(acting.work_dir()),
        )
        self.assertTrue(screenrig.wait_for(lambda: self.alive(pid) == 2, 5))
        opener = ScreenOpen()
        opener.approval_hook = self.hook
        out = opener.run(end=pid)
        self.assertTrue(out.startswith(f"ended program {pid} ("), out)
        self.assertIn("killed", out)
        self.assertIn("code -9", out)
        self.assertEqual(self.alive(pid), 0)

    def test_the_tool_ends_a_window_it_opened(self):
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        self.start()
        acting.mode("yolo")
        w = acting.work_dir()
        (w / "one.py").write_text(
            "import gi\n"
            "gi.require_version('Gtk', '3.0')\n"
            "from gi.repository import Gtk\n"
            "win = Gtk.Window(title='One')\n"
            "win.show_all()\n"
            "Gtk.main()\n"
        )
        opener = ScreenOpen()
        opener.approval_hook = self.hook
        out = opener.run(command=f"/usr/bin/python3 -I {w / 'one.py'}")
        self.assertIn('window "One" is up', out)
        pid = int(out.split("(pid ")[1].split(")")[0])
        out = opener.run(end=pid)
        self.assertTrue(out.startswith(f"ended program {pid}"), out)
        self.assertIn("0 windows are on the screen now", out)
        self.assertEqual(self.s.display.windows(), [])
        self.assertNotIn("exited", self.look.run())


if __name__ == "__main__":
    unittest.main()

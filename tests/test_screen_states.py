"""The screen tools on a real screen in each of the four states."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests.test_screen_act import (
    _RIG,
    Hook,
    _gtk3,
    descendants_sessions,
    keep_approvals,
    mode,
    restore_hooks,
    work_dir,
)
from tests.test_screen_command import (
    FENCE_REFUSAL,
    SHARE_REFUSAL,
    app,
    keep_agreements,
    run,
)
from yvsai import paths
from yvsai.core import backend
from yvsai.core.screen import consent, private
from yvsai.tools import screen as screen_tool
from yvsai.tools.screen import ScreenAct, ScreenLook, ScreenOpen, _ScreenTool


class _Live(unittest.TestCase):
    """A real screen in `STATE`, installed as the process's one screen, with
    nothing agreed and the model local unless a test says so."""

    STATE = ""

    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")
        if self.STATE not in screenrig.buildable():
            self.skipTest(f"this machine cannot build a {self.STATE} screen")
        restore_hooks(self)
        keep_approvals(self)
        keep_agreements(self)
        self.hosted = False
        _ScreenTool.hosted_hook = staticmethod(lambda: self.hosted)
        self.marks: list = []
        _ScreenTool.mark_hook = staticmethod(lambda: self.marks.append(1))
        cm = screenrig.force(self.STATE)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(
            setattr, screen_tool, "_last_look", screen_tool._last_look
        )
        self.s = private.Private()
        pp = mock.patch.object(private, "_current", self.s)
        pp.start()
        self.addCleanup(pp.stop)
        self.since = screenrig.boot_ticks()
        self.sids: set[int] = set()
        self.look = ScreenLook()
        self.act = ScreenAct()
        self.hook = Hook("deny")
        self.act.approval_hook = self.hook

    def watch(self) -> None:
        """Register the stop and the leak check BEFORE anything can start a
        screen."""
        self.addCleanup(self.assert_nothing_left, paths.screen_run_dir())
        self.addCleanup(self.s.stop)
        self.addCleanup(self.collect)

    def started(self) -> private.Private:
        """The screen that is now running, its session noted."""
        s = self.s
        self.assertTrue(s.alive)
        self.assertEqual(s.state, self.STATE)
        self.sids.add(s._proc.pid)
        return s

    def start(self) -> private.Private:
        self.watch()
        self.s.start()
        return self.started()

    def collect(self):
        p = self.s._proc
        if p is not None:
            self.sids |= descendants_sessions(p.pid)

    def assert_nothing_left(self, run_dir):
        left = screenrig.wait_for(
            lambda: not screenrig.in_sessions(self.sids, since=self.since),
            timeout=3,
        )
        found = screenrig.in_sessions(self.sids, since=self.since)
        screenrig.end_sessions(self.sids, since=self.since)
        self.assertTrue(left, f"left running: {found}")
        self.assertEqual(screenrig.processes_naming(run_dir), [])

    def private_on(self, *answers, remote=None) -> list[str]:
        """`/screen private on`, typed by a user who answers `answers`."""
        return run(app(*answers, remote=remote), "private on")

    def looks(self) -> str:
        out = self.look.run()
        self.assertFalse(out.startswith(("BLOCKED", "error")), out)
        return out

    def rig(self) -> int:
        if not _gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        w = work_dir()
        (w / "rig_gtk3.py").write_text(_RIG)
        pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "rig_gtk3.py", "rig", "1"],
            cwd=str(w),
        )
        self.collect()
        self.assertTrue(
            screenrig.wait_for(
                lambda: screenrig.by_title(self.s.display, "rig"), 15
            ),
            "the rig was never mapped",
        )
        return pid

    def ids(self) -> dict[str, str]:
        """`role "name"` -> id under the rig's window, from a look."""

        def once():
            found, inside = {}, False
            for line in self.look.run().splitlines():
                if line.startswith("window "):
                    inside = line.startswith('window "rig"')
                    continue
                if inside and line.startswith("  e"):
                    eid, rest = line.strip().split(" ", 1)
                    found.setdefault(rest.split(" [", 1)[0], eid)
            return found if 'push button "Delete"' in found else None

        found = screenrig.wait_for(once, 15)
        self.assertTrue(found, "the rig's buttons never showed")
        return found


# -- each state, refused until the user agrees ------------------------------


class SandboxOff(_Live):
    """With the `sandbox` setting off."""

    STATE = "fenced"

    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox

        sandbox.configure("off", "", "deny")

    def test_sandbox_off_is_a_fenced_screen_that_marks_nothing(self):
        self.start()
        self.looks()
        self.assertEqual(self.marks, [])

    def test_sandbox_off_under_a_provider_needs_no_agreement(self):
        self.start()
        self.hosted = True
        self.looks()
        self.assertEqual(self.marks, [])
        self.assertFalse(consent.shared)
        self.assertFalse(consent.carded)


class Unsealed(_Live):
    STATE = "unsealed"

    def test_unsealed_is_refused_until_the_card_then_runs_and_marks_the_conversation(  # noqa: E501
        self,
    ):
        self.start()
        self.assertEqual(self.look.run(), FENCE_REFUSAL)
        self.assertEqual(self.marks, [])
        out = self.private_on("once")
        self.assertEqual(
            out,
            [
                "private screen: not sealed — agreed for this session (the "
                "screen already running)"
            ],
        )
        self.assertEqual(consent.carded, self.STATE)
        self.looks()
        self.assertEqual(self.marks, [1])
        # Under a provider the card alone is not enough.
        self.hosted = True
        self.assertEqual(self.look.run(), SHARE_REFUSAL)
        self.assertEqual(self.marks, [1])

    def test_in_the_real_order_the_tool_starts_it_only_after_the_card(self):
        """Nothing running; the model's tool is refused and starts nothing; the
        user agrees; the same tool then starts the screen in this state, and a
        look marks the conversation."""
        self.watch()
        opener = ScreenOpen()
        opener.approval_hook = Hook("once")
        mode("yolo")
        self.assertEqual(opener.run(command="sleep 30"), FENCE_REFUSAL)
        self.assertFalse(self.s.started_once)
        out = self.private_on("once")
        self.assertEqual(
            out, ["private screen: not sealed — agreed for this session"]
        )
        res = opener.run(command="sleep 30")
        self.assertFalse(res.startswith(("BLOCKED", "error")), res)
        self.started()
        self.collect()
        self.assertEqual(self.marks, [1])
        self.looks()
        self.assertEqual(self.marks, [1, 1])


class NoBubblewrap(_Live):
    STATE = "no_namespace"

    def test_no_bubblewrap_is_refused_until_the_card_then_runs_unfenced(self):
        self.start()
        self.assertEqual(self.look.run(), FENCE_REFUSAL)
        self.private_on("once")
        self.assertEqual(consent.carded, self.STATE)
        self.looks()
        self.assertEqual(self.marks, [1])
        # Unfenced: a program on it writes where no fence would let it
        out = Path(tempfile.mkdtemp(prefix="yvsai-unfenced-"))
        self.addCleanup(shutil.rmtree, out, True)
        self.s.spawn(["/bin/sh", "-c", "echo here > seen"], cwd=str(out))
        self.collect()
        self.assertEqual(
            screenrig.wait_for_text(out / "seen", 5).strip(), "here"
        )


# -- what a tool cannot do ----------------------------------------------------


class NoToolCanAnswerTheCard(_Live):
    STATE = "unsealed"

    def test_the_refusal_names_the_command_and_no_tool_can_answer_the_card(
        self,
    ):
        """Every screen tool refuses with the sentence that names the command,
        whatever its own approval hook would answer: that hook is never asked,
        the card is never set, and no screen is started."""
        # The watch first: a regression that let a tool start a screen
        # must not leave it, and its sessions, running unchecked.
        self.watch()
        yes = Hook("always")
        opener = ScreenOpen()
        opener.approval_hook = yes
        self.act.approval_hook = yes
        mode("yolo")
        for out in (
            self.look.run(),
            self.act.run(act="press", element="e1"),
            opener.run(command="sleep 30"),
        ):
            self.assertEqual(out, FENCE_REFUSAL)
            self.assertIn("/screen private on", out)
        self.assertEqual(yes.asked, [])
        self.assertFalse(consent.carded)
        self.assertFalse(self.s.started_once)
        # And the card itself is only ever put on the user's screen:
        # the command answered by nobody leaves it unset.
        a = app("unanswered")
        run(a, "private on")
        self.assertEqual(len(a.screen.asked), 1)
        self.assertFalse(consent.carded)


# -- Delete asks wherever the screen is not fully fenced ----------------------


class _DeleteAsks(_Live):
    ASKS = True

    def test_delete_asks_in_every_state_but_fenced(self):
        consent.carded = self.STATE
        self.start()
        pid = self.rig()
        ids = self.ids()
        mode("yolo")
        self.act.run(act="press", element=ids['push button "Delete"'])
        if self.ASKS:
            self.assertEqual(len(self.hook.asked), 1)
            self.assertIn("destroys", self.hook.asked[0][0])
            time.sleep(0.3)
            self.assertNotIn(
                "pressed:Delete", self.s.log(pid).read_text(errors="replace")
            )
        else:
            self.assertEqual(self.hook.asked, [])
            self.assertTrue(
                screenrig.wait_for(
                    lambda: (
                        "pressed:Delete"
                        in self.s.log(pid).read_text(errors="replace")
                    ),
                    5,
                )
            )


class DeleteFenced(_DeleteAsks):
    STATE = "fenced"
    ASKS = False


class DeleteUnsealed(_DeleteAsks):
    STATE = "unsealed"


class DeleteNoNamespace(_DeleteAsks):
    STATE = "no_namespace"


class DeleteWithTheSettingOff(_DeleteAsks):
    """The setting off is a fenced screen, where a delete reaches what the
    fence lets a program write and is not asked about, as on any fenced screen.
    """

    STATE = "fenced"
    ASKS = False

    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox

        sandbox.configure("off", "", "deny")


del _DeleteAsks, _Live


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()

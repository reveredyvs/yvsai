"""The plugin check is taken after a terminal's first frame, and nothing that
can refuse is answered before it.
"""

from __future__ import annotations

import threading
import unittest
import time
from unittest import mock

from tests.pluginrig import Rig
from tests.test_plugin_hooks import Home, script


class _Held(Rig):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.store._verdicts.clear)
        self.addCleanup(self.store._plans.clear)
        self.addCleanup(self.store.settle, self.scope)
        self.addCleanup(self.store.paid)

    def fresh(self):
        self.store._plans.clear()
        self.store._verdicts.clear()

    def counting(self):
        calls = []
        real = self.store._intact

        def counted(inst, plan):
            calls.append(inst.id)
            return real(inst, plan)

        patch = mock.patch.object(self.store, "_intact", counted)
        patch.start()
        self.addCleanup(patch.stop)
        return calls


class WhatAddsAnswersNothingWhileHeld(_Held):
    def test_the_contributors_answer_nothing_and_check_nothing(self):
        from yvsai.store.plugins import loaders

        self.install()
        self.fresh()
        calls = self.counting()
        self.store.hold()
        self.assertEqual(loaders.skill_entries(self.scope), [])
        self.assertEqual(loaders.agent_files(self.scope), [])
        self.assertEqual(loaders.theme_files(self.scope), [])
        self.assertEqual(loaders.servers(self.scope), {})
        self.assertEqual(calls, [])

    def test_once_settled_they_answer_in_full(self):
        from yvsai.store.plugins import loaders

        self.install()
        self.fresh()
        self.store.hold()
        self.store.settle(self.scope)
        self.assertTrue(loaders.skill_entries(self.scope))
        self.assertTrue(loaders.servers(self.scope))

    def test_the_control_nothing_held_answers_in_full(self):
        from yvsai.store.plugins import loaders

        self.install()
        self.fresh()
        self.assertTrue(loaders.skill_entries(self.scope))


class WhatDecidesWaits(_Held):
    def test_a_decider_with_nobody_settling_checks_it_itself(self):
        """A site nobody moved off the frame costs the check's time there,
        never a hang: nothing else may ever settle it."""
        inst = self.install()
        self.fresh()
        self.store.hold()
        got = [i.id for i, _ in self.store.active(self.scope)]
        self.assertEqual(got, [inst.id])
        self.assertFalse(self.store.holding())

    def test_a_decider_waits_for_the_check_in_flight(self):
        inst = self.install()
        self.fresh()
        gate = threading.Event()
        real = self.store._intact

        def parked(i, plan):
            gate.wait(10)
            return real(i, plan)

        patch = mock.patch.object(self.store, "_intact", parked)
        patch.start()
        self.addCleanup(patch.stop)
        self.store.hold()
        settler = threading.Thread(
            target=self.store.settle, args=(self.scope,), daemon=True
        )
        settler.start()
        time.sleep(0.1)
        out = []
        asker = threading.Thread(
            target=lambda: out.append(self.store.active(self.scope)),
            daemon=True,
        )
        asker.start()
        time.sleep(0.2)
        self.assertEqual(out, [], "answered before the check was done")
        gate.set()
        asker.join(10)
        settler.join(10)
        self.assertEqual([i.id for i, _ in out[0]], [inst.id])
        self.assertTrue(self.store.wait_checked(0))


class AHookThatRefusesStillRefuses(Home):
    """The advisor's first test: a prompt sent while the check is parked is
    refused by the hook that refuses it."""

    def test_a_prompt_sent_mid_check_is_refused(self):
        from yvsai.core import plugin_hooks as PH

        self.install({"UserPromptSubmit": [("", script("sys.exit(2)"))]})
        store_ = __import__("yvsai.store.plugins.store", fromlist=["store"])
        store_._plans.clear()
        store_._verdicts.clear()
        self.addCleanup(store_._verdicts.clear)
        gate = threading.Event()
        real = store_._intact

        def parked(i, plan):
            gate.wait(10)
            return real(i, plan)

        patch = mock.patch.object(store_, "_intact", parked)
        patch.start()
        self.addCleanup(patch.stop)
        store_.hold()
        self.addCleanup(store_.settle, "global")
        self.addCleanup(store_.paid)
        threading.Thread(
            target=store_.settle, args=("global",), daemon=True
        ).start()
        time.sleep(0.1)
        out = []
        asker = threading.Thread(
            target=lambda: out.append(
                PH.fire(
                    "UserPromptSubmit",
                    "global",
                    {"prompt": "go"},
                    session_id="s1",
                    cwd=str(self.work),
                    mode="yolo",
                )
            ),
            daemon=True,
        )
        asker.start()
        time.sleep(0.2)
        self.assertEqual(out, [])
        gate.set()
        asker.join(30)
        self.assertTrue(out and out[0].refuse, out)


class OnlyATerminalHolds(unittest.TestCase):
    """Pinned by source, as `ATerminalSlimsTheList` is: `-p`, a child and a
    scheduled run each leave `main` before the hold, so they check every plugin
    where they read it, with nobody settling for them."""

    def test_the_hold_comes_after_every_other_door(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.main)
        hold = src.index("_plugin_store.hold()")
        for door in ("_printrun.main(", '"--child"', '"--cron"'):
            self.assertLess(src.index(door), hold, door)
        self.assertLess(hold, src.index("Repl().run()"))


class WhatIsOwedOutlivesTheCheck(_Held):
    """Settled inline before the terminal could ask the retake is still owed
    until `paid`."""

    def test_an_inline_settle_leaves_the_retake_owed(self):
        self.install()
        self.fresh()
        self.store.hold()
        self.store.active(self.scope)
        self.assertFalse(self.store.holding())
        self.assertTrue(self.store.owed())
        self.store.paid()
        self.assertFalse(self.store.owed())

"""A dialog's steps print nothing; its net change is one row, once."""

from __future__ import annotations

import re
import threading
import unittest
from unittest import mock

from tests.test_dialog import _Dialog, press, wait_for
from yvsai import app as A
from yvsai import commands
from yvsai.core import changes
from yvsai.core.params import defaults
from yvsai.tools import permissions
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()
_SGR = re.compile(r"\x1b\[[0-9;]*m")


class _Repl:
    """The Repl's command half, on the rig's screen and transcript."""

    _QUIET_COMMANDS = A.Repl._QUIET_COMMANDS
    _UNTOLD_COMMANDS = A.Repl._UNTOLD_COMMANDS
    cmd = A.Repl.cmd
    _echoes = staticmethod(A.Repl._echoes)
    _record_command = A.Repl._record_command
    _run_command = A.Repl._run_command
    _dialog_line = A.Repl._dialog_line
    _dialog_closed = A.Repl._dialog_closed
    _settle_steps = A.Repl._settle_steps

    def __init__(self, sc, tr):
        self.screen, self.transcript = sc, tr
        self.t = theme.get("fool", "night")
        self.timestamps = False
        self.settings = dict(defaults())
        self.remote = None
        self.history: list = []
        self._steps = changes.Steps()
        self._no_dialog = False
        self._lock = threading.Lock()

    def _remember_turn(self, m) -> None:
        with self._lock:
            self.history.append(m)

    def _reasoning_caps(self):
        return None

    def install_approval_hook(self) -> None:
        pass

    def gate_tools(self) -> None:
        pass


class _Net(_Dialog):
    def setUp(self):
        super().setUp()
        prev = (render._sink, render._transcript)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        self.addCleanup(render.set_transcript, prev[1])
        self.addCleanup(render.set_sink, prev[0])
        self.addCleanup(setattr, render, "_live", render._live)
        for target in (
            "yvsai.store.settings.save_settings",
            "yvsai.core.sandbox.configure",
        ):
            p = mock.patch(target, lambda *_a, **_k: None)
            p.start()
            self.addCleanup(p.stop)
        a = permissions.approvals
        was = (a.session_mode, a.session_yolo)
        self.addCleanup(
            lambda: (
                setattr(a, "session_mode", was[0]),
                setattr(a, "session_yolo", was[1]),
            )
        )
        self.repl = _Repl(self.sc, self.tr)
        self.ran: list[str] = []

        def submit(line: str) -> None:
            self.ran.append(line)
            self.repl._run_command(line)

        self.sc.on_submit = submit
        self.sc.on_dialog_line = self.repl._dialog_line
        self.sc.on_dialog_closed = self.repl._dialog_closed

    def open(self, line: str) -> None:
        self.repl._run_command(line)
        self.assertTrue(self.sc.dialog.is_open)

    def text(self) -> list[str]:
        return [_SGR.sub("", ln).rstrip() for ln in self.tr.lines]

    def setrows(self) -> list[str]:
        return [
            re.sub(r"\s+", " ", ln.split("⚙ Set", 1)[1]).strip()
            for ln in self.text()
            if "⚙ Set" in ln
        ]

    def told(self) -> list[str]:
        from yvsai.core import provenance

        return [provenance.strip(str(m.content)) for m in self.repl.history]

    def settings(self):
        return self.repl.settings


class TheSteps(_Net):
    def test_steps_draw_nothing_and_the_close_draws_the_net(self):
        self.open("/set temperature")
        press(self.sc, "right", "right", "left")
        self.assertEqual(len(self.ran), 3)
        before = self.text()
        self.assertEqual(self.setrows(), [])
        self.assertEqual(self.told(), [])
        new = self.settings()["temperature"]
        self.assertNotEqual(new, 0.6)
        press(self.sc, "escape")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.setrows(), [f"temperature 0.6 → {new:g}"])
        # Nothing else reached the transcript: no card, no receipt.
        said = [ln for ln in self.text() if ln.strip()]
        was = [ln for ln in before if ln.strip()]
        self.assertEqual(len(said) - len(was), 1, self.text())

    def test_the_model_is_told_once_as_a_typed_change(self):
        self.open("/set temperature")
        press(self.sc, "right", "right", "left", "escape")
        new = self.settings()["temperature"]
        (note,) = self.told()
        from yvsai.commands.config import set_line

        line = set_line("temperature", new)
        self.assertIn(f"the user ran {line} here", note)
        self.assertIn(f"temperature: 0.6 → {new:g}", note)

    def test_a_value_that_came_back_leaves_nothing(self):
        self.open("/set temperature")
        press(self.sc, "right", "left", "escape")
        self.assertEqual(len(self.ran), 2)
        self.assertEqual(self.setrows(), [])
        self.assertEqual(self.told(), [])

    def test_two_values_two_rows(self):
        self.open("/set hooks")
        press(self.sc, "space", "down", "space")
        press(self.sc, "escape")
        self.assertEqual(len(self.setrows()), 2, self.setrows())
        self.assertEqual(len(self.told()), 2)

    def test_its_receipt_row_is_kept_while_it_is_open(self):
        self.open("/set ctx")
        press(self.sc, "right")
        self.assertIn("/restart to apply", "\n".join(self.grid()))
        self.assertEqual(self.setrows(), [])

    def test_a_pick_that_sets_a_value_is_a_step_too(self):
        self.repl.settings["think"] = "none"
        self.open("/think")
        press(self.sc, "right")
        self.assertEqual(self.ran, [])
        self.assertEqual(self.setrows(), [])
        # Enter applies and closes the slider, so the close draws the
        # row.
        press(self.sc, "right", "enter")
        self.assertEqual(self.ran, ["/think low"])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.setrows(), ["think none → low"])

    def test_a_step_that_moved_nothing_says_nothing(self):
        self.repl._steps.sent("/set temperature 0.6")
        self.repl._run_command("/set temperature 0.6")
        self.assertNotIn("already", "\n".join(self.text()))
        # Typed, the same line says so.
        self.repl._run_command("/set temperature 0.6")
        self.assertIn("temperature is already 0.6", "\n".join(self.text()))

    def test_an_act_is_not_a_step(self):
        """`/telegram status` from its dialog is an act: it closes the dialog
        and runs as its typed line does, card and all."""
        self.assertFalse(commands.is_switch("/telegram status"))
        self.assertTrue(commands.is_switch("/telegram on"))
        self.assertTrue(commands.is_switch("/set hooks off"))


class TheSafetyRows(_Net):
    def change(self) -> None:
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sc._ask is None))

    def test_a_confirmed_change_made_and_reverted_leaves_no_row_or_record(
        self,
    ):
        self.open("/set sandbox")
        press(self.sc, "right")
        self.change()
        self.assertTrue(wait_for(lambda: len(self.ran) == 1))
        self.assertEqual(self.settings()["sandbox"], "workspace")
        press(self.sc, "left")
        self.change()
        self.assertTrue(wait_for(lambda: len(self.ran) == 2))
        self.assertEqual(self.settings()["sandbox"], "off")
        press(self.sc, "escape")
        self.assertEqual(self.setrows(), [])
        self.assertEqual(self.told(), [])

    def test_a_confirmed_change_kept_is_one_row(self):
        self.open("/set sandbox")
        press(self.sc, "right")
        self.change()
        self.assertTrue(wait_for(lambda: len(self.ran) == 1))
        press(self.sc, "escape")
        self.assertEqual(self.setrows(), ["sandbox off → workspace"])
        self.assertEqual(len(self.told()), 1)

    def test_the_mode_by_its_dialog(self):
        permissions.approvals.session_mode = "yolo"
        self.open("/mode")
        self.assertEqual(self.sc.dialog.current().key, "yolo")
        press(self.sc, "down", "enter")
        self.change()
        self.assertTrue(wait_for(lambda: self.ran == ["/mode manual"]))
        press(self.sc, "escape")
        self.assertEqual(
            self.setrows(), ["mode yolo → manual every write asks"]
        )
        (note,) = self.told()
        self.assertIn("asks before it runs", note)


class WhileATurnRuns(_Net):
    """A step sent mid-turn queues; closing is not when it has run."""

    def test_the_net_change_waits_for_the_queue(self):
        queue: list[str] = []
        self.sc.busy = True
        self.sc.on_submit = queue.append
        self.open("/set hooks")
        press(self.sc, "space")
        self.assertEqual(queue, ["/set hooks off"])
        press(self.sc, "escape")
        self.assertEqual(self.setrows(), [])
        # The turn ends; the queue drains through the runner.
        for line in queue:
            self.repl._run_command(line)
        self.assertEqual(self.setrows(), ["hooks on → off"])
        self.assertEqual(len(self.told()), 1)

    def test_a_queued_step_says_nothing_on_the_transcript(self):
        from types import SimpleNamespace as NS

        busy = NS(
            t=self.repl.t,
            _steps=self.repl._steps,
            _queued=[],
            _tg_inbox=[],
            _worker=NS(is_alive=lambda: True),
            _last_activity=0.0,
        )
        self.repl._dialog_line("/set hooks off")
        A.Repl._submit(busy, "/set hooks off")
        self.assertEqual(busy._queued, ["/set hooks off"])
        self.assertNotIn("queued", "\n".join(self.text()))
        A.Repl._submit(busy, "/set hooks on")
        self.assertNotIn("queued", "\n".join(self.text()))
        self.assertEqual(A.Repl._queue_view(busy), [("/set hooks on", True)])

    def test_a_step_queued_behind_a_stopped_turn_still_runs(self):
        from types import SimpleNamespace as NS

        self.open("/set hooks")
        self.repl._steps.sent("/set temperature 0.5")
        press(self.sc, "space", "escape")
        self.assertEqual(self.setrows(), [])  # still waiting on one
        line = A.Repl._queue_next(NS(_queued=["/set temperature 0.5"]))
        self.assertEqual(line, "/set temperature 0.5")
        self.repl._run_command(line)
        self.assertEqual(
            sorted(self.setrows()), ["hooks on → off", "temperature 0.6 → 0.5"]
        )


class ThePhoneGuard(_Net):
    """`_no_dialog` is the worker's, set round a phone line's dispatch; a live
    line typed meanwhile must leave it as it found it."""

    def test_a_live_line_leaves_it_alone(self):
        self.repl._no_dialog = True
        A.Repl._run_live(self.repl, "/set hooks off")
        self.assertTrue(self.repl._no_dialog)
        self.assertEqual(self.setrows(), ["hooks on → off"])

    def test_the_workers_line_sets_and_clears_it(self):
        seen = []
        real = A.Repl.cmd

        def cmd(repl, text):
            seen.append(repl._no_dialog)
            return real(repl, text)

        with mock.patch.object(_Repl, "cmd", cmd):
            self.repl._run_command("/set", telegram=True)
        self.assertEqual(seen, [True])
        self.assertFalse(self.repl._no_dialog)
        self.assertFalse(self.sc.dialog.is_open)


class TypedOnTheSameRunner(_Net):
    """The control: the same runner, a typed line, draws its row at once and
    tells the model with the row in words."""

    def test_a_typed_change(self):
        self.repl._run_command("/set ctx 16384")
        self.assertEqual(
            self.setrows(),
            ["ctx 32,768 tokens → 16,384 tokens restart to apply"],
        )
        (note,) = self.told()
        self.assertIn("the user ran /set ctx 16384 here", note)
        self.assertIn("ctx: 32,768 tokens → 16,384 tokens", note)
        self.assertNotIn("┆", note)
        self.assertNotIn("⚙", note)

    def test_think_typed_runs_captured_and_still_draws_its_row(self):
        """`/think low` is a free view, so the dispatcher runs it under a
        captured sink (`run_listing`)."""
        self.repl.settings["think"] = "high"
        self.repl._run_command("/think low")
        self.assertEqual(self.setrows(), ["think high → low"])
        idx = [i for i, ln in enumerate(self.text()) if "⚙ Set" in ln][0]
        self.assertIn(idx, self.tr.sources)
        self.tr.rebake(
            70, lambda row, w: render.rebake_row(row, self.repl.t, w)
        )
        self.assertEqual(
            render.visible_len(_SGR.sub("", self.tr.lines[idx])), 70
        )

    def test_an_error_has_no_card_and_says_which_setting(self):
        self.repl._run_command("/set temperature warm")
        said = "\n".join(self.text())
        self.assertNotIn("/set temperature warm", said)
        self.assertIn("temperature:", said)
        self.assertEqual(self.setrows(), [])


if __name__ == "__main__":
    unittest.main()

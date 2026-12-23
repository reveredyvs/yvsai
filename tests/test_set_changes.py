"""Every command whose whole output is a value change draws one Set row."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import commands
from yvsai.core import changes
from yvsai.core.params import defaults
from yvsai.store import lessons
from yvsai.tools import permissions
from yvsai.tools.registry import registry
from yvsai.ui import render, theme
from yvsai.ui.screen import Transcript

commands.load()
T = theme.get("fool", "night")
_SGR = re.compile(r"\x1b\[[0-9;]*m")


class _Rows(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        prev = (render._sink, render._transcript)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.set_width_hook(lambda: 102)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_transcript, prev[1])
        self.addCleanup(render.set_sink, prev[0])
        self.addCleanup(setattr, render, "_live", render._live)
        self.addCleanup(
            setattr, render, "_after_call", list(render._after_call)
        )
        for target in (
            "yvsai.store.settings.save_settings",
            "yvsai.core.sandbox.configure",
            "yvsai.commands.system.apply_look",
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
        self.addCleanup(setattr, lessons.store, "mode", lessons.store.mode)
        tools = dict(registry.tools)
        enabled = registry.tools_enabled

        def put_back():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.tools_enabled = enabled

        self.addCleanup(put_back)
        self.app = NS(
            settings=dict(defaults()),
            t=T,
            screen=None,
            remote=None,
            install_approval_hook=lambda: None,
            gate_tools=lambda: None,
        )

    def run_(self, line: str) -> None:
        word, _, arg = line[1:].partition(" ")
        commands.get(word).handler(self.app, arg.strip())

    def lines(self) -> list[str]:
        return [
            _SGR.sub("", ln).rstrip() for ln in self.tr.lines if ln.strip()
        ]

    def rows(self) -> list[str]:
        return [ln for ln in self.lines() if "⚙ Set" in ln]

    def one_row(self, line: str) -> str:
        self.run_(line)
        rows = self.rows()
        self.assertEqual(len(rows), 1, self.lines())
        return re.sub(r"\s+", " ", rows[0].split("⚙ Set", 1)[1]).strip()


class TypedSet(_Rows):
    def test_a_server_parameter_is_one_row_with_its_restart_note(self):
        row = self.one_row("/set ctx 16384")
        self.assertEqual(
            row, "ctx 32,768 tokens → 16,384 tokens restart to apply"
        )
        text = "\n".join(self.lines())
        self.assertNotIn("server parameter", text)
        self.assertNotIn("/restart", text)
        self.assertEqual(len(self.lines()), 1, self.lines())

    def test_a_switch_reads_on_and_off(self):
        self.assertEqual(self.one_row("/set hooks off"), "hooks on → off")

    def test_a_sentinel_reads_as_its_meaning(self):
        self.app.settings["max_tokens"] = 4096
        self.assertEqual(
            self.one_row("/set max_tokens -1"),
            "max_tokens 4,096 tokens → no cap",
        )

    def test_the_banner_says_when_it_is_drawn(self):
        self.assertEqual(
            self.one_row("/set banner rule"),
            "banner auto → rule next start or /new",
        )

    def test_a_caution_about_the_new_value_sits_under_the_row(self):
        self.run_("/set repeat_penalty 1.2")
        got = self.lines()
        self.assertIn("⚙ Set", got[0])
        self.assertTrue(got[1].startswith("  ⚠ Blunt"), got)
        self.assertIn("damages code", got[1])

    def test_a_value_that_did_not_move_says_so_and_draws_no_row(self):
        self.run_("/set temperature 0.6")
        self.assertEqual(self.rows(), [])
        self.assertIn("temperature is already 0.6", "\n".join(self.lines()))

    def test_an_error_names_the_setting(self):
        self.run_("/set temperature warm")
        self.assertEqual(self.rows(), [])
        said = "\n".join(self.lines())
        self.assertIn("✗", said)
        self.assertIn("temperature", said)
        self.assertEqual(self.app.settings["temperature"], 0.6)

    def test_an_unknown_name_still_says_so(self):
        self.run_("/set temprature 0.5")
        self.assertIn("no parameter 'temprature'", "\n".join(self.lines()))


class TheOtherSwitches(_Rows):
    def test_think(self):
        self.app.settings["think"] = "high"
        self.app._reasoning_caps = lambda: None
        self.assertEqual(self.one_row("/think low"), "think high → low")

    def test_think_keeps_its_caution(self):
        self.app._reasoning_caps = lambda: None
        self.run_("/think max")
        got = self.lines()
        self.assertEqual(len(self.rows()), 1, got)
        self.assertIn("long silence", got[-1])

    def test_mode_says_what_it_now_does(self):
        permissions.approvals.session_mode = "yolo"
        self.assertEqual(
            self.one_row("/mode plan"), "mode yolo → plan nothing writes"
        )
        self.assertEqual(len(self.lines()), 1, self.lines())

    def test_set_permission_mode_is_the_same_row(self):
        """One parameter, one name, through `_OWNED`'s one door."""
        permissions.approvals.session_mode = "yolo"
        self.assertEqual(
            self.one_row("/set permission_mode manual"),
            "mode yolo → manual every write asks",
        )

    def test_yolo(self):
        permissions.approvals.session_mode = "manual"
        self.assertEqual(
            self.one_row("/yolo"), "mode manual → yolo nothing asks"
        )

    def test_tools(self):
        registry.tools_enabled = True
        self.assertEqual(self.one_row("/tools off"), "tools on → off")

    def test_auto_learn(self):
        lessons.store.mode = "on"
        self.assertEqual(
            self.one_row("/auto-learn ask"), "auto-learn on → ask"
        )

    def test_advisor_on_and_its_model(self):
        self.app.settings["advisor_enabled"] = False
        self.assertEqual(self.one_row("/advisor on"), "advisor off → on")
        self.tr.clear()
        self.app.settings["advisor_model"] = "a:b"
        self.assertEqual(
            self.one_row("/advisor model default"),
            "advisor_model a:b → default",
        )

    def test_dream(self):
        self.app.settings["dream"] = False
        self.assertEqual(self.one_row("/dream on"), "dream off → on")

    def _phone(self):
        sent = []
        self.app._tg = NS(
            send=lambda msg: sent.append(msg) or True,
            client=NS(close=lambda **_k: None, connected=lambda: True),
        )
        return sent

    def test_telegram_watch(self):
        # Watching is the conversation's now, sent to the daemon on
        # this terminal's connection; the row still says what moved.
        sent = self._phone()
        self.assertEqual(
            self.one_row("/telegram watch on"), "telegram watch off → on"
        )
        self.assertEqual(sent, [{"t": "watch", "on": True}])

    def test_telegram_off(self):
        sent = self._phone()
        stopped = []
        with (
            mock.patch("yvsai.core.telegram.launch.running", lambda: True),
            mock.patch(
                "yvsai.core.telegram.launch.stop",
                lambda: stopped.append(1) or True,
            ),
            mock.patch("yvsai.core.telegram.launch.boot_is_on", lambda: False),
            mock.patch("yvsai.core.telegram.glue.drop_tool", lambda: None),
        ):
            self.assertEqual(
                self.one_row("/telegram off"), "telegram on → off"
            )
        self.assertEqual(stopped, [1])
        self.assertEqual(sent, [{"t": "release"}])
        self.assertIsNone(self.app._tg)

    def test_skin_ground_is_the_ground_setting(self):
        self.app.settings["ground"] = "paint"
        self.assertEqual(self.one_row("/skin clear"), "ground paint → clear")


class MoreThanOneValue(_Rows):
    def test_a_preset_is_a_row_per_value_it_moved(self):
        self.run_("/preset precise")
        rows = [
            re.sub(r"\s+", " ", r.split("⚙ Set", 1)[1]).strip()
            for r in self.rows()
        ]
        self.assertEqual(
            rows,
            [
                "temperature 0.6 → 0.2 preset precise",
                "top_p 0.95 → 0.9 preset precise",
            ],
        )
        self.assertEqual(self.app.settings["temperature"], 0.2)

    def test_a_preset_already_in_force_says_so(self):
        self.run_("/preset coding")
        self.assertEqual(self.rows(), [])
        self.assertIn(
            "preset coding is already in force", "\n".join(self.lines())
        )

    def test_model_vision(self):
        said = {}
        p = NS(
            name="hosted",
            model="m-1",
            _sees=None,
            sees=lambda: said.get("v"),
            declare_vision=lambda _m, v: said.__setitem__("v", v),
        )
        self.app.remote = p
        self.app.history = []
        self.app.models = []
        with mock.patch(
            "yvsai.backend.providers.providers.save", lambda: None
        ):
            self.assertEqual(
                self.one_row("/model vision on"), "vision auto → on m-1"
            )


class TheWalkOfTheDialogs(_Rows):
    def test_the_values_the_walk_found(self):
        for line, want in (
            ("/loop checker default", True),
            ("/loop smart 2h :x", False),
            ("/mcp mode direct", True),
            ("/mcp mode", False),
            ("/mcp off notes search", True),
            ("/mcp disable notes search", True),
            ("/mcp off notes", False),
            ("/screen watch on", False),
            ("/screen private on", False),
            ("/model vision off", True),
            ("/model 2", False),
        ):
            self.assertEqual(commands.is_switch(line), want, line)

    def test_loop_checker(self):
        self.app.settings["loop_checker"] = "a:b"
        self.assertEqual(
            self.one_row("/loop checker default"), "loop_checker a:b → default"
        )

    def test_mcp_mode(self):
        from yvsai.mcp.manager import manager

        was = manager.mode
        self.addCleanup(setattr, manager, "mode", was)
        manager.mode = "auto"
        self.app.refresh_mcp_tools = lambda: None
        self.assertEqual(
            self.one_row("/mcp mode search"), "mcp_mode auto → search"
        )


class YoloStillLooksIt(unittest.TestCase):
    """The ⚠ Yolo line was drawn in the error tone; its row keeps it, and says
    it in words for NO_COLOR."""

    def test_the_new_value_is_in_the_error_tone(self):
        from yvsai.ui import setrow

        loud = setrow.markup(
            setrow.Set("mode", "manual", "yolo", "nothing asks", True), T, 100
        )
        calm = setrow.markup(
            setrow.Set("mode", "yolo", "manual", "every write asks"), T, 100
        )
        self.assertIn(f"[{T.error}]yolo[/]", loud)
        self.assertNotIn(f"[{T.error}]", calm)

    def test_only_yolo_is_loud(self):
        app = NS(t=T)
        from yvsai.commands.tools import mode_change

        for want, loud in (("yolo", True), ("manual", False), ("plan", False)):
            with changes.collecting() as got:
                mode_change(app, "x", want)
            self.assertEqual(got[0].loud, loud, want)


class ShiftTabFolds(_Rows):
    """Each press is silent, and the presses are one row once they stop."""

    def presses(self, n: int) -> None:
        from yvsai.app import Repl

        for _ in range(n):
            Repl._cycle_mode(self.app)

    def flush(self) -> None:
        from yvsai.app import Repl

        Repl._flush_cycle(self.app)

    def test_two_presses_are_one_row_from_first_to_last(self):
        permissions.approvals.session_mode = "manual"
        self.presses(2)
        self.assertEqual(self.rows(), [])
        now = permissions.approvals.session_mode
        self.flush()
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertIn(f"mode  manual → {now}", rows[0])

    def test_a_cycle_that_came_back_draws_nothing(self):
        self.presses(len(permissions.MODES))
        self.flush()
        self.assertEqual(self.rows(), [])

    def test_the_next_line_typed_draws_it_first(self):
        from yvsai.app import Repl

        permissions.approvals.session_mode = "yolo"
        self.presses(1)
        sent = []
        self.app._worker = None
        self.app._flush_cycle = lambda: Repl._flush_cycle(self.app)
        self.app._last_activity = 0.0
        self.app._unechoed = set()
        self.app._queued = []
        self.app._tg_inbox = []

        def stop(*_a, **_k):
            sent.append(1)
            raise RuntimeError("stop here")

        self.app._interrupt = NS(clear=stop)
        with self.assertRaises(RuntimeError):
            Repl._submit(self.app, "hello")
        self.assertEqual(len(self.rows()), 1)


class WhatTheModelIsTold(_Rows):
    """Collected, nothing is drawn by the handler; the change says itself in a
    sentence that keeps what the old receipt told the model."""

    def collect(self, line: str) -> list:
        with changes.collecting() as got:
            self.run_(line)
        self.assertEqual(self.rows(), [])
        return got

    def test_a_server_parameter(self):
        (c,) = self.collect("/set ctx 16384")
        self.assertEqual(
            c.said(), "ctx: 32,768 tokens → 16,384 tokens (restart to apply)"
        )

    def test_the_mode_keeps_its_meaning(self):
        permissions.approvals.session_mode = "yolo"
        (c,) = self.collect("/mode manual")
        self.assertIn("mode: yolo → manual", c.said())
        self.assertIn("asks before it runs", c.said())

    def test_think_tells_what_the_level_sends_here(self):
        """The old receipt was `rz.explain`: the effort and the budget."""
        from yvsai.core import reasoning as rz

        self.app._reasoning_caps = lambda: rz.Caps(effort=True)
        (c,) = self.collect("/think low")
        self.assertIn("think: none → low — low — effort=low", c.said())
        self.assertIn("budget=512 tokens", c.said())
        self.assertNotIn("⚠", c.said().split("\nnote:")[0])

    def test_think_hosted_tells_the_hosted_spelling(self):
        self.app._reasoning_caps = lambda: None
        self.app.remote = NS(name="hosted", think="", model="m")
        with mock.patch(
            "yvsai.core.reasoning.effective", lambda s, r: s["think"]
        ):
            (c,) = self.collect("/think high")
        self.assertIn("reasoning_effort=", c.said())
        self.assertIn("no budget", c.said())

    def test_a_caution_is_told_too(self):
        (c,) = self.collect("/set repeat_penalty 1.2")
        self.assertIn("note: Blunt", c.said())

    def test_a_hint_is_drawn_under_the_row_and_not_told(self):
        with changes.collecting() as got:
            changes.changed(
                self.app, "telegram", False, True, hint="pick it on the tab"
            )
        self.assertNotIn("pick it", got[0].said())
        changes.draw(self.app, got)
        lines = self.lines()
        self.assertIn("⚙ Set", lines[0])
        self.assertIn("pick it on the tab", lines[1])

    def test_drawn_afterwards_the_row_is_the_one_typed_draws(self):
        got = self.collect("/set hooks off")
        changes.draw(self.app, got)
        self.assertEqual(len(self.rows()), 1)


class TheEcho(unittest.TestCase):
    """A switch typed leaves no card: its row is the record."""

    def test_switch_forms_leave_no_card(self):
        from yvsai.app import Repl

        for line in (
            "/set temperature 0.5",
            "/yolo",
            "/yolo off",
            "/dream on",
            "/think low",
            "/mode plan",
            "/advisor on",
            "/telegram watch on",
        ):
            self.assertFalse(Repl._echoes(line), line)

    def test_what_also_acts_or_lists_keeps_its_card(self):
        from yvsai.app import Repl

        self.assertTrue(Repl._echoes("/new"))
        # Bare /dream opens its dialog now, so the pass is `/dream
        # now`.
        self.assertTrue(Repl._echoes("/dream now"))
        self.assertTrue(Repl._echoes("/dream all"))
        self.assertTrue(Repl._echoes("hello"))


if __name__ == "__main__":
    unittest.main()

"""Bare `/set` opens every parameter in a dialog, generated from the table."""

from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.test_dialog import _Dialog, press, wait_for
from tests.test_set_hands_over import _Set
from yvsai import commands
from yvsai.commands import config as C
from yvsai.core.params import ALL, SERVER
from yvsai.ui import dialog as D

commands.load()


def rows_by_name(app) -> dict[str, D.Row]:
    spec = C.settings_spec(app)
    return {r.key: r for _t, rows in spec.tabs for r in rows}


class EveryParameterIsARow(unittest.TestCase):
    def test_every_parameter_sits_on_a_named_tab(self):
        for p in ALL.values():
            self.assertIn(C.set_tab(p), C.SET_TABS, p.name)

    def test_and_the_dialog_holds_every_one_exactly_once(self):
        app = NS(settings={})
        spec = C.settings_spec(app)
        keys = [r.key for _t, rows in spec.tabs for r in rows]
        self.assertEqual(sorted(keys), sorted(ALL))

    def test_the_safety_rows_are_on_their_own_tab(self):
        spec = C.settings_spec(NS(settings={}))
        tabs = dict(spec.tabs)
        self.assertEqual({r.key for r in tabs["safety"]}, set(C.SAFETY))

    def test_each_kind_follows_the_type(self):
        rows = rows_by_name(NS(settings={}))
        self.assertEqual(rows["hooks"].kind, D.TOGGLE)
        self.assertEqual(rows["sandbox"].kind, D.CHOICE)
        self.assertEqual(rows["ctx"].kind, D.NUMBER)
        self.assertEqual(rows["sandbox_read"].kind, D.TEXT)
        # `off` is the scale's alias for none, not a second row of it.
        self.assertNotIn("off", rows["think"].values)

    def test_a_numbers_steps_stay_in_its_range_and_hold_the_default(self):
        for p in ALL.values():
            if p.type not in (int, float) or p.choices:
                continue
            steps = C.presets(p)
            self.assertIn(p.default, steps, p.name)
            for v in steps:
                if p.lo is not None:
                    self.assertGreaterEqual(v, p.lo, p.name)
                if p.hi is not None:
                    self.assertLessEqual(v, p.hi, p.name)


class EveryLineComesBackAsItsValue(_Set):
    """A row's line goes through the dispatcher, so it has to mean what the row
    says: each value composed, run through `/set`, read back."""

    def test_every_row_every_value(self):
        self.app.gate_tools = lambda: None
        rows = rows_by_name(self.app)
        with (
            mock.patch("yvsai.core.sandbox.configure"),
            mock.patch("yvsai.commands.system.apply_look"),
        ):
            for name, row in rows.items():
                values = list(row.values) or [row.default]
                if row.kind == D.TOGGLE:
                    values = [True, False]
                if row.kind == D.TEXT:
                    values = ["", "a b"]
                for v in values:
                    line = row.line(v)
                    self.assertTrue(line.startswith(f"/set {name} "), line)
                    commands.get("set").handler(self.app, line[5:])
                    got = self.app.settings.get(name)
                    self.assertEqual(got, v, f"{line} read back {got!r}")


class TheSafetyRowsSayWhatMoves(unittest.TestCase):
    def test_the_mode_names_both_ends_and_what_it_means(self):
        said = C.safety_change("permission_mode", "yolo", "manual")
        self.assertIn("yolo → manual", said)
        self.assertIn("asks before it runs", said)

    def test_a_path_list_names_what_opens_and_closes(self):
        said = C.safety_change("sandbox_read", "/opt", "/etc")
        self.assertIn("opens to reads: /etc", said)
        self.assertIn("closes to reads: /opt", said)

    def test_a_switch_says_its_side(self):
        said = C.safety_change("approve_reads", False, True)
        self.assertIn("off → on", said)
        self.assertIn("every read tool asks", said.lower())

    def test_any_other_parameter_asks_nothing(self):
        self.assertIsNone(C.safety_change("temperature", 0.6, 0.7))
        rows = rows_by_name(NS(settings={}))
        self.assertIsNone(rows["temperature"].confirm)
        self.assertIsNotNone(rows["sandbox"].confirm)


class OnTheScreen(_Dialog):
    def setUp(self):
        super().setUp()
        from yvsai.core.params import defaults
        from yvsai.ui import theme

        self.app = NS(
            settings=dict(defaults()),
            t=theme.get("fool", "night"),
            screen=self.sc,
        )

    def set(self, arg: str = "") -> None:
        commands.get("set").handler(self.app, arg)

    def test_bare_opens_it_on_the_safety_tab(self):
        self.set()
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()], list(C.SET_TABS)
        )
        text = "\n".join(self.grid())
        on = [t for st, t in self.sc.dialog._tabs_line() if "tab.on" in st]
        self.assertEqual([t.strip() for t in on], ["safety"])
        self.assertIn("Permission mode", text)

    def test_a_name_opens_it_on_that_row(self):
        self.set("ctx")
        self.assertEqual(self.sc.dialog.current().key, "ctx")

    def test_a_slip_opens_it_filtered(self):
        self.set("sand")
        keys = [r.key for r in self.sc.dialog.rows()]
        self.assertIn("sandbox", keys)
        self.assertNotIn("temperature", keys)

    def test_a_change_is_the_typed_line(self):
        self.set("hooks")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/set hooks off"])

    def test_a_server_parameter_says_restart(self):
        self.set("ctx")
        press(self.sc, "right")
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith("/set ctx "))
        self.assertIn("/restart to apply", "\n".join(self.grid()))

    def test_a_projects_key_says_where_it_is_saved(self):
        from yvsai.store import settings as store

        store._project_keys.add("hooks")
        self.addCleanup(store._project_keys.discard, "hooks")
        self.set("hooks")
        press(self.sc, "right")
        self.assertIn(
            "saved in this project's settings", "\n".join(self.grid())
        )

    def test_a_safety_row_waits_for_the_card(self):
        self.set("sandbox")
        press(self.sc, "right")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.assertIn("off → workspace", self.sc._ask[0].question)
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/set sandbox workspace"])

    # -- Esc on the dialog's own card, while a turn runs -----------------

    def card_up(self) -> None:
        self.sc.busy = True
        self.set("sandbox")
        press(self.sc, "right")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))

    def kept(self) -> None:
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertTrue(wait_for(lambda: D.KEPT in "\n".join(self.grid())))
        self.assertEqual(self.sent, [])
        self.assertEqual(rows_by_name(self.app)["sandbox"].value(), "off")

    def test_esc_on_its_card_keeps_and_the_turn_runs_on(self):
        self.card_up()
        press(self.sc, "escape")
        self.kept()
        self.assertEqual(self.stopped, [])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertTrue(self.sc.dialog.focused())

    def test_ctrl_c_on_it_keeps_and_the_turn_runs_on(self):
        self.card_up()
        press(self.sc, "c-c")
        self.kept()
        self.assertEqual(self.stopped, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_two_presses_raise_one_card(self):
        raised: list = []
        real = self.sc.ask_question

        def counted(q, *a, **k):
            # Slow to put the card up, which holds the window open
            # that the second press fell into by luck of the
            # scheduler.
            raised.append(q)
            time.sleep(0.1)
            return real(q, *a, **k)

        self.sc.ask_question = counted
        self.sc.busy = True
        self.set("sandbox")
        press(self.sc, "right", "right")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        press(self.sc, "escape")
        self.kept()
        time.sleep(0.3)
        self.assertIsNone(self.sc._ask)
        self.assertEqual(len(raised), 1)
        self.assertEqual(self.stopped, [])

    def test_the_footer_says_esc_keeps(self):
        from yvsai.ui import keymap

        self.card_up()
        shown = self.sc._footer_words(keymap.footer(self.sc.context()))
        esc = next(k for k in shown if k.key == "Esc")
        self.assertEqual(esc.what, "to keep it")
        self.sc._resolve_ask([([], "")])

    # The controls: a decision the turn waits on still stops it, with the
    # dialog open behind it and with the dialog's card under it.

    def approval_up(self) -> list:
        got: list = []
        t = threading.Thread(
            target=lambda: got.append(
                self.sc.ask_approval("rm -rf build", "", 5.0)
            ),
            daemon=True,
        )
        t.start()
        self.assertTrue(wait_for(lambda: self.sc._appr is not None))
        return got

    def test_an_approvals_esc_still_stops_the_turn(self):
        self.sc.busy = True
        self.set("sandbox")
        got = self.approval_up()
        press(self.sc, "escape")
        self.assertTrue(wait_for(lambda: got))
        self.assertEqual(self.stopped, [1])

    def test_the_models_question_still_stops_the_turn(self):
        from yvsai.core.ask import Option, Question

        self.sc.busy = True
        self.set("sandbox")
        got: list = []
        q = Question("which?", [Option("a", ""), Option("b", "")])
        threading.Thread(
            target=lambda: got.append(self.sc.ask_question([q], 5.0)),
            daemon=True,
        ).start()
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        press(self.sc, "escape")
        self.assertTrue(wait_for(lambda: got))
        self.assertEqual(self.stopped, [1])

    def test_an_approval_over_its_card_stops_and_keeps(self):
        self.card_up()
        got = self.approval_up()
        press(self.sc, "escape")
        self.assertTrue(wait_for(lambda: got))
        self.kept()
        self.assertEqual(self.stopped, [1])

    def test_the_mode_row_reads_the_session_not_the_file(self):
        from yvsai.tools import permissions

        a = permissions.approvals
        was = a.session_mode
        self.addCleanup(setattr, a, "session_mode", was)
        a.session_mode = "plan"
        self.app.settings["permission_mode"] = "yolo"
        self.assertEqual(
            rows_by_name(self.app)["permission_mode"].value(), "plan"
        )


class TheRowsAreGeneratedNotListed(unittest.TestCase):
    def test_a_server_row_never_runs_mid_turn(self):
        rows = rows_by_name(NS(settings={}))
        for name, row in rows.items():
            self.assertFalse(row.live, name)
        self.assertTrue(
            all(rows[p.name].note() for p in ALL.values() if p.kind == SERVER)
        )


if __name__ == "__main__":
    unittest.main()

"""The command dialog: typed rows, and the keyboard while it is open."""

from __future__ import annotations

import threading
import unittest

from yvsai.ui import dialog as D
from yvsai.ui import keymap

from tests.dialog_rig import Rig, press, wait_for


class _Dialog(Rig):
    # -- a dialog of every kind ---------------------------------------

    def spec(self, **kw) -> D.Spec:
        st = self.state

        def setline(key):
            def line(v):
                if isinstance(v, bool):
                    v = "on" if v else "off"
                if v == "":
                    v = '""'
                return f"/set {key} {v}"

            return line

        def number(text):
            v = float(text)
            if not 0.0 <= v <= 2.0:
                raise ValueError("temperature: maximum is 2.0")
            return v

        main = [
            D.Row(
                "hooks",
                "hooks",
                D.TOGGLE,
                help="run the commands hooks.json binds",
                get=lambda: st["hooks"],
                default=True,
                line=setline("hooks"),
            ),
            D.Row(
                "sandbox",
                "sandbox",
                D.CHOICE,
                help="the fence round shell commands",
                get=lambda: st["sandbox"],
                default="off",
                values=("off", "workspace", "readonly"),
                line=setline("sandbox"),
                confirm=lambda old, new: f"{old} → {new}: the fence moves",
            ),
            D.Row(
                "temperature",
                "temperature",
                D.NUMBER,
                help="randomness",
                get=lambda: st["temperature"],
                default=0.6,
                values=(0.2, 0.6, 1.0),
                line=setline("temperature"),
                check=number,
            ),
            D.Row(
                "sandbox_read",
                "sandbox_read",
                D.TEXT,
                get=lambda: st["sandbox_read"],
                default="",
                line=setline("sandbox_read"),
                check=str,
            ),
        ]
        picks = [
            D.Row(
                m,
                f"model {m}",
                D.PICK,
                get=lambda m=m: st["model"] == m,
                line=lambda _v, m=m: f"/model {m}",
            )
            for m in ("a", "b", "c")
        ]
        return D.Spec("set", [("main", main), ("models", picks)], **kw)

    def open(self, **kw):
        self.sc.dialog.open(self.spec(**kw))


class ItHoldsTheKeyboard(_Dialog):
    def test_opening_takes_it_and_the_context_says_so(self):
        self.open()
        self.assertTrue(self.sc.dialog.focused())
        self.assertIs(self.sc.context(), keymap.Ctx.DIALOG)

    def test_escape_closes_it_and_gives_it_back(self):
        self.sc.busy = True
        self.open()
        press(self.sc, "escape")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertFalse(self.sc.dialog.focused())
        self.assertIs(
            self.sc.app.layout.current_control, self.sc.input.control
        )
        # A view: the turn behind it runs on.
        self.assertEqual(self.stopped, [])

    def test_ctrl_c_closes_it_and_ctrl_d_does_not_quit(self):
        self.open()
        press(self.sc, "c-d")
        self.assertEqual(self.exited, [])
        self.assertTrue(self.sc.dialog.is_open)
        press(self.sc, "c-c")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.exited, [])

    def test_a_question_mark_is_filter_text(self):
        self.open()
        press(self.sc, "?")
        self.assertFalse(self.sc._help)
        self.assertEqual(self.sc.dialog.filter.text, "?")

    def test_enter_is_never_sent_as_a_message(self):
        self.open()
        press(self.sc, "hooks", "enter")
        self.assertNotIn("hooks", self.sent)

    def test_shift_tab_is_the_dialogs_not_the_mode_cycle(self):
        self.open()
        press(self.sc, "s-tab")
        self.assertEqual(self.cycled, [])
        self.assertEqual(self.sc.dialog.tab, 1)

    def test_shift_tab_does_not_cycle_the_mode_in_a_write_in_either(self):
        self.open()
        press(self.sc, "down", "down", "down", "enter")
        self.assertTrue(self.sc.dialog.writing())
        press(self.sc, "s-tab")
        self.assertEqual(self.cycled, [])

    def test_the_approval_letters_do_not_fire_while_typing(self):
        got = []
        self.open()
        self.sc._appr = {"command": "rm -rf build", "description": ""}
        self.sc._resolve_approval = got.append
        press(self.sc, "s")
        self.assertEqual(got, [])

    def test_nor_with_a_filter_or_a_write_in_holding_text(self):
        """The guard was "nothing typed", read off the composer: with `sand` in
        the dialog's filter, or a path half written, a card arriving mid-turn
        must not take the next `o`, `a` or `d`."""
        got = []
        self.open()
        press(self.sc, "sand")
        self.sc._appr = {"command": "rm -rf build", "description": ""}
        self.sc._resolve_approval = got.append
        press(self.sc, "o", "a", "d")
        self.assertEqual(got, [])
        self.sc._appr = None
        self.sc.dialog.filter.text = ""
        self.sc.dialog._land_on("sandbox_read")
        press(self.sc, "enter", "/opt")
        self.assertTrue(self.sc.dialog.writing())
        self.sc._appr = {"command": "rm -rf build", "description": ""}
        press(self.sc, "o", "a", "d")
        self.assertEqual(got, [])

    def test_ctrl_f_does_not_open_the_find_bar_over_it(self):
        self.open()
        press(self.sc, "c-f")
        self.assertFalse(self.sc.find.is_open)
        self.assertTrue(self.sc.dialog.focused())

    def test_opening_closes_the_find_bar(self):
        press(self.sc, "c-f")
        self.assertTrue(self.sc.find.is_open)
        self.open()
        self.assertFalse(self.sc.find.is_open)
        self.assertTrue(self.sc.dialog.focused())


class TheValues(_Dialog):
    def test_right_flips_a_toggle_into_the_line_a_person_types(self):
        self.open()
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/set hooks off"])

    def test_space_toggles_with_nothing_typed(self):
        self.open()
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/set hooks off"])

    def test_space_is_text_once_something_is_typed(self):
        self.open()
        press(self.sc, "sand", "space")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.sc.dialog.filter.text, "sand ")

    def test_left_and_right_step_a_choice(self):
        self.open(start="temperature")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/set temperature 1.0"])
        self.sent.clear()
        press(self.sc, "left")
        self.assertEqual(self.sent, ["/set temperature 0.2"])

    def test_a_value_written_in_joins_the_steps(self):
        self.state["temperature"] = 0.7
        self.open(start="temperature")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/set temperature 1.0"])

    def test_enter_opens_the_presets_and_marks_current_and_default(self):
        self.state["temperature"] = 1.0
        self.open(start="temperature")
        press(self.sc, "enter")
        rows = self.grid()
        self.assertIn("✓", self.row_with(rows, " 1.0"))
        self.assertIn("default", self.row_with(rows, " 0.6"))
        self.row_with(rows, "write a value…")
        press(self.sc, "up", "enter")
        self.assertEqual(self.sent, ["/set temperature 0.6"])
        self.assertIsNone(self.sc.dialog.sub)

    def test_a_write_in_is_checked_and_its_error_said_on_the_row(self):
        self.open(start="temperature")
        press(self.sc, "enter", "down", "down", "down", "enter")
        self.assertTrue(self.sc.dialog.writing())
        b = self.sc.dialog.entry
        b.text = ""
        press(self.sc, "3", "enter")
        self.assertEqual(self.sent, [])
        self.assertIn("maximum is 2.0", "\n".join(self.grid()))
        b.text = ""
        press(self.sc, "1.5", "enter")
        self.assertEqual(self.sent, ["/set temperature 1.5"])
        self.assertTrue(self.sc.dialog.focused())

    def test_left_and_right_move_the_cursor_in_a_write_in(self):
        self.open(start="sandbox_read")
        press(self.sc, "enter", "/etc", "left", "x")
        self.assertEqual(self.sc.dialog.entry.text, "/etxc")
        self.assertEqual(self.sent, [])

    def test_escape_leaves_a_write_in_and_then_the_dialog(self):
        """One step at a time (the picker design's ladder): what was typed,
        then the write-in, then the dialog."""
        self.open(start="sandbox_read")
        press(self.sc, "enter", "/etc", "escape")
        self.assertTrue(self.sc.dialog.writing())
        self.assertEqual(self.sc.dialog.entry.text, "")
        press(self.sc, "escape")
        self.assertTrue(self.sc.dialog.is_open)
        self.assertTrue(self.sc.dialog.focused())
        self.assertEqual(self.sent, [])
        press(self.sc, "escape")
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_pick_sends_its_line(self):
        self.open()
        press(self.sc, "tab", "down", "down", "enter")
        self.assertEqual(self.sent, ["/model c"])

    def test_typing_filters_across_every_tab(self):
        self.open()
        press(self.sc, "model c")
        rows = [r.key for r in self.sc.dialog.rows()]
        self.assertEqual(rows, ["c"])
        self.assertIn("1 of 7", "\n".join(self.grid()))

    def test_mid_turn_a_row_that_is_not_live_says_it_queued(self):
        spec = self.spec()
        for r in spec.tabs[0][1]:
            r.live = False
        self.sc.busy = True
        self.sc.dialog.open(spec)
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/set hooks off"])
        self.assertIn(D.QUEUED, "\n".join(self.grid()))


class ASafetyRowAsksFirst(_Dialog):
    def change_sandbox(self):
        self.open(start="sandbox")
        press(self.sc, "right")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])

    def answer(self, *keys):
        threads = set(threading.enumerate())
        press(self.sc, *keys)
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        for t in set(threading.enumerate()) - threads:
            t.join(2)

    def test_the_card_names_the_change_and_keep_is_highlighted(self):
        self.change_sandbox()
        q = self.sc._ask[0]
        self.assertIn("off → workspace", q.question)
        self.assertEqual(q.rows()[0].label, D.KEEP)
        text = "\n".join(self.grid())
        self.assertIn("off → workspace", text)

    def test_enter_on_the_highlight_changes_nothing(self):
        self.change_sandbox()
        self.answer("enter")
        self.assertTrue(wait_for(lambda: D.KEPT in "\n".join(self.grid())))
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.focused())

    def test_a_yes_sends_the_line(self):
        self.change_sandbox()
        self.answer("down", "enter")
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/set sandbox workspace"])
        self.assertTrue(self.sc.dialog.focused())

    def test_no_answer_changes_nothing(self):
        self.change_sandbox()
        self.sc._resolve_ask([([], "")])
        self.assertTrue(wait_for(lambda: D.KEPT in "\n".join(self.grid())))
        self.assertEqual(self.sent, [])


class ItFits(_Dialog):
    def check_frame(self, rows):
        self.assertFalse(any("too small" in r for r in rows), "\n".join(rows))
        for r in rows:
            if r.startswith("│"):
                self.assertEqual(r.rstrip()[-1], "│", r)

    def test_at_eighty_by_twenty_four(self):
        self.cols, self.rows = 80, 24
        self.open()
        rows = self.grid()
        self.check_frame(rows)
        self.row_with(rows, "┌╴set╶")
        tabs = self.row_with(rows, "models")
        self.assertIn("main", tabs)
        on = [t for st, t in self.sc.dialog._tabs_line() if "tab.on" in st]
        self.assertEqual([t.strip() for t in on], ["main"])

    def test_at_sixty_by_fourteen_with_a_card_up(self):
        self.cols, self.rows = 60, 14
        self.open(start="sandbox")
        press(self.sc, "right")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        rows = self.grid()
        self.check_frame(rows)
        self.row_with(rows, "off → workspace")
        self.sc._resolve_ask([([], "")])

    def test_long_values_crop_never_wrap(self):
        self.cols, self.rows = 60, 20
        self.state["sandbox_read"] = "/very/long/path " * 20
        self.open(start="sandbox_read")
        self.check_frame(self.grid())

    def test_current_and_default_are_shapes_and_words(self):
        self.state["temperature"] = 0.9
        self.open()
        rows = self.grid()
        self.assertNotIn("default", self.row_with(rows, "hooks"))
        self.assertIn("default: 0.6", self.row_with(rows, "temperature"))
        self.assertIn("● on", self.row_with(rows, "hooks"))


if __name__ == "__main__":
    unittest.main()

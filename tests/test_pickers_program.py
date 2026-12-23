"""The program's commands on the picker kit."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests import sandbox_home
from tests.dialog_rig import Rig, press
from yvsai import commands
from yvsai.ui import theme

commands.load()


class _Program(Rig):
    """A real screen, and an app beside it that holds it."""

    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-pickers-program-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.app = NS(
            t=theme.get("fool", "night"),
            theme=theme.get("fool", "night"),
            screen=self.sc,
            settings={},
            _no_dialog=False,
        )

    def run_cmd(self, name: str, arg: str = "") -> None:
        commands.get(name).handler(self.app, arg)

    @property
    def dlg(self):
        return self.sc.dialog

    def text(self) -> str:
        return "\n".join(self.grid())

    def land(self, key: str) -> None:
        self.dlg._land_on(key)

    def line(self, needle: str) -> str:
        """The dialog's line holding `needle`, never its top rule, where a
        title or a subtitle may say the same word."""
        rows = [r for r in self.grid() if r.startswith("│")]
        return self.row_with(rows, needle)

    def fits(self) -> None:
        """At 80 and 120 columns the dialog draws whole: no "too small", its
        key line inside the frame."""
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.cols = cols
                rows = self.grid()
                self.assertFalse(
                    [r for r in rows if "too small" in r.lower()],
                    "\n".join(rows),
                )
                self.row_with(rows, "to navigate")


class Help(_Program):
    def test_bare_opens_the_commands_grouped_as_the_palette_groups(self):
        from yvsai.ui import palette

        self.run_cmd("help")
        self.assertTrue(self.dlg.is_open)
        top = self.grid()
        self.row_with(top, "Commands")
        self.row_with(top, f"{len(commands.all_commands())} commands")
        self.row_with(top, "Search commands…")
        rows = self.dlg.rows()
        groups = []
        for r in rows:
            if r.group not in groups:
                groups.append(r.group)
        want = [w[:1].upper() + w[1:] for w in palette._ORDER]
        self.assertEqual(groups, [g for g in want if g in groups])
        self.assertEqual(len(rows), len(commands.all_commands()))

    def test_a_row_is_the_command_and_a_sentence(self):
        self.run_cmd("help")
        row = next(r for r in self.dlg.rows() if r.key == "skin")
        self.assertEqual(row.label, "/skin")
        said = row.said()
        self.assertTrue(said[0].isupper(), said)
        self.assertTrue(said.endswith("."), said)

    def test_search_reads_names_aliases_and_verbs(self):
        self.run_cmd("help")
        press(self.sc, "exit")
        self.assertEqual(self.dlg.current().key, "quit")
        press(self.sc, "escape", "reload")
        self.assertIn("skin", [r.key for r in self.dlg.rows()])

    def test_a_name_is_not_buried_under_a_summary_that_spells_it(self):
        self.run_cmd("help")
        press(self.sc, "skin")
        self.assertEqual(self.dlg.current().key, "skin")

    def test_enter_opens_its_page_with_its_verbs(self):
        self.run_cmd("help")
        self.land("skin")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 2)
        text = self.text()
        self.assertIn("Commands › /skin", text)
        self.assertIn("reload", text)
        self.assertIn("Run /skin", text)
        self.assertIn("Back", text)
        self.assertIn("Esc to go back", text)
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertEqual(self.dlg.current().key, "skin")

    def test_run_sends_the_typed_line_and_closes(self):
        self.run_cmd("help")
        self.land("context")
        press(self.sc, "enter")
        self.land("run")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/context"])
        self.assertFalse(self.dlg.is_open)

    def test_back_sends_nothing(self):
        self.run_cmd("help")
        self.land("context")
        press(self.sc, "enter")
        self.land("back")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.dlg.depth(), 1)

    def test_without_a_dialog_it_is_the_panel(self):
        self.app._no_dialog = True
        self.run_cmd("help")
        self.assertFalse(self.dlg.is_open)
        self.assertIsNotNone(self.sc._aside)

    def test_it_fits(self):
        self.run_cmd("help")
        self.fits()
        self.land("skin")
        press(self.sc, "enter")
        self.fits()

    def test_a_short_terminal_is_not_too_small(self):
        self.cols, self.rows = 60, 14
        self.run_cmd("help")
        rows = self.grid()
        self.assertFalse([r for r in rows if "too small" in r.lower()])


TERSE = """---
name: Terse
description: Short answers, result first.
---

Answer in one sentence.
"""


class OutputStyle(_Program):
    def setUp(self):
        super().setUp()
        from yvsai import paths
        from yvsai.store import output_styles

        d = paths.output_styles_dir()
        d.mkdir(parents=True)
        (d / "terse.md").write_text(TERSE)
        output_styles.reset()
        self.addCleanup(output_styles.reset)

    def test_bare_opens_a_list_with_a_check_on_the_one_in_force(self):
        self.run_cmd("output-style")
        rows = self.grid()
        self.row_with(rows, "Output style")
        # A short list on one tab draws no search box; a longer one
        # does.
        self.assertNotIn("⌕", "\n".join(rows))
        self.assertEqual(self.dlg.spec.placeholder, "Search styles…")
        self.assertIn("✓", self.line("default"))
        self.assertNotIn("✓", self.line("Terse"))
        self.row_with(rows, "Short answers, result first.")

    def test_the_check_follows_the_setting(self):
        self.app.settings["_output_style"] = "Terse"
        self.run_cmd("output-style")
        self.assertEqual(self.dlg.current().label, "Terse")
        self.assertIn("✓", self.line("Terse"))

    def test_enter_sends_the_typed_line_and_closes(self):
        self.run_cmd("output-style")
        self.land("terse")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/output-style Terse"])
        self.assertFalse(self.dlg.is_open)

    def test_default_is_its_own_line(self):
        self.app.settings["_output_style"] = "Terse"
        self.run_cmd("output-style")
        self.land("default")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/output-style default"])

    def test_without_a_dialog_it_is_the_panel_it_was(self):
        self.app._no_dialog = True
        self.run_cmd("output-style")
        self.assertFalse(self.dlg.is_open)
        self.assertIsNotNone(self.sc._aside)

    def test_it_fits(self):
        self.run_cmd("output-style")
        self.fits()


class Skin(_Program):
    def test_the_one_in_force_has_a_check(self):
        from yvsai.commands import system

        themes, rows, here = system._skin_rows(self.app)
        self.assertIn("✓", rows[here])
        self.assertEqual(sum("✓" in r for r in rows), 1)
        self.assertFalse(any("→" in r for r in rows))

    def test_it_keeps_its_live_preview(self):
        was = self.app.theme
        self.run_cmd("skin")
        self.assertTrue(self.dlg.is_open)
        press(self.sc, "down")
        self.assertNotEqual(self.app.theme.name, was.name)
        press(self.sc, "escape")
        self.assertIs(self.app.theme, was)

    def test_it_fits(self):
        self.run_cmd("skin")
        self.fits()


class Deferred(_Program):
    ENTRIES = [
        (time.time() - 60, "rm -rf build", "clean the build folder"),
        (time.time(), "git push", ""),
    ]

    def setUp(self):
        super().setUp()
        from yvsai.tools.permissions import approvals

        p = mock.patch.object(approvals, "deferred", list(self.ENTRIES))
        p.start()
        self.addCleanup(p.stop)

    def test_bare_opens_the_calls_nobody_answered(self):
        self.run_cmd("deferred")
        rows = self.grid()
        self.row_with(rows, "Deferred")
        self.row_with(rows, "rm -rf build")
        self.row_with(rows, "git push")

    def test_a_call_opens_its_page_and_runs_nothing(self):
        self.run_cmd("deferred")
        self.land("d1")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 2)
        text = self.text()
        self.assertIn("clean the build folder", text)
        self.assertIn("did not run", text)
        self.assertEqual(
            [r.key for r in self.dlg.rows()],
            ["back"],
            "a deferred call is never run from here",
        )
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.dlg.depth(), 1)

    def test_forget_is_the_typed_clear_and_closes(self):
        self.run_cmd("deferred")
        self.land("clear")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/deferred clear"])
        self.assertFalse(self.dlg.is_open)

    def test_nothing_deferred_says_so_and_opens_nothing(self):
        from yvsai.tools.permissions import approvals

        with mock.patch.object(approvals, "deferred", []):
            self.run_cmd("deferred")
        self.assertFalse(self.dlg.is_open)

    def test_without_a_dialog_it_is_the_panel(self):
        self.app._no_dialog = True
        self.run_cmd("deferred")
        self.assertFalse(self.dlg.is_open)
        self.assertIsNotNone(self.sc._aside)

    def test_it_fits(self):
        self.run_cmd("deferred")
        self.fits()
        self.land("d1")
        press(self.sc, "enter")
        self.fits()


class Deps(_Program):
    def setUp(self):
        super().setUp()
        from yvsai.core import deps as D

        self.gone = [
            D.Need(
                "bubblewrap",
                "the sandbox's own namespace",
                probes=("bwrap",),
                packages=("bubblewrap",),
            ),
            D.Need(
                "openpyxl",
                "the spreadsheet skill",
                kind=D.PIP,
                imports=("openpyxl",),
                packages=("openpyxl",),
            ),
        ]
        p = mock.patch.object(D, "missing", lambda *a, **k: list(self.gone))
        p.start()
        self.addCleanup(p.stop)

    def test_bare_opens_what_is_missing(self):
        self.run_cmd("deps")
        rows = self.grid()
        self.row_with(rows, "Missing helpers")
        self.row_with(rows, "bubblewrap")
        self.row_with(rows, "openpyxl")

    def test_a_helper_opens_its_page(self):
        self.run_cmd("deps")
        self.land("bubblewrap")
        press(self.sc, "enter")
        text = self.text()
        self.assertIn("Missing helpers › bubblewrap", text)
        self.row_with(self.grid(), "For")
        self.assertIn("the sandbox's own namespace", text)
        self.assertNotIn("Without it", text)
        self.assertIn("Install what is missing", text)

    def test_a_helper_only_a_person_fixes_says_how(self):
        from yvsai.core import deps as D

        self.gone = [
            D.Need(
                "linger",
                "a timer fires while you are logged out",
                kind=D.SYS,
                note="loginctl enable-linger $USER",
            )
        ]
        self.run_cmd("deps")
        self.assertNotIn("install", [r.key for r in self.dlg.rows()])
        press(self.sc, "enter")
        self.assertIn("By hand: loginctl enable-linger $USER", self.text())
        self.assertEqual([r.key for r in self.dlg.rows()], ["back"])

    def test_install_is_the_typed_line_and_closes(self):
        self.run_cmd("deps")
        self.land("install")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/deps install"])
        self.assertFalse(self.dlg.is_open)

    def test_nothing_missing_says_so_and_opens_nothing(self):
        self.gone = []
        self.run_cmd("deps")
        self.assertFalse(self.dlg.is_open)

    def test_without_a_dialog_it_is_the_table(self):
        self.app._no_dialog = True
        self.run_cmd("deps")
        self.assertFalse(self.dlg.is_open)
        self.assertIsNotNone(self.sc._aside)

    def test_it_fits(self):
        self.run_cmd("deps")
        self.fits()


class Doctor(_Program):
    def setUp(self):
        super().setUp()
        from yvsai.core import doctor
        from yvsai.core.doctor import Finding

        self.found = [
            Finding("install", "ok", "yvsai 0.3.6", code="version"),
            Finding(
                "providers",
                "fail",
                "the key for alpha was refused",
                detail="HTTP 401 from the endpoint",
                route="program",
                fix="/provider key alpha",
                code="provider-key-refused",
            ),
            Finding(
                "system",
                "warn",
                "the sandbox cannot fence here",
                route="none",
                fix="install bubblewrap",
                code="sandbox-missing",
            ),
        ]
        by: dict[str, list] = {}
        for f in self.found:
            by.setdefault(f.area, []).append(f)
        checks = {a: (lambda q, n, a=a: by[a]) for a in by}
        p = mock.patch.dict(doctor._CHECKS, checks, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.attached = {}
        self.app._attach = lambda line, source, payload: self.attached.update(
            {line: (source, payload)}
        )

    def test_bare_opens_the_findings_by_area(self):
        self.run_cmd("doctor")
        rows = self.grid()
        self.row_with(rows, "Doctor")
        self.row_with(rows, "1 problem found, 1 warning")
        for area in ("Install", "Providers", "System"):
            self.row_with(rows, area)
        self.assertNotIn("Extensions", "\n".join(rows))
        # It opens on the first problem, not on what is fine.
        self.assertIn("refused", self.dlg.current().label)

    def test_a_finding_opens_its_page_with_its_fix(self):
        self.run_cmd("doctor")
        press(self.sc, "enter")
        text = self.text()
        self.assertIn("/provider key alpha", text)
        self.assertIn("HTTP 401 from the endpoint", text)
        self.land("fix")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/provider key alpha"])
        self.assertFalse(self.dlg.is_open)

    def test_a_fix_that_is_not_a_command_is_not_run(self):
        self.run_cmd("doctor")
        row = next(r for r in self.dlg.rows() if "fence" in r.label)
        self.land(row.key)
        press(self.sc, "enter")
        self.assertIn("install bubblewrap", self.text())
        self.assertNotIn("fix", [r.key for r in self.dlg.rows()])
        self.assertEqual(self.sent, [])

    def test_the_rest_goes_to_the_model(self):
        from yvsai.commands import doctor as D

        self.run_cmd("doctor")
        self.land("handoff")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [D.ASK])
        source, report = self.attached[D.ASK]
        self.assertEqual(source, "doctor")
        self.assertIn("the key for alpha was refused", report)
        self.assertFalse(self.dlg.is_open)

    def test_nothing_is_handed_on_before_enter(self):
        self.run_cmd("doctor")
        self.assertEqual(self.attached, {})

    def test_save_is_the_typed_line(self):
        self.run_cmd("doctor")
        self.land("save")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/doctor save"])

    def test_without_a_dialog_it_is_the_panel(self):
        self.app._no_dialog = True
        self.run_cmd("doctor")
        self.assertFalse(self.dlg.is_open)
        self.assertIsNotNone(self.sc._aside)

    def test_it_fits(self):
        self.run_cmd("doctor")
        self.fits()
        press(self.sc, "enter")
        self.fits()


class Telemetry(_Program):
    def setUp(self):
        super().setUp()
        from yvsai.commands import telemetry as T
        from yvsai.core import telemetry

        self.level = "all"
        self.asked = 0

        def status():
            self.asked += 1
            return {
                "level": self.level,
                "shown": True,
                "off_by_env": False,
                "id": "a1b2c3d4",
                "today": {"tools": 41, "commands": 2},
                "last_batch": None,
                "failures_today": 0,
            }

        p = mock.patch.object(telemetry, "status", status)
        p.start()
        self.addCleanup(p.stop)
        self.copies = []
        p = mock.patch.object(T, "_copies", lambda: list(self.copies))
        p.start()
        self.addCleanup(p.stop)

    def test_bare_opens_the_level_and_the_acts(self):
        self.run_cmd("telemetry")
        rows = self.grid()
        self.row_with(rows, "Telemetry")
        self.assertIn("✓", self.line("Counts and failures"))
        self.assertNotIn("✓", self.line("Failures only"))
        self.row_with(rows, "Forget everything sent")

    def test_a_level_is_the_typed_line_and_stays_open(self):
        self.run_cmd("telemetry")
        for key, line in (
            ("failures", "/telemetry failures"),
            ("off", "/telemetry off"),
            ("on", "/telemetry on"),
        ):
            self.sent.clear()
            self.land(key)
            press(self.sc, "enter")
            self.assertEqual(self.sent, [line])
            self.assertTrue(self.dlg.is_open)

    def test_the_check_reads_the_level_in_force(self):
        self.level = "failures"
        self.app.settings["telemetry"] = "failures"
        self.run_cmd("telemetry")
        self.assertIn("✓", self.line("Failures only"))
        self.assertIn("sending failures only", self.text())

    def test_a_frame_reads_no_counts(self):
        self.run_cmd("telemetry")
        self.grid()
        asked = self.asked
        self.grid()
        press(self.sc, "down")
        self.grid()
        self.assertEqual(self.asked, asked)

    def test_what_was_counted_is_a_page(self):
        self.run_cmd("telemetry")
        self.land("status")
        press(self.sc, "enter")
        text = self.text()
        self.assertIn("a1b2c3d4", text)
        self.assertIn("tools 41", text)

    def test_a_copy_opens_as_its_typed_line(self):
        self.copies = [
            Path(f"/nowhere/{time.time_ns()}-usage.json"),
            Path(f"/nowhere/{time.time_ns() - 1}-failure.json"),
        ]
        self.run_cmd("telemetry")
        self.land("sent")
        press(self.sc, "enter")
        self.land("copy2")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/telemetry sent 2"])
        self.assertFalse(self.dlg.is_open)

    def test_forget_is_the_typed_line_whose_card_asks(self):
        self.run_cmd("telemetry")
        self.land("forget")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/telemetry forget"])
        self.assertIn("forget", commands.get("telemetry").confirm)
        self.assertFalse(self.dlg.is_open)

    def test_without_a_dialog_it_is_the_status_panel(self):
        self.app._no_dialog = True
        self.run_cmd("telemetry")
        self.assertFalse(self.dlg.is_open)
        self.assertIsNotNone(self.sc._aside)

    def test_it_fits(self):
        self.run_cmd("telemetry")
        self.fits()


class Update(_Program):
    def setUp(self):
        super().setUp()
        from yvsai.core import update

        def nobody(*a, **k):
            raise AssertionError("opening the dialog asked npm")

        p = mock.patch.object(update, "run", nobody)
        p.start()
        self.addCleanup(p.stop)

    def test_bare_opens_the_page_and_asks_nobody(self):
        from yvsai import __version__

        self.run_cmd("update")
        rows = self.grid()
        self.row_with(rows, "Update")
        self.row_with(rows, __version__)
        self.row_with(rows, "Check now")
        self.row_with(rows, "Install the newest")

    def test_check_and_install_are_typed_lines(self):
        self.run_cmd("update")
        self.land("check")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/update check"])
        self.run_cmd("update")
        self.land("install")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/update check", "/update install"])

    def test_how_it_checks_is_the_setting(self):
        self.run_cmd("update")
        self.land("updates")
        press(self.sc, "right")
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith("/set updates "))

    def test_an_install_waiting_for_a_restart_is_said(self):
        from yvsai import paths

        p = paths.update_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('{"installed": "99.0.0"}')
        self.run_cmd("update")
        self.assertIn("99.0.0", self.text())

    def test_the_search_box_names_what_it_searches(self):
        # A bare "Search…" names nothing.
        self.run_cmd("update")
        self.assertEqual(self.dlg.spec.placeholder, "Search updates…")

    def test_it_fits(self):
        self.run_cmd("update")
        self.fits()


class UpdateInstallTyped(unittest.TestCase):
    """`/update install` is what bare `/update` did: bare opens the page now
    where there is one to open."""

    def test_install_installs_on_a_thread(self):
        import threading

        from yvsai.core import update
        from yvsai.ui import render

        told = []
        done = threading.Event()
        app = NS(t=None)
        app._tell_update = lambda out, asked=False: (
            told.append((out, asked)),
            done.set(),
        )
        calls = []

        def run(mode, have, **kw):
            calls.append(mode)
            if mode == "auto":
                return update.Outcome("installed", "9.9.9")
            return update.Outcome("available", "9.9.9", "npm i -g yvsagent")

        with (
            mock.patch.object(update, "run", run),
            mock.patch.object(render, "notice_row", lambda *a, **k: None),
        ):
            commands.get("update").handler(app, "install")
            done.wait(5)
        self.assertEqual(calls, ["notify", "auto"])
        self.assertEqual(told, [(update.Outcome("installed", "9.9.9"), True)])

    def test_install_is_a_verb(self):
        self.assertIn("install", commands.get("update").verbs)


class TheDialogs(unittest.TestCase):
    def test_each_bare_form_opens_a_dialog(self):
        for name in (
            "help",
            "output-style",
            "deferred",
            "deps",
            "doctor",
            "telemetry",
            "update",
        ):
            with self.subTest(name):
                self.assertTrue(commands.opens_dialog(f"/{name}"))

    def test_the_one_press_commands_stay(self):
        for name in ("open", "quit"):
            with self.subTest(name):
                self.assertFalse(commands.get(name).dialog)

    def test_a_typed_form_opens_nothing(self):
        for line in (
            "/help skin",
            "/output-style terse",
            "/deferred clear",
            "/deps install",
            "/doctor save",
            "/telemetry off",
            "/update check",
        ):
            with self.subTest(line):
                self.assertFalse(commands.opens_dialog(line))


if __name__ == "__main__":
    unittest.main()

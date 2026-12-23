"""The doctor's one set of checks, and the three things every reader of it
asks: what was found, the report a bug report attaches, and which of it is this
program's own bug.
"""

from __future__ import annotations

import getpass
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tests import sandbox_home  # noqa: E402

from yvsai import paths  # noqa: E402
from yvsai.core import doctor  # noqa: E402
from yvsai.core.doctor import Finding  # noqa: E402


def _area(*found):
    return lambda quick, network: list(found)


class TheFinding(unittest.TestCase):
    def test_its_fields_and_their_defaults(self):
        f = Finding("install", "warn", "ripgrep is missing")
        self.assertEqual(f.route, "none")
        self.assertEqual(f.fix, "")
        self.assertEqual(f.detail, "")
        self.assertFalse(f.bug)
        self.assertTrue(f.code)

    def test_a_level_area_or_route_it_does_not_know_is_refused(self):
        with self.assertRaises(ValueError):
            Finding("install", "bad", "x")
        with self.assertRaises(ValueError):
            Finding("nowhere", "ok", "x")
        with self.assertRaises(ValueError):
            Finding("install", "ok", "x", route="somewhere")

    def test_a_code_is_short_and_plain_for_telemetry(self):
        # The telemetry door keys a failure on `doctor <area>:<code>`,
        # so a code is one plain word and never the text, which names
        # this machine.
        f = Finding("system", "fail", "a long sentence about /home/x")
        self.assertRegex(f.code, r"^[a-z0-9][a-z0-9_.-]{0,39}$")
        with self.assertRaises(ValueError):
            Finding("system", "fail", "x", code="Not A Code")

    def test_no_fix_that_moves_a_safety_setting_runs_on_a_press(self):
        from yvsai.commands.config import SAFETY

        lines = [f"/set {n} x" for n in sorted(SAFETY)]
        lines += ["/mode yolo", "/yolo", "/yolo on", "/SET Sandbox off"]
        for line in lines:
            with self.subTest(line=line):
                f = Finding("system", "fail", "x", route="program", fix=line)
                self.assertEqual((f.route, f.fix), ("none", line))
                self.assertFalse(f.runnable)
        for line in ("/set ctx 8192", "/model", "/settings", "/yolox"):
            with self.subTest(line=line):
                f = Finding("system", "fail", "x", route="program", fix=line)
                self.assertTrue(f.runnable)


class Run(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-doctor-run-"))
        sandbox_home(self, home)
        self.told = []
        p = mock.patch.object(doctor, "_tell_program_bug", self.told.append)
        p.start()
        self.addCleanup(p.stop)
        doctor._BUGS_THIS_PROCESS.clear()
        self.addCleanup(doctor._BUGS_THIS_PROCESS.clear)

    def test_a_bug_is_told_once_a_day_whatever_runs_again(self):
        bug = Finding(
            "install", "fail", "a piece is missing", code="vendor-missing"
        )
        bug.bug = True
        for _ in range(3):
            self.run_with(install=_area(bug))
        self.assertEqual([f.code for f in self.told], ["vendor-missing"])
        doctor._BUGS_THIS_PROCESS.clear()
        self.run_with(install=_area(bug))
        self.assertEqual(len(self.told), 1)
        # A day on, it is news again.
        stamps = paths.doctor_dir() / "bugs-told.json"
        data = json.loads(stamps.read_text())
        data = {k: v - 90_000 for k, v in data.items()}
        stamps.write_text(json.dumps(data))
        doctor._BUGS_THIS_PROCESS.clear()
        self.run_with(install=_area(bug))
        self.assertEqual(len(self.told), 2)

    def test_nobody_listening_is_nobody_told(self):
        # The shell door and a child hold the no-op hook
        bug = Finding("install", "fail", "x", code="vendor-missing", bug=True)
        stamps = paths.doctor_dir() / "bugs-told.json"
        with mock.patch.object(doctor, "_tell_program_bug", doctor._NO_HOOK):
            self.run_with(install=_area(bug))
        self.assertFalse(stamps.exists())
        self.run_with(install=_area(bug))
        self.assertEqual(len(self.told), 1)
        self.assertTrue(stamps.exists())

    def test_a_hook_that_raised_told_nobody(self):
        bug = Finding("install", "fail", "x", code="vendor-missing", bug=True)

        def down(_f):
            raise OSError("no network")

        with mock.patch.object(doctor, "_tell_program_bug", down):
            self.run_with(install=_area(bug))
        self.run_with(install=_area(bug))
        self.assertEqual(len(self.told), 1, "told once it could be")

    def test_a_stamp_file_of_any_other_shape_silences_nothing(self):
        bug = Finding("install", "fail", "x", code="vendor-missing", bug=True)
        stamps = paths.doctor_dir() / "bugs-told.json"
        stamps.parent.mkdir(parents=True, exist_ok=True)
        for text in ("[1]", '{"install:vendor-missing": 1e400}', "nope"):
            with self.subTest(text=text):
                stamps.write_text(text)
                doctor._BUGS_THIS_PROCESS.clear()
                self.told.clear()
                self.run_with(install=_area(bug))
                self.assertEqual(len(self.told), 1)

    def test_what_is_told_is_redacted(self):
        home = str(Path.home())
        bug = Finding(
            "install",
            "fail",
            f"cannot read {home}/.yvsai/bin/llama",
            detail="from 10.20.30.40 with sk-" + "a" * 40,
            code="vendor-missing",
            bug=True,
        )
        got = self.run_with(install=_area(bug))
        (told,) = self.told
        self.assertNotIn(home, told.text)
        self.assertIn("~/.yvsai/bin/llama", told.text)
        self.assertNotIn("10.20.30.40", told.detail)
        self.assertNotIn("a" * 40, told.detail)
        self.assertIn(home, got[0].text)

    def run_with(self, **areas):
        with mock.patch.dict(doctor._CHECKS, areas, clear=True):
            return doctor.run()

    def test_areas_come_back_in_their_order(self):
        got = self.run_with(
            system=_area(Finding("system", "ok", "s")),
            install=_area(Finding("install", "ok", "i")),
        )
        self.assertEqual([f.area for f in got], ["install", "system"])

    def test_only_the_areas_asked_for_run(self):
        with mock.patch.dict(
            doctor._CHECKS,
            {
                "install": _area(Finding("install", "ok", "i")),
                "system": _area(Finding("system", "ok", "s")),
            },
            clear=True,
        ):
            got = doctor.run(areas=["system"])
        self.assertEqual([f.text for f in got], ["s"])

    def test_an_unknown_area_is_refused(self):
        with self.assertRaises(ValueError):
            doctor.run(areas=["elsewhere"])

    def test_quick_and_network_reach_the_checks(self):
        seen = []
        with mock.patch.dict(
            doctor._CHECKS,
            {"install": lambda quick, network: seen.append((quick, network))},
            clear=True,
        ):
            doctor.run(quick=True, network=False)
        self.assertEqual(seen, [(True, False)])

    def test_a_check_that_raises_is_a_finding_and_a_bug(self):
        def broken(quick, network):
            raise KeyError("nope")

        got = self.run_with(
            install=broken, system=_area(Finding("system", "ok", "s"))
        )
        self.assertEqual(len(got), 2, "one broken area costs that area")
        f = got[0]
        self.assertEqual(
            (f.area, f.level, f.route), ("install", "warn", "update")
        )
        self.assertTrue(f.bug)
        self.assertIn("KeyError", f.detail)
        self.assertNotIn("KeyError", f.text, "the text is the program's")
        self.assertEqual(self.told, [f])

    def test_each_bug_is_told_once_and_nothing_else_is(self):
        bug = Finding("system", "fail", "b", route="update", bug=True)
        ok = Finding("system", "ok", "fine")
        self.run_with(system=_area(bug, ok))
        self.assertEqual(self.told, [bug])

    def test_a_failure_read_back_from_the_trace_is_not_told_again(self):
        seen = Finding("system", "fail", "worker error", route="update")
        self.run_with(system=_area(seen))
        self.assertEqual(self.told, [])

    def test_the_hook_is_looked_up_when_it_is_called(self):
        # The integrator rebinds `doctor._tell_program_bug` to
        # telemetry; a reference taken at import would never see it.
        bug = Finding("system", "fail", "b", route="update", bug=True)
        other = []
        with mock.patch.object(doctor, "_tell_program_bug", other.append):
            self.run_with(system=_area(bug))
        self.assertEqual(other, [bug])

    def test_a_hook_that_raises_costs_nothing(self):
        bug = Finding("system", "fail", "b", route="update", bug=True)

        def boom(_f):
            raise RuntimeError("telemetry down")

        with mock.patch.object(doctor, "_tell_program_bug", boom):
            got = self.run_with(system=_area(bug))
        self.assertEqual(got, [bug])


class TheHookIsTelemetrys(unittest.TestCase):
    """`_tell_program_bug` hands a finding to `telemetry.program_bug`, which
    decides by its own level whether it goes and sends the finding's sentence
    and code, never its detail."""

    def test_a_bug_reaches_telemetry(self):
        from yvsai.core import telemetry

        bug = Finding("install", "fail", "b", route="update", bug=True)
        got = []
        with mock.patch.object(telemetry, "program_bug", got.append):
            doctor._tell_program_bug(bug)
        self.assertEqual(got, [bug])


class Summary(unittest.TestCase):
    def test_all_passed(self):
        self.assertEqual(
            doctor.summary([Finding("install", "ok", "a")]),
            "All checks passed",
        )

    def test_problems_and_warnings_are_counted_apart(self):
        found = [
            Finding("install", "fail", "a"),
            Finding("install", "fail", "b"),
            Finding("install", "warn", "c"),
        ]
        self.assertEqual(doctor.summary(found), "2 problems found, 1 warning")
        self.assertEqual(
            doctor.summary([Finding("install", "fail", "a")]),
            "1 problem found",
        )
        self.assertEqual(
            doctor.summary([Finding("install", "warn", "a")]),
            "No problems found, 1 warning",
        )


class Report(unittest.TestCase):
    def test_grouped_by_area_with_marks_fix_and_count(self):
        found = [
            Finding("install", "ok", "yvsai 9.9.9"),
            Finding(
                "providers",
                "fail",
                "alpha refused its API key",
                route="program",
                fix="/provider key alpha",
            ),
        ]
        text = doctor.report(found)
        lines = text.splitlines()
        self.assertIn("install", lines)
        self.assertIn("providers", lines)
        self.assertIn("  ✓ yvsai 9.9.9", lines)
        self.assertIn("  ✗ alpha refused its API key", lines)
        self.assertIn("      fix: /provider key alpha", lines)
        self.assertEqual(lines[-1], "1 problem found")

    def test_detail_only_when_verbose(self):
        f = Finding("system", "warn", "x", detail="line one\nline two")
        self.assertNotIn("line one", doctor.report([f]))
        verbose = doctor.report([f], verbose=True)
        self.assertIn("      line one", verbose)
        self.assertIn("      line two", verbose)

    def test_a_key_a_home_path_an_email_and_the_login_never_appear(self):
        home = str(Path.home())
        key = "sk-" + "a1B2c3D4e5F6g7H8i9J0" * 2
        f = Finding(
            "system",
            "fail",
            "x",
            detail=f"{home}/projects/a.py failed for sam@example.org with {key}",
        )
        text = doctor.report([f], verbose=True)
        self.assertNotIn(key, text)
        self.assertNotIn(home + "/", text)
        self.assertNotIn("sam@example.org", text)
        user = getpass.getuser()
        if user not in ("root", "user") and len(user) > 2:
            self.assertNotRegex(text, rf"(?<![\w-]){user}(?![\w-])")

    def test_with_no_findings_given_it_runs_quick(self):
        seen = []

        def area(quick, network):
            seen.append(quick)
            return [Finding("install", "ok", "fine")]

        with mock.patch.dict(doctor._CHECKS, {"install": area}, clear=True):
            text = doctor.report()
        self.assertEqual(seen, [True])
        self.assertIn("fine", text)

    def test_the_head_names_the_version_and_machine(self):
        from yvsai import __version__

        head = doctor.report([Finding("install", "ok", "a")]).splitlines()[0]
        self.assertIn(__version__, head)
        self.assertIn("yvsai doctor", head)

    def test_ascii_marks(self):
        found = [
            Finding("install", "ok", "a"),
            Finding("install", "warn", "b"),
            Finding("install", "fail", "c"),
        ]
        lines = doctor.lines(found, ascii=True)
        self.assertIn("  + a", lines)
        self.assertIn("  ! b", lines)
        self.assertIn("  x c", lines)


class TheSavedReport(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        sandbox_home(self, self.home)

    def test_it_is_written_under_the_home_redacted(self):
        key = "sk-" + "Z9y8X7w6V5u4T3s2R1q0" * 2
        f = Finding("system", "fail", "x", detail=f"boom {key}", bug=True)
        path = doctor.save_report([f])
        self.assertEqual(path.parent, self.home / "doctor")
        text = path.read_text()
        self.assertIn("boom", text)
        self.assertNotIn(key, text)
        self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_a_link_where_the_report_goes_is_never_followed(self):
        # A link at the report's name would have the report written
        # over whatever it points at (the doctor's review); so would a
        # second name for another file.
        outside = Path(tempfile.mkdtemp()) / "bashrc"
        outside.write_text("keep me\n")
        d = self.home / "doctor"
        d.mkdir()
        (d / "report-s1.txt").symlink_to(outside)
        os.link(outside, d / "report-s2.txt")
        f = Finding("system", "fail", "x", bug=True)
        for stamp in ("s1", "s2"):
            with self.subTest(stamp=stamp):
                path = doctor.save_report([f], stamp=stamp)
                self.assertFalse(path.is_symlink())
                self.assertIn("x", path.read_text())
                self.assertEqual(outside.read_text(), "keep me\n")

    def test_a_folder_that_is_a_link_is_refused(self):
        elsewhere = Path(tempfile.mkdtemp())
        (self.home / "doctor").symlink_to(elsewhere)
        f = Finding("system", "fail", "x", bug=True)
        with self.assertRaises(OSError):
            doctor.save_report([f], stamp="s3")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_old_reports_are_pruned(self):
        f = Finding("system", "fail", "x", bug=True)
        for i in range(doctor.REPORTS_KEPT + 5):
            p = doctor.save_report([f], stamp=f"2026{i:04d}")
        kept = sorted((self.home / "doctor").glob("report-*.txt"))
        self.assertEqual(len(kept), doctor.REPORTS_KEPT)
        self.assertIn(p, kept)


class AsJson(unittest.TestCase):
    def test_redacted_and_complete(self):
        home = str(Path.home())
        f = Finding("system", "fail", "x", detail=f"{home}/a", fix="/deps")
        data = json.loads(doctor.as_json([f]))
        self.assertEqual(data["problems"], 1)
        self.assertEqual(data["findings"][0]["fix"], "/deps")
        self.assertNotIn(home + "/", json.dumps(data))
        self.assertIn("version", data)


if __name__ == "__main__":
    unittest.main()

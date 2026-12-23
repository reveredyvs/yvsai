"""The doctor's two doors in the app: `/doctor`'s panel and its picks, and the
model's `doctor` tool.
"""

from __future__ import annotations

import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import sandbox_home  # noqa: E402
from yvsai import paths  # noqa: E402
from yvsai.core import doctor  # noqa: E402
from yvsai.core.doctor import Finding  # noqa: E402

FOUND = [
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


def _checks(found):
    by: dict[str, list] = {}
    for f in found:
        by.setdefault(f.area, []).append(f)
    return {a: (lambda q, n, a=a: by[a]) for a in by}


class _Screen:
    def __init__(self):
        self.sent: list[str] = []
        self.panel = None

    def on_submit(self, line):
        self.sent.append(line)

    def show_aside(self, title, text, **kw):
        self.panel = {**kw, "title": title, "lines": text.split("\n")}
        return self.panel


class _Case(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-doctor-doors-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        render.set_sink(self.buf)
        self.addCleanup(render.set_sink, None)
        self.t = theme.get(theme.DEFAULT)
        p = mock.patch.dict(doctor._CHECKS, _checks(FOUND), clear=True)
        p.start()
        self.addCleanup(p.stop)

    def app(self):
        app = SimpleNamespace(t=self.t, screen=_Screen(), attached={})
        app._attach = lambda line, source, payload: app.attached.__setitem__(
            line, (source, payload)
        )
        return app


class ThePanel(_Case):
    def open(self, arg=""):
        from yvsai.commands.doctor import cmd_doctor

        app = self.app()
        cmd_doctor(app, arg)
        return app, app.screen.panel

    def row(self, panel, text):
        return next(i for i, r in enumerate(panel["lines"]) if text in r)

    def test_grouped_by_area_with_marks_and_fixes(self):
        _, panel = self.open()
        rows = panel["lines"]
        self.assertEqual(panel["title"], "doctor")
        self.assertIn("pick", panel)
        for area in ("install", "providers", "system"):
            self.assertIn(area, rows)
        self.assertNotIn(
            "extensions", rows, "an area with nothing is left out"
        )
        self.assertIn("  ✓ yvsai 0.3.6", rows)
        self.assertIn(
            "  ✗ the key for alpha was refused  → /provider key alpha", rows
        )
        self.assertIn("1 problem found, 1 warning", rows)

    def test_detail_only_verbose(self):
        _, quiet = self.open()
        _, loud = self.open("verbose")
        self.assertNotIn("HTTP 401", "\n".join(quiet["lines"]))
        self.assertIn("      HTTP 401 from the endpoint", loud["lines"])

    def test_a_program_fix_runs_as_the_typed_line(self):
        app, panel = self.open()
        panel["pick"](self.row(panel, "was refused"))
        self.assertEqual(app.screen.sent, ["/provider key alpha"])

    def test_a_fix_that_is_not_a_command_is_not_run(self):
        app, panel = self.open()
        panel["pick"](self.row(panel, "cannot fence"))
        panel["pick"](self.row(panel, "providers"))
        panel["pick"](self.row(panel, "yvsai 0.3.6"))
        self.assertEqual(app.screen.sent, [])

    def test_the_rest_goes_to_the_model(self):
        from yvsai.commands import doctor as D

        app, panel = self.open()
        panel["pick"](self.row(panel, D.HAND_OFF))
        (line,) = app.screen.sent
        # The line is the ask alone; the report rides beside it as
        # data, never inside the user's words (the doctor's review).
        self.assertEqual(line, D.ASK)
        self.assertNotIn("alpha", line)
        source, report = app.attached[line]
        self.assertEqual(source, "doctor")
        self.assertIn("the key for alpha was refused", report)
        self.assertNotIn("HTTP 401", report, "never a finding's detail")

    def test_through_the_yvsai_skill_where_there_is_one(self):
        from yvsai.commands import doctor as D
        from yvsai.store import skills

        with mock.patch.object(skills.index, "typed", return_value="yvsai"):
            app, panel = self.open()
            panel["pick"](self.row(panel, D.HAND_OFF))
        (line,) = app.screen.sent
        self.assertTrue(line.startswith(f"/yvsai {D.ASK}"))

    def test_no_hand_off_with_nothing_wrong(self):
        from yvsai.commands import doctor as D

        with mock.patch.dict(doctor._CHECKS, _checks(FOUND[:1]), clear=True):
            _, panel = self.open()
        self.assertFalse(any(D.HAND_OFF in r for r in panel["lines"]))
        self.assertIn("All checks passed", panel["lines"])

    def test_save_writes_the_report_and_sends_nothing(self):
        app, panel = self.open("save")
        self.assertIsNone(panel)
        (saved,) = list(paths.doctor_dir().glob("report-*.txt"))
        self.assertIn("the key for alpha was refused", saved.read_text())
        said = self.buf.getvalue()
        self.assertIn("~/.yvsai/doctor/report-", said)
        self.assertNotIn(str(self.home), said)
        self.assertEqual(app.screen.sent, [])

    def test_a_save_that_is_refused_says_so(self):
        elsewhere = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, elsewhere, True)
        paths.doctor_dir().symlink_to(elsewhere)
        self.open("save")
        self.assertIn("not saved", self.buf.getvalue())
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_with_no_screen_it_prints(self):
        from yvsai.commands.doctor import cmd_doctor

        cmd_doctor(SimpleNamespace(t=self.t, screen=None), "")
        self.assertIn("the key for alpha was refused", self.buf.getvalue())


class TheCommand(unittest.TestCase):
    def test_registered_with_its_verbs(self):
        import yvsai.commands as C

        C.load()
        cmd = C.get("doctor")
        self.assertIsNotNone(cmd)
        self.assertEqual(set(cmd.verbs), {"verbose", "save"})
        self.assertTrue(cmd.view)
        self.assertTrue(cmd.live)
        # `-v` is the shell's spelling, handed over as the verb.
        self.assertEqual(C.resolve(cmd, "-v")[0], "verbose")


class TheTool(_Case):
    def tool(self):
        from yvsai.tools.doctor_tool import DoctorTool

        return DoctorTool()

    def test_parked_and_read_only(self):
        from yvsai.tools.registry import KIT_CORE

        tl = self.tool()
        self.assertNotIn(tl.name, KIT_CORE)
        self.assertTrue(tl.read_only)
        self.assertFalse(tl.dangerous)
        self.assertIn("Reach for it", tl.description)

    def test_it_returns_the_plain_report(self):
        out = self.tool().run()
        self.assertIn("✗ the key for alpha was refused", out)
        self.assertIn("fix: /provider key alpha", out)
        self.assertNotIn("HTTP 401", out)
        self.assertTrue(out.endswith("1 problem found, 1 warning"))

    def test_one_area(self):
        out = self.tool().run(area="system")
        self.assertIn("cannot fence", out)
        self.assertNotIn("alpha", out)

    def test_an_area_it_does_not_know(self):
        out = self.tool().run(area="network")
        self.assertTrue(out.startswith("error:"))

    def test_its_row_and_view(self):
        tl = self.tool()
        out = tl.run()
        v = tl.view({}, out)
        self.assertEqual(v["summary"], "1 problem found, 1 warning")
        self.assertIn("✗ the key for alpha was refused", v["items"])
        self.assertFalse(any(i.startswith("fix:") for i in v["items"]))
        self.assertEqual(tl.row({}), "every area")
        self.assertEqual(tl.row({"area": "system"}), "system")

    def test_esc_reaches_it_and_the_next_line_lets_it_ask_again(self):
        # Read-only with no card, so it is prefetched, and it waits on
        # the network
        import inspect

        from yvsai.app import Repl

        stop = inspect.getsource(Repl._on_interrupt)
        self.assertIn("doctor_providers.abort()", stop)
        submit = inspect.getsource(Repl._submit)
        at = submit.index("self._interrupt.clear()")
        self.assertIn("doctor_providers.resume()", submit[at : at + 2000])


if __name__ == "__main__":
    unittest.main()

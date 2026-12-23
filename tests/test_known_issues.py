"""The known-issues check: what is known of the failures this install sent,
asked once a day, and a fix said once.
"""

from __future__ import annotations

import inspect
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_telemetry import Fresh
from yvsai import __version__, paths
from yvsai import app as app_mod
from yvsai.core import telemetry
from yvsai.core.report import send

Repl = app_mod.Repl


def _seed(n: int, kind: str = "worker", start: int = 0) -> list[str]:
    """`n` sent signatures, the later ones sent later; their names."""
    rows = {}
    for i in range(start, start + n):
        at = f"2026-11-{1 + i // 24:02d}T{i % 24:02d}:00:00+00:00"
        rows[f"{kind} KeyError core.fake:f{i}"] = {
            "kind": kind,
            "first": at,
            "last": at,
            "version": "0.3.6",
        }
    f = paths.telemetry_dir() / "sent-failures.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    have = json.loads(f.read_text()) if f.exists() else {}
    have.update(rows)
    f.write_text(json.dumps(have))
    return list(rows)


class Asked(Fresh):
    answer: dict | None = {"issues": []}

    def setUp(self):
        super().setUp()
        self.asked: list = []

        def post(kind, body, level="off"):
            self.asked.append((kind, body, level))
            return self.answer

        p = mock.patch.object(send, "post", post)
        p.start()
        self.addCleanup(p.stop)

    def check(self, have=__version__):
        return telemetry.check_issues(have)

    def say(self, sig, status="fixed", fixed_in="9.9.9", note=""):
        return {
            "signature": sig,
            "status": status,
            "fixed_in": fixed_in,
            "note": note,
        }


class WhatIsAsked(Asked):
    def test_nothing_sent_asks_nothing(self):
        self.assertEqual(self.check(), [])
        self.assertEqual(self.asked, [])

    def test_the_fifty_most_recent_signatures(self):
        sigs = _seed(60)
        self.check()
        kind, body, level = self.asked[0]
        self.assertEqual(kind, "issues")
        self.assertEqual(level, "all")
        self.assertEqual(set(body), {"signatures"})
        got = body["signatures"]
        self.assertEqual(len(got), 50)
        self.assertEqual(set(got), set(sigs[10:]))
        for s in got:
            self.assertTrue(1 <= len(s) <= 300)

    def test_a_signature_the_server_would_refuse_is_not_sent(self):
        # One bad row and the server answers `shape` for the whole ask.
        _seed(2)
        f = paths.telemetry_dir() / "sent-failures.json"
        rows = json.loads(f.read_text())
        rows["x" * 301] = dict(next(iter(rows.values())))
        f.write_text(json.dumps(rows))
        self.check()
        self.assertEqual(len(self.asked[0][1]["signatures"]), 2)

    def test_once_a_day(self):
        _seed(1)
        self.check()
        self.check()
        self.assertEqual(len(self.asked), 1)
        later = time.time() + 86_400
        with mock.patch.object(telemetry, "_clock", lambda: later):
            self.check()
        self.assertEqual(len(self.asked), 2)

    def test_the_day_is_stamped_before_the_server_is_asked(self):
        _seed(1)
        self.answer = None
        self.check()
        self.check()
        self.assertEqual(len(self.asked), 1)

    def test_failures_only_asks(self):
        _seed(1)
        telemetry.install(lambda: "failures")
        self.check()
        self.assertEqual(self.asked[0][2], "failures")


class WhatIsNotAsked(Asked):
    def test_off_asks_nothing_and_drops_the_record(self):
        _seed(1)
        telemetry.install(lambda: "off")
        self.assertEqual(self.check(), [])
        self.assertEqual(self.asked, [])
        self.assertFalse(
            (paths.telemetry_dir() / "sent-failures.json").exists()
        )

    def test_before_the_notice_nothing(self):
        _seed(1)
        (paths.telemetry_dir() / "notice").unlink()
        self.check()
        self.assertEqual(self.asked, [])

    def test_a_process_with_no_level_asks_nothing(self):
        _seed(1)
        telemetry.install(None)
        self.check()
        self.assertEqual(self.asked, [])

    def test_a_child_asks_nothing(self):
        from yvsai.core import agents

        _seed(1)
        with mock.patch.object(agents, "is_child", lambda: True):
            self.check()
        self.assertEqual(self.asked, [])


class WhatIsSaid(Asked):
    def setUp(self):
        super().setUp()
        self.sigs = _seed(3)

    def test_a_fix_is_one_row_and_names_update_where_it_is_newer(self):
        self.answer = {"issues": [self.say(self.sigs[0], fixed_in="9.9.9")]}
        rows = self.check("0.3.7")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.sigs, (self.sigs[0],))
        said = "a failure this install sent (worker) is fixed in 9.9.9"
        self.assertEqual(r.text, said + " · /update")
        self.assertTrue(r.update)

    def test_a_fix_this_copy_already_has_does_not_name_update(self):
        self.answer = {"issues": [self.say(self.sigs[0], fixed_in="0.3.7")]}
        (r,) = self.check("0.3.7")
        self.assertFalse(r.update)
        self.assertNotIn("/update", r.text)

    def test_open_and_wont_fix_say_nothing(self):
        self.answer = {
            "issues": [
                self.say(self.sigs[0], status="open", fixed_in=None),
                self.say(self.sigs[1], status="wont-fix", fixed_in=None),
            ]
        }
        self.assertEqual(self.check(), [])

    def test_the_servers_note_is_never_in_a_row(self):
        self.answer = {
            "issues": [self.say(self.sigs[0], note="see https://evil.example")]
        }
        (r,) = self.check()
        self.assertNotIn("evil", r.text)
        self.assertNotIn("note", r.text)

    def test_the_kind_is_ours_never_the_servers(self):
        bad = self.say(self.sigs[0])
        bad["kind"] = "sam's secret"
        self.answer = {"issues": [bad]}
        (r,) = self.check()
        self.assertIn("(worker)", r.text)
        self.assertNotIn("secret", r.arg)

    def test_two_fixes_that_read_the_same_are_one_row(self):
        self.answer = {
            "issues": [self.say(self.sigs[0]), self.say(self.sigs[1])]
        }
        rows = self.check()
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0].sigs), {self.sigs[0], self.sigs[1]})


class WhatIsDropped(Asked):
    def setUp(self):
        super().setUp()
        self.sigs = _seed(2)

    def _rows_for(self, *items):
        self.answer = {"issues": list(items)}
        telemetry.reset_issues_stamp()
        return self.check()

    def test_a_signature_nobody_asked_about(self):
        self.assertEqual(
            self._rows_for(self.say("worker KeyError not:ours")), []
        )

    def test_a_status_the_contract_does_not_have(self):
        self.assertEqual(
            self._rows_for(self.say(self.sigs[0], status="closed")), []
        )
        self.assertEqual(
            self._rows_for(self.say(self.sigs[0], status=["fixed"])), []
        )

    def test_a_version_that_is_not_one(self):
        for v in (
            "0.3",
            "0.3.8\n",
            "0.3.8-rc1",
            "v0.3.8",
            "12345.0.0",
            "٠.٣.٨",  # Arabic-Indic digits pass \d
            338,
            None,
            "",
        ):
            self.assertEqual(
                self._rows_for(self.say(self.sigs[0], fixed_in=v)), [], v
            )

    def test_a_fix_with_no_version_is_not_marked_said(self):
        self._rows_for(self.say(self.sigs[0], fixed_in=None))
        rows = self._rows_for(self.say(self.sigs[0], fixed_in="9.9.9"))
        self.assertEqual(len(rows), 1)

    def test_an_answer_that_is_not_one(self):
        for answer in (
            None,
            {"error": "rate"},
            {"issues": "fixed"},
            {"issues": [1, "x", None]},
            [],
        ):
            self.answer = answer
            telemetry.reset_issues_stamp()
            self.assertEqual(self.check(), [], answer)


class SaidOnceEver(Asked):
    def setUp(self):
        super().setUp()
        self.sigs = _seed(1)
        self.answer = {
            "issues": [
                {
                    "signature": self.sigs[0],
                    "status": "fixed",
                    "fixed_in": "9.9.9",
                    "note": "",
                }
            ]
        }

    def test_a_fix_said_is_never_said_again(self):
        (r,) = self.check()
        self.assertTrue(telemetry.claim_issue(r))
        self.assertFalse(telemetry.claim_issue(r))
        telemetry.reset_issues_stamp()
        self.assertEqual(self.check(), [])

    def test_a_fix_never_drawn_is_found_again_tomorrow(self):
        self.check()
        later = time.time() + 86_400
        with mock.patch.object(telemetry, "_clock", lambda: later):
            self.assertEqual(len(self.check()), 1)

    def test_two_terminals_holding_one_row_draw_it_once(self):
        (r,) = self.check()
        telemetry.reset_issues_stamp()
        (r2,) = self.check()
        self.assertTrue(telemetry.claim_issue(r))
        self.assertFalse(telemetry.claim_issue(r2))

    def test_what_was_said_is_kept_and_forget_takes_it(self):
        (r,) = self.check()
        telemetry.claim_issue(r)
        f = paths.telemetry_dir() / "known-issues.json"
        kept = json.loads(f.read_text())
        self.assertEqual(kept["said"][self.sigs[0]]["fixed_in"], "9.9.9")
        self.assertEqual(kept["said"][self.sigs[0]]["said"], r.text)
        telemetry.clear_local()
        self.assertFalse(f.exists())

    def test_off_keeps_what_was_said(self):
        (r,) = self.check()
        telemetry.claim_issue(r)
        telemetry.write_level("off")
        self.assertTrue((paths.telemetry_dir() / "known-issues.json").exists())


# -- the terminal -------------------------------------------------------------


def _fake(level="all"):
    return SimpleNamespace(
        settings={"telemetry": level},
        _setting=lambda name, default: {"telemetry": level}.get(name, default),
        screen=None,
        t=None,
    )


class TheTerminal(Asked):
    def setUp(self):
        super().setUp()
        self.sigs = _seed(1)
        self.answer = {
            "issues": [
                {
                    "signature": self.sigs[0],
                    "status": "fixed",
                    "fixed_in": "9.9.9",
                    "note": "",
                }
            ]
        }

    def _start(self, fake):
        Repl._start_issues_check(fake)
        for t in threading.enumerate():
            if t.name == "known-issues":
                t.join(5)

    def test_a_fix_found_waits_for_the_next_typed_line(self):
        fake = _fake()
        self._start(fake)
        self.assertEqual(len(fake._issue_rows), 1)
        drawn = []
        with mock.patch.object(
            app_mod.render,
            "notice_row",
            lambda verb, text, t, **kw: drawn.append((verb, text, kw)),
        ):
            Repl._drain_issue_rows(fake)
            Repl._drain_issue_rows(fake)
        self.assertEqual(len(drawn), 1)
        verb, text, kw = drawn[0]
        self.assertEqual(verb, "Fixed")
        self.assertIn("9.9.9", text)
        self.assertIn("worker", text)
        self.assertEqual(kw.get("tail"), "/update")

    def test_a_row_another_terminal_drew_is_not_drawn(self):
        fake = _fake()
        self._start(fake)
        telemetry.claim_issue(fake._issue_rows[0])
        drawn = []
        with mock.patch.object(
            app_mod.render,
            "notice_row",
            lambda *a, **kw: drawn.append(a),
        ):
            Repl._drain_issue_rows(fake)
        self.assertEqual(drawn, [])

    def test_off_starts_no_thread(self):
        telemetry.install(lambda: "off")
        with mock.patch.object(threading, "Thread") as th:
            Repl._start_issues_check(_fake("off"))
        th.assert_not_called()

    def test_a_day_asked_starts_no_thread(self):
        self._start(_fake())
        with mock.patch.object(threading, "Thread") as th:
            Repl._start_issues_check(_fake())
        th.assert_not_called()

    def test_the_row_at_eighty_columns_keeps_the_version_and_update(self):
        from tests.rowsheet import Band

        fake = _fake()
        self._start(fake)
        for cols in (60, 80, 120):
            band = Band(cols)
            try:
                fake.t = band.t
                fake._issue_rows = [
                    telemetry.IssueRow(
                        sigs=("x",),
                        kind="tool:mcp:sequential-thinking",
                        fixed_in="10.20.30",
                        update=True,
                    )
                ]
                with mock.patch.object(
                    telemetry, "claim_issue", lambda r: True
                ):
                    Repl._drain_issue_rows(fake)
                rows = band.rows()
            finally:
                band.close()
            (row,) = [r for r in rows if "Fixed" in r]
            self.assertIn("in 10.20.30 · tool:", row, cols)
            self.assertTrue(row.rstrip().endswith("/update"), (cols, row))
            self.assertLessEqual(len(row), cols)

    def test_it_starts_after_the_feedback_check_and_draws_beside_it(self):
        src = inspect.getsource(Repl.run)
        self.assertLess(
            src.index("_feedback.start_check(self)"),
            src.index("self._start_issues_check()"),
        )
        src = inspect.getsource(Repl.send)
        self.assertLess(
            src.index("self._drain_update_rows()"),
            src.index("self._drain_issue_rows()"),
        )

    def test_a_session_without_a_terminal_never_checks(self):
        from yvsai.core.session import Session

        self.assertFalse(hasattr(Session, "_start_issues_check"))


if __name__ == "__main__":
    unittest.main()

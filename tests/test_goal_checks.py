"""Whether a goal is finished, asked of the work rather than of the model."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_verification import _Home  # noqa: E402


class TheChecklistSaysWhoSettlesEachLine(unittest.TestCase):
    def setUp(self):
        from yvsai.store import checklist

        self.c = checklist

    def test_kinds_parse_in_order(self):
        items = self.c.parse(
            'run: make test\nfile: AGENTS.md contains "make test"\n'
            "review: the README restates nothing\nyou: try /model 2"
        )
        self.assertEqual(
            [(i.kind, i.text) for i in items],
            [
                ("run", "make test"),
                ("file", 'AGENTS.md contains "make test"'),
                ("review", "the README restates nothing"),
                ("you", "try /model 2"),
            ],
        )

    def test_free_text_from_before_the_kinds_becomes_run_and_review(self):
        """A sentence is a judgement, and now says so."""
        items = self.c.parse("make test, Manual verification of the output")
        self.assertEqual(
            [(i.kind, i.text) for i in items],
            [
                ("run", "make test"),
                ("review", "Manual verification of the output"),
            ],
        )

    def test_a_good_checklist_has_no_problems(self):
        self.assertEqual(
            self.c.problems(
                "run: cd /repo && pytest -q\nfile: a.md contains x\n"
                "absent: old.py\nlines: data.csv >= 30\n"
                "url: http://localhost:8000 contains Welcome\n"
                "review: reads well\nyou: try it"
            ),
            [],
        )

    def test_a_line_with_no_kind_is_refused_with_the_kinds(self):
        out = self.c.problems("run: make test\nmake lint")
        self.assertEqual(len(out), 1)
        self.assertIn("line 2", out[0])
        self.assertIn("review:", out[0])

    def test_a_sentence_under_run_is_refused(self):
        out = self.c.problems("run: Manually verify each tool's output")
        self.assertEqual(len(out), 1)
        self.assertIn("sentence", out[0])

    def test_a_piped_check_is_refused_because_it_cannot_fail(self):
        out = self.c.problems("run: make test 2>&1 | tail -5")
        self.assertEqual(len(out), 1)
        self.assertIn("tail", out[0])

    def test_a_pipe_into_a_pager_is_dropped_and_said(self):
        """79% of the real test runs were piped, nearly all into `tail`."""
        text, notes = self.c.read("run: make test 2>&1 | tail -20")
        self.assertEqual(text, "run: make test 2>&1")
        self.assertIn("tail", notes[0])
        self.assertEqual(self.c.problems(text), [])

    def test_a_pipe_into_a_filter_is_not(self):
        """`| grep ok` changes what passing means; it is refused, never quietly
        rewritten."""
        text, notes = self.c.read("run: make test | grep ok")
        self.assertEqual(notes, [])
        self.assertTrue(self.c.problems(text))

    def test_a_line_with_no_kind_survives_the_reading_to_be_refused(self):
        text, _ = self.c.read("run: make test\nmake lint")
        self.assertTrue(self.c.problems(text))

    def test_old_free_text_splits_on_semicolons_too(self):
        """A `cd` before a command goes with the command."""
        text, _ = self.c.read(
            "cd /repo; pytest tests/ -q ; a live stdio session answers"
        )
        self.assertEqual(
            [(i.kind, i.text) for i in self.c.parse(text)],
            [
                ("run", "cd /repo && pytest tests/ -q"),
                ("review", "a live stdio session answers"),
            ],
        )

    def test_echo_checks_nothing(self):
        self.assertIn("only sets up", self.c.problems("run: echo done")[0])

    def test_a_check_that_only_sets_up_is_refused(self):
        out = self.c.problems("run: cd /repo")
        self.assertIn("only sets up", out[0])


class _Work(_Home):
    """A ledger, a goal store and a workspace with a file in it."""

    def setUp(self):
        super().setUp()
        from yvsai.core import goalcheck
        from yvsai.store import goals

        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        self.g, self.gc = goals, goalcheck
        self.ws = tempfile.TemporaryDirectory()
        self.addCleanup(self.ws.cleanup)
        self.root = Path(self.ws.name)
        (self.root / "AGENTS.md").write_text("run make test before a commit\n")
        old = time.time() - 600
        os.utime(self.root / "AGENTS.md", (old, old))
        self.scope = "session/7"
        self.ran: list[str] = []
        self.fetched: list[str] = []
        self.code = 0

    def run_hook(self, cmd):
        self.ran.append(cmd)
        self.v.record(cmd, self.code)
        return self.gc.Ran(self.code, "ran without asking: yolo is on", "")

    def fetch_hook(self, url):
        self.fetched.append(url)
        return True, "<h1>Welcome</h1>", ""

    def goal(self, checks):
        self.g.set_goal(self.scope, "ship the thing", by="model")
        if checks:
            self.g.set_plan(self.scope, checks=checks, by="model")
        g = self.g.current(self.scope)
        g.at = time.time() - 3600
        return g

    def check(self, checks, evidence="done", opened=()):
        return self.gc.evaluate(
            self.goal(checks),
            evidence,
            cwd=str(self.root),
            run=self.run_hook,
            fetch=self.fetch_hook,
            opened=set(opened),
        )


class TheHarnessSettlesWhatItCan(_Work):
    def test_every_harness_line_passing_is_verified(self):
        out = self.check("file: AGENTS.md contains make test\nrun: make test")
        self.assertEqual(out.state, "verified")

    def test_a_person_line_makes_it_a_claim(self):
        out = self.check("run: make test\nyou: try /model 2")
        self.assertEqual(out.state, "claimed")
        self.assertEqual([r.status for r in out.results], ["pass", "pending"])

    def test_no_checks_at_all_is_a_claim_never_a_pass(self):
        """Nothing was checked, so somebody has to."""
        out = self.check("")
        self.assertEqual(out.state, "claimed")

    def test_every_line_must_pass_not_any(self):
        out = self.check("file: AGENTS.md\nfile: CHANGELOG.md")
        self.assertEqual(out.state, "refused")

    def test_absent_contains_and_lines(self):
        (self.root / "data.csv").write_text("a\nb\nc\n")
        self.assertEqual(self.check("absent: old.py").state, "verified")
        self.assertEqual(self.check("absent: AGENTS.md").state, "refused")
        self.assertEqual(
            self.check("absent: AGENTS.md contains TODO").state, "verified"
        )
        self.assertEqual(self.check("lines: data.csv 3").state, "verified")
        self.assertEqual(self.check("lines: data.csv >= 4").state, "refused")

    def test_a_url_is_fetched_through_the_fetch_tool(self):
        out = self.check("url: http://localhost:8000 contains Welcome")
        self.assertEqual(out.state, "verified")
        self.assertEqual(self.fetched, ["http://localhost:8000"])


class AFileIsNotReadToLearnItExists(_Work):
    """The goal's checks were `file: …/llama-bench` and `file:
    …/Qwen4-…-00001-of-00002.gguf`, a 13 GB model."""

    def setUp(self):
        super().setUp()
        from yvsai.core import backend

        (self.root / "model.gguf").write_bytes(b"\x00GGUF" * 64)
        fs = backend.active()
        self.read: list[str] = []
        real = fs.read

        def reading(path, *a, **kw):
            self.read.append(os.path.basename(str(path)))
            return real(path, *a, **kw)

        fs.read = reading
        self.addCleanup(lambda: fs.__dict__.pop("read", None))

    def test_exists_reads_nothing(self):
        out = self.check("file: model.gguf")
        self.assertEqual(out.state, "verified")
        self.assertEqual(self.read, [])

    def test_absent_reads_nothing(self):
        self.assertEqual(self.check("absent: model.gguf").state, "refused")
        self.assertEqual(self.check("absent: gone.gguf").state, "verified")
        self.assertEqual(self.read, [])

    def test_a_path_named_in_the_evidence_reads_nothing(self):
        self.check("file: AGENTS.md", evidence="the model is model.gguf")
        self.assertEqual(self.read, [])

    def test_contains_still_reads_what_it_asks_about(self):
        out = self.check("file: AGENTS.md contains make test")
        self.assertEqual(out.state, "verified")
        self.assertEqual(self.read, ["AGENTS.md"])

    def test_a_file_too_large_to_read_is_not_run_and_says_its_size(self):
        self.addCleanup(setattr, self.gc, "READ_MAX", self.gc.READ_MAX)
        self.gc.READ_MAX = 100
        for line in ("file: model.gguf contains GGUF", "lines: model.gguf 3"):
            out = self.check(line)
            (r,) = out.results
            self.assertEqual(r.status, "unrun", line)
            self.assertIn("too large", r.said)
            self.assertNotEqual(out.state, "verified")
        self.assertEqual(self.read, [])

    def test_the_cap_is_far_under_a_model_file(self):
        self.assertLessEqual(self.gc.READ_MAX, 64_000_000)


class ACommandIsRunUnlessTheRecordAlreadyProvesIt(_Work):
    def test_a_fresh_proved_pass_is_not_run_again(self):
        self.v.record("make test", 0)
        out = self.check("run: make test")
        self.assertEqual(out.state, "verified")
        self.assertEqual(self.ran, [])

    def test_a_pass_older_than_the_last_change_is_run_again(self):
        """Freshness is from the last edit, not from when the goal was set: a
        green run followed by an edit says nothing about the edit."""
        self.v.record("make test", 0, at=time.time() - 120)
        (self.root / "fix.py").write_text("x = 1\n")
        out = self.check("run: make test")
        self.assertEqual(self.ran, ["make test"])
        self.assertEqual(out.state, "verified")

    def test_a_piped_pass_is_run_again_bare(self):
        self.v.record("make test 2>&1 | tail -3", 0)
        self.check("run: make test")
        self.assertEqual(self.ran, ["make test"])

    def test_a_failing_run_refuses_and_says_what_was_seen(self):
        self.code = 2
        out = self.check("run: make test")
        self.assertEqual(out.state, "refused")
        self.assertIn("exited 2", out.results[0].said)

    def test_a_cheap_failure_saves_the_expensive_run(self):
        out = self.check("file: MISSING.md\nrun: make test")
        self.assertEqual(out.state, "refused")
        self.assertEqual(self.ran, [])
        self.assertEqual(out.results[-1].status, "skipped")

    def test_a_job_still_running_is_verifying_not_run_twice(self):
        def detaching(cmd):
            self.ran.append(cmd)
            return self.gc.Ran(None, "still running as job 4", "", job=4)

        out = self.gc.evaluate(
            self.goal("run: make test"),
            "done",
            cwd=str(self.root),
            run=detaching,
            fetch=self.fetch_hook,
            opened=set(),
        )
        self.assertEqual(out.state, "verifying")

    def test_a_refused_run_is_unrun_never_a_pass(self):
        def denied(cmd):
            return self.gc.Ran(None, "the user denied running it", "")

        out = self.gc.evaluate(
            self.goal("run: make test"),
            "done",
            cwd=str(self.root),
            run=denied,
            fetch=self.fetch_hook,
            opened=set(),
        )
        self.assertEqual(out.state, "refused")
        self.assertEqual(out.results[0].status, "unrun")


class TheEvidenceIsHeldToWhatHappened(_Work):
    def test_a_path_that_does_not_exist_is_flagged(self):
        out = self.check(
            "you: look", evidence="wrote src/new_mod.py and AGENTS.md"
        )
        self.assertTrue(any("src/new_mod.py" in f for f in out.flags))

    def test_a_path_that_exists_is_not(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "mod.py").write_text("")
        out = self.check("you: look", evidence="edited src/mod.py:12")
        self.assertEqual(out.flags, [])

    def test_a_deleted_file_is_not_flagged_for_being_gone(self):
        out = self.check("you: look", evidence="deleted src/old_api.py")
        self.assertEqual(out.flags, [])

    def test_a_cited_page_never_opened_is_flagged(self):
        out = self.check(
            "you: look",
            evidence="per https://example.com/spec and https://a.b/c",
            opened={"https://a.b/c"},
        )
        self.assertEqual(len(out.flags), 1)
        self.assertIn("example.com/spec", out.flags[0])

    def test_a_test_said_to_pass_with_no_passing_run_is_flagged(self):
        out = self.check("you: look", evidence="`pytest -q` passes")
        self.assertTrue(any("pytest -q" in f for f in out.flags))
        self.v.record("pytest -q", 0)
        out = self.check("you: look", evidence="`pytest -q` passes")
        self.assertEqual(out.flags, [])


if __name__ == "__main__":
    unittest.main()

"""The four workflows that ship with yvsai, run against stand-in agents."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from tests.test_workflow_run import NEEDS_NODE, Host

NAMES = ("review-changes", "deep-research", "fix-tests", "map")


def shipped(name: str):
    from yvsai.core import workflow_sources as ws

    return ws.available()[name]


class Agents(Host):
    """A host whose `agent()` is answered by the first rule whose label pattern
    matches, and which holds every schema and answer to the engine's own
    checks."""

    def __init__(self, test, rules):
        self.test = test
        self.rules = rules

        def answer(prompt, opts):
            from yvsai.core.workflow_agents import mismatch, schema_problem

            label = str(opts.get("label", ""))
            schema = opts.get("schema")
            if schema is not None:
                test.assertEqual(schema_problem(schema), "", label)
            for pattern, reply in rules:
                if re.search(pattern, label):
                    value = reply(prompt, opts) if callable(reply) else reply
                    if schema is not None and value is not None:
                        test.assertEqual(mismatch(value, schema), "", label)
                    return value
            test.fail(f"no stand-in answer for the agent {label!r}")

        super().__init__(answer=answer)

    def labels(self):
        return [o.get("label", "") for _p, o in self.asked]

    def opts(self, pattern):
        return [o for _p, o in self.asked if re.search(pattern, o["label"])]


class Rig(unittest.TestCase):
    def go(self, name, rules, args=None):
        from yvsai.core import workflow

        src = shipped(name)
        host = Agents(self, rules)
        with tempfile.TemporaryDirectory() as d:
            out = workflow.run_script(
                Path(d) / "never.js", args, host, source=src.text, name=name
            )
        return out, host


class TheyShip(unittest.TestCase):
    def test_each_is_found_as_a_shipped_workflow_by_its_meta(self):
        from yvsai.core import workflow_sources as ws

        every = ws.available()
        for name in NAMES:
            with self.subTest(name=name):
                src = every[name]
                self.assertEqual(src.kind, "shipped")
                self.assertEqual(src.path.name, f"{name}.js")
                self.assertEqual(src.meta.get("name"), name)
                self.assertTrue(src.description)
                self.assertGreaterEqual(len(src.meta.get("phases", [])), 3)
                self.assertEqual(ws.hidden(src.text), "")

    def test_every_phase_the_body_starts_is_in_the_meta(self):
        for name in NAMES:
            with self.subTest(name=name):
                src = shipped(name)
                body = set(re.findall(r'phase\("([^"]+)"\)', src.text))
                self.assertTrue(body)
                self.assertLessEqual(body, set(src.meta["phases"]))

    def test_none_reads_the_clock_the_dice_or_the_disk(self):
        for name in NAMES:
            with self.subTest(name=name):
                text = shipped(name).text
                for word in (
                    "Date.now",
                    "Math.random",
                    "new Date()",
                    "require(",
                    "process.",
                    "fetch(",
                    "import(",
                ):
                    self.assertNotIn(word, text)

    def test_they_sit_in_the_package_data(self):
        import yvsai.data

        root = Path(yvsai.data.__file__).parent / "workflows"
        self.assertEqual(
            sorted(p.stem for p in root.glob("*.js")), sorted(NAMES)
        )


# ---------------------------------------------------------------------------


def finding(file, line, claim, severity="medium", confidence="medium"):
    return {
        "file": file,
        "line": line,
        "claim": claim,
        "evidence": f"{file}:{line} reads so",
        "severity": severity,
        "confidence": confidence,
        "why_wrong": "the caller may check it first",
    }


SCOPE_BIG = {
    "files": ["src/a.py", "src/b.py"],
    "changed_lines": 140,
    "summary": "a and b",
}


@NEEDS_NODE
class ReviewChanges(Rig):
    def test_nothing_changed_is_said_and_nobody_reviews(self):
        out, host = self.go(
            "review-changes",
            [
                (
                    "scope",
                    {"files": [], "changed_lines": 0, "summary": ""},
                )
            ],
        )
        self.assertIsNone(out.error, out.error)
        self.assertIn("Nothing to review", out.value)
        self.assertEqual(host.labels(), ["scope the changes"])

    def big(self, verdicts):
        def verdict(prompt, opts):
            for key, v in verdicts.items():
                if key in prompt:
                    v = v(opts) if callable(v) else v
                    return v
            return {"verdict": "unsure", "evidence": ""}

        return self.go(
            "review-changes",
            [
                ("scope", SCOPE_BIG),
                (
                    "review: correctness",
                    {
                        "findings": [
                            finding("src/a.py", 10, "an off-by-one", "high"),
                            finding("src/b.py", 3, "a stale cache"),
                        ]
                    },
                ),
                (
                    "review: errors",
                    # The same defect seen from another
                    # dimension, two lines on: one finding,
                    # raised twice.
                    {
                        "findings": [
                            finding("src/a.py", 12, "an unchecked end")
                        ]
                    },
                ),
                ("review: contract", {"findings": []}),
                (
                    "review: security",
                    {"findings": [finding("src/b.py", 40, "a logged token")]},
                ),
                ("verify", verdict),
            ],
            args="main..HEAD",
        )

    def test_four_dimensions_merge_and_only_confirmed_findings_stay(self):
        grounded = "src/x.py:1 says so"
        out, host = self.big(
            {
                "an off-by-one": {
                    "verdict": "confirmed",
                    "evidence": grounded,
                },
                "a stale cache": {"verdict": "refuted", "evidence": grounded},
                "a logged token": {"verdict": "unsure", "evidence": grounded},
            }
        )
        self.assertIsNone(out.error, out.error)
        reviewers = host.opts("^review:")
        self.assertEqual(len(reviewers), 4)
        types = {o["label"]: o["agentType"] for o in reviewers}
        self.assertEqual(types["review: security"], "security-reviewer")
        self.assertEqual(types["review: correctness"], "reviewer")
        # Readers, all of them, and the target is the user's.
        self.assertTrue(
            all(o["agentType"] == "explorer" for o in host.opts("^verify"))
        )
        self.assertIn("main..HEAD", host.asked[0][0])
        text = out.value
        self.assertIn("off-by-one", text)
        self.assertIn("correctness, errors", text)
        self.assertNotIn("stale cache", text)
        self.assertNotIn("logged token", text)
        self.assertIn("1 confirmed of 3 findings", text)
        self.assertIn("1 refuted", text)
        self.assertIn("1 not settled", text)
        self.assertIn("Nothing was edited", text)

    def test_a_second_skeptic_only_for_high_severity_or_unsure(self):
        grounded = "src/x.py:1"
        out, host = self.big(
            {
                "an off-by-one": {
                    "verdict": "confirmed",
                    "evidence": grounded,
                },
                "a stale cache": {
                    "verdict": "confirmed",
                    "evidence": grounded,
                },
                "a logged token": {"verdict": "unsure", "evidence": grounded},
            }
        )
        again = sorted(o["label"] for o in host.opts("again$"))
        self.assertEqual(len(again), 2)
        self.assertEqual(len(host.opts("^verify")), 5)

    def test_a_refutation_with_no_evidence_counts_for_nothing(self):
        out, _host = self.big(
            {
                "an off-by-one": {"verdict": "refuted", "evidence": " "},
                "a stale cache": {"verdict": "confirmed", "evidence": "a:1"},
                "a logged token": {"verdict": "confirmed", "evidence": "b:2"},
            }
        )
        self.assertNotIn("off-by-one", out.value)
        self.assertIn("0 refuted", out.value)

    def test_a_small_change_has_one_reviewer_and_one_skeptic(self):
        out, host = self.go(
            "review-changes",
            [
                (
                    "scope",
                    {"files": ["a.py"], "changed_lines": 6, "summary": "s"},
                ),
                (
                    "review: correctness",
                    {"findings": [finding("a.py", 2, "a typo in a branch")]},
                ),
                (
                    "verify the findings",
                    {
                        "verdicts": [
                            {
                                "id": "F1",
                                "verdict": "confirmed",
                                "evidence": "a.py:2",
                            }
                        ]
                    },
                ),
            ],
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.agents, 3)
        self.assertIn("typo", out.value)
        self.assertIn("security", host.asked[1][0])


# ---------------------------------------------------------------------------


def claim(text, url, quote="the words", primary=True):
    return {
        "claim": text,
        "quote": quote,
        "url": url,
        "source_type": "primary" if primary else "secondary",
    }


@NEEDS_NODE
class DeepResearch(Rig):
    def test_no_question_is_refused(self):
        out, host = self.go("deep-research", [])
        self.assertIn("needs a question", out.error)
        self.assertEqual(host.asked, [])

    def test_a_fact_is_one_researcher(self):
        out, host = self.go(
            "deep-research",
            [
                (
                    "^plan$",
                    {
                        "complexity": "fact",
                        "subquestions": [
                            {"question": "when"},
                            {"question": "ignored"},
                        ],
                    },
                ),
                (
                    "^search",
                    {"claims": [claim("it was 1991", "https://a.org/x")]},
                ),
                ("^verify", {"found": True, "supports": True}),
                ("write the answer", "In 1991 [1]."),
            ],
            args="when was it released?",
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(len(host.opts("^search")), 1)
        self.assertIn("In 1991 [1].", out.value)
        self.assertIn("[1] https://a.org/x", out.value)
        # One source and passed: a second, independent verifier.
        self.assertEqual(len(host.opts("^verify")), 2)
        self.assertEqual(host.opts("^write")[0]["agentType"], "general")

    def test_claims_are_merged_and_only_verified_ones_are_used(self):
        def search(prompt, opts):
            if "part: one" in prompt:
                return {
                    "claims": [
                        claim("X is fast", "https://a.org/1"),
                        claim("Y is old", "https://farm.biz/y", primary=False),
                    ],
                    "gaps": ["the price"],
                }
            return {
                "claims": [claim("x is FAST!", "https://b.org/2")],
                "gaps": ["the price", "the licence"],
            }

        def verify(prompt, opts):
            ok = "farm.biz" not in prompt
            return {"found": ok, "supports": ok}

        written = {}

        def write(prompt, opts):
            written["prompt"] = prompt
            return "X is fast [1]."

        out, host = self.go(
            "deep-research",
            [
                (
                    "^plan$",
                    {
                        "complexity": "comparison",
                        "subquestions": [
                            {"question": "one", "perspective": "a user"},
                            {"question": "two"},
                        ],
                    },
                ),
                ("^search", search),
                ("^gap", {"claims": []}),
                ("^verify", verify),
                ("write the answer", write),
            ],
            args={"question": "X or Y?"},
        )
        self.assertIsNone(out.error, out.error)
        # Two gaps, two researchers, and no third round.
        self.assertEqual(len(host.opts("^gap")), 2)
        verifies = [
            p for p, o in host.asked if o["label"].startswith("verify")
        ]
        self.assertEqual(sum("X is fast" in p for p in verifies), 1)
        self.assertNotIn("Y is old", written["prompt"])
        self.assertIn("Dropped, not verified at their source (1)", out.value)
        self.assertIn("farm.biz", out.value)

    def test_nothing_verified_writes_no_answer(self):
        out, host = self.go(
            "deep-research",
            [
                (
                    "^plan$",
                    {
                        "complexity": "fact",
                        "subquestions": [{"question": "q"}],
                    },
                ),
                ("^search", {"claims": [claim("c", "https://a.org")]}),
                ("^verify", {"found": False, "supports": False}),
            ],
            args="q?",
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(host.opts("^write"), [])
        self.assertIn("No claim survived verification", out.value)


# ---------------------------------------------------------------------------


def suite(passed, *failures):
    return {
        "command": "make test",
        "passed": passed,
        "failures": [
            {"test": t, "file": "tests/x.py", "error": e} for t, e in failures
        ],
    }


def patch(fixed=True, touched=False, why="", diff="--- a\n+++ b\n"):
    return {
        "fixed": fixed,
        "files_changed": ["src/x.py"],
        "touched_tests": touched,
        "test_explanation": why,
        "rerun_passed": fixed,
        "diff": diff,
    }


@NEEDS_NODE
class FixTests(Rig):
    def test_a_passing_suite_fixes_nothing(self):
        out, host = self.go("fix-tests", [("^run the suite", suite(True))])
        self.assertIsNone(out.error, out.error)
        self.assertIn("passes", out.value)
        self.assertEqual(host.labels(), ["run the suite"])

    def test_failures_cluster_by_cause_and_a_bad_patch_is_gated(self):
        first = suite(
            False,
            ("t1", "KeyError: 'a' at line 3"),
            ("t2", "KeyError: 'b' at line 9"),
            ("t3", "AssertionError: 1 != 2"),
        )
        applied = {}

        def apply(prompt, opts):
            applied["prompt"] = prompt
            return {
                "applied": ["C1"],
                "not_applied": [],
                "suite": suite(True),
            }

        out, host = self.go(
            "fix-tests",
            [
                ("^run the suite", first),
                # C1 is the KeyError pair, the larger cluster.
                ("^fix C1", patch(diff="C1-DIFF")),
                ("^fix C2", patch(touched=True, why="")),
                ("^apply", apply),
                (
                    "weakened",
                    {"weakened": False, "findings": []},
                ),
            ],
            args="make test",
        )
        self.assertIsNone(out.error, out.error)
        fixers = host.opts("^fix ")
        self.assertEqual(len(fixers), 2)
        self.assertTrue(all(o["isolation"] == "worktree" for o in fixers))
        c1 = [p for p, o in host.asked if o["label"] == "fix C1"][0]
        self.assertIn("t1", c1)
        self.assertIn("t2", c1)
        self.assertIn("Never weaken", c1)
        self.assertIn("C1-DIFF", applied["prompt"])
        self.assertNotIn("C2", applied["prompt"].split("===", 1)[-1])
        self.assertIn("C2 not applied", out.value)
        self.assertIn("without saying why", out.value)
        self.assertIn("The suite passes now", out.value)
        self.assertIn("no weakened test", out.value)

    def test_a_cause_still_failing_gets_one_more_attempt_and_no_more(self):
        calls = {"apply": 0}

        def apply(prompt, opts):
            calls["apply"] += 1
            return {
                "applied": ["C1"],
                "suite": suite(False, ("t1", "KeyError: 'a'")),
            }

        out, host = self.go(
            "fix-tests",
            [
                ("^run the suite", suite(False, ("t1", "KeyError: 'a'"))),
                ("^fix C1", patch(diff="FIRST")),
                ("^apply", apply),
                (
                    "weakened",
                    {
                        "weakened": True,
                        "findings": [
                            {
                                "file": "t.py",
                                "line": 4,
                                "claim": "an assert gone",
                            }
                        ],
                    },
                ),
            ],
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(
            [o["label"] for o in host.opts("^fix")],
            ["fix C1", "fix C1 (attempt 2)"],
        )
        self.assertEqual(calls["apply"], 2)
        second = [
            p
            for p, o in host.asked
            if o["label"].startswith("apply the second")
        ][0]
        self.assertIn("git apply -R", second)
        self.assertIn("FIRST", second)
        self.assertIn("1 test still fail", out.value)
        self.assertIn("may have been weakened", out.value)
        self.assertIn("t.py:4", out.value)


# ---------------------------------------------------------------------------


def scan(n):
    return {
        "source_files": n,
        "languages": ["python"],
        "folders": [{"path": "src", "files": n}],
        "entry_points": ["src/main.py"],
        "commands": {"test": "make test"},
    }


def detail(name, deps=(), path="src/a.py"):
    return {
        "name": name,
        "files": [{"path": path, "role": "does it"}],
        "interfaces": [{"claim": "run()", "cite": f"{path}:3"}],
        "depends_on": list(deps),
        "invariants": [],
        "gotchas": [{"claim": "a trap", "cite": "src/gone.py:9"}],
        "how_to_test": "make test",
    }


@NEEDS_NODE
class Map(Rig):
    def test_a_small_repository_is_one_reader(self):
        out, host = self.go(
            "map",
            [
                ("^scan$", scan(12)),
                (
                    "map it whole",
                    {
                        "parts": [detail("core")],
                        "tasks": [
                            {"task": "add a flag", "start": ["src/a.py"]}
                        ],
                    },
                ),
                ("check", {"missing_paths": [], "false_edges": []}),
            ],
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(
            host.labels(), ["scan", "map it whole", "check the citations"]
        )
        self.assertIn("### core", out.value)
        self.assertIn("add a flag: src/a.py", out.value)
        self.assertIn("- test: make test", out.value)

    def test_subsystems_are_read_in_parallel_and_checked(self):
        out, host = self.go(
            "map",
            [
                ("^scan$", scan(400)),
                (
                    "name the subsystems",
                    {
                        "subsystems": [
                            {
                                "name": "ui",
                                "paths": ["src/ui"],
                                "purpose": "draws",
                            },
                            {
                                "name": "core",
                                "paths": ["src/core"],
                                "purpose": "runs",
                            },
                        ],
                        "tasks": [
                            {"task": "fix a row", "start": ["src/ui/a.py"]},
                            {"task": "ghost", "start": ["src/gone.py"]},
                        ],
                    },
                ),
                (
                    "^read ui",
                    detail("ui", deps=["core", "nobody"], path="src/ui/a.py"),
                ),
                (
                    "^read core",
                    detail("core", deps=["ui"], path="src/core/b.py"),
                ),
                (
                    "check",
                    {
                        "missing_paths": ["src/gone.py"],
                        "false_edges": [{"from": "core", "to": "ui"}],
                    },
                ),
            ],
            args="the renderer",
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(len(host.opts("^read")), 2)
        self.assertTrue(
            all(o["agentType"] == "explorer" for o in host.opts("^read"))
        )
        self.assertEqual(host.opts("check")[0]["agentType"], "reviewer")
        text = out.value
        self.assertIn("[ui] --> [core]", text)
        self.assertNotIn("[core] --> [ui]", text)
        # A dependency on a name that is no subsystem is not an edge.
        self.assertNotIn("nobody", text)
        self.assertNotIn("a trap", text)
        self.assertNotIn("ghost", text)
        self.assertIn("| ui | draws | src/ui/a.py |", text)
        self.assertIn("the renderer", text)
        self.assertIn("dropped", text)


if __name__ == "__main__":
    unittest.main()

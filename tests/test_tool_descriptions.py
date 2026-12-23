"""What the tool schemas claim, checked against what the tools do."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _tools():
    d = tempfile.mkdtemp()
    os.environ.setdefault("YVSAI_HOME", d)
    from yvsai.tools.builtin import BUILTIN_TOOLS
    from yvsai.tools.cron import CRON_TOOLS

    return list(BUILTIN_TOOLS) + list(CRON_TOOLS)


class EverySchemaIsUsable(unittest.TestCase):
    def setUp(self):
        self.tools = {t.name: t.schema()["function"] for t in _tools()}

    def test_every_tool_says_what_it_is_for(self):
        for name, fn in self.tools.items():
            with self.subTest(tool=name):
                self.assertGreater(len(fn.get("description", "")), 30)

    def test_every_required_parameter_is_described(self):
        for name, fn in self.tools.items():
            params = fn["parameters"]
            for arg in params.get("required", []):
                with self.subTest(tool=name, arg=arg):
                    desc = params["properties"][arg].get("description", "")
                    self.assertTrue(
                        desc.strip(), f"{name}.{arg} has no description"
                    )

    def test_optional_parameters_are_described_too(self):
        for name, fn in self.tools.items():
            for arg, spec in fn["parameters"].get("properties", {}).items():
                with self.subTest(tool=name, arg=arg):
                    self.assertTrue(
                        str(spec.get("description", "")).strip(),
                        f"{name}.{arg} has no description",
                    )


class ClaimsMatchBehaviour(unittest.TestCase):
    def setUp(self):
        self.desc = {
            t.name: t.schema()["function"]["description"] for t in _tools()
        }

    def test_compute_does_not_promise_exactness_it_lacks(self):
        """A decimal point means Python floats: 0.1 + 0.2 is
        0.30000000000000004."""
        from yvsai.tools.builtin import Compute

        self.assertNotEqual(Compute().run(expression="0.1 + 0.2"), "0.3")
        d = self.desc["compute"].lower()
        if "exact" in d:
            self.assertTrue(
                "integer" in d or "float" in d,
                "'exact' must be qualified — it is float maths",
            )

    def test_the_search_tools_admit_what_they_never_look_at(self):
        """SKIP_DIRS is nineteen directories deep, including .venv,
        node_modules, site-packages, dist, build and .git."""
        for name in ("grep", "glob"):
            with self.subTest(tool=name):
                d = self.desc[name].lower()
                self.assertTrue(
                    "skip" in d or "not searched" in d,
                    f"{name} does not mention its skip list",
                )

    def test_the_search_tools_admit_they_truncate(self):
        """Glob prints the 6 newest; grep stops at 100 matches and cuts long
        lines at MAX_COLUMNS."""
        from yvsai.tools.builtin import MAX_COLUMNS

        self.assertIn("6", self.desc["glob"])
        self.assertIn("100", self.desc["grep"])
        self.assertIn(str(MAX_COLUMNS), self.desc["grep"])

    def test_bash_names_what_only_bash_can_do(self):
        """There is no delete, move or mkdir tool. bash is the only route, and
        its description spends its words steering *away* from itself."""
        d = self.desc["bash"].lower()
        for verb in ("delet", "mov", "director"):
            with self.subTest(verb=verb):
                self.assertIn(verb, d)

    def test_nothing_promises_a_gate_a_setting_can_flip(self):
        """approve_reads promotes read_file, grep, glob, list_dir and compute
        to dangerous=True."""
        self.assertNotIn("need no approval", self.desc["bash"])


if __name__ == "__main__":
    unittest.main()


class ClaimsThatChangedOn20260908(unittest.TestCase):
    """Three descriptions whose claims the day's decisions made false."""

    def test_the_goal_follows_the_conversation(self):
        from yvsai.tools import goal as goal_mod

        cls = next(
            c
            for c in vars(goal_mod).values()
            if isinstance(c, type) and getattr(c, "name", "") == "goal"
        )
        d = cls.description.lower()
        self.assertNotIn("across /new", d)
        self.assertIn("conversation", d)
        self.assertIn("offered", d)

    def test_project_doc_says_follow_and_re_read(self):
        from yvsai.tools.project_doc import ProjectDoc

        d = ProjectDoc.description.lower()
        self.assertNotIn("rather than an instruction", d)
        self.assertIn("follow", d)
        self.assertIn("prompt", d)
        self.assertIn("does not override", d)

    def test_tool_search_names_the_built_in_kit(self):
        from yvsai.mcp.manager import ToolSearchTool

        d = ToolSearchTool.description.lower()
        self.assertIn("built-in", d)
        self.assertIn("not yet loaded", d)


class GuidanceArrivesBeforeTheMistake(unittest.TestCase):
    """The sudo refusal names sudo_request, and it arrives too late."""

    def setUp(self):
        self.desc = {
            t.name: t.schema()["function"]["description"] for t in _tools()
        }

    def test_bash_says_sudo_will_not_work(self):
        self.assertIn("sudo", self.desc["bash"].lower())

    def test_bash_names_the_tool_that_does(self):
        self.assertIn("sudo_request", self.desc["bash"])

    def test_it_says_why_rather_than_only_forbidding(self):
        """A rule with no reason gets worked around; this one has a good one
        and it is one line."""
        low = self.desc["bash"].lower()
        self.assertTrue("no terminal" in low or "password" in low)

    def test_the_refusal_still_says_it_too(self):
        """Belt and braces: the description is read once per turn, the refusal
        is read at the moment it matters."""
        from yvsai.tools.permissions import approvals

        self.assertIn(
            "sudo_request", approvals.check("sudo apt update").reason
        )

    def test_sudo_request_says_not_to_prefix_the_command(self):
        """ "sudo apt install" queued as the command would read "sudo sudo apt
        install" once it is prefixed for the run."""
        fn = next(t for t in _tools() if t.name == "sudo_request").schema()
        d = fn["function"]["parameters"]["properties"]["command"][
            "description"
        ]
        self.assertIn("without the leading sudo", d.lower())


if __name__ == "__main__":
    unittest.main()


class EveryEnumNamesItsOwnValues(unittest.TestCase):
    """A description that implies a value the schema does not have."""

    def test_each_enum_value_appears_in_its_own_description(self):
        seen = 0
        for tool in _tools():
            fn = tool.schema()["function"]
            props = (fn.get("parameters") or {}).get("properties", {}) or {}
            for pname, spec in props.items():
                if not isinstance(spec, dict) or "enum" not in spec:
                    continue
                seen += 1
                desc = str(spec.get("description") or "")
                for value in spec["enum"]:
                    with self.subTest(tool=tool.name, param=pname):
                        self.assertIn(str(value), desc)
        self.assertGreater(seen, 0, "no enum'd parameter was checked")


class TheSpillLimitIsStatedWhereItIsPlannedAgainst(unittest.TestCase):
    """A threshold nobody can see is one every model rediscovers."""

    def test_bash_says_a_long_result_goes_to_a_file(self):
        from yvsai.core import overflow
        from yvsai.tools.builtin import Command

        d = Command.description
        self.assertIn(f"{overflow.LIMIT:,}", d)
        self.assertIn("grep", d.lower())

    def test_and_that_the_excerpt_favours_a_failure(self):
        """Worth knowing before you decide to re-run something narrower."""
        from yvsai.tools.builtin import Command

        self.assertIn("fail", Command.description.lower())

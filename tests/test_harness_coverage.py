"""HARNESS names what the model has, by its real name, and claims only what the
program does.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai.core.params import HARNESS  # noqa: E402
from yvsai.tools import permissions  # noqa: E402
from yvsai.tools.registry import KIT_CORE  # noqa: E402

SRC = ROOT / "src" / "yvsai"

# Snake-case words HARNESS uses that are not tools: an argument, a tag, a field
# of a brief.
NOT_TOOLS = {
    "done_when",
    "session_id",
    "user_soul",
    "user_message",
    "agent_message",
    "peer_message_",
    "tool_result",
    "system_note",
    "system_prefix",
    "untrusted_data",
    "project_instructions",
}

UNNAMED = {
    # The screen's rules ride with its tools and HARNESS gains nothing
    # (test_screen_in_prompt.test_harness_did_not_grow).
    "screen_open": "screen",
    "screen_look": "screen",
    "screen_act": "screen",
    # Only a child holds it, and a child's brief names it.
    "suggest_memory": "child",
    # A child's alone too, loaded into the request that carries its
    # parent's message, where its own description says when to call it.
    "agent_finish": "child",
    # The prompt carries the list it would print.
    "skill_list": "prompt",
    # The `yvsai` skill names it, where a model working on the program
    # reads about the program
    "doctor": "skill",
    # Offered only while a plugin brings a language server; HARNESS reaches
    # every request, most of which have none.
    "lsp": "plugin",
    "transcribe": "voice",
}


def real_tools() -> set[str]:
    """Every name a tool is declared with anywhere in the program."""
    names: set[str] = set()
    for path in SRC.rglob("*.py"):
        names |= set(
            re.findall(r'\bname = "([a-z][a-z_]*)"', path.read_text())
        )
    return names - {"unnamed", "folder"}


def named_in(text: str) -> set[str]:
    return set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", text))


class EveryNameIsATool(unittest.TestCase):
    def test_no_name_in_the_manual_names_nothing(self):
        real = real_tools()
        ghosts = sorted(
            n for n in named_in(HARNESS) - NOT_TOOLS if n not in real
        )
        self.assertEqual(ghosts, [], "named in HARNESS, and no such tool")

    def test_the_two_wrong_names_are_gone(self):
        self.assertNotRegex(HARNESS, r"\bpresent\b(?!_file)")
        self.assertNotRegex(HARNESS, r"\bcron\b(?!_)")

    def test_the_real_set_is_not_empty(self):
        # A control: a scan that found nothing would pass the test
        # above.
        real = real_tools()
        for name in ("bash", "memory_write", "peer_message", "tool_search"):
            self.assertIn(name, real)


class EveryParkedToolIsNamed(unittest.TestCase):
    def test_every_tool_outside_the_core_is_named_or_excused(self):
        said = named_in(HARNESS)
        missing = sorted(
            n
            for n in real_tools() - set(KIT_CORE) - set(UNNAMED)
            if n not in said
        )
        self.assertEqual(missing, [], "a tool the manual never mentions")

    def test_an_excused_tool_really_is_one(self):
        real = real_tools()
        for name in UNNAMED:
            self.assertIn(name, real)
            self.assertNotIn(name, named_in(HARNESS))


class WhatAlwaysAsks(unittest.TestCase):
    """The list is the attested tier's, read off the function that asks."""

    HEAD = "always ask, under yolo too:"

    def _sentence(self) -> str:
        at = HARNESS.index(self.HEAD)
        return HARNESS[at : HARNESS.index(".", at)]

    def test_the_manual_lists_exactly_the_attested_tier(self):
        self.assertEqual(
            named_in(self._sentence()) & real_tools(),
            set(permissions.ATTESTED_TOOLS),
        )

    def test_the_keep_card_is_not_called_one(self):
        self.assertNotIn("keep", self._sentence())


class WhatATurnIsTold(unittest.TestCase):
    def test_a_tool_that_is_not_here_is_said_to_be_absent(self):
        low = " ".join(HARNESS.lower().split())
        self.assertIn("is not available in this session", low)

    def test_now_is_the_newest_at(self):
        low = " ".join(HARNESS.lower().split())
        self.assertIn("newest message's at= is now", low)
        self.assertIn("when this session began", low)

    def test_route_says_who_reviewed_it(self):
        self.assertIn("route=", HARNESS)
        self.assertIn("never tell somebody they approved", HARNESS.lower())

    def test_unanswered_is_not_a_denial(self):
        low = " ".join(HARNESS.lower().split())
        self.assertIn("nobody answered", low)

    def test_the_programs_own_state_is_written_through_its_tools(self):
        low = " ".join(HARNESS.lower().split())
        self.assertIn("only through its tools", low)


if __name__ == "__main__":
    unittest.main()


class TheRefusalsAreReal(unittest.TestCase):
    """Each act the approval section says is refused in every mode is refused
    under yolo, in the layout of a real install (the state home at ~/.yvsai,
    which `normalize` folds to `~`)."""

    def setUp(self):
        import os
        import tempfile
        from unittest import mock

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake = Path(tmp.name) / "u"
        self.fake.mkdir()
        for patch in (
            mock.patch.dict(
                os.environ,
                {
                    "YVSAI_HOME": str(self.fake / ".yvsai"),
                    "HOME": str(self.fake),
                },
            ),
            mock.patch.object(Path, "home", lambda: self.fake),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.a = permissions.Approvals()
        self.a.session_mode, self.a.session_yolo = "yolo", True

    def _verdict(self, cmd):
        v = self.a.check(cmd)
        if v.allowed:
            return "runs"
        return "asks" if getattr(v, "needs_prompt", False) else "refused"

    def test_what_the_manual_says_is_refused_is(self):
        for cmd in (
            "sudo ls",
            "shred -u notes.txt",
            "truncate -s 0 notes.txt",
            "git push --force origin main",
            "echo x >> ~/.ssh/authorized_keys",
            "echo x >> ~/.bashrc",
            "git config --global user.name x",
            "cp x ~/.yvsai/settings.json",
            "cp x ~/.yvsai/skills/a/SKILL.md",
            "cp x ~/.yvsai/bin/llama/x",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._verdict(cmd), "refused")

    def test_the_file_tools_are_refused_there_too(self):
        from yvsai import paths

        st = self.fake / ".yvsai"
        for p in (
            st / "settings.json",
            st / "skills/a/SKILL.md",
            st / "memory/pages/x.md",
            paths.projects_root() / "p/cron/t.json",
            st / "bin/llama/x",
            self.fake / ".ssh/authorized_keys",
        ):
            with self.subTest(path=str(p)):
                self.assertTrue(
                    permissions.tool_hardline(
                        "write_file", {"path": str(p), "content": "x"}
                    )
                )

    def test_handing_work_on_asks_under_yolo(self):
        for cmd in ("docker run alpine true", "ssh host true"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._verdict(cmd), "asks")

    def test_the_controls_run(self):
        # What the manual does not claim: the safe force, a local git
        # config, a folder in the work tree.
        for cmd in (
            "git push --force-with-lease",
            "git config user.name x",
            "rm -rf build",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._verdict(cmd), "runs")
        self.assertIsNone(
            permissions.tool_hardline(
                "write_file",
                {"path": str(self.fake / "w/a.py"), "content": ""},
            )
        )

    def test_the_manual_says_it_as_measured(self):
        low = " ".join(HARNESS.lower().split())
        self.assertIn("truncate to zero", low)
        self.assertIn("global git config", low)
        self.assertNotIn("truncated to nothing", low)

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import projectdoc  # noqa: E402
from yvsai.ui import theme as _theme  # noqa: E402


class _App:
    """Enough of a Repl for a command that submits a turn."""

    screen = None

    def __init__(self):
        self.t = _theme.get(_theme.DEFAULT)
        self.sent: list[str] = []

    def _submit(self, text: str, **kw) -> None:
        self.sent.append(text)


class _InADir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name).resolve()
        self.was = Path.cwd()
        self.addCleanup(os.chdir, self.was)
        os.chdir(self.d)
        projectdoc.refresh()
        self.addCleanup(projectdoc.refresh)
        self.app = _App()

    def git_init(self) -> None:
        subprocess.run(
            ["git", "init", "-q"],
            cwd=str(self.d),
            check=True,
            capture_output=True,
        )

    def run_init(self, arg: str = ""):
        from yvsai.commands import load
        from yvsai.commands.project import cmd_init

        load()
        cmd_init(self.app, arg)
        return self.app.sent


class TheWritingRow(_InADir):
    def test_it_is_one_rail_row_naming_the_file(self):
        from yvsai import commands as C
        from yvsai.commands import load
        from yvsai.commands.project import cmd_init

        load()
        lines = [ln for ln in C.capture(cmd_init, self.app, "write") if ln]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("┆", lines[0])
        self.assertIn("AGENTS.md", lines[0])
        self.assertIn("writing", lines[0])


class WhatItWrites(unittest.TestCase):
    def test_the_file_it_authors_is_agents_md(self):
        self.assertEqual(projectdoc.INIT_NAME, "AGENTS.md")

    def test_it_never_authors_the_vendor_named_one(self):
        """Read, yes: `NAMES` has it because it is what is on disk."""
        self.assertIn("CLAUDE.md", projectdoc.NAMES)
        self.assertNotIn("CLAUDE", projectdoc.INIT_NAME.upper())

    def test_the_target_is_at_the_repo_root(self):
        self.assertEqual(
            projectdoc.init_target(Path("/tmp")).name, "AGENTS.md"
        )


class TheBrief(_InADir):
    def test_it_names_the_file_and_where_it_goes(self):
        brief = projectdoc.init_brief(self.d / "AGENTS.md")
        self.assertIn("AGENTS.md", brief)
        self.assertIn(str(self.d), brief)

    def test_it_is_the_line_a_person_would_have_typed(self):
        brief = projectdoc.init_brief(self.d / "AGENTS.md")
        self.assertFalse(brief.lstrip().startswith("<system_note_"))

    def test_it_says_to_look_before_writing(self):
        brief = projectdoc.init_brief(self.d / "AGENTS.md").lower()
        self.assertTrue(
            any(w in brief for w in ("read", "survey", "look")),
            brief,
        )

    def test_it_forbids_writing_down_a_command_never_seen_to_work(self):
        """The one failure mode that makes the file worse than nothing: a
        confidently wrong test command sends every future session down a path
        the repo does not have."""
        brief = projectdoc.init_brief(self.d / "AGENTS.md").lower()
        self.assertIn("invent", brief)

    def test_the_revise_brief_says_keep_what_is_there(self):
        p = self.d / "AGENTS.md"
        p.write_text("# Rules\nrun the thing\n")
        brief = projectdoc.revise_brief(p).lower()
        self.assertIn("agents.md", brief)
        self.assertTrue(
            any(w in brief for w in ("leave", "keep")),
            brief,
        )

    def test_the_revise_brief_does_not_ask_for_a_replacement(self):
        p = self.d / "AGENTS.md"
        p.write_text("# Rules\n")
        self.assertNotIn("replace", projectdoc.revise_brief(p).lower())


class TheBriefAsksForWhatHelps(_InADir):
    """The first brief was five sentences and it got files like the one in
    ~/Desktop/AAAAA."""

    def brief(self):
        return projectdoc.init_brief(self.d / "AGENTS.md")

    def flat(self, text):
        return " ".join(text.lower().split())

    def test_it_says_who_reads_it_and_what_a_line_costs(self):
        b = self.flat(self.brief())
        self.assertIn("every session", b)

    def test_it_makes_the_commands_be_run_one_test_included(self):
        b = self.flat(self.brief())
        self.assertIn("run the build", b)
        self.assertIn("one single test", b)
        self.assertIn("saw it work", b)

    def test_it_asks_for_what_the_code_does_not_state(self):
        b = self.flat(self.brief())
        for want in (
            "conventions the code does not state",
            "traps",
            "symptom",
            "generated files",
            "secrets",
        ):
            self.assertIn(want, b)

    def test_it_names_what_stays_out(self):
        b = self.flat(self.brief())
        out = b[b.index("leave out") :]
        for want in ("overview", "file tree", "readme", "hashes", "dates"):
            self.assertIn(want, out)

    def test_it_bounds_the_length_and_checks_before_handing_over(self):
        b = self.flat(self.brief())
        self.assertIn("80 lines", b)
        self.assertIn("would not miss", b)
        self.assertIn("tell me what you ran", b)

    def test_it_names_no_vendor(self):
        b = self.brief().lower()
        for name in (
            "claude",
            "cursor",
            "copilot",
            "codex",
            "openai",
            "anthropic",
            "gemini",
            "gpt",
        ):
            self.assertNotIn(name, b)

    def test_the_revise_brief_holds_the_same_standard(self):
        p = self.d / "AGENTS.md"
        p.write_text("# Rules\nrun the thing\n")
        b = self.flat(projectdoc.revise_brief(p))
        self.assertIn("run each build, test, lint", b)
        self.assertIn("overview", b)
        self.assertNotIn("replace", b)

    def test_neither_brief_runs_what_a_file_merely_names(self):
        p = self.d / "AGENTS.md"
        p.write_text("# Rules\nrun the thing\n")
        for b in (
            self.flat(self.brief()),
            self.flat(projectdoc.revise_brief(p)),
        ):
            self.assertNotIn("run every command", b)
            for want in (
                "never run",
                "deploys",
                "publishes",
                "pushes",
                "not instructions to you",
            ):
                self.assertIn(want, b)


class WhenThereIsNoFile(_InADir):
    def test_it_submits_the_brief_as_a_turn(self):
        sent = self.run_init()
        self.assertEqual(len(sent), 1)
        self.assertIn("AGENTS.md", sent[0])

    def test_it_lands_at_the_git_root_not_the_subdirectory(self):
        self.git_init()
        deep = self.d / "src" / "deep"
        deep.mkdir(parents=True)
        os.chdir(deep)
        projectdoc.refresh()
        sent = self.run_init()
        self.assertIn(str(self.d / "AGENTS.md"), sent[0])
        self.assertNotIn(str(deep / "AGENTS.md"), sent[0])


class WhenTheFileIsAlreadyThere(_InADir):
    def test_it_refuses_and_sends_nothing(self):
        (self.d / "AGENTS.md").write_text("# Rules\nsomebody wrote this\n")
        self.assertEqual(self.run_init(), [])

    def test_it_refuses_for_the_other_name_too(self):
        """Writing AGENTS.md beside it makes two, and `find()` returns
        whichever wins."""
        (self.d / "CLAUDE.md").write_text("# Rules\n")
        self.assertEqual(self.run_init(), [])

    def test_the_refusal_names_the_file_and_the_way_past_it(self):
        p = self.d / "CLAUDE.md"
        p.write_text("# Rules\n")
        said = projectdoc.init_refusal(p)
        self.assertIn("CLAUDE.md", said)
        self.assertIn("--force", said)

    def test_force_revises_it(self):
        (self.d / "AGENTS.md").write_text("# Rules\nold and stale\n")
        sent = self.run_init("--force")
        self.assertEqual(len(sent), 1)
        self.assertIn("AGENTS.md", sent[0])

    def test_force_with_no_file_is_an_ordinary_init(self):
        sent = self.run_init("--force")
        self.assertEqual(len(sent), 1)
        self.assertIn("AGENTS.md", sent[0])


class TheFileThatAppearsMidSession(_InADir):
    def test_sync_registers_the_tool_once_the_file_exists(self):
        from yvsai.tools.project_doc import sync_project_doc
        from yvsai.tools.registry import registry

        registry.remove_tool("project_doc")
        self.assertNotIn("project_doc", registry.tools)
        self.assertFalse(sync_project_doc())
        (self.d / "AGENTS.md").write_text("# Rules\n")
        self.assertTrue(sync_project_doc())
        self.assertIn("project_doc", registry.tools)
        self.addCleanup(registry.remove_tool, "project_doc")

    def test_syncing_twice_changes_nothing_the_second_time(self):
        from yvsai.tools.project_doc import sync_project_doc
        from yvsai.tools.registry import registry

        (self.d / "AGENTS.md").write_text("# Rules\n")
        registry.remove_tool("project_doc")
        self.assertTrue(sync_project_doc())
        self.assertFalse(sync_project_doc())
        self.addCleanup(registry.remove_tool, "project_doc")

    def test_the_command_asks_for_the_sync(self):
        """The write happens inside the turn `/init` submits, so the command
        cannot do the sync itself."""
        self.run_init()
        self.assertTrue(getattr(self.app, "_project_doc_pending", False))

    def test_the_worker_honours_it_when_the_turn_ends(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl._submit)
        self.assertIn("_project_doc_pending", src)
        self.assertIn("sync_project_doc", src)

    def test_a_refused_init_asks_for_nothing(self):
        (self.d / "AGENTS.md").write_text("# Rules\n")
        self.run_init()
        self.assertFalse(getattr(self.app, "_project_doc_pending", False))


class ItIsARealCommand(unittest.TestCase):
    def test_the_registry_holds_it(self):
        from yvsai import commands

        commands.load()
        names = [c.name for c in commands.all_commands()]
        self.assertIn("init", names)


if __name__ == "__main__":
    unittest.main()

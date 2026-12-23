"""soul.md: the system prompt as a file."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path


def _restore_home(prev) -> None:
    import os

    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.store import soul  # noqa: E402


class SoulFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        _prev_home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        # restore, never pop: the suite's sandbox lives in this
        # variable and deleting it sends every test after this one to
        # the real ~/.yvsai
        self.addCleanup(_restore_home, _prev_home)
        soul.store._text = None
        self.addCleanup(setattr, soul.store, "_text", None)

    # -- creation ---------------------------------------------------------

    def test_created_on_first_use(self):
        p = soul.store.ensure()
        self.assertTrue(p.exists())
        self.assertEqual(p, paths.home() / "soul.md")

    def test_it_lands_in_the_yvsai_home_not_the_working_directory(self):
        """Nothing is ever written to the directory yvsai is launched from."""
        soul.store.ensure()
        self.assertNotIn(str(Path.cwd()), str(soul.store.path().parent))

    # -- comments ---------------------------------------------------------

    def test_comments_never_reach_the_model(self):
        soul.store.ensure()
        text = soul.store.text()
        self.assertNotIn("<!--", text)
        self.assertNotIn("-->", text)
        self.assertNotIn("soul.md — who this assistant is", text)

    def test_the_file_is_bigger_than_what_is_sent(self):
        soul.store.ensure()
        st = soul.store.stats()
        self.assertGreater(
            st["comment_chars"], 200, "the file should explain itself"
        )
        self.assertEqual(soul.store.text(), soul.strip(soul.default_text()))

    def test_setting_a_prompt_keeps_the_instructions(self):
        soul.store.ensure()
        soul.store.write("You are a laconic build engineer.")
        self.assertIn("<!--", soul.store.raw())
        self.assertEqual(
            soul.store.text(), "You are a laconic build engineer."
        )

    # -- migration --------------------------------------------------------

    def test_a_tuned_prompt_survives_the_move_from_settings(self):
        tuned = "You are terse and you never apologise."
        soul.store.ensure(migrate=tuned)
        self.assertEqual(soul.store.text(), tuned)

    def test_migration_does_not_overwrite_an_existing_file(self):
        soul.store.write("already mine")
        soul.store.ensure(migrate="should not appear")
        self.assertEqual(soul.store.text(), "already mine")

    # -- failure modes ----------------------------------------------------

    def test_a_missing_file_falls_back_rather_than_going_silent(self):
        """An empty system prompt would change the assistant's character with
        nothing on screen to say why."""
        soul.store.ensure()
        soul.store.path().unlink()
        self.assertTrue(soul.store.refresh().startswith("You are"))

    def test_a_file_of_only_comments_is_reported(self):
        soul.store.path().parent.mkdir(parents=True, exist_ok=True)
        soul.store.path().write_text("<!-- I deleted everything -->")
        self.assertEqual(soul.store.refresh(), "")
        self.assertIn("no content", soul.store.error)

    def test_reset_restores_the_shipped_default(self):
        soul.store.write("something else")
        soul.store.reset()
        self.assertEqual(soul.store.text(), soul.strip(soul.default_text()))
        self.assertIn("<!--", soul.store.raw())

    def test_absurdly_long_prompts_are_bounded(self):
        soul.store.write("x" * (soul.MAX_CHARS * 2))
        self.assertLessEqual(len(soul.store.text()), soul.MAX_CHARS)

    # -- caching ----------------------------------------------------------

    def test_text_is_a_snapshot_not_a_read_per_turn(self):
        soul.store.ensure()
        first = soul.store.text()
        soul.store.path().write_text("edited behind our back")
        self.assertEqual(soul.store.text(), first)  # unchanged until asked
        self.assertEqual(soul.store.refresh(), "edited behind our back")


class ShippedDefault(unittest.TestCase):
    """The default prompt ships as markdown, not as a Python constant."""

    def _shipped(self):
        from importlib import resources

        return resources.files("yvsai.data") / "soul.md"

    def test_it_ships_as_package_data(self):
        self.assertTrue(
            self._shipped().is_file(),
            "src/yvsai/data/soul.md should ship with the package",
        )

    def test_default_text_is_that_file_verbatim(self):
        self.assertEqual(soul.default_text(), self._shipped().read_text())

    def test_it_explains_itself_and_still_says_something(self):
        raw = soul.default_text()
        body = soul.strip(raw)
        self.assertGreater(
            len(raw) - len(body),
            200,
            "the file should carry its own editing instructions",
        )
        self.assertTrue(body, "and still send an actual prompt")

    def test_a_broken_install_still_has_a_prompt(self):

        def boom():
            raise OSError("package data unreadable")

        orig, soul._read_shipped = soul._read_shipped, boom
        self.addCleanup(setattr, soul, "_read_shipped", orig)
        self.assertTrue(soul.strip(soul.default_text()))

    def test_the_voice_presets_are_gone(self):
        from yvsai.core import params

        self.assertFalse(hasattr(params, "SYSTEM_PROMPTS"))

    def test_the_shipped_persona_knows_whose_tool_this_is(self):
        body = soul.strip(soul.default_text()).lower()
        self.assertIn("person you are talking to", body)
        self.assertIn("not a company", body)
        self.assertNotIn("you are yvs agent", body)  # env block owns the name

    def test_the_shipped_persona_is_generic_not_the_authors(self):
        body = soul.strip(soul.default_text()).lower()
        self.assertNotIn("a little dry", body)
        self.assertNotIn("candid", body)
        self.assertNotIn("your voice:", body)

    def test_the_header_lists_the_blocks_the_prompt_really_has(self):
        """The editing header named a `lessons` block that no longer exists and
        left out the project file, the advisor rules and the goal; it lists
        what `_system_blocks` assembles, in its order."""
        raw = soul.default_text()
        header = raw[: raw.index("-->")].lower()
        self.assertNotIn("lessons", header)
        # the order is asked of the list itself, since "environment" is
        # also the block the name paragraph above it points at
        header = header[header.index("in this order") :]
        for block in (
            "project",
            "environment",
            "harness",
            "advisor",
            "skills",
            "mcp",
            "memory",
            "goal",
        ):
            self.assertIn(block, header)
        self.assertLess(header.index("project"), header.index("environment"))
        self.assertLess(header.index("harness"), header.index("goal"))

    def test_the_shipped_persona_puts_nothing_out_of_scope(self):
        body = soul.strip(soul.default_text()).lower()
        self.assertTrue(
            any(w in body for w in ("in scope", "anything")),
            "the persona should not read as narrow",
        )

    def test_no_vendor_names_in_the_shipped_prompt(self):
        """Invariant: the client is model agnostic."""
        low = soul.default_text().lower()
        for name in (
            "gpt",
            "claude",
            "llama",
            "gemini",
            "mistral",
            "qwen",
            "openai",
            "anthropic",
        ):
            self.assertNotIn(name, low)


if __name__ == "__main__":
    unittest.main()

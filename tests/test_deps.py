"""What the machine is missing, and the command that would fix it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import deps  # noqa: E402


def have(*names):
    """A `which` that finds exactly these."""
    return lambda n: f"/usr/bin/{n}" if n in names else None


class AnEquivalentSatisfiesTheNeed(unittest.TestCase):
    def setUp(self):
        self.clip = next(n for n in deps.NEEDS if n.key == "clipboard")
        self.ask = next(n for n in deps.NEEDS if n.key == "askpass")

    def test_any_one_clipboard_reader_is_enough(self):
        for one in ("xclip", "wl-paste", "xsel"):
            self.assertTrue(
                deps.satisfied(self.clip, have(one)), f"{one} not accepted"
            )

    def test_none_of_them_is_a_miss(self):
        self.assertFalse(deps.satisfied(self.clip, have("git")))

    def test_kdialog_answers_the_askpass_need_as_zenity_does(self):
        self.assertTrue(deps.satisfied(self.ask, have("kdialog")))
        self.assertTrue(deps.satisfied(self.ask, have("zenity")))


class WhatGetsInstalled(unittest.TestCase):
    def test_only_the_missing_ones_appear(self):
        # git present, clipboard absent: one package, not two.
        gone = deps.missing(have("git", "pdftoppm"))
        keys = {n.key for n in gone}
        self.assertNotIn("git", keys)
        self.assertNotIn("poppler", keys)
        self.assertIn("clipboard", keys)

    def test_the_clipboard_package_follows_the_session(self):
        clip = [n for n in deps.NEEDS if n.key == "clipboard"]
        self.assertEqual(
            deps.apt_packages(clip, {"XDG_SESSION_TYPE": "wayland"}),
            ["wl-clipboard"],
        )
        self.assertEqual(
            deps.apt_packages(clip, {"XDG_SESSION_TYPE": "x11"}), ["xclip"]
        )

    def test_one_privileged_line_for_all_the_system_packages(self):
        gone = [n for n in deps.NEEDS if n.key in ("git", "poppler", "pandoc")]
        p = deps.plan(gone, have("apt-get"), {})
        self.assertEqual(p.apt, "apt-get install -y git poppler-utils pandoc")
        self.assertEqual(p.pip, [])

    def test_the_manager_is_whichever_is_here(self):
        gone = [n for n in deps.NEEDS if n.key == "git"]
        self.assertTrue(
            deps.plan(gone, have("pacman"), {}).apt.startswith("pacman -S")
        )
        self.assertTrue(
            deps.plan(gone, have("dnf"), {}).apt.startswith("dnf install")
        )

    def test_no_known_manager_says_so_rather_than_guessing(self):
        gone = [n for n in deps.NEEDS if n.key == "git"]
        p = deps.plan(gone, have("sh"), {})
        self.assertEqual(p.apt, "")
        self.assertTrue(any("by hand" in m for m in p.manual))

    def test_nothing_missing_is_an_empty_plan(self):
        p = deps.plan([], have("apt-get"), {})
        self.assertEqual((p.apt, p.pip, p.npm, p.manual), ("", [], [], []))


class TheDocumentSkillsHelpersFollowTheSkills(unittest.TestCase):
    FOR_DOCS = (
        "poppler",
        "libreoffice",
        "pandoc",
        "tesseract",
        "venv",
        "skill-python",
        "skill-node",
    )

    def setUp(self):
        import os
        import tempfile

        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp(prefix="yvsai-deps-")
        self.addCleanup(self._restore)

    def _restore(self):
        import os

        if self.prev is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self.prev

    def test_a_home_without_them_is_not_offered_their_helpers(self):
        keys = {n.key for n in deps.missing(have())}
        for k in self.FOR_DOCS:
            self.assertNotIn(k, keys)
        # The control: the program's own needs are still asked.
        self.assertIn("git", keys)

    def test_a_home_that_kept_one_still_is(self):
        from yvsai import paths

        d = paths.skills_dir() / "xlsx"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\nname: xlsx\n---\n")
        keys = {n.key for n in deps.missing(have())}
        self.assertIn("skill-python", keys)
        self.assertIn("libreoffice", keys)


class ThePythonHalfNeedsNoRoot(unittest.TestCase):
    def test_it_goes_into_its_own_environment(self):
        cmds = deps.venv_commands(["pypdf"])
        self.assertTrue(any("-m venv" in c for c in cmds))
        self.assertTrue(any(c.endswith("install pypdf") for c in cmds))
        for c in cmds:
            self.assertNotIn("sudo", c)
        # Under the yvsai home, never the system interpreter: Debian
        # and Ubuntu mark theirs externally managed and refuse the
        # install.
        self.assertIn("skills-venv", cmds[0])

    def test_the_packages_are_the_ones_the_skills_import(self):
        need = next(n for n in deps.NEEDS if n.key == "skill-python")
        for mod in ("openpyxl", "pypdf", "pdfplumber", "lxml", "PIL"):
            self.assertIn(mod, need.imports)
        self.assertIn("Pillow", need.packages)


class SettingsAreNotPackages(unittest.TestCase):
    """Two needs no package manager can answer, so they are explained."""

    def test_they_carry_a_line_to_run_rather_than_a_package(self):
        for key in ("userns", "linger"):
            need = next(n for n in deps.NEEDS if n.key == key)
            self.assertEqual(need.kind, deps.SYS)
            self.assertFalse(need.packages)
            self.assertTrue(need.note)

    def test_they_reach_the_plan_as_manual_steps(self):
        gone = [n for n in deps.NEEDS if n.key in ("userns", "linger")]
        p = deps.plan(gone, have("apt-get"), {})
        self.assertEqual(p.apt, "")
        self.assertEqual(len(p.manual), 2)


class EachNeedIsListedOnce(unittest.TestCase):
    """Two rows with one key is two answers to "is this installed"."""

    def test_no_key_appears_twice(self):
        from collections import Counter

        dupes = [
            k for k, c in Counter(n.key for n in deps.NEEDS).items() if c > 1
        ]
        self.assertEqual(dupes, [], "two rows for one need")


class EveryNeedSaysWhatItIsFor(unittest.TestCase):
    # Asked of something other than an executable on PATH
    SPECIAL = {"venv", "userns", "linger", "keyring"}

    def test_because_the_list_is_read_by_a_person(self):
        for n in deps.NEEDS:
            self.assertTrue(n.why, n.key)
            self.assertTrue(
                n.probes
                or n.imports
                or n.key in self.SPECIAL
                or n.kind == deps.NPM,
                f"{n.key} has no way to be probed",
            )


if __name__ == "__main__":
    unittest.main()

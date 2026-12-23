"""A skill's own script runs; the skills folder is still not written."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Gate(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        self.home = Path(tempfile.mkdtemp())
        os.environ["YVSAI_HOME"] = str(self.home)
        self.addCleanup(self._restore)
        from yvsai.tools import permissions as P

        self.P = P
        self.skills = str(self.home / "skills")
        a = P.approvals
        self.addCleanup(setattr, a, "session_mode", a.session_mode)
        self.addCleanup(setattr, a, "session_yolo", a.session_yolo)
        a.session_mode, a.session_yolo = "yolo", True

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def refused(self, cmd: str) -> bool:
        v = self.P.approvals.check(cmd)
        return (not v.allowed) and "BLOCKED" in (v.reason or "")


class AScriptOfASkillRuns(_Gate):
    def test_through_an_interpreter(self):
        for cmd in (
            f"python3 {self.skills}/pdf/scripts/fill.py form.pdf",
            f"bash {self.skills}/debugging/find-polluter.sh tests",
            f"node {self.skills}/pptx/scripts/html2pptx.js deck.html",
            f"cd /tmp && python {self.skills}/xlsx/scripts/recalc.py out.xlsx 30",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd))

    def test_after_a_timeout(self):
        self.assertFalse(
            self.refused(f"timeout 60 python3 {self.skills}/pdf/scripts/x.py")
        )

    def test_by_its_own_path(self):
        self.assertFalse(self.refused(f"{self.skills}/pdf/scripts/run.sh a b"))

    def test_by_the_home_shorthand(self):
        home = str(Path.home())
        if not self.skills.startswith(home):
            self.skipTest("the throwaway home is not under ~")
        short = self.skills.replace(home, "~")
        self.assertFalse(self.refused(f"python3 {short}/pdf/scripts/x.py"))


class TheFolderIsStillNotWritten(_Gate):
    def test_a_write_beside_a_run_is_refused(self):
        for cmd in (
            f"python3 {self.skills}/pdf/scripts/x.py > {self.skills}/pdf/out",
            f"python3 {self.skills}/pdf/scripts/x.py --out {self.skills}/x.md",
            f"cd {self.skills}/pdf && python3 scripts/x.py",
            f"cp evil.py {self.skills}/pdf/scripts/x.py",
            f"tee {self.skills}/pdf/SKILL.md < new.md",
            f"rm -rf {self.skills}/pdf",
            f"echo x >| {self.skills}/pdf/SKILL.md",
            f"echo x >& {self.skills}/pdf/SKILL.md",
            f"echo x &>{self.skills}/pdf/SKILL.md",
            f"command time -o {self.skills}/pdf/SKILL.md ls",
            f"time -o {self.skills}/pdf/SKILL.md ls",
            f"env -S {self.skills}/pdf/scripts/x.sh",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd))

    def test_a_draft_s_script_is_not_a_skill_s(self):
        """`.drafts/` holds what the model proposed and nobody accepted."""
        self.assertTrue(
            self.refused(f"bash {self.skills}/.drafts/x/scripts/go.sh")
        )


class AFolderThatOnlyStartsTheSameIsAnotherFolder(_Gate):
    def test_the_skills_venv_is_not_the_skills_folder(self):
        venv = self.skills + "-venv"
        self.assertFalse(self.refused(f"{venv}/bin/python3 /tmp/x.py"))
        self.assertFalse(self.refused(f"{venv}/bin/pip install pypdf"))

    def test_the_folder_itself_is_still_matched(self):
        self.assertTrue(self.refused(f"touch {self.skills}"))
        self.assertTrue(self.refused(f"touch {self.skills}/x"))

    def test_a_glob_that_reaches_it_is_still_matched(self):
        """The boundary is "no name character follows", not a list of what may:
        `skills*` and `skills{,-venv}` reach the folder."""
        for cmd in (
            f"rm -rf {self.skills}*",
            f"rm -rf {self.skills}{{,-venv}}",
            f"rm -rf {self.skills}?",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd))


class AnInterpreterFlagThatCarriesCodeIsNotARun(_Gate):
    """`perl -pi -es/a/b/ …/SKILL.md` edits the file in place and `python3
    -cexec(…) …/x.py` runs code that is not the script, the path an argument
    beside it; any flag took the first cut past the folder."""

    def test_those_are_refused(self):
        for cmd in (
            f"perl -pi -es/a/b/ {self.skills}/pdf/SKILL.md",
            f"perl -i {self.skills}/pdf/SKILL.md",
            f"ruby -i.bak -pe1 {self.skills}/pdf/SKILL.md",
            f"python3 -cexec(1) {self.skills}/pdf/scripts/x.py",
            f"python3 -m shutil {self.skills}/pdf/scripts/x.py",
            f"node --eval=1 {self.skills}/pdf/scripts/x.js",
            f"sh -c {self.skills}/pdf/scripts/x.sh",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd))

    def test_a_flag_that_carries_nothing_still_runs(self):
        for cmd in (
            f"python3 -u {self.skills}/pdf/scripts/x.py",
            f"python3 -B -u {self.skills}/pdf/scripts/x.py",
            f"bash -x {self.skills}/pdf/scripts/x.sh",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd))


class ARunPathTheShellRewritesIsNotARun(_Gate):
    """The exemption is for a path the text names."""

    def test_it_is_refused(self):
        for cmd in (
            f"python3 {self.skills}/$X/run.py",
            f"bash {self.skills}/pdf/scripts/*",
            f"python3 {self.skills}/p?f/scripts/x.py",
            f"python3 {self.skills}/pdf/../../x.py",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd))


if __name__ == "__main__":
    unittest.main()

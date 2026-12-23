"""Installing a skill from somewhere else."""

from __future__ import annotations

import io
import sys
import tarfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import skill_install as si  # noqa: E402

SKILL = """---
name: pdf-processing
description: Extract text and tables from PDF files.
license: MIT
allowed-tools: Bash(python:*) Read Write
---

# PDF Processing

Run scripts/fill.py to fill a form.
"""


def _tar(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


REPO = {
    "repo-main/pdf/SKILL.md": SKILL.encode(),
    "repo-main/pdf/references/api.md": b"# api notes",
    "repo-main/pdf/scripts/fill.py": b"print('hi')",
    "repo-main/other/SKILL.md": b"---\nname: other\ndescription: Another one.\n---\n\nbody",
    "repo-main/README.md": b"not a skill",
}


class FindingSkillsInAnArchive(unittest.TestCase):
    def test_it_finds_every_skill(self):
        found = si.find_skills(_tar(REPO))
        self.assertEqual({c.name for c in found}, {"pdf-processing", "other"})

    def test_the_name_comes_from_the_frontmatter_not_the_folder(self):
        c = next(
            c for c in si.find_skills(_tar(REPO)) if c.name == "pdf-processing"
        )
        self.assertEqual(
            c.description, "Extract text and tables from PDF files."
        )

    def test_only_the_skill_and_its_support_directories_come_along(self):
        c = next(
            c for c in si.find_skills(_tar(REPO)) if c.name == "pdf-processing"
        )
        names = set(c.payload)
        self.assertEqual(
            names, {"SKILL.md", "references/api.md", "scripts/fill.py"}
        )

    def test_executable_content_is_identified(self):
        c = next(
            c for c in si.find_skills(_tar(REPO)) if c.name == "pdf-processing"
        )
        self.assertEqual(c.scripts, ["scripts/fill.py"])

    def test_an_archive_with_no_skill_is_reported_not_guessed(self):
        self.assertEqual(si.find_skills(_tar({"r/README.md": b"x"})), [])


class ItNeverGrantsWhatTheFileAsksFor(unittest.TestCase):
    def test_the_request_is_surfaced(self):
        c = next(
            c for c in si.find_skills(_tar(REPO)) if c.name == "pdf-processing"
        )
        self.assertIn("Bash(python:*)", c.requested_tools)

    def test_but_nothing_is_granted(self):
        import tempfile

        from yvsai.tools.permissions import approvals

        before = set(approvals.permanent) | set(approvals._tool_permanent)
        c = next(
            c for c in si.find_skills(_tar(REPO)) if c.name == "pdf-processing"
        )
        with tempfile.TemporaryDirectory() as tmp:
            si.install(c, Path(tmp))
        after = set(approvals.permanent) | set(approvals._tool_permanent)
        self.assertEqual(
            before, after, "installing a skill granted a permission"
        )

    def test_the_field_is_not_written_into_the_index(self):
        """Nothing downstream should be able to read it as a grant later."""
        self.assertFalse(
            hasattr(si.Candidate("n", "d", "", {}, [], ""), "grant")
        )


class AnArchiveCannotWriteOutsideTheSkill(unittest.TestCase):
    """The whole reason this is not shutil.unpack_archive."""

    def _payload(self, path):
        tar = _tar(
            {
                "r/s/SKILL.md": b"---\nname: s\ndescription: A skill.\n---\n\nbody",
                path: b"pwned",
            }
        )
        found = si.find_skills(tar)
        return set(found[0].payload) if found else set()

    def test_parent_traversal_is_dropped(self):
        self.assertNotIn(
            "../../../.bashrc", self._payload("r/s/../../../.bashrc")
        )

    def test_an_absolute_path_is_dropped(self):
        self.assertNotIn("/etc/passwd", self._payload("/etc/passwd"))

    def test_a_symlink_entry_is_dropped(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            body = b"---\nname: s\ndescription: A skill.\n---\n\nbody"
            info = tarfile.TarInfo("r/s/SKILL.md")
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))
            link = tarfile.TarInfo("r/s/references/evil")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            tf.addfile(link)
        found = si.find_skills(buf.getvalue())
        self.assertNotIn("references/evil", found[0].payload)

    def test_installing_writes_only_inside_the_skill_directory(self):
        import tempfile

        c = next(
            c for c in si.find_skills(_tar(REPO)) if c.name == "pdf-processing"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = si.install(c, root)
            written = [p for p in root.rglob("*") if p.is_file()]
            self.assertTrue(all(str(p).startswith(str(dest)) for p in written))


class SourcesResolve(unittest.TestCase):
    def test_owner_repo(self):
        self.assertEqual(
            si.tarball_url("block/agent-skills"),
            "https://codeload.github.com/block/agent-skills/tar.gz/HEAD",
        )

    def test_owner_repo_with_a_path_selects_the_skill(self):
        url, want = si.parse_source("anthropics/skills/document-skills/pdf")
        self.assertEqual(
            url, "https://codeload.github.com/anthropics/skills/tar.gz/HEAD"
        )
        self.assertEqual(want, "document-skills/pdf")

    def test_a_full_github_url_works_too(self):
        url, _ = si.parse_source("https://github.com/block/agent-skills")
        self.assertIn("codeload.github.com/block/agent-skills", url)

    def test_something_that_is_not_a_repo_is_refused(self):
        with self.assertRaises(ValueError):
            si.parse_source("just-a-word")


class BlockScalarDescriptions(unittest.TestCase):
    """YAML lets a value spill onto following lines with `>` or `|`, and real
    skills use it."""

    FOLDED = b"""---
name: academy-guide
description: >
  Teaches a topic step by step, with exercises
  and a final review.
---

body
"""
    LITERAL = b"""---
name: claude-api
description: |-
  Reference for the API.
  Covers models and pricing.
---

body
"""

    def _desc(self, raw):
        return si._frontmatter(raw)[1]

    def test_a_folded_scalar_is_joined_into_one_line(self):
        self.assertEqual(
            self._desc(self.FOLDED),
            "Teaches a topic step by step, with exercises and a final review.",
        )

    def test_a_literal_scalar_loses_no_content(self):
        """The line breaks go but nothing after the first line may vanish,
        which is what happened before."""
        d = self._desc(self.LITERAL)
        self.assertIn("Reference for the API.", d)
        self.assertIn("Covers models and pricing", d)

    def test_the_marker_never_becomes_the_description(self):
        for raw in (self.FOLDED, self.LITERAL):
            with self.subTest():
                self.assertNotIn(
                    self._desc(raw).strip(), (">", "|", "|-", ">-")
                )

    def test_a_plain_value_is_unaffected(self):
        self.assertEqual(
            self._desc(b"---\nname: n\ndescription: One line.\n---\n\nbody"),
            "One line.",
        )

    def test_the_index_parser_agrees(self):
        """skills.py has its own parser and feeds the same field."""
        from yvsai.store.skills import _parse_fm

        block = "name: academy-guide\ndescription: >\n  Teaches a topic\n  step by step."
        self.assertEqual(
            _parse_fm(block)["description"], "Teaches a topic step by step."
        )


class InstallingAWholeSet(unittest.TestCase):
    """Real repositories are collections. obra/superpowers holds fourteen
    skills two directories deep, anthropics/skills twenty."""

    MANY = {
        "r-main/skills/alpha/SKILL.md": b"---\nname: alpha\ndescription: The first one.\n---\n\nbody",
        "r-main/skills/beta/SKILL.md": b"---\nname: beta\ndescription: The second one.\n---\n\nbody",
        "r-main/skills/beta/scripts/go.sh": b"echo hi",
        "r-main/skills/gamma/SKILL.md": b"---\nname: gamma\ndescription: The third one.\n---\n\nbody",
    }

    def test_all_of_them_are_found(self):
        self.assertEqual(
            {c.name for c in si.find_skills(_tar(self.MANY))},
            {"alpha", "beta", "gamma"},
        )

    def test_install_all_writes_every_one(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            done = si.install_all(si.find_skills(_tar(self.MANY)), root)
            self.assertEqual(len(done), 3)
            for name in ("alpha", "beta", "gamma"):
                self.assertTrue((root / name / "SKILL.md").is_file())

    def test_it_reports_what_it_skipped_rather_than_failing(self):
        """One bad skill in a repository of twenty should not lose the other
        nineteen, and silently dropping it is worse than either."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "beta").mkdir()
            (root / "beta" / "SKILL.md").write_text("mine, already here")
            done, skipped = si.install_all(
                si.find_skills(_tar(self.MANY)), root, report=True
            )
            self.assertEqual({d.name for d in done}, {"alpha", "gamma"})
            self.assertEqual([s[0] for s in skipped], ["beta"])

    def test_an_existing_skill_is_never_overwritten(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "alpha").mkdir()
            (root / "alpha" / "SKILL.md").write_text("do not clobber me")
            si.install_all(si.find_skills(_tar(self.MANY)), root)
            self.assertEqual(
                (root / "alpha" / "SKILL.md").read_text(), "do not clobber me"
            )

    def test_scripts_across_the_set_are_still_reported(self):
        cs = si.find_skills(_tar(self.MANY))
        with_scripts = {c.name: c.scripts for c in cs if c.scripts}
        self.assertEqual(with_scripts, {"beta": ["scripts/go.sh"]})


def _tar_modes(entries: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, (data, mode) in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _skill(name: str, desc: str, body: str = "body") -> bytes:
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}".encode()


class TheWholeSkillComesAlong(unittest.TestCase):
    """A skill is its folder, not SKILL.md and four folder names."""

    REPO = {
        "r-main/skills/debugging/SKILL.md": _skill(
            "debugging", "Use when a test fails."
        ),
        "r-main/skills/debugging/root-cause-tracing.md": b"trace it",
        "r-main/skills/debugging/find-polluter.sh": b"#!/bin/sh\necho",
        "r-main/skills/debugging/agents/grader.md": b"grade",
        "r-main/skills/debugging/eval-viewer/view.py": b"print(1)",
        "r-main/skills/debugging/.git/HEAD": b"ref",
        "r-main/skills/debugging/node_modules/x/index.js": b"x",
        "r-main/README.md": b"the repo's readme, not the skill's",
    }

    def setUp(self):
        (self.c,) = si.find_skills(_tar(self.REPO))

    def test_files_beside_skill_md_come_along(self):
        for rel in ("root-cause-tracing.md", "find-polluter.sh"):
            self.assertIn(rel, self.c.payload)

    def test_folders_of_any_name_come_along(self):
        for rel in ("agents/grader.md", "eval-viewer/view.py"):
            self.assertIn(rel, self.c.payload)

    def test_a_repository_s_own_plumbing_does_not(self):
        for rel in (".git/HEAD", "node_modules/x/index.js"):
            self.assertNotIn(rel, self.c.payload)

    def test_nothing_outside_the_skill_folder_does(self):
        self.assertNotIn("README.md", self.c.payload)
        self.assertNotIn("../README.md", self.c.payload)


class ABundleStaysTogether(unittest.TestCase):
    """A SKILL.md ends the walk: what is under it is that skill's, sub-skills
    and their scripts included, and the bundle installs as ONE folder."""

    REPO = {
        "r-main/pack/SKILL.md": _skill(
            "pack", "Use for pack work.", "Read alpha/SKILL.md or beta."
        ),
        "r-main/pack/alpha/SKILL.md": _skill("alpha", "Use for alpha."),
        "r-main/pack/alpha/scripts/run.py": b"print('a')",
        "r-main/pack/beta/SKILL.md": _skill("beta", "Use for beta."),
        "r-main/pack/beta/scripts/go.sh": b"echo b",
        "r-main/pack/shared/util.py": b"X = 1",
        "r-main/solo/SKILL.md": _skill("solo", "Use alone."),
    }

    def found(self, want=None):
        return {c.name: c for c in si.find_skills(_tar(self.REPO), want)}

    def test_a_sub_skill_is_not_a_skill_of_its_own(self):
        self.assertEqual(set(self.found()), {"pack", "solo"})

    def test_the_bundle_carries_its_sub_skills_and_their_scripts(self):
        pack = self.found()["pack"]
        for rel in (
            "alpha/SKILL.md",
            "alpha/scripts/run.py",
            "beta/SKILL.md",
            "beta/scripts/go.sh",
            "shared/util.py",
        ):
            self.assertIn(rel, pack.payload)

    def test_it_says_which_skills_are_inside(self):
        pack = self.found()["pack"]
        self.assertEqual(
            [(s.path, s.name) for s in pack.subskills],
            [("alpha", "alpha"), ("beta", "beta")],
        )

    def test_its_scripts_are_named_wherever_they_sit(self):
        pack = self.found()["pack"]
        self.assertEqual(
            pack.scripts,
            ["alpha/scripts/run.py", "beta/scripts/go.sh", "shared/util.py"],
        )

    def test_installing_it_by_its_path_keeps_it_whole(self):
        import tempfile

        (pack,) = si.find_skills(_tar(self.REPO), "pack")
        with tempfile.TemporaryDirectory() as tmp:
            dest = si.install(pack, Path(tmp))
            self.assertTrue((dest / "alpha" / "scripts" / "run.py").is_file())
            self.assertTrue((dest / "shared" / "util.py").is_file())
            self.assertFalse((Path(tmp) / "alpha").exists())

    def test_a_sub_skill_asked_for_by_path_installs_alone(self):
        (alpha,) = si.find_skills(_tar(self.REPO), "pack/alpha")
        self.assertEqual(alpha.name, "alpha")
        self.assertEqual(set(alpha.payload), {"SKILL.md", "scripts/run.py"})

    def test_a_copy_of_itself_inside_is_part_of_it(self):
        tar = _tar(
            {
                "r/ai-sdk/SKILL.md": _skill("ai-sdk", "Use for the SDK."),
                "r/ai-sdk/upstream/SKILL.md": _skill("ai-sdk", "Upstream."),
            }
        )
        (c,) = si.find_skills(tar)
        self.assertIn("upstream/SKILL.md", c.payload)


class AWantedPathIsMatchedByItsParts(unittest.TestCase):
    def test_a_name_does_not_match_the_end_of_another(self):
        tar = _tar(
            {
                "r/xpdf/SKILL.md": _skill("xpdf", "Not this one."),
                "r/pdf/SKILL.md": _skill("pdf", "This one."),
            }
        )
        self.assertEqual([c.name for c in si.find_skills(tar, "pdf")], ["pdf"])

    def test_a_folder_holding_skills_selects_all_of_them(self):
        tar = _tar(
            {
                "r/skills/a/SKILL.md": _skill("a", "One."),
                "r/skills/b/SKILL.md": _skill("b", "Two."),
                "r/other/SKILL.md": _skill("other", "Elsewhere."),
            }
        )
        self.assertEqual(
            sorted(c.name for c in si.find_skills(tar, "skills")), ["a", "b"]
        )


class ScriptsKeepTheirMode(unittest.TestCase):
    def test_an_executable_stays_executable_and_nothing_else_becomes_one(
        self,
    ):
        import os
        import tempfile

        tar = _tar_modes(
            {
                "r/s/SKILL.md": (_skill("s", "A skill."), 0o644),
                "r/s/scripts/run.sh": (b"#!/bin/sh\necho", 0o755),
                "r/s/notes.md": (b"notes", 0o777),
            }
        )
        (c,) = si.find_skills(tar)
        with tempfile.TemporaryDirectory() as tmp:
            dest = si.install(c, Path(tmp))
            self.assertTrue(os.access(dest / "scripts" / "run.sh", os.X_OK))
            self.assertFalse(os.access(dest / "SKILL.md", os.X_OK))
            self.assertFalse(os.access(dest / "notes.md", os.X_OK))

    def test_an_executable_outside_scripts_is_named_as_one(self):
        tar = _tar_modes(
            {
                "r/s/SKILL.md": (_skill("s", "A skill."), 0o644),
                "r/s/find-polluter.sh": (b"#!/bin/sh\necho", 0o755),
            }
        )
        (c,) = si.find_skills(tar)
        self.assertEqual(c.scripts, ["find-polluter.sh"])


class ReplacingAnInstalledSkill(unittest.TestCase):
    """`install_all` already refused; a single install now does too unless
    asked to replace, and the old folder is kept under `.archive/`, which the
    index never reads."""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        old = self.root / "s"
        (old / "scripts").mkdir(parents=True)
        (old / "SKILL.md").write_text("old")
        (old / "scripts" / "stale.py").write_text("old helper")
        (self.c,) = si.find_skills(_tar({"r/s/SKILL.md": _skill("s", "New.")}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_it_is_refused_unless_replacing_was_asked_for(self):
        with self.assertRaises(FileExistsError):
            si.install(self.c, self.root)
        self.assertEqual((self.root / "s" / "SKILL.md").read_text(), "old")

    def test_a_replacement_leaves_nothing_of_the_old_version_behind(self):
        dest = si.install(self.c, self.root, replace=True)
        self.assertIn("New.", (dest / "SKILL.md").read_text())
        self.assertFalse((dest / "scripts" / "stale.py").exists())

    def test_and_the_old_version_is_kept_where_the_index_does_not_look(self):
        si.install(self.c, self.root, replace=True)
        kept = list((self.root / ".archive").glob("s-*/scripts/stale.py"))
        self.assertEqual(len(kept), 1)


class SourcesPeoplePaste(unittest.TestCase):
    """What gets pasted is a link off GitHub's own page."""

    def test_a_tree_url_names_the_branch_and_the_folder(self):
        s = si.resolve(
            "https://github.com/anthropics/skills/tree/dev/skills/pdf"
        )
        self.assertEqual(
            s.url, "https://codeload.github.com/anthropics/skills/tar.gz/dev"
        )
        self.assertEqual(s.want, "skills/pdf")

    def test_a_blob_url_of_skill_md_names_its_folder(self):
        s = si.resolve(
            "https://github.com/anthropics/skills/blob/main/skills/pdf/SKILL.md"
        )
        self.assertEqual(s.want, "skills/pdf")
        self.assertTrue(s.url.endswith("/tar.gz/main"))

    def test_no_scheme_is_still_github(self):
        s = si.resolve("github.com/obra/superpowers")
        self.assertEqual(
            s.url, "https://codeload.github.com/obra/superpowers/tar.gz/HEAD"
        )
        self.assertIsNone(s.want)

    def test_a_ref_after_an_at(self):
        s = si.resolve("obra/superpowers@v5.0/skills/brainstorming")
        self.assertTrue(s.url.endswith("/obra/superpowers/tar.gz/v5.0"))
        self.assertEqual(s.want, "skills/brainstorming")

    def test_a_local_folder(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "mine"
            d.mkdir()
            (d / "SKILL.md").write_bytes(_skill("mine", "Mine."))
            (d / "scripts").mkdir()
            (d / "scripts" / "go.py").write_text("print(1)")
            s = si.resolve(str(d))
            self.assertEqual(s.kind, "folder")
            (c,) = si.find_skills(si.read(s))
            self.assertEqual(set(c.payload), {"SKILL.md", "scripts/go.py"})

    def test_a_skill_package_file(self):
        """A `.skill` file is a zip of the skill's folder."""
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            z = Path(tmp) / "pdf.skill"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("pdf/SKILL.md", _skill("pdf", "PDFs."))
                zf.writestr("pdf/forms.md", "forms")
            s = si.resolve(str(z))
            self.assertEqual(s.kind, "archive")
            (c,) = si.find_skills(si.read(s))
            self.assertEqual(set(c.payload), {"SKILL.md", "forms.md"})

    def test_another_host_is_refused_with_what_works(self):
        with self.assertRaises(ValueError) as e:
            si.resolve("https://gitlab.com/x/y")
        self.assertIn("owner/repo", str(e.exception))


class AnArchiveIsReadWithinABudget(unittest.TestCase):
    """Every file of an archive is read before the skills in it are chosen, so
    the per-file cap alone let a 20 MB download unpack into as many 2 MB files
    as compress into it."""

    def _small(self, **caps):
        for k, v in caps.items():
            self.addCleanup(setattr, si, k, getattr(si, k))
            setattr(si, k, v)

    def test_too_many_bytes_unpacked_is_refused(self):
        self._small(MAX_UNPACKED=10_000)
        tar = _tar({f"r/s/f{i}.md": b"x" * 4000 for i in range(5)})
        with self.assertRaises(ValueError) as e:
            si.read_archive(tar)
        self.assertIn("unpacks to more than", str(e.exception))

    def test_too_many_entries_is_refused(self):
        self._small(MAX_ENTRIES=10)
        tar = _tar({f"r/s/f{i}.md": b"x" for i in range(11)})
        with self.assertRaises(ValueError):
            si.read_archive(tar)

    def test_a_zip_is_held_to_it_before_it_is_read(self):
        import zipfile

        self._small(MAX_UNPACKED=10_000)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for i in range(5):
                zf.writestr(f"s/f{i}.md", "x" * 4000)
        with self.assertRaises(ValueError):
            si.read_archive(buf.getvalue())

    def test_a_folder_is_held_to_it_too(self):
        import tempfile

        self._small(MAX_UNPACKED=10_000)
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "s"
            d.mkdir()
            for i in range(5):
                (d / f"f{i}.md").write_bytes(b"x" * 4000)
            with self.assertRaises(ValueError):
                si.read_folder(d)

    def test_an_ordinary_archive_is_well_inside_it(self):
        self.assertTrue(si.read_archive(_tar(REPO)))


class ARawFileLinkIsItsRepository(unittest.TestCase):
    """`fetch` reads a GitHub blob as its raw file, so the address a model
    holds after reading a SKILL.md is often the raw one."""

    def test_it_resolves(self):
        s = si.resolve(
            "https://raw.githubusercontent.com/anthropics/skills/main/"
            "skills/pdf/SKILL.md"
        )
        self.assertEqual(s.kind, "github")
        self.assertTrue(s.url.endswith("/anthropics/skills/tar.gz/main"))
        self.assertEqual(s.want, "skills/pdf")


class ANameCannotDrawTheCard(unittest.TestCase):
    """The card is a line a field, so a file name holding a newline drew a line
    of its own and an escape or a bidi override could restyle or reorder what
    the user reads."""

    def test_a_control_character_in_a_path_refuses_the_skill(self):
        for bad in ("x\nscripts: none", "a\x1b[2Jb.md", "evil‮gnp.sh"):
            with self.subTest(name=repr(bad)):
                tar = _tar(
                    {
                        "r/s/SKILL.md": _skill("s", "Use."),
                        f"r/s/{bad}": b"x",
                    }
                )
                (c,) = si.find_skills(tar)
                self.assertTrue(c.dropped)
                self.assertTrue(si.refusal(c, Path("/tmp/none")))

    def test_frontmatter_is_scrubbed(self):
        tar = _tar(
            {
                "r/s/SKILL.md": (
                    b"---\nname: s\ndescription: Use.\x1b[31m red\r x\n"
                    b"allowed-tools: Bash\x1b]0;t\x07\n---\n\nb\n"
                )
            }
        )
        (c,) = si.find_skills(tar)
        self.assertNotIn("\x1b", c.description + c.requested_tools)
        self.assertNotIn("\r", c.description)


if __name__ == "__main__":
    unittest.main()

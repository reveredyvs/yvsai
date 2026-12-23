"""Skills and agent types gain a second scope: Only this project."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from tests.test_livereload import _Live  # noqa: E402

SCOPE = "github.com/acme/widget"
OTHER = "github.com/acme/gadget"


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _skill(name: str, desc: str, body: str = "body") -> str:
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n"


def _type(name: str, desc: str, access: str = "read") -> str:
    return (
        f"---\nname: {name}\ndescription: {desc}\naccess: {access}\n---\n\n"
        f"You are the {name}.\n"
    )


class _Home(unittest.TestCase):
    """A throwaway home and a project scope, both put back after."""

    scope = SCOPE

    def setUp(self):
        old_home = os.environ.get("YVSAI_HOME")
        old_scope = os.environ.get("YVSAI_SCOPE")
        self.home = Path(tempfile.mkdtemp())
        os.environ["YVSAI_HOME"] = str(self.home)
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old_home or "")
        self.addCleanup(paths.set_current_scope, old_scope or "")
        self.addCleanup(paths.set_thread_scope, "")
        paths.set_thread_scope("")
        paths.set_current_scope(self.scope)
        # A plugin skill a project's one outranks is noted as set aside
        # in the loaders' module state, which /plugin's Errors tab
        # reads
        from yvsai.store.plugins import loaders

        lost = dict(loaders._lost)
        self.addCleanup(
            lambda: (loaders._lost.clear(), loaders._lost.update(lost))
        )
        self.mine = self.home / "skills"
        self.proj = (
            self.home / "projects" / paths._safe_scope(SCOPE) / "skills"
            if self.scope != "global"
            else None
        )
        from yvsai.store import skills

        old_root = skills.index.root
        skills.index.root = self.mine
        self.addCleanup(setattr, skills.index, "root", old_root)
        self.addCleanup(skills.index.refresh, True)

    def index(self):
        from yvsai.store.skills import SkillIndex

        return SkillIndex(paths.skills_dir(), project=paths.project_skills_dir)


class TheFolders(_Home):
    def test_a_project_s_skills_sit_beside_its_settings(self):
        self.assertEqual(paths.project_skills_dir(), self.proj)
        self.assertEqual(
            paths.project_skills_dir().parent,
            paths.project_settings_file().parent,
        )

    def test_a_project_s_agent_types_sit_beside_them(self):
        self.assertEqual(
            paths.project_agent_types_dir(),
            self.home / "projects" / paths._safe_scope(SCOPE) / "agents",
        )

    def test_neither_is_in_the_working_folder(self):
        here = Path.cwd().resolve()
        for p in (paths.project_skills_dir(), paths.project_agent_types_dir()):
            with self.subTest(p=p):
                self.assertTrue(p.is_relative_to(self.home))
                self.assertFalse(p.resolve().is_relative_to(here))

    def test_config_lists_both(self):
        """`/config` is the inventory the guard is derived from."""
        listed = {str(p) for _, p in paths.describe()}
        self.assertIn(str(paths.project_skills_dir()), listed)
        self.assertIn(str(paths.project_agent_types_dir()), listed)


class NoProjectNoProjectFolder(_Home):
    """The global scope is no project, as it has no settings overlay."""

    scope = "global"

    def test_there_is_none(self):
        self.assertIsNone(paths.project_skills_dir())
        self.assertIsNone(paths.project_agent_types_dir())

    def test_the_index_reads_the_home_alone(self):
        _write(self.mine, "pdf/SKILL.md", _skill("pdf", "Use for PDFs."))
        ix = self.index().refresh(force=True)
        self.assertEqual(list(ix.skills), ["pdf"])

    def test_a_project_install_says_there_is_no_project(self):
        with self.assertRaises(ValueError) as e:
            self.index().root_for("project")
        self.assertIn("no project", str(e.exception))


class TheIndexReadsTheProjectToo(_Home):
    def test_a_project_s_skill_is_listed(self):
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Use to ship."))
        ix = self.index().refresh(force=True)
        self.assertIn("deploy", ix.skills)
        self.assertEqual(ix.skills["deploy"].scope, "project")
        self.assertIn("- deploy: Use to ship.", ix.index_block())

    def test_the_home_s_say_everywhere(self):
        _write(self.mine, "pdf/SKILL.md", _skill("pdf", "Use for PDFs."))
        ix = self.index().refresh(force=True)
        self.assertEqual(ix.skills["pdf"].scope, "everywhere")

    def test_the_project_s_wins_a_name_the_home_holds(self):
        _write(self.mine, "deploy/SKILL.md", _skill("deploy", "Home's."))
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Project's."))
        ix = self.index().refresh(force=True)
        self.assertEqual(ix.skills["deploy"].description, "Project's.")
        self.assertEqual(ix.skills["deploy"].scope, "project")
        self.assertIn("Project's.", ix.view("deploy"))
        # A choice somebody made, not a fault: no error line for it.
        self.assertEqual(ix.errors, [])
        self.assertEqual(
            ix.shadowed["deploy"], self.mine / "deploy" / "SKILL.md"
        )

    def test_another_project_s_skill_is_not_listed(self):
        there = self.home / "projects" / paths._safe_scope(OTHER) / "skills"
        _write(there, "theirs/SKILL.md", _skill("theirs", "Not here."))
        ix = self.index().refresh(force=True)
        self.assertNotIn("theirs", ix.skills)

    def test_a_project_skill_outranks_a_plugin_s(self):
        """Their own text outranks a download, whichever scope it is in."""
        from yvsai.store.skills import SkillIndex

        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Project's."))
        plug = Path(tempfile.mkdtemp()) / "deploy" / "SKILL.md"
        _write(plug.parent, "SKILL.md", _skill("deploy", "Plugin's."))
        ix = SkillIndex(
            paths.skills_dir(),
            extra=lambda: [("deploy", plug, "m/p", "skill")],
            project=paths.project_skills_dir,
        ).refresh(force=True)
        self.assertEqual(ix.skills["deploy"].description, "Project's.")

    def test_a_bundle_in_the_project_loads_its_inner_skills(self):
        _write(self.proj, "pack/SKILL.md", _skill("pack", "A bundle."))
        _write(self.proj, "pack/alpha/SKILL.md", _skill("alpha", "Inner."))
        ix = self.index().refresh(force=True)
        self.assertIsNotNone(ix.find("pack/alpha"))
        self.assertEqual(ix.typed("pack"), "pack")

    def test_a_new_project_skill_moves_the_fingerprint(self):
        """What live reload and `refresh()` both read."""
        ix = self.index()
        before = ix._fingerprint(ix._extras())
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Use to ship."))
        self.assertNotEqual(before, ix._fingerprint(ix._extras()))
        ix.refresh()
        self.assertIn("deploy", ix.skills)

    def test_the_snapshot_is_frozen_until_a_cold_point(self):
        ix = self.index()
        first = ix.index_block()
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Use to ship."))
        self.assertEqual(ix.index_block(), first)
        self.assertIn("deploy", ix.refresh_snapshot())

    def test_the_module_index_reads_this_project(self):
        from yvsai.store import skills

        self.assertEqual(
            skills.index.project.__name__, paths.project_skills_dir.__name__
        )

    def test_the_stats_name_both_folders(self):
        st = self.index().stats()
        self.assertEqual(st["root"], str(self.mine))
        self.assertEqual(st["project"], str(self.proj))


class WhereEachScopeWrites(_Home):
    def test_root_for_each_scope(self):
        ix = self.index()
        self.assertEqual(ix.root_for("everywhere"), self.mine)
        self.assertEqual(ix.root_for("project"), self.proj)

    def test_a_scope_that_is_not_one_is_refused(self):
        with self.assertRaises(ValueError):
            self.index().root_for("user")


def _candidate(name: str = "deploy"):
    from yvsai.store import skill_install as si

    return si.Candidate(
        name=name,
        description="Use to ship.",
        requested_tools="",
        payload={"SKILL.md": _skill(name, "Use to ship.").encode()},
    )


class TheInstallerTakesAScope(_Home):
    """`skill_install.install`, `refusal`, the card's lines: the functions both
    doors share, the model's and `/skills install`."""

    def test_install_writes_where_the_scope_names(self):
        from yvsai.store import skill_install as si

        dest = si.install(_candidate(), scope="project")
        self.assertEqual(dest, self.proj / "deploy")
        self.assertTrue((dest / "SKILL.md").is_file())
        self.assertFalse((self.mine / "deploy").exists())

    def test_the_default_is_everywhere(self):
        from yvsai.store import skill_install as si

        self.assertEqual(si.install(_candidate()), self.mine / "deploy")

    def test_a_root_named_is_still_the_root(self):
        """`/skills install` passes the folder it showed on its card."""
        from yvsai.store import skill_install as si

        there = self.home / "x"
        self.assertEqual(si.install(_candidate(), there), there / "deploy")

    def test_install_all_takes_a_scope_too(self):
        from yvsai.store import skill_install as si

        done = si.install_all(
            [_candidate("a"), _candidate("b")], scope="project"
        )
        self.assertEqual([c.name for c in done], ["a", "b"])
        self.assertTrue((self.proj / "b" / "SKILL.md").is_file())

    def test_a_project_copy_may_stand_in_front_of_the_home_s(self):
        from yvsai.store import skill_install as si

        _write(self.mine, "deploy/SKILL.md", _skill("deploy", "Home's."))
        ix = self.index().refresh(force=True)
        held = ix.find("deploy")
        self.assertEqual(
            si.refusal(_candidate(), self.proj, held, scope="project"), ""
        )

    def test_an_everywhere_copy_the_project_s_would_hide_is_refused(self):
        from yvsai.store import skill_install as si

        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Project's."))
        ix = self.index().refresh(force=True)
        why = si.refusal(_candidate(), self.mine, ix.find("deploy"))
        self.assertIn("this project", why)
        self.assertIn(str(self.proj / "deploy"), why)

    def test_one_folder_s_shadow_is_still_refused(self):
        from yvsai.store import skill_install as si

        _write(self.proj, "pack/SKILL.md", _skill("deploy", "Claims it."))
        ix = self.index().refresh(force=True)
        why = si.refusal(_candidate(), self.proj, ix.find("deploy"), "project")
        self.assertIn("shadowed", why)

    def test_the_scope_is_said_in_words(self):
        from yvsai.store import skill_install as si

        self.assertIn("Everywhere", si.scope_line("everywhere"))
        line = si.scope_line("project")
        self.assertIn("Only this project", line)
        self.assertIn(paths.scope_label(), line)

    def test_the_card_says_what_it_stands_in_front_of(self):
        from yvsai.store import skill_install as si

        home = self.mine / "deploy"
        lines = si.card_line(
            _candidate(), self.proj / "deploy", over=home
        ).splitlines()
        self.assertIn(str(home), lines[1])
        self.assertIn("in this project", lines[1])

    def test_the_card_is_today_s_without_one(self):
        from yvsai.store import skill_install as si

        c = _candidate()
        self.assertEqual(
            si.card_line(c, self.mine / "deploy"),
            "\n".join(
                [
                    f"deploy → {self.mine / 'deploy'}",
                    "scripts: none",
                    "1 file:",
                    "  ./ SKILL.md",
                ]
            ),
        )


class TheModelsDoorTakesAScope(_Home):
    """`skill_install(scope=…)`: optional, said on its always-ask card."""

    def setUp(self):
        super().setUp()
        from yvsai.store import skills
        from yvsai.tools import skill_tools

        self.addCleanup(skills.index.refresh_snapshot)
        skills.index.refresh(force=True)
        self.ix = skills.index
        self.tool = skill_tools.SkillInstall()
        self.addCleanup(skill_tools.forget_prepared)
        self.src = Path(tempfile.mkdtemp()) / "deploy"
        _write(self.src, "SKILL.md", _skill("deploy", "Use to ship."))
        _write(self.src, "scripts/go.sh", "echo go")

    def card(self, **args):
        args.setdefault("source", str(self.src))
        return self.tool.unready(args), self.tool.card(args)

    def test_it_is_optional_and_one_of_two(self):
        spec = self.tool.parameters["properties"]["scope"]
        self.assertEqual(spec["enum"], ["everywhere", "project"])
        self.assertNotIn("scope", self.tool.parameters["required"])
        self.assertIn("project", spec["description"])

    def test_unset_it_installs_everywhere_and_the_card_says_so(self):
        why, card = self.card()
        self.assertEqual(why, "")
        self.assertIn("Everywhere", card)
        self.assertIn(str(self.mine / "deploy"), card)
        out = self.tool.run(source=str(self.src))
        self.assertTrue((self.mine / "deploy" / "SKILL.md").is_file(), out)

    def test_project_installs_for_this_project_only(self):
        why, card = self.card(scope="project")
        self.assertEqual(why, "")
        self.assertIn("Only this project", card)
        self.assertIn(str(self.proj / "deploy"), card)
        out = self.tool.run(source=str(self.src), scope="project")
        self.assertIn(f"installed deploy at {self.proj / 'deploy'}", out)
        self.assertTrue((self.proj / "deploy" / "scripts/go.sh").is_file())
        self.assertFalse((self.mine / "deploy").exists())
        self.assertEqual(self.ix.skills["deploy"].scope, "project")
        self.assertIn("- deploy:", self.ix.index_block())

    def test_it_may_stand_in_front_of_the_home_s_and_says_so(self):
        _write(self.mine, "deploy/SKILL.md", _skill("deploy", "Home's."))
        self.ix.refresh(force=True)
        why, card = self.card(scope="project")
        self.assertEqual(why, "")
        self.assertIn(str(self.mine / "deploy"), card)
        self.assertIn("in this project", card)

    def test_everywhere_under_this_project_s_own_is_refused(self):
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Project's."))
        self.ix.refresh(force=True)
        why, _ = self.card()
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("this project", why)

    def test_a_scope_that_is_not_one_gets_no_card(self):
        why, _ = self.card(scope="user")
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("everywhere or project", why)

    def test_a_card_for_one_scope_is_not_a_yes_for_the_other(self):
        self.card(scope="project")
        out = self.tool.run(source=str(self.src), scope="everywhere")
        self.assertTrue(out.startswith("error"), out)
        self.assertFalse((self.mine / "deploy").exists())
        self.assertFalse((self.proj / "deploy").exists())

    def test_the_approval_key_does_not_move(self):
        a = {"source": str(self.src)}
        self.assertEqual(self.tool.header(a), str(self.src))
        self.assertEqual(
            self.tool.header(a | {"scope": "project"}), self.tool.header(a)
        )

    def test_a_replace_in_the_project_archives_in_the_project(self):
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Old."))
        self.ix.refresh(force=True)
        why, card = self.card(scope="project", replace=True)
        self.assertEqual(why, "")
        self.assertIn("replaces the installed deploy", card)
        self.tool.run(source=str(self.src), scope="project", replace=True)
        self.assertTrue(any((self.proj / ".archive").iterdir()))


class NoProjectNoProjectInstall(_Home):
    scope = "global"

    def test_the_model_is_told_before_any_card(self):
        from yvsai.tools import skill_tools

        self.addCleanup(skill_tools.forget_prepared)
        src = Path(tempfile.mkdtemp()) / "deploy"
        _write(src, "SKILL.md", _skill("deploy", "Use to ship."))
        why = skill_tools.SkillInstall().unready(
            {"source": str(src), "scope": "project"}
        )
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("no project", why)


class ADraftIsProposedForAScope(_Home):
    """`skill_draft` stays in the home's `.drafts/` (the index reads neither
    scope's), and says where the model proposes it go; the user's accept
    decides, and writes there."""

    def setUp(self):
        super().setUp()
        self.ix = self.index()

    def test_a_draft_is_in_the_home_s_drafts_whatever_its_scope(self):
        f = self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        self.assertEqual(f.parent.parent, self.mine / ".drafts")

    def test_its_proposed_scope_is_kept(self):
        self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        self.ix.draft("lint", "Use to lint.", "1. go")
        got = {d.name: d.scope for d in self.ix.drafts()}
        self.assertEqual(got, {"deploy": "project", "lint": "everywhere"})

    def test_drafted_again_it_says_what_was_asked_last(self):
        self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        self.ix.draft("deploy", "Use to ship.", "1. go")
        self.assertEqual(self.ix.drafts()[0].scope, "everywhere")

    def test_a_draft_may_not_overwrite_what_the_project_has(self):
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Project's."))
        with self.assertRaises(FileExistsError):
            self.ix.draft("deploy", "Use.", "1. go", scope="project")

    def test_a_scope_that_is_not_one_is_refused(self):
        with self.assertRaises(ValueError):
            self.ix.draft("deploy", "Use.", "1. go", scope="user")

    def test_accept_writes_where_the_person_chose(self):
        self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        _, digest = self.ix.draft_snapshot("deploy")
        self.assertEqual(self.ix.accept_refusal("deploy", scope="project"), "")
        dest = self.ix.accept("deploy", digest=digest, scope="project")
        self.assertEqual(dest, self.proj / "deploy")
        self.assertTrue((dest / "SKILL.md").is_file())
        self.assertEqual(self.ix.drafts(), [])
        self.assertEqual(self.ix.skills["deploy"].scope, "project")
        # Nothing of the proposal is left behind in the drafts folder.
        self.assertEqual(list((self.mine / ".drafts").iterdir()), [])

    def test_accept_s_default_is_the_home_whatever_was_proposed(self):
        """`/skills accept` shows the home's folder on its card today; a
        default that followed the proposal would install somewhere else than
        the card said."""
        self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        self.assertEqual(self.ix.accept("deploy"), self.mine / "deploy")

    def test_a_project_accept_may_stand_in_front_of_the_home_s(self):
        _write(self.mine, "deploy/SKILL.md", _skill("deploy", "Home's."))
        self.ix.refresh(force=True)
        self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        self.assertEqual(self.ix.accept_refusal("deploy", scope="project"), "")

    def test_an_everywhere_accept_the_project_s_would_hide_is_refused(self):
        _write(self.proj, "deploy/SKILL.md", _skill("deploy", "Project's."))
        self.ix.refresh(force=True)
        self.ix.draft("deploy", "Use to ship.", "1. go")
        why = self.ix.accept_refusal("deploy")
        self.assertIn("this project", why)
        with self.assertRaises(FileExistsError):
            self.ix.accept("deploy")

    def test_a_reject_drops_the_proposal_too(self):
        self.ix.draft("deploy", "Use to ship.", "1. go", scope="project")
        self.assertTrue(self.ix.reject("deploy"))
        self.assertEqual(list((self.mine / ".drafts").iterdir()), [])

    def test_a_skill_made_by_hand_takes_a_scope(self):
        f = self.ix.create("deploy", "Use to ship.", scope="project")
        self.assertEqual(f, self.proj / "deploy" / "SKILL.md")
        self.assertEqual(self.ix.skills["deploy"].scope, "project")


class TheModelsDraftTakesAScope(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.tools import skill_tools

        self.tool = skill_tools.SkillDraft()

    def test_it_is_optional_and_one_of_two(self):
        spec = self.tool.parameters["properties"]["scope"]
        self.assertEqual(spec["enum"], ["everywhere", "project"])
        self.assertNotIn("scope", self.tool.parameters["required"])

    def test_the_proposal_is_said_and_it_is_still_not_live(self):
        out = self.tool.run(
            name="deploy",
            description="Use to ship.",
            body="1. go",
            scope="project",
        )
        self.assertIn("this project only", out)
        self.assertIn("Not active until the user", out)
        from yvsai.store import skills

        self.assertEqual(skills.index.drafts()[0].scope, "project")
        self.assertNotIn("deploy", skills.index.names())

    def test_unset_it_says_what_it_said(self):
        out = self.tool.run(name="deploy", description="Use.", body="1. go")
        self.assertNotIn("project", out)

    def test_the_key_does_not_move(self):
        a = {"name": "deploy", "description": "Use.", "body": "x"}
        self.assertEqual(
            self.tool.header(a | {"scope": "project"}), self.tool.header(a)
        )


class AProjectHasItsOwnAgentTypes(_Home):
    """`projects/<scope>/agents/*.md`, read after the home's and winning a
    name: the user's own types, for this project."""

    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types

        self.T = agent_types
        self.T.reload()
        self.addCleanup(self.T.reload)
        self.theirs = self.home / "agents"
        self.ours = paths.project_agent_types_dir()

    def test_a_project_s_type_is_loaded_and_says_so(self):
        f = _write(self.ours, "auditor.md", _type("auditor", "Audits here."))
        got = self.T.get("auditor")
        self.assertIsNotNone(got)
        self.assertEqual(got.scope, "project")
        self.assertEqual(got.source, str(f))

    def test_the_home_s_say_everywhere(self):
        _write(self.theirs, "auditor.md", _type("auditor", "Audits."))
        self.assertEqual(self.T.get("auditor").scope, "everywhere")
        self.assertEqual(self.T.get("general").scope, "everywhere")

    def test_the_project_s_wins_a_name_the_home_holds(self):
        _write(self.theirs, "auditor.md", _type("auditor", "Home's."))
        _write(self.ours, "auditor.md", _type("auditor", "Project's."))
        self.assertEqual(self.T.get("auditor").description, "Project's.")

    def test_and_a_built_in_s_as_the_home_s_does(self):
        _write(self.ours, "reviewer.md", _type("reviewer", "Ours."))
        self.assertEqual(self.T.get("reviewer").description, "Ours.")

    def test_a_broken_one_is_named_and_the_home_s_stands(self):
        _write(self.theirs, "auditor.md", _type("auditor", "Home's."))
        _write(self.ours, "auditor.md", "---\nname: auditor\n---\n\nx\n")
        self.assertEqual(self.T.get("auditor").description, "Home's.")
        said = " ".join(self.T.problems())
        self.assertIn("auditor.md", said)
        self.assertIn("description", said)

    def test_another_project_s_is_not_loaded(self):
        there = self.home / "projects" / paths._safe_scope(OTHER) / "agents"
        _write(there, "theirs.md", _type("theirs", "Not here."))
        self.assertIsNone(self.T.get("theirs"))

    def test_the_spawn_description_lists_it(self):
        """Built where the tool is made, as the home's are."""
        from yvsai.tools import agent

        _write(self.ours, "auditor.md", _type("auditor", "Audits here."))
        listed = agent._types_listing()
        self.assertIn("- auditor (reads only): Audits here.", listed)


class NoProjectNoProjectTypes(_Home):
    scope = "global"

    def test_the_home_s_alone(self):
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        _write(self.home / "agents", "auditor.md", _type("auditor", "Home."))
        self.assertEqual(agent_types.get("auditor").scope, "everywhere")
        with self.assertRaises(ValueError) as e:
            agent_types.folder_for("project")
        self.assertIn("no project", str(e.exception))


class ANewTypeIsWrittenWhereThePersonChose(_Home):
    """The function a user's door for a new agent type calls, with the scope
    step in front of it (the integrator wires the command)."""

    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types

        self.T = agent_types
        self.T.reload()
        self.addCleanup(self.T.reload)

    def test_folder_for_each_scope(self):
        self.assertEqual(self.T.folder_for("everywhere"), self.home / "agents")
        self.assertEqual(
            self.T.folder_for("project"), paths.project_agent_types_dir()
        )
        with self.assertRaises(ValueError):
            self.T.folder_for("user")

    def test_a_project_type_is_written_and_read_back(self):
        f = self.T.create(
            "auditor",
            "Audits the auth code.",
            "read",
            "You audit.",
            scope="project",
        )
        self.assertEqual(f, paths.project_agent_types_dir() / "auditor.md")
        got = self.T.get("auditor")
        self.assertEqual(got.scope, "project")
        self.assertEqual(got.access, "read")
        self.assertEqual(got.body, "You audit.")

    def test_the_default_is_everywhere(self):
        f = self.T.create("auditor", "Audits.", "write", "You audit.")
        self.assertEqual(f, self.home / "agents" / "auditor.md")

    def test_what_is_not_a_type_is_refused_and_nothing_is_written(self):
        for bad in (
            ("Auditor", "Audits.", "read", "x"),
            ("auditor", "", "read", "x"),
            ("auditor", "Audits.", "admin", "x"),
            ("auditor", "Audits.", "read", ""),
            ("../up", "Audits.", "read", "x"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.T.create(*bad, scope="project")
        self.assertFalse(paths.project_agent_types_dir().exists())

    def test_a_line_break_cannot_add_a_field(self):
        """A description is one line on the way in, as a draft's is: a newline
        in it wrote `access: write` under it."""
        self.T.create(
            "auditor", "Audits.\naccess: write", "read", "You audit."
        )
        self.assertEqual(self.T.get("auditor").access, "read")

    def test_one_already_there_is_not_written_over(self):
        self.T.create("auditor", "Audits.", "read", "x", scope="project")
        with self.assertRaises(FileExistsError):
            self.T.create("auditor", "Other.", "read", "y", scope="project")
        self.assertEqual(self.T.get("auditor").description, "Audits.")


class _Gate(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.tools import permissions as P

        self.P = P
        a = P.approvals
        self.addCleanup(setattr, a, "session_mode", a.session_mode)
        self.addCleanup(setattr, a, "session_yolo", a.session_yolo)
        a.session_mode, a.session_yolo = "yolo", True
        self.skills = str(paths.project_skills_dir())
        self.types = str(paths.project_agent_types_dir())
        there = self.home / "projects" / paths._safe_scope(OTHER)
        self.their_skills = str(there / "skills")
        self.their_types = str(there / "agents")

    def refused(self, cmd: str) -> str:
        v = self.P.approvals.check(cmd)
        text = str(v.reason or "")
        return text if (not v.allowed and "BLOCKED" in text) else ""


class EveryProjectsFoldersAreWrittenOnlyThroughTheirDoors(_Gate):
    """A SKILL.md is live the moment it exists, and a type's body reaches a
    child as this program's text and sets whether it writes."""

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for d in (self.skills, self.their_skills):
            for cmd in (
                f"cp /tmp/x {d}/deploy/SKILL.md",
                f"echo x > {d}/deploy/SKILL.md",
                f"mkdir -p {d}/deploy",
                f"git clone https://example.com/r {d}/deploy",
                f"cp x {d}//deploy/SKILL.md",
                f"cp x {d}/../skil?/deploy/SKILL.md",
            ):
                with self.subTest(cmd=cmd):
                    self.assertTrue(self.refused(cmd), cmd)
        for d in (self.types, self.their_types):
            for cmd in (
                f"cp /tmp/x {d}/auditor.md",
                f"echo access: write >> {d}/auditor.md",
                f"sed -i s/read/write/ {d}/auditor.md",
            ):
                with self.subTest(cmd=cmd):
                    self.assertTrue(self.refused(cmd), cmd)

    def test_the_file_tools_are_refused_and_reading_is_ordinary(self):
        from yvsai.tools.permissions import tool_hardline

        for f in (
            f"{self.skills}/deploy/SKILL.md",
            f"{self.their_skills}/deploy/SKILL.md",
            f"{self.types}/auditor.md",
            f"{self.their_types}/auditor.md",
        ):
            with self.subTest(f=f):
                for tool in ("write_file", "edit_file"):
                    self.assertIsNotNone(tool_hardline(tool, {"path": f}))
                self.assertIsNone(tool_hardline("read_file", {"path": f}))
                self.assertFalse(self.refused(f"cat {f}"))

    def test_the_skills_refusal_names_the_skills_doors(self):
        text = self.refused(f"cp x {self.skills}/deploy/SKILL.md")
        self.assertIn("skill_install", text)
        self.assertIn("skill_draft", text)
        self.assertNotIn("cron_create", text)

    def test_the_types_refusal_says_the_person_writes_them(self):
        text = self.refused(f"cp x {self.types}/auditor.md")
        self.assertIn("agent types", text)
        self.assertIn("person", text)
        self.assertNotIn("subagent_message", text)

    def test_a_session_s_agent_tree_keeps_its_own_sentence(self):
        tree = self.home / "projects" / "p" / "sessions" / "s" / "agents"
        text = self.refused(f"cp x {tree}/k/spec.json")
        self.assertIn("agent tree", text)

    def test_a_folder_above_is_told_it_can_make_one(self):
        proj = self.home / "projects" / "p"
        text = self.refused(f"cp -r /tmp/skills {proj}/")
        self.assertIn("a folder copied in", text)
        self.assertIn("agent types", text)

    def test_ordinary_work_beside_them_is_not_refused(self):
        proj = self.home / "projects" / "p"
        for cmd in (
            f"cp x {proj}/worktrees/k/a.txt",
            f"cp x {proj}/skillset/a.txt",
            f"cp x {proj}/agents-old/a.txt",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)


class AProjectSkillsScriptRunsAsTheHomesDoes(_Gate):
    """`_skill_runs_out`: running an installed skill's script by its path is an
    ordinary command, and this project's skills are installed skills; a write
    into the folder is still refused."""

    def test_through_an_interpreter_by_its_path_and_after_a_timeout(self):
        s = self.skills
        for cmd in (
            f"python3 {s}/deploy/scripts/go.py --dry-run",
            f"bash {s}/deploy/scripts/go.sh",
            f"{s}/deploy/scripts/go.sh a b",
            f"timeout 60 python3 {s}/deploy/scripts/go.py",
            f"cd /tmp && node {s}/deploy/scripts/go.js",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)

    def test_a_write_beside_a_run_is_refused(self):
        s = self.skills
        for cmd in (
            f"python3 {s}/deploy/scripts/go.py > {s}/deploy/out",
            f"python3 {s}/deploy/scripts/go.py --out {s}/deploy/x.md",
            f"cd {s}/deploy && python3 scripts/go.py",
            f"cp evil.py {s}/deploy/scripts/go.py",
            f"echo x >| {s}/deploy/SKILL.md",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd), cmd)

    def test_a_replaced_copy_s_script_is_not_an_installed_skill_s(self):
        self.assertTrue(
            self.refused(f"bash {self.skills}/.archive/deploy-1/go.sh")
        )

    def test_another_project_s_script_is_not_this_one_s(self):
        """The exception is for the skills this project loads; another
        project's are not in its index, and naming their folder is a command
        the gate cannot prove only reads."""
        self.assertTrue(
            self.refused(f"python3 {self.their_skills}/x/scripts/go.py")
        )


class InTheRealLayout(_Gate):
    """The layout of a real install, the state home at `~/.yvsai`, where
    `normalize` folds its spelling to `~` and `_skill_runs_out` reads the
    folder in both spellings."""

    def setUp(self):
        from unittest import mock

        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake = Path(tmp.name) / "u"
        self.fake.mkdir()
        for patch in (
            mock.patch.dict(
                os.environ, {"YVSAI_HOME": str(self.fake / ".yvsai")}
            ),
            mock.patch.object(Path, "home", lambda: self.fake),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.ours = f".yvsai/projects/{paths._safe_scope(SCOPE)}"
        self.theirs = f".yvsai/projects/{paths._safe_scope(OTHER)}"

    def test_a_write_stops_in_every_spelling(self):
        for h in ("~", "$HOME", "${HOME}", str(self.fake)):
            for p in (self.ours, self.theirs):
                for cmd in (
                    f"cp x {h}/{p}/skills/deploy/SKILL.md",
                    f"cp x {h}/{p}/agents/auditor.md",
                    f"cp -r /tmp/agents {h}/{p}/",
                    f"cp x {h}/{p}/sk*/deploy/SKILL.md",
                ):
                    with self.subTest(cmd=cmd):
                        self.assertTrue(self.refused(cmd), cmd)

    def test_this_project_s_script_runs_and_another_s_does_not(self):
        for h in ("~", "$HOME", str(self.fake)):
            run = f"python3 {h}/{self.ours}/skills/deploy/scripts/go.py"
            with self.subTest(cmd=run):
                self.assertFalse(self.refused(run), run)
            other = f"python3 {h}/{self.theirs}/skills/deploy/scripts/go.py"
            with self.subTest(cmd=other):
                self.assertTrue(self.refused(other), other)


class _LiveHere(_Live):
    """`core/livereload`'s rig, in a project: what this project holds of its
    own is picked up at the next typed message, as the home's is."""

    def setUp(self):
        super().setUp()
        old = os.environ.get("YVSAI_SCOPE")
        self.addCleanup(paths.set_current_scope, old or "")
        self.addCleanup(paths.set_thread_scope, "")
        paths.set_thread_scope("")
        paths.set_current_scope(SCOPE)
        self.ours = self.home / "projects" / paths._safe_scope(SCOPE)


class AProjectSkillDroppedIn(_LiveHere):
    def test_it_reaches_the_prompt_s_skills_list_and_is_named(self):
        self.boot()
        self.assertNotIn("greet", self.ix._snapshot)
        _write(
            self.ours / "skills",
            "greet/SKILL.md",
            _skill("greet", "Say hello to the person."),
        )
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("greet", self.ix._snapshot)
        self.assertIn("+1 skill greet", self.screen())

    def test_one_taken_away_is_named_gone(self):
        _write(
            self.ours / "skills",
            "greet/SKILL.md",
            _skill("greet", "Say hello to the person."),
        )
        self.boot()
        self.assertIn("greet", self.ix._snapshot)
        (self.ours / "skills" / "greet" / "SKILL.md").unlink()
        self.assertTrue(self.lr.check(self.app))
        self.assertNotIn("greet", self.ix._snapshot)
        self.assertIn("−1 skill greet", self.screen())


class AProjectAgentType(_LiveHere):
    def test_one_written_by_hand_reaches_the_spawn_tool(self):
        self.boot()
        _write(
            self.ours / "agents",
            "scout.md",
            _type("scout", "Looks ahead and reports what it saw."),
        )
        self.assertTrue(self.lr.check(self.app))
        spawn = self.reg.tools["subagent_spawn"].description
        self.assertIn("scout", spawn)
        self.assertIn("+1 agent type scout", self.screen())

    def test_one_edited_is_read_again(self):
        f = _write(self.ours / "agents", "scout.md", _type("scout", "Old."))
        self.boot()
        f.write_text(_type("scout", "Looks further ahead than it did."))
        self.assertTrue(self.lr.check(self.app))
        spawn = self.reg.tools["subagent_spawn"].description
        self.assertIn("Looks further ahead", spawn)

    def test_nothing_moved_is_nothing_reloaded(self):
        _write(self.ours / "agents", "scout.md", _type("scout", "Scouts."))
        self.boot()
        self.assertFalse(self.lr.check(self.app))


if __name__ == "__main__":
    unittest.main()

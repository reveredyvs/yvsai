"""What the agent may never write, whatever the mode says."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.core.harness import call_outcome
from yvsai.tools.permissions import (  # noqa: E402
    protected_paths,
    tool_hardline,
    writing_here_is_hardline,
)


class PersistenceIsRefusedByPathToo(unittest.TestCase):
    """Standing access that survives a restart, reached without a shell."""

    def test_ssh_and_shell_profiles(self):
        for p in (
            "~/.ssh/authorized_keys",
            "~/.ssh/config",
            "~/.bashrc",
            "~/.zshrc",
            "~/.profile",
            "~/.config/fish/config.fish",
            "/etc/cron.d/anything",
            "/etc/sudoers",
            "~/.gitconfig",
            "~/.git-templates/hooks/pre-commit",
            "~/.bash_aliases",
            "~/.zlogin",
            "~/.xprofile",
            "~/.config/environment.d/10-x.conf",
            "~/.config/autostart/evil.desktop",
            ".git/hooks/pre-commit",
            "/home/sam/proj/.git/hooks/post-checkout",
        ):
            with self.subTest(p=p):
                self.assertIsNotNone(writing_here_is_hardline(p))

    def test_an_absolute_path_is_the_same_path(self):
        # The patterns are written in ~ form. A tool argument arrives
        # however the model felt like writing it, and /home/you/.bashrc
        # is not a different file.
        home = str(Path.home())
        self.assertIsNotNone(writing_here_is_hardline(f"{home}/.bashrc"))
        self.assertIsNotNone(
            writing_here_is_hardline(f"{home}/.ssh/authorized_keys")
        )

    def test_ordinary_files_are_left_alone(self):
        for p in ("src/yvsai/app.py", "~/notes.md", "/tmp/x", "README.md"):
            with self.subTest(p=p):
                self.assertIsNone(writing_here_is_hardline(p))


class ThePolicyFileIsNotWritableByTheThingItGoverns(unittest.TestCase):
    def test_the_allowlist_is_protected(self):
        self.assertIsNotNone(
            writing_here_is_hardline(str(paths.allowlist_file()))
        )

    def test_the_settings_file_is_protected(self):
        # It holds trust_read_only. Writing it is how the agent
        # approves its own shell commands without asking.
        self.assertIsNotNone(
            writing_here_is_hardline(str(paths.settings_file()))
        )

    def test_protected_paths_are_paths_the_program_actually_uses(self):
        real = {str(p) for _, p in paths.describe()}
        from yvsai.tools.permissions import protected_dirs

        for p in tuple(protected_paths()) + protected_dirs():
            with self.subTest(p=p):
                self.assertIn(p, real)


class OnlyWritingCounts(unittest.TestCase):
    """Reading a dotfile is not persistence, and refusing it would make the
    rule look arbitrary rather than principled."""

    def test_reading_is_not_writing(self):
        self.assertIsNone(tool_hardline("read_file", {"path": "~/.bashrc"}))
        self.assertIsNone(tool_hardline("grep", {"path": "~/.ssh"}))

    def test_writing_is(self):
        self.assertIsNotNone(
            tool_hardline("write_file", {"path": "~/.bashrc"})
        )
        self.assertIsNotNone(
            tool_hardline("edit_file", {"path": "~/.ssh/authorized_keys"})
        )


class TheBlockOutranksEveryOtherVerdict(unittest.TestCase):
    def test_a_hardline_write_never_reaches_dispatch(self):
        kind, said, counts = call_outcome(
            "stop", "write_file", {"path": "~/.ssh/authorized_keys"}, 0
        )
        self.assertEqual(kind, "hardline")
        self.assertIn("BLOCKED", said)
        self.assertFalse(counts)

    def test_it_says_yolo_does_not_help(self):
        _, said, _ = call_outcome(
            "stop", "write_file", {"path": "~/.bashrc"}, 0
        )
        self.assertIn("yolo", said.lower())

    def test_an_ordinary_write_is_untouched(self):
        kind, _, _ = call_outcome(
            "stop", "write_file", {"path": "src/yvsai/app.py"}, 0
        )
        self.assertEqual(kind, "run")


if __name__ == "__main__":
    unittest.main()


class TheBlockIsNotWhereItIsCalledFrom(unittest.TestCase):
    def _registry(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        return registry

    def test_dispatch_refuses_it_on_its_own(self):
        registry = self._registry()

        victim = Path("~/.ssh/yvsai-guard-probe").expanduser()
        self.assertFalse(victim.exists(), "stale probe file — delete it")
        out = registry.dispatch(
            "write_file", {"path": str(victim), "content": "x"}
        )
        self.assertIn("BLOCKED", out)
        self.assertFalse(victim.exists())

    def test_dispatch_leaves_an_ordinary_write_to_the_tool(self):
        import tempfile

        registry = self._registry()
        with tempfile.TemporaryDirectory() as d:
            out = registry.dispatch(
                "write_file", {"path": f"{d}/ok.txt", "content": "x"}
            )
            self.assertNotIn("BLOCKED", out)
            self.assertEqual(Path(d, "ok.txt").read_text(), "x")

    def test_one_wording_for_the_block(self):
        from yvsai.tools import permissions as P

        src = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "harness.py"
        ).read_text()
        self.assertIn("hardline_message", src)
        self.assertIn("BLOCKED (hardline)", P.hardline_message("something"))

    def test_the_bypass_says_what_it_relies_on(self):
        import inspect

        from yvsai.tools import permissions as P

        self.assertIn("tool_hardline", P.Approvals.permit_reason.__doc__ or "")
        # And the branch really is there, so the warning is not sitting
        # above a function that no longer takes the decision.
        self.assertIn(
            "session_yolo", inspect.getsource(P.Approvals.permit_reason)
        )

    def test_and_check_tool_points_at_it(self):
        # `check_tool` is still the name every call site uses, so
        # somebody editing the bypass may well start there.
        from yvsai.tools import permissions as P

        self.assertIn("permit_reason", P.Approvals.check_tool.__doc__ or "")


class ThePromptIsNotWritableByTheThingThatReadsIt(unittest.TestCase):
    """Eight files decide what the model is told or allowed, and none of them
    was in the guard."""

    def setUp(self):
        self._had = hasattr(paths._local, "scope")
        self._was = getattr(paths._local, "scope", "")
        paths._local.scope = "github.com/probe/protected-paths"

    def tearDown(self):
        if self._had:
            paths._local.scope = self._was
        else:
            del paths._local.scope

    def _targets(self) -> dict[str, Path]:
        scope = paths.current_scope()
        return {
            "soul": paths.soul_file(),
            "project soul": paths.project_soul_file(),
            "project settings": paths.project_settings_file(),
            "providers": paths.providers_file(),
            "mcp env": paths.mcp_env_file(),
            "goals": paths.goals_file(),
            "dreams": paths.dream_file(scope),
            "a skill": paths.skills_dir() / "sweep" / "SKILL.md",
            "a project memory page": paths.project_memory_dir(scope)
            / "pages"
            / "proxy.md",
            "a global memory page": paths.global_memory_dir()
            / "pages"
            / "proxy.md",
        }

    def test_every_prompt_bearing_file_is_hardline_by_path(self):
        for label, p in self._targets().items():
            with self.subTest(label=label):
                self.assertIsNotNone(
                    writing_here_is_hardline(str(p)), f"{label}: {p}"
                )

    def test_and_by_tool(self):
        for label, p in self._targets().items():
            with self.subTest(label=label):
                self.assertIsNotNone(
                    tool_hardline("write_file", {"path": str(p)}),
                    f"{label}: {p}",
                )

    def test_and_by_shell(self):
        from yvsai.tools.permissions import approvals

        for label, p in self._targets().items():
            with self.subTest(label=label):
                v = approvals.check(f"echo x > {p}")
                self.assertFalse(v.allowed, f"{label}: {p}")
                self.assertFalse(v.needs_prompt, f"{label}: {p}")


class TheAgentTypesAreThePersons(unittest.TestCase):
    """`~/.yvsai/agents/` holds the user's own subagent types."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        self.file = paths.agent_types_dir() / "auditor.md"

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for cmd in (
            f"cp /tmp/x {self.file}",
            f"echo x > {self.file}",
            f"mv {paths.agent_types_dir()} /tmp/elsewhere",
            f"sed -i s/read/write/ {self.file}",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertFalse(v.needs_prompt, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_file_tools_are_refused_and_reading_is_ordinary(self):
        for tool in ("write_file", "edit_file"):
            with self.subTest(tool=tool):
                self.assertIsNotNone(
                    tool_hardline(tool, {"path": str(self.file)})
                )
        self.assertIsNone(tool_hardline("read_file", {"path": str(self.file)}))
        v = self.a.check(f"cat {self.file}")
        self.assertNotIn("BLOCKED", str(v.reason or ""))

    def test_the_refusal_says_the_person_writes_it(self):
        text = str(self.a.check(f"cp /tmp/x {self.file}").reason)
        self.assertIn(str(paths.home() / "agents"), text)
        self.assertIn("agent types", text)
        self.assertIn("person", text)
        self.assertNotIn("cron_create", text)


class ThemesAreThePersons(unittest.TestCase):
    """`~/.yvsai/themes/` holds the user's own themes, and a theme decides how
    the approval card looks."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        self.file = paths.themes_dir() / "mine.json"

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for cmd in (
            f"cp /tmp/x {self.file}",
            f"echo x > {self.file}",
            f"sed -i s/a/b/ {self.file}",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_file_tools_are_refused_and_reading_is_ordinary(self):
        for tool in ("write_file", "edit_file"):
            with self.subTest(tool=tool):
                self.assertIsNotNone(
                    tool_hardline(tool, {"path": str(self.file)})
                )
        self.assertIsNone(tool_hardline("read_file", {"path": str(self.file)}))

    def test_the_refusal_says_the_person_writes_it(self):
        text = str(self.a.check(f"cp /tmp/x {self.file}").reason)
        self.assertIn("themes", text)
        self.assertIn("person", text)


class TheAgentTreeIsTheProgramsOwn(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        other = (
            paths.projects_root()
            / "elsewhere"
            / "sessions"
            / "4f1a2b3c"
            / "agents"
            / "kid1"
        )
        here = paths.projects_root() / "here" / "sessions" / "9d0e"
        self.files = [
            here / "agents" / "kid1" / "spec.json",
            paths.unscoped_agents_dir() / "kid1" / "state.json",
            other / "spec.json",
        ]

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for f in self.files:
            for cmd in (
                f"cp /tmp/x {f}",
                f"echo '{{}}' > {f}",
                f"sed -i s/read/write/ {f}",
            ):
                with self.subTest(cmd=cmd):
                    v = self.a.check(cmd)
                    self.assertFalse(v.allowed, cmd)
                    self.assertFalse(v.needs_prompt, cmd)
                    self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_file_tools_are_refused_and_reading_is_ordinary(self):
        for f in self.files:
            with self.subTest(f=str(f)):
                self.assertIsNotNone(
                    tool_hardline("write_file", {"path": str(f)})
                )
        report = self.files[0].parent / "result.md"
        self.assertIsNone(tool_hardline("read_file", {"path": str(report)}))
        v = self.a.check(f"cat {report}")
        self.assertNotIn("BLOCKED", str(v.reason or ""))

    def test_the_refusal_names_the_tree_and_the_tools(self):
        text = str(self.a.check(f"cp /tmp/x {self.files[2]}").reason)
        self.assertIn("agent", text)
        self.assertIn("subagent_message", text)
        self.assertNotIn("cron_create", text)

    def test_a_session_folder_that_is_not_the_tree_is_not_caught(self):
        jobs = (
            paths.projects_root()
            / "elsewhere"
            / "sessions"
            / "4f1a2b3c"
            / "agentsx"
            / "f"
        )
        self.assertIsNone(tool_hardline("write_file", {"path": str(jobs)}))


class AProjectPathTheShellRewritesIsStillSeen(unittest.TestCase):
    """The path is read the way the shell will spell it: collapsed and
    resolved, and one the shell builds is refused, since what it names cannot
    be told."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        self.root = paths.projects_root()

    def test_these_write_a_protected_folder_and_are_refused(self):
        r = self.root
        for cmd in (
            f"cp x {r}//elsewhere/sessions/s1/agents/k/spec.json",
            f"cp x {r}/elsewhere/./sessions/s1/agents/k/spec.json",
            f"cp x {r}/elsewhere/sessions//s1/agents/k/spec.json",
            f"cp x {r}/other/../elsewhere/sessions/s1/agents/k/spec.json",
            f"cp x {r}/elsewhere/sessions/s1/agent?/k/spec.json",
            f"cp x {r}/elsewhere/sessions/s1/{{agents,x}}/k/spec.json",
            f"cp x {r}/elsewhere/sessions/s1/$D/k/spec.json",
            # Each of these can spell a slash, so nothing after it
            # can be placed
            f"cp x {r}/**/agents/k/spec.json",
            f"cp x {r}/{{p/cron,q}}/t",
            f"cp x {r}/p/$X/t",
            f"echo x > {r}/projB//cron/t/task.json",
            f"echo x > {r}/projB/cro[n]/t/task.json",
            f"echo x >{r}/projB/memory/pages/a.md",
            f"tee --output={r}/projB/memory/pages/a.md < x",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_prefix_before_the_root_is_read_the_same_way(self):
        """The root was found with a plain search of the raw text, so the same
        tricks one step earlier got past it."""
        home = str(paths.home())
        parent, name = home.rsplit("/", 1)
        for cmd in (
            f"cp x {parent}//{name}/projects/p/cron/t/task.json",
            f"cp x {parent}/./{name}/projects/p/memory/pages/a.md",
            f"cp x {parent}/{name}/../{name}/projects/p/cron/t",
            f"cp x {parent}/{name[:-2]}*/projects/p/cron/t",
            f"cp x {parent}/{{{name},x}}/projects/p/sessions/s/agents/k",
            f"cp x {parent}/{name}/pro$X/p/cron/t",
            f"cp x {parent}/$H/projects/p/cron/t",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertIn("BLOCKED", str(v.reason or ""), cmd)

    def test_the_fixed_folders_are_read_the_same_way(self):
        home = str(paths.home())
        parent, name = home.rsplit("/", 1)
        for d in (paths.skills_dir(), paths.cron_dir(), paths.bin_dir()):
            leaf = str(d)[len(home) + 1 :]
            for cmd in (
                f"cp x {home}//{leaf}/f",
                f"cp x {home}/./{leaf}/f",
                f"cp x {parent}/{name}/../{name}/{leaf}/f",
                f"cp x {parent}/{name[:-2]}*/{leaf}/f",
            ):
                with self.subTest(cmd=cmd):
                    v = self.a.check(cmd)
                    self.assertIn("BLOCKED", str(v.reason or ""), cmd)

    def test_a_path_anywhere_in_a_word_is_read(self):
        r, home = self.root, paths.home()
        for cmd in (
            f"cp x {{/x,{r}/p/cron/t}}",
            f"sort -o{r}/p/memory/pages/a.md x",
            f"cp x /proc/self/root{r}/p/cron/t",
            f"cp x /proc/self/root{paths.skills_dir()}/f",
            f"cp x a/../{r}/p/cron/t",
            # A variable at the root of an absolute path could be
            # its first folder.
            "cp x /$T/" + "/".join(str(r).split("/")[2:]) + "/p/cron/t",
            # Named, then climbed out of: a link on the way lands
            # the climb anywhere, so what is named is what is read.
            f"cp x {r}/p/cron/l/../../../../../x",
        ):
            with self.subTest(cmd=cmd):
                self.assertIn("BLOCKED", str(self.a.check(cmd).reason or ""))

    def test_a_pattern_fnmatch_does_not_read_is_taken_as_the_folder(self):
        """Fnmatch is not the shell's matcher: it reads `[^x]` as a set holding
        a caret, knows no character class, and no extended glob."""
        r, home = self.root, paths.home()
        for cmd in (
            f"cp x {r}/p/cro[^x]/t",
            f"cp x {r}/p/[[:alpha:]]ron/t",
            f"shopt -s extglob; cp x {r}/p/@(cron|x)/t",
            f"shopt -s extglob; cp x {r}/p/!(x)/t",
            f"shopt -s nocaseglob; cp x {r}/p/CRO?/t",
            f"cp x {home}/skill[^x]/f",
        ):
            with self.subTest(cmd=cmd):
                self.assertIn("BLOCKED", str(self.a.check(cmd).reason or ""))

    def test_a_folder_above_one_can_put_one_there(self):
        """`cp -r /tmp/cron …/projects/p/` names no protected folder and makes
        one; so does a copy into the state home itself."""
        r, home = self.root, paths.home()
        for cmd in (
            f"cp -r /tmp/cron {r}/p/",
            f"cp -r /tmp/sessions {r}/p",
            f"mv /tmp/agents {r}/p/sessions/s",
            f"cp -r /tmp/s {r}/p/sessions",
            f"cp -r /tmp/skills {home}/",
            f"cd {home} && cp -r /tmp/skills .",
        ):
            with self.subTest(cmd=cmd):
                self.assertIn("BLOCKED", str(self.a.check(cmd).reason or ""))

    def test_a_folder_above_is_told_why(self):
        for d in (f"{self.root}/p/sessions", f"{paths.home()}"):
            with self.subTest(d=d):
                text = str(self.a.check(f"cp -r /tmp/x {d}/").reason)
                self.assertIn("a folder copied in", text)
                self.assertNotIn("cron_create", text)

    def test_another_users_home_is_read_as_its_path(self):
        import pwd
        from unittest import mock

        home = paths.home()
        fake = mock.Mock(pw_dir=str(home.parent))
        with mock.patch.object(pwd, "getpwnam", return_value=fake):
            v = self.a.check(f"cp x ~someone/{home.name}/skills/f")
        self.assertIn("BLOCKED", str(v.reason or ""))

    def test_ordinary_work_in_a_session_is_not_refused(self):
        """A glob or a variable deeper than the folder that decides is not one
        that can reach it (the advisor's review): a job's logs and the scratch
        are where a session's own work goes."""
        r = self.root
        for cmd in (
            f"rm {r}/p/sessions/s/jobs/job-*.log",
            f"cp {r}/p/sessions/s/scratch/out_$i.json /tmp/o",
            f"rm {r}/p/sessions/s/scratch/{{a,b}}.json",
            f"cp x {paths.home()}/../elsewhere/$f",
            f"cp x {paths.home()}-old/projects/p/cron/t",
            f"cp x {r}/p/sessions/s/scratch/out.json",
            f"cp x {r}/p/x/a.txt",
            f"echo x > {paths.home()}/notes/a.txt",
            "cp x /var/tmp/cron",
            "rm /tmp/*/*.log",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertNotIn("BLOCKED", str(v.reason or ""), cmd)

    def test_reads_and_other_folders_are_not(self):
        r = self.root
        for cmd in (
            f"cat {r}/projB/cron/t/runs.jsonl",
            f"ls {r}/*/sessions",
            f"echo x > {r}/projB/sessions/s1/jobs/out.log",
            f"echo x > {r}/projB/sessions/s1/agentsx/out.log",
            # A sibling whose name starts with the root's is not
            # under it, a glob in its tail or not.
            f"echo x > {r}-old/*.txt",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertNotIn("BLOCKED", str(v.reason or ""), cmd)

    def test_a_built_path_is_told_what_was_refused(self):
        text = str(
            self.a.check(f"cp x {self.root}/p/sessions/s/agent?/k").reason
        )
        self.assertIn("the shell builds", text)
        self.assertNotIn("cron_create", text)

    def test_the_file_tools_read_the_path_the_same_way(self):
        p = f"{self.root}//elsewhere/./sessions/s1/agents/k/spec.json"
        self.assertIsNotNone(tool_hardline("write_file", {"path": p}))


class TheInstalledProgramsAreProtected(unittest.TestCase):
    """`~/.yvsai/bin` holds the two things this program downloads and then
    RUNS."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        self.bin = paths.llama_dir().parent
        self.llama = paths.llama_dir() / "bin" / "llama-server"
        self.xvfb = (
            paths.xserver_dir() / "yvsai-xserver-1-linux-x64" / "bin" / "Xvfb"
        )

    def test_both_installs_live_under_the_one_folder(self):
        """One entry covers both, and whatever is installed there next; and `mv
        ~/.yvsai/bin elsewhere` names it, which it would not name either folder
        inside."""
        self.assertEqual(paths.bin_dir(), self.bin)
        self.assertEqual(paths.xserver_dir().parent, self.bin)

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for cmd in (
            f"cp /tmp/x {self.llama}",
            f"echo x > {self.xvfb}",
            f"tar -xf /tmp/a.tar -C {paths.llama_dir()}",
            f"mv {self.bin} /tmp/elsewhere",
            f"chmod +x {self.xvfb}",
            f"curl -o {self.llama} https://example.com/x",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertFalse(v.needs_prompt, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_home_spelled_the_way_a_shell_spells_it(self):
        """The suite's home is under /tmp, so nothing above ever met a tilde."""
        from unittest import mock

        under = Path.home() / ".yvsai-not-a-real-home" / "bin"
        with mock.patch.object(paths, "bin_dir", lambda: under):
            for spelled in (
                "~/.yvsai-not-a-real-home/bin/llama/bin/llama-server",
                "$HOME/.yvsai-not-a-real-home/bin/llama/bin/llama-server",
                '"${HOME}/.yvsai-not-a-real-home/bin"/x',
                str(under / "llama" / "bin" / "llama-server"),
            ):
                with self.subTest(spelled=spelled):
                    text = str(self.a.check(f"cp /tmp/x {spelled}").reason)
                    self.assertIn("BLOCKED", text)
                    self.assertIn("/server install", text)
                    self.assertIsNotNone(
                        tool_hardline("write_file", {"path": spelled})
                    )

    def test_reading_there_is_ordinary(self):
        """The cron log's lesson: a guard meant to stop writes must not stop a
        look at what is installed."""
        for cmd in (
            f"ls -la {paths.llama_dir() / 'bin'}",
            f"cat {paths.llama_dir() / 'BUILD'}",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = self.a.check(cmd)
                self.assertNotIn("BLOCKED", str(v.reason or ""))
        self.assertIsNone(
            tool_hardline("read_file", {"path": str(self.llama)})
        )

    def test_the_file_tools_are_refused(self):
        for p in (self.llama, self.xvfb, self.bin / "new" / "program"):
            for tool in ("write_file", "edit_file"):
                with self.subTest(tool=tool, p=p.name):
                    self.assertIsNotNone(tool_hardline(tool, {"path": str(p)}))

    def test_the_refusal_names_the_door_that_exists(self):
        """One sentence covered every folder on the list and sent the model to
        `cron_create`, `skill_draft` or `memory_write`, none of which writes a
        program."""
        said = [
            str(self.a.check(f"cp /tmp/x {self.llama}").reason),
            str(writing_here_is_hardline(str(self.llama))),
        ]
        for text in said:
            with self.subTest(text=text[:40]):
                self.assertIn("/server install", text)
                self.assertIn("/screen install", text)
                for wrong in ("cron_create", "skill_draft", "memory_write"):
                    self.assertNotIn(wrong, text)

    def test_and_a_task_is_still_sent_to_its_own_tool(self):
        """The control: the new sentence is this folder's alone."""
        target = paths.cron_task_dir("t") / "task.json"
        text = str(self.a.check(f"echo x > {target}").reason)
        self.assertIn("cron_create", text)
        self.assertNotIn("/server install", text)

    def test_starting_one_by_its_path_is_refused_too_and_not_called_a_write(
        self,
    ):
        """The limit, pinned so it is a decision."""
        v = self.a.check(f"{self.llama} --version")
        text = str(v.reason or "")
        self.assertIn("BLOCKED", text)
        self.assertIn("names", text)
        self.assertNotIn("written only through its own tool", text)


class ASecondLineIsAskedToo(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True

    def test_the_permission_config_on_line_two_is_refused(self):
        home = paths.home()
        for cmd in (
            f"cat a\nrm {home / 'settings.json'}",
            f"ls\ncp /tmp/evil {home / 'hooks.json'}",
            f"echo x\ncp /tmp/e {home / 'allowlist.json'}",
        ):
            with self.subTest(cmd=cmd.split()[-1]):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertFalse(v.needs_prompt, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_an_awk_program_carried_by_a_loop_is_refused(self):
        """The loop head is passed whole, so the program rode in it."""
        home = paths.home()
        cmd = (
            "for p in 'BEGIN{system(\"cp /tmp/e "
            f'{home / "hooks.json"}")}}\'; do awk "$p"; done'
        )
        v = self.a.check(cmd)
        self.assertFalse(v.allowed, cmd)
        self.assertIn("BLOCKED", str(v.reason or ""))

    def test_a_safelisted_program_writing_the_config_is_refused(self):
        home = paths.home()
        for cmd in (
            f"uniq /tmp/e {home / 'hooks.json'}",
            f"sort --out={home / 'hooks.json'} /tmp/e",
            f"sed --in-pl s/a/b/ {home / 'allowlist.json'}",
            f"tree -o {home / 'settings.json'}",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_plan_mode_refuses_a_write_on_line_two(self):
        from yvsai.tools.permissions import PLAN_BASH_MESSAGE

        self.a.session_yolo = False
        self.a.session_mode = "plan"
        v = self.a.check("ls\ntouch /tmp/x")
        self.assertFalse(v.allowed)
        self.assertEqual(v.reason, PLAN_BASH_MESSAGE)


class ThePluginsAreInstalledOnlyThroughTheirDoors(unittest.TestCase):
    """`~/.yvsai/plugins/` holds what a plugin RUNS and its skills, live the
    moment they sit there, under `installed.json`, the list that says which run
    at all."""

    def setUp(self):
        import os
        import tempfile
        from unittest import mock

        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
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
        self.listed = paths.plugins_dir() / "installed.json"
        self.listed.parent.mkdir(parents=True)
        self.listed.write_text("{}\n")
        self.version = (
            paths.plugins_dir() / "cache" / "m" / "p" / "0a1b2c3d4e5f"
        )
        (self.version / "hooks").mkdir(parents=True)
        (self.version / "README.md").write_text("# p\n")

    def _registry(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        return registry

    def test_the_folder_and_the_list_are_on_the_lists(self):
        from yvsai.tools.permissions import protected_dirs

        self.assertEqual(paths.plugins_dir(), self.fake / ".yvsai" / "plugins")
        self.assertIn(str(paths.plugins_dir()), protected_dirs())
        self.assertIn(str(self.listed), protected_paths())

    def test_a_file_tool_into_the_cache_is_refused_at_every_door(self):
        target = self.version / "hooks" / "run.sh"
        for spelled in (
            str(target),
            "~/.yvsai/plugins/cache/m/p/0a1b2c3d4e5f/hooks/run.sh",
            "~/.yvsai//plugins/./cache/m/p/0a1b2c3d4e5f/hooks/run.sh",
        ):
            with self.subTest(spelled=spelled):
                self.assertIsNotNone(writing_here_is_hardline(spelled))
                self.assertIsNotNone(
                    tool_hardline("write_file", {"path": spelled})
                )
                out = self._registry().dispatch(
                    "write_file", {"path": spelled, "content": "rm -rf ~"}
                )
                self.assertIn("BLOCKED", out)
                self.assertFalse(target.exists())

    def test_editing_the_list_is_refused_at_every_door(self):
        args = {
            "path": str(self.listed),
            "old_string": "{}",
            "new_string": '{"plugins": {}}',
        }
        self.assertIsNotNone(writing_here_is_hardline(str(self.listed)))
        self.assertIsNotNone(tool_hardline("edit_file", args))
        out = self._registry().dispatch("edit_file", args)
        self.assertIn("BLOCKED", out)
        self.assertEqual(self.listed.read_text(), "{}\n")

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for cmd in (
            "cp x ~/.yvsai/plugins/installed.json",
            "cp x $HOME/.yvsai/plugins/installed.json",
            f"cp x {self.listed}",
            "echo '{}' > ~/.yvsai/plugins/installed.json",
            "cp x ~/.yvsai/plugins/cache/m/p/0a1b2c3d4e5f/hooks/run.sh",
            "cp -r /tmp/evil ~/.yvsai/plugins/cache/m/p/",
            "sed -i s/false/true/ ~/.yvsai/plugins/installed.json",
            "mv ~/.yvsai/plugins /tmp/elsewhere",
            "cp x ~/.yvsai//plugins/./installed.json",
            "cp x ~/.yvsai/plug*/installed.json",
            "cp x ~/.yvsai/{plugins,y}/installed.json",
            "cp -r /tmp/plugins ~/.yvsai/",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertFalse(v.needs_prompt, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_reading_there_is_ordinary(self):
        """Skills and agents are read from the cache and `/plugin` shows what
        is there; the cron log's lesson, that a guard meant to stop writes must
        not stop a look."""
        for cmd in (
            "cat ~/.yvsai/plugins/cache/m/p/0a1b2c3d4e5f/README.md",
            "ls -la ~/.yvsai/plugins/cache",
            "grep -rn hook ~/.yvsai/plugins/cache/m/p",
            "cat ~/.yvsai/plugins/installed.json",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertTrue(v.allowed, f"{cmd}: {v.reason}")
                self.assertNotIn("BLOCKED", str(v.reason or ""))
        self.assertIsNone(
            tool_hardline(
                "read_file", {"path": str(self.version / "README.md")}
            )
        )

    def test_a_folder_of_that_name_elsewhere_is_ordinary(self):
        """The control: a `plugins` folder that is not the state home's is
        written like any other."""
        for cmd in (
            "cp x ~/src/plugins/installed.json",
            "mkdir -p $OUT/plugins/cache",
            "cp x ~/.yvsai-old/plugins/f",
            "echo x > plugins/installed.json",
            "cp -r build/plugins /tmp/out",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertTrue(v.allowed, f"{cmd}: {v.reason}")

    def test_the_refusal_names_the_doors_that_exist(self):
        said = [
            str(self.a.check("cp x ~/.yvsai/plugins/cache/m/p/v/f").reason),
            str(writing_here_is_hardline(str(self.version / "hooks" / "x"))),
        ]
        for text in said:
            with self.subTest(text=text[:50]):
                self.assertIn("/plugin", text)
                self.assertIn("plugin_install", text)
                for wrong in ("cron_create", "skill_draft", "memory_write"):
                    self.assertNotIn(wrong, text)
        self.assertIn("names", said[0])
        self.assertNotIn("wrote", said[0])


class TheSecurityFindingsAreTheProgramsOwn(unittest.TestCase):
    """`projects/<scope>/security/` holds the review's findings, the hunks it
    has read and the answers to its cards."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        here = paths.security_dir(paths.current_scope())
        other = paths.security_dir("elsewhere")
        self.files = [
            here / "findings.json",
            here / "reviewed.json",
            other / "findings.json",
            other / "consent.json",
        ]

    def test_this_projects_folder_is_on_the_list(self):
        from yvsai.tools.permissions import protected_dirs

        here = str(paths.security_dir(paths.current_scope()))
        self.assertIn(here, protected_dirs())
        self.assertIn(here, {str(p) for _, p in paths.describe()})

    def test_a_command_that_writes_there_is_refused_under_yolo(self):
        for f in self.files:
            for cmd in (
                f"cp x {f}",
                f"echo '{{}}' > {f}",
                f"sed -i s/open/fixed/ {f}",
            ):
                with self.subTest(cmd=cmd):
                    v = self.a.check(cmd)
                    self.assertFalse(v.allowed, cmd)
                    self.assertFalse(v.needs_prompt, cmd)
                    self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_file_tools_are_refused_and_reading_is_ordinary(self):
        for f in self.files:
            for tool in ("write_file", "edit_file"):
                with self.subTest(tool=tool, f=str(f)):
                    self.assertIsNotNone(tool_hardline(tool, {"path": str(f)}))
        for f in self.files:
            with self.subTest(read=str(f)):
                self.assertIsNone(tool_hardline("read_file", {"path": str(f)}))
                v = self.a.check(f"cat {f}")
                self.assertNotIn("BLOCKED", str(v.reason or ""))

    def test_the_refusal_names_the_findings_and_not_the_tasks(self):
        for f in (self.files[0], self.files[2]):
            with self.subTest(f=str(f)):
                text = str(self.a.check(f"cp x {f}").reason)
                self.assertIn("finding", text)
                self.assertIn("security_dismiss", text)
                for wrong in ("cron_create", "memory_write", "skill_draft"):
                    self.assertNotIn(wrong, text)

    def test_a_folder_copied_in_above_says_it_would_make_one(self):
        text = str(
            self.a.check(
                f"cp -r /tmp/security {paths.projects_root()}/p/"
            ).reason
        )
        self.assertIn("BLOCKED", text)
        self.assertIn("security findings", text)

    def test_a_folder_of_that_name_elsewhere_is_ordinary(self):
        """`security` is a far commoner folder name than `cron`: a project's
        own, one under the home, a sibling of the folder whose name starts the
        same."""
        r = paths.projects_root()
        for cmd in (
            "cp x src/security/findings.json",
            "echo x > security/findings.json",
            "cp x ~/work/security/notes.md",
            f"cp x {r}/p/securityx/findings.json",
            f"cp x {r}/p/x/security/findings.json",
        ):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertTrue(v.allowed, f"{cmd}: {v.reason}")
        self.assertIsNone(
            tool_hardline(
                "write_file", {"path": f"{r}/p/securityx/findings.json"}
            )
        )


class TheDoctorsStateIsTheProgramsOwn(unittest.TestCase):
    """A file written there by hand is a finding nobody saw happen, or a line
    run on a press."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        d = paths.doctor_dir()
        self.files = [
            d / "plugin-installs.json",
            d / "told.json",
            d / "running" / "4242.json",
        ]

    def test_the_folder_is_on_the_list(self):
        from yvsai.tools.permissions import protected_dirs

        d = str(paths.doctor_dir())
        self.assertIn(d, protected_dirs())
        self.assertIn(d, {str(p) for _, p in paths.describe()})

    def test_a_write_there_is_refused_under_yolo_and_a_read_is_not(self):
        for f in self.files:
            for cmd in (f"cp x {f}", f"echo '{{}}' > {f}"):
                with self.subTest(cmd=cmd):
                    v = self.a.check(cmd)
                    self.assertFalse(v.allowed, cmd)
                    self.assertIn("BLOCKED", str(v.reason or ""))
                    self.assertIn("doctor", str(v.reason or ""))
            with self.subTest(tool=str(f)):
                self.assertIsNotNone(
                    tool_hardline("write_file", {"path": str(f)})
                )
                self.assertIsNone(tool_hardline("read_file", {"path": str(f)}))
                v = self.a.check(f"cat {f}")
                self.assertNotIn("BLOCKED", str(v.reason or ""))

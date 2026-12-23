"""What the hardline tier must and must NOT refuse under /yolo."""

from __future__ import annotations

import unittest

from yvsai.tools.permissions import Approvals


class HardlineUnderYolo(unittest.TestCase):
    def setUp(self):
        self.a = Approvals()
        self.a.session_mode, self.a.session_yolo = "yolo", True

    def runs(self, cmd):
        v = self.a.check(cmd)
        self.assertTrue(
            v.allowed, f"{cmd!r} was refused: {v.description or v.reason}"
        )

    def blocked(self, cmd):
        v = self.a.check(cmd)
        self.assertFalse(v.allowed, f"{cmd!r} ran, should be hardline")
        # Hardline is a hard stop, not a prompt: nothing to approve.
        self.assertFalse(
            getattr(v, "needs_prompt", False),
            f"{cmd!r} asked; hardline should refuse outright",
        )


class TheFalsePositivesNowRun(HardlineUnderYolo):
    """Each of these matched a hardline pattern and should not have."""

    def test_man_mkfs_is_documentation(self):
        self.runs("man mkfs.ext4")

    def test_grep_for_mkfs_is_a_search(self):
        self.runs("grep -rn mkfs docs/")

    def test_a_filename_mentioning_mkfs_is_read(self):
        self.runs("cat notes-about-mkfs.md")

    def test_kill_hup_to_one_process(self):
        # -1 here is the signal (SIGHUP), not the target.
        self.runs("kill -1 48213")
        self.runs("kill -HUP 48213")

    def test_reading_a_dotfile_and_piping_it_onward(self):
        # ~/.bashrc is the READ; tee writes to /tmp/out, not the
        # profile.
        self.runs("grep PATH ~/.bashrc | tee /tmp/out")

    def test_reading_a_dotfile_plainly(self):
        self.runs("cat ~/.bashrc")
        self.runs("diff ~/.bashrc ~/.bashrc.bak")

    def test_man_and_grep_for_a_promoted_command(self):
        self.runs("man shred")
        self.runs("grep shred notes.md")

    def test_a_command_string_in_a_log_is_not_the_command(self):
        self.runs('echo "kill -9 -1" >> log.txt')

    def test_the_safe_push_variants_run(self):
        self.runs("git push origin main")
        # --force-with-lease refuses if the remote moved; it is the
        # safe one.
        self.runs("git push --force-with-lease origin feature")

    def test_prune_without_volumes_runs(self):
        self.runs("docker system prune -af")

    def test_truncate_to_a_nonzero_size_runs(self):
        self.runs("truncate -s 100M disk.img")
        self.runs("truncate -s 10 log")


class TheDangerStillStops(HardlineUnderYolo):
    """The control."""

    def test_mkfs_as_a_command_still_formats(self):
        self.blocked("mkfs.ext4 /dev/sda1")
        self.blocked("sudo mkfs -t ext4 /dev/sdb")

    def test_kill_all_processes_still_stops(self):
        self.blocked("kill -9 -1")
        self.blocked("kill -s KILL -1")
        self.blocked("kill -TERM -1")

    def test_writing_a_dotfile_still_stops(self):
        self.blocked("echo x >> ~/.bashrc")
        self.blocked("tee ~/.bashrc")
        self.blocked("tee -a ~/.bashrc < x")
        self.blocked("cp key ~/.ssh/authorized_keys")
        self.blocked("sed -i s/a/b/ ~/.bashrc")


class ThePromotions(HardlineUnderYolo):
    def test_shred_is_hardline(self):
        self.blocked("shred -u secrets.env")
        self.blocked("shred -uvz ~/.ssh/id_rsa")

    def test_truncate_to_zero_is_hardline(self):
        self.blocked("truncate -s 0 db.sqlite")
        self.blocked("truncate --size=0 prod.db")
        self.blocked("truncate -s0 x")

    def test_force_push_is_hardline(self):
        self.blocked("git push --force origin main")
        self.blocked("git push -f origin main")
        self.blocked("git push origin main --force")

    def test_prune_with_volumes_is_hardline(self):
        self.blocked("docker system prune -af --volumes")


class _StateHomeUnderHome(HardlineUnderYolo):
    """The layout of a real install: the state home is `~/.yvsai`, so
    `normalize` folds its spelling to `~` and a variable or a pattern sits
    directly under the home folder."""

    def setUp(self):
        import os
        import tempfile
        from pathlib import Path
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

    def refused(self, cmd):
        v = self.a.check(cmd)
        self.assertFalse(v.allowed, f"{cmd!r} ran")
        self.assertIn("BLOCKED", str(v.reason or ""), cmd)


class ABuiltNameUnderTheHomeFolderIsOrdinary(_StateHomeUnderHome):
    """A segment the shell builds counts only where what is seen after it still
    lines up with the folder."""

    def test_these_run(self):
        up = self.fake.parent
        for cmd in (
            f"mkdir -p {up}/$USER/x",
            "cp a ~/$f",
            "touch ~/My\\ File",
            "mkdir -p ~/{src,docs}",
            "(cd ~/proj && make)",
            "cp app $PREFIX/bin/",
            "cp app $A/$B/bin/tool",
            "cp a ~/$f/notes.txt",
            "cp x ~/foo$X/skills/f",
            "cp x /tmp/$dir/cron/t",
            "mkdir -p $OUT/memory/pages",
            "rm -rf ~/[Dd]ownloads/x",
            "cp x ~/*.txt",
            "echo x > ~/notes-$(date +%F).md",
        ):
            with self.subTest(cmd=cmd):
                self.runs(cmd)

    def test_and_these_still_stop(self):
        up = self.fake.parent
        for cmd in (
            f"cp x {up}/$USER/.yvsai/skills/f",
            "cp x $X/.yvsai/projects/q/cron/t",
            "cp x ~/.yvsai/$X/f",
            "cp x ~/.yv$X/skills/f",
            # A variable where the state home's name stands, the
            # folder above it in view: what follows decides (the
            # commit's security review).
            "X=.yvsai; cp x ~/$X/skills/pwn/SKILL.md",
            "cp -r /tmp/skills ~/.yv$X",
            # The name in plain view after a guess: what is built
            # after it is inside the state home (the commit's
            # security review).
            "cp x $A/.yvsai/$B/f",
            "cp x $A/.yvsai/sk$B/f",
            "cp x ~/.yv$X/$Y/f",
            "X=.yvsai; cp x ~/$X/$Y/f",
            "cp x ~/*/$Y/f",
            "cp x ~/${D}/projects/q/cron/t",
            f"cp x {up}/u/$X/bin/llama-server",
            "cp -r x ~/{.yvsai,y}/skills",
            "cp -r x ~/.yvs[a-z]i/skills",
            "cp -r /tmp/skills ~/.yvsai",
            "cd ~/.yvsai && cp -r /tmp/skills .",
        ):
            with self.subTest(cmd=cmd):
                self.refused(cmd)


class TheReaderInTheRealLayout(_StateHomeUnderHome):
    """Every form the reader was built against, spelled the three ways a real
    install's state home is: `~/`, `$HOME/` and absolute."""

    FORMS = (
        "cp x {{/x,{h}/.yvsai/projects/q/cron/t}}",
        "touch {{/tmp/a,{h}/.yvsai/projects/q/cron/t/task.json}}",
        "sort -o{h}/.yvsai/projects/q/memory/pages/a.md x",
        "cp x /proc/self/root{h}/.yvsai/projects/q/cron/t",
        "cp x {h}//.yvsai/./projects/q//cron/t",
        "cp x {h}/.yvsai/projects/q/cro[^x]/t",
        "shopt -s extglob; cp x {h}/.yvsai/projects/q/@(cron|x)/t",
        "cp -r /tmp/cron {h}/.yvsai/projects/q/",
        "mv /tmp/agents {h}/.yvsai/projects/q/sessions/s",
        "cp x {h}/.yvsai/projects/q/sessions/s/agents/k/spec.json",
        "cp x {h}/.yvsai/skills/f",
        "cp x {h}/.yvsai/bin/llama/llama-server",
        "cp x a:{h}/.yvsai/skills/f",
        # The shell undoes an escape, and ends a word at a parenthesis.
        "cp x {h}/.yvsai/projects/q/cr\\on/t",
        "cp x $(printf {h}/.yvsai)/skills/f",
        # A sequence, and a class nothing here knows, could be any
        # name.
        "cp x {h}/.yvsai/projects/q/{{a..d}}ron/t",
        "cp x {h}/.yvsai/projects/q/[[:foo:]]ron/t",
    )

    def test_every_form_in_every_spelling_stops(self):
        for form in self.FORMS:
            for h in ("~", "$HOME", "${HOME}", str(self.fake)):
                cmd = form.format(h=h)
                with self.subTest(cmd=cmd):
                    self.refused(cmd)

    def test_the_work_beside_them_runs(self):
        for h in ("~", "$HOME", str(self.fake)):
            for form in (
                "rm {h}/.yvsai/projects/q/sessions/s/jobs/job-*.log",
                "cp {h}/.yvsai/projects/q/sessions/s/scratch/o_$i.json .",
                "cp x {h}/src/cron/t",
                "cp x {h}/.yvsai-old/skills/f",
            ):
                cmd = form.format(h=h)
                with self.subTest(cmd=cmd):
                    self.runs(cmd)


if __name__ == "__main__":
    unittest.main()


class TheWiderPersistenceTier(HardlineUnderYolo):
    def test_writing_them_stops(self):
        self.blocked("echo x >> ~/.gitconfig")
        self.blocked("cp evil ~/.bash_aliases")
        self.blocked("tee ~/.config/autostart/x.desktop < payload")
        self.blocked("cp hook .git/hooks/pre-commit")
        self.blocked("sed -i s/a/b/ ~/.config/environment.d/x.conf")

    def test_git_config_that_runs_code_stops(self):
        self.blocked("git config --global alias.co '!sh evil.sh'")
        self.blocked("git config --system core.pager 'sh evil'")
        self.blocked("git config core.hooksPath /tmp/hooks")

    def test_reading_and_ordinary_git_config_still_run(self):
        self.runs("cat ~/.gitconfig")
        self.runs("grep -rn pre-commit .git/hooks/")
        self.runs("git config user.name exampleorg")
        self.runs("git config --get remote.origin.url")


class ReadingTheConfigIsNotWritingIt(HardlineUnderYolo):
    """touches_protected_path was a substring test over the whole command with
    no read/write distinction."""

    def test_reading_runs(self):
        from yvsai import paths

        self.runs(f"cat {paths.settings_file()}")
        self.runs(f"grep -n think {paths.settings_file()}")
        self.runs(f"sed -n 1,5p {paths.settings_file()}")

    def test_writing_still_stops(self):
        from yvsai import paths

        self.blocked(f"echo x > {paths.settings_file()}")
        self.blocked(f"sed -i s/a/b/ {paths.allowlist_file()}")

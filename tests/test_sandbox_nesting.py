"""What sits inside what, and which one wins."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from yvsai import paths
from yvsai.core import sandbox
from yvsai.tools import permissions

needs_bwrap = unittest.skipUnless(
    sandbox.bwrap_available(), "no working bubblewrap"
)


class _Fenced(unittest.TestCase):
    """The sandbox's settings put back, and one way to run a command."""

    def setUp(self):
        was = (
            sandbox.mode,
            sandbox.extra_roots,
            sandbox.delegation,
            sandbox.hide,
            sandbox.extra_reads,
        )
        self.addCleanup(
            lambda: sandbox.configure(*was[:3], secrets=was[3], read=was[4])
        )
        self.work = Path(tempfile.mkdtemp(prefix="nest-"))

    def set(self, *, hide="", reads="", mode="workspace"):
        sandbox.configure(mode, "", "deny", secrets=hide, read=reads)

    def run_in(self, script, roots=None, mode="workspace"):
        roots = [str(r) for r in (roots or [self.work])]
        argv = sandbox.wrap(["/bin/sh", "-c", script], mode=mode, roots=roots)
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "TMPDIR": roots[0]},
        )
        return p.stdout + p.stderr


@needs_bwrap
class AHiddenPathInsideTheWorkingFolder(_Fenced):
    def test_a_hidden_directory_stays_hidden(self):
        inner = self.work / ".ssh"
        inner.mkdir()
        (inner / "key").write_text("TOPSECRET")
        self.set(hide=str(inner))
        out = self.run_in(f"cat {inner}/key 2>&1; ls -A {inner}; echo DONE")
        self.assertNotIn("TOPSECRET", out)
        self.assertNotIn("key\n", out)
        self.assertIn("DONE", out)

    def test_a_hidden_file_reads_empty_and_still_lists(self):
        f = self.work / ".netrc"
        f.write_text("TOPSECRET")
        self.set(hide=str(f))
        out = self.run_in(f"cat {f} 2>&1; echo ---; ls -A {self.work}")
        self.assertNotIn("TOPSECRET", out)
        self.assertIn(".netrc", out.split("---")[1])

    def test_the_rest_of_the_folder_is_still_worked_in(self):
        """The control: hiding one directory hides one directory."""
        inner = self.work / ".ssh"
        inner.mkdir()
        (self.work / "notes").write_text("ORDINARY")
        self.set(hide=str(inner))
        out = self.run_in(
            f"cat {self.work}/notes; echo new > {self.work}/made; "
            f"cat {self.work}/made"
        )
        self.assertIn("ORDINARY", out)
        self.assertIn("new", out)
        self.assertEqual((self.work / "made").read_text(), "new\n")

    def test_a_working_folder_inside_a_hidden_one_is_still_worked_in(self):
        """The other nesting, and the one that must not flip."""
        secret = self.work / "vault"
        proj = secret / "proj"
        proj.mkdir(parents=True)
        (secret / "key").write_text("TOPSECRET")
        (proj / "a").write_text("MINE")
        self.set(hide=str(secret))
        out = self.run_in(
            f"cat {proj}/a; echo new > {proj}/b && cat {proj}/b; "
            f"cat {secret}/key 2>&1",
            roots=[proj],
        )
        self.assertIn("MINE", out)
        self.assertIn("new", out)
        self.assertNotIn("TOPSECRET", out)

    def test_the_file_tools_are_held_to_the_same(self):
        inner = self.work / ".ssh"
        inner.mkdir()
        (inner / "key").write_text("TOPSECRET")
        f = self.work / ".netrc"
        f.write_text("TOPSECRET")
        self.set(hide=f"{inner} {f}")
        cwd = str(self.work)
        self.assertFalse(sandbox.readable(str(inner / "key"), cwd))
        self.assertFalse(sandbox.writable(str(inner / "new"), cwd))
        self.assertFalse(sandbox.readable(str(f), cwd))
        self.assertFalse(sandbox.writable(str(f), cwd))
        # The controls: the folder itself, and the nesting that must
        # not flip.
        self.assertTrue(sandbox.readable(str(self.work / "notes"), cwd))
        self.assertTrue(sandbox.writable(str(self.work / "notes"), cwd))
        self.assertTrue(sandbox.readable(str(inner / "key"), str(inner)))

    def test_the_refusal_says_hidden_and_not_outside_the_workspace(self):
        """A path under the working folder is not "outside the workspace", and
        `/set sandbox_read` would not open it."""
        inner = self.work / ".ssh"
        inner.mkdir()
        (inner / "key").write_text("TOPSECRET")
        self.set(hide=str(inner))
        said = permissions.sandbox_refusal(
            "read_file", {"path": str(inner / "key")}, str(self.work)
        )
        self.assertTrue(said.startswith("BLOCKED:"), said)
        self.assertIn("sandbox_hide", said)
        self.assertNotIn("outside the workspace", said)


@needs_bwrap
class AWorkingFolderReachedThroughALink(_Fenced):
    """The `bash` tool takes a `cwd`, and the model chooses it."""

    def setUp(self):
        super().setUp()
        self.inner = self.work / ".ssh"
        self.inner.mkdir()
        (self.inner / "key").write_text("TOPSECRET")
        (self.work / "notes").write_text("ORDINARY")
        self.set(hide=str(self.inner))

    def test_a_link_from_outside_the_folder(self):
        side = Path(tempfile.mkdtemp(prefix="nest-side-"))
        link = side / "alias"
        os.symlink(self.work, link)
        out = self.run_in(
            f"cat {link}/.ssh/key 2>&1; cat {link}/notes; echo DONE",
            roots=[link],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("ORDINARY", out)
        self.assertIn("DONE", out)

    def test_a_link_made_inside_the_folder(self):
        """`ln -s . a` is a write the workspace allows."""
        link = self.work / "a"
        os.symlink(".", link)
        out = self.run_in(
            f"cat {link}/.ssh/key 2>&1; cat {self.work}/.ssh/key 2>&1; "
            f"cat {link}/notes; echo DONE",
            roots=[link],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("ORDINARY", out)

    def test_the_folder_and_a_link_to_it_both_chosen(self):
        link = self.work / "a"
        os.symlink(".", link)
        out = self.run_in(
            f"cat {link}/.ssh/key 2>&1; cat {self.work}/.ssh/key 2>&1; "
            f"cat {self.work}/notes; echo DONE",
            roots=[self.work, link],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("ORDINARY", out)

    def test_a_hidden_file_through_a_link(self):
        f = self.work / ".netrc"
        f.write_text("TOPSECRET")
        self.set(hide=f"{self.inner} {f}")
        side = Path(tempfile.mkdtemp(prefix="nest-side-"))
        link = side / "alias"
        os.symlink(self.work, link)
        out = self.run_in(f"cat {link}/.netrc 2>&1; echo DONE", roots=[link])
        self.assertNotIn("TOPSECRET", out)

    def test_the_file_tools_resolve_the_link(self):
        side = Path(tempfile.mkdtemp(prefix="nest-side-"))
        link = side / "alias"
        os.symlink(self.work, link)
        self.assertFalse(
            sandbox.readable(str(link / ".ssh" / "key"), str(link))
        )
        self.assertTrue(sandbox.readable(str(link / "notes"), str(link)))


@needs_bwrap
class ReadonlyBindsNoWorkingFolderBackOnTheNamespaceAlone(_Fenced):
    def bare(self, script, roots):
        """The namespace and nothing else: no stage, so no Landlock."""
        pre = sandbox._bwrap_prefix([str(r) for r in roots], "readonly")
        p = subprocess.run(
            [*pre, "/bin/sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        return p.stdout + p.stderr

    def test_the_working_folder_is_not_writable(self):
        self.set(mode="readonly")
        out = self.bare(
            f"echo x > {self.work}/made 2>&1; echo rc=$?", [self.work]
        )
        self.assertNotIn("rc=0", out)
        self.assertFalse((self.work / "made").exists())

    def test_it_is_still_read_and_stood_in(self):
        """The control: the folder reads, and the command starts in it."""
        (self.work / "notes").write_text("ORDINARY")
        self.set(mode="readonly")
        out = self.bare("cat notes; pwd", [self.work])
        self.assertIn("ORDINARY", out)
        self.assertIn(str(self.work), out)

    def test_working_inside_a_hidden_folder_shows_nothing_of_it(self):
        """Under `workspace` somebody inside a hidden folder chose it and the
        root wins."""
        secret = self.work / "vault"
        secret.mkdir()
        (secret / "key").write_text("TOPSECRET")
        self.set(mode="readonly", hide=str(secret))
        out = self.bare(f"cat {secret}/key 2>&1; echo DONE", [secret])
        self.assertNotIn("TOPSECRET", out)
        self.assertFalse(sandbox.readable(str(secret / "key"), str(secret)))


@needs_bwrap
class TheLimitsAreTestsToo(_Fenced):
    """What the fence does NOT do, held so a description of it wider than the
    fence is the next red test and not the next hole."""

    def test_landlock_alone_cannot_carve_a_folder_out_of_one_it_grants(self):
        """A Landlock rule grants a whole hierarchy and nothing takes a piece
        back, so without a namespace a hidden directory inside the working
        folder is hidden from the file tools and NOT from a shell command."""
        if not sandbox.available():
            self.skipTest("no landlock on this kernel")
        inner = self.work / ".ssh"
        inner.mkdir()
        (inner / "key").write_text("TOPSECRET")
        self.set(hide=str(inner))
        with unittest.mock.patch.object(
            sandbox, "bwrap_available", lambda: False
        ):
            out = self.run_in(f"cat {inner}/key")
        self.assertIn("TOPSECRET", out)
        self.assertFalse(sandbox.readable(str(inner / "key"), str(self.work)))


class _StateUnderTheFolder(_Fenced):
    """A state directory of its own inside the working folder, as the real one
    is inside the home directory."""

    def setUp(self):
        super().setUp()
        self.addCleanup(
            os.environ.__setitem__, "YVSAI_HOME", os.environ["YVSAI_HOME"]
        )
        self.home = self.work / "state"
        os.environ["YVSAI_HOME"] = str(self.home)
        self.home.mkdir()
        self.keys = paths.keys_file()
        self.keys.write_text('{"k": "TOPSECRET"}')
        paths.providers_file().write_text('{"p": {"base_url": "TOPSECRET"}}')
        (self.home / "yvsai.db").write_text("TOPSECRET")
        self.pages = paths.global_memory_dir() / "pages"
        self.pages.mkdir(parents=True, exist_ok=True)
        (self.pages / "who.md").write_text("A-PAGE")
        self.scratch = Path(sandbox.scratch())
        self.assertIn(str(self.home), str(self.scratch))


@needs_bwrap
class ThisProgramsStateUnderTheWorkingFolder(_StateUnderTheFolder):
    def roots(self):
        return [self.work, self.scratch]

    def test_the_key_store_cannot_be_read(self):
        self.set()
        out = self.run_in(
            f"cat {self.keys} 2>&1; cat {paths.providers_file()} 2>&1; "
            f"cat {self.home}/yvsai.db 2>&1; echo DONE",
            roots=self.roots(),
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("DONE", out)

    def test_nothing_made_at_its_root_lands_on_the_disk(self):
        """hooks.json does not exist until somebody writes one, so it cannot be
        a mount point."""
        self.set()
        hooks = paths.hooks_file()
        self.run_in(
            f"echo '{{}}' > {hooks} 2>&1; echo x > {self.keys} 2>&1",
            roots=self.roots(),
        )
        self.assertFalse(hooks.exists())
        self.assertEqual(self.keys.read_text(), '{"k": "TOPSECRET"}')

    def test_what_the_model_is_sent_back_to_read_still_reads(self):
        """The control: `state_reads()` is not hidden by the mask that hides
        the directory around it."""
        self.set()
        self.assertIn(str(paths.global_memory_dir()), sandbox.state_reads())
        out = self.run_in(f"cat {self.pages}/who.md", roots=self.roots())
        self.assertIn("A-PAGE", out)

    def test_and_it_is_read_only_there(self):
        self.set()
        self.run_in(
            f"echo CHANGED > {self.pages}/who.md 2>&1", roots=self.roots()
        )
        self.assertEqual((self.pages / "who.md").read_text(), "A-PAGE")

    def test_the_scratch_is_still_written(self):
        self.set()
        out = self.run_in(
            f"echo made > {self.scratch}/f && cat {self.scratch}/f",
            roots=self.roots(),
        )
        self.assertIn("made", out)
        self.assertEqual((self.scratch / "f").read_text(), "made\n")

    def test_the_rest_of_the_working_folder_is_untouched(self):
        (self.work / "notes").write_text("ORDINARY")
        self.set()
        out = self.run_in(
            f"cat {self.work}/notes; echo new > {self.work}/made",
            roots=self.roots(),
        )
        self.assertIn("ORDINARY", out)
        self.assertEqual((self.work / "made").read_text(), "new\n")

    def test_a_chosen_read_of_the_folder_above_hides_it_the_same(self):
        """`/set sandbox_read ~` is the same exposure by the read door."""
        elsewhere = Path(tempfile.mkdtemp(prefix="nest-cwd-"))
        self.set(reads=str(self.work))
        out = self.run_in(
            f"cat {self.keys} 2>&1; cat {self.pages}/who.md; echo DONE",
            roots=[elsewhere, self.scratch],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("A-PAGE", out)
        self.assertIn("DONE", out)

    def test_working_IN_the_state_directory_still_masks_the_keys(self):
        (self.home / "notes").write_text("ORDINARY")
        self.set()
        out = self.run_in(
            f"cat {self.keys} 2>&1; cat {self.home}/notes; echo DONE",
            roots=[self.home, self.scratch],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("ORDINARY", out)
        self.assertIn("DONE", out)

    def test_through_a_link_to_the_folder_above(self):
        side = Path(tempfile.mkdtemp(prefix="nest-side-"))
        link = side / "alias"
        os.symlink(self.work, link)
        self.set()
        hooks = link / "state" / paths.hooks_file().name
        out = self.run_in(
            f"cat {link}/state/{self.keys.name} 2>&1; "
            f"echo '{{}}' > {hooks} 2>&1; echo DONE",
            roots=[link, self.scratch],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("DONE", out)
        self.assertFalse(paths.hooks_file().exists())

    def test_the_limit_a_config_file_not_yet_made_can_be_made_from_inside(
        self,
    ):
        """The write guard on `protected_paths()` still refuses the shell
        commands and file tools that name it; a program that writes it by its
        own means is what this limit leaves."""
        self.set()
        hooks = paths.hooks_file()
        self.addCleanup(hooks.unlink, missing_ok=True)
        self.run_in(
            f"echo '{{}}' > {hooks} 2>&1", roots=[self.home, self.scratch]
        )
        self.assertTrue(hooks.exists())
        self.assertFalse(sandbox.writable(str(hooks), str(self.home)))

    def test_readonly_masks_the_keys_too(self):
        """`readonly` binds the whole disk, read-only; the key store is on that
        disk."""
        self.set(mode="readonly")
        out = self.run_in(
            f"cat {self.keys} 2>&1; echo DONE", roots=[], mode="readonly"
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("DONE", out)


class TheFileToolsSeeTheSameStateDirectory(_StateUnderTheFolder):
    """The in-process half, which needs no namespace to test."""

    def test_the_key_store_is_not_readable_or_writable(self):
        self.set()
        cwd = str(self.work)
        self.assertFalse(sandbox.readable(str(self.keys), cwd))
        self.assertFalse(sandbox.writable(str(self.keys), cwd))
        self.assertFalse(sandbox.readable(str(self.home / "yvsai.db"), cwd))
        self.assertFalse(sandbox.writable(str(paths.hooks_file()), cwd))

    def test_the_controls(self):
        self.set()
        cwd = str(self.work)
        self.assertTrue(sandbox.readable(str(self.pages / "who.md"), cwd))
        self.assertFalse(sandbox.writable(str(self.pages / "who.md"), cwd))
        self.assertTrue(sandbox.writable(str(self.scratch / "f"), cwd))
        self.assertTrue(sandbox.readable(str(self.work / "notes"), cwd))
        self.assertTrue(sandbox.writable(str(self.work / "notes"), cwd))

    def test_working_in_the_state_directory_still_refuses_the_keys(self):
        self.set()
        cwd = str(self.home)
        self.assertFalse(sandbox.readable(str(self.keys), cwd))
        self.assertTrue(sandbox.readable(str(self.home / "notes"), cwd))

    def test_off_is_untouched(self):
        self.set(mode="off")
        self.assertTrue(sandbox.readable(str(self.keys), str(self.work)))

    def test_readonly_refuses_the_keys_and_reads_the_rest(self):
        """`readonly` reads the disk."""
        secret = self.work / "vault"
        secret.mkdir()
        (secret / "key").write_text("TOPSECRET")
        self.set(mode="readonly", hide=str(secret))
        cwd = str(self.work)
        self.assertFalse(sandbox.readable(str(self.keys), cwd))
        self.assertFalse(sandbox.readable(str(secret / "key"), cwd))
        said = permissions.sandbox_refusal(
            "read_file", {"path": str(self.keys)}, cwd
        )
        self.assertTrue(said.startswith("BLOCKED:"), said)
        # The controls: the rest of the state directory and of the
        # disk.
        self.assertTrue(sandbox.readable(str(self.home / "yvsai.db"), cwd))
        self.assertTrue(sandbox.readable("/etc/hostname", cwd))
        self.assertEqual(
            permissions.sandbox_refusal(
                "read_file", {"path": "/etc/hostname"}, cwd
            ),
            "",
        )

    def test_every_config_path_is_inside_the_state_directory(self):
        """The fence blanks these files."""
        home = str(paths.home())
        for p in sandbox.config_paths():
            with self.subTest(path=p):
                self.assertTrue(p.startswith(home + "/"), p)

    def test_a_config_file_not_yet_made_is_refused_all_the_same(self):
        """In-process there is no mount point to need."""
        self.set()
        hooks = paths.hooks_file()
        self.assertFalse(hooks.exists())
        self.assertFalse(sandbox.writable(str(hooks), str(self.home)))
        self.assertFalse(sandbox.readable(str(hooks), str(self.home)))

    def test_the_refusal_names_the_state_directory(self):
        self.set()
        said = permissions.sandbox_refusal(
            "read_file", {"path": str(self.keys)}, str(self.work)
        )
        self.assertTrue(said.startswith("BLOCKED:"), said)
        self.assertIn("this program's own state", said)
        self.assertNotIn("outside the workspace", said)
        self.assertNotIn("sandbox off", said)


class _TokensUnderTheFolder(_StateUnderTheFolder):
    def setUp(self):
        super().setUp()
        self.auth = paths.subscription_dir() / "auth"
        self.auth.mkdir(parents=True)
        self.token = self.auth / "claude-you@example.com.json"
        self.token.write_text('{"refresh_token": "TOPSECRET"}')


class TheTokensAreKeptFromTheFileTools(_TokensUnderTheFolder):
    def test_working_in_the_state_directory_still_refuses_them(self):
        self.set()
        self.assertFalse(sandbox.readable(str(self.token), str(self.home)))
        self.assertEqual(
            sandbox.withheld(str(self.token), str(self.home)), "config"
        )

    def test_readonly_refuses_them(self):
        self.set(mode="readonly")
        self.assertFalse(sandbox.readable(str(self.token), str(self.work)))

    def test_a_search_of_the_folder_holding_them_passes_them_by(self):
        self.set(mode="readonly")
        held = sandbox.walk_guard(str(self.work))
        self.assertTrue(any(str(self.token).startswith(h) for h in held), held)


class TheFeedbackTicketsAreKeptFromTheFileTools(_StateUnderTheFolder):
    """tickets.json holds each ticket's secret, which reads its reply: kept
    from the model's reads the way the key store is (the review of the feedback
    branch)."""

    def setUp(self):
        super().setUp()
        self.tickets = paths.telemetry_dir() / "tickets.json"
        self.tickets.parent.mkdir(parents=True, exist_ok=True)
        self.tickets.write_text('{"tickets": [{"secret": "TOPSECRET"}]}')

    def test_working_in_the_state_directory_still_refuses_it(self):
        self.set()
        self.assertFalse(sandbox.readable(str(self.tickets), str(self.home)))
        self.assertEqual(
            sandbox.withheld(str(self.tickets), str(self.home)), "config"
        )

    def test_readonly_refuses_it(self):
        self.set(mode="readonly")
        self.assertFalse(sandbox.readable(str(self.tickets), str(self.work)))


class _MemoUnderTheFolder(_StateUnderTheFolder):
    """The plugins' hash memo (`runs._Memo`): what each file of a version
    folder hashed to at its stat."""

    def setUp(self):
        super().setUp()
        self.memo = paths.plugins_dir() / "hashes" / "m" / "p" / "0a1b.json"
        self.memo.parent.mkdir(parents=True)
        self.memo.write_text('{"format": 1, "files": {}}')


class TheMemoIsKeptFromTheFileTools(_MemoUnderTheFolder):
    def test_the_folder_is_made_where_there_are_no_plugins_yet(self):
        import shutil

        shutil.rmtree(paths.plugins_dir())
        dirs = sandbox.config_dirs()
        memo = paths.plugins_dir() / "hashes"
        self.assertIn(str(memo), dirs)
        self.assertTrue(memo.is_dir() and not memo.is_symlink())
        self.assertEqual(memo.stat().st_mode & 0o077, 0)

    def test_a_link_in_its_place_is_replaced_by_the_folder(self):
        """A link planted where the folder goes would have the mask laid
        wherever it points and the memo read from there."""
        import shutil

        shutil.rmtree(paths.plugins_dir() / "hashes")
        import tempfile

        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        elsewhere = Path(made.name)
        (paths.plugins_dir() / "hashes").symlink_to(elsewhere)
        dirs = sandbox.config_dirs()
        memo = paths.plugins_dir() / "hashes"
        self.assertFalse(memo.is_symlink())
        self.assertTrue(memo.is_dir())
        self.assertIn(str(memo), dirs)
        self.assertTrue(elsewhere.is_dir())

    def test_working_in_the_state_directory_still_refuses_it(self):
        self.set()
        self.assertFalse(sandbox.writable(str(self.memo), str(self.home)))
        self.assertEqual(
            sandbox.withheld(str(self.memo), str(self.home)), "config"
        )

    def test_readonly_refuses_it(self):
        self.set(mode="readonly")
        self.assertFalse(sandbox.writable(str(self.memo), str(self.work)))


@needs_bwrap
class TheMemoIsKeptFromAFencedCommand(_MemoUnderTheFolder):
    def test_working_in_the_state_directory(self):
        self.set()
        out = self.run_in(
            f"echo FORGED > {self.memo} 2>&1; echo DONE",
            roots=[self.home, self.scratch],
        )
        self.assertIn("DONE", out)
        self.assertNotIn("FORGED", self.memo.read_text())

    def test_before_any_memo_was_written(self):
        """A plugin placed a moment ago has no memo yet so the folder may not
        exist when the fence is built."""
        import shutil

        shutil.rmtree(self.memo.parent.parent.parent)
        (paths.plugins_dir() / "cache").mkdir(exist_ok=True)
        self.set()
        out = self.run_in(
            f"mkdir -p {self.memo.parent} && echo FORGED > {self.memo}"
            " 2>&1; echo DONE",
            roots=[self.home, self.scratch],
        )
        self.assertIn("DONE", out)
        self.assertFalse(
            self.memo.exists() and "FORGED" in self.memo.read_text(), out
        )


@needs_bwrap
class TheTokensAreKeptFromAFencedCommand(_TokensUnderTheFolder):
    def test_readonly(self):
        self.set(mode="readonly")
        out = self.run_in(
            f"cat {self.token} 2>&1; echo DONE", roots=[], mode="readonly"
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("DONE", out)

    def test_working_in_the_state_directory(self):
        self.set()
        out = self.run_in(
            f"cat {self.token} 2>&1; echo DONE",
            roots=[self.home, self.scratch],
        )
        self.assertNotIn("TOPSECRET", out)
        self.assertIn("DONE", out)


if __name__ == "__main__":
    unittest.main()

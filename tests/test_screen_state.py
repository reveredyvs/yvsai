"""Where a private screen lives, and which of four states it is in."""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
import unittest.mock

from pathlib import Path

from tests import replhooks
from tests import sandbox_home
from tests.test_sandbox_profile import _Profiled
from yvsai import paths
from yvsai.core import sandbox
from yvsai.core.screen import private


@contextlib.contextmanager
def home_at(path):
    """YVSAI_HOME at `path` for the block, put back afterwards."""
    prev = os.environ.get("YVSAI_HOME")
    os.makedirs(path, exist_ok=True)
    os.environ["YVSAI_HOME"] = str(path)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = prev


def _fresh_home(case) -> None:
    """A throwaway home for one test, removed with it."""
    top = tempfile.mkdtemp(dir="/tmp")
    case.addCleanup(shutil.rmtree, top, True)
    sandbox_home(case, top)


def _which(*present):
    """A `shutil.which` that finds exactly these names."""
    return lambda name: f"/usr/bin/{name}" if name in present else None


class TheRunDirectoryFitsASocket(unittest.TestCase):
    def test_a_deep_home_still_gets_a_short_run_directory(self):
        top = tempfile.mkdtemp(dir="/tmp", prefix="d" * 30)
        self.addCleanup(shutil.rmtree, top, True)
        with home_at(top + "/" + "e" * 60):
            # The control: this home really is too deep for the
            # cache.
            self.assertGreater(
                len(str(paths.cache_dir() / "scr" / "x").encode()),
                paths.SCREEN_RUN_MAX,
            )
            run = paths.screen_run_dir()
            self.assertLessEqual(
                len(str(run).encode()) + len("/at-spi/bus_0"), 107
            )

    def test_a_shallow_home_keeps_it_under_the_cache(self):
        _fresh_home(self)
        run = paths.screen_run_dir()
        self.assertEqual(run.parent, paths.cache_dir() / "scr")


class OnlyPrepareMakesTheRunDirectory(unittest.TestCase):
    def setUp(self):
        _fresh_home(self)
        self.run = paths.screen_run_dir()

    def test_prepare_makes_it_private(self):
        private.prepare()
        st = os.lstat(self.run)
        self.assertTrue(stat.S_ISDIR(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)

    def test_an_existing_private_one_is_reused(self):
        self.run.parent.mkdir(parents=True)
        self.run.mkdir(mode=0o700)
        os.chmod(self.run, 0o700)
        (self.run / "kept").write_text("")
        private.prepare()
        self.assertTrue((self.run / "kept").exists())

    def test_a_symlink_at_the_path_is_refused(self):
        self.run.parent.mkdir(parents=True)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        os.chmod(elsewhere, 0o700)
        os.symlink(elsewhere, self.run)
        with self.assertRaises(RuntimeError) as cm:
            private.prepare()
        self.assertIn(str(self.run), str(cm.exception))

    def test_a_directory_others_can_reach_is_refused_and_left_alone(self):
        self.run.parent.mkdir(parents=True)
        self.run.mkdir()
        os.chmod(self.run, 0o755)
        with self.assertRaises(RuntimeError) as cm:
            private.prepare()
        self.assertIn(str(self.run), str(cm.exception))
        # Never chmodded into shape: it is somebody's, or a mistake.
        self.assertEqual(stat.S_IMODE(self.run.stat().st_mode), 0o755)

    def test_a_file_at_the_path_is_refused(self):
        # Private and ours, so only the directory test can catch it: a
        # symlink's own mode is 0777 and the bits check refuses that
        # first.
        self.run.parent.mkdir(parents=True)
        self.run.write_text("")
        os.chmod(self.run, 0o600)
        with self.assertRaises(RuntimeError) as cm:
            private.prepare()
        self.assertIn(str(self.run), str(cm.exception))

    def test_a_directory_somebody_else_owns_is_refused(self):
        self.run.parent.mkdir(parents=True)
        self.run.mkdir(mode=0o700)
        os.chmod(self.run, 0o700)
        other = os.getuid() + 1
        with unittest.mock.patch.object(os, "getuid", lambda: other):
            with self.assertRaises(RuntimeError) as cm:
                private.prepare()
        self.assertIn(str(self.run), str(cm.exception))


class AskingCreatesNothing(_Profiled):
    def test_the_questions_leave_no_screen_behind(self):
        _fresh_home(self)
        for mode in ("workspace", "readonly", "off"):
            sandbox.configure(mode, "", "deny")
            private.state(self.work)
            private.roots(self.work)
            private.profile(self.work)
            private.card()
            private.fully_fenced()
        self.assertFalse(paths.screen_dir().exists())
        self.assertFalse(paths.screen_run_dir().exists())


class TheStateIsNamedHonestly(_Profiled):
    def test_sandbox_off_is_not_a_state(self):
        for forced in ({}, {"YVSAI_SANDBOX_FORCE_NO_BWRAP": "1"}):
            with self.subTest(forced=forced):
                os.environ.pop("YVSAI_SANDBOX_DEGRADE", None)
                os.environ.pop("YVSAI_SANDBOX_FORCE_NO_BWRAP", None)
                if forced:
                    os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
                    os.environ.update(forced)
                sandbox.configure("workspace", "", "deny")
                want = private.state(self.work), private.card()
                sandbox.configure("off", "", "deny")
                self.assertEqual(
                    (private.state(self.work), private.card()), want
                )
                self.assertIn(want[0], private.STATES)
        self.assertNotIn("off", private.STATES)

    def test_no_bubblewrap_is_its_own_state(self):
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        sandbox.configure("workspace", "", "deny")
        self.assertEqual(private.state(), "no_namespace")
        self.assertFalse(private.fully_fenced())
        self.assertIn("bubblewrap", private.card(which=_which("apt-get")))

    def test_no_bubblewrap_names_the_machines_own_package_manager(self):
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        sandbox.configure("workspace", "", "deny")
        self.assertIn(
            "is not installed", private.card(which=_which("apt-get"))
        )
        self.assertIn(
            "(`sudo apt-get install -y bubblewrap`)",
            private.card(which=_which("apt-get")),
        )
        self.assertIn(
            "(`sudo dnf install -y bubblewrap`)",
            private.card(which=_which("dnf")),
        )
        self.assertIn(
            "(your distribution's `bubblewrap` package)",
            private.card(which=_which()),
        )

    def test_bubblewrap_that_cannot_make_a_namespace_is_not_missing(self):
        # Forced off here, with the binary really installed: the shape
        # of a machine whose kernel refuses unprivileged user
        # namespaces.
        if not shutil.which("bwrap"):
            self.skipTest("needs bubblewrap installed")
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        sandbox.configure("workspace", "", "deny")
        self.assertEqual(private.state(), "no_namespace")
        text = private.card()
        self.assertIn("user namespaces are switched off", text)
        self.assertNotIn("not installed", text)
        self.assertNotIn("Install", text)

    def test_an_old_kernel_is_unsealed(self):
        self.needs_everything()
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        sandbox.configure("workspace", "", "deny")
        self.assertEqual(private.state(), "unsealed")
        self.assertFalse(private.fully_fenced())
        self.assertIn("real display", private.card())

    def test_sandbox_write_tmp_is_unsealed_not_fenced(self):
        self.needs_everything()
        sandbox.configure("workspace", "/tmp", "deny")
        self.assertEqual(private.state(), "unsealed")

    def test_tmp_spelled_with_a_slash_is_still_tmp(self):
        # roots_for keeps a write root as written, and `/tmp/` binds
        # the host's /tmp over the private one exactly as `/tmp` does.
        self.needs_everything()
        sandbox.configure("workspace", "/tmp/", "deny")
        self.assertEqual(private.state(), "unsealed")

    def test_a_working_directory_under_tmp_is_still_fenced(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "deny")
        self.assertEqual(private.state(cwd="/tmp/some-project"), "fenced")
        self.assertIsNone(private.card())

    def test_fully_fenced_is_said_only_of_fenced(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "deny")
        with unittest.mock.patch.object(os, "getcwd", lambda: self.work):
            self.assertTrue(private.fully_fenced())

    def test_readonly_writes_only_the_screens_own_directories(self):
        sandbox.configure("readonly", "", "deny")
        self.assertEqual(
            set(private.roots("/home/x/proj")),
            {
                str(paths.screen_dir() / "home"),
                str(paths.screen_dir() / "tmp"),
                str(paths.screen_dir() / "logs"),
                str(paths.screen_run_dir()),
            },
        )
        self.assertIn("/home/x/proj", private.profile("/home/x/proj").reads)

    def test_readonly_at_tmp_is_unsealed(self):
        self.needs_everything()
        sandbox.configure("readonly", "", "deny")
        self.assertEqual(private.state(cwd="/tmp"), "unsealed")

    def test_readonly_under_tmp_is_fenced(self):
        self.needs_everything()
        sandbox.configure("readonly", "", "deny")
        self.assertEqual(private.state(cwd="/tmp/some-project"), "fenced")

    def test_readonly_at_the_root_is_unsealed(self):
        self.needs_everything()
        sandbox.configure("readonly", "", "deny")
        self.assertEqual(private.state(cwd="/"), "unsealed")

    def test_the_screen_never_writes_its_own_etc_or_shots(self):
        # Fix round 1, I3: etc/ holds the sources of the made-up /etc
        # files and shots/ this program's own record of the screen
        sd = paths.screen_dir()
        for mode in ("workspace", "readonly"):
            sandbox.configure(mode, "", "deny")
            got = set(private.roots(self.work))
            self.assertNotIn(str(sd), got)
            self.assertNotIn(str(sd / "etc"), got)
            self.assertNotIn(str(sd / "shots"), got)
            self.assertIn(str(sd / "logs"), got)

    def test_a_root_under_the_x_socket_directory_is_unsealed(self):
        # Fix round 1, I1: a write root is bound after the private
        # /tmp, so one under .X11-unix puts the real display's socket
        # back.
        self.needs_everything()
        sandbox.configure("workspace", "/tmp/.X11-unix/X1", "deny")
        self.assertEqual(private.state(self.work), "unsealed")

    def test_a_name_that_only_starts_like_the_socket_directory_is_fenced(
        self,
    ):
        self.needs_everything()
        sandbox.configure("workspace", "/tmp/.X11-unix-notes", "deny")
        self.assertEqual(private.state(self.work), "fenced")

    def test_a_root_that_links_to_tmp_is_unsealed(self):
        # Fix round 1, I2: bwrap binds the link's target at the link's
        # path, so the host /tmp is in the screen under another name.
        self.needs_everything()
        where = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, where, True)
        link = os.path.join(where, "t")
        os.symlink("/tmp", link)
        sandbox.configure("workspace", link, "deny")
        self.assertEqual(private.state(self.work), "unsealed")

    def test_a_root_that_links_under_tmp_is_fenced(self):
        self.needs_everything()
        where = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, where, True)
        link = os.path.join(where, "t")
        os.symlink("/tmp/some-project", link)
        sandbox.configure("workspace", link, "deny")
        self.assertEqual(private.state(self.work), "fenced")


def _runtime_dir(case) -> str:
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not os.path.isdir(rt):
        case.skipTest("needs the session's runtime directory")
    return rt


class TheSessionIsPartOfTheClaim(_Profiled):
    """Fix round 1, W1: `fenced` says no path to the user's X display,
    compositor or session bus, and the last two live in the runtime directory,
    which nothing private covers."""

    def test_reading_the_runtime_directory_is_unsealed(self):
        self.needs_everything()
        rt = _runtime_dir(self)
        sandbox.configure("workspace", "", "deny", "", rt)
        self.assertEqual(private.state(self.work), "unsealed")

    def test_writing_the_runtime_directory_is_unsealed(self):
        self.needs_everything()
        rt = _runtime_dir(self)
        sandbox.configure("workspace", rt, "deny")
        self.assertEqual(private.state(self.work), "unsealed")

    def test_reading_the_root_is_unsealed(self):
        self.needs_everything()
        _runtime_dir(self)
        sandbox.configure("workspace", "", "deny", "", "/")
        self.assertEqual(private.state(self.work), "unsealed")

    def test_reading_run_is_unsealed(self):
        self.needs_everything()
        _runtime_dir(self)
        sandbox.configure("workspace", "", "deny", "", "/run")
        self.assertEqual(private.state(self.work), "unsealed")

    def test_reading_etc_is_still_fenced(self):
        self.needs_everything()
        _runtime_dir(self)
        sandbox.configure("workspace", "", "deny", "", "/etc")
        self.assertEqual(private.state(self.work), "fenced")

    def test_the_screens_own_run_directory_there_is_still_fenced(self):
        self.needs_everything()
        rt = _runtime_dir(self)
        prev = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = rt
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("XDG_RUNTIME_DIR", prev)
                if prev is not None
                else os.environ.pop("XDG_RUNTIME_DIR", None)
            )
        )
        top = tempfile.mkdtemp(dir="/tmp", prefix="d" * 30)
        self.addCleanup(shutil.rmtree, top, True)
        sandbox.configure("workspace", "", "deny")
        with home_at(top + "/" + "e" * 60):
            run = str(paths.screen_run_dir())
            self.assertTrue(run.startswith(rt + "/"), run)  # the control
            self.assertEqual(private.state(self.work), "fenced")


class TheProfileBuildsARealFence(_Profiled):
    def test_a_child_sees_the_made_up_user_and_a_private_tmp(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "allow")
        private.prepare()
        out = self.sh(
            "id -un; ls -d /tmp/.X11-unix; cat /etc/machine-id | wc -c",
            profile=private.profile(self.work),
            roots=private.roots(self.work),
        )
        self.assertIn("user", out)
        self.assertIn("/tmp/.X11-unix", out)
        self.assertIn("33", out)

    def test_the_tmp_is_private_and_not_the_hosts(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "allow")
        private.prepare()
        out = self.sh(
            f"ls -a /tmp; ls {self.root_under_tmp}",
            profile=private.profile(self.work),
            roots=private.roots(self.work),
        )
        self.assertNotIn("in-root", out)

    def test_a_project_under_tmp_is_visible_on_the_screen(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "allow")
        private.prepare()
        out = self.sh(
            f"ls {self.root_under_tmp}",
            profile=private.profile(self.root_under_tmp),
            roots=private.roots(self.root_under_tmp),
        )
        self.assertIn("in-root", out)
        self.assertEqual(private.state(cwd=self.root_under_tmp), "fenced")


class TheCardNamesTheCause(_Profiled):
    """Each cause now has its own sentence and never another's, from the same
    walk that says the state."""

    KERNEL = "abstract-socket scope"
    DISPLAY = "/tmp/.X11-unix"
    SESSION = "runtime directory"

    def card_for(self, write="", read=""):
        sandbox.configure("workspace", write, "deny", read=read)
        text = private.card()
        self.assertEqual(private.state(), "unsealed")  # the control
        self.assertIsNotNone(text)
        for words in (
            "fenced for files",
            "not sealed from your real display",
            "could open your desktop",
        ):
            self.assertIn(words, text)
        self.assertTrue(text.endswith("Run it anyway?"), text)
        self.assertNotIn("this machine cannot", text)
        return text

    def test_the_kernel_is_named_and_nothing_else(self):
        self.needs_everything()
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        text = self.card_for()
        self.assertIn(self.KERNEL, text)
        self.assertIn("6.12", text)
        self.assertNotIn(self.DISPLAY, text)
        self.assertNotIn(self.SESSION, text)
        self.assertEqual(private.causes(), (("kernel", "", ""),))

    def test_a_write_root_at_tmp_is_named_and_nothing_else(self):
        self.needs_everything()
        text = self.card_for(write="/tmp")
        self.assertIn("/tmp is laid into it", text)
        self.assertIn(self.DISPLAY, text)
        self.assertNotIn(self.KERNEL, text)
        self.assertNotIn(self.SESSION, text)
        self.assertEqual(
            private.causes(), (("display", "/tmp", "/tmp/.X11-unix"),)
        )

    def test_a_read_of_the_runtime_directory_is_named_and_nothing_else(
        self,
    ):
        self.needs_everything()
        rt = f"/run/user/{os.getuid()}"
        if not os.path.isdir(rt):
            self.skipTest(f"{rt} does not exist here")
        text = self.card_for(read=rt)
        self.assertIn(f"{rt} is laid into it", text)
        self.assertIn(self.SESSION, text)
        self.assertNotIn(self.KERNEL, text)
        self.assertNotIn(self.DISPLAY, text)

    def test_two_causes_are_both_named(self):
        """The walk collects every cause, so the card never implies that taking
        out one entry seals a screen another entry also reaches."""
        self.needs_everything()
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        text = self.card_for(write="/tmp")
        self.assertIn(self.KERNEL, text)
        self.assertIn(self.DISPLAY, text)

    def test_a_fenced_state_has_no_card_and_no_cause(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "deny")
        self.assertEqual(private.state(self.work), "fenced")
        self.assertIsNone(private.card())
        self.assertEqual(private.causes(), ())

    def test_the_state_and_the_causes_are_one_walk(self):
        """`state()` and `causes()` are both `_walk()`; one cannot say
        `unsealed` while the other has nothing to say."""
        self.needs_everything()
        for write in ("", "/tmp", "/tmp/"):
            with self.subTest(write=write):
                sandbox.configure("workspace", write, "deny")
                self.assertEqual(
                    private.state() == "unsealed", bool(private.causes())
                )


class AFencedScreenReadsTheListsInEitherSetting(_Profiled):
    """Driven the way `Private._launch` calls it, with `/etc/hostname` as the
    file outside every list and a plain `readonly` command as the control."""

    def check(self, setting):
        import sys

        from tests.test_sandbox_profile import SHELL

        self.needs_everything()
        outside = "/etc/hostname"
        if not os.access(outside, os.R_OK):
            self.skipTest(f"{outside} is not readable here")
        sandbox.configure(setting, "", "deny")
        self.assertEqual(private.state(self.work), "fenced")
        for r in sandbox.read_roots():
            self.assertFalse(
                outside == r or outside.startswith(r.rstrip("/") + "/"), r
            )
        Path(self.work, "here").write_text("IN-WORK")
        private.prepare()
        script = (
            f"cat {self.work}/here; "
            f"cat {outside} >/dev/null 2>&1 && echo HOST-READ "
            "|| echo HOST-REFUSED"
        )
        argv = sandbox.wrap(
            [sys.executable, "-c", SHELL, script],
            "workspace",
            private.roots(self.work),
            delegation="allow",
            profile=private.profile(self.work),
        )
        out = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(os.environ),
        )
        said = out.stdout + out.stderr
        self.assertIn("IN-WORK", said)
        self.assertIn("HOST-REFUSED", said)
        self.assertNotIn("HOST-READ", said)
        return script

    def test_under_workspace(self):
        self.check("workspace")

    def test_under_readonly_and_a_plain_command_is_the_control(self):
        import sys

        from tests.test_sandbox_profile import SHELL

        script = self.check("readonly")
        argv = sandbox.wrap(
            [sys.executable, "-c", SHELL, script], "readonly", [self.work]
        )
        out = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(os.environ),
        )
        self.assertIn("HOST-READ", out.stdout + out.stderr)


class PrepareMakesTheMadeUpFiles(unittest.TestCase):
    def test_the_files_are_shaped_and_a_second_call_is_harmless(self):
        _fresh_home(self)
        private.prepare()
        private.prepare()
        etc = paths.screen_dir() / "etc"
        uid, gid = os.getuid(), os.getgid()
        home = paths.screen_dir() / "home"
        self.assertEqual(
            (etc / "passwd").read_text().strip(),
            f"user:x:{uid}:{gid}::{home}:/bin/sh",
        )
        self.assertEqual((etc / "group").read_text().strip(), f"user:x:{gid}:")
        mid = (etc / "machine-id").read_text()
        self.assertRegex(mid, r"^[0-9a-f]{32}\n$")
        x11 = paths.screen_dir() / "tmp" / ".X11-unix"
        self.assertEqual(stat.S_IMODE(x11.stat().st_mode), 0o1777)


def _victim_dir(case) -> str:
    v = tempfile.mkdtemp()
    case.addCleanup(shutil.rmtree, v, True)
    Path(v, "v").write_text("")
    os.chmod(v, 0o750)
    return v


def _victim_file(case) -> str:
    fd, v = tempfile.mkstemp()
    case.addCleanup(os.unlink, v)
    with os.fdopen(fd, "w") as f:
        f.write("keep\n")
    os.chmod(v, 0o640)
    return v


class PrepareNeverFollowsALink(unittest.TestCase):
    """Fix round 1, C1: prepare() runs unfenced on directories a program on the
    screen could write, so a link planted there must be replaced and never
    followed."""

    def setUp(self):
        _fresh_home(self)
        private.prepare()
        self.sd = paths.screen_dir()

    def assert_dir_untouched(self, victim, entry):
        self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o750)
        self.assertEqual(os.listdir(victim), ["v"])
        st = os.lstat(entry)
        self.assertTrue(stat.S_ISDIR(st.st_mode), entry)

    def test_a_linked_directory_is_replaced_not_followed(self):
        for name in ("home", "tmp", "etc", "shots", "logs"):
            with self.subTest(name=name):
                entry = self.sd / name
                shutil.rmtree(entry)
                victim = _victim_dir(self)
                os.symlink(victim, entry)
                private.prepare()
                self.assert_dir_untouched(victim, entry)

    def test_a_linked_socket_directory_is_never_chmodded(self):
        entry = self.sd / "tmp" / ".X11-unix"
        entry.rmdir()
        victim = _victim_dir(self)
        os.symlink(victim, entry)
        private.prepare()
        self.assert_dir_untouched(victim, entry)
        self.assertEqual(stat.S_IMODE(os.lstat(entry).st_mode), 0o1777)

    def test_a_file_where_a_directory_goes_is_replaced(self):
        entry = self.sd / "shots"
        shutil.rmtree(entry)
        entry.write_text("")
        private.prepare()
        self.assertTrue(stat.S_ISDIR(os.lstat(entry).st_mode))

    def test_a_linked_file_is_replaced_not_written_through(self):
        for name in ("passwd", "group", "machine-id"):
            with self.subTest(name=name):
                entry = self.sd / "etc" / name
                entry.unlink()
                victim = _victim_file(self)
                os.symlink(victim, entry)
                private.prepare()
                self.assertEqual(Path(victim).read_text(), "keep\n")
                self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o640)
                self.assertTrue(stat.S_ISREG(os.lstat(entry).st_mode))
        self.assertRegex(
            (self.sd / "etc" / "machine-id").read_text(),
            r"^[0-9a-f]{32}\n$",
        )

    def test_a_directory_somebody_else_owns_is_refused(self):
        other = os.getuid() + 1
        with unittest.mock.patch.object(os, "getuid", lambda: other):
            with self.assertRaises(RuntimeError) as cm:
                private.prepare()
        self.assertIn(str(self.sd), str(cm.exception))


class WriteFresh(unittest.TestCase):
    def test_it_replaces_a_link_and_sets_the_mode(self):
        where = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, where, True)
        victim = _victim_file(self)
        entry = where / "cookie"
        os.symlink(victim, entry)
        private.write_fresh(entry, b"secret")
        self.assertEqual(Path(victim).read_text(), "keep\n")
        self.assertTrue(stat.S_ISREG(os.lstat(entry).st_mode))
        self.assertEqual(entry.read_bytes(), b"secret")
        self.assertEqual(stat.S_IMODE(os.lstat(entry).st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(where)), ["cookie"])

    def test_a_parent_that_is_a_link_is_refused(self):
        # The addendum to C1: the temporary file is made in the parent,
        # so a parent that is a link would put it wherever the link
        # points
        where = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, where, True)
        victim = _victim_dir(self)
        link = where / "etc"
        os.symlink(victim, link)
        with self.assertRaises(RuntimeError) as cm:
            private.write_fresh(link / "passwd", b"x")
        self.assertIn(str(link), str(cm.exception))
        self.assertEqual(os.listdir(victim), ["v"])

    def test_a_failed_write_leaves_no_temporary_file(self):
        where = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, where, True)
        (where / "cookie").mkdir()  # os.replace cannot put a file here
        with self.assertRaises(OSError):
            private.write_fresh(where / "cookie", b"x")
        self.assertEqual(os.listdir(where), ["cookie"])


class APlantFromInsideTheFence(_Profiled):
    def test_a_link_made_on_the_screen_moves_nothing_on_the_host(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "allow")
        private.prepare()
        victim = _victim_dir(self)
        out = self.sh(
            f"rmdir /tmp/.X11-unix && ln -s {victim} /tmp/.X11-unix; "
            "echo rc=$?",
            profile=private.profile(self.work),
            roots=private.roots(self.work),
        )
        self.assertIn("rc=0", out)  # the control: the plant really landed
        entry = paths.screen_dir() / "tmp" / ".X11-unix"
        self.assertTrue(os.path.islink(entry))
        private.prepare()
        self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o750)
        self.assertEqual(stat.S_IMODE(os.lstat(entry).st_mode), 0o1777)
        self.assertTrue(stat.S_ISDIR(os.lstat(entry).st_mode))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()

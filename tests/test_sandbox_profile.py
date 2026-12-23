"""A profile is laid into the fence, and the default path does not move."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_sandbox_sockets import _Fenced  # noqa: E402
from yvsai import paths  # noqa: E402
from yvsai.core import sandbox  # noqa: E402

SHELL = """
import subprocess, sys
p = subprocess.run(sys.argv[1], shell=True, capture_output=True, text=True)
print(p.stdout + p.stderr)
"""

FAKE_PASSWD = "user:x:1000:1000::/home/user:/bin/sh"


class _Profiled(_Fenced):
    def setUp(self):
        super().setUp()
        self.priv_tmp = tempfile.mkdtemp()
        Path(self.priv_tmp, "marker").write_text("")
        self.root_under_tmp = tempfile.mkdtemp(dir="/tmp")
        Path(self.root_under_tmp, "in-root").write_text("")
        fd, self.fake_passwd = tempfile.mkstemp()
        with os.fdopen(fd, "w") as f:
            f.write(FAKE_PASSWD + "\n")

    def sh(self, command, **kw):
        return self.run_in(SHELL, command, **kw)

    def needs_everything(self):
        for k in (
            "YVSAI_SANDBOX_DEGRADE",
            "YVSAI_SANDBOX_FORCE_NO_BWRAP",
            "YVSAI_SANDBOX_FORCE_NO_SECCOMP",
            "YVSAI_SANDBOX_FORCE_ABI",
        ):
            os.environ.pop(k, None)
        if sandbox.abi() < 6 or not sandbox.bwrap_available():
            self.skipTest("needs bubblewrap and Landlock ABI 6")


class TheDefaultPathIsUntouched(_Profiled):
    def test_no_profile_gives_todays_spec_and_prefix(self):
        self.needs_everything()
        argv = sandbox.wrap(
            ["/bin/true"], "workspace", [self.work], delegation="allow"
        )
        spec = json.loads(argv[argv.index("--stage") + 1])
        self.assertEqual(
            set(spec),
            {"mode", "roots", "delegation", "contained", "reads", "argv"},
        )
        cut = argv.index(paths.self_argv()[0])
        self.assertEqual(
            argv[:cut], sandbox._bwrap_prefix([self.work], "workspace")
        )

    def test_a_fenced_command_cannot_map_ids_in_a_new_namespace(self):
        self.needs_everything()
        out = self.sh("unshare -U -r true 2>&1; echo rc=$?")
        self.assertIn("uid_map", out)
        self.assertIn("rc=1", out)


class DyingWithTheParentIsAsked(_Profiled):
    """`die_with_parent` is the private screen's and nobody else's."""

    def test_the_flag_is_laid_only_when_a_profile_asks_for_it(self):
        self.needs_everything()
        bare = sandbox._bwrap_prefix([self.work], "workspace")
        quiet = sandbox._bwrap_prefix(
            [self.work], "workspace", sandbox.Profile()
        )
        asked = sandbox._bwrap_prefix(
            [self.work], "workspace", sandbox.Profile(die_with_parent=True)
        )
        self.assertNotIn("--die-with-parent", bare)
        self.assertNotIn("--die-with-parent", quiet)
        self.assertIn("--die-with-parent", asked)
        # Nothing else moves: the asked prefix is the quiet one plus
        # the flag, ahead of the `--`.
        self.assertEqual([a for a in asked if a != "--die-with-parent"], quiet)
        self.assertLess(asked.index("--die-with-parent"), asked.index("--"))

    def test_the_spec_does_not_carry_it(self):
        self.needs_everything()
        argv = sandbox.wrap(
            ["/bin/true"],
            "workspace",
            [self.work],
            delegation="allow",
            profile=sandbox.Profile(die_with_parent=True),
        )
        spec = json.loads(argv[argv.index("--stage") + 1])
        self.assertNotIn("die_with_parent", spec)


class AProfileIsLaidIn(_Profiled):
    def test_a_bind_lands_before_the_roots(self):
        # A private /tmp, and a root that lives under /tmp is still
        # there: bound after the private one, so it is not buried under
        # it.
        self.needs_everything()
        p = sandbox.Profile(binds=((self.priv_tmp, "/tmp"),))
        self.assertIn("marker", self.sh("ls /tmp", profile=p))
        self.assertIn(
            "in-root",
            self.sh(
                f"ls {self.root_under_tmp}",
                profile=p,
                roots=[self.root_under_tmp],
            ),
        )

    def test_a_mask_hides_what_is_under_it(self):
        self.needs_everything()
        p = sandbox.Profile(masks=("/sys/kernel/security",))
        self.assertEqual(
            self.sh("ls /sys/kernel/security | wc -l", profile=p).strip(),
            "0",
        )

    def test_a_read_only_bind_puts_a_made_up_file_in_place(self):
        self.needs_everything()
        p = sandbox.Profile(ro_binds=((self.fake_passwd, "/etc/passwd"),))
        self.assertEqual(
            self.sh("cat /etc/passwd", profile=p).strip(), FAKE_PASSWD
        )

    def test_reads_are_bound_and_granted(self):
        self.needs_everything()
        p = sandbox.Profile(reads=("/etc/fonts",))
        self.assertIn(
            "fontconfig",
            self.sh("head -c 400 /etc/fonts/fonts.conf", profile=p),
        )
        # The control: the same read with no profile is outside the
        # set.
        self.assertNotIn(
            "fontconfig", self.sh("head -c 400 /etc/fonts/fonts.conf 2>&1")
        )

    def test_proc_write_lets_a_nested_namespace_map_its_ids(self):
        self.needs_everything()
        try:
            with open(
                "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
            ) as f:
                if f.read().strip() == "1":
                    self.skipTest(
                        "AppArmor restricts unprivileged user namespaces"
                    )
        except OSError:
            pass
        p = sandbox.Profile(proc_write=True)
        self.assertIn(
            "rc=0", self.sh("unshare -U -r true 2>&1; echo rc=$?", profile=p)
        )

    def test_the_hosts_proc_is_never_bound(self):
        self.needs_everything()
        argv = sandbox.wrap(
            ["/bin/true"],
            "workspace",
            [self.work],
            "allow",
            sandbox.Profile(proc_write=True),
        )
        self.assertNotIn(
            ["--bind", "/proc", "/proc"],
            [argv[i : i + 3] for i in range(len(argv))],
        )
        # The procfs the grant lands on lists the fenced tree, not the
        # host's process table.
        self.assertLess(
            int(
                self.sh(
                    "ls /proc | grep -c '^[0-9]'",
                    profile=sandbox.Profile(proc_write=True),
                )
            ),
            20,
        )

    def test_it_runs_without_the_seal(self):
        self.needs_everything()
        self.assertIn(
            "rc=0",
            self.sh("true; echo rc=$?", profile=sandbox.Profile(), abi=5),
        )

    def test_without_bubblewrap_it_is_refused(self):
        # As run_in's layer="landlock" forces it.
        os.environ.update(
            YVSAI_SANDBOX_DEGRADE="1", YVSAI_SANDBOX_FORCE_NO_BWRAP="1"
        )
        sandbox.configure("workspace", "", "allow")
        with self.assertRaises(sandbox.NeedsNamespace):
            sandbox.wrap(
                ["/bin/true"],
                "workspace",
                [self.work],
                "allow",
                sandbox.Profile(),
            )

    def test_the_in_process_door_did_not_move(self):
        self.needs_everything()
        sandbox.configure("workspace", "", "allow")
        sandbox.wrap(
            ["/bin/true"],
            "workspace",
            [self.work],
            "allow",
            sandbox.Profile(reads=("/etc/fonts",)),
        )
        self.assertFalse(sandbox.readable("/etc/fonts/fonts.conf"))


class TheProcGrantIsTheFencesOwn(_Profiled):
    """`proc_write` reaches only a procfs the fence's pid namespace made."""

    def test_a_stage_outside_a_namespace_ignores_the_flag(self):
        self.needs_everything()
        os.environ.update(
            YVSAI_SANDBOX_DEGRADE="1", YVSAI_SANDBOX_FORCE_NO_BWRAP="1"
        )
        sandbox.configure("workspace", "", "allow")
        argv = sandbox.wrap(
            [sys.executable, "-c", SHELL, "unshare -U -r true; echo rc=$?"],
            "workspace",
            [self.work],
            "allow",
        )
        i = argv.index("--stage") + 1
        spec = json.loads(argv[i])
        self.assertFalse(spec["contained"])
        spec["proc_write"] = True
        argv[i] = json.dumps(spec)
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(os.environ),
        )
        self.assertIn("rc=1", p.stdout + p.stderr)

    def test_readonly_with_no_profile_still_sees_the_hosts_table(self):
        # The control: nothing asked, nothing moved.
        self.needs_everything()
        out = self.sh("ls /proc | grep -c '^[0-9]'", mode="readonly")
        self.assertGreaterEqual(int(out.split()[0]), 20, out)


class AProfileNeedsTheWorkspace(_Profiled):
    """A profile is honoured under `workspace` and refused everywhere else."""

    def test_off_refuses_a_profile_rather_than_run_bare(self):
        self.needs_everything()
        sandbox.configure("off")
        with self.assertRaises(sandbox.NeedsNamespace):
            sandbox.wrap(
                ["/bin/true"], "off", [self.work], "allow", sandbox.Profile()
            )

    def test_readonly_refuses_a_profile(self):
        self.needs_everything()
        sandbox.configure("readonly", "", "allow")
        for p in (
            sandbox.Profile(),
            sandbox.Profile(proc_write=True),
            sandbox.Profile(binds=((self.priv_tmp, "/tmp"),)),
        ):
            with self.subTest(profile=p):
                with self.assertRaises(sandbox.NeedsNamespace):
                    sandbox.wrap(
                        ["/bin/true"], "readonly", [self.work], "allow", p
                    )
                # A direct call has no second meaning either.
                with self.assertRaises(sandbox.NeedsNamespace):
                    sandbox._bwrap_prefix([self.work], "readonly", p)


class TheReadSetCannotUndoABind(_Profiled):
    """The user's read set is laid under a bind, never over it."""

    def test_a_read_set_entry_does_not_show_through_a_bind(self):
        self.needs_everything()
        host = tempfile.mkdtemp(dir="/tmp")
        Path(host, "host-file").write_text("")
        sub = Path(host, "sub")
        sub.mkdir()
        Path(sub, "host-sub").write_text("")
        configure = sandbox.configure

        def with_reads(mode, write="", delegate="deny", secrets="", read=""):
            configure(mode, write, delegate, secrets, f"{host} {sub}")

        p = sandbox.Profile(binds=((self.priv_tmp, host),))
        with unittest.mock.patch.object(sandbox, "configure", with_reads):
            # The control: with no bind the host's content is
            # readable.
            seen = self.sh(f"ls {host}; ls {sub}")
            self.assertIn("host-file", seen)
            self.assertIn("host-sub", seen)
            out = self.sh(f"ls {host}; ls {sub} 2>&1", profile=p)
        self.assertIn("marker", out)
        self.assertNotIn("host-file", out)
        self.assertNotIn("host-sub", out)


class ABindIsGrantedWhereItLands(_Profiled):
    def test_a_destination_is_granted_in_the_spec_and_nowhere_else(self):
        self.needs_everything()
        dest = f"/tmp/yvsai-t1-dest-{os.getpid()}-{id(self):x}"
        file_dest = dest + "-file"
        p = sandbox.Profile(
            binds=((self.priv_tmp, dest),),
            ro_binds=((self.fake_passwd, file_dest),),
        )
        argv = sandbox.wrap(
            ["/bin/true"], "workspace", [self.work], "allow", p
        )
        spec = json.loads(argv[argv.index("--stage") + 1])
        self.assertIn(dest, spec["roots"])
        self.assertIn(file_dest, spec["reads"])
        triples = [argv[i : i + 3] for i in range(len(argv))]
        self.assertNotIn(["--bind", dest, dest], triples)
        self.assertNotIn(["--ro-bind", file_dest, file_dest], triples)
        self.assertFalse(os.path.exists(dest))
        self.assertFalse(os.path.exists(file_dest))

    def test_a_destination_that_reaches_too_far_is_refused(self):
        self.needs_everything()
        for dest in ("/", "/proc", "/proc/self", "//proc", "/dev/shm", "/sys"):
            for p in (
                sandbox.Profile(binds=((self.priv_tmp, dest),)),
                sandbox.Profile(ro_binds=((self.fake_passwd, dest),)),
            ):
                with self.subTest(dest=dest, profile=p):
                    with self.assertRaisesRegex(ValueError, dest):
                        sandbox.wrap(
                            ["/bin/true"], "workspace", [self.work], "allow", p
                        )

    def test_a_source_in_the_hosts_proc_is_refused(self):
        # It would put the host's procfs somewhere else in the fence.
        self.needs_everything()
        link = os.path.join(self.work, "to-proc")
        os.symlink("/proc/self", link)
        for src in ("/proc", "/proc/self/root", "//proc/1", link):
            for p in (
                sandbox.Profile(binds=((src, "/tmp/x"),)),
                sandbox.Profile(ro_binds=((src, "/etc/x"),)),
            ):
                with self.subTest(src=src, profile=p):
                    with self.assertRaisesRegex(ValueError, "bind from"):
                        sandbox.wrap(
                            ["/bin/true"], "workspace", [self.work], "allow", p
                        )

    def test_a_dev_or_sys_source_is_still_allowed(self):
        # The control: /dev/null over a file is how a file is masked.
        self.needs_everything()
        p = sandbox.Profile(
            ro_binds=(("/dev/null", "/etc/x"), ("/sys/kernel", "/etc/y"))
        )
        sandbox.wrap(["/bin/true"], "workspace", [self.work], "allow", p)

    def test_a_namespace_is_asked_for_before_anything_is_granted(self):
        os.environ.update(
            YVSAI_SANDBOX_DEGRADE="1", YVSAI_SANDBOX_FORCE_NO_BWRAP="1"
        )
        sandbox.configure("workspace", "", "allow")
        root = os.path.join(self.work, "not-made")
        p = sandbox.Profile(binds=((self.priv_tmp, "/proc"),))
        # NeedsNamespace, not the dest's ValueError: the order is
        # pinned.
        with self.assertRaises(sandbox.NeedsNamespace):
            sandbox.wrap(["/bin/true"], "workspace", [root], "allow", p)
        self.assertFalse(os.path.exists(root))


if __name__ == "__main__":
    unittest.main()

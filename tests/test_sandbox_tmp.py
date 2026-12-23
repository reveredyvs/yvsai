"""`/tmp`, inside a fenced shell command, is the session's own scratch."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from yvsai import paths
from yvsai.core import sandbox

needs_bwrap = unittest.skipUnless(
    sandbox.bwrap_available(), "no working bubblewrap"
)


class _Fenced(unittest.TestCase):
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
        sandbox.configure("workspace", "", "deny", secrets="", read="")
        # Not under /tmp: a working folder there is its own case below.
        self.work = Path(tempfile.mkdtemp(prefix="tmpmap-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.scratch = Path(sandbox.scratch())
        # The scratch is the process's, so a name one test leaves there
        # is one the next finds: each test writes a name of its own.
        self.name = f"made-{uuid.uuid4().hex[:8]}"
        self.addCleanup(lambda: (self.scratch / self.name).unlink(True))
        # Something only the HOST's /tmp holds.
        fd, marker = tempfile.mkstemp(prefix="host-marker-", dir="/tmp")
        os.close(fd)
        self.marker = Path(marker)
        self.addCleanup(self.marker.unlink, missing_ok=True)

    def run_in(self, script, roots=None, profile=None):
        roots = [str(r) for r in (roots or [self.work, self.scratch])]
        argv = sandbox.wrap(
            ["/bin/sh", "-c", script],
            mode="workspace",
            roots=roots,
            profile=profile,
        )
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, **sandbox.env_for(roots[0])},
        )
        return p.stdout + p.stderr


@needs_bwrap
class TmpIsTheSessionScratch(_Fenced):
    def test_a_file_written_to_tmp_lands_in_the_scratch(self):
        n = self.name
        out = self.run_in(f"echo hi > /tmp/{n} && cat /tmp/{n}")
        self.assertIn("hi", out)
        self.assertEqual((self.scratch / n).read_text(), "hi\n")
        self.assertFalse(Path("/tmp", n).exists())

    def test_the_hosts_tmp_is_not_what_is_seen(self):
        out = self.run_in("ls -A /tmp; echo DONE")
        self.assertNotIn(self.marker.name, out)
        self.assertIn("DONE", out)

    def test_tmpdir_and_tmp_are_one_folder(self):
        n = self.name
        out = self.run_in(f'echo via > "$TMPDIR/{n}" && cat /tmp/{n}')
        self.assertIn("via", out)

    def test_a_working_folder_under_tmp_is_still_reached(self):
        """Bound back on top of the mapping, at its own path."""
        work = Path(tempfile.mkdtemp(prefix="tmpmap-cwd-", dir="/tmp"))
        (work / "notes").write_text("ORDINARY")
        out = self.run_in(
            f"cat {work}/notes; echo new > {work}/made; "
            f"echo x > /tmp/{self.name}",
            roots=[work, self.scratch],
        )
        self.assertIn("ORDINARY", out)
        self.assertEqual((work / "made").read_text(), "new\n")
        self.assertTrue((self.scratch / self.name).exists())

    def test_the_control_roots_without_the_scratch_get_no_tmp(self):
        out = self.run_in(
            f"echo no > /tmp/{self.name} 2>&1; echo rc=$?",
            roots=[self.work],
        )
        self.assertNotIn("rc=0", out)
        self.assertFalse((self.scratch / self.name).exists())

    def test_somebody_who_chose_the_real_tmp_gets_the_real_one(self):
        out = self.run_in(
            "ls -A /tmp", roots=[self.work, self.scratch, "/tmp"]
        )
        self.assertIn(self.marker.name, out)

    def test_a_profile_with_a_tmp_of_its_own_keeps_it(self):
        """A private screen's display socket lives in ITS /tmp."""
        own = self.work / "private-tmp"
        own.mkdir()
        prof = sandbox.Profile(binds=((str(own), "/tmp"),))
        out = self.run_in(
            f"echo mine > /tmp/{self.name} && cat /tmp/{self.name}",
            profile=prof,
        )
        self.assertIn("mine", out)
        self.assertEqual((own / self.name).read_text(), "mine\n")
        self.assertFalse((self.scratch / self.name).exists())


class WhereItCannotBeMadeItIsNotClaimed(_Fenced):
    def roots(self):
        return [str(self.work), str(self.scratch)]

    def test_with_a_namespace_it_is_mapped(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            self.assertEqual(
                sandbox.tmp_mapped(self.roots(), "workspace"),
                str(self.scratch),
            )

    def test_without_one_it_is_not(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: False):
            self.assertEqual(sandbox.tmp_mapped(self.roots(), "workspace"), "")

    def test_readonly_and_off_map_nothing(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            for mode in ("readonly", "off"):
                with self.subTest(mode=mode):
                    self.assertEqual(
                        sandbox.tmp_mapped(self.roots(), mode), ""
                    )

    def test_a_chosen_read_of_tmp_is_the_real_one_too(self):
        sandbox.configure("workspace", "", "deny", secrets="", read="/tmp")
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            self.assertEqual(sandbox.tmp_mapped(self.roots(), "workspace"), "")


class AFileToolRefusedAtTmpIsToldWhereTheFileIs(_Fenced):
    """A shell command wrote `/tmp/out.json`; `read_file` of that path is
    refused, since in-process there is no namespace and `/tmp` is the host's.
    """

    def refusal(self, tool="read_file"):
        from yvsai.tools import permissions

        return permissions.sandbox_refusal(
            tool, {"path": "/tmp/sub/out.json"}, str(self.work)
        )

    def test_it_names_the_file_in_the_scratch(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            for tool in ("read_file", "write_file"):
                with self.subTest(tool=tool):
                    said = self.refusal(tool)
                    self.assertTrue(said.startswith("BLOCKED:"), said)
                    self.assertIn(str(self.scratch / "sub/out.json"), said)

    def test_without_the_mapping_it_claims_nothing(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: False):
            said = self.refusal()
        self.assertTrue(said.startswith("BLOCKED:"), said)
        self.assertNotIn(str(self.scratch / "sub/out.json"), said)

    def test_a_path_that_only_starts_with_tmp_is_not_one(self):
        from yvsai.tools import permissions

        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            said = permissions.sandbox_refusal(
                "read_file", {"path": "/tmpfoo/x"}, str(self.work)
            )
        self.assertNotIn(str(self.scratch), said)


class TheHintForAFencedWriteSaysWhatTmpIs(_Fenced):
    ERROR = (
        "error: exit 1\ntouch: cannot touch '/x/probe': Read-only file system"
    )

    def hint(self):
        from yvsai.core import shellkb

        return shellkb.diagnose("touch /x/probe", self.ERROR, 1) or ""

    def test_where_tmp_is_the_scratch_it_says_so(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            h = self.hint()
        self.assertIn("TMPDIR", h)
        self.assertNotIn("/tmp is not", h)
        self.assertIn("/tmp", h)

    def test_where_it_is_not_the_old_sentence_stands(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: False):
            h = self.hint()
        self.assertIn("/tmp is not", h)


class APrivateScreenKeepsItsOwnTmp(_Fenced):
    def test_the_screens_launch_is_never_mapped(self):
        """Its display's path socket lives in the /tmp its profile brings; the
        scratch laid there instead would be a screen with no display, or one
        the seal walk never judged."""
        from yvsai.core.screen import private

        cwd = str(self.work)
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            roots = [*private.roots(cwd), str(self.scratch)]
            self.assertEqual(
                sandbox.tmp_mapped(roots, "workspace", private.profile(cwd)),
                "",
            )
            # The control: the same roots with no profile are
            # mapped.
            self.assertEqual(
                sandbox.tmp_mapped(roots, "workspace"), str(self.scratch)
            )


class TheModelIsToldWhereItIs(_Fenced):
    def line(self):
        from yvsai.core.session import _sandbox_line

        return _sandbox_line()

    def test_the_scratch_is_named_by_its_path(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            said = self.line()
        self.assertIn(str(paths.session_scratch_dir()), said)

    def test_tmp_is_said_to_be_it_where_the_namespace_makes_it_so(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            said = self.line()
        self.assertIn("/tmp", said)
        self.assertIn("$TMPDIR", said)

    def test_without_a_namespace_tmp_is_said_to_be_closed(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: False):
            said = self.line()
        self.assertIn(str(paths.session_scratch_dir()), said)
        self.assertIn("/tmp is not", said)

    def test_saying_it_makes_no_directory(self):
        """The line is built every turn; `sandbox.scratch()` makes the folder,
        and this builder must have no side effect."""
        gone = paths.session_scratch_dir()
        if gone.exists():
            os.rename(gone, str(gone) + ".aside")
            self.addCleanup(os.rename, str(gone) + ".aside", gone)
        with mock.patch.object(sandbox, "bwrap_available", lambda: True):
            self.line()
        self.assertFalse(gone.exists())

    def test_off_says_nothing_about_tmp(self):
        sandbox.configure("off", "", "deny", secrets="", read="")
        self.assertNotIn("$TMPDIR", self.line())

    def test_readonly_names_the_scratch_it_writes(self):
        """The one place a readonly command writes, by its path and by the
        variable a script reads; /tmp stays the machine's, read-only, and is
        not it."""
        sandbox.configure("readonly", "", "deny", secrets="", read="")
        said = self.line()
        self.assertIn(str(paths.session_scratch_dir()), said)
        self.assertIn("$TMPDIR", said)
        self.assertNotIn("/tmp and $TMPDIR are", said)


if __name__ == "__main__":
    unittest.main()

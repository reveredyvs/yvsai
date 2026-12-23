"""Every door is a stand-in here so these run with no network and no npm."""

import io

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from yvsai.core import update

DAY = update.DAY
EVERY = update.EVERY


class Rig:
    """An npm global root holding this program, and the state files."""

    def __init__(self, writable=True):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "lib" / "node_modules"
        self.exe = (
            self.root
            / "yvsagent/node_modules/yvsai-linux-x64/yvsai.dist/yvsai-bin"
        )
        self.exe.parent.mkdir(parents=True)
        self.exe.write_text("")
        self.state = self.tmp / "update.json"
        self.lock = self.tmp / "update.lock"
        self.asked = 0
        self.installs: list[str] = []
        self.tags = {"latest": "0.3.7", "linux-x64": "0.3.7-linux-x64"}
        self.install_ok = True
        if not writable:
            self.root.chmod(0o555)

    def fetch(self):
        self.asked += 1
        if isinstance(self.tags, Exception):
            raise self.tags
        return self.tags

    def install(self, version, **_kw):
        self.installs.append(version)
        return self.install_ok

    def kwargs(self, now=1_000_000.0):
        return dict(
            fetch=self.fetch,
            npm_root=lambda: self.root,
            exe=self.exe,
            npm_install=self.install,
            now=now,
            state_path=self.state,
            lock_path=self.lock,
        )

    def run(self, mode="auto", have="0.3.6", now=1_000_000.0, **kw):
        args = dict(
            fetch=self.fetch,
            npm_root=lambda: self.root,
            exe=self.exe,
            npm_install=self.install,
            now=now,
            state_path=self.state,
            lock_path=self.lock,
        )
        args.update(kw)
        return update.run(mode, have, **args)


class TheVersion(unittest.TestCase):
    def test_strictly_newer_releases_only(self):
        self.assertTrue(update.newer("0.3.7", "0.3.6"))
        self.assertTrue(update.newer("0.10.0", "0.9.9"))
        self.assertFalse(update.newer("0.3.6", "0.3.6"))
        self.assertFalse(update.newer("0.3.5", "0.3.6"))

    def test_a_prerelease_or_a_platform_tag_is_never_newer(self):
        self.assertFalse(update.newer("0.3.7-linux-x64", "0.3.6"))
        self.assertFalse(update.newer("0.4.0-rc.1", "0.3.6"))
        self.assertFalse(update.newer("", "0.3.6"))
        self.assertFalse(update.newer(None, "0.3.6"))


class TheCheck(unittest.TestCase):
    def test_auto_installs_the_exact_version_and_says_restart(self):
        r = Rig()
        out = r.run()
        self.assertEqual(out.kind, "installed")
        self.assertEqual(out.version, "0.3.7")
        self.assertEqual(r.installs, ["0.3.7"])
        self.assertIn("restart", update.row(out, "0.3.6"))
        self.assertIn("0.3.6 → 0.3.7", update.row(out, "0.3.6"))

    def test_notify_installs_nothing(self):
        r = Rig()
        out = r.run(mode="notify")
        self.assertEqual(out.kind, "available")
        self.assertEqual(r.installs, [])
        self.assertIn("npm i -g yvsagent", update.row(out, "0.3.6"))

    def test_off_never_asks_the_registry(self):
        r = Rig()
        self.assertEqual(r.run(mode="off").kind, "none")
        self.assertEqual(r.asked, 0)

    def test_once_every_ten_minutes(self):
        self.assertEqual(EVERY, 600)
        r = Rig()
        r.tags = {"latest": "0.3.6"}
        r.run(now=1_000_000.0)
        r.run(now=1_000_000.0 + EVERY - 1)
        self.assertEqual(r.asked, 1)
        r.run(now=1_000_000.0 + EVERY + 1)
        self.assertEqual(r.asked, 2)

    def test_a_root_that_needs_sudo_gets_the_command_not_an_attempt(self):
        r = Rig(writable=False)
        self.addCleanup(r.root.chmod, 0o755)
        if os.access(r.root, os.W_OK):
            self.skipTest("running as root: every folder is writable")
        out = r.run()
        self.assertEqual(out.kind, "available")
        self.assertEqual(r.installs, [])
        self.assertIn("sudo npm i -g yvsagent", update.row(out, "0.3.6"))

    def test_a_failed_install_says_the_command(self):
        r = Rig()
        r.install_ok = False
        out = r.run()
        self.assertEqual(out.kind, "available")
        self.assertIn("npm i -g yvsagent", update.row(out, "0.3.6"))

    def test_not_an_npm_install_asks_nothing(self):
        # A source checkout, or npx: this copy is not under npm's root.
        r = Rig()
        out = r.run(exe=r.tmp / "src" / "yvsai-bin")
        self.assertEqual(out.kind, "none")
        self.assertEqual(r.asked, 0)
        out = Rig().run(npm_root=lambda: None)
        self.assertEqual(out.kind, "none")

    def test_an_unreachable_registry_is_silent_until_the_next_window(self):
        r = Rig()
        r.tags = OSError("no network")
        self.assertEqual(r.run().kind, "none")
        self.assertEqual(r.run(now=1_000_000.0 + EVERY - 1).kind, "none")
        self.assertEqual(r.asked, 1)
        r.tags = {"latest": "nonsense"}
        self.assertEqual(r.run(now=1_000_000.0 + EVERY + 1).kind, "none")
        r.tags = ["not", "a", "dict"]
        self.assertEqual(r.run(now=1_000_000.0 + 2 * EVERY + 2).kind, "none")
        self.assertEqual(r.installs, [])

    def test_another_terminal_installing_holds_this_one(self):
        r = Rig()
        r.lock.write_text(str(os.getpid()))
        self.assertEqual(r.run().kind, "none")
        self.assertEqual(r.installs, [])

    def test_a_lock_left_by_a_dead_process_is_taken(self):
        r = Rig()
        r.lock.write_text("999999999")
        self.assertEqual(r.run().kind, "installed")
        self.assertFalse(r.lock.exists())

    def test_installed_and_not_restarted_is_not_installed_again(self):
        r = Rig()
        r.run()
        out = r.run(now=1_000_000.0 + EVERY + 1)
        self.assertEqual(out.kind, "installed")
        self.assertEqual(r.installs, ["0.3.7"])

    def test_a_failed_install_waits_a_day_before_the_next_try(self):
        # Every ten minutes would be a 100 MB `npm install -g` six
        # times an hour, failing the same way each time.
        r = Rig()
        r.install_ok = False
        self.assertEqual(r.run().kind, "available")
        out = r.run(now=1_000_000.0 + EVERY + 1)
        self.assertEqual(out.kind, "available")
        self.assertIn("npm i -g yvsagent", out.command)
        self.assertEqual(r.installs, ["0.3.7"])
        r.run(now=1_000_000.0 + DAY + 1)
        self.assertEqual(r.installs, ["0.3.7", "0.3.7"])

    def test_a_tick_that_is_not_due_hears_what_another_terminal_did(self):
        # The stamp is shared, so the terminal that installed is the
        # only one due; the rest read the state file and ask nobody.
        r = Rig()
        r.run(have="0.3.6")
        out = r.run(have="0.3.6", now=1_000_000.0 + 60)
        self.assertEqual((out.kind, out.version), ("installed", "0.3.7"))
        self.assertEqual(r.asked, 1)
        self.assertEqual(r.installs, ["0.3.7"])
        later = r.run(have="0.3.7", now=1_000_000.0 + 120)
        self.assertEqual(later.kind, "none")
        self.assertEqual(r.run(mode="off", now=1_000_000.0 + 60).kind, "none")


class ByHand(unittest.TestCase):
    """`yvsai update` and `/update`: the same check with `force`, which a user
    typing it asks for now, whatever the stamp and the setting say, and whose
    every answer is said."""

    def test_the_stamp_and_a_recent_failure_do_not_hold_it(self):
        r = Rig()
        r.install_ok = False
        r.run()
        r.install_ok = True
        out = r.run(force=True, now=1_000_000.0 + 1)
        self.assertEqual(out.kind, "installed")
        self.assertEqual(r.asked, 2)
        self.assertEqual(r.installs, ["0.3.7", "0.3.7"])

    def test_installed_but_still_older_is_installed_again(self):
        r = Rig()
        r.run()
        out = r.run(force=True, now=1_000_000.0 + 1)
        self.assertEqual(out.kind, "installed")
        self.assertEqual(r.installs, ["0.3.7", "0.3.7"])

    def test_check_only_installs_nothing(self):
        r = Rig()
        out = r.run(mode="notify", force=True)
        self.assertEqual(out.kind, "available")
        self.assertEqual(out.command, "npm i -g yvsagent")
        self.assertEqual(r.installs, [])

    def test_every_answer_is_said(self):
        r = Rig()
        r.tags = {"latest": "0.3.6"}
        self.assertEqual(r.run(force=True).kind, "current")
        r.tags = OSError("no network")
        self.assertEqual(r.run(force=True).kind, "unreachable")
        r = Rig()
        r.lock.write_text(str(os.getpid()))
        self.assertEqual(r.run(force=True).kind, "busy")
        r = Rig()
        r.install_ok = False
        out = r.run(force=True)
        self.assertEqual(
            (out.kind, out.command), ("failed", "npm i -g yvsagent")
        )

    def test_not_npms_install_asks_nobody(self):
        r = Rig()
        out = r.run(force=True, exe=r.tmp / "src" / "yvsai-bin")
        self.assertEqual(out.kind, "not-npm")
        self.assertEqual(r.asked, 0)

    def test_the_words(self):
        have = "0.3.6"
        said = lambda kind, v="0.3.7", c="": update.row(  # noqa: E731
            update.Outcome(kind, v, c), have
        )
        self.assertIn("0.3.6 is the newest", said("current", "0.3.6"))
        self.assertIn("did not answer", said("unreachable", ""))
        self.assertIn("another yvsai is installing", said("busy"))
        self.assertIn("update.log", said("failed", c="npm i -g yvsagent"))
        self.assertIn("not npm's", said("not-npm", ""))


class ANeverOpenedHome(unittest.TestCase):
    """`npm i -g yvsagent`, then `yvsai update` before the app was ever opened:
    no ~/.yvsai yet."""

    def test_the_lock_and_the_state_make_their_folder(self):
        r = Rig()
        fresh = r.tmp / "never" / "opened"
        out = r.run(
            force=True,
            state_path=fresh / "update.json",
            lock_path=fresh / "update.lock",
        )
        self.assertEqual(out.kind, "installed")
        self.assertEqual(r.installs, ["0.3.7"])
        self.assertTrue((fresh / "update.json").exists())

    def test_npm_writes_its_log_into_a_folder_it_makes(self):
        tmp = Path(tempfile.mkdtemp())
        npm = tmp / "npm"
        npm.write_text('#!/bin/sh\necho installed "$@"\n')
        npm.chmod(0o755)
        logs = tmp / "home" / "logs"
        with (
            mock.patch.object(update.shutil, "which", lambda _n: str(npm)),
            mock.patch.object(update.paths, "logs_dir", lambda: logs),
        ):
            self.assertTrue(update.npm_install("0.3.7"))
        self.assertIn(
            "install -g yvsagent@0.3.7", (logs / "update.log").read_text()
        )


class NpmRootOnce(unittest.TestCase):
    def test_npm_is_asked_once_a_process(self):
        asked = []
        saved = list(update._ROOT)
        update._ROOT.clear()
        self.addCleanup(lambda: update._ROOT.__init__(saved))
        orig = update.npm_root
        update.npm_root = lambda: asked.append(1) or None
        self.addCleanup(setattr, update, "npm_root", orig)
        self.assertIsNone(update.root_once())
        self.assertIsNone(update.root_once())
        self.assertEqual(asked, [1])


class TheCommand(unittest.TestCase):
    """`yvsai update [--check]`, through `update.main` with the doors stood in."""

    def main(self, r, *argv, env=None, have="0.3.6"):
        out, err = io.StringIO(), io.StringIO()
        code = update.main(
            list(argv), out, err, env=env or {}, have=have, **r.kwargs()
        )
        return code, out.getvalue(), err.getvalue()

    def test_usage(self):
        code, out, _ = self.main(Rig(), "-h")
        self.assertEqual(code, 0)
        self.assertIn("usage: yvsai update [--check]", out)
        code, _, err = self.main(Rig(), "--now")
        self.assertEqual(code, 2)
        self.assertIn("--now", err)

    def test_from_inside_yvsai_it_is_typed_there(self):
        # The model's shell carries YVSAI_SESSION: it can neither see
        # nor start an update.
        r = Rig()
        code, _, err = self.main(r, env={"YVSAI_SESSION": "x"})
        self.assertEqual(code, 2)
        self.assertIn("/update", err)
        self.assertEqual((r.asked, r.installs), (0, []))

    def test_check(self):
        r = Rig()
        code, out, _ = self.main(r, "--check")
        self.assertEqual(code, 0)
        self.assertIn("0.3.7 is out", out)
        self.assertIn("npm i -g yvsagent", out)
        self.assertEqual(r.installs, [])
        r.tags = {"latest": "0.3.6"}
        code, out, _ = self.main(r, "--check")
        self.assertEqual(code, 0)
        self.assertIn("0.3.6 is the newest", out)

    def test_install(self):
        r = Rig()
        code, out, _ = self.main(r)
        self.assertEqual(code, 0)
        self.assertEqual(r.installs, ["0.3.7"])
        self.assertIn("installing 0.3.7", out)
        self.assertIn("0.3.6 → 0.3.7 installed", out)

    def test_what_fails_exits_one(self):
        r = Rig()
        out, err = io.StringIO(), io.StringIO()
        kw = dict(r.kwargs(), exe=r.tmp / "src" / "yvsai-bin")
        code = update.main([], out, err, env={}, have="0.3.6", **kw)
        self.assertEqual(code, 1)
        self.assertIn("not npm's", err.getvalue())
        self.assertEqual(r.asked, 0)
        r = Rig()
        r.tags = OSError("no network")
        self.assertEqual(self.main(r)[0], 1)
        r = Rig()
        r.lock.write_text(str(os.getpid()))
        self.assertEqual(self.main(r)[0], 1)
        r = Rig()
        r.install_ok = False
        code, _, err = self.main(r)
        self.assertEqual(code, 1)
        self.assertIn("update.log", err)

    def test_a_root_that_needs_sudo_names_npm_not_yvsai(self):
        r = Rig(writable=False)
        self.addCleanup(r.root.chmod, 0o755)
        if os.access(r.root, os.W_OK):
            self.skipTest("running as root: every folder is writable")
        code, _, err = self.main(r)
        self.assertEqual(code, 1)
        self.assertIn("sudo npm i -g yvsagent", err)
        self.assertNotIn("sudo yvsai", err)
        self.assertEqual(r.installs, [])


class AfterTheRestart(unittest.TestCase):
    def test_the_new_version_is_said_once(self):
        r = Rig()
        r.run()
        self.assertIsNone(update.after_restart(r.state, "0.3.6"))
        self.assertEqual(update.after_restart(r.state, "0.3.7"), "now 0.3.7")
        self.assertIsNone(update.after_restart(r.state, "0.3.7"))

    def test_a_broken_state_file_says_nothing(self):
        r = Rig()
        r.state.write_text("{not json")
        self.assertIsNone(update.after_restart(r.state, "0.3.7"))
        self.assertEqual(r.run().kind, "installed")
        self.assertEqual(json.loads(r.state.read_text())["installed"], "0.3.7")


if __name__ == "__main__":
    unittest.main()

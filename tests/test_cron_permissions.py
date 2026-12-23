"""The attested tier, the protected directory, and the recursion refusal."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.tools import permissions  # noqa: E402
from yvsai.tools.registry import registry  # noqa: E402


class PermCase(unittest.TestCase):
    def setUp(self):
        a = permissions.approvals
        for field, value in (
            ("session_yolo", a.session_yolo),
            ("session_mode", a.session_mode),
            ("fired_run", a.fired_run),
            ("unattended", a.unattended),
        ):
            self.addCleanup(setattr, a, field, value)
        a.session_yolo = False
        a.fired_run = False


class YoloDoesNotReachTheAttestedTier(PermCase):
    def test_it_is_refused_pre_approval_under_yolo(self):
        """check_tool answers "already approved, no prompt needed"."""
        permissions.approvals.session_yolo = True
        self.assertFalse(permissions.approvals.check_tool("install_timer"))
        # ...while an ordinary tool still sails through.
        self.assertTrue(permissions.approvals.check_tool("write_file"))

    def test_the_verdict_asks_and_says_what_for(self):
        permissions.approvals.session_yolo = True
        v = permissions.approvals.check_tool_verdict("install_timer")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)
        self.assertIn("survives a restart", v.description)

    def test_an_always_allow_cannot_be_stored_for_it(self):
        """The third door."""
        permissions.approvals.record_tool(
            "install_timer", "~/.config/systemd/user/x.timer", "permanent"
        )
        self.assertFalse(permissions.approvals.check_tool("install_timer"))

    def test_a_stored_grant_for_something_else_still_works(self):
        permissions.approvals.record_tool("fetch", "example.com", "session")
        self.assertTrue(
            permissions.approvals.check_tool("fetch", "example.com")
        )

    def test_the_tier_has_exactly_its_members(self):
        """Named, so growing it is a decision somebody made rather than a drift
        nobody saw."""
        self.assertEqual(
            permissions.ATTESTED_TOOLS,
            {
                "install_timer",
                "skill_install",
                "mcp_install",
                "mcp_login",
                "plugin_install",
                "feedback_send",
                "skin_make",
            },
        )


class WritingATimerByHandStaysHardline(PermCase):
    """The tool is the only door, so the door always asks."""

    def test_the_unit_directories_are_hardline_for_a_path_tool(self):
        for path in (
            "~/.config/systemd/user/yvsai-cron.timer",
            "~/Library/LaunchAgents/com.yvsai.cron.plist",
            "/etc/cron.d/yvsai",
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(
                    permissions.writing_here_is_hardline(path)
                )

    def test_reading_one_is_not(self):
        """A path argument is only dangerous in the direction of writing."""
        self.assertIsNone(
            permissions.tool_hardline(
                "read_file", {"path": "~/.config/systemd/user/x.timer"}
            )
        )

    def test_a_redirect_into_one_is_hardline_too(self):
        self.assertIsNotNone(
            permissions.check_hardline(
                "echo x > ~/.config/systemd/user/x.timer"
            )
        )


class TheCronDirectoryIsProtected(PermCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", old)
                if old is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )

    def test_it_is_in_the_derived_list(self):
        """Derived from paths.py, never written out, so it cannot name a file
        the program does not use."""
        self.assertIn(str(paths.cron_dir()), permissions.protected_dirs())

    def test_reading_a_run_log_through_bash_is_allowed(self):
        """`check_cron` tells the model `Full log: …/cron/<task>/runs/…`, and
        `cat` on that exact path came back "defines what this tool is allowed
        to do"."""
        log = str(paths.cron_task_dir("t") / "runs" / "r1.log")
        for cmd in (f"cat {log}", f"tail -n 50 {log}", f"grep VERDICT {log}"):
            with self.subTest(cmd=cmd.split()[0]):
                v = permissions.approvals.check(cmd)
                self.assertNotIn("BLOCKED", str(v.reason or ""))

    def test_writing_into_it_through_bash_is_still_refused(self):
        target = str(paths.cron_task_dir("t") / "task.json")
        for cmd in (
            f"echo x > {target}",
            f"cp /tmp/x {target}",
            f"rm {target}",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = permissions.approvals.check(cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_write_file_into_it_is_refused(self):
        """cron_create is the door."""
        target = str(paths.cron_task_dir("evil") / "brief.md")
        self.assertIsNotNone(
            permissions.tool_hardline("write_file", {"path": target})
        )

    def test_an_mcp_write_tool_is_refused_too(self):
        """The question is about the argument, not the name."""
        target = str(paths.cron_dir() / "x" / "task.json")
        self.assertIsNotNone(
            permissions.tool_hardline(
                "filesystem__write_file", {"path": target}
            )
        )


class AScheduledRunMayNotSchedule(PermCase):
    def test_the_write_tools_are_refused_inside_a_fire(self):
        """Without this the seven-day expiry is decorative: a task the model
        created recreates itself on day six and the chain never ends."""
        permissions.approvals.fired_run = True
        for tool in ("cron_create", "cron_delete"):
            with self.subTest(tool=tool):
                self.assertIn("BLOCKED", permissions.cron_refusal(tool))

    def test_reading_the_list_is_still_fine(self):
        permissions.approvals.fired_run = True
        self.assertIsNone(permissions.cron_refusal("cron_list"))

    def test_nothing_is_refused_outside_one(self):
        self.assertIsNone(permissions.cron_refusal("cron_create"))

    def test_the_refusal_is_asked_at_dispatch(self):
        """The tools are also withheld from a fired run and the check runs here
        as well, which is the pair may_spawn() already uses."""
        import inspect

        src = inspect.getsource(registry.dispatch)
        self.assertIn("cron_refusal", src)

    def test_the_refusal_names_what_to_do_instead(self):
        """A refusal that only says no teaches the model to try again."""
        permissions.approvals.fired_run = True
        said = permissions.cron_refusal("cron_create")
        self.assertIn("let the person", said)


if __name__ == "__main__":
    unittest.main()


class WritingTheScheduleIsGated(unittest.TestCase):
    """`cron_create` and `cron_delete` were `dangerous = False`."""

    def setUp(self):
        from yvsai.tools import permissions as P

        a = P.approvals
        saved = (a.session_mode, a.session_yolo, a.trust_read_only)

        def restore():
            a.session_mode, a.session_yolo, a.trust_read_only = saved

        self.addCleanup(restore)
        self.P = P

    def mode(self, m):
        a = self.P.approvals
        a.session_mode, a.session_yolo = m, m == "yolo"

    def tool(self, name):
        from yvsai.tools import cron

        return next(t for t in cron.CRON_TOOLS if t.name == name)

    def test_plan_mode_refuses_writing_the_schedule(self):
        self.mode("plan")
        for name in ("cron_create", "cron_delete"):
            self.assertIsNotNone(
                self.P.plan_refusal(name, self.tool(name)), name
            )

    def test_plan_mode_still_reads_it(self):
        self.mode("plan")
        self.assertIsNone(
            self.P.plan_refusal("cron_list", self.tool("cron_list"))
        )

    def test_manual_mode_asks(self):
        self.mode("manual")
        for name in ("cron_create", "cron_delete"):
            self.assertTrue(self.tool(name).dangerous, name)
            v = self.P.approvals.check_tool_verdict(name, "t")
            self.assertFalse(v.allowed, name)
            self.assertTrue(v.needs_prompt, name)

    def test_yolo_runs_it_unasked_as_before(self):
        self.mode("yolo")
        v = self.P.approvals.check_tool_verdict("cron_create", "t")
        self.assertTrue(v.allowed)

    def test_the_prompt_shows_what_would_run(self):
        """An approval for "schedule t" is not one for whatever t does."""
        h = self.tool("cron_create").header(
            {"name": "t", "schedule": "0 9 * * *", "brief": "rm -rf ~/work"}
        )
        self.assertIn("rm -rf ~/work", h)
        self.assertIn("0 9 * * *", h)

"""Running something as root, from a program with no terminal."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import sudo  # noqa: E402


class TheInvocation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from tests import sandbox_home

        sandbox_home(self, self.tmp.name)

    def test_a_plain_command_is_untouched(self):
        argv, env = sudo.rewrite(["ls", "-la"])
        self.assertEqual(argv, ["ls", "-la"])
        self.assertEqual(env, {})

    def test_sudo_gets_the_askpass_flag(self):
        argv, env = sudo.rewrite(["sudo", "apt", "update"])
        self.assertIn("-A", argv)
        self.assertIn("SUDO_ASKPASS", env)

    def test_the_credential_is_cleared_first_every_time(self):
        """Without -k the second sudo inside the timeout runs with no prompt at
        all, which is the opposite of "valid for that run only"."""
        argv, _ = sudo.rewrite(["sudo", "apt", "update"])
        self.assertIn("-k", argv)
        self.assertLess(argv.index("-k"), argv.index("apt"))

    def test_the_command_survives_intact(self):
        argv, _ = sudo.rewrite(["sudo", "systemctl", "restart", "nginx"])
        self.assertEqual(argv[-3:], ["systemctl", "restart", "nginx"])

    def test_existing_flags_are_not_duplicated(self):
        argv, _ = sudo.rewrite(["sudo", "-A", "-k", "apt", "update"])
        self.assertEqual(argv.count("-A"), 1)
        self.assertEqual(argv.count("-k"), 1)

    def test_sudo_with_no_command_is_left_alone(self):
        argv, _ = sudo.rewrite(["sudo"])
        self.assertEqual(argv, ["sudo"])


class TheAskpassHelper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from tests import sandbox_home

        sandbox_home(self, self.tmp.name)

    def test_it_is_written_and_executable(self):
        p = Path(sudo.askpass_path())
        self.assertTrue(p.is_file())
        self.assertTrue(os.access(p, os.X_OK))

    def test_only_you_can_read_it(self):
        mode = Path(sudo.askpass_path()).stat().st_mode & 0o777
        self.assertEqual(mode, 0o700)

    def test_it_asks_graphically(self):
        body = Path(sudo.askpass_path()).read_text()
        self.assertIn("zenity", body)
        self.assertIn("--password", body)

    def test_it_never_echoes_or_stores_what_was_typed(self):
        """The password leaves on stdout and must go nowhere else."""
        body = Path(sudo.askpass_path()).read_text()
        for bad in ("tee", "logger", "curl", "1>", ">>"):
            with self.subTest(bad=bad):
                self.assertNotIn(bad, body)
        redirects = [tok for tok in body.split() if ">" in tok]
        self.assertEqual(redirects, ["2>/dev/null"], redirects)

    def test_rewriting_twice_does_not_pile_up_files(self):
        a, b = sudo.askpass_path(), sudo.askpass_path()
        self.assertEqual(a, b)


class TheModelCannotRunIt(unittest.TestCase):
    def test_bash_refuses_sudo_before_asking(self):
        from yvsai.tools.permissions import approvals

        v = approvals.check("sudo apt install nginx")
        self.assertFalse(v.allowed)
        self.assertFalse(v.needs_prompt, "an approval that cannot succeed")

    def test_the_refusal_names_the_route(self):
        from yvsai.tools.permissions import approvals

        v = approvals.check("sudo apt install nginx")
        self.assertIn("sudo_request", v.reason)

    def test_it_is_refused_however_it_is_spelled(self):
        from yvsai.tools.permissions import approvals

        for cmd in ("sudo -i", "  sudo apt update", "sudo\tapt update"):
            with self.subTest(cmd=cmd):
                self.assertFalse(approvals.check(cmd).allowed)

    def test_a_word_merely_containing_it_is_not_caught(self):
        """A word that starts with sudo is not a privilege escalation."""
        from yvsai.tools.permissions import approvals

        for cmd in ("echo sudoku", "ls ~/sudoers-notes"):
            with self.subTest(cmd=cmd):
                self.assertNotIn(
                    "sudo_request", approvals.check(cmd).reason or ""
                )


if __name__ == "__main__":
    unittest.main()


class TheQueue(unittest.TestCase):
    """The model asks; nothing runs until a user says so."""

    def setUp(self):
        sudo.pending.clear()
        self.addCleanup(sudo.pending.clear)

    def test_a_request_is_queued_not_run(self):
        sudo.request("apt install -y nginx", "the config step needs it")
        self.assertEqual(len(sudo.pending), 1)

    def test_it_keeps_the_reason(self):
        sudo.request("apt install -y nginx", "the config step needs it")
        self.assertEqual(sudo.pending[0].why, "the config step needs it")

    def test_the_command_is_stored_exactly_as_written(self):
        """You run the command you read, not a reconstruction of it."""
        sudo.request("tee /etc/hosts", "add an entry")
        self.assertEqual(sudo.pending[0].command, "tee /etc/hosts")

    def test_a_leading_sudo_is_not_doubled(self):
        sudo.request("sudo apt update", "refresh")
        self.assertEqual(sudo.pending[0].as_shell(), "!sudo apt update")

    def test_one_without_sudo_gets_it(self):
        sudo.request("apt update", "refresh")
        self.assertEqual(sudo.pending[0].as_shell(), "!sudo apt update")

    def test_the_same_request_twice_is_not_queued_twice(self):
        sudo.request("apt update", "refresh")
        sudo.request("apt update", "refresh again")
        self.assertEqual(len(sudo.pending), 1)

    def test_running_one_removes_it(self):
        sudo.request("apt update", "refresh")
        item = sudo.take(1)
        self.assertEqual(item.command, "apt update")
        self.assertEqual(sudo.pending, [])

    def test_taking_a_number_that_is_not_there_is_an_error(self):
        with self.assertRaises(IndexError):
            sudo.take(3)

    def test_an_empty_command_is_refused(self):
        with self.assertRaises(ValueError):
            sudo.request("", "why")

    def test_a_reason_is_required(self):
        """A privileged command with no stated reason is one you cannot judge,
        and judging it is the entire point of the queue."""
        with self.assertRaises(ValueError):
            sudo.request("apt update", "")


class SudoIsMatchedInCommandPosition(unittest.TestCase):
    """The word `sudo` and a command *running* sudo are different things."""

    def _blocked(self, cmd: str) -> bool:
        from yvsai.tools.permissions import approvals

        v = approvals.check(cmd)
        return not v.allowed and v.description == "sudo"

    def test_plain_sudo_is_blocked(self):
        self.assertTrue(self._blocked("sudo apt install ripgrep"))

    def test_sudo_after_a_separator_is_blocked(self):
        for cmd in (
            "echo hi ; sudo rm -rf /tmp/x",
            "make && sudo make install",
            "false || sudo apt update",
            "echo $(sudo cat /etc/shadow)",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._blocked(cmd))

    def test_sudo_behind_a_wrapper_is_blocked(self):
        """The evasions that actually work, and which permissions.py already
        anticipates for the hardline list."""
        for cmd in (
            "env sudo apt install x",
            "exec sudo -i",
            "nohup sudo apt upgrade",
            "timeout 5 sudo apt update",
            "xargs -r sudo rm < list",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._blocked(cmd))

    def test_a_separator_inside_quotes_is_not_a_command_boundary(self):
        """variants() marks a command start after ; & | and friends, with no
        idea whether it is inside a quoted string."""
        for cmd in (
            'git commit -m "docs: nohup & sudo flow"',
            "echo 'first; sudo second'",
            'grep -n "a | sudo b" notes.md',
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self._blocked(cmd))

    def test_a_shell_invoked_on_a_quoted_string_is_still_read(self):
        """The exception, and the reason quoted text is not simply ignored: for
        sh -c and eval the quotes are not data, they are the command."""
        for cmd in (
            'sh -c "sudo rm -rf /tmp/x"',
            'bash -c "sudo apt update"',
            "eval 'sudo apt update'",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._blocked(cmd))

    def test_the_word_sudo_as_data_is_not_blocked(self):
        for cmd in (
            'git commit -m "fix sudo path"',
            "grep -rn sudo /etc/hosts",
            "cat notes-about-sudo.md",
            'echo "remember to sudo apt install"',
            "ls /var/log/sudo.log",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self._blocked(cmd))

"""The private screen is fenced whatever the `sandbox` setting says."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import replhooks
from tests import sandbox_home
from tests import screenrig
from tests.test_parked_hook import _Booted
from tests.test_sandbox_sockets import CONNECT
from yvsai import paths
from yvsai.core import agents, backend, harness, sandbox
from yvsai.core.screen import consent, private

_FIELDS = ("mode", "extra_roots", "extra_reads", "delegation", "hide")
_DEGRADE = (
    "YVSAI_SANDBOX_DEGRADE",
    "YVSAI_SANDBOX_FORCE_NO_BWRAP",
    "YVSAI_SANDBOX_FORCE_NO_SECCOMP",
    "YVSAI_SANDBOX_FORCE_ABI",
)

# One line a question, so each layer of the fence fails by its own name.
PROBE = """
r() { if cat "$2" >/dev/null 2>&1; then echo "$1-READ"; \
else echo "$1-REFUSED"; fi; }
r OUTSIDE "%(outside)s/f"
r ETC /etc/hostname
r KEYS "%(keys)s"
r HIDDEN "%(work)s/hidden/f"
r EXTRA "%(extra)s/f"
r WORK "%(work)s/here"
if echo made > "%(work)s/made-%(tag)s" 2>/dev/null; then echo WORK-WROTE; \
else echo WORK-UNWRITTEN; fi
if echo made > "%(extra)s/made-%(tag)s" 2>/dev/null; then echo EXTRA-WROTE; \
else echo EXTRA-UNWRITTEN; fi
/usr/bin/python3 -I "%(work)s/connect.py" "@%(name)s"
echo PROBE-DONE
"""


class _SettingOff(unittest.TestCase):
    """A home, a working folder and a few things to reach for, all out of /tmp,
    with every process-wide value put back."""

    def setUp(self):
        fields = {k: getattr(sandbox, k) for k in _FIELDS}
        self.addCleanup(
            lambda: [setattr(sandbox, k, v) for k, v in fields.items()]
        )
        env = {k: os.environ.get(k) for k in _DEGRADE}

        def restore_env():
            for k, v in env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore_env)
        for k in _DEGRADE:
            os.environ.pop(k, None)
        was = agents.me()
        self.addCleanup(agents.set_self, was)
        agents.set_self(None)
        self.addCleanup(private.only_fenced, private.fenced_only())
        private.only_fenced(False)
        self.addCleanup(setattr, consent, "carded", consent.carded)
        self.addCleanup(setattr, consent, "shared", consent.shared)
        consent.reset()

        top = Path(tempfile.mkdtemp(dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, top, True)
        sandbox_home(self, top / "home")
        (top / "home").mkdir()
        self.keys = paths.keys_file()
        self.keys.write_text("KEY-SECRET")
        self.work = top / "work"
        self.outside = top / "outside"
        self.extra = top / "extra"
        for d in (self.work, self.outside, self.extra, self.work / "hidden"):
            d.mkdir()
        (self.work / "here").write_text("IN-WORK")
        (self.work / "hidden" / "f").write_text("HIDDEN-SECRET")
        (self.outside / "f").write_text("OUTSIDE-SECRET")
        (self.extra / "f").write_text("EXTRA")
        (self.work / "connect.py").write_text(CONNECT)
        prev = os.getcwd()
        self.addCleanup(os.chdir, prev)
        os.chdir(self.work)

    def script(self, tag: str = "x") -> str:
        return PROBE % {
            "outside": self.outside,
            "keys": self.keys,
            "work": self.work,
            "extra": self.extra,
            "name": getattr(self, "name", "nobody-listens"),
            "tag": tag,
        }


class _OnARealScreen(_SettingOff):
    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        super().setUp()
        # Where the user's display stands: an abstract listener this
        # process owns, outside every fence.
        self.name = f"yvsai-always-{uuid.uuid4().hex}"
        self.host = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(self.host.close)
        self.host.bind("\0" + self.name)
        self.host.listen(8)

    def started(self) -> private.Private:
        s = private.Private()
        self.addCleanup(screenrig.sweep, paths.screen_run_dir())
        self.addCleanup(s.stop)
        s.start()
        return s

    def probed(self, s, tag: str = "x") -> str:
        pid = s.spawn(["/bin/sh", "-c", self.script(tag)], cwd=str(self.work))
        log = s.log(pid)
        self.assertTrue(
            screenrig.wait_for(
                lambda: (
                    log.exists()
                    and "PROBE-DONE" in log.read_text(errors="replace")
                ),
                timeout=20,
            ),
            log.read_text(errors="replace") if log.exists() else "no log",
        )
        return log.read_text(errors="replace")

    def plain(self, tag: str = "plain") -> str:
        argv = ["/bin/sh", "-c", self.script(tag)]
        self.assertEqual(
            sandbox.wrap(argv, sandbox.mode, [str(self.work)]), argv
        )
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env=screenrig.child_env(),
            cwd=str(self.work),
        )
        return p.stdout + p.stderr


class AProgramOnItReachesOnlyTheLists(_OnARealScreen):
    def setUp(self):
        super().setUp()
        if not os.access("/etc/hostname", os.R_OK):
            self.skipTest("/etc/hostname is not readable here")
        sandbox.configure("off", secrets=str(self.work / "hidden"))

    def test_the_screen_is_fenced_and_says_so(self):
        s = self.started()
        self.assertEqual(s.state, "fenced")
        self.assertTrue(private.fully_fenced())
        self.assertFalse(consent.protected())
        self.assertIsNone(consent.refusal(hosted=True))

    def test_each_layer_holds_and_a_shell_command_is_the_control(self):
        s = self.started()
        out = self.probed(s)
        # Outside every list: a folder beside the working one, and
        # /etc.
        self.assertIn("OUTSIDE-REFUSED", out)
        self.assertNotIn("OUTSIDE-READ", out)
        self.assertIn("ETC-REFUSED", out)
        # This program's own state: the key store, at the home's root.
        self.assertIn("KEYS-REFUSED", out)
        # A `sandbox_hide` path, inside the working folder.
        self.assertIn("HIDDEN-REFUSED", out)
        # The user's display, stood in for by an abstract listener.
        self.assertIn("REFUSED", out.replace("-REFUSED", ""))
        self.assertNotIn("CONNECTED", out)
        # And the working folder is the program's to read and write.
        self.assertIn("WORK-READ", out)
        self.assertIn("WORK-WROTE", out)
        self.assertEqual((self.work / "made-x").read_text(), "made\n")
        self.assertIn("EXTRA-UNWRITTEN", out)

        plain = self.plain()
        for said in (
            "OUTSIDE-READ",
            "ETC-READ",
            "KEYS-READ",
            "HIDDEN-READ",
            "WORK-WROTE",
            "EXTRA-WROTE",
            "CONNECTED",
        ):
            self.assertIn(said, plain)


class TheListsAreTheWayOut(_OnARealScreen):
    """`sandbox_read` and `sandbox_write` are in force for the screen with the
    setting off, or "fence anyway" would have no door."""

    def test_a_folder_named_to_read_is_read_and_not_written(self):
        sandbox.configure("off", read=str(self.extra))
        s = self.started()
        self.assertEqual(s.state, "fenced")
        out = self.probed(s, "r")
        self.assertIn("EXTRA-READ", out)
        self.assertIn("EXTRA-UNWRITTEN", out)
        self.assertIn("OUTSIDE-REFUSED", out)

    def test_a_folder_named_to_write_is_written(self):
        sandbox.configure("off", str(self.extra))
        s = self.started()
        self.assertEqual(s.state, "fenced")
        out = self.probed(s, "w")
        self.assertIn("EXTRA-WROTE", out)
        self.assertEqual((self.extra / "made-w").read_text(), "made\n")
        self.assertIn("OUTSIDE-REFUSED", out)


class TheWayOutAsTyped(_OnARealScreen):
    """The way out is two lines a user types, so both are typed, through
    `Repl.cmd`, with `sandbox` off."""

    def setUp(self):
        super().setUp()
        from yvsai import commands
        from yvsai.ui import theme

        commands.load()
        self.app = SimpleNamespace(
            t=theme.get(theme.DEFAULT),
            screen=None,
            remote=None,
            settings={"sandbox": "off"},
        )
        # The module's own screen: the one the command stops.
        self.s = private.Private()
        p = mock.patch.object(private, "_current", self.s)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(screenrig.sweep, paths.screen_run_dir())
        self.addCleanup(self.s.stop)
        p = mock.patch(
            "yvsai.commands.config.store.save_settings", lambda *_a, **_k: None
        )
        p.start()
        self.addCleanup(p.stop)
        sandbox.configure("off", "", "deny")

    def typed(self, line: str) -> str:
        from yvsai import app as A
        from yvsai import commands

        out = commands.capture(A.Repl.cmd, self.app, line)
        return " ".join(ln.strip() for ln in out if ln.strip())

    def asked(self, tag: str) -> str:
        """The probe's answers on the screen as it is now."""
        script = f"echo BEGIN-{tag}\n{self.script(tag)}\necho END-{tag}\n"
        pid = self.s.spawn(["/bin/sh", "-c", script], cwd=str(self.work))
        log = self.s.log(pid)

        def text() -> str:
            return log.read_text(errors="replace") if log.exists() else ""

        self.assertTrue(
            screenrig.wait_for(lambda: f"END-{tag}" in text(), timeout=20),
            text() or "no log",
        )
        return text().split(f"BEGIN-{tag}", 1)[1].split(f"END-{tag}", 1)[0]

    def test_the_folder_is_read_by_the_next_screen_and_not_by_this_one(self):
        self.s.start()
        self.assertEqual(self.s.state, "fenced")
        self.assertIn("EXTRA-REFUSED", self.asked("a"))
        said = self.typed(f"/set sandbox_read {self.extra}")
        self.assertIn("sandbox_read", said)
        self.assertEqual(sandbox.mode, "off")
        self.assertEqual(sandbox.extra_reads, str(self.extra))
        self.assertTrue(self.s.alive)
        self.assertIn("EXTRA-REFUSED", self.asked("b"))
        self.assertEqual(
            self.typed("/screen private off"), "private screen stopped"
        )
        self.assertFalse(self.s.alive)
        self.s.start()
        self.assertEqual(self.s.state, "fenced")
        out = self.asked("c")
        self.assertIn("EXTRA-READ", out)
        self.assertIn("EXTRA-UNWRITTEN", out)
        self.assertIn("OUTSIDE-REFUSED", out)

    def test_private_off_ends_a_fenced_screen_nobody_agreed_to(self):
        """A fenced screen has no card, so nothing was ever agreed: the command
        is the stop all the same, not only the end of an agreement."""
        self.s.start()
        self.assertFalse(consent.carded)
        self.assertEqual(
            self.typed("/screen private off"), "private screen stopped"
        )
        self.assertFalse(self.s.alive)
        self.assertEqual(
            self.typed("/screen private off"), "no private screen was running"
        )


class TheListsAtBoot(_Booted):
    """Read once at boot off the settings (`install_approval_hook`), with
    `sandbox` off as with it on."""

    def test_with_the_setting_off_the_lists_are_still_handed_over(self):
        top = Path(tempfile.mkdtemp(dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, top, True)
        for name in ("read", "write", "hide"):
            (top / name).mkdir()
        self.boot(
            {
                "sandbox": "off",
                "sandbox_read": str(top / "read"),
                "sandbox_write": str(top / "write"),
                "sandbox_hide": str(top / "hide"),
            }
        )
        self.assertEqual(sandbox.mode, "off")
        self.assertEqual(sandbox.extra_reads, str(top / "read"))
        self.assertEqual(sandbox.extra_roots, str(top / "write"))
        self.assertEqual(sandbox.hide, str(top / "hide"))
        self.assertIn(str(top / "read"), sandbox.read_roots())
        with mock.patch.object(
            private,
            "_current",
            SimpleNamespace(alive=False, ending=False, state=""),
        ):
            self.assertIn(str(top / "write"), private.roots(str(top)))


class TheStateIsNeverTheSetting(_SettingOff):
    """What a screen started now would be, with the setting off: one of the
    three states a fence can be in, by what the machine can build."""

    def test_there_is_no_state_for_the_setting(self):
        self.assertEqual(
            private.STATES, ("fenced", "unsealed", "no_namespace")
        )
        self.assertEqual(screenrig.STATES, private.STATES)

    def test_off_is_fenced_where_the_machine_can_fence(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        sandbox.configure("off")
        self.assertEqual(private.state(str(self.work)), "fenced")
        self.assertIsNone(private.card())

    def test_off_without_bubblewrap_is_not_fenced_and_has_its_card(self):
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        sandbox.configure("off")
        self.assertEqual(private.state(str(self.work)), "no_namespace")
        self.assertFalse(private.fully_fenced())
        self.assertIsNotNone(private.card())
        self.assertIn("BLOCKED", consent.refusal(hosted=False) or "")

    def test_off_on_an_old_kernel_is_not_sealed_and_has_its_card(self):
        if not sandbox.bwrap_available():
            self.skipTest("no bubblewrap here")
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        sandbox.configure("off")
        self.assertEqual(private.state(str(self.work)), "unsealed")
        self.assertIsNotNone(private.card())

    def test_off_with_a_write_root_at_tmp_is_not_sealed(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        sandbox.configure("off", "/tmp")
        self.assertEqual(private.state(str(self.work)), "unsealed")


OFF_ROW = "sandbox is off for the shell; the screen's files are fenced anyway"
ADD_ROW = "/set sandbox_read <folder> adds one, for the next screen started"


class _Words(_SettingOff):
    """No screen running, so the state judged is today's."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(
            private,
            "_current",
            SimpleNamespace(alive=False, ending=False, state=""),
        )
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def machine(self, state: str, setting: str = "off") -> None:
        """The setting, on a machine that would build `state`."""
        if state not in screenrig.buildable():
            self.skipTest(f"this machine cannot build a {state} screen")
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if state == "unsealed":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        elif state == "no_namespace":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        sandbox.configure(setting, "", "deny")
        self.assertEqual(private.state(), state)


class WhatTheViewSays(_Words):
    def view(self) -> list[str]:
        from tests import test_screen_command as h

        return h.run(h.app(), "")

    def test_fenced_with_the_setting_off_says_both_and_the_way_out(self):
        self.machine("fenced")
        rows = self.view()
        self.assertTrue(rows[0].startswith("fenced —"), rows)
        self.assertIn(OFF_ROW, rows)
        self.assertIn(ADD_ROW, rows)
        self.assertLess(rows.index(OFF_ROW), rows.index(ADD_ROW))

    def test_not_sealed_with_the_setting_off_says_them_too(self):
        self.machine("unsealed")
        rows = self.view()
        self.assertTrue(rows[0].startswith("not sealed"), rows)
        self.assertIn(OFF_ROW, rows)
        self.assertIn(ADD_ROW, rows)

    def test_with_no_fence_there_are_no_lists_to_speak_of(self):
        self.machine("no_namespace")
        rows = self.view()
        self.assertTrue(rows[0].startswith("not fenced — "), rows)
        self.assertNotIn(OFF_ROW, rows)
        self.assertNotIn(ADD_ROW, rows)

    def test_with_the_setting_on_the_rows_are_not_there(self):
        for setting in ("workspace", "readonly"):
            with self.subTest(setting):
                self.machine("fenced", setting)
                rows = self.view()
                self.assertNotIn(OFF_ROW, rows)
                self.assertNotIn(ADD_ROW, rows)

    def test_no_row_gives_the_setting_as_the_screens_state(self):
        for state in screenrig.buildable():
            with self.subTest(state):
                self.machine(state)
                for row in self.view():
                    self.assertNotIn("not fenced — sandbox is off", row)

    def test_each_new_row_fits_a_panel_row(self):
        # Seventy cells, what a panel row holds at 80 columns.
        for row in (OFF_ROW, ADD_ROW):
            self.assertLessEqual(len(row), 70, row)

    def test_a_state_nobody_can_name_is_not_called_fenced_or_the_setting(self):
        from yvsai.commands import screen as screen_cmd

        line = screen_cmd._state_line("")
        self.assertNotRegex(line, r"^fenced\b")
        self.assertNotIn("sandbox", line)


class WhatTheModelIsTold(_Words):
    """The sandbox's own line is silent with the setting off, so "the sandbox's
    lists" would name lists the model was never shown."""

    def setUp(self):
        super().setUp()
        from tests import test_screen_in_prompt as prompt
        from yvsai.tools.registry import registry

        prompt.kit(self)
        registry.unpark(["screen_look"])

    def line(self) -> str:
        from yvsai.core.session import _screen_line

        return _screen_line()

    def test_fenced_with_the_setting_off_names_what_a_program_reaches(self):
        from yvsai.core.session import _sandbox_line

        self.machine("fenced")
        self.assertEqual(_sandbox_line(), "")
        line = self.line()
        self.assertTrue(line.startswith("Private screen: fenced"), line)
        self.assertNotIn("the sandbox's lists", line)
        for said in (
            "the working folder",
            "sandbox_write",
            "sandbox_read",
            "/usr",
            "/etc",
            "home directory",
            "/set sandbox_read",
            "cannot open the user's own display",
        ):
            self.assertIn(said, line)
        self.assertTrue(line.endswith("\n"))
        self.assertEqual(line.count("\n"), 1)

    def test_not_sealed_with_the_setting_off_names_it_too(self):
        self.machine("unsealed")
        line = self.line()
        self.assertTrue(line.startswith("Private screen: not sealed."), line)
        self.assertIn("the working folder", line)
        self.assertIn("/set sandbox_read", line)
        self.assertIn("could open the user's own display", line)

    def test_not_fenced_is_the_sentence_it_was(self):
        from yvsai.core.session import _SCREEN_LINES

        self.machine("no_namespace")
        self.assertEqual(self.line(), _SCREEN_LINES["no_namespace"])

    def test_with_the_setting_on_the_line_is_byte_for_byte_what_it_was(self):
        from yvsai.core.session import _SCREEN_LINES

        self.machine("fenced", "workspace")
        self.assertEqual(self.line(), _SCREEN_LINES["fenced"])
        self.assertIn("the sandbox's lists", self.line())

    def test_the_line_names_no_path_that_moves_and_no_running_screen(self):
        self.machine("fenced")
        line = self.line()
        self.assertNotIn(str(self.work), line)
        self.assertNotIn(str(paths.home()), line)
        for word in ("running", "started", "stopped", "is up"):
            self.assertNotIn(word, line.lower())

    def test_no_table_keeps_a_word_for_the_setting(self):
        from yvsai.commands import screen as screen_cmd
        from yvsai.core import session

        for table in (
            session._SCREEN_WORDS,
            session._SCREEN_LINES,
            screen_cmd._WORD,
            private._STATE_WORD,
        ):
            self.assertNotIn("off", table)


def _unstamped(note: str) -> str:
    import re

    note = re.sub(r"_[0-9a-f]{4,}", "_N", note)
    return re.sub(r' at="[^"]*"', "", note)


DIED = (
    "error: the program exited with code 134 before any window appeared "
    '— log: /x/logs/7.log — last line: "terminate called"'
)


class AProgramThatDiedAtOnce(_Words):
    """The one sentence under a program that exited before any window on a
    screen whose files are fenced: what the screen reads, and the two commands
    that change it."""

    def test_the_shape_is_this_programs_own_sentence_at_the_head(self):
        self.assertTrue(harness.died_on_screen(DIED))
        for other in (
            "",
            'started on the private screen (pid 19): window "x" is up.',
            "the program exited with code 0 before any window appeared",
            "BLOCKED: the private screen is not fully fenced",
            "error: exit 134\nthe program exited with code 134 before any",
            "the log says: error: the program exited with code 1 before",
        ):
            self.assertFalse(harness.died_on_screen(other), other)

    def test_the_note_says_what_the_screen_reads_and_the_two_commands(self):
        note = harness.screen_fence_note()
        for said in (
            "the working folder",
            "sandbox_read",
            "programs and libraries",
            "/set sandbox_read <folder>",
            "/screen private off",
        ):
            self.assertIn(said, note)
        self.assertNotIn("/usr", note)
        self.assertNotIn("/etc", note)
        for cause in ("refused", "because", "blocked"):
            self.assertNotIn(cause, note.lower())

    def test_a_child_is_told_what_it_can_do_about_it(self):
        """A subagent's screen is its own, and nobody types at a child: "the
        user types …, then /screen private off" names a user it cannot reach
        and a command that acts on the terminal's screen."""
        note = harness.screen_fence_note(child=True)
        for said in ("the working folder", "sandbox_read", "your report"):
            self.assertIn(said, note)
        for not_its in ("/screen private off", "the user types"):
            self.assertNotIn(not_its, note)
        self.assertNotEqual(
            _unstamped(note), _unstamped(harness.screen_fence_note())
        )

    def test_a_childs_own_loop_says_the_childs_sentence(self):
        from yvsai.core.session import Session

        running = SimpleNamespace(
            alive=True, ending=False, state="fenced", launch=1
        )
        with mock.patch.object(private, "_current", running):
            said = Session._screen_fence_note(SimpleNamespace(_is_child=True))
        self.assertEqual(
            _unstamped(said), _unstamped(harness.screen_fence_note(child=True))
        )

    def said(self, state: str, launch: int = 1) -> str:
        from yvsai.core.session import Session

        running = SimpleNamespace(
            alive=True, ending=False, state=state, launch=launch
        )
        with mock.patch.object(private, "_current", running):
            return Session._screen_fence_note(SimpleNamespace())

    def test_it_is_said_once_for_each_screen_started(self):
        self.assertTrue(self.said("fenced", 1))
        self.assertEqual(self.said("fenced", 1), "")
        self.assertTrue(self.said("fenced", 2))
        self.assertEqual(self.said("fenced", 2), "")

    def test_a_new_conversation_is_told_again(self):
        self.assertTrue(self.said("fenced", 1))
        consent.reset()
        self.assertTrue(self.said("fenced", 1))

    def test_it_is_said_where_the_files_are_fenced_and_nowhere_else(self):
        self.assertTrue(self.said("unsealed"))
        consent.reset()
        self.assertEqual(self.said("no_namespace"), "")

    def test_with_no_screen_running_nothing_is_said(self):
        from yvsai.core.session import Session

        self.machine("fenced")
        self.assertEqual(Session._screen_fence_note(SimpleNamespace()), "")


class TheNoteUnderARealResult(unittest.TestCase):
    def setUp(self):
        from tests import test_screen_in_prompt as prompting
        from tests import test_screen_notes as notes
        from yvsai.tools import permissions

        self.notes, self.prompting = notes, prompting
        notes.keep_agreements(self)
        notes.keep_hooks(self)
        notes.local(self)
        self.addCleanup(consent.reset)
        consent.reset()
        for name in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr,
                permissions.approvals,
                name,
                getattr(permissions.approvals, name),
            )
        permissions.approvals.session_yolo = True
        permissions.approvals.session_mode = "yolo"
        prompting.kit(self, defer=1000, park=False)

    def results(self, answers, state: str = "fenced") -> list[str]:
        """What `screen_open` answered, as the next request carried it: one
        call for each of `answers`, all in one round."""
        from yvsai.tools.registry import registry

        left = list(answers)
        registry.add_tool(
            self.notes._Probe("screen_open", lambda: left.pop(0))
        )
        running = SimpleNamespace(
            alive=True, ending=False, state=state, launch=1
        )
        p = mock.patch.object(private, "_current", running)
        p.start()
        self.addCleanup(p.stop)
        calls = [
            self.prompting._call(i, "screen_open", {"command": f"prog{i}"})
            for i in range(1, len(answers) + 1)
        ]
        low = self.prompting.LOW
        _s, reqs = self.prompting.run_send(self, [(low, calls), (low, None)])
        return self.notes.tool_texts(reqs[1][0], "screen_open")

    def test_it_rides_under_the_result_and_outside_its_envelope(self):
        import re

        (out,) = self.results([DIED])
        self.assertIn("before any window appeared", out)
        self.assertIn('kind="screen"', out)
        self.assertIn("/set sandbox_read <folder>", out)
        closes = [m.end() for m in re.finditer(r"</[a-z_]+_[0-9a-f]+>", out)]
        said = out.index("before any window appeared")
        note = out.index('kind="screen"')
        self.assertTrue(
            any(said < c < note for c in closes), "inside the tool's envelope"
        )

    def test_a_second_program_dying_on_that_screen_is_not_told_again(self):
        first, second = self.results([DIED, DIED])
        self.assertIn('kind="screen"', first)
        self.assertNotIn('kind="screen"', second)

    def test_a_launcher_that_exited_zero_is_told_nothing(self):
        (out,) = self.results(
            ["the program exited with code 0 before any window appeared"]
        )
        self.assertNotIn('kind="screen"', out)

    def test_a_program_that_started_is_told_nothing(self):
        (out,) = self.results(
            ['started on the private screen (pid 7): window "x" is up.']
        )
        self.assertNotIn('kind="screen"', out)

    def test_on_a_screen_with_no_fence_nothing_is_said(self):
        (out,) = self.results([DIED], state="no_namespace")
        self.assertNotIn('kind="screen"', out)


class TheSettingsHelpSaysSo(unittest.TestCase):
    def test_sandbox_and_its_three_lists_name_the_private_screen(self):
        from yvsai.core.params import ALL

        for name in (
            "sandbox",
            "sandbox_read",
            "sandbox_write",
            "sandbox_hide",
        ):
            with self.subTest(name):
                self.assertIn("private screen", ALL[name].help)


def setUpModule():  # noqa: N802
    replhooks.pristine()

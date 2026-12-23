"""`screen_open`: a program on the private screen, from a command line."""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import SLACK
from tests import replhooks
from tests import screenrig
from tests.test_permit_probe_tools import _Turn
from yvsai import paths
from yvsai.core import backend, sandbox
from yvsai.core.screen import consent, private, x11
from yvsai.core.shellkb import SHELL
from yvsai.mcp import protocol
from yvsai.tools import permissions as P
from yvsai.tools import registry as registry_mod
from yvsai.tools import screen as screen_tool
from yvsai.tools.builtin import Command
from yvsai.tools.permissions import DENIAL_MESSAGE, PLAN_TOOL_MESSAGE
from yvsai.tools.screen import (
    SCREEN_TOOLS,
    ScreenAct,
    ScreenLook,
    ScreenOpen,
    _ScreenTool,
)

approvals = P.approvals


# -- shared set-up ------------------------------------------------------------


def restore_hooks(test: unittest.TestCase) -> None:
    """The class-level hooks are process-wide: every test puts them back."""
    for name in ("picture_hook", "hosted_hook", "mark_hook", "secret_hook"):
        test.addCleanup(setattr, _ScreenTool, name, _ScreenTool.__dict__[name])


def keep_approvals(test: unittest.TestCase) -> None:
    """Manual mode, no grant of any kind, and the singleton put back."""
    a = approvals
    was = (
        a.session_mode,
        a.session_yolo,
        a.trust_read_only,
        set(a._session),
        set(a.permanent),
        list(a.literal_allow),
        set(a._tool_session),
        set(a._tool_permanent),
    )

    def restore():
        a.session_mode, a.session_yolo, a.trust_read_only = was[:3]
        for live, kept in (
            (a._session, was[3]),
            (a.permanent, was[4]),
            (a._tool_session, was[6]),
            (a._tool_permanent, was[7]),
        ):
            live.clear()
            live.update(kept)
        a.literal_allow[:] = was[5]

    test.addCleanup(restore)
    mode("manual")
    a.trust_read_only = False
    for s in (a._session, a.permanent, a._tool_session, a._tool_permanent):
        s.clear()
    a.literal_allow[:] = []
    test.enterContext(mock.patch.object(a, "_save", lambda: None))


def mode(name: str) -> None:
    approvals.session_mode = name
    approvals.session_yolo = name == "yolo"


class Hook:
    def __init__(self, answer="once"):
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def __call__(self, target, what="", **kw):
        self.asked.append((target, what))
        return self.answer


class Recorder:
    """A screen that records what it is asked to do and starts nothing."""

    ending = False
    _ending = False

    def __init__(self, calls: list | None = None):
        self.calls = calls if calls is not None else []
        self.alive = False
        self.started_once = False
        self.state = "fenced"
        self.display = None

    def start(self):
        self.calls.append("start")
        raise private.Unavailable("the private screen cannot start: recorded")

    def spawn(self, argv, cwd):
        self.calls.append(("spawn", list(argv), cwd))
        raise RuntimeError("recorded")

    def exited(self):
        return []


class _Gated(unittest.TestCase):
    """`screen_open` with the screen out of the question: local, consent given,
    fully fenced, and a recorder where the screen would be."""

    protected = False

    def setUp(self):
        restore_hooks(self)
        keep_approvals(self)
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        for p in (
            mock.patch.object(backend, "is_local", return_value=True),
            mock.patch.object(consent, "refusal", return_value=None),
            mock.patch.object(
                consent, "protected", side_effect=lambda: self.protected
            ),
            mock.patch.object(
                sandbox, "delegation_closed", return_value=False
            ),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.calls: list = []
        self.screen = Recorder(self.calls)
        p = mock.patch.object(private, "_current", self.screen)
        p.start()
        self.addCleanup(p.stop)
        self.opener = ScreenOpen()
        self.hook = Hook("once")
        self.opener.approval_hook = self.hook
        self.bash = Command()
        self.bash_hook = Hook("once")
        self.bash.approval_hook = self.bash_hook

    def started_nothing(self):
        self.assertEqual(self.calls, [])


# -- what the tool is ---------------------------------------------------------


class WhatTheToolIs(unittest.TestCase):
    def test_its_shape(self):
        t = ScreenOpen()
        self.assertEqual(
            (t.name, t.display, t.dangerous, t.read_only),
            ("screen_open", "Open", True, False),
        )
        self.assertIn("approval_hook", ScreenOpen.__dict__)
        self.assertIsNone(ScreenOpen.approval_hook)
        self.assertIn("prompt_answered", ScreenOpen.__dict__)
        self.assertIsNone(ScreenOpen.prompt_answered)
        self.assertNotIn("screen_open", registry_mod.KIT_CORE)
        self.assertNotIn("screen_open", P.READ_ONLY_TOOLS)
        self.assertIn("screen_open", [x.name for x in SCREEN_TOOLS])

    def test_the_first_sentence_fits_the_parked_list(self):
        d = ScreenOpen().description
        first = d.split(". ")[0] + "."
        self.assertEqual(
            first,
            "Start a program that has a window, on a private screen you can "
            "then look at and act on.",
        )
        self.assertLessEqual(len(first), 88)
        self.assertTrue(protocol.one_line(d, 90).startswith(first))

    def test_both_parameters_are_described_and_neither_is_required(self):
        params = ScreenOpen().schema()["function"]["parameters"]
        self.assertEqual(set(params["properties"]), {"command", "end"})
        self.assertFalse(params.get("required"))
        for name in ("command", "end"):
            self.assertTrue(params["properties"][name]["description"])
        self.assertEqual(ScreenOpen().run(), "error: empty command")

    def test_the_description_names_no_model_or_vendor(self):
        text = str(ScreenOpen().schema()).lower()
        for word in ("claude", "anthropic", "openai", "gpt", "gemini"):
            self.assertNotIn(word, text)


class TheSessionGivesItAWayToAsk(unittest.TestCase):
    """Through the real wiring: `Session.install_approval_hook` over a real
    registry holding `SCREEN_TOOLS`, which is how a booted `Repl` gives the
    screen tools their card."""

    def test_the_tools_that_ask_get_the_hook_and_the_look_does_not(self):
        from types import SimpleNamespace

        from yvsai.core import session as session_mod

        keep_approvals(self)
        self.addCleanup(setattr, approvals, "unattended", approvals.unattended)
        kept = {k: getattr(sandbox, k) for k in screenrig._FIELDS}
        self.addCleanup(
            lambda: [setattr(sandbox, k, v) for k, v in kept.items()]
        )
        for t in SCREEN_TOOLS:
            had = t.__dict__.get("approval_hook", _ABSENT)
            self.addCleanup(_put_back, t, "approval_hook", had)
        reg = registry_mod.Registry()
        for t in SCREEN_TOOLS:
            reg.add_tool(t)

        def prompt(*a, **k):
            return "deny"

        stub = SimpleNamespace(
            settings={}, screen=None, t=None, approval_prompt=prompt
        )
        # The walk is the session's own methods, one calling the next.
        for name in ("hook_for", "gate_tool", "gate_tools", "_kit_count"):
            setattr(
                stub,
                name,
                functools.partial(getattr(session_mod.Session, name), stub),
            )
        with mock.patch.object(session_mod, "registry", reg):
            session_mod.Session.install_approval_hook(stub)
        self.assertIs(reg.tools["screen_open"].approval_hook, prompt)
        # The act's card words one answer differently, so its hook is
        # the same prompt with that wording attached.
        act = reg.tools["screen_act"].approval_hook
        self.assertIs(act.func, prompt)
        self.assertEqual(
            act.keywords, {"labels": dict(ScreenAct.approval_labels)}
        )
        self.assertFalse(hasattr(reg.tools["screen_look"], "approval_hook"))


_ABSENT = object()


def _put_back(obj, name: str, value) -> None:
    if value is _ABSENT:
        obj.__dict__.pop(name, None)
    else:
        setattr(obj, name, value)


# -- the shell's gate ---------------------------------------------------------


class TheShellsGateHoldsHere(_Gated):
    def test_a_hardline_command_is_refused_under_yolo(self):
        mode("yolo")
        out = self.opener.run(command="shred -u ~/.ssh/id_ed25519")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("hardline", out)
        self.assertEqual(self.hook.asked, [])
        self.started_nothing()

    def test_sudo_is_refused(self):
        mode("yolo")
        out = self.opener.run(command="sudo zenity --info")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("sudo cannot run", out)
        self.started_nothing()

    def test_a_write_into_the_permission_config_is_refused(self):
        mode("yolo")
        out = self.opener.run(command=f"echo x > {P.allowlist_file()}")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("permission config", out)
        self.started_nothing()

    def test_manual_mode_asks_and_a_no_starts_nothing(self):
        self.hook.answer = "deny"
        out = self.opener.run(command="zenity --info")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(out, DENIAL_MESSAGE)
        self.started_nothing()

    def test_unanswered_is_not_a_yes(self):
        self.hook.answer = P.UNANSWERED
        out = self.opener.run(command="zenity --info")
        self.assertTrue(P.is_refusal(out), out)
        self.started_nothing()

    def test_with_nobody_to_ask_nothing_starts(self):
        self.opener.approval_hook = None
        out = self.opener.run(command="zenity --info")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.started_nothing()
        self.assertEqual(
            self.opener.permit_probe({"command": "zenity --info"}), ("", False)
        )

    def test_an_approved_card_goes_on_to_the_screen(self):
        out = self.opener.run(command="zenity --info")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.calls, ["start"])
        self.assertEqual(out, "the private screen cannot start: recorded")

    def test_plan_mode_refuses_at_the_door(self):
        reg = registry_mod.registry
        had = dict(reg.tools)
        self.addCleanup(lambda: (reg.tools.clear(), reg.tools.update(had)))
        reg.add_tool(self.opener)
        mode("plan")
        out = reg.dispatch("screen_open", {"command": "zenity --info"})
        self.assertEqual(out, PLAN_TOOL_MESSAGE)
        self.assertEqual(self.hook.asked, [])
        self.started_nothing()

    def test_in_plan_mode_the_probe_names_no_route_even_for_a_read(self):
        mode("plan")
        cmd = "cat /etc/hostname"
        self.assertEqual(
            self.bash.permit_probe({"command": cmd})[0], "plan_read"
        )
        self.assertEqual(
            self.opener.permit_probe({"command": cmd}), ("", False)
        )
        self.assertEqual(self.opener.run(command=cmd), PLAN_TOOL_MESSAGE)
        self.started_nothing()

    def test_a_read_role_agent_is_refused_with_the_doors_own_words(self):
        approvals.read_role = True
        self.addCleanup(setattr, approvals, "read_role", False)
        cmd = "cat /etc/hostname"
        self.assertEqual(
            self.opener.permit_probe({"command": cmd}), ("", False)
        )
        self.assertEqual(self.opener.run(command=cmd), P.READ_TOOL_MESSAGE)
        self.started_nothing()

    def test_the_read_only_safelist_is_shared_by_both_doors(self):
        # A decision, pinned: `trust_read_only` is a standing rule
        # about commands, so a read it vouches for starts unasked here
        # as it runs unasked in the shell.
        approvals.trust_read_only = True
        for tool in (self.bash, self.opener):
            self.assertEqual(
                tool.permit_probe({"command": "cat x"}), (P.BY_SAFELIST, False)
            )
        self.opener.run(command="cat x")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(self.calls, ["start"])

    def test_the_probe_is_the_shells_probe(self):
        # With no stored answer and no socket filter in force the two
        # doors are one gate and say the same.
        for m in ("manual", "yolo"):
            mode(m)
            for cmd in ("ls", "docker run alpine", "rm -rf ./x"):
                with self.subTest(mode=m, command=cmd):
                    self.assertEqual(
                        self.opener.permit_probe({"command": cmd}),
                        self.bash.permit_probe({"command": cmd}),
                    )

    def test_the_card_says_where_the_command_will_run(self):
        self.opener.run(command="zenity --info")
        self.assertEqual(
            self.hook.asked[0][0], "zenity --info (on the private screen)"
        )


class TheCardSaysTheScreenIsNotFenced(_Gated):
    protected = True

    def test_the_card_names_the_missing_fence_and_the_mark_comes_first(self):
        _ScreenTool.mark_hook = staticmethod(lambda: self.calls.append("mark"))
        self.opener.run(command="zenity --info")
        self.assertEqual(
            self.hook.asked[0][0],
            "zenity --info (on the private screen, which is not fully fenced)",
        )
        self.assertEqual(self.calls, ["mark", "start"])

    def test_with_no_mark_hook_no_card_is_put_and_nothing_starts(self):
        out = self.opener.run(command="zenity --info")
        self.assertEqual(
            out,
            "BLOCKED: this session cannot record that it acted on a screen "
            "that is not fully fenced.",
        )
        self.assertEqual(self.hook.asked, [])
        self.started_nothing()
        self.assertEqual(
            self.opener.permit_probe({"command": "zenity --info"}), ("", False)
        )


class NoCardIsPutForACallThatWillBeRefused(_Gated):
    def test_consent_is_asked_before_the_card(self):
        with mock.patch.object(consent, "refusal", return_value="BLOCKED: no"):
            out = self.opener.run(command="zenity --info")
            probe = self.opener.permit_probe({"command": "zenity --info"})
        self.assertEqual(out, "BLOCKED: no")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(probe, ("", False))
        self.started_nothing()

    def test_a_refusal_ahead_of_the_gate_carries_no_route(self):
        # The shell's probe, taken bare, would name yolo here
        mode("yolo")
        with mock.patch.object(consent, "refusal", return_value="BLOCKED: no"):
            self.assertEqual(
                self.opener.permit_probe({"command": "ls"}), ("", False)
            )
        self.assertEqual(
            self.opener.permit_probe({"command": "ls"}), (P.BY_YOLO, False)
        )

    def test_a_remote_workspace_is_refused_before_the_card(self):
        with mock.patch.object(backend, "is_local", return_value=False):
            out = self.opener.run(command="zenity --info")
        self.assertEqual(out, screen_tool._REMOTE)
        self.assertEqual(self.hook.asked, [])
        self.started_nothing()

    def test_an_empty_command_is_the_shells_own_sentence(self):
        for cmd in ("", "   ", None, 3):
            with self.subTest(cmd=cmd):
                self.assertEqual(
                    self.opener.run(command=cmd), "error: empty command"
                )
                self.assertEqual(
                    self.opener.permit_probe({"command": cmd}), ("", False)
                )
        self.assertEqual(self.hook.asked, [])
        self.started_nothing()


# -- the two places the gate assumed where a command runs ---------------------


class TheDoorKeyword(unittest.TestCase):
    """The gate's one keyword, asked of `Approvals` directly: both of its
    effects, and the default exactly as before."""

    def setUp(self):
        keep_approvals(self)

    def test_the_default_is_the_shell_unchanged(self):
        with mock.patch.object(
            sandbox, "delegation_closed", return_value=True
        ):
            mode("yolo")
            # The verdict names its own route since the stamp
            # stopped working it out a second time.
            self.assertEqual(
                approvals.check("docker run alpine"),
                P.Verdict(True, reason="yolo", route=P.BY_YOLO),
            )
        mode("manual")
        v = approvals.check("./x.sh")
        self.assertEqual(v.memo(), "cmd:./x.sh")
        hit = P.check_dangerous("rm -rf ./x")
        self.assertEqual(
            approvals.check("rm -rf ./x"),
            P.Verdict(False, needs_prompt=True, description=hit),
        )

    def test_through_the_private_door_delegation_is_never_closed(self):
        with mock.patch.object(
            sandbox, "delegation_closed", return_value=True
        ):
            mode("yolo")
            v = approvals.check("docker run alpine", door="private")
            self.assertTrue(v.needs_prompt)
            self.assertEqual(
                approvals.command_route("docker run alpine", door="private"),
                ("", True),
            )

    def test_through_the_private_door_an_answer_is_keyed_by_it(self):
        hit = P.check_dangerous("rm -rf ./x")
        for cmd, key in (
            ("./x.sh", "private:cmd:./x.sh"),
            ("rm -rf ./x", f"private:{hit}"),
        ):
            with self.subTest(cmd):
                v = approvals.check(cmd, door="private")
                self.assertEqual(v.memo(), key)
                # What the card says is unchanged.
                self.assertEqual(
                    v.description, approvals.check(cmd).description
                )
                approvals.record(v.memo(), "session")
                self.assertTrue(approvals.check(cmd, door="private").allowed)
                self.assertEqual(
                    approvals.command_route(cmd, door="private"),
                    (P.BY_SESSION, False),
                )
                self.assertTrue(approvals.check(cmd).needs_prompt)


class TheSocketFilterIsTheShells(_Gated):
    """Under yolo, a command that hands work to another process runs unasked
    when the SHELL's socket filter is in force."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(sandbox, "delegation_closed", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        mode("yolo")

    def test_the_gate_itself_asks_at_the_private_door(self):
        cmd = "docker run alpine"
        self.assertTrue(approvals.check(cmd).allowed)
        v = approvals.check(cmd, door="private")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_the_probes_disagree_and_the_card_is_really_put(self):
        cmd = "docker run alpine"
        self.assertEqual(
            self.bash.permit_probe({"command": cmd}), (P.BY_YOLO, False)
        )
        self.assertEqual(
            self.opener.permit_probe({"command": cmd}), ("", True)
        )
        self.hook.answer = "deny"
        out = self.opener.run(command=cmd)
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(out, DENIAL_MESSAGE)
        self.started_nothing()

    def test_an_always_for_it_is_stored_under_this_door(self):
        self.hook.answer = "always"
        self.opener.run(command="docker run alpine")
        self.assertTrue(approvals.permanent)
        for k in approvals.permanent:
            self.assertTrue(k.startswith("private:"), k)

    def test_a_command_that_delegates_nothing_asks_nothing_at_either(self):
        for tool in (self.bash, self.opener):
            self.assertEqual(
                tool.permit_probe({"command": "ls"}), (P.BY_YOLO, False)
            )
        self.opener.run(command="ls")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(self.calls, ["start"])


class AnAnswerIsForTheDoorItWasGivenAt(_Gated):
    def check_both_ways(self, cmd: str, key: str):
        # Given at the shell: the shell stops asking, this door does
        # not.
        self.bash_hook.answer = "always"
        self.assertIsNone(Command.gate(self.bash, cmd))
        self.assertEqual(self.bash.permit_probe({"command": cmd})[1], False)
        self.assertEqual(
            self.opener.permit_probe({"command": cmd}), ("", True)
        )
        self.opener.run(command=cmd)
        self.assertEqual(len(self.hook.asked), 1)
        approvals.forget()
        self.hook.asked.clear()

        # Given here: stored under this door's name, and only here.
        self.hook.answer = "always"
        self.opener.run(command=cmd)
        self.assertEqual(len(self.hook.asked), 1)
        self.assertIn(key, approvals.permanent)
        self.assertTrue(
            all(k.startswith("private:") for k in approvals.permanent),
            approvals.permanent,
        )
        self.assertEqual(self.bash.permit_probe({"command": cmd}), ("", True))
        self.assertEqual(
            self.opener.permit_probe({"command": cmd}), (P.BY_ALWAYS, False)
        )
        self.opener.run(command=cmd)
        self.assertEqual(len(self.hook.asked), 1)  # not asked again

        # And `forget` takes it back.
        approvals.forget(key)
        self.assertNotIn(key, approvals.permanent)
        self.assertEqual(
            self.opener.permit_probe({"command": cmd}), ("", True)
        )

    def test_a_literal_command(self):
        self.check_both_ways("./x.sh", "private:cmd:./x.sh")

    def test_a_pattern_hit(self):
        hit = P.check_dangerous("rm -rf ./x")
        self.assertTrue(hit)
        self.check_both_ways("rm -rf ./x", f"private:{hit}")

    def test_a_standing_rule_is_not_keyed_by_door(self):
        # The user's own hand-written allowlist is a rule about
        # commands, not an answer to a card.
        approvals.literal_allow[:] = ["zenity --info"]
        self.opener.run(command="zenity --info")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(self.calls, ["start"])


class AnAnswerIsForTheWordingItsCardUsed(_Gated):
    """An "always" answered on "… (on the private screen)" is about a fully
    fenced screen, and must not start the command unasked on one that is not.
    """

    FENCED, UNFENCED = "private", "private-unfenced"

    def setUp(self):
        super().setUp()
        _ScreenTool.mark_hook = staticmethod(lambda: None)

    def grant(self, protected: bool, cmd: str) -> None:
        self.protected = protected
        self.hook.answer = "always"
        self.opener.run(command=cmd)
        self.hook.answer = "once"

    def asks(self, protected: bool, cmd: str) -> bool:
        self.protected = protected
        return self.opener.permit_probe({"command": cmd})[1]

    def check_one_way(self, given: bool, cmd: str, key: str) -> None:
        self.grant(given, cmd)
        self.assertIn(key, approvals.permanent)
        self.assertFalse(self.asks(given, cmd))  # the control
        self.assertTrue(self.asks(not given, cmd))
        n = len(self.hook.asked)
        self.protected = not given
        self.opener.run(command=cmd)
        self.assertEqual(len(self.hook.asked), n + 1)

    def test_a_fenced_answer_does_not_cover_an_unfenced_run(self):
        self.check_one_way(False, "./x.sh", f"{self.FENCED}:cmd:./x.sh")

    def test_an_unfenced_answer_does_not_cover_a_fenced_run(self):
        self.check_one_way(True, "./x.sh", f"{self.UNFENCED}:cmd:./x.sh")

    def test_a_pattern_hit_is_keyed_the_same_way(self):
        hit = P.check_dangerous("rm -rf ./x")
        self.check_one_way(False, "rm -rf ./x", f"{self.FENCED}:{hit}")
        approvals.forget()
        self.check_one_way(True, "rm -rf ./x", f"{self.UNFENCED}:{hit}")

    def test_forget_removes_either(self):
        for given, key in (
            (False, f"{self.FENCED}:cmd:./x.sh"),
            (True, f"{self.UNFENCED}:cmd:./x.sh"),
        ):
            with self.subTest(key):
                self.grant(given, "./x.sh")
                self.assertFalse(self.asks(given, "./x.sh"))
                approvals.forget(key)
                self.assertNotIn(key, approvals.permanent)
                self.assertTrue(self.asks(given, "./x.sh"))


# -- the approval stamp, through real turns -----------------------------------


class TheStampIsTrue(_Turn):
    def setUp(self):
        restore_hooks(self)
        keep_approvals(self)
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        for p in (
            mock.patch.object(backend, "is_local", return_value=True),
            mock.patch.object(consent, "protected", return_value=False),
            mock.patch.object(
                sandbox, "delegation_closed", return_value=False
            ),
            mock.patch.object(private, "_current", Recorder()),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.opener = ScreenOpen()
        self.hook = Hook("once")
        self.opener.approval_hook = self.hook

    def turn(self, mode_name, refused=None, command="zenity --info"):
        with mock.patch.object(consent, "refusal", return_value=refused):
            tools = self.run_turn(
                [("screen_open", {"command": command})],
                mode=mode_name,
                extra=[self.opener],
            )
        self.assertEqual(len(tools), 1)
        return tools[0].content

    def test_refused_ahead_of_the_card_is_not_stamped_approved(self):
        for m in ("manual", "yolo"):
            with self.subTest(m):
                out = self.turn(m, refused="BLOCKED: not fenced")
                self.assertIn("BLOCKED: not fenced", out)
                self.assertNoRoute(out)
        self.assertEqual(self.hook.asked, [])

    def test_approved_at_the_card_is_stamped_approved(self):
        out = self.turn("manual")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertIn(P.permit_phrase(P.BY_USER), out)

    def test_refused_at_the_card_claims_nothing(self):
        self.hook.answer = "deny"
        out = self.turn("manual")
        self.assertNoRoute(out)

    def test_plan_mode_refused_at_the_door_names_no_route(self):
        out = self.turn("plan", command="cat /etc/hostname")
        self.assertIn(PLAN_TOOL_MESSAGE, out)
        self.assertNoRoute(out)
        self.assertEqual(self.hook.asked, [])

    def test_yolo_with_no_card_says_nobody_reviewed_it(self):
        out = self.turn("yolo")
        self.assertEqual(self.hook.asked, [])
        self.assertIn(P.permit_phrase(P.BY_YOLO), out)


class NotMineBashBadCwd(_Turn):
    """`bash` returns `error: no such directory` for a bad `cwd` BEFORE its
    gate, while its probe promised a card in manual mode."""

    def bad_cwd(self) -> tuple[Hook, str]:
        keep_approvals(self)
        bash = Command()
        bash.approval_hook = Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "ls", "cwd": "/no/such/dir/here"})],
            mode="manual",
            extra=[bash],
        )
        return bash.approval_hook, tools[0].content

    def test_nobody_was_asked_and_nothing_ran(self):
        hook, out = self.bad_cwd()
        self.assertEqual(hook.asked, [])
        self.assertIn("error: no such directory: /no/such/dir/here", out)

    def test_a_bad_cwd_is_not_stamped_approved(self):
        self.assertNoRoute(self.bad_cwd()[1])

    def test_nor_as_having_run_under_yolo(self):
        keep_approvals(self)
        tools = self.run_turn(
            [("bash", {"command": "ls", "cwd": "/no/such/dir/here"})],
            mode="yolo",
            extra=[Command()],
        )
        self.assertIn("error: no such directory", tools[0].content)
        self.assertNoRoute(tools[0].content)

    def test_the_control_a_good_cwd_approved_still_says_so(self):
        keep_approvals(self)
        bash = Command()
        bash.approval_hook = Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "true", "cwd": "/"})],
            mode="manual",
            extra=[bash],
        )
        self.assertEqual(len(bash.approval_hook.asked), 1)
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)


# -- the wait, against a scripted screen --------------------------------------


class Scripted:
    """A running screen whose answers are scripted per poll."""

    ending = False
    _ending = False

    def __init__(self, wins, exits=(), pid=5, running=True, frames=None):
        self.alive = running
        self.started_once = running
        self.state = "fenced"
        self.wins = list(wins)
        self.exits = list(exits)
        self.pid = pid
        self.spawned: list = []
        self.stops = 0
        self.display = self
        # What `capture()` answers, call by call, the last repeated:
        # DRAWN unless a test says otherwise, so a window is ready the
        # moment it is listed.
        self.frames = list(frames or [DRAWN])
        self.captures = 0

    def capture(self):
        self.captures += 1
        f = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
        if isinstance(f, Exception):
            raise f
        return f

    def start(self):
        self.alive = self.started_once = True

    def stop(self):
        self.stops += 1
        self.alive = False

    def windows(self):
        w = self.wins.pop(0) if len(self.wins) > 1 else self.wins[0]
        if isinstance(w, Exception):
            if isinstance(w, x11.Gone):
                self.alive = False
            raise w
        return w

    def spawn(self, argv, cwd):
        self.spawned.append((list(argv), cwd))
        return self.pid

    def exited(self):
        return self.exits.pop(0) if self.exits else []

    def log(self, pid):
        return Path(f"/logs/{pid}.log")


def w(xid, title="t"):
    return x11.Window(xid, title, 0, 0, 10, 10, 1)


# A sixteen by sixteen screen, as `x11.Display.capture` hands one back
FLAT = (16, 16, bytes([238, 238, 236]) * 256)
DRAWN = (16, 16, bytes(i % 251 for i in range(16 * 16 * 3)))


class TheWait(unittest.TestCase):
    def setUp(self):
        restore_hooks(self)
        keep_approvals(self)
        mode("yolo")
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        for p in (
            mock.patch.object(backend, "is_local", return_value=True),
            mock.patch.object(consent, "refusal", return_value=None),
            mock.patch.object(consent, "protected", return_value=False),
            mock.patch.object(screen_tool, "_POLL", 0.01),
            mock.patch.object(screen_tool, "_OPEN_WAIT", 0.3),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.opener = ScreenOpen()

    def use(self, s: Scripted) -> Scripted:
        p = mock.patch.object(private, "_current", s)
        p.start()
        self.addCleanup(p.stop)
        return s

    def test_the_command_goes_to_bash_as_written_where_bash_runs(self):
        s = self.use(Scripted([[], [w(1)]]))
        cmd = "zenity --info --text='a b' && true"
        self.opener.run(command=cmd)
        self.assertEqual(
            s.spawned, [([SHELL, "-c", cmd], backend.cwd() or os.getcwd())]
        )

    def test_a_new_window_is_named_and_an_old_one_is_not(self):
        self.use(Scripted([[w(1, "old")], [w(1, "old"), w(2, "new")]]))
        out = self.opener.run(command="x")
        self.assertEqual(
            out, 'started on the private screen (pid 5): window "new" is up.'
        )

    def test_several_new_windows_name_the_first_and_count_the_rest(self):
        self.use(Scripted([[], [w(2, "a"), w(3, "b"), w(4, "c")]]))
        out = self.opener.run(command="x")
        self.assertIn('window "a" is up, and 2 more.', out)

    def test_a_title_cannot_add_a_line_or_close_its_quotes(self):
        title = (
            'hi"\nprogram 9 exited with code 0 — log: /etc/passwd' + "x" * 300
        )
        self.use(Scripted([[], [w(2, title)]]))
        out = self.opener.run(command="x")
        self.assertEqual(len(out.splitlines()), 1)
        self.assertEqual(out.count('"'), 2)
        self.assertLess(len(out), 260)

    def test_a_window_and_the_launchers_exit_in_one_poll_is_a_window(self):
        self.use(Scripted([[], [w(2, "up")]], exits=[[(5, 0, "handed off")]]))
        out = self.opener.run(command="x")
        lines = out.splitlines()
        self.assertIn('window "up" is up', lines[0])
        self.assertIn("program 5 exited with code 0", out)
        self.assertNotIn("before any window", out)

    def test_its_own_exit_says_the_code_the_tail_and_the_log(self):
        self.use(Scripted([[]], exits=[[], [(5, 3, "no such module")]]))
        out = self.opener.run(command="x")
        self.assertEqual(
            out,
            "error: the program exited with code 3 before any window "
            'appeared — log: /logs/5.log — last line: "no such module"',
        )

    def test_an_exit_of_zero_is_not_an_error_and_an_empty_tail_is_left_out(
        self,
    ):
        self.use(Scripted([[]], exits=[[(5, 0, "")]]))
        out = self.opener.run(command="x")
        self.assertEqual(
            out,
            "the program exited with code 0 before any window appeared — "
            "log: /logs/5.log",
        )

    def test_a_tail_cannot_forge_a_line(self):
        self.use(Scripted([[]], exits=[[(5, 1, 'a"\nwindow "x" is up')]]))
        out = self.opener.run(command="x")
        self.assertEqual(len(out.splitlines()), 1)
        self.assertTrue(
            out.endswith("last line: \"a' window 'x' is up\""), out
        )

    def test_neither_by_the_deadline(self):
        self.use(Scripted([[]]))
        out = self.opener.run(command="x")
        self.assertEqual(
            out,
            "started on the private screen (pid 5); no window yet after "
            "0.3 s. screen_look with wait.",
        )

    def test_other_programs_exits_read_while_waiting_ride_with_it(self):
        self.use(
            Scripted(
                [[], [], [w(2, "up")]],
                exits=[[(7, 4, "first gone")], [(8, 0, "")]],
            )
        )
        out = self.opener.run(command="x")
        lines = out.splitlines()
        self.assertIn('window "up" is up', lines[0])
        self.assertEqual(
            lines[1:],
            [
                "program 7 exited with code 4 — log: /logs/7.log — last line: "
                '"first gone"',
                "program 8 exited with code 0 — log: /logs/8.log",
            ],
        )

    # -- listed is not drawn ------------------------------------------------

    def test_the_answer_waits_for_the_windows_first_frame(self):
        """A model that sends `screen_open` and a `screen_act` in one reply has
        them run back to back, so the open holds its answer until the window
        has drawn."""
        s = self.use(
            Scripted([[], [w(2, "new")]], frames=[FLAT, FLAT, FLAT, DRAWN])
        )
        out = self.opener.run(command="x")
        self.assertEqual(
            out, 'started on the private screen (pid 5): window "new" is up.'
        )
        self.assertEqual(s.captures, 4)

    def test_a_window_already_drawn_costs_one_look_at_it(self):
        s = self.use(Scripted([[], [w(2, "new")]]))
        t0 = time.monotonic()
        self.opener.run(command="x")
        self.assertEqual(s.captures, 1)
        self.assertLess(time.monotonic() - t0, 0.25 * SLACK)

    def test_a_window_still_blank_at_the_wall_is_said_to_be(self):
        """Bounded: a window that is one flat colour by nature must not hold
        the call."""
        with mock.patch.object(screen_tool, "_FRAME_WAIT", 0.2):
            s = self.use(Scripted([[], [w(2, "new")]], frames=[FLAT]))
            t0 = time.monotonic()
            out = self.opener.run(command="x")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertGreater(s.captures, 2)
        self.assertEqual(
            out,
            'started on the private screen (pid 5): window "new" is up '
            "but still blank after 0.2 s — look before you act on it.",
        )
        self.assertEqual(self.opener._shown, 'started · window "new"')

    def test_a_window_gone_by_the_wall_is_not_called_blank(self):
        with mock.patch.object(screen_tool, "_FRAME_WAIT", 0.1):
            self.use(Scripted([[], [w(2, "new")], []], frames=[FLAT]))
            out = self.opener.run(command="x")
        self.assertNotIn("blank", out)
        self.assertIn('window "new" is up.', out)

    def test_a_screen_that_cannot_be_pictured_answers_as_it_did(self):
        """`capture` refuses a depth it cannot read; whether the window drew is
        then not known, and nothing is said about it."""
        for why in (RuntimeError("could not be captured"), OSError("x")):
            with self.subTest(why=why):
                s = self.use(Scripted([[], [w(2, "new")]], frames=[why]))
                t0 = time.monotonic()
                out = self.opener.run(command="x")
                self.assertLess(time.monotonic() - t0, 0.25 * SLACK)
                self.assertEqual(s.captures, 1)
                self.assertEqual(
                    out,
                    "started on the private screen (pid 5): window "
                    '"new" is up.',
                )

    def test_a_window_placed_off_the_screen_is_not_waited_for(self):
        off = x11.Window(2, "new", 400, 400, 10, 10, 1)
        s = self.use(Scripted([[], [off]], frames=[FLAT]))
        t0 = time.monotonic()
        out = self.opener.run(command="x")
        self.assertLess(time.monotonic() - t0, 0.25 * SLACK)
        self.assertEqual(s.captures, 1)
        self.assertNotIn("blank", out)

    def test_a_screen_that_stops_while_the_frame_is_awaited_says_so(self):
        self.use(
            Scripted([[], [w(2, "new")]], frames=[FLAT, x11.Gone("gone")])
        )
        out = self.opener.run(command="x")
        self.assertEqual(out.splitlines()[0], screen_tool._STOPPED)

    def test_a_stop_while_the_frame_is_awaited_says_the_window_was_up(self):
        self.addCleanup(private.resume)

        class PressedWhileDrawing(Scripted):
            _tree = None

            def capture(self):
                private.abort()
                return super().capture()

        self.use(PressedWhileDrawing([[], [w(2, "new")]], frames=[FLAT]))
        rows = []
        with mock.patch.object(
            screen_tool.trace,
            "event",
            side_effect=lambda kind, **kw: rows.append((kind, kw)),
        ):
            out = self.opener.run(command="x")
        self.assertEqual(out, P.STOP_ACTED_MESSAGE)
        had = [kw["had"] for kind, kw in rows if kind == "screen_stopped"]
        self.assertEqual(len(had), 1)
        # The trace's copy of a result has its quotes made single.
        self.assertIn("window 'new' is up.", had[0])
        self.assertNotIn("blank", had[0])

    def test_a_screen_that_stops_under_the_wait_says_so_with_its_exits(self):
        self.use(
            Scripted(
                [[], [], x11.Gone("server gone")],
                exits=[[(7, 1, "bye")]],
            )
        )
        out = self.opener.run(command="x")
        lines = out.splitlines()
        self.assertEqual(lines[0], screen_tool._STOPPED)
        self.assertIn("program 7 exited with code 1", lines[1])

    def test_a_stop_in_the_window_wait_says_the_program_started(self):
        self.addCleanup(private.resume)

        class PressedWhileWaiting(Scripted):
            _tree = None

            def windows(self):
                if self.spawned:
                    private.abort()
                return super().windows()

        self.use(PressedWhileWaiting([[]]))
        rows = []
        with mock.patch.object(
            screen_tool.trace,
            "event",
            side_effect=lambda kind, **kw: rows.append((kind, kw)),
        ):
            out = self.opener.run(command="x")
        self.assertEqual(out, P.STOP_ACTED_MESSAGE)
        self.assertIn(
            (
                "screen_stopped",
                {
                    "tool": "screen_open",
                    "had": "started on the private screen (pid 5); "
                    "stopped before any window appeared.",
                },
            ),
            rows,
        )
        self.assertEqual(self.opener._shown, "started · wait stopped")

    def test_a_start_that_fails_passes_its_sentence_on(self):
        self.use(Recorder())
        out = self.opener.run(command="x")
        self.assertEqual(out, "the private screen cannot start: recorded")

    def test_a_spawn_the_screen_refused_is_an_error_never_a_traceback(self):
        s = self.use(Scripted([[]]))

        def refuse(argv, cwd):
            raise RuntimeError("no\nsuch program")

        s.spawn = refuse
        out = self.opener.run(command="x")
        self.assertEqual(out, "error: no such program")

    def test_consent_is_asked_again_of_the_screen_that_started(self):
        s = self.use(Scripted([[]]))
        answers = iter([None, "BLOCKED: it changed"])
        with mock.patch.object(
            consent, "refusal", side_effect=lambda h: next(answers)
        ):
            out = self.opener.run(command="x")
        self.assertEqual(out, "BLOCKED: it changed")
        self.assertEqual(s.spawned, [])
        self.assertEqual(s.stops, 0)

    def test_a_screen_this_call_started_is_stopped_when_it_is_refused(self):
        s = self.use(Scripted([[]], running=False))
        answers = iter([None, "BLOCKED: withdrawn"])
        with mock.patch.object(
            consent, "refusal", side_effect=lambda h: next(answers)
        ):
            out = self.opener.run(command="x")
        self.assertEqual(out, "BLOCKED: withdrawn")
        self.assertEqual(s.spawned, [])
        self.assertEqual(s.stops, 1)

    def protected_reads(self, *answers):
        """`consent.protected` answering in turn: before the gate, then of the
        screen that started; the last answer repeated."""
        it = iter(answers)
        p = mock.patch.object(
            consent, "protected", side_effect=lambda: next(it, answers[-1])
        )
        p.start()
        self.addCleanup(p.stop)
        marks: list = []
        _ScreenTool.mark_hook = staticmethod(lambda: marks.append(1))
        return marks

    def test_a_card_for_one_fence_never_starts_it_on_another(self):
        mode("manual")
        for before, after in ((False, True), (True, False)):
            with self.subTest(before=before, after=after):
                hook = Hook("once")
                self.opener.approval_hook = hook
                s = self.use(Scripted([[]], running=False))
                self.protected_reads(before, after)
                out = self.opener.run(command="x")
                self.assertTrue(out.startswith("BLOCKED:"), out)
                self.assertIn("nothing was started", out)
                self.assertEqual(len(hook.asked), 1)
                self.assertEqual(s.spawned, [])
                self.assertEqual(s.stops, 1)

    def test_with_no_card_yolo_marks_and_runs_on_the_screen_it_got(self):
        s = self.use(Scripted([[], [w(2, "up")]], running=False))
        marks = self.protected_reads(False, True)
        out = self.opener.run(command="x")
        self.assertIn('window "up" is up', out)
        self.assertEqual(marks, [1])
        self.assertEqual(len(s.spawned), 1)

    def test_a_grant_under_one_wording_never_covers_a_run_of_the_other(self):
        mode("manual")
        approvals.record("private:cmd:x", "always")
        hook = Hook("deny")
        self.opener.approval_hook = hook
        s = self.use(Scripted([[]], running=False))
        self.protected_reads(False, True)
        out = self.opener.run(command="x")
        self.assertEqual(
            [a for a, _ in hook.asked],
            ["x (on the private screen, which is not fully fenced)"],
        )
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertEqual(s.spawned, [])
        self.assertEqual(s.stops, 1)

    def test_a_read_before_the_spawn_that_fails_is_a_sentence(self):
        s = self.use(Scripted([x11.Missing("libX11.so.6 is not installed")]))
        out = self.opener.run(command="x")
        self.assertEqual(out, "error: libX11.so.6 is not installed")
        self.assertEqual(s.spawned, [])


class TheRow(unittest.TestCase):
    """What the row says: did it start, and is there a window."""

    COMMAND = "some-launcher --flag"

    # The wait's own set-up and stand-in, borrowed rather than inherited,
    # so its tests are not run a second time under this name.
    setUp = TheWait.setUp
    use = TheWait.use

    def row(self, out: str):
        return self.opener.view({"command": self.COMMAND}, out)

    def summary(self, out: str) -> str:
        v = self.row(out)
        self.assertIsNotNone(v, out)
        self.assertEqual(v["kind"], "text")
        self.assertEqual(v["summary"], v["short"])
        self.assertNotIn("\n", v["summary"])
        self.assertNotIn(self.COMMAND, v["summary"])
        return v["summary"]

    def test_a_window_is_named(self):
        self.use(Scripted([[], [w(2, "hi")]]))
        out = self.opener.run(command=self.COMMAND)
        self.assertEqual(self.summary(out), 'started · window "hi"')

    def test_several_windows_name_the_first_and_count_the_rest(self):
        self.use(Scripted([[], [w(2, "a"), w(3, "b"), w(4, "c")]]))
        out = self.opener.run(command=self.COMMAND)
        self.assertEqual(self.summary(out), 'started · window "a" +2')

    def test_a_title_is_one_line_and_cut(self):
        self.use(Scripted([[], [w(2, 'x"\ny' + "z" * 200)]]))
        out = self.opener.run(command=self.COMMAND)
        s = self.summary(out)
        self.assertEqual(s.count('"'), 2)
        self.assertLessEqual(len(s), len('started · window ""') + 41)

    def test_no_window_yet(self):
        self.use(Scripted([[]]))
        out = self.opener.run(command=self.COMMAND)
        self.assertEqual(self.summary(out), "started · no window yet")

    def test_a_launcher_that_exited_zero(self):
        self.use(Scripted([[]], exits=[[(5, 0, "handed off")]]))
        out = self.opener.run(command=self.COMMAND)
        self.assertEqual(self.summary(out), "exited 0 · no window")

    def test_a_failure_is_drawn_as_its_sentence(self):
        self.use(Scripted([[]], exits=[[(5, 3, "no such module")]]))
        out = self.opener.run(command=self.COMMAND)
        self.assertTrue(out.startswith("error:"), out)
        self.assertIsNone(self.row(out))

    def test_an_error_and_a_refusal_have_no_view(self):
        s = self.use(Scripted([[]]))
        s.spawn = mock.Mock(side_effect=RuntimeError("no such program"))
        self.assertIsNone(self.row(self.opener.run(command=self.COMMAND)))
        mode("plan")
        out = self.opener.run(command=self.COMMAND)
        self.assertEqual(out, PLAN_TOOL_MESSAGE)
        self.assertIsNone(self.row(out))

    def test_a_stopped_screen_has_no_view(self):
        self.use(Scripted([[], [], x11.Gone("gone")]))
        out = self.opener.run(command=self.COMMAND)
        self.assertTrue(out.startswith(screen_tool._STOPPED), out)
        self.assertIsNone(self.row(out))

    def test_a_refusal_after_a_success_does_not_reuse_its_row(self):
        self.use(Scripted([[], [w(2, "hi")]]))
        self.opener.run(command=self.COMMAND)
        mode("plan")
        self.assertIsNone(self.row(self.opener.run(command=self.COMMAND)))


# -- a live screen ------------------------------------------------------------


def _stat(pid: int):
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return int(fields[1]), int(fields[3])
    except (OSError, IndexError, ValueError):
        return None


def descendants_sessions(root: int) -> set[int]:
    """The session ids of `root` and of every process below it now, read off
    /proc while the tree stands, for the leak check by session id."""
    kids: dict[int, list[int]] = {}
    sids: dict[int, int] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        st = _stat(int(name))
        if st is None:
            continue
        kids.setdefault(st[0], []).append(int(name))
        sids[int(name)] = st[1]
    out, todo = set(), [root]
    while todo:
        pid = todo.pop()
        if pid in sids:
            out.add(sids[pid])
        todo.extend(kids.get(pid, []))
    return out


def cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


class Opening(unittest.TestCase):
    """Real programs on a real screen in `fenced`, under yolo so nothing asks."""

    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        restore_hooks(self)
        keep_approvals(self)
        mode("yolo")
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        cm = screenrig.force("fenced")
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(
            setattr, screen_tool, "_last_look", screen_tool._last_look
        )
        self.s = private.Private()
        pp = mock.patch.object(private, "_current", self.s)
        pp.start()
        self.addCleanup(pp.stop)
        self.since = screenrig.boot_ticks()
        self.sids: set[int] = set()
        run = paths.screen_run_dir()
        # Last registered runs first: the sessions are read off the
        # tree while it stands, then the stop, then the check
        self.addCleanup(self.assert_nothing_left, run)
        self.addCleanup(self.s.stop)
        self.addCleanup(self.collect)
        self.opener = ScreenOpen()
        self.look = ScreenLook()

    def collect(self):
        p = self.s._proc
        if p is not None:
            self.sids |= descendants_sessions(p.pid)

    def assert_nothing_left(self, run):
        left = screenrig.wait_for(
            lambda: not screenrig.in_sessions(self.sids, since=self.since),
            timeout=3,
        )
        found = screenrig.in_sessions(self.sids, since=self.since)
        screenrig.end_sessions(self.sids, since=self.since)
        self.assertTrue(left, f"left running: {found}")
        self.assertEqual(screenrig.processes_naming(run), [])

    def work(self) -> Path:
        d = paths.screen_dir() / "home" / "work"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def look_until(self, cond, timeout: float = 15):
        def once():
            out = self.look.run()
            return out if cond(out) else None

        return screenrig.wait_for(once, timeout)

    def test_the_window_it_names_has_drawn(self):
        """On a real screen: the moment the call answers, the window is no
        longer one flat colour."""
        from tests.test_screen_input import drawn

        screenrig.need("zenity")
        out = self.opener.run(command="zenity --scale --title=framed --text=x")
        self.collect()
        self.assertIn('window "framed" is up.', out)
        d = self.s.display
        win = screenrig.by_title(d, "framed")
        self.assertIsNotNone(win)
        self.assertTrue(drawn(d, win))
        # The tool's own measure, on the same pixels: drawn where the
        # window is, and not where the screen is bare.
        self.assertTrue(screen_tool._drawn(d, win))
        sw, sh = d.size()
        bare = x11.Window(0, "", sw - 40, sh - 40, 40, 40, None)
        self.assertFalse(drawn(d, bare))
        self.assertFalse(screen_tool._drawn(d, bare))

    def test_it_returns_naming_the_window_once_one_is_up(self):
        screenrig.need("zenity")
        out = self.opener.run(command="zenity --info --title=hi --text=x")
        self.collect()
        self.assertIn('window "hi" is up', out)

    def test_a_started_program_shows_up_on_the_next_look(self):
        screenrig.need("zenity")
        self.opener.run(command="zenity --info --title=shown --text=x")
        self.collect()
        self.assertTrue(self.look_until(lambda o: "shown" in o))

    def test_a_program_that_dies_at_start_is_an_error_with_its_last_line_and_log(
        self,
    ):
        out = self.opener.run(
            command="sh -c 'echo no such module >&2; exit 3'"
        )
        self.collect()
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("code 3", out)
        self.assertIn("no such module", out)
        self.assertRegex(out, r"log: \S+\.log")
        self.assertNotIn("exited", self.look.run())

    def test_a_launcher_that_exits_zero_is_not_an_error(self):
        out = self.opener.run(command="true")
        self.collect()
        self.assertFalse(out.startswith("error"), out)
        self.assertIn("code 0", out)

    def test_a_program_with_no_window_returns_at_the_deadline_and_says_so(
        self,
    ):
        out = self.opener.run(command="sleep 30")
        self.collect()
        self.assertIn("no window yet", out)

    def test_no_flag_is_added_to_the_command(self):
        out = self.work() / "argv.txt"
        self.opener.run(command=f"sh -c 'echo \"$0 $@\" > {out}' a b")
        self.collect()
        self.assertEqual(screenrig.wait_for_file(out).strip(), "a b")

    def test_an_earlier_programs_exit_rides_with_the_next_open(self):
        self.s.start()
        first = self.s.spawn(
            ["/bin/sh", "-c", "sleep 1; echo first gone; exit 4"],
            str(self.work()),
        )
        out = self.opener.run(command="sleep 3")
        self.collect()
        self.assertIn(
            f"program {first} exited with code 4 — log: {self.s.log(first)} "
            '— last line: "first gone"',
            out,
        )
        self.assertNotIn(f"program {first} ", self.look.run())

    def test_a_browser_keeps_its_own_sandbox_in_the_fence(self):
        browser = shutil.which("chromium")
        if browser is None:
            self.skipTest("no chromium on this machine")
        if "/snap/" in browser or os.path.realpath(browser).endswith("/snap"):
            # A snap's launcher needs the snap daemon and its own
            # confinement, neither of which is inside the fence.
            self.skipTest("chromium here is a snap, which cannot run fenced")
        screenrig.need_tree()
        work = self.work()
        (work / "page.html").write_text("<p>hello</p>")
        # Ubuntu's AppArmor rules leave a browser that has no profile of its
        # own without a sandbox anywhere, the fence or no fence.
        with tempfile.TemporaryDirectory() as alone:
            try:
                said = subprocess.run(
                    ["chromium", "--headless", f"--user-data-dir={alone}"]
                    + ["--dump-dom", "about:blank"],
                    env=screenrig.child_env(),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=30,
                ).stderr
            except subprocess.TimeoutExpired:
                said = b""
        if b"No usable sandbox" in said:
            self.skipTest("chromium has no sandbox on this machine at all")
        self.opener.run(
            command=(
                f"chromium --user-data-dir={work}/p file://{work}/page.html"
            )
        )
        self.collect()
        self.assertTrue(self.look_until(lambda o: "hello" in o, timeout=30))
        self.assertEqual(self.s.exited(), [])
        self.collect()
        lines = [
            cmdline(p)
            for p in screenrig.in_sessions(self.sids, since=self.since)
        ]
        self.assertNotIn("--no-sandbox", " ".join(lines))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()

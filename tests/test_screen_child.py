"""A subagent with a private screen of its own."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests import screenrig
from tests import test_screen_act as rig
from tests.test_agent_wait import _Home
from tests.test_screen_reads import _Reads
from yvsai import paths
from yvsai.core import agents, backend, child, sandbox
from yvsai.core.screen import consent, private
from yvsai.tools.permissions import (
    DENIAL_MESSAGE,
    UNANSWERED,
    approvals,
    refusal_message,
)
from yvsai.tools.screen import ScreenAct, ScreenLook, ScreenOpen, _ScreenTool

ROOT = Path(__file__).resolve().parents[1]
KID, SIB = "aaaa1111", "bbbb2222"


@contextlib.contextmanager
def view(who: str):
    """This process as the terminal (""), or as the child `who`: whose screen
    directories `paths` answers with, and what `is_child()` says."""
    owner, was = paths.screen_owner(), agents.me()
    paths.own_screen(who)
    agents.set_self(
        agents.Spec(id=who, goal="g", depth=1, parent="root") if who else None
    )
    try:
        yield
    finally:
        paths.own_screen(owner)
        agents.set_self(was)


def put_back(test: unittest.TestCase) -> None:
    """Who this process is and whose screen it owns, restored however a test
    ends."""
    test.addCleanup(agents.set_self, agents.me())
    test.addCleanup(paths.own_screen, paths.screen_owner())


class ItsOwnDirectories(_Reads):
    def setUp(self):
        super().setUp()
        put_back(self)

    def test_a_terminal_owns_none_and_keeps_the_layout_it_had(self):
        self.assertEqual(paths.screen_owner(), "")
        self.assertEqual(self.sd.name, "screen")

    def test_a_childs_are_keyed_on_its_id_and_are_not_its_parents(self):
        with view(KID):
            kid, run = paths.screen_dir(), paths.screen_run_dir()
        with view(SIB):
            sib, sib_run = paths.screen_dir(), paths.screen_run_dir()
        self.assertEqual(kid.name, f"screen-{KID}")
        self.assertEqual(kid.parent, self.sd.parent)
        self.assertEqual(len({str(self.sd), str(kid), str(sib)}), 3)
        self.assertEqual(len({str(self.run_dir), str(run), str(sib_run)}), 3)
        self.assertEqual(run.name, KID)

    def test_they_are_not_under_the_agent_tree(self):
        """Every read set carries the agent tree, so pictures kept there would
        be readable from every screen in the session."""
        with view(KID):
            kid = paths.screen_dir()
        tree = paths.agents_dir()
        self.assertNotIn(tree, [kid, *kid.parents])

    def test_an_id_that_is_not_a_name_is_refused(self):
        for bad in ("../x", "a/b", ".", "a b", "x" * 80):
            with self.subTest(bad), self.assertRaises(ValueError):
                paths.own_screen(bad)
        self.assertEqual(paths.screen_owner(), "")

    def test_its_own_logs_and_shots_join_its_read_set_and_only_its(self):
        self.make_screen()
        with view(KID):
            for name in ("logs", "shots"):
                (paths.screen_dir() / name).mkdir(parents=True, mode=0o700)
            mine = [str(paths.screen_dir() / n) for n in ("logs", "shots")]
            self.addCleanup(shutil.rmtree, paths.screen_dir(), True)
            reads = sandbox.state_reads()
            self.assertTrue(set(mine) <= set(reads))
            self.assertEqual(self.screen_entries(), [])
        # And a terminal's read set names no child's.
        self.assertFalse(set(mine) & set(sandbox.state_reads()))
        with view(SIB):
            self.assertFalse(set(mine) & set(sandbox.state_reads()))

    def test_no_part_of_its_path_may_be_a_link(self):
        """The terminal's `screen/` is refused when it is a link."""
        with view(KID):
            kid = paths.screen_dir()
        rel = kid.relative_to(self.sd.parent).parts
        for cut in range(1, len(rel) + 1):
            with self.subTest(link=rel[cut - 1]):
                elsewhere = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, elsewhere, True)
                real = elsewhere.joinpath(*rel[cut:])
                for name in ("logs", "shots"):
                    (real / name).mkdir(parents=True)
                at = self.sd.parent.joinpath(*rel[:cut])
                at.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(elsewhere, at)
                try:
                    with view(KID):
                        reads = sandbox.state_reads()
                    for d in reads:
                        self.assertFalse(
                            d.startswith(str(elsewhere))
                            or d.startswith(str(kid)),
                            d,
                        )
                finally:
                    os.unlink(at)

    def test_a_child_with_no_screen_reads_neither(self):
        """The control: owning a screen is what adds them, not being a child,
        and a child that owns one is told so by `run_child`."""
        self.make_screen()
        agents.set_self(agents.Spec(id=KID, goal="g", depth=1, parent="r"))
        self.assertEqual(self.screen_entries(), [])


class FencedOrItDoesNotStart(unittest.TestCase):
    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")
        self.addCleanup(private.only_fenced, False)
        private.only_fenced()

    def test_it_refuses_every_state_that_is_not_the_fenced_one(self):
        for st in ("unsealed", "no_namespace"):
            if st not in screenrig.buildable():
                continue
            with self.subTest(st), screenrig.force(st):
                s = private.Private()
                with self.assertRaises(private.Unavailable) as cm:
                    s.start()
                self.assertIn("fully fenced", str(cm.exception))
                self.assertFalse(s.alive)
                self.assertFalse(s.started_once)
                self.assertEqual(
                    screenrig.processes_naming(paths.screen_run_dir()), []
                )

    def test_the_refusal_says_what_state_this_would_have_been(self):
        with screenrig.force("no_namespace"):
            with self.assertRaises(private.Unavailable) as cm:
                private.Private().start()
        said = str(cm.exception)
        self.assertIn("not fenced", said)
        self.assertNotIn("/screen private on", said)

    def test_the_control_a_fenced_one_starts(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build the fenced state")
        with screenrig.force("fenced"):
            s = private.Private()
            self.addCleanup(screenrig.sweep, paths.screen_run_dir())
            self.addCleanup(s.stop)
            s.start()
            self.assertEqual(s.state, "fenced")

    def test_the_control_a_terminal_still_starts_unfenced(self):
        private.only_fenced(False)
        with screenrig.force("no_namespace"):
            s = private.Private()
            self.addCleanup(screenrig.sweep, paths.screen_run_dir())
            self.addCleanup(s.stop)
            s.start()
            self.assertEqual(s.state, "no_namespace")

    def test_with_the_sandbox_setting_off_a_childs_screen_starts_fenced(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build the fenced state")
        from yvsai.core import sandbox

        with screenrig.force("fenced"):
            sandbox.configure("off", "", "deny")
            s = private.Private()
            self.addCleanup(screenrig.sweep, paths.screen_run_dir())
            self.addCleanup(s.stop)
            s.start()
            self.assertEqual(s.state, "fenced")


class WhatAChildIsToldWhereItCannotBeFenced(unittest.TestCase):
    """Through the tools, which ask consent before anything starts."""

    def setUp(self):
        rig.restore_hooks(self)
        rig.keep_approvals(self)
        rig.mode("yolo")
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(private.only_fenced, False)
        self.addCleanup(setattr, consent, "carded", consent.carded)
        self.addCleanup(setattr, consent, "shared", consent.shared)
        consent.carded, consent.shared = "", False
        private.only_fenced()

    def calls(self):
        return (
            (ScreenOpen(), {"command": "true"}),
            (ScreenLook(), {}),
            (ScreenAct(), {"act": "click", "x": 1, "y": 1}),
        )

    def test_no_state_and_no_model_tells_it_to_have_a_command_typed(self):
        for st in ("unsealed", "no_namespace"):
            for hosted in (False, True):
                _ScreenTool.hosted_hook = staticmethod(lambda h=hosted: h)
                with screenrig.force(st):
                    for tool, args in self.calls():
                        with self.subTest(st, hosted=hosted, tool=tool.name):
                            out = tool.run(**args)
                            self.assertTrue(out.startswith("BLOCKED:"), out)
                            self.assertIn("fully fenced", out)
                            self.assertNotIn("/screen private on", out)
                            self.assertNotIn("the user", out)
        self.assertEqual(
            screenrig.processes_naming(paths.screen_run_dir()), []
        )

    def test_nor_does_an_agreement_somebody_gave_open_it(self):
        """A child is a process of its own and starts with none; and should one
        ever be set here, it is still not a child's."""
        _ScreenTool.hosted_hook = staticmethod(lambda: True)
        _ScreenTool.mark_hook = staticmethod(lambda: None)
        for st in ("unsealed", "no_namespace"):
            consent.carded, consent.shared = st, True
            with self.subTest(st), screenrig.force(st):
                out = ScreenOpen().run(command="true")
                self.assertTrue(out.startswith("BLOCKED:"), out)
                self.assertIn("fully fenced", out)

    def test_the_probe_promises_no_card_for_it(self):
        with screenrig.force("unsealed"):
            for tool, args in self.calls():
                if not hasattr(tool, "permit_probe"):
                    continue
                with self.subTest(tool.name):
                    route, asked = tool.permit_probe(args)
                    self.assertFalse(asked)

    def test_the_control_a_terminal_is_still_told_the_command(self):
        private.only_fenced(False)
        with screenrig.force("unsealed"):
            out = ScreenOpen().run(command="true")
        self.assertIn("/screen private on", out)


class AChildsCardGoesToItsParent(_Home):
    """On the stand-in screen, with the hook `child._register` installs."""

    def setUp(self):
        super().setUp()
        rig.restore_hooks(self)
        rig.keep_approvals(self)
        rig.mode("yolo")
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        self.act = ScreenAct()
        self.act.approval_hook = self.a.approval_hook_for(
            self.kid.id, "screen_act"
        )
        self.s, self.tree, self.d = rig.standard(self)
        self.out: list[str] = []

    def press(self, element="e1"):
        th = threading.Thread(
            target=lambda: self.out.append(
                self.act.run(act="press", element=element)
            ),
            daemon=True,
        )
        th.start()
        return th

    def pending(self):
        self.assertTrue(
            screenrig.wait_for(lambda: self.a.pending_approvals(), timeout=5)
        )
        (req,) = self.a.pending_approvals()
        return req

    def test_the_request_names_the_agent_the_tool_and_the_act(self):
        th = self.press()
        req = self.pending()
        self.assertEqual(req["agent"], self.kid.id)
        self.assertEqual(req["tool"], "screen_act")
        self.assertIn("Send", req["target"])
        self.assertEqual(self.tree.pressed, [])
        self.assertEqual(self.a.read_status(self.kid.id)["state"], "waiting")
        self.a.answer_approval(req["id"], "deny")
        th.join(5)
        self.assertEqual(self.a.read_status(self.kid.id)["state"], "working")

    def test_approved_it_presses_once_and_says_who_approved(self):
        th = self.press()
        self.a.answer_approval(self.pending()["id"], "once")
        th.join(5)
        self.assertEqual(self.tree.pressed, ["e1"])
        self.assertIs(self.act.prompt_answered, True)
        self.assertNotIn("BLOCKED", self.out[0])

    def test_denied_it_presses_nothing_and_reads_as_a_denial(self):
        th = self.press()
        self.a.answer_approval(self.pending()["id"], "deny")
        th.join(5)
        self.assertEqual(self.out, [DENIAL_MESSAGE])
        self.assertEqual(self.tree.pressed, [])
        self.assertIs(self.act.prompt_answered, False)

    def test_unanswered_it_presses_nothing_and_is_not_a_denial(self):
        self.act.approval_hook = functools.partial(
            self.act.approval_hook, timeout=0.3
        )
        th = self.press()
        self.pending()
        th.join(5)
        self.assertEqual(self.out, [refusal_message(UNANSWERED)])
        self.assertNotEqual(self.out[0], DENIAL_MESSAGE)
        self.assertEqual(self.tree.pressed, [])

    def test_an_always_is_stored_nowhere_and_the_next_send_asks_again(self):
        stored = (set(approvals._tool_session), set(approvals._tool_permanent))
        for _ in range(2):
            th = self.press()
            self.a.answer_approval(self.pending()["id"], "always")
            th.join(5)
        self.assertEqual(self.tree.pressed, ["e1", "e1"])
        self.assertEqual(
            (set(approvals._tool_session), set(approvals._tool_permanent)),
            stored,
        )

    def test_the_control_what_the_list_does_not_catch_asks_nobody(self):
        t0 = time.time()
        out = self.act.run(act="press", element="e2")
        self.assertEqual(self.tree.pressed, ["e2"])
        self.assertEqual(self.a.pending_approvals(), [])
        self.assertLess(time.time() - t0, 2, out)


class NobodyReadsAnotherScreensPictures(_Reads):
    """Three screens alive at once in one session each with a picture, and
    every reader there is: the in-process door, a fenced shell command, and a
    program on the screen."""

    def setUp(self):
        super().setUp()
        put_back(self)
        screenrig.need("Xvfb", "dbus-daemon")
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build the fenced state")
        cm = screenrig.force("fenced")
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        base = Path(tempfile.mkdtemp(dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, base, True)

        def placed():
            who = paths.screen_owner()
            return base / f"screen-{who}" if who else base / "screen"

        p = mock.patch.object(paths, "screen_dir", side_effect=placed)
        p.start()
        self.addCleanup(p.stop)

    def up(self, who):
        with view(who):
            s = private.Private()
            self.addCleanup(screenrig.sweep, paths.screen_run_dir())
            self.addCleanup(s.stop)
            s.start()
            self.assertEqual(s.state, "fenced")
            shot = paths.screen_dir() / "shots" / "p.png"
            private.write_fresh(shot, b"PICTURE")
            (paths.screen_dir() / "home" / "work").mkdir(parents=True)
            return s, shot

    def test_each_reads_its_own_and_no_other(self):
        whos = ["", KID, SIB]
        made = {w: self.up(w) for w in whos}
        tag = {"": "TERM", KID: "KID", SIB: "SIB"}
        script = "; ".join(
            f"head -c1 {made[o][1]} >/dev/null 2>&1 && echo READ-{tag[o]}"
            for o in whos
        )
        for w in whos:
            others = [tag[o] for o in whos if o != w]
            with self.subTest(reader=tag[w]), view(w):
                # The in-process door.
                for o in whos:
                    self.assertEqual(
                        sandbox.readable(str(made[o][1])), o == w, tag[o]
                    )
                for layer in self.layers():
                    with self.subTest(reader=tag[w], layer=layer):
                        _, out = self.run_in(script + "; true", layer)
                        self.assertIn(f"READ-{tag[w]}", out)
                        for o in others:
                            self.assertNotIn(f"READ-{o}", out)
                # A program on its screen: none at all, its own
                # included.
                s = made[w][0]
                pid = s.spawn(
                    ["/bin/sh", "-c", script + "; echo RAN"],
                    cwd=str(paths.screen_dir() / "home" / "work"),
                )
                self.assertTrue(screenrig.wait_for(s.exited, timeout=10))
                said = s.log(pid).read_text()
                self.assertIn("RAN", said)
                self.assertNotIn("READ-", said)


class TheSpawn(_Home):
    def setUp(self):
        super().setUp()
        self.launched = []
        self.a.launch = lambda spec: (
            self.launched.append(spec.id)
            or self.a.write_status(spec.id, state="idle")
        )
        p = mock.patch.object(private, "state", return_value="fenced")
        self.state = p.start()
        self.addCleanup(p.stop)

    def spawn(self, **kw):
        return self.t.AgentSpawn().run(
            goal="work the settings window",
            role="a careful engineer on this machine",
            done_when="the window was opened and read",
            report="what it shows, in a line",
            **kw,
        )

    def test_the_schema_offers_it_and_says_what_it_takes(self):
        props = self.t.AgentSpawn().parameters["properties"]
        self.assertEqual(props["screen"]["type"], "boolean")
        said = props["screen"]["description"]
        self.assertIn("access='write'", said)
        self.assertIn("fully fenced", said)

    def test_no_child_has_one_unless_it_is_asked_for(self):
        self.spawn()
        self.assertIs(self.a.read_spec(self.launched[-1]).screen, False)

    def test_asked_for_it_is_on_the_spec(self):
        self.spawn(screen=True)
        self.assertIs(self.a.read_spec(self.launched[-1]).screen, True)

    def test_a_reader_gets_none(self):
        """`screen_open` is the shell by a second door."""
        out = self.spawn(screen=True, access="read")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("access='write'", out)
        self.assertEqual(self.launched, [])

    def test_where_a_screen_would_not_be_fenced_none_is_spawned(self):
        for st, word in (
            ("no_namespace", "not fenced"),
            ("unsealed", "not sealed"),
        ):
            self.state.return_value = st
            out = self.spawn(screen=True)
            self.assertTrue(out.startswith("error:"), out)
            self.assertIn("fully fenced", out)
            self.assertIn(word, out)
        self.assertEqual(self.launched, [])

    def test_elsewhere_than_linux_none_is_spawned(self):
        with mock.patch.object(sys, "platform", "darwin"):
            out = self.spawn(screen=True)
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("Linux", out)
        self.assertEqual(self.launched, [])

    def test_the_description_says_it_exists(self):
        self.assertIn("screen=true", self.t.AgentSpawn().description)


class TheBrief(unittest.TestCase):
    def brief(self, **kw):
        return child.child_preamble(
            agents.Spec(id=KID, goal="g", depth=1, parent="root", **kw)
        )

    def test_a_child_with_a_screen_is_told_whose_it_is(self):
        said = self.brief(screen=True)
        self.assertIn("a private screen of your own", said)
        self.assertIn("fully fenced", said)
        # And how a picture leaves: nobody else can read where it is.
        self.assertIn("copy it into the working folder", said)

    def test_a_child_without_one_is_told_nothing_about_screens(self):
        self.assertNotIn("screen", self.brief().lower())


_REGISTER = """
import sys
from types import SimpleNamespace as N
from yvsai import paths
from yvsai.core import child
from yvsai.core.screen import private
from yvsai.tools.registry import registry
from yvsai.tools.screen import ScreenLook
spec = N(id='aaaa1111', depth=1, access=sys.argv[1], screen=sys.argv[2] == '1')
repl = N(_view_media=lambda p, k: '', pages_mem=None, remote=None,
         _goal_scope=lambda: 'agent/x', todo=N(items=[]),
         _advisor=lambda *a, **k: '', approval_prompt=None,
         _screen_picture=lambda p, k='image': 'staged',
         _mark_screened=lambda: None)
child._own_screen(spec)
child._register(repl, spec)
names = sorted(n for n in registry.tools if n.startswith('screen_'))
registry.kit_defer_count = 5
registry.park_extras(fresh=True)
t = ScreenLook()
import json
print(json.dumps({
    'names': names,
    'sent': [n for n in names if registry.sends(n)],
    'kept': sorted(n for n in registry.tools if n.startswith('screen_')),
    'gated': [n for n in names
              if getattr(registry.tools.get(n), 'approval_hook', None)
              is not None],
    'hooks': {h: t._hook(h) is not None for h in
              ('picture_hook', 'mark_hook', 'hosted_hook', 'secret_hook')},
    'owner': paths.screen_owner(),
    'fenced_only': private.fenced_only(),
    'parks_others': bool(registry.parked),
}))
"""
_THREE = ["screen_act", "screen_look", "screen_open"]


class WhatAChildRegisters(unittest.TestCase):
    """In a process of its own: registration sets process-wide state this suite
    must not keep."""

    def register(self, role, screen):
        env = dict(screenrig.child_env())
        env["PYTHONPATH"] = str(ROOT / "src")
        r = subprocess.run(
            [sys.executable, "-c", _REGISTER, role, "1" if screen else "0"],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    @unittest.skipUnless(sys.platform == "linux", "the screen is Linux's")
    def test_asked_for_it_holds_the_three_from_its_first_request(self):
        got = self.register("write", True)
        self.assertEqual(got["names"], _THREE)
        # The control first: this kit is past its count and parks.
        self.assertTrue(got["parks_others"])
        self.assertEqual(got["kept"], _THREE)
        self.assertEqual(got["sent"], _THREE)

    @unittest.skipUnless(sys.platform == "linux", "the screen is Linux's")
    def test_the_two_that_gate_themselves_ask_through_the_agents_route(self):
        """`screen_act` and `screen_open` put their own card, so the loop's
        gate skips them and a hook nobody installed is a call with nobody to
        ask."""
        got = self.register("write", True)
        self.assertEqual(got["gated"], ["screen_act", "screen_open"])

    @unittest.skipUnless(sys.platform == "linux", "the screen is Linux's")
    def test_the_hooks_it_has_and_the_one_it_has_not(self):
        got = self.register("write", True)
        self.assertEqual(
            got["hooks"],
            {
                "picture_hook": True,
                "mark_hook": True,
                "hosted_hook": True,
                # Nobody to type a password: `ask_password`
                # says so.
                "secret_hook": False,
            },
        )

    def test_every_child_owns_its_directories_and_is_fenced_only(self):
        for role, screen in (
            ("write", True),
            ("write", False),
            ("read", False),
        ):
            got = self.register(role, screen)
            self.assertEqual(got["owner"], "aaaa1111")
            self.assertIs(got["fenced_only"], True)

    def test_not_asked_for_it_registers_none(self):
        self.assertEqual(self.register("write", False)["names"], [])

    def test_a_reader_registers_none_whatever_its_spec_says(self):
        self.assertEqual(self.register("read", True)["names"], [])


# -- a real child, booted ------------------------------------------------------

BODIES: list[dict] = []


def _chunks(delta: dict, finish: str | None = None) -> dict:
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _call(call_id: str, name: str, args: dict) -> list[dict]:
    return [
        _chunks(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(args),
                        },
                    }
                ]
            }
        ),
        _chunks({}, "tool_calls"),
    ]


def _plan(state: str) -> dict:
    return {"items": [{"text": "open the program", "state": state}]}


class _Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps(
            {"data": [{"id": "stub", "context_length": 128000}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        BODIES.append(body)
        msgs = body.get("messages", [])
        review = any(
            child._REVIEW_MARKER.lower() in str(m.get("content", "")).lower()
            for m in msgs
        )
        made = sum(
            1
            for m in msgs
            if m.get("role") == "assistant" and m.get("tool_calls")
        )
        if review:
            out = [_chunks({"content": "DONE"}), _chunks({}, "stop")]
        elif made == 0:
            out = _call("t1", "todo", _plan("doing"))
        elif made == 1:
            out = _call(
                "s1",
                "screen_open",
                {"command": "sh -c 'echo hello-from-the-child'"},
            )
        elif made == 2:
            out = _call("s2", "screen_look", {})
        elif made == 3:
            out = _call("t2", "todo", _plan("done"))
        else:
            out = [_chunks({"content": "opened it"}), _chunks({}, "stop")]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in out:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


_LAY_OUT = """
import json, sys
from yvsai import paths
from yvsai.core import agents
from yvsai.store import config_io
config_io.save(paths.settings_file(),
               {"sandbox": "workspace"})
config_io.save(paths.providers_file(), {
    "stub": {"base_url": "http://127.0.0.1:%s/v1" % sys.argv[1],
             "model": "stub"},
    "_active": "stub"})
root = agents.create(goal="the main conversation", depth=0)
kid = agents.create(goal="open the settings program and say what it shows",
                    parent=root.id, depth=1, access="write", screen=True,
                    yolo=True, scope=sys.argv[2])
print(json.dumps({"root": root.id, "kid": kid.id}))
"""


_FINISH = """
import sys
from yvsai.core import agents
agents.ask_finish(sys.argv[1])
"""


def _state_of(home: Path, agent_id: str) -> str:
    for f in home.rglob(f"{agent_id}/status.json"):
        try:
            return str(json.loads(f.read_text()).get("state", ""))
        except (OSError, ValueError):
            return ""
    return ""


@unittest.skipUnless(sys.platform == "linux", "the screen is Linux's")
class ARealChildWithAScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        screenrig.need("Xvfb", "dbus-daemon")
        if "fenced" not in screenrig.buildable():
            raise unittest.SkipTest(
                "this machine cannot build a fenced screen"
            )
        BODIES.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        # Out of /tmp: a fenced shell's /tmp is its scratch.
        cls.home = tempfile.mkdtemp(dir="/var/tmp", prefix="yvsai-kid-")
        work = Path(cls.home) / "work"
        work.mkdir()
        env = dict(screenrig.child_env())
        env["YVSAI_HOME"] = cls.home
        env["PYTHONPATH"] = str(ROOT / "src")
        env["HOME"] = os.environ.get("HOME", "/")
        cls.env = env
        laid = subprocess.run(
            [
                sys.executable,
                "-c",
                _LAY_OUT,
                str(cls.httpd.server_address[1]),
                str(work),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert laid.returncode == 0, laid.stderr[-2000:]
        cls.ids = json.loads(laid.stdout.strip().splitlines()[-1])
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--child", cls.ids["kid"]],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(work),
        )
        status = Path(cls.home)
        deadline = time.time() + 240
        while time.time() < deadline and cls.proc.poll() is None:
            if _state_of(status, cls.ids["kid"]) == "waiting":
                subprocess.run(
                    [sys.executable, "-c", _FINISH, cls.ids["kid"]],
                    env=env,
                    timeout=60,
                    check=True,
                )
                break
            time.sleep(0.2)
        cls.out = cls.proc.communicate(timeout=60)[0].decode(
            "utf-8", "replace"
        )

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.kill()
        except Exception:  # noqa: BLE001
            pass
        cls.httpd.shutdown()
        shutil.rmtree(cls.home, ignore_errors=True)

    def results(self) -> dict[str, str]:
        out = {}
        for m in BODIES[-1].get("messages", []):
            if m.get("role") == "tool":
                out[m.get("tool_call_id", "")] = str(m.get("content", ""))
        return out

    def test_it_exited_cleanly(self):
        self.assertEqual(self.proc.returncode, 0, self.out[-3000:])
        self.assertNotIn("Traceback", self.out)

    def test_its_first_request_carried_the_three_tools(self):
        names = {t["function"]["name"] for t in BODIES[0].get("tools", [])}
        self.assertTrue(set(_THREE) <= names, sorted(names))

    def test_and_the_screens_rules_and_whose_screen_it_is(self):
        first = json.dumps(BODIES[0].get("messages", []))
        self.assertIn("## The screen", first)
        self.assertIn("a private screen of your own", first)

    def test_the_program_was_opened_on_a_screen_of_the_childs(self):
        """A program that prints a line and exits: the result names its last
        line and its log, and the log is under the child's id."""
        said = self.results().get("s1", "")
        self.assertNotIn("BLOCKED", said, said)
        self.assertIn("hello-from-the-child", said)
        self.assertIn(f"/screen-{self.ids['kid']}/logs/", said)

    def test_and_the_look_answered_from_that_screen(self):
        said = self.results().get("s2", "")
        self.assertNotIn("BLOCKED", said, said)
        self.assertNotIn("is not running", said, said)

    def test_the_screen_ended_with_the_child(self):
        self.assertEqual(
            [
                p
                for p in screenrig.processes_naming(self.ids["kid"])
                if p != os.getpid()
            ],
            [],
        )

    def test_the_parents_screen_directory_was_never_made(self):
        made = [p.name for p in Path(self.home).rglob("screen") if p.is_dir()]
        self.assertEqual(made, [])
        kids = list(Path(self.home).rglob(f"screen-{self.ids['kid']}"))
        self.assertTrue(kids)


if __name__ == "__main__":
    unittest.main()

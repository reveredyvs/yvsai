"""The commands whose bare form opens a dialog, each through its handler."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests.test_dialog import _Dialog, press, wait_for
from yvsai import commands
from yvsai.core import loop as loop_mod
from yvsai.core.client import Message
from yvsai.tools import permissions
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


class _On(_Dialog):
    def app(self, **kw):
        base = dict(
            settings={"think": "none", "max_tokens": -1},
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
        )
        base.update(kw)
        return NS(**base)

    def keys(self) -> list[str]:
        return [r.key for r in self.sc.dialog.rows()]


class TheDialogCommandsAreNamed(unittest.TestCase):
    EXPECTED = {
        "set",
        "think",
        "mode",
        "tools",
        "auto-learn",
        "advisor",
        "telegram",
        "screen",
        "model",
        "provider",
        "resume",
        "loop",
        "cron",
        "mcp",
        "server",
        "sudo",
        "memory",
        "security",
        "workflows",
        "hooks",
        "subscription",
        "preset",
        "soul",
        "config",
        "help",
        "output-style",
        "deferred",
        "deps",
        "doctor",
        "telemetry",
        "update",
        "save",
        "img",
        "search",
        "qq",
        "sessions",
        "peers",
        "dream",
        "goal",
        "feedback",
        "agent",
        "diff",
        "trust",
        "setup",
        "plugin",
        "skills",
        "perms",
        "lessons",
        "jobs",
        "remember",
        "reject",
        "rag",
        "export",
        "log",
        "rewind",
        "compact",
        "init",
        "bench",
        "skin",
        "usage",
        "voice",
    }

    def test_the_list(self):
        got = {c.name for c in commands._REGISTRY.values() if c.dialog}
        self.assertEqual(got, self.EXPECTED)

    def test_only_the_bare_form_is_a_dialog(self):
        self.assertTrue(commands.opens_dialog("/set"))
        self.assertTrue(commands.opens_dialog("/think"))
        self.assertFalse(commands.opens_dialog("/set hooks off"))
        self.assertFalse(commands.opens_dialog("/think high"))
        self.assertTrue(commands.opens_dialog("/help"))
        self.assertFalse(commands.opens_dialog("/help skin"))
        self.assertTrue(commands.opens_dialog("/log"))
        self.assertFalse(commands.opens_dialog("/log tool_run"))

    def test_and_bare_yolo_keeps_its_exception(self):
        self.assertFalse(commands.get("yolo").dialog)


class ABareOpenIsNotRecorded(unittest.TestCase):
    """Every command a user runs is recorded for the model, with what it
    printed."""

    def record(self, line: str, is_open: bool) -> list:
        from yvsai.app import Repl

        got: list = []
        fake = NS(
            screen=NS(dialog=NS(is_open=is_open)),
            _remember_turn=got.append,
            transcript=NS(lines=["  hooks on → off"]),
            _QUIET_COMMANDS=Repl._QUIET_COMMANDS,
            _UNTOLD_COMMANDS=Repl._UNTOLD_COMMANDS,
        )
        Repl._record_command(fake, line, 0)
        return got

    def test_a_dialog_that_opened_leaves_no_record(self):
        self.assertEqual(self.record("/set", True), [])

    def test_its_change_and_a_bare_form_with_no_dialog_are_recorded(self):
        self.assertEqual(len(self.record("/set hooks off", True)), 1)
        self.assertEqual(len(self.record("/set", False)), 1)


class WithNoScreen(unittest.TestCase):
    """A child and `-p` have no screen: the bare form prints as before."""

    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def test_think_prints_its_levels(self):
        from yvsai.core.reasoning import Caps

        app = NS(
            settings={"think": "none"},
            t=theme.get("fool", "night"),
            remote=None,
            _reasoning_caps=lambda: Caps(),
        )
        run("think", app)
        said = self.out.getvalue()
        self.assertIn("think = none", said)
        self.assertIn("levels: none minimal low", said)

    def test_model_with_nothing_to_list_says_where_models_come_from(self):
        from yvsai.backend import providers as prov

        opened, shown = [], []
        app = NS(
            settings={},
            t=theme.get("fool", "night"),
            models=[],
            model=None,
            remote=None,
            screen=NS(
                dialog=NS(open=opened.append),
                show_aside=lambda *a, **k: shown.append(k),
            ),
        )
        with mock.patch.object(prov.providers, "items", {}):
            run("model", app)
        self.assertEqual(opened, [], "no empty dialog")
        tabs = dict((n, rows) for n, rows, _go in shown[0]["tabs"])
        self.assertIn("no local models", "\n".join(tabs["local"]))

    def test_a_command_from_the_phone_opens_none(self):
        """The worker sets `_no_dialog` round a phone line's dispatch: a dialog
        would take the terminal's keyboard for a list the phone cannot see."""
        opened = []
        app = NS(
            _no_dialog=True,
            screen=NS(dialog=NS(open=opened.append)),
        )
        self.assertFalse(commands.open_dialog(app, lambda: "spec"))
        self.assertEqual(opened, [])
        app._no_dialog = False
        self.assertTrue(commands.open_dialog(app, lambda: "spec"))
        self.assertEqual(opened, ["spec"])

    def test_and_set_goes_through_the_same_door(self):
        opened = []
        app = NS(
            _no_dialog=True,
            settings={},
            t=theme.get("fool", "night"),
            screen=NS(dialog=NS(open=opened.append)),
        )
        run("set", app)
        self.assertEqual(opened, [])
        self.assertIn("usage", self.out.getvalue())

    def test_mode_prints_the_mode(self):
        app = NS(settings={}, t=theme.get("fool", "night"))
        run("mode", app)
        self.assertIn(permissions.approvals.session_mode, self.out.getvalue())


class TheSwitches(_On):
    def test_think_offers_every_level_and_sends_the_pick(self):
        app = self.app(_reasoning_caps=lambda: None)
        run("think", app)
        self.assertEqual(
            self.keys(),
            ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
        )
        self.assertEqual(self.sc.dialog.current().key, "none")
        # A slider: ← → move the ▲, nothing typed filters, Enter
        # applies.
        press(self.sc, "right", "right", "right", "right", "enter")
        self.assertEqual(self.sent, ["/think high"])

    def test_the_level_in_force_sends_nothing(self):
        app = self.app(_reasoning_caps=lambda: None)
        run("think", app)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_mode_is_a_safety_row_and_asks_first(self):
        a = permissions.approvals
        was = a.session_mode
        self.addCleanup(setattr, a, "session_mode", was)
        a.session_mode = "yolo"
        run("mode", self.app())
        press(self.sc, "manual", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        q = self.sc._ask[0]
        self.assertIn("yolo → manual", q.question)
        self.assertEqual(q.options[0].label, D.KEEP)
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/mode manual"])

    def test_tools_is_a_switch(self):
        from yvsai.tools.registry import registry

        run("tools", self.app())
        press(self.sc, "right")
        want = "off" if registry.tools_enabled else "on"
        self.assertEqual(self.sent, [f"/tools {want}"])

    def test_auto_learn_picks_a_mode(self):
        run("auto-learn", self.app())
        press(self.sc, "ask", "enter")
        from yvsai.store import lessons

        if lessons.store.mode == "ask":
            self.assertEqual(self.sent, [])
        else:
            self.assertEqual(self.sent, ["/auto-learn ask"])

    def test_advisor_switch_and_effort(self):
        app = self.app(settings={"advisor_enabled": False})
        with mock.patch(
            "yvsai.commands.advisor._provider_models", lambda _a: []
        ):
            run("advisor", app)
        self.assertEqual(self.keys(), ["advisor", "model", "advisor_effort"])
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/advisor on"])

    def test_telegram_asks_for_its_token_by_the_command_never_a_line(self):
        app = self.app(settings={}, _tg=None)
        run("telegram", app)
        press(self.sc, "token", "enter")
        self.assertEqual(self.sent, ["/telegram token"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_screen_composes_its_switches(self):
        # A machine with an X server of its own has the install switched off.
        with (
            mock.patch(
                "yvsai.commands.screen._view",
                lambda app: render.info("not running", app.t),
            ),
            mock.patch("yvsai.commands.screen._install_off", lambda: ""),
        ):
            run("screen", self.app())
        self.assertEqual(
            self.keys(), ["private", "watch", "status", "install"]
        )
        press(self.sc, "install", "enter")
        self.assertEqual(self.sent, ["/screen install"])

    def test_the_whole_screen_view_is_one_row_away(self):
        """Bare `/screen` was the view; `status` is that view now, every row of
        it, so the dialog took nothing away."""
        seen = []
        with mock.patch(
            "yvsai.commands.screen._view", lambda app: seen.append(app)
        ):
            run("screen", self.app())
            press(self.sc, "status", "enter")
            self.assertEqual(self.sent, ["/screen status"])
            run("screen", self.app(), "status")
        self.assertEqual(len(seen), 1, "the typed verb alone")


class ThePickers(_On):
    def models(self):
        a = NS(name="alpha.gguf", size_gb=1.0, profile={})
        b = NS(name="beta.gguf", size_gb=2.0, profile={"_note": "fast"})
        return [a, b]

    def provider(self, name="stub"):
        from yvsai.backend.providers import Provider

        return Provider(
            name=name,
            base_url="https://example.test/v1",
            model="m1",
            models=["m1", "m2"],
        )

    def test_model_lists_both_and_a_pick_is_the_typed_line(self):
        from yvsai.backend import providers as prov

        ms = self.models()
        app = self.app(models=ms, model=ms[0])
        with mock.patch.object(
            prov.providers, "items", {"stub": self.provider()}
        ):
            run("model", app)
            self.assertEqual(self.sc.dialog.current().key, "local:0")
            press(self.sc, "beta", "enter")
        self.assertEqual(self.sent, ["/model 1"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_model_search_reaches_the_hosted_tab(self):
        from yvsai.backend import providers as prov

        ms = self.models()
        app = self.app(models=ms, model=ms[0])
        with mock.patch.object(
            prov.providers, "items", {"stub": self.provider()}
        ):
            run("model", app)
            press(self.sc, "m2", "enter")
        self.assertEqual(self.sent, ["/model stub:m2"])

    def test_provider_enter_opens_its_acts_and_rm_closes(self):
        from yvsai.backend import providers as prov

        with (
            mock.patch.object(
                prov.providers, "items", {"stub": self.provider()}
            ),
            mock.patch.object(prov.providers, "active", "stub"),
        ):
            run("provider", self.app())
            press(self.sc, "enter")
            self.assertEqual(self.sent, [])
            press(self.sc, "down", "enter")
            self.assertEqual(self.sent, ["/provider test stub"])
            self.assertTrue(self.sc.dialog.is_open)
            press(self.sc, "enter", "rm", "enter")
        self.assertEqual(self.sent[-1], "/provider rm stub")
        self.assertFalse(self.sc.dialog.is_open)

    def test_resume_picks_by_id_never_by_row(self):
        rows = [
            {
                "id": 7,
                "title": "the\nbuild",
                "updated": 0,
                "n": 3,
                "model": "",
            },
            {"id": 3, "title": "older", "updated": 0, "n": 1, "model": ""},
        ]
        with (
            mock.patch("yvsai.store.settings.sessions", lambda: rows),
            mock.patch("yvsai.store.settings.when_label", lambda _m: "now"),
        ):
            run("resume", self.app(_session_id=None))
            text = "\n".join(self.grid())
            self.assertIn("the build", text, "a title is one line")
            press(self.sc, "enter")
        self.assertEqual(self.sent, ["/resume #7"])
        self.assertFalse(self.sc.dialog.is_open)


class TheForms(_On):
    def test_a_loop_line_is_the_grammar(self):
        from yvsai.commands.loop import loop_line

        line = loop_line(
            {"kind": "smart", "time": "2h", "yolo": True, "want": "fix  it"}
        )
        self.assertEqual(line, "/loop smart 2h yolo :fix it")
        inv = loop_mod.parse_invocation(line[len("/loop ") :])
        self.assertTrue(inv.smart and inv.yolo)
        self.assertEqual(inv.duration, 7200)
        self.assertEqual(inv.want, "fix it")
        plain = loop_line(
            {"kind": "plain", "time": "no limit", "yolo": False, "want": ""}
        )
        # Never the bare form, which opens this dialog and starts
        # nothing.
        self.assertEqual(plain, "/loop :")
        self.assertFalse(commands.opens_dialog(plain))
        inv = loop_mod.parse_invocation(plain[len("/loop ") :])
        self.assertNotIn(inv.verb, ("status", "stop"))
        self.assertEqual(inv.want, "")

    def loop_app(self):
        return self.app(
            loop=NS(active=False), _goal_scope=lambda: "x", settings={}
        )

    def test_loop_fields_send_nothing_and_start_sends_the_whole(self):
        with (
            mock.patch("yvsai.store.goals.current", lambda _s: None),
            mock.patch("yvsai.commands.loop._provider_models", lambda _a: []),
        ):
            run("loop", self.loop_app())
            self.assertEqual(self.sc.dialog.current().key, "want")
            press(self.sc, "up", "up", "up", "right")  # kind: smart
            self.assertEqual(self.sent, [])
            press(self.sc, "down", "down", "down", "down")  # start
            self.assertEqual(self.sc.dialog.current().key, "start")
            press(self.sc, "enter")
            self.assertEqual(self.sent, [], "no goal and no want")
            press(self.sc, "up", "enter", "fix the build", "enter")
            press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/loop smart :fix the build"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_with_a_goal_open_the_untouched_form_starts_a_loop(self):
        with (
            mock.patch(
                "yvsai.store.goals.current", lambda _s: NS(text="ship it")
            ),
            mock.patch("yvsai.commands.loop._provider_models", lambda _a: []),
        ):
            run("loop", self.loop_app())
            press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/loop :"])
        self.assertFalse(commands.opens_dialog(self.sent[0]))

    def test_a_length_written_in_is_read_by_the_grammar(self):
        with (
            mock.patch("yvsai.store.goals.current", lambda _s: None),
            mock.patch("yvsai.commands.loop._provider_models", lambda _a: []),
        ):
            run("loop", self.loop_app())
            press(self.sc, "up", "up", "enter")
            items = [lb for _v, lb in self.sc.dialog.items()]
            self.assertEqual(items[-1], "write a value…")
            press(self.sc, *["down"] * (len(items) - 1))
            press(self.sc, "enter", "soon", "enter")
            self.assertIn("time", self.sc.dialog.error)
            self.sc.dialog.entry.text = ""
            press(self.sc, "90m", "enter")
            self.assertNotIn("time", self.sc.dialog.error)
            rows = {r.key: r for r in self.sc.dialog.rows()}
            self.assertEqual(rows["time"].value(), "90m")

    def test_cron_add_is_one_line(self):
        from yvsai.commands.cron import add_line

        self.assertEqual(
            add_line({"name": "nightly", "when": "every 2h", "brief": "tidy"}),
            "/cron add nightly every 2h :tidy",
        )
        self.assertEqual(add_line({"name": "x", "when": "", "brief": "y"}), "")

    def test_cron_runs_and_health_stay_one_row_away(self):
        with mock.patch("yvsai.store.cron.all_tasks", lambda: []):
            run("cron", self.app())
            press(self.sc, "runs", "enter")
        self.assertEqual(self.sent, ["/cron list"])
        self.assertIn("list", commands.get("cron").verbs)

    def test_a_loop_in_yolo_asks_first(self):
        a = permissions.approvals
        was = a.session_mode
        self.addCleanup(setattr, a, "session_mode", was)
        a.session_mode = "manual"
        with (
            mock.patch("yvsai.store.goals.current", lambda _s: None),
            mock.patch("yvsai.commands.loop._provider_models", lambda _a: []),
        ):
            run("loop", self.loop_app())
            press(self.sc, "enter", "tidy up", "enter")  # want
            press(self.sc, "up", "right")  # yolo on
            press(self.sc, "down", "down", "enter")  # start
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.assertIn("goes back to manual", self.sc._ask[0].question)
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/loop yolo :tidy up"])

    def test_cron_when_is_checked_by_the_parser(self):
        with mock.patch("yvsai.store.cron.all_tasks", lambda: []):
            run("cron", self.app())
        # "Add a task ›" opens the form; When is its second field.
        press(self.sc, "enter", "down", "enter", "daily 9", "enter")
        # The form's field keys are its own ("+when"), so the reason is
        # read off whichever field holds it.
        said = " ".join(self.sc.dialog.error.values())
        self.assertIn("not a schedule", said)


class ALongChoice(_On):
    def test_opens_its_list_on_an_arrow_rather_than_stepping(self):
        pairs = [f"p:m{i}" for i in range(D.LONG + 5)]
        app = self.app(settings={"advisor_enabled": True})
        with mock.patch(
            "yvsai.commands.advisor._provider_models", lambda _a: pairs
        ):
            run("advisor", app)
        press(self.sc, "down", "right")
        self.assertEqual(self.sent, [])
        self.assertIsNotNone(self.sc.dialog.sub)
        press(self.sc, "m3", "enter")
        self.assertEqual(self.sent, ["/advisor model p:m3"])

    def test_a_short_one_steps(self):
        app = self.app(settings={"advisor_enabled": True})
        with mock.patch(
            "yvsai.commands.advisor._provider_models", lambda _a: ["p:a"]
        ):
            run("advisor", app)
        press(self.sc, "down", "right")
        self.assertEqual(self.sent, ["/advisor model p:a"])


def composed(spec, depth: int = 0) -> list[str]:
    """Every line a dialog can send: each row's values, each act, and the rows
    of every page a row opens, a few levels down (a `/config` file row sends
    nothing itself; its page's Open it does)."""
    out = []
    field = getattr(spec, "field", None)
    if field is not None and field.line is not None:
        out.append(field.line("a b"))
    for _tab, rows in spec.tabs:
        for r in rows:
            if r.page is not None and depth < 3:
                out.extend(composed(r.page(), depth + 1))
            for act in r.acts:
                out.append(act[1]())
            if r.line is None or r.keep is not None or r.off:
                continue
            if r.kind == D.TOGGLE:
                vals = [True, False]
            elif r.kind in (D.PICK, D.ACTION):
                vals = [r.key]
            elif r.kind == D.TEXT:
                vals = ["a b"]
            else:
                vals = list(r.values)
            for v in vals:
                line = r.line(v)
                if line:
                    out.append(line)
    return out


class EveryComposedLineIsACommand(_On):
    """The tests above read the string a row sends."""

    # A row that hands work to the model sends the user's words, not a
    # command: /doctor's "Hand the rest to the model" is that row.
    TURNS = {"doctor"}
    # A dialog that only shows: /peers's pages are facts and Back, and
    # nothing is sent to another terminal from them.
    SENDS_NOTHING = {"peers"}

    def check(self, lines, name=""):
        if name not in self.SENDS_NOTHING:
            self.assertTrue(lines)
        for line in lines:
            if name in self.TURNS and not line.startswith("/"):
                continue
            cmd = commands.named(line)
            self.assertIsNotNone(cmd, line)
            if cmd.name == name and (name, line) != ("qq", "/qq"):
                self.assertFalse(commands.opens_dialog(line), line)
            arg = line.split(None, 1)[1] if " " in line else ""
            canon, _arg, known = commands.resolve(cmd, arg)
            self.assertTrue(known, line)
            # A bare form names no verb, and is a command all the
            # same.
            if cmd.verbs and not cmd.free and arg:
                self.assertIsNotNone(canon, line)

    def spec_of(self, name, app, arg=""):
        run(name, app, arg)
        spec = self.sc.dialog.spec
        self.assertIsNotNone(spec, name)
        self.sc.dialog.close()
        return spec

    def test_every_dialog(self):
        from yvsai.backend import providers as prov
        from yvsai.core.params import defaults
        from yvsai.mcp.manager import manager
        import os

        from yvsai.core import deps as deps_mod
        from yvsai.core import roster
        from yvsai.core.trace import tracer
        from yvsai.tools import sudo
        from yvsai.tools.permissions import approvals

        ms = ThePickers.models(self)
        written = Path(self.enterContext(tempfile.TemporaryDirectory()))
        written = written / "notes.txt"
        written.write_text("new\n")
        tool = NS(name="srv__look", server="srv", raw_name="look")
        from tests.test_pickers_mcp import server as real_server

        server = real_server(
            "srv",
            command="npx",
            args=("x",),
            connected=True,
            tools=[{"name": "look", "description": "Looks."}],
            disabled_tools={"ls"},
        )
        page = NS(slug="a-page", kind="user", pinned=True, body="A page")
        task = NS(
            name="nightly",
            schedule="every 2h",
            enabled=True,
            mode="yolo",
            sandbox="workspace",
            expires_at=1.0,
            zone="",
            brief="tidy up",
        )
        item = NS(as_shell=lambda: "!sudo -k -A true", why="x")
        app = self.app(
            settings=dict(defaults()),
            models=ms,
            model=ms[0],
            _reasoning_caps=lambda: None,
            _tg=None,
            _session_id=3,
            loop=NS(active=False),
            _goal_scope=lambda: "x",
            srv=NS(state=NS(running=True, port=8080, pid=1)),
            pages_mem=NS(index=NS(all=lambda: [page]), scope="p"),
            _hooks={},
            image_refusal=lambda: "",
            _scope="p",
            # /export, /rewind and /skin read the conversation and
            # the look; /bench is offered only with a local server.
            history=[
                Message("system", "s"),
                Message("user", "read the roster"),
                Message("assistant", "done"),
            ],
            theme=theme.get("fool", "night"),
            client=object(),
        )
        # /perms, /lessons, /jobs and /reject list what is there, so
        # each is given one of its own, as their own tests give them.
        from tests import test_pickers_switches as sw

        sw._approvals(self, session={"git status"}, always={"make test"})
        sw._lessons_db(self, [sw._lesson(3, "awaiting", "use the venv's pip")])
        sw._jobs(self, (4, "make test", True, None, True, ["ok"]))
        sw._plan(self)
        rows = [{"id": 7, "title": "t", "updated": 0, "n": 1, "model": ""}]
        # One patch per thing a dialog reads; more than twenty context
        # managers in one `with` is a SyntaxError, so a stack holds
        # them.
        patches = [
            mock.patch.object(
                prov.providers, "items", {"stub": ThePickers.provider(self)}
            ),
            mock.patch.object(prov.providers, "active", "stub"),
            mock.patch("yvsai.store.settings.sessions", lambda: rows),
            mock.patch("yvsai.store.settings.when_label", lambda _m: "now"),
            mock.patch("yvsai.store.goals.current", lambda _s: None),
            mock.patch.object(
                tracer, "tail", lambda *_a: [{"t": 1.0, "kind": "turn"}]
            ),
            mock.patch("yvsai.store.cron.all_tasks", lambda: [task]),
            mock.patch("yvsai.store.cron.last", lambda _n: {}),
            mock.patch("yvsai.commands.cron._next", lambda *_a: "soon"),
            mock.patch(
                "yvsai.commands.screen._view",
                lambda a: render.info("not running", a.t),
            ),
            mock.patch.object(manager, "servers", {"srv": server}),
            mock.patch.object(manager, "all_tools", lambda: [tool]),
            mock.patch.object(
                manager,
                "stats",
                lambda: {"connected": 1, "servers": 1, "mode": "auto"},
            ),
            mock.patch.object(sudo, "pending", [item]),
            mock.patch.object(
                approvals, "deferred", [(1.0, "rm -rf build", "clean up")]
            ),
            mock.patch.object(
                deps_mod,
                "missing",
                lambda *a, **k: [
                    deps_mod.Need(
                        "bubblewrap",
                        "the sandbox's own namespace",
                        probes=("bwrap",),
                        packages=("bubblewrap",),
                    )
                ],
            ),
            mock.patch(
                "yvsai.core.roster.live",
                lambda cwd: [
                    roster.Row(name="alpha", pid=os.getpid(), started=1.0),
                    roster.Row(name="bravo", pid=4242, started=2.0),
                ],
            ),
            mock.patch(
                "yvsai.core.roster.is_mine",
                lambda row, me="": row.name == "alpha",
            ),
            mock.patch("yvsai.core.roster.last_edit", lambda cwd, row: None),
            mock.patch(
                "yvsai.core.snapshots.changes",
                lambda sid: [(str(written), b"old\n", True)],
            ),
            # Opening it writes a probe into the keyring: never in
            # a test.
            mock.patch(
                "yvsai.commands.config._keys_page",
                lambda: D.Page(D.DETAIL, "API keys"),
            ),
        ]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            for name in TheDialogCommandsAreNamed.EXPECTED:
                with self.subTest(command=name):
                    self.check(composed(self.spec_of(name, app)), name)


class TheRowActs(_On):
    def test_a_sudo_request_is_never_run_on_one_press(self):
        from yvsai.tools import sudo

        item = NS(as_shell=lambda: "!sudo -k -A apt update", why="updates")
        with mock.patch.object(sudo, "pending", [item]):
            run("sudo", self.app())
            # The first press opens the request's page, whose first
            # row is Run…: nothing runs until that row is pressed
            # too.
            press(self.sc, "enter")
            self.assertEqual(self.sent, [])
            labels = [r.label for r in self.sc.dialog.rows()]
            self.assertTrue(labels[0].startswith("Run"))
            press(self.sc, "enter")
        self.assertEqual(self.sent, ["/sudo run 1"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_server_kill_asks_first(self):
        app = self.app(srv=NS(state=NS(running=False, port=8080, pid=None)))
        run("server", app)
        press(self.sc, "kill", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.assertIn("did not start", self.sc._ask[0].question)
        self.sc._resolve_ask([([D.KEEP], "")])
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertEqual(self.sent, [])

    def test_a_memory_page_offers_view_pin_and_forget(self):
        page = NS(
            slug="build-needs-cuda",
            kind="project",
            pinned=False,
            body="The build needs CUDA 12.4\n\nwhy",
        )
        mem = NS(index=NS(all=lambda: [page]), scope="p")
        run("memory", self.app(pages_mem=mem))
        self.assertEqual([n for n, _r in self.sc.dialog.tabs()][0], "project")
        press(self.sc, "enter", "down", "enter")
        self.assertEqual(self.sent, ["/memory pin build-needs-cuda"])
        press(self.sc, "enter", "forget", "enter")
        self.assertEqual(self.sent[-1], "/memory forget build-needs-cuda")
        self.assertFalse(self.sc.dialog.is_open)

    def test_mcp_reload_is_a_row(self):
        from yvsai.mcp.manager import manager

        with (
            mock.patch.object(manager, "servers", {}),
            mock.patch.object(manager, "all_tools", lambda: []),
            mock.patch.object(
                manager,
                "stats",
                lambda: {"connected": 0, "servers": 0, "mode": "auto"},
            ),
        ):
            run("mcp", self.app())
            press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp reload"])


if __name__ == "__main__":
    unittest.main()

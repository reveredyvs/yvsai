"""`/mcp` and `/hooks` on the picker kit."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press
from yvsai import commands
from yvsai.core import hooks as hooks_mod
from yvsai.mcp import config as mcp_config
from yvsai.mcp.manager import MCPTool, Server, manager
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()

ECHO = {
    "name": "echo",
    "title": "Echo",
    "description": "Say the given text back to the caller.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "times": {"type": "integer"},
        },
        "required": ["text"],
    },
}
LOOK = {
    "name": "look",
    "description": "Read a page and return its words.",
    "inputSchema": {"type": "object", "properties": {}},
}


STATS = {
    "servers": 3,
    "connected": 1,
    "tools": 2,
    "loaded": 1,
    "schema_tokens": 220,
    "index_tokens": 40,
    "threshold": 3200,
    "deferring": False,
    "mode": "auto",
}


def server(
    name,
    *,
    command="npx",
    args=("-y", "pkg@1.0.0"),
    url="",
    disabled=False,
    connected=False,
    tools=(),
    disabled_tools=(),
    plugin="",
    auth="",
    error="",
    auth_state="",
    log=(),
):
    """A real `Server` over a real `ServerSpec`, with a stand-in client where
    it is connected or has something logged."""
    spec = mcp_config.ServerSpec(
        name=name,
        command="" if url else command,
        args=[] if url else list(args),
        url=url,
        disabled=disabled,
        disabled_tools=frozenset(disabled_tools),
        plugin=plugin,
        auth=auth,
    )
    sv = Server(spec)
    if connected or log:
        sv.client = NS(
            alive=connected,
            # The protocol both ends agreed, and what the server
            # says it is.
            version="2026-07-28",
            server_info={"name": "notes-server", "version": "1.2.0"},
            transport=NS(log=list(log)),
            rejected=[],
        )
    sv.tools = [MCPTool(name, dict(t), manager) for t in tools]
    sv.error = error
    sv.auth_state = auth_state
    return sv


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


def land(test, key: str) -> None:
    """Put the highlight on the row keyed `key`, by the keyboard: down to the
    end, then back up, since the list does not wrap."""
    for step in ("down", "up"):
        for _ in range(40):
            row = test.dlg.current()
            if row is not None and row.key == key:
                return
            press(test.sc, step)
    test.fail(f"no row {key!r}")


def inside(line: str) -> str:
    """A framed row's words, without the frame's right edge."""
    return line.rstrip().rstrip("│").rstrip()


class _Mcp(Rig):
    COLS, ROWS = 120, 34

    def servers(self) -> dict:
        return {
            "notes": server(
                "notes",
                connected=True,
                tools=(ECHO, LOOK),
                log=("starting", "listening", "a call came in"),
            ),
            "web": server("web", url="https://mcp.example.com/mcp"),
            "context7": server("context7", disabled=True),
        }

    def setUp(self):
        super().setUp()
        self.mgr = self.servers()
        for p in (
            mock.patch.object(manager, "servers", self.mgr),
            mock.patch.object(manager, "mode", "auto"),
            mock.patch.object(manager, "loaded", {"notes__echo"}),
            mock.patch.object(manager, "stats", lambda: dict(STATS)),
            mock.patch("yvsai.mcp.oauth.load_grant", self.grant),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.signed_in: set[str] = set()

    def grant(self, name):
        return object() if name in self.signed_in else None

    def app(self, **kw):
        base = dict(
            t=theme.get("fool", "night"),
            screen=self.sc,
            settings={},
            refresh_mcp_tools=lambda: None,
        )
        base.update(kw)
        return NS(**base)

    def open(self) -> list[str]:
        run("mcp", self.app())
        return self.grid()

    @property
    def dlg(self):
        return self.sc.dialog

    def land(self, key: str) -> None:
        land(self, key)

    def page_rows(self) -> dict:
        return {r.key: r for r in self.dlg.rows()}

    def top(self) -> str:
        return self.row_with(self.grid(), "┌")


class TheServers(_Mcp):
    def test_title_count_tabs_and_placeholder_in_words(self):
        rows = self.open()
        top = self.row_with(rows, "┌")
        self.assertIn("MCP servers", top)
        self.assertIn("3 servers", top)
        self.assertNotIn("╴mcp╶", top)
        tabs = self.row_with(rows, "Servers")
        self.assertIn("Reach", tabs)
        self.row_with(rows, "Search servers…")

    def test_a_server_is_a_switch_that_opens_a_page(self):
        self.open()
        row = self.page_rows()["notes"]
        self.assertEqual(row.kind, D.TOGGLE)
        self.assertIsNotNone(row.page)
        line = self.row_with(self.grid(), "notes")
        self.assertIn("● on", line)
        self.assertIn("2 tools", line)
        self.assertTrue(inside(line).endswith("›"), line)
        self.assertIn("○ off", self.row_with(self.grid(), "context7"))

    def test_the_key_line_says_space_and_enter(self):
        rows = self.open()
        self.row_with(rows, "Space to switch")
        self.row_with(rows, "Enter to open")

    def test_space_switches_a_server(self):
        self.open()
        self.land("notes")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/mcp off notes"])
        self.land("context7")
        press(self.sc, "space")
        self.assertEqual(self.sent[-1], "/mcp on context7")
        self.assertTrue(self.dlg.is_open)

    def test_reload_and_install_are_rows_in_words(self):
        self.open()
        rows = self.page_rows()
        self.assertEqual(rows["reload"].label, "Reload")
        self.assertEqual(rows["install"].label, "Install")
        self.assertEqual(rows["install"].kind, D.TEXT)
        line = self.row_with(self.grid(), "Install")
        self.assertTrue(inside(line).endswith("…"), line)

    def test_reload_sends_its_line_and_closes(self):
        self.open()
        self.land("reload")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp reload"])
        self.assertFalse(self.dlg.is_open)

    def test_install_opens_a_field_and_sends_the_source(self):
        self.open()
        self.land("install")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        text = "\n".join(self.grid())
        self.assertIn("registry", text)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [], "an empty source is no install")
        self.assertIn("install", self.dlg.error)
        press(self.sc, "npm:@upstash/context7-mcp", "enter")
        self.assertEqual(self.sent, ["/mcp install npm:@upstash/context7-mcp"])
        self.assertFalse(self.dlg.is_open)

    def test_typing_a_tools_name_finds_its_server(self):
        self.open()
        press(self.sc, "echo")
        self.assertEqual(self.dlg.current().key, "notes")

    def test_a_plugins_server_is_under_its_own_heading(self):
        self.mgr["docs"] = server("docs", plugin="market/docs")
        rows = self.open()
        keys = [r.key for r in self.dlg.rows()]
        self.assertLess(keys.index("install"), keys.index("docs"))
        self.row_with(rows, "From plugins")
        self.assertEqual(self.page_rows()["docs"].group, "From plugins")


class TheReach(_Mcp):
    def test_how_tools_are_offered_steps_the_mode(self):
        self.open()
        press(self.sc, "tab")
        row = self.dlg.current()
        self.assertEqual(row.key, "mode")
        self.assertEqual(row.kind, D.CHOICE)
        self.assertNotIn("_", row.label)
        self.row_with(self.grid(), "auto")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/mcp mode direct"])


class AServersPage(_Mcp):
    def open_page(self, key: str) -> list[str]:
        self.open()
        self.land(key)
        press(self.sc, "enter")
        return self.grid()

    def test_enter_opens_the_page_and_esc_comes_back_to_the_row(self):
        rows = self.open_page("notes")
        self.assertEqual(self.dlg.page.kind, D.DETAIL)
        top = self.row_with(rows, "┌")
        self.assertIn("MCP servers › notes", top)
        self.row_with(rows, "Esc to go back")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertIn("❯ notes", self.row_with(self.grid(), "❯"))

    def test_its_facts(self):
        rows = self.open_page("notes")
        self.assertIn("connected", self.row_with(rows, "Status"))
        self.assertIn("npx -y pkg@1.0.0", self.row_with(rows, "Command"))
        self.assertIn("2", self.row_with(rows, "Tools"))
        self.assertIn("mcp.json", self.row_with(rows, "From"))
        # The client's `version` is the protocol both ends agreed,
        # never the server's own: that is its serverInfo.
        self.assertIn("2026-07-28", self.row_with(rows, "Protocol"))
        self.assertIn("notes-server 1.2.0", self.row_with(rows, "Server"))
        self.assertFalse([r for r in rows if "Version" in r])

    def test_a_remotes_facts_say_its_address_and_sign_in(self):
        rows = self.open_page("web")
        self.assertIn(
            "https://mcp.example.com/mcp", self.row_with(rows, "Address")
        )
        self.assertIn("not signed in", self.row_with(rows, "Sign-in"))

    def test_its_rows_in_order_and_ending_in_back(self):
        self.open_page("notes")
        keys = [r.key for r in self.dlg.rows()]
        self.assertEqual(
            keys,
            ["offered", "connected", "tools", "logs", "token", "rm", D.BACK],
        )
        labels = [r.label for r in self.dlg.rows()]
        self.assertIn("View tools", labels)
        self.assertIn("Remove…", labels)

    def test_a_remote_offers_a_sign_in_and_a_signed_in_one_a_sign_out(self):
        self.open_page("web")
        self.assertIn("login", self.page_rows())
        self.assertNotIn("logout", self.page_rows())
        self.signed_in.add("web")
        press(self.sc, "escape")
        self.land("web")
        press(self.sc, "enter")
        self.assertIn("logout", self.page_rows())

    def test_switching_it_off_from_its_page(self):
        self.open_page("notes")
        self.land("offered")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp off notes"])
        self.assertTrue(self.dlg.is_open)

    def test_connected_stops_and_starts(self):
        self.open_page("notes")
        self.land("connected")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/mcp stop notes"])
        press(self.sc, "escape")
        self.land("web")
        press(self.sc, "enter")
        self.land("connected")
        press(self.sc, "space")
        self.assertEqual(self.sent[-1], "/mcp start web")

    def test_a_switched_off_server_is_not_started_from_here(self):
        self.open_page("context7")
        row = self.page_rows()["connected"]
        self.assertTrue(row.off)
        self.land("connected")
        press(self.sc, "space")
        self.assertEqual(self.sent, [])

    def test_sign_in_and_out_send_and_close(self):
        self.open_page("web")
        self.land("login")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp login web"])
        self.assertFalse(self.dlg.is_open)
        self.signed_in.add("web")
        self.open_page("web")
        self.land("logout")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/mcp logout web")
        self.assertFalse(self.dlg.is_open)

    def test_a_remotes_token_is_asked_by_the_command(self):
        self.open_page("web")
        row = self.page_rows()["token"]
        self.assertEqual(row.label, "Set token…")
        self.land("token")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp token web"])
        self.assertFalse(self.dlg.is_open)

    def test_a_programs_token_names_its_variable_first(self):
        self.open_page("notes")
        row = self.page_rows()["token"]
        self.assertEqual(row.kind, D.TEXT)
        self.land("token")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        press(self.sc, "not a name", "enter")
        self.assertEqual(self.sent, [])
        press(self.sc, "escape")
        press(self.sc, "API_KEY", "enter")
        self.assertEqual(self.sent, ["/mcp token notes API_KEY"])
        self.assertFalse(self.dlg.is_open)

    def test_remove_sends_rm_and_closes(self):
        self.open_page("notes")
        self.land("rm")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp rm notes"])
        self.assertFalse(self.dlg.is_open)

    def test_back_goes_back(self):
        self.open_page("notes")
        self.land(D.BACK)
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertEqual(self.sent, [])

    def test_logs_newest_first_between_rules(self):
        self.open_page("notes")
        self.land("logs")
        press(self.sc, "enter")
        rows = self.grid()
        self.assertIn("MCP servers › notes › Logs", self.row_with(rows, "┌"))
        text = "\n".join(rows)
        self.assertIn("╌╌╌", text)
        self.assertLess(text.index("a call came in"), text.index("starting"))

    def test_nothing_logged_is_said_on_the_row(self):
        self.open_page("web")
        self.assertTrue(self.page_rows()["logs"].off)


class ItsTools(_Mcp):
    def open_tools(self) -> list[str]:
        self.open()
        self.land("notes")
        press(self.sc, "enter")
        self.land("tools")
        press(self.sc, "enter")
        return self.grid()

    def test_the_tools_page(self):
        rows = self.open_tools()
        self.assertIn("MCP servers › notes › Tools", self.row_with(rows, "┌"))
        keys = [r.key for r in self.dlg.rows()]
        self.assertEqual(keys, ["echo", "look"])
        self.assertIn("● on", self.row_with(rows, "echo"))

    def test_space_switches_one_tool(self):
        self.open_tools()
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/mcp off notes echo"])

    def test_a_switched_off_tool_is_listed_off(self):
        self.mgr["notes"] = server(
            "notes",
            connected=True,
            tools=(ECHO, LOOK),
            disabled_tools={"look"},
        )
        rows = self.open_tools()
        self.assertIn("○ off", self.row_with(rows, "look"))
        self.land("look")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/mcp on notes look"])

    def test_a_tools_page_has_its_description_and_parameters(self):
        self.open_tools()
        press(self.sc, "enter")
        rows = self.grid()
        self.assertIn(
            "MCP servers › notes › Tools › echo", self.row_with(rows, "┌")
        )
        self.assertIn("notes__echo", self.row_with(rows, "Full name"))
        self.row_with(rows, "Say the given text back")
        self.row_with(rows, "Parameters")
        self.assertIn("(required)", self.row_with(rows, "● text"))
        self.assertIn("integer", self.row_with(rows, "● times"))
        press(self.sc, "escape")
        self.assertIn("❯ echo", self.row_with(self.grid(), "❯"))

    def test_a_server_with_no_tools_says_so_on_the_row(self):
        self.open()
        self.land("context7")
        press(self.sc, "enter")
        self.assertTrue(self.page_rows()["tools"].off)


class OutsideNames(_Mcp):
    """Review Focus 1: a name from mcp.json composes the line from the row's
    key, and a name no typed line can carry composes none."""

    def test_a_name_with_punctuation_is_sent_as_its_key(self):
        self.mgr.clear()
        self.mgr["a;b"] = server("a;b")
        self.open()
        self.land("a;b")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/mcp off a;b"])

    def test_a_name_with_a_space_sends_nothing_and_says_why(self):
        self.mgr.clear()
        self.mgr["my server"] = server("my server")
        self.mgr["my"] = server("my", tools=({"name": "server"},))
        self.open()
        self.land("my server")
        row = self.dlg.current()
        self.assertTrue(row.off)
        press(self.sc, "space", "enter")
        self.assertEqual(self.sent, [])

    def test_an_escape_in_a_name_is_never_drawn(self):
        self.mgr.clear()
        bad = "x\x1b]0;pwned\x07"
        self.mgr[bad] = server(bad)
        rows = self.open()
        self.assertFalse([r for r in rows if "\x1b" in r or "\x07" in r])
        self.assertTrue(self.page_rows()[bad].off)


class WithNoDialog(_Mcp):
    def test_the_phone_gets_the_panel(self):
        shown = []
        sc = NS(
            dialog=NS(open=lambda s: self.fail("opened a dialog")),
            show_aside=lambda *a, **k: shown.append(k),
        )
        run("mcp", self.app(screen=sc, _no_dialog=True))
        self.assertEqual(
            [tab[0] for tab in shown[0]["tabs"]], ["servers", "tools", "logs"]
        )

    def test_a_child_prints_the_list(self):
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        run("mcp", self.app(screen=None))
        self.assertIn("notes", out.getvalue())
        self.assertIn("npx -y pkg@1.0.0", out.getvalue())


class TheTypedForms(_Mcp):
    def setUp(self):
        super().setUp()
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def test_logs_prints_the_servers_lines(self):
        run("mcp", self.app(), "logs notes")
        self.assertIn("a call came in", self.out.getvalue())
        self.assertFalse(self.sc.dialog.is_open)

    def test_tools_prints_its_tools(self):
        run("mcp", self.app(), "tools notes")
        self.assertIn("notes__echo", self.out.getvalue())
        self.assertFalse(self.sc.dialog.is_open)

    def test_off_a_tool_switches_it(self):
        with mock.patch.object(manager, "save", lambda *n: None):
            run("mcp", self.app(), "off notes look")
        self.assertIn("look", self.mgr["notes"].spec.disabled_tools)
        self.assertFalse(self.sc.dialog.is_open)


class AtTheseSizes(_Mcp):
    """No row past the frame, no "window too small", at 80 and 120; and at 60 ×
    14 the dialog collapses rather than breaking (Review Focus 5)."""

    def frame_holds(self, rows: list[str]) -> None:
        text = "\n".join(rows)
        self.assertNotIn("too small", text.lower())
        top = next(i for i, r in enumerate(rows) if "┌" in r)
        floor = next(
            i for i, r in enumerate(rows) if r.lstrip().startswith("└")
        )
        for r in rows[top + 1 : floor]:
            self.assertEqual(r.rstrip()[-1:], "│", r)

    def every_page(self) -> list[list[str]]:
        out = [self.open()]
        self.land("notes")
        press(self.sc, "enter")
        out.append(self.grid())
        self.land("tools")
        press(self.sc, "enter")
        out.append(self.grid())
        press(self.sc, "enter")
        out.append(self.grid())
        return out

    def test_at_80(self):
        self.cols, self.rows = 80, 24
        for rows in self.every_page():
            self.frame_holds(rows)

    def test_at_120(self):
        self.cols, self.rows = 120, 34
        for rows in self.every_page():
            self.frame_holds(rows)

    def test_sixty_by_fourteen(self):
        self.cols, self.rows = 60, 14
        for rows in self.every_page():
            self.assertNotIn("too small", "\n".join(rows).lower())


# -- /hooks -----------------------------------------------------------------


class _Hooks(Rig):
    COLS, ROWS = 120, 34

    def setUp(self):
        super().setUp()
        self.fired: list[str] = []
        for p in (
            mock.patch("yvsai.core.sound.find_player", lambda *a: ["pw-play"]),
        ):
            p.start()
            self.addCleanup(p.stop)

    def app(self, **kw):
        base = dict(
            t=theme.get("fool", "night"),
            screen=self.sc,
            settings={"hooks": True, "sounds": True, "sound_after": 10},
            _hooks={k: list(v) for k, v in hooks_mod.DEFAULT_HOOKS.items()},
            _hook=lambda event, **f: self.fired.append(event),
        )
        base.update(kw)
        return NS(**base)

    def open(self, **kw) -> list[str]:
        self.the_app = self.app(**kw)
        run("hooks", self.the_app)
        return self.grid()

    @property
    def dlg(self):
        return self.sc.dialog

    def land(self, key: str) -> None:
        land(self, key)

    def page_rows(self) -> dict:
        return {r.key: r for r in self.dlg.rows()}


class TheEvents(_Hooks):
    def test_title_count_and_placeholder(self):
        rows = self.open()
        top = self.row_with(rows, "┌")
        self.assertIn("Hooks", top)
        self.assertIn("5 events", top)
        self.row_with(rows, "Search hooks…")

    def test_every_event_is_a_row_in_words(self):
        self.open()
        rows = self.page_rows()
        for event in hooks_mod.EVENTS:
            with self.subTest(event):
                self.assertIn(event, rows)
                self.assertNotIn("_", rows[event].label)
                self.assertIsNotNone(rows[event].page)

    def test_a_row_says_what_is_bound(self):
        rows = self.open()
        self.assertIn("settle", self.row_with(rows, "Turn end"))
        self.assertIn("nothing", self.row_with(rows, "Session start"))

    def test_a_handler_that_will_not_run_is_said(self):
        rows = self.open(
            settings={"hooks": True, "sounds": False, "sound_after": 10}
        )
        # The reason, not a bare "off": silence has four causes.
        self.assertIn("sounds are off", self.row_with(rows, "Turn end"))
        self.land("turn_end")
        said = self.dlg.current().said()
        self.assertIn("It does not run here: sounds are off.", said)
        self.assertNotIn("· off", said)

    def test_with_hooks_off_every_event_says_so(self):
        rows = self.open(
            settings={"hooks": False, "sounds": True, "sound_after": 10}
        )
        self.assertIn("hooks are off", self.row_with(rows, "Ask"))
        self.assertIn("nothing", self.row_with(rows, "Session start"))

    def test_search_finds_an_event_by_its_name(self):
        self.open()
        press(self.sc, "turn_end")
        self.assertEqual(self.dlg.current().key, "turn_end")

    def test_reload_sends_its_line_and_closes(self):
        self.open()
        self.land("reload")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/hooks reload"])
        self.assertFalse(self.dlg.is_open)

    def test_the_switches_are_the_settings_rows(self):
        rows = self.open()
        self.row_with(rows, "Switches")
        self.land("sounds")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/set sounds off"])


class AnEventsPage(_Hooks):
    def open_page(self, key="turn_end", **kw) -> list[str]:
        self.open(**kw)
        self.land(key)
        press(self.sc, "enter")
        return self.grid()

    def test_the_page_holds_its_handlers_between_rules(self):
        rows = self.open_page()
        self.assertEqual(self.dlg.page.kind, D.DETAIL)
        self.assertIn("Hooks › Turn end", self.row_with(rows, "┌"))
        text = "\n".join(rows)
        self.assertIn("╌╌╌", text)
        self.assertIn("sound settle", text)
        self.row_with(rows, "Esc to go back")

    def test_test_fires_it_and_stays(self):
        self.open_page()
        self.land("test")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/hooks test turn_end"])
        self.assertTrue(self.dlg.is_open)

    def test_test_says_when_nothing_would_run(self):
        # A test fires what is in force (`Repl._hook` asks `active`),
        # so with sounds off it plays nothing; the row says that rather
        # than promising a chime.
        self.open_page(
            settings={"hooks": True, "sounds": False, "sound_after": 10}
        )
        said = self.page_rows()["test"].said()
        self.assertIn("nothing will happen", said)
        self.assertIn("sounds are off", said)
        self.assertNotIn("a chime plays", said)

    def test_nothing_bound_is_nothing_to_test(self):
        self.open_page("session_end")
        self.assertTrue(self.page_rows()["test"].off)

    def test_esc_comes_back_to_the_event(self):
        self.open_page()
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertIn("Turn end", self.row_with(self.grid(), "❯"))

    def test_why_it_would_not_run(self):
        rows = self.open_page(
            settings={"hooks": False, "sounds": True, "sound_after": 10}
        )
        self.assertIn("hooks are off", self.row_with(rows, "Runs"))

    def test_an_event_with_nothing_bound(self):
        rows = self.open_page("session_end")
        self.assertIn("nothing", self.row_with(rows, "Bound"))

    def test_a_command_hook_is_shown_whole(self):
        hooks = {k: list(v) for k, v in hooks_mod.DEFAULT_HOOKS.items()}
        hooks["approval"] = [
            {
                "type": "command",
                "command": "notify-send yvsai",
                "blocking": True,
            }
        ]
        rows = self.open_page("approval", _hooks=hooks)
        self.row_with(rows, "run notify-send yvsai [blocking]")


class HooksWithNoDialog(_Hooks):
    def test_the_phone_and_a_child_get_the_panel(self):
        panels = []
        import yvsai.commands as C

        real = C.show_panel
        C.show_panel = lambda a, title, lines, **k: panels.append(lines)
        try:
            run("hooks", self.app(_no_dialog=True))
            run("hooks", self.app(screen=None))
        finally:
            C.show_panel = real
        self.assertEqual(len(panels), 2)
        self.assertIn("/hooks test turn_end", "\n".join(panels[0]))
        self.assertFalse(self.dlg.is_open)

    def test_typed_test_still_fires(self):
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        app = self.app()
        app._hook = lambda event, **f: self.fired.append(event)
        run("hooks", app, "test approval")
        self.assertEqual(self.fired, ["approval"])
        self.assertFalse(self.dlg.is_open)


class HooksAtTheseSizes(_Hooks):
    def frame_holds(self, rows: list[str]) -> None:
        self.assertNotIn("too small", "\n".join(rows).lower())
        top = next(i for i, r in enumerate(rows) if "┌" in r)
        floor = next(
            i for i, r in enumerate(rows) if r.lstrip().startswith("└")
        )
        for r in rows[top + 1 : floor]:
            self.assertEqual(r.rstrip()[-1:], "│", r)

    def pages(self) -> list[list[str]]:
        out = [self.open()]
        self.land("turn_end")
        press(self.sc, "enter")
        out.append(self.grid())
        return out

    def test_at_80(self):
        self.cols, self.rows = 80, 24
        for rows in self.pages():
            self.frame_holds(rows)

    def test_at_120(self):
        for rows in self.pages():
            self.frame_holds(rows)

    def test_sixty_by_fourteen(self):
        self.cols, self.rows = 60, 14
        for rows in self.pages():
            self.assertNotIn("too small", "\n".join(rows).lower())


if __name__ == "__main__":
    unittest.main()

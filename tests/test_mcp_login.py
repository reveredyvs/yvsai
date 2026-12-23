"""The user's door: `/mcp login <name>` and `/mcp logout <name>`."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.oauth_stub import Stub, browse, landing  # noqa: E402
from tests.test_mcp_oauth import _Keys  # noqa: E402
from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp import login  # noqa: E402
from yvsai.mcp import oauth as O  # noqa: E402


def _restore(prev):
    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


def _resume_every_stop():
    """What `Repl._submit` clears before a turn, for a test that pressed the
    real stop key: the fetch, the screen, the MCP transports and the file walks
    each hold their stop across calls."""
    from yvsai.core import fetching
    from yvsai.core.screen import private
    from yvsai.mcp.transport import Transport
    from yvsai.tools.builtin import resume_walks

    fetching.resume()
    private.resume()
    Transport.resume_all()
    resume_walks()


class _Login(unittest.TestCase):
    stub_kw: dict = {}
    here = True  # whether a browser runs here

    def setUp(self):
        from yvsai.backend import providers as prov
        from yvsai.mcp.manager import Server, manager
        from yvsai.ui import render, theme

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(_restore, os.environ.get("YVSAI_HOME"))
        os.environ["YVSAI_HOME"] = tmp.name
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")
        self.keys: dict[str, str] = {}
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = _Keys(self.keys)
        self.stub = Stub(**self.stub_kw)
        self.addCleanup(self.stub.close)
        self.mgr = manager
        saved = dict(manager.servers)
        manager.servers.clear()

        def back():
            manager.shutdown()
            manager.servers.clear()
            manager.servers.update(saved)

        self.addCleanup(back)
        manager.servers["notes"] = Server(
            mcp_config.ServerSpec(name="notes", url=self.stub.url)
        )
        manager.save("notes")
        p = mock.patch.object(O, "browser_here", lambda: self.here)
        p.start()
        self.addCleanup(p.stop)
        self.opened: list[str] = []
        self.secrets: list = []
        self.prompts: list[str] = []
        self.browser = browse

    def run_(self, arg: str) -> str:
        from yvsai.commands.mcp import cmd_mcp

        def open_link(url):
            self.opened.append(url)
            threading.Thread(
                target=self.browser, args=(url,), daemon=True
            ).start()
            return True

        def screen_secret(label, timeout=300.0, done=None):
            self.prompts.append(label)
            if self.secrets:
                v = self.secrets.pop(0)
                return v() if callable(v) else v
            if done is not None:
                done.wait(timeout)
            return None

        app = NS(
            t=self.t,
            screen=NS(
                open_link=open_link,
                ask_secret=screen_secret,
                ask_approval=lambda what, why, **k: "once",
            ),
            ask_secret=lambda prompt, note="": screen_secret(note or prompt),
            refresh_mcp_tools=lambda: None,
            _on_prompt_change=lambda: None,
        )
        cmd_mcp(app, arg)
        return self.buf.getvalue()

    def on_disk(self) -> dict:
        return json.loads(mcp_config.config_file().read_text())["mcpServers"]


class LoginSignsInSavesAndStarts(_Login):
    def test_it(self):
        out = self.run_("login notes")
        self.assertEqual(self.on_disk()["notes"]["auth"], "oauth")
        self.assertTrue(self.mgr.servers["notes"].connected)
        self.assertIn("notes", out)
        self.assertIn("signed in", out)
        self.assertIn("mcp.notes.oauth", self.keys)

    def test_where_the_password_is_typed_is_said_first(self):
        out = self.run_("login notes")
        host = urllib.parse.urlsplit(self.stub.base).hostname
        self.assertIn(f"at {host}", out)
        self.assertLess(out.index(f"at {host}"), out.index("signed in"))

    def test_the_link_is_not_printed_where_a_browser_opened_it(self):
        out = self.run_("login notes")
        (link,) = self.opened
        self.assertNotIn(link, out.replace("\n", ""))
        self.assertNotIn("the sign-in link", out)


GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.drafts",
    "https://www.googleapis.com/auth/gmail.labels",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


class TheSignInIsRailRows(_Login):
    """One row a step, as `/subscription` draws it: where the password is
    typed, what it asks for, the browser by its host, and what came of it."""

    stub_kw = {"scopes": GOOGLE_SCOPES}

    def setUp(self):
        super().setUp()
        self.mgr.servers["notes"].wanted_scope = " ".join(GOOGLE_SCOPES)

    def rows(self, out):
        import re

        plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
        return [ln for ln in plain.splitlines() if "┆" in ln]

    def test_one_row_a_step(self):
        out = self.run_("login notes")
        said = "\n".join(self.rows(out))
        for verb in ("Sign in", "Scopes", "Browser", "Server"):
            self.assertIn(f" {verb} ", said)
        host = urllib.parse.urlsplit(self.stub.base).hostname
        self.assertIn(host, said)
        self.assertIn("signed in", said)

    def test_the_scopes_are_one_row_by_their_short_names(self):
        out = self.run_("login notes")
        (row,) = [r for r in self.rows(out) if " Scopes " in r]
        self.assertIn("6", row)
        self.assertIn("gmail.compose", row)
        self.assertNotIn("googleapis.com/auth/gmail", out)

    def test_nothing_but_the_rows(self):
        """Every line the sign-in prints is a rail row, the callback and a link
        that must be copied aside."""
        out = self.run_("login notes")
        loose = [ln for ln in out.splitlines() if ln.strip() and "┆" not in ln]
        self.assertEqual(loose, [])


# The Gmail server's own list is longer and mixes hosts; this is that shape,
# eighteen, one of them Google's bare mail.google.com scope.
EIGHTEEN = ["https://mail.google.com/", "openid"] + [
    f"https://www.googleapis.com/auth/gmail.s{i}" for i in range(16)
]


class EveryScopeIsBehindTheFold(_Login):
    """The row shows a few names; what a sign-in asks for in full is the body
    behind it, every address whole, read off a real transcript."""

    def setUp(self):
        super().setUp()
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        saved = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 80)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)

        def back():
            hook, tr, sink = saved
            render.set_width_hook(hook)
            render.set_transcript(tr)
            render.set_sink(sink)
            render.end_batch()

        self.addCleanup(back)

    def body(self, scopes):
        import re

        self.mgr.servers["notes"].wanted_scope = " ".join(scopes)
        self.run_("login notes")
        blocks = [
            b
            for b in self.tr.blocks.values()
            if b.kind == "output"
            and "Scopes" in re.sub(r"\x1b\[[0-9;]*m", "", b.summary)
        ]
        self.assertEqual(len(blocks), 1)
        return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(blocks[0].lines))

    def test_six(self):
        got = self.body(GOOGLE_SCOPES)
        for scope in GOOGLE_SCOPES:
            self.assertIn(scope, got)

    def test_eighteen_of_two_hosts(self):
        got = self.body(EIGHTEEN)
        for scope in EIGHTEEN:
            self.assertIn(scope, got)


class TheModelsCardStillNamesEveryScope(unittest.TestCase):
    """The attested card is the other reader of `login.card`: its slot wraps
    and scrolls, and a yes there is a yes to standing access, so it keeps every
    scope and the keyring sentence."""

    def plan(self, scopes):
        found = O.Discovered(
            home="https://gmailmcp.googleapis.com/mcp/v1",
            resource="https://gmailmcp.googleapis.com/mcp/v1",
            issuer="https://accounts.google.com",
            authorization_endpoint="https://accounts.google.com/o/oauth2/auth",
            token_endpoint="https://oauth2.googleapis.com/token",
            registration_endpoint="",
            scopes=list(scopes),
        )
        return login.Plan("gmail", found.resource, found, "kept", list(scopes))

    def test_every_scope_can_be_read_back(self):
        text = "\n".join(login.card(self.plan(GOOGLE_SCOPES)))
        prefix = "https://www.googleapis.com/auth/"
        self.assertEqual(text.count(prefix), 1)
        for s in GOOGLE_SCOPES:
            self.assertIn(s[len(prefix) :], text)
        self.assertIn("keyring", text)

    def test_no_shared_prefix_keeps_them_whole(self):
        scopes = ["openid", "https://www.googleapis.com/auth/gmail.send"]
        text = "\n".join(login.card(self.plan(scopes)))
        for s in scopes:
            self.assertIn(s, text)


class ShortScopes(unittest.TestCase):
    def test_a_shared_folder(self):
        self.assertEqual(
            login.short_scopes(GOOGLE_SCOPES[:2]),
            (
                "https://www.googleapis.com/auth/",
                ["gmail.compose", "gmail.drafts"],
            ),
        )

    def test_cut_only_at_a_slash(self):
        """`…/auth/gmail.` is shared too, and cutting there would read as
        `compose` and `drafts`."""
        prefix, names = login.short_scopes(GOOGLE_SCOPES)
        self.assertTrue(prefix.endswith("/"))
        self.assertIn("gmail.send", names)

    def test_nothing_shared(self):
        self.assertEqual(
            login.short_scopes(["read", "write"]), ("", ["read", "write"])
        )

    def test_a_scheme_alone_is_not_a_folder(self):
        """Two hosts share `https://` and no more: "each under https://" on the
        card that is a yes to standing access says nothing."""
        mixed = ["https://mail.google.com/", GOOGLE_SCOPES[0]]
        self.assertEqual(login.short_scopes(mixed), ("", mixed))
        self.assertEqual(login.short_scopes(EIGHTEEN), ("", EIGHTEEN))

    def test_a_host_is_a_folder(self):
        got = login.short_scopes(
            ["https://h.example/a", "https://h.example/b"]
        )
        self.assertEqual(got, ("https://h.example/", ["a", "b"]))


class TheRowsNames(unittest.TestCase):
    def test_names(self):
        self.assertEqual(
            login.scope_names(EIGHTEEN[:4]),
            ["mail.google.com", "openid", "gmail.s0", "gmail.s1"],
        )

    def test_one_scope(self):
        self.assertEqual(
            login.short_scopes(GOOGLE_SCOPES[:1]),
            ("https://www.googleapis.com/auth/", ["gmail.compose"]),
        )


class NoBrowserHereTakesThePastedAddress(_Login):
    here = False

    def test_it(self):
        def paste():
            # The user opens the printed link elsewhere and copies
            # the address it ended on.
            link = [
                w
                for w in self.buf.getvalue().split()
                if w.startswith(self.stub.base + "/authorize")
            ][0]
            return landing(link)

        self.secrets = [paste]
        self.run_("login notes")
        self.assertEqual(self.opened, [])
        self.assertTrue(self.mgr.servers["notes"].connected)


class WhatLoginRefuses(_Login):
    def test_no_name(self):
        self.assertIn("/mcp login <name>", self.run_("login"))

    def test_no_such_server(self):
        self.assertIn("no server named", self.run_("login nope"))

    def test_a_program_started_here(self):
        from yvsai.mcp.manager import Server

        self.mgr.servers["local"] = Server(
            mcp_config.ServerSpec(name="local", command="x")
        )
        out = self.run_("login local")
        self.assertIn("remote", out)
        self.assertNotIn("mcp.local.oauth", self.keys)

    def test_discovery_that_finds_nothing_says_why_and_saves_nothing(self):
        self.stub._as_meta = {"code_challenge_methods_supported": ["plain"]}
        out = self.run_("login notes")
        self.assertIn("S256", out)
        self.assertNotIn("auth", self.on_disk()["notes"])
        self.assertEqual(self.opened, [])


class AServerThatRegistersNobodyAsksForAClientId(_Login):
    stub_kw = {"dcr": False}

    def test_it(self):
        self.secrets = ["my-app", ""]
        out = self.run_("login notes")
        self.assertIn("client id", out)
        self.assertEqual(self.stub.authorized[0]["client_id"], "my-app")
        self.assertTrue(self.mgr.servers["notes"].connected)

    def test_none_given(self):
        self.secrets = ["", ""]
        out = self.run_("login notes")
        self.assertIn("no client id", out)
        self.assertNotIn("mcp.notes.oauth", self.keys)


class ASignInThatCoversMore(_Login):
    def test_the_scopes_asked_are_the_union(self):
        self.run_("login notes")
        s = self.mgr.servers["notes"]
        s.wanted_scope = "admin"
        self.run_("login notes")
        asked = self.stub.authorized[-1]["scope"].split()
        self.assertEqual(sorted(asked), ["admin", "read", "write"])


class EscStopsAWaitingLogin(_Login):
    def test_abort(self):
        self.browser = lambda url: None  # a browser that never comes back
        threading.Timer(0.4, O.abort).start()
        t0 = time.monotonic()
        out = self.run_("login notes")
        self.assertLess(time.monotonic() - t0, 5)
        self.assertIn("stopped", out)
        self.assertNotIn("mcp.notes.oauth", self.keys)

    def test_the_stop_key_s_own_handler_reaches_it(self):
        from yvsai.app import Repl

        self.browser = lambda url: None
        press = NS(_interrupt=threading.Event(), client=None)
        # The real handler pushes into every module that holds a stop
        # across calls, and only `Repl._submit` clears them.
        self.addCleanup(_resume_every_stop)
        threading.Timer(0.4, Repl._on_interrupt, args=(press,)).start()
        t0 = time.monotonic()
        out = self.run_("login notes")
        self.assertLess(time.monotonic() - t0, 5)
        self.assertIn("stopped", out)

    def test_abort_when_nothing_runs_is_nothing(self):
        O.abort()
        self.run_("login notes")
        self.assertIn("mcp.notes.oauth", self.keys)


class Logout(_Login):
    def test_it_forgets_the_tokens_and_stops_the_server(self):
        self.run_("login notes")
        out = self.run_("logout notes")
        self.assertNotIn("mcp.notes.oauth", self.keys)
        self.assertFalse(self.mgr.servers["notes"].connected)
        self.assertIn("signed out", out)
        self.assertIn("/mcp login notes", out)

    def test_not_signed_in(self):
        self.assertIn("not signed in", self.run_("logout notes"))


class AnInstallThatMeetsASignInSignsIn(_Login):
    def setUp(self):
        super().setUp()
        self.mgr.servers.clear()
        mcp_config.config_file().unlink()

    def test_it(self):
        out = self.run_(f"install {self.stub.url} --name notes")
        self.assertEqual(self.on_disk()["notes"]["auth"], "oauth")
        self.assertTrue(self.mgr.servers["notes"].connected)
        self.assertIn("signed in", out)
        self.assertNotIn("token for notes", " ".join(self.prompts))

    def test_a_sign_in_nobody_finished_leaves_it_saved(self):
        self.browser = lambda url: None
        threading.Timer(0.4, O.abort).start()
        out = self.run_(f"install {self.stub.url} --name notes")
        self.assertEqual(self.on_disk()["notes"]["auth"], "oauth")
        self.assertIn("/mcp login notes", out)


class TheModelsInstallLeavesTheSignInToMcpLogin(_Login):
    def setUp(self):
        super().setUp()
        self.mgr.servers.clear()
        mcp_config.config_file().unlink()

    def test_it(self):
        from yvsai.mcp import recipe
        from yvsai.tools import mcp_tools
        from yvsai.tools.mcp_tools import McpInstall

        # The model's door refuses plain http; the stand-in is local,
        # so the plan the card would have shown is put where run reads
        # it.
        plan = recipe.plan(self.stub.url, who="person", name="notes")
        self.assertFalse(plan.error, plan.error)
        mcp_tools._PREPARED[(self.stub.url, "notes")] = (
            time.monotonic(),
            plan,
        )
        self.addCleanup(mcp_tools.forget_prepared)
        out = McpInstall().run(source=self.stub.url, name="notes")
        self.assertFalse(out.startswith("error"), out)
        self.assertIn('mcp_login(server="notes")', out)
        self.assertEqual(self.on_disk()["notes"]["auth"], "oauth")
        self.assertEqual(self.opened, [])


class TheRowSaysWhatItNeeds(_Login):
    """The app should know that some MCP needs a new login: the row says so,
    and the command that fixes it."""

    def rows(self) -> str:
        from yvsai.commands.mcp import _list, _panel_tabs

        app = NS(t=self.t, screen=None)
        _list(app)
        tabs = _panel_tabs(app)
        first = tabs[0] if isinstance(tabs, list) else tabs
        return self.buf.getvalue() + "\n" + repr(first)

    def test_needs_signing_in(self):
        self.mgr.start("notes")
        out = self.rows()
        self.assertIn("needs signing in", out)
        self.assertIn("/mcp login notes", out)

    def test_a_sign_in_that_ran_out_while_it_was_up(self):
        """The server is up when its token runs out and the refresh is refused:
        the row must stop saying it works."""
        self.run_("login notes")
        self.assertTrue(self.mgr.servers["notes"].connected)
        self.stub.expire_all()
        self.stub.refresh.clear()
        _, ok = self.mgr.call("notes", "echo", {"text": "hi"})
        self.assertFalse(ok)
        self.buf.truncate(0)
        self.buf.seek(0)
        out = self.rows()
        self.assertIn("needs signing in", out)
        self.assertIn("/mcp login notes", out)
        self.assertNotIn("enter disables", out)

    def test_a_token_server_names_the_token(self):
        self.keys["mcp.notes"] = "static"
        self.mgr.servers["notes"].spec.token = "${secret:mcp.notes}"
        self.mgr.start("notes")
        out = self.rows()
        self.assertIn("/mcp token notes", out)
        self.assertNotIn("/mcp login", out)


class BootSaysItOnce(_Login):
    """At boot the servers start on a thread after the banner, and a start
    error was traced and nothing else: a server that needs signing in was
    silent until somebody opened /mcp."""

    def boot(self):
        from yvsai.app import Repl
        from yvsai.core.session import Session

        app = NS(
            t=self.t,
            settings={"mcp_mode": "auto"},
            effective_ctx=32768,
            refresh_mcp_tools=lambda: None,
            # The seams the real thread calls beside the sign-in
            # sentence: the doctor's run after a failed start, and
            # the side column.
            _doctor_after=lambda area: None,
            _side_refresh=lambda: None,
        )
        app._say_sign_ins = lambda: Repl._say_sign_ins(app)
        app._boot_say = lambda say, text, held=False: Session._boot_say(
            app, say, text, held
        )
        app._boot_lock = Session._boot_lock
        Repl._start_mcp(app)
        for th in threading.enumerate():
            if th.name == "mcp-start":
                th.join(20)
        return app

    def test_it(self):
        app = self.boot()
        out = self.buf.getvalue()
        self.assertEqual(out.count("notes needs signing in"), 1, out)
        self.assertIn("/mcp login notes", out)
        from yvsai.app import Repl

        Repl._say_sign_ins(app)
        self.assertEqual(self.buf.getvalue().count("needs signing in"), 1)

    def test_while_booting_it_is_held_for_under_the_box(self):
        """The servers start before the banner is painted, and a 401 comes back
        in milliseconds: said straight away the line sat above the wordmark,
        where nothing may be."""
        from yvsai.app import Repl
        from yvsai.core.session import Session
        from yvsai.ui import banner

        self.mgr.start("notes")
        app = NS(t=self.t, _booting=True, _boot_held=None)
        app._boot_say = lambda say, text, held=False: Session._boot_say(
            app, say, text, held
        )
        app._boot_lock = Session._boot_lock
        Repl._say_sign_ins(app)
        self.assertNotIn("needs signing in", self.buf.getvalue())
        self.assertTrue(
            any("needs signing in" in text for _, text in app._boot_held)
        )
        banner.release_held(app)
        self.assertIn("notes needs signing in", self.buf.getvalue())
        self.assertFalse(app._booting)
        self.assertEqual(app._boot_held, [])

    def test_mid_turn_it_is_a_rail_row_and_said_again_after_a_new_expiry(self):
        """Mid-turn a bare line between the band's rows is the salad the
        rendering pass removed: a rail row, which closes the batch."""
        from yvsai.app import Repl
        from yvsai.core.session import Session

        self.mgr.start("notes")
        app = NS(t=self.t, _booting=False)
        app._boot_say = lambda say, text, held=False: Session._boot_say(
            app, say, text, held
        )
        app._boot_lock = Session._boot_lock
        rows = []
        with mock.patch(
            "yvsai.ui.render.notice_row",
            lambda verb, text, t: rows.append((verb, text)),
        ):
            Repl._say_sign_ins(app, mid_turn=True)
            Repl._say_sign_ins(app, mid_turn=True)
            self.assertEqual(len(rows), 1, rows)
            self.assertIn("/mcp login notes", rows[0][1])
            self.mgr.servers["notes"].auth_state = ""
            Repl._say_sign_ins(app, mid_turn=True)
            self.mgr.servers["notes"].auth_state = "sign_in"
            Repl._say_sign_ins(app, mid_turn=True)
        self.assertEqual(len(rows), 2, rows)

    def test_the_repl_says_it_when_a_call_met_it(self):
        from yvsai.app import Repl
        from yvsai.core.session import Session

        self.assertIsNot(Repl._signin_seen, Session._signin_seen)

    def test_a_server_signed_in_says_nothing(self):
        self.run_("login notes")
        self.mgr.shutdown()
        self.buf.truncate(0)
        self.buf.seek(0)
        self.boot()
        self.assertNotIn("needs signing in", self.buf.getvalue())


class TheVerbsAreDeclared(unittest.TestCase):
    def test_login_and_logout(self):
        import yvsai.commands.mcp  # noqa: F401
        from yvsai.commands import get

        cmd = get("mcp")
        self.assertIn("login", cmd.verbs)
        self.assertIn("logout", cmd.verbs)


if __name__ == "__main__":
    unittest.main()

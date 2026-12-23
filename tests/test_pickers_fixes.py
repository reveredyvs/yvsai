from __future__ import annotations

import threading

from yvsai.ui import dialog as D

from tests.dialog_rig import Rig, press, wait_for


def _list_spec() -> D.Spec:
    rows = [
        D.Row(
            "a",
            "Alpha",
            D.ACTION,
            page=lambda: D.Page(
                D.DETAIL,
                "Alpha",
                tabs=[("", [D.back_row()])],
            ),
        ),
        D.Row("b", "Beta", D.ACTION, line=lambda _v: "/beta"),
    ]
    return D.Spec("Things", [("", rows)], placeholder="Search things…")


class ACardKeepsTheKeyboard(Rig):
    """While a card waits for an answer, nothing the dialog does may take the
    keyboard from it: what is typed is the card's, and a key typed into a
    dialog's search is on the screen for anyone to read."""

    def setUp(self):
        super().setUp()
        self.dlg = self.sc.dialog
        self.dlg.open(_list_spec())
        self.assertTrue(self.dlg.focused())

    def ask_from_a_thread(self):
        got: list = []
        t = threading.Thread(
            target=lambda: got.append(self.sc.ask_secret("A key", 5.0)),
            daemon=True,
        )
        t.start()
        self.assertTrue(wait_for(lambda: self.sc._secret is not None))
        self.assertTrue(wait_for(self.card_has_it), "the card took nothing")
        return t, got

    def card_has_it(self) -> bool:
        layout = self.sc.app.layout
        return layout.current_control is self.sc._secret_control

    def page(self) -> D.Page:
        return D.Page(D.DETAIL, "Pushed", tabs=[("", [D.back_row()])])

    def test_a_page_pushed_from_a_thread_leaves_the_card_the_keyboard(self):
        t, got = self.ask_from_a_thread()
        self.dlg.soon(lambda: self.dlg.push(self.page()))
        self.assertTrue(self.card_has_it())
        self.dlg.soon(self.dlg.pop)
        self.assertTrue(self.card_has_it())
        self.dlg.soon(lambda: self.dlg._open_page(self.dlg.rows()[0]))
        self.assertTrue(self.card_has_it())
        press(self.sc, "sk-abc")
        self.assertEqual(self.sc._secret_buf.text, "sk-abc")
        self.assertEqual(self.dlg.filter.text, "")
        press(self.sc, "enter")
        t.join(2.0)
        self.assertEqual(got, ["sk-abc"])
        self.assertTrue(self.dlg.focused(), "the dialog did not get it back")

    def test_a_field_pushed_under_the_card_has_it_after(self):
        t, got = self.ask_from_a_thread()
        field = D.Page(
            D.FIELD,
            "Name",
            field=D.Field("Name", line=lambda v: v),
        )
        self.dlg.soon(lambda: self.dlg.push(field))
        self.assertTrue(self.card_has_it())
        press(self.sc, "enter")
        t.join(2.0)
        self.assertTrue(self.dlg.writing(), "the field did not get it back")

    def test_closing_the_dialog_under_the_card_leaves_it_the_card(self):
        t, got = self.ask_from_a_thread()
        self.dlg.soon(self.dlg.close)
        self.assertTrue(self.card_has_it())
        press(self.sc, "k", "enter")
        t.join(2.0)
        self.assertEqual(got, ["k"])
        layout = self.sc.app.layout
        self.assertIs(layout.current_window, self.sc.input.window)

    def test_typed_keys_never_reach_the_search(self):
        t, got = self.ask_from_a_thread()
        self.dlg.soon(lambda: self.dlg.push(self.page()))
        self.dlg.soon(self.dlg.pop)
        press(self.sc, "sk-test-123456789")
        self.assertEqual(self.dlg.filter.text, "")
        rows = "\n".join(self.grid())
        self.assertNotIn("sk-test", rows)
        press(self.sc, "enter")
        t.join(2.0)


# -- F2 ------------------------------------------------------------------


from tests.test_onboarding_providers import _Picker  # noqa: E402


class EscOnTheDialogsOwnSecretCard(_Picker):
    """Bare `/provider` opens mid-turn, and its "Paste key…" is a row that asks
    for the key on the secret card."""

    def setUp(self):
        super().setUp()
        # The program's own door: the masked card, on this screen.
        self.app.ask_secret = lambda prompt, note="": self.sc.ask_secret(
            note or prompt, 5.0
        )
        self.sc.busy = True

    def to_the_card(self):
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        self.to("Paste key…")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: self.sc._secret is not None))
        return dlg

    def test_esc_cancels_the_paste_and_the_turn_runs_on(self):
        dlg = self.to_the_card()
        press(self.sc, "escape")
        self.assertIsNone(self.sc._secret)
        self.assertEqual(self.stopped, [], "the turn was stopped")
        self.assertTrue(dlg.is_open)
        self.assertEqual(dlg.page.title, "Qwen (Alibaba Cloud)")
        self.assertTrue(wait_for(lambda: "qwen:paste" in dlg.receipts))
        self.assertEqual(self.checks, [])
        self.assertNotIn("qwen", self.store)

    def test_the_footer_says_cancel_and_not_stop(self):
        self.to_the_card()
        line = "".join(t for _s, t in self.sc._status_line())
        self.assertIn("cancel", line)
        self.assertNotIn("stop", line)

    def test_a_card_the_turn_waits_on_still_stops_it(self):
        dlg = self.open()
        got: list = []
        t = threading.Thread(
            target=lambda: got.append(self.sc.ask_secret("A password", 5.0)),
            daemon=True,
        )
        t.start()
        self.assertTrue(wait_for(lambda: self.sc._secret is not None))
        press(self.sc, "escape")
        t.join(2.0)
        self.assertIsNone(self.sc._secret)
        self.assertEqual(self.stopped, [1])
        self.assertTrue(dlg.is_open)


# -- F3 ------------------------------------------------------------------


import http.server  # noqa: E402
import json  # noqa: E402
import unittest  # noqa: E402
import urllib.error  # noqa: E402
from unittest import mock  # noqa: E402

from yvsai.backend import providers as prov  # noqa: E402


class _Hop(http.server.BaseHTTPRequestHandler):
    to = ""
    seen: list = []

    def do_GET(self):  # noqa: N802
        if self.to:
            self.send_response(302)
            self.send_header("Location", self.to + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        type(self).seen.append(dict(self.headers))
        body = json.dumps({"data": [{"id": "m-one"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve(handler) -> tuple[http.server.HTTPServer, str]:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class AKeyIsNeverSentOnAcrossARedirect(unittest.TestCase):
    """No redirect is followed with a key (the doctor's own rule,
    `core/doctor/providers.py`), and a 3xx is an answer that checked nothing.
    """

    KEY = "sk-redirect-me-0123456789"

    def setUp(self):
        class Far(_Hop):
            seen: list = []

        far, far_url = _serve(Far)
        self.addCleanup(far.server_close)
        self.addCleanup(far.shutdown)

        class Near(_Hop):
            to = far_url

        near, near_url = _serve(Near)
        self.addCleanup(near.server_close)
        self.addCleanup(near.shutdown)
        self.far = Far
        self.far_root = f"{far_url}/v1"
        self.root = f"{near_url}/v1"

    def auth_seen_far(self) -> list:
        return [
            v
            for h in self.far.seen
            for k, v in h.items()
            if k.lower() == "authorization"
        ]

    def test_the_check_sends_it_nowhere_and_says_no_tick(self):
        res = prov.check_key("deepseek", self.KEY, base_url=self.root)
        self.assertEqual(self.auth_seen_far(), [])
        self.assertNotIn("✓", res.said)
        self.assertIsNot(res.ok, True)
        self.assertIn("could not be checked", res.said)

    def test_a_refresh_with_the_stored_key_sends_it_nowhere(self):
        p = prov.Provider(name="deepseek", base_url=self.root)
        with self.assertRaises(urllib.error.HTTPError):
            prov.Providers.model_entries(p, timeout=5, key=self.KEY)
        self.assertEqual(self.auth_seen_far(), [])

    def test_the_older_list_door_sends_it_nowhere(self):
        p = prov.Provider(name="deepseek", base_url=self.root)
        with mock.patch.object(prov.Provider, "key", lambda _s: self.KEY):
            with self.assertRaises(urllib.error.HTTPError):
                prov.Providers.list_models(p, timeout=5)
        self.assertEqual(self.auth_seen_far(), [])

    def test_without_a_redirect_the_list_still_answers(self):
        p = prov.Provider(name="deepseek", base_url=self.far_root)
        got = prov.Providers.model_entries(p, timeout=5, key=self.KEY)
        self.assertEqual([m["id"] for m in got], ["m-one"])
        self.assertEqual(self.auth_seen_far(), [f"Bearer {self.KEY}"])


# -- F4 ------------------------------------------------------------------


import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

from tests import sandbox_home  # noqa: E402

MARK = "TRUST-MARKER-0xBEEF the house rules of a clone"


class _Trust(unittest.TestCase):
    """The terminal's answer, set as `trust.install` would set it, and put back
    after."""

    def setUp(self):
        from yvsai.core import trust

        self.trust = trust
        saved = (trust._asking, trust._folder, trust._here)

        def put_back():
            trust._asking, trust._folder, trust._here = saved

        self.addCleanup(put_back)
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-fix-trust-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.work = Path(tempfile.mkdtemp(prefix="yvsai-fix-work-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        (self.work / "AGENTS.md").write_text(f"# Rules\n\n{MARK}\n")

    def terminal(self, withholding: bool) -> None:
        """A terminal that asks, in a folder nobody trusted or one the user
        said yes to."""
        t = self.trust
        if not withholding:
            t.trust(self.work)
        t._asking, t._folder = True, os.path.realpath(self.work)
        t._here = not withholding


class AChildIsLaunchedWithItsTerminalsAnswer(_Trust):
    """A child never called `trust.install`, so `withheld()` was False in every
    child: the trust card's "No, not now."""

    def launched_env(self, asking: bool) -> dict:
        from yvsai.core import agents

        self.terminal(True)
        self.trust._asking = asking
        root = agents.create(goal="the main conversation", depth=0)
        kid = agents.create(
            goal="g", parent=root.id, depth=1, scope=str(self.work)
        )
        with mock.patch("subprocess.Popen") as popen:
            popen.return_value.pid = 4242
            agents.launch(kid)
        return popen.call_args.kwargs.get("env") or {}

    def test_an_asking_terminal_says_so(self):
        self.assertEqual(self.launched_env(True).get("YVSAI_TRUST_ASKS"), "1")

    def test_one_that_does_not_ask_says_nothing_whatever_it_inherited(self):
        with mock.patch.dict(os.environ, {"YVSAI_TRUST_ASKS": "1"}):
            env = self.launched_env(False)
        self.assertNotIn("YVSAI_TRUST_ASKS", env)

    def in_the_work(self):
        from yvsai.core import projectdoc

        t = self.trust
        t._asking, t._folder, t._here = False, "", True
        cwd = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, cwd)
        projectdoc._BLOCK = None
        self.addCleanup(setattr, projectdoc, "_BLOCK", None)
        return projectdoc

    def test_the_child_of_an_asking_terminal_reads_no_untrusted_file(self):
        projectdoc = self.in_the_work()
        self.trust.inherit({"YVSAI_TRUST_ASKS": "1"})
        self.assertTrue(self.trust.withheld())
        self.assertEqual(projectdoc.block(), "")

    def test_a_folder_the_person_trusted_is_read(self):
        projectdoc = self.in_the_work()
        self.trust.trust(self.work)
        self.trust.inherit({"YVSAI_TRUST_ASKS": "1"})
        self.assertFalse(self.trust.withheld())
        self.assertIn(MARK, projectdoc.block())

    def test_the_child_writes_no_list_where_there_is_none(self):
        self.in_the_work()
        from yvsai import paths

        self.trust.inherit({"YVSAI_TRUST_ASKS": "1"})
        self.assertFalse(os.path.lexists(paths.trusted_file()))

    def test_the_suites_switch_still_reads_every_folder(self):
        self.trust.inherit({"YVSAI_TRUST_ASKS": "1", "YVSAI_NO_TRUST": "1"})
        self.assertFalse(self.trust.withheld())

    def test_no_word_from_the_launch_reads_as_trusted(self):
        self.trust.inherit({})
        self.assertFalse(self.trust.withheld())


class _Chat(http.server.BaseHTTPRequestHandler):
    """An OpenAI-shaped stub that keeps every request and answers DONE."""

    protocol_version = "HTTP/1.1"
    bodies: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        b = json.dumps({"data": [{"id": "stub", "context_length": 128000}]})
        self._send("application/json", b.encode())

    def _send(self, ctype: str, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        type(self).bodies.append(json.loads(self.rfile.read(n) or b"{}"))
        out = b""
        for c in (
            {"choices": [{"index": 0, "delta": {"content": "DONE"}}]},
            {
                "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1},
            },
        ):
            out += b"data: " + json.dumps(c).encode() + b"\n\n"
        out += b"data: [DONE]\n\n"
        self._send("text/event-stream", out)


def _system_text(bodies: list) -> str:
    return " ".join(
        str(m.get("content", ""))
        for b in bodies
        for m in b.get("messages", [])
        if m.get("role") == "system"
    )


class ARealChildOfAWithholdingTerminal(_Trust):
    """The whole path: the terminal's answer, `agents.launch`, the child's own
    boot and its first request's system message."""

    def first_request(self, withholding: bool) -> str:
        from yvsai import paths
        from yvsai.core import agents
        from yvsai.store import config_io

        handler = type("H", (_Chat,), {"bodies": []})
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        config_io.save(
            paths.providers_file(),
            {
                "stub": {
                    "base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )
        self.terminal(withholding)
        root = agents.create(goal="the main conversation", depth=0)
        kid = agents.create(
            goal="read the rules",
            parent=root.id,
            depth=1,
            scope=str(self.work),
        )
        # The terminal asks: the suite's switch is not this test's.
        with mock.patch.dict(os.environ):
            os.environ.pop("YVSAI_NO_TRUST", None)
            proc = agents.launch(kid)
        self.addCleanup(proc.kill)
        end = time.monotonic() + 90
        while not handler.bodies and time.monotonic() < end:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        proc.kill()
        proc.wait(10)
        self.assertTrue(handler.bodies, "the child never asked the model")
        return _system_text(handler.bodies[:1])

    def test_withheld_the_brief_carries_no_project_file(self):
        self.assertNotIn(MARK, self.first_request(True))

    def test_trusted_it_does(self):
        self.assertIn(MARK, self.first_request(False))


class AScheduledRunJudgesItsOwnFolder(unittest.TestCase):
    """A `--cron` run installed no gate either, so a task fired in a folder
    nobody trusted read its AGENTS.md into the prompt of a run nobody watches.
    """

    def fire(self, *, trusted: bool, switch: bool = False) -> str:
        from tests.cronfire import Fire

        f = Fire([("text", "VERDICT: ok\nall fine")])
        self.addCleanup(f.close)
        Path(f.work, "AGENTS.md").write_text(f"# Rules\n\n{MARK}\n")
        if trusted:
            Path(f.home, "trusted.json").write_text(
                json.dumps(
                    {"version": 1, "folders": [os.path.realpath(f.work)]}
                )
            )
        with mock.patch.dict(os.environ):
            if not switch:
                os.environ.pop("YVSAI_NO_TRUST", None)
            f.run(prompt="full")
        self.assertTrue(f.seen, f"the run never asked the model: {f.stderr}")
        return _system_text(f.seen[:1])

    def test_untrusted_it_reads_no_project_file(self):
        self.assertNotIn(MARK, self.fire(trusted=False))

    def test_trusted_it_does(self):
        self.assertIn(MARK, self.fire(trusted=True))

    def test_the_suites_switch_reads_it_as_before(self):
        self.assertIn(MARK, self.fire(trusted=False, switch=True))


# -- F5 ------------------------------------------------------------------


from tests.test_pickers_switches import _On, _queue, run  # noqa: E402

# A command of 300 characters, spaces only in its first words, so a row the
# wrap ends on a space is not a row read back short.
LONG = "apt install " + "-".join(f"pkg{i:03d}" for i in range(48))
LONG = LONG[:300]


class TheSudoPageShowsTheWholeCommand(_On):
    """A code line is wrapped by cells now, every character on a row of its own
    width; a short one is one row as before."""

    def page_rows(self, cmd: str) -> list[str]:
        _queue(self, (cmd, "a reason"))
        run("sudo", self.app())
        press(self.sc, "enter")
        rows = self.grid()
        top = next(i for i, r in enumerate(rows) if "!sudo" in r)
        x0 = rows[top].index("!sudo")
        end = next(i for i, r in enumerate(rows) if "Run…" in r)
        out = []
        for r in rows[top:end]:
            body = r[x0:].rstrip().rstrip("│").rstrip()
            if body and not set(body) <= {"─", "╌"}:
                out.append(body)
        return out

    def test_every_character_is_on_the_page_before_run(self):
        self.assertEqual(len(LONG), 300)
        rows = self.page_rows(LONG)
        self.assertGreater(len(rows), 1)
        self.assertIn("!sudo " + LONG, "".join(rows))
        self.assertNotIn("…", "".join(rows))

    def test_no_row_is_wider_than_the_panel(self):
        rows = self.grid()  # nothing open: the width of the screen
        _queue(self, (LONG, "a reason"))
        run("sudo", self.app())
        press(self.sc, "enter")
        for r in self.grid():
            self.assertLessEqual(len(r), self.cols)

    def test_a_short_one_is_one_row_as_before(self):
        rows = self.page_rows("apt update")
        self.assertEqual(rows, ["!sudo apt update"])


# -- F6 ------------------------------------------------------------------


from types import SimpleNamespace  # noqa: E402

from tests.test_onboarding_providers import _Picker as _OnPicker  # noqa: E402


class ARegionChosenWithAKeyKeptIsApplied(_OnPicker):
    """Chosen with a key kept, a region is the provider's address now, and the
    client in use follows it; chosen before any key, it is still held for the
    paste and sends nothing."""

    def setUp(self):
        super().setUp()
        self.intl = prov.PRESETS["qwen"].regions[0][1]
        self.china = prov.PRESETS["qwen"].regions[1][1]
        self.ps.add("qwen", self.intl)
        self.store["qwen"] = "sk-kept"

    def choose_china(self):
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        region = self.to("Region")
        press(self.sc, "right")
        self.assertEqual(region.value(), "China (Beijing)")
        return dlg, region

    def test_the_providers_address_is_the_chosen_one(self):
        self.choose_china()
        self.assertEqual(self.ps.items["qwen"].base_url, self.china)
        fresh = prov.Providers()
        fresh.load()
        self.assertEqual(fresh.items["qwen"].base_url, self.china)

    def test_what_the_row_says_is_where_requests_go(self):
        _dlg, region = self.choose_china()
        host = prov.normalise_root(self.china).split("/")[2]
        self.assertIn(host, region.said())
        self.assertIn(host, self.ps.items["qwen"].base_url)

    def test_the_client_in_use_follows_it(self):
        p = self.ps.items["qwen"]
        self.app.remote = p
        self.app.client = SimpleNamespace(base_url=self.intl.rstrip("/"))
        self.choose_china()
        self.assertEqual(self.app.client.base_url, self.china.rstrip("/"))

    def test_another_providers_client_is_left_alone(self):
        self.app.remote = SimpleNamespace(name="openai")
        self.app.client = SimpleNamespace(base_url="https://api.openai.com/v1")
        self.choose_china()
        self.assertEqual(self.app.client.base_url, "https://api.openai.com/v1")

    def test_choosing_back_puts_it_back(self):
        self.choose_china()
        press(self.sc, "left")
        self.assertEqual(self.ps.items["qwen"].base_url, self.intl)


class ARegionChosenBeforeAnyKeyIsHeld(_OnPicker):
    def test_it_sends_nothing_and_adds_nothing(self):
        self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        self.to("Region")
        press(self.sc, "right")
        self.assertNotIn("qwen", self.ps.items)
        self.assertEqual(self.sent, [])


# -- F7 ------------------------------------------------------------------


from tests.test_onboarding_scope_mcp import (  # noqa: E402
    OTHER,
    SCOPE,
    _PluginHome,
    _Scoped,
    skills_only,
)
from tests.test_plugin_command import _Cmd  # noqa: E402

ELSEWHERE = "github.com/someone/elsewhere"


class RemovingItWhereItIsNotInstalledRemovesNothing(_Scoped, _PluginHome):
    """`store.remove(id, scope=)` narrowed a record only where the scope was
    one of several in `only_in`; any other scope fell through to the whole
    removal."""

    def setUp(self):
        super().setUp()
        self.src = self.plugin(skills_only("p"))

    def test_the_store_refuses_and_keeps_the_record(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            self.put()
        with self.assertRaises(self.store.NotHere) as e:
            self.store.remove("local/p", scope=SCOPE)
        self.assertEqual(e.exception.only_in, [OTHER])
        rec = self.store.load()["local/p"]
        self.assertEqual(rec.only_in, [OTHER])
        self.assertTrue(rec.path.is_dir())

    def test_the_one_project_that_has_it_still_removes_it(self):
        self.put()
        self.assertTrue(self.store.remove("local/p", scope=SCOPE))
        self.assertNotIn("local/p", self.store.load())


class TheCommandSaysWhereItIsAndRemovesNothing(_Cmd):
    def only_for(self, scopes) -> None:
        self.installed_p()
        items = self.store.load()
        items["local/p"].only_in = list(scopes)
        self.store.save(items)

    def test_another_projects_plugin_stays(self):
        self.only_for([ELSEWHERE])
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": SCOPE}):
            out = self.typed(self.app("once"), "/plugin remove p")
        rec = self.store.load().get("local/p")
        self.assertIsNotNone(rec)
        self.assertEqual(rec.only_in, [ELSEWHERE])
        self.assertTrue(rec.path.is_dir())
        self.assertIn("plugin.local.p.API_KEY", self.keys.into)
        # Where it is installed is behind the row now, the row saying
        # what happened.
        self.assertIn("not installed for this project", out)
        self.assertIn("nothing removed", out)

    def test_in_the_project_that_installed_it_it_goes(self):
        self.only_for([SCOPE])
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": SCOPE}):
            out = self.typed(self.app("once"), "/plugin remove p")
        self.assertNotIn("local/p", self.store.load())
        self.assertIn("removed local/p", out)


# -- F8 ------------------------------------------------------------------


import io  # noqa: E402


class _TwoTerminals(unittest.TestCase):
    """Two `Providers` on one file, as two terminals of one home hold it: each
    loaded at its start, each saving what it changed."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-fix-prov-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        seed = prov.Providers()
        seed.add("stub", "http://127.0.0.1:9/v1", model="stub-model")
        seed.add("deepseek", "https://api.deepseek.com/v1", model="chat")
        seed.use("stub")

    def file(self) -> dict:
        from yvsai import paths

        return json.loads(paths.providers_file().read_text())


class ASaveKeepsWhatAnotherTerminalWrote(_TwoTerminals):
    """`save()` wrote this process's whole list, so a terminal started before
    another added a provider erased it at its next save of anything and its key
    stayed in the keyring with no entry."""

    def test_a_provider_added_elsewhere_survives_a_save_here(self):
        a, b = prov.Providers(), prov.Providers()
        a.add("Entrim", "https://api.entrim.example/v1", model="e1")
        b.items["deepseek"].model = "reasoner"
        b.save()
        disk = self.file()
        self.assertIn("Entrim", disk)
        self.assertEqual(disk["Entrim"]["model"], "e1")
        self.assertEqual(disk["deepseek"]["model"], "reasoner")

    def test_one_removed_elsewhere_is_not_brought_back(self):
        a, b = prov.Providers(), prov.Providers()
        with mock.patch.object(prov, "secrets", mock.Mock()):
            a.remove("deepseek")
        self.assertNotIn("deepseek", self.file())
        b.items["stub"].model = "stub-2"
        b.save()
        disk = self.file()
        self.assertNotIn("deepseek", disk)
        self.assertEqual(disk["stub"]["model"], "stub-2")

    def test_the_active_one_is_written_only_by_whoever_chose(self):
        a, b = prov.Providers(), prov.Providers()
        a.use("deepseek")
        b.items["stub"].model = "stub-2"
        b.save()
        self.assertEqual(self.file()["_active"], "deepseek")
        b.use("stub")
        self.assertEqual(self.file()["_active"], "stub")

    def test_a_removal_here_still_removes(self):
        a = prov.Providers()
        with mock.patch.object(prov, "secrets", mock.Mock()):
            a.remove("deepseek")
        self.assertNotIn("deepseek", self.file())
        self.assertIn("stub", self.file())


class AReloadAddsWhatAnotherTerminalAdded(_TwoTerminals):
    def test_it_lists_the_new_one(self):
        a, b = prov.Providers(), prov.Providers()
        a.add("Entrim", "https://api.entrim.example/v1", model="e1")
        self.assertNotIn("Entrim", b.items)
        self.assertEqual(b.refresh(), ["Entrim"])
        self.assertEqual(b.items["Entrim"].model, "e1")
        self.assertIn("Entrim", b.names())

    def test_nothing_moved_reads_nothing(self):
        b = prov.Providers()
        with mock.patch.object(prov.config_io, "load") as load:
            self.assertEqual(b.refresh(), [])
        load.assert_not_called()

    def test_the_one_in_use_and_the_active_name_never_move(self):
        a, b = prov.Providers(), prov.Providers()
        in_use = b.items["stub"]
        a.add("Entrim", "https://api.entrim.example/v1", model="e1")
        a.use("Entrim")
        a.items["stub"].model = "other-model"
        a.save()
        b.refresh()
        self.assertEqual(b.active, "stub")
        self.assertIs(b.items["stub"], in_use)
        self.assertEqual(b.items["stub"].model, "stub-model")
        # And its next save leaves the other terminal's choice.
        b.items["deepseek"].model = "reasoner"
        b.save()
        self.assertEqual(self.file()["_active"], "Entrim")

    def test_one_removed_here_stays_removed(self):
        a, b = prov.Providers(), prov.Providers()
        with mock.patch.object(prov, "secrets", mock.Mock()):
            b.remove("deepseek")
        # A stale copy written back by a racing writer is not taken.
        a.items["deepseek"].model = "stale"
        a.save()
        b.refresh()
        self.assertNotIn("deepseek", b.items)


class TheLiveReloadPicksAProviderUp(_TwoTerminals):
    def setUp(self):
        super().setUp()
        from yvsai.core import livereload
        from yvsai.ui import render, theme

        self.lr = livereload
        livereload.reset()
        self.addCleanup(livereload.reset)
        self.mine = prov.Providers()
        p = mock.patch.object(prov, "providers", self.mine)
        p.start()
        self.addCleanup(p.stop)
        self.app = SimpleNamespace(
            t=theme.get("fool"), remote=self.mine.items["stub"]
        )
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        livereload.prime(self.app)

    def screen(self) -> str:
        import re

        return " ".join(
            re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue()).split()
        )

    def test_one_added_by_another_terminal_is_listed_and_said(self):
        other = prov.Providers()
        other.add("Entrim", "https://api.entrim.example/v1", model="e1")
        other.use("Entrim")
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("Entrim", self.mine.items)
        self.assertIn("+1 provider Entrim", self.screen())
        self.assertEqual(self.mine.active, "stub")
        self.assertIs(self.app.remote, self.mine.items["stub"])

    def test_this_terminals_own_save_says_nothing(self):
        self.mine.items["stub"].model = "stub-2"
        self.mine.save()
        self.lr.check(self.app)
        self.assertEqual(self.screen(), "")

    def test_a_provider_this_terminal_added_is_not_said_again(self):
        self.mine.add("Entrim", "https://api.entrim.example/v1")
        self.lr.check(self.app)
        self.assertEqual(self.screen(), "")


class TheProviderListReadsWhatAnotherTerminalAdded(_OnPicker):
    """The list opens on the file as it is: a provider another terminal of this
    home added, key and models, has its models on its page."""

    def test_its_models_are_on_its_page(self):
        other = prov.Providers()
        q = other.add("qwen", prov.KNOWN["qwen"])
        other.remember_models(q, ["qwen-max", "qwen-plus"])
        self.store["qwen"] = "sk-elsewhere"
        self.assertNotIn("qwen", self.ps.items)
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        self.to("Choose a model")
        press(self.sc, "enter")
        picks = [r.label for r in dlg.rows() if r.kind == D.PICK]
        self.assertEqual(sorted(picks), ["qwen-max", "qwen-plus"])


class TheDialogsReadWhatAnotherTerminalAdded(_TwoTerminals):
    """Bare `/model` and `/provider` read providers.json as they open: the live
    reload runs only at a typed message, so a provider another terminal added
    was missing from both until the next one."""

    def setUp(self):
        super().setUp()
        self.here = prov.Providers()
        p = mock.patch.object(prov, "providers", self.here)
        p.start()
        self.addCleanup(p.stop)
        elsewhere = prov.Providers()
        e = elsewhere.add("Entrim", "https://api.entrim.example/v1")
        elsewhere.remember_models(e, ["e1", "e2"])
        self.assertNotIn("Entrim", self.here.items)

    def labels(self, spec) -> list[str]:
        return [r.label for _n, rs in spec.tabs for r in rs]

    def test_the_provider_dialog_lists_it(self):
        from yvsai.commands import model as M

        spec = M._provider_spec(SimpleNamespace(remote=None))
        self.assertIn("Entrim", self.labels(spec))

    def test_the_model_dialog_lists_its_models(self):
        from yvsai.commands import model as M

        spec = M._model_spec(
            SimpleNamespace(models=[], model=None, remote=None)
        )
        self.assertIn("Entrim", self.here.items)
        rows = [r for _n, rs in spec.tabs for r in rs]
        self.assertTrue(
            [r for r in rows if "e1" in (r.label or "")],
            self.labels(spec),
        )

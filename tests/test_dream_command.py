"""`/dream` and what the bar says while one runs."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests import sandbox_home
from yvsai import paths
from yvsai.core import provenance as P
from yvsai.core.dream import run
from yvsai.core.dream import state
from yvsai.store import db as dbmod
from yvsai.store.memory_pages import Memory
from yvsai.ui import render

OLD = time.time() - 5 * 3600
SCOPE = "proj"


class _Screen:
    def __init__(self):
        self.busy = False
        self.asked: list = []
        self.answer: list[str] = []

    def invalidate(self):
        pass

    def ask_question(self, q, timeout=600.0):
        self.asked.append(q)
        return [(list(self.answer), "")]


class _App:
    def __init__(self, mem):
        self.pages_mem = mem
        self._scope = SCOPE
        self._background_label = ""
        self.screen = _Screen()
        self.settings = {"dream": True, "dream_model": ""}
        self._dream_thread = None
        self.t = None
        self.remote = None

    def _schedule(self, fn):
        fn()

    def effective_ctx(self):
        return 32768

    def _reviewer_client(self, want):
        return None, self.remote, None


class _Cmd(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-dcmd-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        dbmod._db = None
        self.addCleanup(setattr, dbmod, "_db", None)
        self.db = dbmod.db()
        self.mem = Memory(
            global_dir=paths.global_memory_dir(),
            project_dir=paths.project_memory_dir(SCOPE),
            index_path=paths.memory_index_file(SCOPE),
            scope=SCOPE,
        )
        self.addCleanup(self.mem.close)
        self.app = _App(self.mem)
        self.lines: list[str] = []
        for kind in ("info", "error", "warn", "ok"):
            real = getattr(render, kind)
            setattr(
                render,
                kind,
                lambda text, _t=None, _k=kind: self.lines.append(
                    f"{_k}: {text}"
                ),
            )
            self.addCleanup(setattr, render, kind, real)
        real_row = render.result_row

        def row(verb, text, _t=None, *, tail="", mark="", lines=(), **_k):
            kind = "error" if mark == "✗" else "row"
            self.lines.append(f"{kind}: {text} {tail} {' '.join(lines)}")

        render.result_row = row
        self.addCleanup(setattr, render, "result_row", real_row)
        self.saved: list[dict] = []
        patcher = mock.patch(
            "yvsai.store.settings.save_settings",
            lambda s: self.saved.append(dict(s)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.started: list[dict] = []
        real_now = run.dream_now
        run.dream_now = lambda app, **kw: self.started.append(kw)
        self.addCleanup(setattr, run, "dream_now", real_now)

    def dream(self, arg=""):
        from yvsai.commands.memory import cmd_dream

        cmd_dream(self.app, arg)
        return self.lines

    def convo(self, model="", scope=SCOPE):
        sid = self.db.new_session(model=model, scope=scope)
        self.db.add_message(sid, 0, "user", P.user_message("hello there"))
        with self.db._conn():
            self.db._conn().execute(
                "UPDATE sessions SET updated=? WHERE id=?", (OLD, sid)
            )
        return sid


class TheSwitches(_Cmd):
    def test_on_off_flip_the_setting(self):
        self.dream("off")
        self.assertFalse(self.app.settings["dream"])
        self.assertFalse(self.saved[-1]["dream"])
        self.dream("on")
        self.assertTrue(self.app.settings["dream"])
        self.assertTrue(self.saved[-1]["dream"])
        self.assertEqual(self.started, [], "a switch runs nothing")

    def test_model_sets_a_pair_and_default_clears(self):
        from yvsai.backend import providers as prov

        with (
            mock.patch.object(
                prov.providers, "items", {"cliproxy": NS(model="m0")}
            ),
            mock.patch.object(prov.providers, "current", lambda: None),
        ):
            self.dream("model cliproxy:claude-haiku-5-5")
        self.assertEqual(
            self.app.settings["dream_model"], "cliproxy:claude-haiku-5-5"
        )
        with (
            mock.patch.object(prov.providers, "items", {}),
            mock.patch.object(prov.providers, "current", lambda: None),
        ):
            self.dream("model nowhere:x")
        self.assertEqual(
            self.app.settings["dream_model"], "cliproxy:claude-haiku-5-5"
        )
        self.assertTrue(any(ln.startswith("error:") for ln in self.lines))
        self.dream("model default")
        self.assertEqual(self.app.settings["dream_model"], "")

    def test_the_settings_are_declared(self):
        from yvsai.core.params import ALL as by

        self.assertIs(by["dream"].default, True)
        self.assertEqual(by["dream_model"].default, "")
        for name in ("dream", "dream_model"):
            self.assertTrue(by[name].help.strip().endswith("."), name)


class TypedPasses(_Cmd):
    def test_typed_dream_returns_at_once(self):
        self.convo()
        self.dream()
        self.assertEqual(
            self.started, [{"all_projects": False, "send_local": True}]
        )
        self.dream("all")
        self.assertEqual(
            self.started[-1], {"all_projects": True, "send_local": True}
        )

    def test_the_local_card_is_asked_only_when_hosted(self):
        self.convo(model="Local-4B-Q4_K_M")
        self.dream()
        self.assertEqual(
            self.app.screen.asked, [], "a local dream model asks nothing"
        )
        self.assertEqual(self.started[-1]["send_local"], True)
        self.app.remote = NS(name="cliproxy")
        for answer, sent in ((run.SEND, True), (run.SKIP, False)):
            self.app.screen.answer = [answer]
            self.dream()
            self.assertEqual(self.started[-1]["send_local"], sent)
        card = self.app.screen.asked[-1][0]
        self.assertIn("1 conversation", card.question)
        self.assertIn("cliproxy", card.question)
        self.assertEqual(
            [o.label for o in card.options], [run.SEND, run.SKIP, run.STOP]
        )
        before = len(self.started)
        for answer in ([run.STOP], []):
            self.app.screen.answer = answer
            self.dream()
        self.assertEqual(
            len(self.started), before, "stop and no answer start nothing"
        )

    def test_all_counts_the_local_sessions_of_every_project(self):
        self.app.remote = NS(name="cliproxy")
        self.convo(model="Local-4B-Q4_K_M")
        self.convo(model="Local-4B-Q4_K_M", scope="elsewhere")
        self.app.screen.answer = [run.SKIP]
        self.dream("all")
        self.assertIn("2 conversations", self.app.screen.asked[-1][0].question)

    def test_no_memory_runs_nothing(self):
        self.app.pages_mem = None
        self.dream()
        self.assertEqual(self.started, [])


class TheStatus(_Cmd):
    def test_status_says_owed_inbox_aside_error(self):
        self.convo()
        self.convo(scope="elsewhere")
        state.write_inbox(SCOPE, 9, 0, 4, {"cands": [{}, {}]})
        state.save(
            SCOPE,
            {
                "last_run": time.time() - 3600,
                "caught_up": True,
                "aside": ["77:0-4"],
                "held_local": [5, 6],
                "retry_after": time.time() + 3600,
                "last_error": "HTTPError: 402 payment required — " + "x" * 300,
            },
        )
        text = "\n".join(self.dream("status"))
        self.assertIn("on", text)
        self.assertIn("the session's own model", text)
        self.assertIn("1 session owed here", text)
        self.assertIn("elsewhere: 1", text)
        self.assertIn("1 read waiting to be sorted (2 candidates)", text)
        self.assertIn("session 77 from message 0", text)
        self.assertIn("2 conversations that ran on this machine", text)
        self.assertIn("x" * 300, text)
        self.assertIn("retrying after", text)

    def test_status_before_the_catch_up_says_what_it_waits_for(self):
        text = "\n".join(self.dream("status"))
        self.assertIn("never", text)
        self.assertIn("/dream", text)

    def test_a_running_pass_says_how_far(self):
        f = state.dream_dir(SCOPE) / "lock"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            json.dumps(
                {
                    "pid": os.getppid(),
                    "name": "bravo-vega",
                    "step": "reading 3/12",
                }
            )
        )
        text = "\n".join(self.dream("status"))
        self.assertIn("bravo-vega", text)
        self.assertIn("reading 3/12", text)


class TheBar(unittest.TestCase):
    def app(self, **kw):
        import time as _t

        base = dict(
            remote=None,
            model=NS(name="m"),
            effective_ctx=lambda: 32000,
            settings={"ctx": 32000},
            ctx_pct=lambda: 10,
            _agents_count=(_t.monotonic(), 0),
            _count_agents=lambda: 0,
            todo=NS(open_count=lambda: 0),
            _tg=None,
            loop=None,
            screen=NS(width=lambda: 120),
            _peers_here=False,
        )
        base.update(kw)
        return NS(**base)

    def line(self, app):
        from yvsai.ui import status

        return "".join(t for _s, t in status.toolbar(app))

    def test_the_bar_shows_another_terminals_pass(self):
        self.assertIn(
            "☾ dreaming in bravo-vega",
            self.line(self.app(_dream_elsewhere="dreaming in bravo-vega")),
        )
        # This terminal's own pass is the one shown when both are set.
        line = self.line(
            self.app(
                _background_label="dreaming · reading 1/2",
                _dream_elsewhere="dreaming in bravo-vega",
            )
        )
        self.assertIn("dreaming · reading 1/2", line)
        self.assertNotIn("bravo-vega", line)
        self.assertNotIn("☾", self.line(self.app()))


if __name__ == "__main__":
    unittest.main()


class Undo(_Cmd):
    def passed(self, scope=SCOPE, mem=None, name="new-page"):
        from yvsai.core.dream import consolidate as C

        mem = mem or self.mem
        out = C.apply(
            mem,
            [{"op": "write", "name": name, "body": "x", "from": ["c1"]}],
            [
                {
                    "id": "c1",
                    "session": 1,
                    "seq": 1,
                    "at": "2026-11-27 01:00",
                    "about": "project",
                    "kind": "project",
                    "name": name,
                    "body": "x",
                    "source": "model",
                }
            ],
            shown={name},
        )
        path = state.write_inbox(scope, 1, 0, 9, {})
        state.to_done(
            path,
            {"session": 1, "read_at": time.time() - 1, "decisions": out.log},
        )
        st = state.load(scope)
        st["read"] = {"1": 9}
        st["caught_up"] = True
        state.save(scope, st)

    def test_nothing_to_undo_asks_nothing(self):
        lines = self.dream("undo")
        self.assertEqual(self.app.screen.asked, [])
        self.assertTrue(any("nothing to undo" in ln for ln in lines))

    def test_the_card_counts_and_keep_changes_nothing(self):
        self.passed()
        self.app.screen.answer = ["keep"]
        self.dream("undo")
        q = self.app.screen.asked[-1]
        self.assertIn("1 page it wrote", q.question)
        self.assertIn("1 conversation", q.question)
        self.assertIsNotNone(self.mem.read("new-page"))
        self.assertEqual(state.load(SCOPE)["read"], {"1": 9})

    def test_undo_puts_it_back_and_says_what_moved(self):
        self.passed()
        self.app.screen.answer = ["undo"]
        lines = self.dream("undo")
        self.assertIsNone(self.mem.read("new-page"))
        self.assertEqual(state.load(SCOPE).get("read", {}), {})
        self.assertTrue(any("deleted new-page" in ln for ln in lines))
        self.assertTrue(any("/dream" in ln for ln in lines))

    def test_a_card_dismissed_does_nothing(self):
        self.passed()
        self.app.screen.answer = []
        lines = self.dream("undo")
        self.assertIsNotNone(self.mem.read("new-page"))
        self.assertTrue(any("not undone" in ln for ln in lines))

    def test_undo_all_walks_every_project(self):
        self.convo(scope=SCOPE)
        self.convo(scope="other")
        other = Memory(
            global_dir=paths.global_memory_dir(),
            project_dir=paths.project_memory_dir("other"),
            index_path=paths.memory_index_file("other"),
            scope="other",
        )
        self.addCleanup(other.close)
        self.passed()
        self.passed(scope="other", mem=other, name="theirs")
        self.app.screen.answer = ["undo"]
        self.dream("undo all")
        self.assertIn("2 projects", self.app.screen.asked[-1].question)
        self.assertIsNone(self.mem.read("new-page"))
        reopened = Memory(
            global_dir=paths.global_memory_dir(),
            project_dir=paths.project_memory_dir("other"),
            index_path=paths.memory_index_file("other"),
            scope="other",
        )
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.read("theirs"))

    def test_a_running_pass_refuses(self):
        self.passed()
        self.app._dream_thread = NS(is_alive=lambda: True)
        lines = self.dream("undo")
        self.assertEqual(self.app.screen.asked, [])
        self.assertIsNotNone(self.mem.read("new-page"))
        self.assertTrue(any("already running" in ln for ln in lines))


class OnlyTheEndIsPrinted(_Cmd):
    def test_typed_dream_prints_no_start_line(self):
        self.convo()
        self.assertEqual(self.dream(), [])

    def test_status_lists_the_last_pass_s_changes(self):
        state.save(
            SCOPE,
            {
                "last_run": time.time() - 60,
                "last_pass": {
                    "changes": ["wrote gpu-device-facts"],
                    "refused": [
                        "history of x refused: the page has no sections yet"
                    ],
                },
            },
        )
        text = "\n".join(self.dream("status"))
        self.assertIn("wrote gpu-device-facts", text)
        self.assertIn("history of x refused", text)

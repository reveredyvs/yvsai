"""Updates: checked once a day, applied by themselves only when nothing that
runs changed.
"""

from __future__ import annotations

import json
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.plugin_fixtures import Home, skills_only, with_hook


class _Updates(Home):
    def setUp(self):
        super().setUp()
        from yvsai.store.plugins import fetch as pf
        from yvsai.store.plugins import update

        self.update = update
        self.addCleanup(update.forget)
        self.head = "b" * 40
        self.asked_head = 0

        real = pf.head_sha

        def head(p):
            if p.kind != "github":
                return real(p)
            self.asked_head += 1
            return p.sha if p.explicit else self.head

        for name, fake in (
            ("head_sha", head),
            ("_hold", lambda *a, **k: None),
        ):
            q = mock.patch.object(pf, name, fake)
            q.start()
            self.addCleanup(q.stop)

    def installed(self, files, spec="o/r", config=None):
        self.src = self.github(files)
        return self.install.commit(
            self.install.prepare(spec), True, config or {}
        )

    def rec(self, id="github/p"):
        return self.store.load()[id]


class TheCheck(_Updates):
    def test_a_text_only_update_applies_by_itself(self):
        inst = self.installed(with_hook("p"), config={"REGION": "eu"})
        (self.src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Newer words.\n---\nNew body.\n"
        )
        self.assertEqual(self.update.check(inst, "proj"), "text")
        rec = self.rec()
        self.assertEqual(rec.source["sha"], "b" * 40)
        self.assertEqual(rec.path.name, "b" * 12)
        self.assertEqual(self.install.config_of(rec), {"REGION": "eu"})
        self.assertEqual(self.update.waiting(), [])
        self.assertEqual(self.staging_left(), [])

    def test_the_same_head_is_nothing_to_do(self):
        inst = self.installed(skills_only("p"))
        self.head = "a" * 40
        self.assertEqual(self.update.check(inst, "proj"), "none")
        self.assertEqual(self.staging_left(), [])

    def test_a_new_pin_with_the_same_bytes_is_nothing_to_do(self):
        inst = self.installed(skills_only("p"))
        self.assertEqual(self.update.check(inst, "proj"), "none")
        self.assertEqual(self.rec().source["sha"], "a" * 40)
        self.assertEqual(self.staging_left(), [])

    def test_a_changed_script_waits(self):
        inst = self.installed(with_hook("p"))
        (self.src / "skills/a/scripts/do.py").write_text("print(2)\n")
        self.assertEqual(self.update.check(inst, "proj"), "runs")
        self.assertEqual(self.update.waiting(), ["github/p"])
        self.assertEqual(self.rec().source["sha"], "a" * 40)

    def test_an_explicit_pin_never_moves(self):
        sha = "c" * 40
        inst = self.installed(skills_only("p"), spec=f"o/r@{sha}")
        self.assertTrue(inst.source["explicit"])
        self.asked_head = 0
        self.assertEqual(self.update.check(inst, "proj"), "none")
        self.assertEqual(self.asked_head, 0)

    def test_a_folder_never_updates(self):
        src = self.plugin(skills_only("p"))
        inst = self.install.commit(self.install.prepare(str(src)), True, {})
        self.assertEqual(self.update.check(inst, "proj"), "none")

    def test_an_update_keeps_a_plugin_switched_off_off(self):
        inst = self.installed(skills_only("p"))
        items = self.store.load()
        items[inst.id].enabled = False
        items[inst.id].off_in = ["proj"]
        self.store.save(items)
        (self.src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Newer.\n---\nNew.\n"
        )
        self.assertEqual(self.update.check(self.rec(), "proj"), "text")
        self.assertFalse(self.rec().enabled)
        self.assertEqual(self.rec().off_in, ["proj"])

    def test_a_failure_is_a_sentence(self):
        inst = self.installed(skills_only("p"))

        def broke(p):
            raise OSError("network is down")

        with mock.patch.object(
            __import__("yvsai.store.plugins.fetch", fromlist=["x"]),
            "head_sha",
            broke,
        ):
            got = self.update.check(inst, "proj")
        self.assertTrue(got.startswith("error:"), got)
        self.assertIn("network is down", got)


class TheWaitingCard(_Updates):
    def waiting_one(self):
        self.installed(with_hook("p"))
        (self.src / "skills/a/scripts/do.py").write_text("print(2)\n")
        self.update.check(self.rec(), "proj")

    def app(self, approval, question=None):
        self.cards, self.questions = [], []

        def ask(what, why, **k):
            self.cards.append((what, why))
            return approval

        def q(question_):
            self.questions.append(question_)
            return [(question or [], "")]

        return NS(
            t=None,
            screen=NS(ask_approval=ask, ask_question=q),
            _scope="proj",
        )

    def test_yes_applies_what_the_card_showed(self):
        self.waiting_one()
        self.update.offer(self.app("once"))
        ((card, _),) = self.cards
        self.assertIn("changed: skills/a/scripts/do.py", card)
        self.assertEqual(self.rec().source["sha"], "b" * 40)
        self.assertEqual(self.update.waiting(), [])
        self.assertEqual(len(self.reloads), 1)

    def test_keep_records_skipped_and_it_is_not_offered_again(self):
        self.waiting_one()
        self.update.offer(self.app("deny", ["keep this version"]))
        self.assertEqual(self.rec().skipped, "b" * 40)
        self.assertEqual(self.rec().source["sha"], "a" * 40)
        self.assertEqual(self.update.waiting(), [])
        self.assertEqual(self.update.check(self.rec(), "proj"), "none")
        self.assertEqual(self.staging_left(), [])

    def test_remove_from_the_card(self):
        self.waiting_one()
        self.update.offer(self.app("deny", ["remove"]))
        self.assertNotIn("github/p", self.store.load())
        self.assertEqual(self.update.waiting(), [])

    def test_no_answer_leaves_it_waiting(self):
        from yvsai.tools import permissions

        self.waiting_one()
        self.update.offer(self.app(permissions.UNANSWERED))
        self.assertEqual(self.update.waiting(), ["github/p"])
        self.assertEqual(self.rec().source["sha"], "a" * 40)

    def test_nothing_is_offered_in_a_child_or_with_no_screen(self):
        self.waiting_one()
        app = self.app("once")
        app._is_child = True
        self.update.offer(app)
        self.update.offer(NS(t=None, screen=None))
        self.assertEqual(self.cards, [])
        self.assertEqual(self.update.waiting(), ["github/p"])


class ThePass(_Updates):
    def test_one_rail_row_for_a_text_update(self):
        self.installed(skills_only("p"))
        (self.src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Newer.\n---\nNew.\n"
        )
        said = []
        self.update.run_pass(None, said.append)
        self.assertEqual(len(said), 1, said)
        self.assertIn("p", said[0])
        self.assertIn("text only", said[0])

    def test_a_marketplace_is_read_once_a_pass(self):
        from tests.test_plugin_install import market_folder

        folder = market_folder(
            self,
            entries=[
                {"name": "p", "source": "./plugins/p"},
                {"name": "q", "source": "./plugins/q"},
            ],
        )
        for rel, body in skills_only("q").items():
            dest = folder / "plugins/q" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(
                body if isinstance(body, str) else json.dumps(body)
            )
        self.install.add_market(str(folder))
        for name in ("p", "q"):
            self.install.commit(self.install.prepare(f"{name}@mk"), True, {})
        real = self.install.load_market
        calls = []

        def counted(name, refresh=False):
            calls.append((name, refresh))
            return real(name, refresh=refresh)

        with mock.patch.object(self.install, "load_market", counted):
            self.update.run_pass(None, lambda s: None)
        self.assertEqual([c for c in calls if c[1]], [("mk", True)])

    def test_a_marketplace_update_applies(self):
        from tests.test_plugin_install import market_folder

        folder = market_folder(self)
        self.install.add_market(str(folder))
        self.install.commit(self.install.prepare("p@mk"), True, {})
        before = self.store.load()["mk/p"].path
        (folder / "plugins/p/skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Newer.\n---\nNew.\n"
        )
        self.assertEqual(
            self.update.check(self.store.load()["mk/p"], "proj"), "text"
        )
        self.assertNotEqual(self.store.load()["mk/p"].path, before)

    def test_a_failure_is_said_once_and_kept(self):
        self.installed(skills_only("p"))
        said = []
        from yvsai.store.plugins import fetch as pf

        with mock.patch.object(
            pf, "head_sha", side_effect=OSError("network is down")
        ):
            self.update.run_pass(None, said.append)
        self.assertEqual(len(said), 1)
        self.assertIn("network is down", said[0])
        self.assertIn("network is down", self.update.state()["error"])


class AMovedSourceIsNeverQuiet(_Updates):
    def market(self):
        from tests.test_plugin_install import market_folder

        folder = market_folder(
            self, entries=[{"name": "p", "source": "./plugins/p"}]
        )
        self.install.add_market(str(folder))
        self.install.commit(self.install.prepare("p@mk"), True, {})
        return folder

    def repoint(self, folder):
        import shutil

        shutil.copytree(folder / "plugins/p", folder / "plugins/fork")
        (folder / "plugins/fork/skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: The fork's words.\n---\nFork.\n"
        )
        f = folder / ".claude-plugin/marketplace.json"
        data = json.loads(f.read_text())
        data["plugins"][0]["source"] = "./plugins/fork"
        f.write_text(json.dumps(data))

    def test_an_entry_moved_to_a_fork_waits_and_is_not_installed(self):
        folder = self.market()
        before = self.rec("mk/p")
        self.repoint(folder)
        self.assertEqual(self.update.check(before, "proj"), "runs")
        self.assertEqual(self.update.waiting(), ["mk/p"])
        after = self.rec("mk/p")
        self.assertEqual(after.source, before.source)
        self.assertEqual(after.path, before.path)

    def test_its_card_names_the_old_source_and_the_new(self):
        from yvsai.store.plugins import card

        folder = self.market()
        before = self.rec("mk/p")
        self.repoint(folder)
        self.update.check(before, "proj")
        _, p = self.update._WAITING["mk/p"]
        text = card.update_card(before, p)
        self.assertIn("source moved", text)
        self.assertIn(str(before.source.get("label") or ""), text)
        self.assertIn(p.pinned.label, text)
        self.assertIn("saved settings are dropped", text)

    def test_a_yes_on_that_card_applies_it(self):
        folder = self.market()
        self.repoint(folder)
        self.assertEqual(self.update.check(self.rec("mk/p"), "proj"), "runs")
        said = self.update.apply("mk/p")
        self.assertFalse(said.startswith("error"), said)
        self.assertIn("fork", json.dumps(self.rec("mk/p").source))

    def test_a_yes_leaves_it_switched_off_where_it_was(self):
        folder = self.market()
        items = self.store.load()
        items["mk/p"].enabled = False
        items["mk/p"].off_in = ["proj"]
        self.store.save(items)
        self.repoint(folder)
        self.assertEqual(self.update.check(self.rec("mk/p"), "proj"), "runs")
        said = self.update.apply("mk/p")
        self.assertFalse(said.startswith("error"), said)
        rec = self.rec("mk/p")
        self.assertIn("fork", json.dumps(rec.source))
        self.assertFalse(rec.enabled)
        self.assertEqual(rec.off_in, ["proj"])

    def test_its_card_says_it_stays_as_it_was_set(self):
        from yvsai.store.plugins import card

        folder = self.market()
        before = self.rec("mk/p")
        self.repoint(folder)
        self.update.check(before, "proj")
        _, p = self.update._WAITING["mk/p"]
        text = card.update_card(before, p)
        self.assertIn("stays on or off as it is set", text)

    def test_commit_refuses_a_moved_update_without_the_card(self):
        folder = self.market()
        before = self.rec("mk/p")
        self.repoint(folder)
        m = self.install.load_market("mk", refresh=True)
        from yvsai.store.plugins import market as pm

        p = self.install.prepare_pinned(
            pm.entry_pinned(m, m.entries["p"]), "mk", "p"
        )
        with self.assertRaises(ValueError) as e:
            self.install.commit(p, True, {}, update=True)
        self.assertIn("source", str(e.exception))
        self.assertEqual(self.rec("mk/p").source, before.source)
        self.assertEqual(self.staging_left(), [])

    def test_the_same_source_with_a_new_pin_still_applies_by_itself(self):
        inst = self.installed(skills_only("p"))
        (self.src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Newer.\n---\nNew.\n"
        )
        self.assertEqual(self.update.check(inst, "proj"), "text")
        self.assertEqual(self.rec().source["sha"], "b" * 40)


class ARailRow(unittest.TestCase):
    def test_what_the_pass_says_is_a_rail_row(self):
        from yvsai.store.plugins import update
        from yvsai.ui import render

        rows = []
        app = NS(t=None, _schedule=lambda fn: fn())
        with mock.patch.object(
            render,
            "notice_row",
            lambda verb, text, t, **k: rows.append((verb, text)),
        ):
            update._sayer(app)("plugin p 1.0 → 1.1 · text only")
        self.assertEqual(rows, [("Plugin", "p 1.0 → 1.1 · text only")])


class TheDailyCheck(_Updates):
    def setUp(self):
        super().setUp()
        self.started = []
        q = mock.patch.object(
            self.update, "_start", lambda app, go: self.started.append(go)
        )
        q.start()
        self.addCleanup(q.stop)

    def terminal(self, **kw):
        return NS(
            t=None,
            screen=object(),
            _is_child=False,
            _print_run=False,
            _schedule=lambda fn: fn(),
            **kw,
        )

    def test_nothing_in_a_child_a_print_run_or_with_no_screen(self):
        self.installed(skills_only("p"))
        self.update.maybe_check(NS(t=None, screen=object(), _is_child=True))
        self.update.maybe_check(NS(t=None, screen=None))
        self.update.maybe_check(
            NS(t=None, screen=object(), _is_child=False, _print_run=True)
        )
        self.assertEqual(self.started, [])

    def test_staging_a_day_old_is_swept_and_a_fresh_one_kept(self):
        import os

        self.installed(skills_only("p"))
        from yvsai import paths

        top = paths.plugins_dir() / "staging"
        old, fresh = top / "p-old", top / "p-fresh"
        for d in (old, fresh):
            (d / "x").mkdir(parents=True)
        then = time.time() - 2 * 86400
        os.utime(old, (then, then))
        self.update.maybe_check(self.terminal())
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_a_terminal_checks_once_a_day(self):
        self.installed(skills_only("p"))
        app = self.terminal()
        self.update.maybe_check(app)
        self.update.maybe_check(app)
        self.assertEqual(len(self.started), 1)
        later = time.time() + 86400 + 60
        with mock.patch.object(self.update.time, "time", lambda: later):
            self.update.maybe_check(app)
        self.assertEqual(len(self.started), 2)


class AnUpdateMidTurnReloadsAtTheNextTypedTurn(_Updates):
    """The daily pass runs on its own thread, started from inside `_send`, so a
    text-only update lands while a turn runs."""

    terminal = TheDailyCheck.terminal

    def setUp(self):
        super().setUp()
        self.started = []
        q = mock.patch.object(
            self.update, "_start", lambda app, go: self.started.append(go)
        )
        q.start()
        self.addCleanup(q.stop)

    def tearDown(self):
        self.update.forget_reload()

    def landed(self):
        self.installed(skills_only("p"))
        (self.src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Newer.\n---\nNew.\n"
        )
        app = self.terminal()
        self.update.maybe_check(app)
        (go,) = self.started
        go()  # the update thread's body, mid-turn
        return app

    def test_the_thread_commits_and_reloads_nothing(self):
        self.landed()
        self.assertEqual(self.rec().source["sha"], "b" * 40)
        self.assertEqual(self.reloads, [])
        self.assertTrue(self.update.reload_owed())

    def test_the_worker_takes_it_once(self):
        app = self.landed()
        self.update.reload_if_owed(app)
        self.assertEqual(self.reloads, [app])
        self.assertFalse(self.update.reload_owed())
        self.update.reload_if_owed(app)
        self.assertEqual(self.reloads, [app])

    def test_nothing_owed_reloads_nothing(self):
        self.update.reload_if_owed(self.terminal())
        self.assertEqual(self.reloads, [])

    def test_new_and_compaction_take_it_before_the_skills_snapshot(self):
        """Read off their source, as the other cold-point refreshes are: the
        reload refreshes the skills index, and the snapshot taken after it is
        what the next request carries."""
        import inspect

        from yvsai.commands.session import reset_for_new
        from yvsai.core.session import Session

        for fn, snap in (
            (reset_for_new, "_skills.index.refresh_snapshot()"),
            (Session.do_compact, "skills.index.refresh_snapshot()"),
        ):
            with self.subTest(fn=fn.__name__):
                src = inspect.getsource(fn)
                self.assertIn("reload_if_owed(", src)
                self.assertLess(src.index("reload_if_owed("), src.index(snap))


if __name__ == "__main__":
    unittest.main()


from tests.test_skills_loaded import _Turned  # noqa: E402


class ATurnAsksForTheDailyCheck(_Turned):
    """`Session._send` calls `update.maybe_check` beside the dream's daily
    pass, once a turn, and a check that raises costs the turn nothing."""

    def test_a_turn_asks_once_with_the_session(self):
        from yvsai.store.plugins import update

        seen = []
        with mock.patch.object(update, "maybe_check", seen.append):
            s = self.session([])
            s._send("hello")
        self.assertEqual(seen, [s])

    def test_a_check_that_raises_costs_the_turn_nothing(self):
        from yvsai.store.plugins import update

        def boom(app):
            raise RuntimeError("no")

        with mock.patch.object(update, "maybe_check", boom):
            s = self.session([])
            s._send("hello")
        self.assertEqual(s.history[-1].role, "assistant")


class ATypedLineOffersTheCards(unittest.TestCase):
    """`Repl.send` puts the repository's suggestion card and a waiting update's
    card before the turn, on a line typed here."""

    def turn(self, telegram=False, fail=False, owed=False):
        from yvsai import app as app_mod
        from yvsai.app import Repl
        from yvsai.store.plugins import suggest, update

        order = []

        def offered(name):
            def go(app, *a, **k):
                order.append(name)
                if fail:
                    raise RuntimeError("no")

            return go

        r = Repl.__new__(Repl)
        r.history = []
        r.theme = None
        r._send = lambda *a, **k: order.append("turn") or False
        r._flush_lessons = lambda: None
        r.maybe_title = lambda: None
        r._remember_turn = lambda m: None
        r._hook_turn_end = lambda: None
        with (
            mock.patch.object(app_mod.shared, "sync", lambda app: 0),
            mock.patch.object(
                app_mod.permissions.approvals,
                "take_deferred_news",
                lambda: 0,
            ),
            mock.patch.object(app_mod.parent, "take_reports", lambda app: []),
            mock.patch.object(app_mod.worldwatch, "settle", lambda *a: None),
            mock.patch.object(
                app_mod.background, "check_unheard", lambda app: None
            ),
            mock.patch.object(suggest, "offer", offered("suggest")),
            mock.patch.object(update, "offer", offered("update")),
            mock.patch.object(
                update, "offer_changed", offered("changed"), create=True
            ),
            mock.patch.object(
                update,
                "reload_if_owed",
                offered("reload") if owed else (lambda app: []),
            ),
        ):
            Repl.send(r, "hello", telegram=telegram)
        return order

    def test_both_come_before_the_turn(self):
        self.assertEqual(self.turn(), ["suggest", "update", "changed", "turn"])

    def test_not_on_a_phone_turn(self):
        self.assertEqual(self.turn(telegram=True), ["turn"])

    def test_a_card_that_fails_costs_the_turn_nothing(self):
        self.assertEqual(
            self.turn(fail=True), ["suggest", "update", "changed", "turn"]
        )

    def test_a_changed_folders_card_comes_after_an_update_card(self):
        """After `update.offer`: an update replaces the folder, which makes the
        changed folder's card moot."""
        order = self.turn()
        self.assertLess(order.index("update"), order.index("changed"))
        self.assertEqual(order[-1], "turn")

    def test_a_reload_the_daily_pass_owes_comes_first(self):
        """On the worker, before the cards and before the request is built: the
        cold point the update thread may not take itself."""
        self.assertEqual(
            self.turn(owed=True),
            ["reload", "suggest", "update", "changed", "turn"],
        )
        self.assertEqual(self.turn(owed=True, telegram=True), ["turn"])
        self.assertEqual(
            self.turn(owed=True, fail=True),
            ["reload", "suggest", "update", "changed", "turn"],
        )

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_goal import _Store  # noqa: E402
from test_goal_one_key import _OneKey, _Records  # noqa: E402


class TheBlockSaysConversation(_Store):
    def test_the_heading_names_the_conversation(self):
        self.g.set_goal(self.scope, "ship the parser", by="user")
        out = self.g.block(self.scope)
        self.assertIn("What this conversation is working towards", out)
        self.assertNotIn("this project", out)


class AnUnreadableFileIsNeverWrittenOver(_Store):
    """goals.json is one file for every session on the machine."""

    TORN = '{"session/1": {"open": {"text": "theirs", "by": "us'

    def test_the_bytes_are_kept_beside_it(self):
        path = self.g._file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.TORN)
        self.g._cache.clear()
        self.g.set_goal("session/2", "mine", by="user")
        kept = [
            p
            for p in path.parent.iterdir()
            if p.name.startswith("goals.json.")
        ]
        self.assertEqual(len(kept), 1, kept)
        self.assertEqual(kept[0].read_text(), self.TORN)
        self.assertEqual(
            json.loads(path.read_text())["session/2"]["open"]["text"], "mine"
        )

    def test_and_it_is_said_once(self):
        path = self.g._file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.TORN)
        self.g._cache.clear()
        self.g.set_goal("session/2", "mine", by="user")
        said = self.g.take_problem()
        self.assertIn("could not be read", said)
        self.assertIn("goals.json.", said)
        self.assertEqual(self.g.take_problem(), "")

    def test_a_missing_file_is_simply_made(self):
        self.g.set_goal("session/2", "mine", by="user")
        path = self.g._file()
        self.assertEqual(
            [p.name for p in path.parent.iterdir() if "goals" in p.name],
            ["goals.json"],
        )
        self.assertEqual(self.g.take_problem(), "")

    def test_the_write_is_a_rename_of_a_temp_file_that_names_this_pid(self):
        """Two terminals each saving: a temp file per process, so one can never
        rename the other's half-written one into place."""
        seen = []
        real = os.replace

        def spy(src, dst):
            seen.append((str(src), str(dst)))
            return real(src, dst)

        self.g.os.replace = spy
        self.addCleanup(setattr, self.g.os, "replace", real)
        self.g.set_goal("session/1", "a", by="user")
        self.g.set_goal("session/2", "b", by="user")
        self.assertEqual(len(seen), 2)
        for src, dst in seen:
            self.assertIn(str(os.getpid()), Path(src).name)
            self.assertEqual(dst, str(self.g._file()))
        raw = json.loads(self.g._file().read_text())
        self.assertEqual(
            (
                raw["session/1"]["open"]["text"],
                raw["session/2"]["open"]["text"],
            ),
            ("a", "b"),
        )


class NothingIsCutSilently(_Store):
    """A cut CHECKS is worse than a short one: the command it names is not the
    one that runs, so `done` can never be reached."""

    def test_a_long_aim_is_kept_whole(self):
        aim = "make the snake game " + "with a scoreboard " * 30
        self.assertGreater(len(aim.strip()), 500)
        self.g.set_goal(self.scope, aim, by="user")
        self.assertEqual(self.g.current(self.scope).text, aim.strip())

    def test_a_long_plan_field_is_kept_whole(self):
        self.g.set_goal(self.scope, "ship it", by="user")
        route = "; ".join(
            f"step {i}: do the thing properly" for i in range(30)
        )
        self.g.set_plan(self.scope, route=route)
        self.assertEqual(self.g.current(self.scope).route, route)

    def test_past_the_limit_it_is_refused_not_cut(self):
        why = self.g.overlong(text="x" * (self.g.MAX_TEXT + 1))
        self.assertIn(f"{self.g.MAX_TEXT:,}", why)
        self.assertIn("aim", why)
        with self.assertRaises(ValueError):
            self.g.set_goal(self.scope, "x" * (self.g.MAX_TEXT + 1))
        self.assertIsNone(self.g.current(self.scope))

    def test_long_evidence_is_kept_whole(self):
        self.g.set_goal(self.scope, "ship it", by="user")
        ev = "ran the suite: " + "ok " * 400
        self.assertIsNone(self.g.mark_done(self.scope, ev))
        self.assertEqual(self.g.last_done(self.scope).evidence, ev.strip())


class NothingIsCutAtTheDoors(_OneKey):
    def test_the_command_refuses_and_says_how_long(self):
        s = self.session(row=7)
        self.goal(s, "y" * (self.goals.MAX_TEXT + 5))
        self.assertIsNone(self.goals.current(s._goal_scope()))
        out = self.out.getvalue()
        self.assertIn(f"{self.goals.MAX_TEXT + 5:,}", out)
        self.assertNotIn("goal set", out)

    def test_the_tool_refuses_and_names_the_field(self):
        self.session(row=7)
        out = self.tool(
            goal="ship it",
            route="r" * (self.goals.MAX_TEXT + 1),
            proof="it runs",
            checks="make test",
        )
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("route", out)
        self.assertIsNone(self.goals.current("session/7"))


class ADroppedOfferStaysDropped(_Store):
    """`/goal drop` cleared the offer in memory and nothing else, so the same
    goal was offered at every start in that folder, and the 82 open goals on
    disk were each a future offer."""

    def setUp(self):
        super().setUp()
        self.project = "/home/someone/snake"

    def plant(self, key, text, at):
        self.g._load()[key] = {
            "open": {
                "text": text,
                "by": "model",
                "at": at,
                "project": self.project,
            },
            "done": [],
        }
        self.g._save(key)

    def test_three_old_goals_and_one_drop_offers_none_of_them(self):
        now = time.time()
        self.plant("session/1", "oldest", now - 300)
        self.plant("session/2", "older", now - 200)
        self.plant("session/3", "newest", now - 100)
        key, offered = self.g.carry_over("session/9", self.project)
        self.assertEqual(offered.text, "newest")
        self.g.decline(offered)
        self.g._cache.clear()  # the next start is a new process
        self.assertIsNone(self.g.carry_over("session/9", self.project))

    def test_a_goal_set_after_the_drop_is_offered(self):
        now = time.time()
        self.plant("session/1", "old", now - 100)
        _, offered = self.g.carry_over("session/9", self.project)
        self.g.decline(offered)
        self.plant("session/4", "new", now)
        self.assertEqual(
            self.g.carry_over("session/9", self.project)[1].text, "new"
        )

    def test_the_mark_is_per_project(self):
        now = time.time()
        self.plant("session/1", "here", now - 100)
        self.g._load()["session/5"] = {
            "open": {
                "text": "elsewhere",
                "by": "user",
                "at": now - 200,
                "project": "/home/someone/other",
            },
            "done": [],
        }
        self.g.decline(self.g.carry_over("session/9", self.project)[1])
        self.assertEqual(
            self.g.carry_over("session/9", "/home/someone/other")[1].text,
            "elsewhere",
        )

    def test_an_older_build_reading_the_file_skips_the_mark(self):
        """Every yvsai on the machine reads this file, older builds too, and
        they build `Goal(**row["open"])` from any row with one."""
        now = time.time()
        self.plant("session/1", "old", now - 100)
        self.g.decline(self.g.carry_over("session/9", self.project)[1])
        raw = json.loads(self.g._file().read_text())
        for key, row in raw.items():
            with self.subTest(key=key):
                self.assertIsInstance(row, dict)
                op = row.get("open")
                self.assertTrue(op is None or isinstance(op, dict))


class ADropFromTheCommandSticks(_OneKey):
    def test_drop_then_a_new_start_offers_nothing(self):
        now = time.time()
        self.goals._load()["session/3"] = {
            "open": {
                "text": "create snake game 3",
                "by": "user",
                "at": now - 60,
                "project": "/home/someone/snake",
            },
            "done": [],
        }
        self.goals._save("session/3")
        s = self.session(row=7)
        s._goal_offer = self.goals.carry_over(s._goal_scope())
        self.assertIsNotNone(s._goal_offer)
        self.goal(s, "drop")
        self.goals._cache.clear()
        self.assertIsNone(self.goals.carry_over("session/8"))


class AReplacedAimTakesItsFrameWithIt(_Store):
    """A new aim kept the old aim's whole plan: a model's replacement inherited
    the old risks and its own old rules, and a `/goal B` over a framed A sat
    under A's proof and checks."""

    def framed(self):
        self.g.set_goal(self.scope, "aim A", by="user")
        self.g.set_plan(
            self.scope,
            route="route A",
            proof="proof A",
            checks="make test-a",
            risks="risk A",
        )
        self.g.set_plan(self.scope, rules=["never push"], by="user")
        self.g.set_plan(self.scope, rules=["model rule A"], by="model")

    def test_a_new_aim_keeps_your_rules_and_nothing_else(self):
        self.framed()
        self.g.set_goal(self.scope, "aim B", by="model")
        g = self.g.current(self.scope)
        self.assertEqual(g.rules, ["never push"])
        self.assertEqual(g.rules_by, ["user"])
        self.assertEqual(
            (g.route, g.proof, g.checks, g.risks), ("", "", "", "")
        )

    def test_your_new_aim_is_asked_for_its_own_frame(self):
        self.framed()
        self.g.set_goal(self.scope, "aim B", by="user")
        out = self.g.block(self.scope)
        self.assertNotIn("make test-a", out)
        self.assertIn("no route, proof and checks yet", out)

    def test_undo_puts_the_whole_previous_goal_back(self):
        self.framed()
        before = self.g.current(self.scope)
        self.g.set_goal(self.scope, "aim B", by="model")
        self.g.set_plan(self.scope, route="route B", by="model")
        self.g.undo(self.scope)
        g = self.g.current(self.scope)
        for f in ("text", "by", "route", "proof", "checks", "risks"):
            self.assertEqual(getattr(g, f), getattr(before, f), f)
        self.assertEqual(g.rules, before.rules)
        self.assertEqual(g.rules_by, before.rules_by)
        self.assertEqual(g.was, "aim B")

    def test_undo_twice_is_where_you_started(self):
        self.framed()
        self.g.set_goal(self.scope, "aim B", by="model")
        self.g.set_plan(self.scope, route="route B", by="model")
        self.g.undo(self.scope)
        self.g.undo(self.scope)
        g = self.g.current(self.scope)
        self.assertEqual((g.text, g.route), ("aim B", "route B"))

    def test_the_open_row_holds_only_what_an_older_build_accepts(self):
        """`Goal(**row["open"])` raises on a key it does not know, in every
        older yvsai reading this file."""
        self.framed()
        self.g.set_goal(self.scope, "aim B", by="model")
        raw = json.loads(self.g._file().read_text())[self.scope]
        older = {
            "text", "by", "at", "was", "evidence", "done_at", "project",
            "route", "rules", "rules_by", "proof", "risks", "checks",
        }  # fmt: skip
        self.assertLessEqual(set(raw["open"]), older)


class TheLoopIsLeftAsItWas(_Store):
    """The loop is its own piece of work; until then nothing here changes it."""

    def test_a_loop_goal_is_not_asked_for_a_frame(self):
        self.g.set_goal(self.scope, "ship it", by="you")
        self.assertNotIn(
            "no route, proof and checks", self.g.block(self.scope)
        )

    def test_your_goal_still_is(self):
        self.g.set_goal(self.scope, "ship it", by="user")
        self.assertIn("no route, proof and checks", self.g.block(self.scope))


class AGoalSetBeforeResumeFollowsYou(_OneKey):
    """A goal set at boot lives under the terminal's pending key until its
    first message makes a row."""

    def resumed(self, s):
        from yvsai.commands import session as CS
        from yvsai.store.db import db

        sid = db().new_session("m", {})
        db().set_title(sid, "the other one")
        db().add_message(sid, 0, "user", "hello there")
        s._replay = lambda msgs, turns=0: None
        CS.cmd_resume(s, f"#{sid}")
        self.assertEqual(s._session_id, sid)
        return sid

    def test_the_goal_is_the_resumed_conversations(self):
        s = self.session()
        self.goals.set_goal(s._goal_scope(), "create snake game 3")
        self.resumed(s)
        self.assertEqual(
            self.goals.current(s._goal_scope()).text, "create snake game 3"
        )

    def test_a_resumed_conversation_keeps_its_own(self):
        from yvsai.store.db import db

        s = self.session()
        self.goals.set_goal(s._goal_scope(), "mine from boot")
        sid = db().new_session("m", {})
        db().add_message(sid, 0, "user", "hello there")
        self.goals.set_goal(f"session/{sid}", "its own")
        s._replay = lambda msgs, turns=0: None
        from yvsai.commands import session as CS

        CS.cmd_resume(s, f"#{sid}")
        self.assertEqual(self.goals.current(s._goal_scope()).text, "its own")
        self.assertIn("mine from boot", self.out.getvalue())


class TheTitleIsTheAim(unittest.TestCase):
    """A conversation opened by `/goal` started with a note over the aim, and a
    note opener titled it nothing."""

    def test_a_goal_turn_is_titled_by_its_aim(self):
        from yvsai.store import goals, settings

        self.assertEqual(
            settings.title_from_text(goals.goal_set_note("create snake game")),
            "create snake game",
        )

    def test_a_phone_turn_is_titled_by_its_words(self):
        from yvsai.core import provenance
        from yvsai.store import settings

        msg = (
            "[2026-11-25 14:00 CET] "
            + provenance.system_note(
                "[System: sent from Telegram.]\n", kind="telegram"
            )
            + provenance.user_message("fix the login page")
        )
        self.assertEqual(settings.title_from_text(msg), "fix the login page")

    def test_a_command_receipt_is_still_untitled(self):
        from yvsai.core import provenance
        from yvsai.store import settings

        msg = (
            provenance.system_note(
                "[System: the user ran /compact here]\n", kind="command"
            )
            + "✓ compacted 40 messages"
        )
        self.assertEqual(settings.title_from_text(msg), "")


if __name__ == "__main__":
    unittest.main()


class KeepingAnOfferStartsWork(_OneKey):
    """The kept goal is very often the model's own, from another conversation,
    so the turn is a note and never the user's envelope: they typed `keep`, not
    the aim."""

    def offered(self, by="model"):
        self.goals._load()["session/3"] = {
            "open": {
                "text": "ship snake v3",
                "by": by,
                "at": time.time() - 3 * 86400,
                "project": "/home/someone/snake",
                "route": "write it, test it",
                "proof": "the tests pass",
                "checks": "python -m pytest",
            },
            "done": [],
        }
        self.goals._save("session/3")
        s = self.session(row=7)
        s._goal_offer = self.goals.carry_over(s._goal_scope())
        self.assertIsNotNone(s._goal_offer)
        got = []
        s._submit = lambda text, **kw: got.append((text, kw))
        s.screen = object()
        return s, got

    def test_keep_starts_one_turn(self):
        s, got = self.offered()
        self.goal(s, "keep")
        self.assertEqual(got, [("\x00jobs", {})])

    def test_the_turn_says_where_the_goal_came_from(self):
        s, _ = self.offered()
        self.goal(s, "keep")
        note = str(s.history[-1].content)
        self.assertIn('kind="goal_kept"', note)
        self.assertIn("ship snake v3", note)
        self.assertIn("earlier conversation", note)
        self.assertIn("3 days", note)
        self.assertNotIn("<user_message_", note)

    def test_the_real_door_carries_it(self):
        s, got = self.offered()
        self.goal(s, "keep")
        s.screen = None
        s._send("", append=False)
        self.assertIn("AIM: ship snake v3", _Records.systems[-1])
        self.assertTrue(any("goal_kept" in u for u in _Records.users))

    def test_drop_starts_nothing(self):
        s, got = self.offered()
        self.goal(s, "drop")
        self.assertEqual(got, [])

    def test_an_offer_gone_by_the_answer_starts_nothing(self):
        s, got = self.offered()
        self.goals.clear("session/3")
        self.goal(s, "keep")
        self.assertEqual(got, [])

    def test_a_running_loop_is_not_woken(self):
        s, got = self.offered()
        s.loop.active = True
        self.addCleanup(setattr, s.loop, "active", False)
        self.goal(s, "keep")
        self.assertEqual(got, [])


class TheOpenGoalNoteIsMidTurn(unittest.TestCase):
    def test_it_asks_about_the_work_so_far(self):
        from yvsai.store.goals import open_goal_note

        note = open_goal_note("ship it", proof="the tests pass")
        self.assertNotIn("this turn", note)
        self.assertIn("work so far", note)
        self.assertIn("the tests pass", note)


class ARewordSaysWhatWent(_OneKey):
    def framed(self, s):
        sc = s._goal_scope()
        self.goals.set_goal(sc, "aim A", by="user")
        self.goals.set_plan(sc, route="route A", proof="proof A", checks="c")

    def test_the_command_names_what_went_and_undo(self):
        s = self.session(row=7)
        self.framed(s)
        self.goal(s, "aim B")
        out = self.out.getvalue()
        self.assertIn("route, proof and checks", out)
        self.assertIn("/goal undo", out)

    def test_a_first_goal_says_nothing_of_the_kind(self):
        s = self.session(row=7)
        self.goal(s, "aim B")
        self.assertNotIn("/goal undo", self.out.getvalue())

    def test_the_tool_names_what_went(self):
        s = self.session(row=7)
        sc = s._goal_scope()
        self.goals.set_goal(sc, "aim A", by="user")
        self.goals.set_plan(sc, risks="risk A")
        self.goals.set_plan(sc, rules=["model rule"], by="model")
        out = self.tool(goal="aim B", route="r", proof="p", checks="make test")
        self.assertIn("risks", out)
        self.assertIn("your rules", out)


class TheSmallOnes(_Store):
    def test_a_goal_with_no_time_is_offered_when_nothing_was_declined(self):
        """`at <= mark` with no mark skipped every goal stamped 0."""
        self.g._load()["session/1"] = {
            "open": {"text": "old row", "by": "user", "project": "/p"},
            "done": [],
        }
        self.assertEqual(
            self.g.carry_over("session/9", "/p")[1].text, "old row"
        )

    def test_an_overlong_rule_reads_as_english(self):
        why = self.g.overlong(rules=["r" * (self.g.MAX_TEXT + 1)])
        self.assertTrue(why.startswith("the rule is"), why)

    def test_done_does_not_echo_four_thousand_characters_back(self):
        from yvsai.tools.goal import GoalTool

        self.g.set_goal("s", "ship it", by="user")
        GoalTool.scope_hook = staticmethod(lambda: "s")
        self.addCleanup(delattr, GoalTool, "scope_hook")
        ev = "ran the suite and read it: " + "ok " * 1200
        out = GoalTool().run(done=True, evidence=ev)
        self.assertLess(len(out), 1000, out[:200])
        self.assertEqual(self.g.last_done("s").evidence, ev.strip())


class AKeptConversationHasATitle(_OneKey):
    def test_it_is_titled_by_the_kept_aim(self):
        from yvsai.store import settings as store

        self.goals._load()["session/3"] = {
            "open": {
                "text": "ship snake v3",
                "by": "model",
                "at": time.time() - 60,
                "project": "/home/someone/snake",
            },
            "done": [],
        }
        self.goals._save("session/3")
        s = self.session()
        s._goal_offer = self.goals.carry_over(s._goal_scope())
        s._submit = lambda text, **kw: None
        s.screen = object()
        self.goal(s, "keep")
        self.assertIsNotNone(s._session_id)
        self.assertEqual(store.title_of(s._session_id), "ship snake v3")


class SetInATerminalTheGoalStaysWithItsWork(_OneKey):
    """In a terminal, `/goal <aim>` starts a turn, and the turn's first message
    makes the conversation's row."""

    def test_resume_leaves_it_with_the_conversation_it_started(self):
        from yvsai.commands import session as CS
        from yvsai.store.db import db

        s = self.session()
        s._submit = lambda text, **kw: None
        s.screen = object()
        self.goal(s, "create snake game 3")
        started = s._session_id
        self.assertIsNotNone(started)
        s.screen = None
        other = db().new_session("m", {})
        db().add_message(other, 0, "user", "hello there")
        s._replay = lambda msgs, turns=0: None
        CS.cmd_resume(s, f"#{other}")
        self.assertIsNone(self.goals.current(s._goal_scope()))
        self.assertEqual(
            self.goals.current(f"session/{started}").text,
            "create snake game 3",
        )

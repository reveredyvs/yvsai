"""Every candidate is judged by a decision, and a refusal that another op could
fix gives its candidates back.
"""

from __future__ import annotations

import json

from tests.test_dream_run import SCOPE, Model, _inbox_cand, _Pass
from tests.test_dream_sections import LESSON, _Mem, cand
from yvsai.core.dream import consolidate as C
from yvsai.core.dream import run, shape, state

LEGACY = "The runner reads YVSAI_LLAMA_SERVER first.\n\nSet by the launcher."


def drawn(t="fact", **sections):
    return shape.render(t, sections or {"What": "a fact"}, [], head="A page")


class TheNoneOp(_Mem):
    def test_a_none_cites_what_it_passes_over_and_says_why(self):
        ds, ok = C.parse_decisions(
            '{"op":"none","from":["c1","c2"],"why":"page x has it"}'
        )
        self.assertTrue(ok)
        self.assertEqual(
            ds,
            [
                {
                    "op": "none",
                    "name": "",
                    "from": ["c1", "c2"],
                    "why": "page x has it",
                }
            ],
        )
        out = self.apply(ds, [cand(1), cand(2)])
        self.assertEqual(out.cited, {"c1", "c2"})
        self.assertEqual(out.lines, [])
        self.assertEqual(out.log[0]["op"], "none")
        self.assertIn("page x has it", " ".join(out.log[0]["result"]))

    def test_a_bare_none_is_readable_and_cites_nothing(self):
        """Control: the reply with nothing to say is still a reply."""
        self.assertEqual(C.parse_decisions('{"op":"none"}'), ([], True))

    def test_none_lines_do_not_count_against_the_cap(self):
        nones = "\n".join(
            f'{{"op":"none","from":["c{i}"],"why":"w"}}' for i in range(1, 21)
        )
        renames = "\n".join(
            f'{{"op":"rename","name":"a{i}","to":"b{i}","from":["c1"]}}'
            for i in range(30)
        )
        ds, _ = C.parse_decisions(nones + "\n" + renames)
        self.assertEqual(sum(d["op"] == "none" for d in ds), 20)
        self.assertEqual(sum(d["op"] != "none" for d in ds), C.OP_CAP)
        self.assertFalse(C.complete("stop", ds))
        self.assertTrue(C.complete("stop", ds[:25]))


class ARefusalAnotherOpCouldFix(_Mem):
    def test_its_candidates_go_back_with_the_reason(self):
        self.mem.write("project", "durable", LEGACY, name="runner")
        out = self.apply(
            [
                {
                    "op": "history",
                    "name": "runner",
                    "line": "2026-11-27 seen again",
                    "from": ["c1", "c2"],
                }
            ],
            [cand(1), cand(2)],
        )
        self.assertEqual(out.cited, set())
        self.assertEqual(set(out.again), {"c1", "c2"})
        self.assertIn("history of runner refused", out.again["c1"])
        self.assertEqual(len(out.refused), 1)

    def test_a_guard_refusal_is_final(self):
        self.mem.write("project", "durable", drawn(), name="p", pinned=True)
        out = self.apply(
            [{"op": "history", "name": "p", "line": "x", "from": ["c1"]}],
            [cand(1)],
        )
        self.assertIn("pinned", out.refused[0])
        self.assertEqual(out.cited, {"c1"})
        self.assertEqual(out.again, {})

    def test_a_page_about_the_person_without_their_words_is_final(self):
        out = self.apply(
            [
                {
                    "op": "write",
                    "name": "likes-tea",
                    "type": "preference",
                    "sections": {"Rule": "Tea, not coffee."},
                    "from": ["c1"],
                }
            ],
            [cand(1, type="preference")],
        )
        self.assertIn("person's own words", out.refused[0])
        self.assertEqual(out.cited, {"c1"})

    def test_a_candidate_another_decision_acted_on_is_judged(self):
        self.mem.write("project", "durable", LEGACY, name="runner")
        out = self.apply(
            [
                {
                    "op": "history",
                    "name": "runner",
                    "line": "x",
                    "from": ["c1"],
                },
                {
                    "op": "write",
                    "name": "runner-env",
                    "type": "lesson",
                    "sections": LESSON,
                    "from": ["c1"],
                },
            ],
            [cand(1)],
        )
        self.assertEqual(out.cited, {"c1"})
        self.assertEqual(out.again, {})


class TheSorterIsToldAtThePage(_Mem):
    def test_a_page_with_no_sections_says_only_edit_changes_it(self):
        self.mem.write("project", "durable", LEGACY, name="runner")
        text = C._page_text("runner", self.mem.read("runner"))
        self.assertIn("no sections yet", text)
        self.assertIn('only "edit"', text)

    def test_a_drawn_page_does_not(self):
        """Control."""
        self.mem.write("project", "durable", drawn(), name="p")
        self.assertNotIn(
            "no sections yet", C._page_text("p", self.mem.read("p"))
        )

    def test_a_candidate_sent_back_shows_why(self):
        c = {**cand(1), "refused": "history of runner refused: no sections"}
        self.assertIn(
            "Last time: history of runner refused: no sections",
            C._cand_text(c),
        )


class ARenameCarriesWhatWasShown(_Mem):
    def test_a_history_line_after_a_rename_in_the_same_reply(self):
        self.mem.write("project", "durable", drawn(), name="old-name")
        out = self.apply(
            [
                {
                    "op": "rename",
                    "name": "old-name",
                    "to": "new-name",
                    "from": ["c1"],
                },
                {
                    "op": "history",
                    "name": "new-name",
                    "line": "2026-11-27 renamed",
                    "from": ["c1"],
                },
            ],
            [cand(1)],
            shown={"old-name"},
        )
        self.assertEqual(out.refused, [])
        self.assertIn("2026-11-27 renamed", self.mem.read("new-name").body)


class TheLogKeepsWhatWasAsked(_Mem):
    def test_a_write_and_a_history_line_keep_their_text(self):
        self.mem.write("project", "durable", LEGACY, name="runner")
        out = self.apply(
            [
                {
                    "op": "write",
                    "name": "ci-cache",
                    "type": "lesson",
                    "sections": LESSON,
                    "from": ["c1"],
                },
                {
                    "op": "history",
                    "name": "runner",
                    "line": "2026-11-27 seen again",
                    "from": ["c2"],
                },
            ],
            [cand(1), cand(2)],
        )
        self.assertEqual(out.log[0]["asked"]["sections"], LESSON)
        self.assertEqual(out.log[1]["asked"]["line"], "2026-11-27 seen again")


class TheBrief(_Mem):
    def test_it_no_longer_says_most_candidates_need_nothing(self):
        self.assertNotIn(
            "Most candidates need nothing", C.consolidator_system()
        )

    def test_its_none_example_cites_and_says_why(self):
        line = next(
            ln
            for ln in C.consolidator_system().splitlines()
            if ln.startswith('{"op":"none"')
        )
        (d,), ok = C.parse_decisions(line)
        self.assertTrue(d["from"])
        self.assertTrue(d["why"])


class _Inbox(_Pass):
    def write(self, *names):
        return state.write_inbox(
            SCOPE,
            801,
            0,
            2,
            {
                "cands": [
                    {**_inbox_cand(i, "b"), "name": n}
                    for i, n in enumerate(names)
                ]
            },
        )

    def done(self):
        files = sorted(state._done_dir(SCOPE).glob("*.json"))
        return [json.loads(p.read_text()) for p in files]


class SilenceIsNotADecision(_Inbox):
    """The pass end to end: a candidate a complete reply never cites goes back,
    and is set down in the record after `run.PASSES` such replies."""

    def test_an_uncited_candidate_is_sent_again_then_set_down(self):
        self.write("alpha", "beta")
        write_a = json.dumps(
            {
                "op": "write",
                "name": "alpha",
                "type": "fact",
                "sections": {"What": "alpha is a fact"},
                "from": ["c1"],
            }
        )
        model = Model(consolidator=[write_a, '{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.sorts), run.PASSES)
        self.assertIn("name beta", model.sorts[1])
        self.assertNotIn("name alpha", model.sorts[1])
        self.assertEqual(state.inbox(SCOPE), [])
        (record,) = self.done()
        names = {c["name"]: c for c in record["cands"]}
        self.assertEqual(set(names), {"alpha", "beta"})
        self.assertTrue(names["beta"].get("passed_over"))
        self.assertFalse(names["alpha"].get("passed_over"))

    def test_a_none_that_cites_it_judges_it_at_once(self):
        """Control."""
        self.write("alpha")
        model = Model(
            consolidator=['{"op":"none","from":["c1"],"why":"already kept"}']
        )
        self.go(model)
        self.assertEqual(len(model.sorts), 1)
        (record,) = self.done()
        self.assertFalse(record["cands"][0].get("passed_over"))

    def test_a_refused_history_line_comes_back_and_is_redrawn(self):
        self.mem.write(
            "project",
            "durable",
            LEGACY,
            name="runner",
            description="the runner reads YVSAI_LLAMA_SERVER first",
        )
        state.write_inbox(
            SCOPE,
            802,
            0,
            2,
            {
                "cands": [
                    {
                        **_inbox_cand(
                            1, "the runner reads YVSAI_LLAMA_SERVER"
                        ),
                        "name": "runner",
                        "description": "the runner reads YVSAI_LLAMA_SERVER first",
                    }
                ]
            },
        )
        history = json.dumps(
            {"op": "history", "name": "runner", "line": "x", "from": ["c1"]}
        )
        edit = json.dumps(
            {
                "op": "edit",
                "name": "runner",
                "type": "fact",
                "sections": {
                    "What": "The runner reads YVSAI_LLAMA_SERVER first. Set by the launcher."
                },
                "from": ["c1"],
            }
        )
        model = Model(consolidator=[history, edit])
        self.go(model)
        self.assertEqual(len(model.sorts), 2)
        self.assertIn("Last time: history of runner refused", model.sorts[1])
        self.assertIn("## What", self.mem.read("runner").body)
        self.assertEqual(state.inbox(SCOPE), [])


class WhatGoesBack(_Mem):
    """`run._sorted` by itself: a file's candidates after one reply."""

    def sort(self, theirs, out, whole=True):
        mine = [{**c, "id": f"c{i + 1}"} for i, c in enumerate(theirs)]
        return run._sorted(theirs, mine, out, whole)

    def test_a_cut_reply_leaves_its_candidates_as_they_were(self):
        theirs = [{"name": "a"}, {"name": "b", "passes": 1}]
        judged, left = self.sort(theirs, C.Outcome(), whole=False)
        self.assertEqual((judged, left), ([], theirs))

    def test_silence_after_a_refusal_drops_the_old_reason(self):
        theirs = [{"name": "a", "refused": "history of x refused: y"}]
        judged, left = self.sort(theirs, C.Outcome())
        self.assertEqual(judged, [])
        self.assertEqual(left, [{"name": "a", "passes": 1}])


class TheRecordSaysWhatJudgedEach(_Inbox):
    """The advisor's review of the fix: `from` holds a call's own numbers,
    which restart every round, so the record could not say which decision took
    which candidate."""

    def traced(self):
        rows: list = []
        real = run.trace.event
        run.trace.event = lambda k, **f: rows.append((k, f))
        self.addCleanup(setattr, run.trace, "event", real)
        return rows

    def test_each_candidate_carries_what_judged_it(self):
        self.write("alpha", "beta")
        reply = "\n".join(
            [
                json.dumps(
                    {
                        "op": "write",
                        "name": "alpha",
                        "type": "fact",
                        "sections": {"What": "alpha is a fact"},
                        "from": ["c1"],
                    }
                ),
                '{"op":"none","from":["c2"],"why":"kept elsewhere"}',
            ]
        )
        self.go(Model(consolidator=[reply]))
        (record,) = self.done()
        by = {c["name"]: " | ".join(c["judged_by"]) for c in record["cands"]}
        self.assertIn("write alpha: wrote alpha", by["alpha"])
        self.assertIn("none: kept elsewhere", by["beta"])

    def test_a_candidate_set_down_says_it_was_passed_over(self):
        self.write("alpha")
        self.go(Model(consolidator=['{"op":"none"}']))
        (record,) = self.done()
        self.assertEqual(record["cands"][0]["judged_by"], ["passed over"])

    def test_the_pass_counts_what_came_of_its_candidates(self):
        rows = self.traced()
        self.write("alpha", "beta")
        reply = '{"op":"none","from":["c1"],"why":"kept"}'
        # Round two numbers beta c1, so its reply says nothing at all.
        self.go(Model(consolidator=[reply, '{"op":"none"}']))
        (row,) = [f for k, f in rows if k == "dream"]
        self.assertEqual(
            (row["none"], row["passed_over"], row["waiting"]), (1, 1, 0)
        )
        self.assertTrue(
            any("1 passed over" in line for line in self.app.said),
            self.app.said,
        )


class ACatchUpWithCandidatesWaiting(_Inbox):
    """With twelve changes a reply and three rounds, a typed pass can end with
    candidates still in the inbox, and the daily pass then sorted them
    unattended."""

    def test_is_not_caught_up_and_says_how_many_wait(self):
        self.write("alpha", "beta")
        self.go(Model(consolidator=[('{"op":"none"}', "length")]))
        self.assertEqual(len(state.inbox(SCOPE)), 1)
        self.assertFalse(self.st().get("caught_up"))
        self.assertTrue(
            any("2 still waiting" in line for line in self.app.said),
            self.app.said,
        )

    def test_one_that_sorts_everything_is(self):
        """Control."""
        self.write("alpha")
        self.go(
            Model(consolidator=['{"op":"none","from":["c1"],"why":"kept"}'])
        )
        self.assertTrue(self.st().get("caught_up"))


class WhatTheReplyWroteIsShown(_Mem):
    """The same hole as a rename's, by two more doors: a page the reply has
    just written, or moved with `edit` and `to`, is one it knows."""

    def test_a_history_line_on_a_page_the_reply_wrote(self):
        out = self.apply(
            [
                {
                    "op": "write",
                    "name": "fresh",
                    "type": "fact",
                    "sections": {"What": "a fact"},
                    "from": ["c1"],
                },
                {
                    "op": "history",
                    "name": "fresh",
                    "line": "2026-11-27 noted",
                    "from": ["c1"],
                },
            ],
            [cand(1, type="fact")],
            shown=set(),
        )
        self.assertEqual(out.refused, [])
        self.assertIn("2026-11-27 noted", self.mem.read("fresh").body)

    def test_a_section_on_a_page_an_edit_moved(self):
        self.mem.write("project", "durable", drawn(), name="old")
        out = self.apply(
            [
                {
                    "op": "edit",
                    "name": "old",
                    "to": "new",
                    "type": "fact",
                    "sections": {"What": "a fact, kept"},
                    "from": ["c1"],
                },
                {
                    "op": "section",
                    "name": "new",
                    "section": "How to apply",
                    "text": "Use it.",
                    "from": ["c1"],
                },
            ],
            [cand(1, type="fact")],
            shown={"old"},
        )
        self.assertEqual(out.refused, [])
        self.assertIn("Use it.", self.mem.read("new").body)


class OnlyTheEndIsPrinted(_Inbox):
    WRITE = json.dumps(
        {
            "op": "write",
            "name": "alpha",
            "type": "fact",
            "sections": {"What": "alpha is a fact"},
            "from": ["c1"],
        }
    )

    def test_a_typed_pass_prints_its_end_line_and_nothing_else(self):
        self.write("alpha")
        self.go(Model(consolidator=[self.WRITE]))
        self.assertEqual(len(self.app.said), 1, self.app.said)
        self.assertTrue(self.app.said[0].startswith("dreaming done: 1 change"))

    def test_the_daily_pass_prints_the_same_line(self):
        self.write("alpha")
        self.go(Model(consolidator=[self.WRITE]), by_hand=False)
        self.assertEqual(len(self.app.said), 1, self.app.said)
        self.assertIn("1 change", self.app.said[0])

    def test_the_pass_keeps_its_changes_for_status(self):
        self.write("alpha")
        self.go(Model(consolidator=[self.WRITE]))
        last = self.st()["last_pass"]
        self.assertEqual(last["changes"], ["wrote alpha"])
        self.assertEqual(last["refused"], [])

    def test_conversations_left_out_join_the_end_line(self):
        said: list[str] = []
        run._say_tally(said.append, 0, {"none": 0, "passed_over": 0}, 0, 2)
        self.assertEqual(
            said,
            [
                "dreaming done: 2 conversations left out — they hold text "
                "that may have come from an unfenced screen"
            ],
        )


class ACallHoldsWhatOneReplyCanJudge(_Inbox):
    """A reply makes at most `OP_CAP` changes, so a call holds no more
    candidates than that, a file whole."""

    def files(self, *sizes):
        return [
            (
                f"f{i}",
                {
                    "cands": [
                        {**_inbox_cand(j, "b"), "name": f"n{i}-{j}"}
                        for j in range(n)
                    ]
                },
            )
            for i, n in enumerate(sizes)
        ]

    def test_files_are_batched_by_their_candidates(self):
        calls = C.batch(self.files(5, 5, 5), 10**9)
        self.assertEqual([len(c) for c in calls], [2, 1])

    def test_a_file_bigger_than_a_call_goes_alone_and_whole(self):
        calls = C.batch(self.files(15, 2), 10**9)
        self.assertEqual([len(c) for c in calls], [1, 1])
        self.assertEqual(len(calls[0][0][1]["cands"]), 15)

    def test_a_reply_cut_before_it_could_be_read_sends_its_files_apart(self):
        rows: list = []
        real = run.trace.event
        run.trace.event = lambda k, **f: rows.append((k, f))
        self.addCleanup(setattr, run.trace, "event", real)
        self.write("alpha")
        state.write_inbox(
            SCOPE,
            802,
            0,
            2,
            {"cands": [{**_inbox_cand(9, "b"), "name": "beta"}]},
        )
        judged = '{"op":"none","from":["c1"],"why":"kept"}'
        model = Model(consolidator=[('{"op":"write","na', "length"), judged])
        self.go(model)
        self.assertEqual(len(model.sorts), 3)
        # One file a call after the cut, never the two together again.
        for call in model.sorts[1:]:
            self.assertNotEqual(
                "name alpha" in call, "name beta" in call, call[-300:]
            )
        self.assertEqual(state.inbox(SCOPE), [])
        for record in self.done():
            self.assertFalse(record.get("strikes"), record)
        cut = [
            f
            for k, f in rows
            if k == "dream_consolidate" and not f.get("readable", True)
        ]
        self.assertEqual(cut[0]["finish"], "length")

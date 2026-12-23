from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths
from yvsai.core.dream import consolidate as C
from yvsai.core.dream import state, undo
from yvsai.store.memory_pages import Memory

SCOPE = "proj"


def cand(i, **kw):
    c = {
        "id": f"c{i}",
        "session": 600 + i,
        "seq": 10 + i,
        "at": "2026-11-27 01:00",
        "about": "project",
        "kind": "project",
        "name": f"cand-{i}",
        "description": "d",
        "body": f"body {i}",
        "source": "model",
        "said": "",
        "from": "",
    }
    c.update(kw)
    return c


class _Pass(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-dundo-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        self.mem = self.open()
        self.n = 0

    def open(self):
        mem = Memory(
            global_dir=paths.global_memory_dir(),
            project_dir=paths.project_memory_dir(SCOPE),
            index_path=paths.memory_index_file(SCOPE),
            scope=SCOPE,
        )
        self.addCleanup(mem.close)
        return mem

    def before(self, name, body, **kw):
        """A page somebody wrote before the pass ran."""
        kw.setdefault("author", "bravo-vega")
        self.mem.write(
            kw.pop("kind", "project"), "durable", body, name=name, **kw
        )

    def judge(self, decisions, cands, *, inbox=False, read_at=None):
        """One sorting call, recorded as `run._consolidate` records it: the
        call's log on the record, which goes to `done/`."""
        self.n += 1
        read_at = time.time() - 1 if read_at is None else read_at
        out = C.apply(
            self.mem,
            decisions,
            cands,
            shown={d["name"] for d in decisions},
        )
        path = state.write_inbox(SCOPE, 600 + self.n, 0, 9, {})
        record = {
            "session": 600 + self.n,
            "scope": SCOPE,
            "from": 0,
            "to": 9,
            "read_at": read_at,
            "cands": [] if not inbox else cands,
            "decisions": out.log,
        }
        if inbox:
            state.rewrite_inbox(path, record)
        else:
            state.to_done(path, record)
        return out

    def mark(self, *sids):
        st = state.load(SCOPE)
        for sid in sids:
            st.setdefault("read", {})[str(sid)] = 9
        st["caught_up"] = True
        st["last_run"] = time.time()
        state.save(SCOPE, st)

    def run_undo(self):
        return undo.undo(SCOPE, self.mem)


class APageThePassWroteGoes(_Pass):
    def test_a_new_page_is_deleted_with_its_versions(self):
        self.judge(
            [
                {
                    "op": "write",
                    "name": "new-page",
                    "kind": "project",
                    "body": "the pass's text",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertIsNotNone(self.mem.read("new-page"))
        lines = self.run_undo()
        self.assertIsNone(self.mem.read("new-page"))
        self.assertEqual(self.mem.project_store.versions("new-page"), [])
        self.assertIn("deleted new-page", lines)

    def test_written_then_edited_by_the_pass_is_still_deleted(self):
        self.judge(
            [
                {
                    "op": "write",
                    "name": "new-page",
                    "body": "first",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "new-page",
                    "body": "first, and more",
                    "from": ["c2"],
                }
            ],
            [cand(2)],
        )
        self.run_undo()
        self.assertIsNone(self.mem.read("new-page"))


class AnEditedPageGoesBack(_Pass):
    def test_the_old_text_and_its_frontmatter_come_back_verbatim(self):
        self.before("old-page", "what was there", description="the old one")
        old_file = self.mem.project_store.path("old-page").read_text()
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "old-page",
                    "description": "the pass's description",
                    "body": "what was there, rewritten by the pass",
                    "from": ["c1"],
                }
            ],
            [cand(1, source="outside", **{"from": "https://x.test"})],
        )
        self.assertIn("sources", self.mem.read("old-page").meta)
        lines = self.run_undo()
        # Byte for byte: no `sources`, `tainted` or new description
        # carried over from the text being undone.
        self.assertEqual(
            self.mem.project_store.path("old-page").read_text(), old_file
        )
        self.assertEqual(self.mem.project_store.versions("old-page"), [])
        self.assertTrue(
            any(ln.startswith("restored old-page") for ln in lines)
        )

    def test_a_section_and_a_history_line_go_back_too(self):
        """Their result lines carry what was changed after the name, and the
        undo read `edited <name>` to the end of the line."""
        from yvsai.core.dream import shape

        body = shape.render(
            "fact",
            {"What": "the person's text, at some length"},
            ["2026-01-01 a"],
        )
        self.before("sectioned", body, shape="fact")
        old_file = self.mem.project_store.path("sectioned").read_text()
        self.judge(
            [
                {
                    "op": "section",
                    "name": "sectioned",
                    "section": "What",
                    "text": "the pass's text, at some greater length",
                    "from": ["c1"],
                },
                {
                    "op": "history",
                    "name": "sectioned",
                    "line": "2026-11-27 the pass was here",
                    "from": ["c1"],
                },
            ],
            [cand(1)],
        )
        self.assertNotEqual(
            self.mem.project_store.path("sectioned").read_text(), old_file
        )
        self.run_undo()
        self.assertEqual(
            self.mem.project_store.path("sectioned").read_text(), old_file
        )

    def test_two_edits_by_the_pass_go_back_to_before_both(self):
        self.before("old-page", "the person's text")
        for i, body in ((1, "pass one"), (2, "pass two, longer")):
            self.judge(
                [
                    {
                        "op": "edit",
                        "name": "old-page",
                        "body": body,
                        "from": [f"c{i}"],
                    }
                ],
                [cand(i)],
            )
        self.run_undo()
        self.assertEqual(
            self.mem.read("old-page").body.strip(), "the person's text"
        )

    def test_the_index_answers_the_restored_text(self):
        self.before("old-page", "zebra crossing notes")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "old-page",
                    "body": "zebra crossing notes and quokka facts",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.run_undo()
        self.assertEqual(self.mem.index.search("quokka"), [])
        self.assertTrue(self.mem.index.search("zebra"))


class ARenameIsReversed(_Pass):
    def test_a_page_the_pass_only_renamed_is_not_called_changed(self):
        """The card called them two pages "it edited put back" too."""
        self.before("long-old-name", "the person's text")
        self.judge(
            [
                {
                    "op": "rename",
                    "name": "long-old-name",
                    "to": "short",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertEqual(undo.plan(SCOPE).counts(), (0, 0, 1, 0))
        lines = self.run_undo()
        self.assertEqual(
            [ln for ln in lines if not ln.startswith("renamed")], []
        )
        self.assertEqual(
            self.mem.project_store.read("long-old-name").body.strip(),
            "the person's text",
        )

    def test_a_renamed_page_changed_after_the_pass_is_still_named(self):
        """Control: a rename then somebody's edit is left, and said."""
        self.before("long-old-name", "the person's text")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "long-old-name",
                    "to": "short",
                    "body": "rewritten by the pass",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.mem.write(
            "project",
            "durable",
            "the person's own edit",
            name="short",
            author="bravo-vega",
        )
        lines = self.run_undo()
        self.assertTrue(
            any("it was changed since the pass" in ln for ln in lines), lines
        )

    def test_an_edit_that_renamed_goes_back_under_its_old_name(self):
        self.before("long-old-name", "the person's text")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "long-old-name",
                    "to": "short",
                    "body": "the person's text, rewritten",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertIsNotNone(self.mem.project_store.read("short"))
        self.run_undo()
        self.assertIsNone(self.mem.project_store.read("short"))
        self.assertEqual(
            self.mem.project_store.read("long-old-name").body.strip(),
            "the person's text",
        )

    def test_a_page_with_no_earlier_version_is_named_not_deleted(self):
        """Deleting it would lose the page; it goes back under its own name, as
        the pass left it, and the undo says so."""
        self.before("long-old-name", "the person's text")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "long-old-name",
                    "to": "short",
                    "body": "rewritten by the pass",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        for f in self.mem.project_store.versions_dir().glob("short.v*.md"):
            f.unlink()
        lines = self.run_undo()
        page = self.mem.project_store.read("long-old-name")
        self.assertIsNotNone(page)
        self.assertEqual(
            page.body.strip(),
            "long old name\n\n## What\nrewritten by the pass",
        )
        self.assertTrue(
            any(
                "no earlier version" in ln and "long-old-name" in ln
                for ln in lines
            )
        )


class WhatChangedSinceIsLeft(_Pass):
    def test_a_page_somebody_edited_after_the_pass_is_kept_and_named(self):
        self.before("old-page", "the person's text")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "old-page",
                    "body": "the pass's text",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.mem.write(
            "project",
            "durable",
            "the person corrected it after",
            name="old-page",
            author="alpha-polaris",
        )
        lines = self.run_undo()
        self.assertEqual(
            self.mem.read("old-page").body.strip(),
            "the person corrected it after",
        )
        self.assertTrue(
            any("old-page" in ln and "since" in ln for ln in lines)
        )

    def test_an_older_pass_is_not_this_pass(self):
        """The cut-off is the earliest read the records hold."""
        self.mem.write(
            "project",
            "durable",
            "an earlier pass's page",
            name="older",
            author=C.AUTHOR,
        )
        self.mem.project_store.amend(
            "older", updated="2026-10-01T00:00:00+00:00"
        )
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "older",
                    "body": "an earlier pass's page, edited tonight",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.run_undo()
        self.assertEqual(
            self.mem.read("older").body.strip(), "an earlier pass's page"
        )


class AForgottenPageComesBack(_Pass):
    def test_from_the_page_the_record_kept(self):
        self.before("doomed", "a page about the build")
        old_file = self.mem.project_store.path("doomed").read_text()
        self.judge(
            [
                {
                    "op": "forget",
                    "name": "doomed",
                    "why": "stale",
                    "from": ["c1"],
                }
            ],
            [cand(1, at="2099-01-01 00:00")],
        )
        self.assertIsNone(self.mem.read("doomed"))
        lines = self.run_undo()
        self.assertEqual(
            self.mem.project_store.path("doomed").read_text(), old_file
        )
        self.assertTrue(self.mem.index.search("build"))
        self.assertIn("brought back doomed", lines)


class TheReadingStartsOver(_Pass):
    def test_marks_inbox_and_records_are_cleared(self):
        self.judge(
            [{"op": "write", "name": "p", "body": "x", "from": ["c1"]}],
            [cand(1)],
            inbox=True,
        )
        self.mark(601, 602, 777)
        self.run_undo()
        self.assertEqual(state.inbox(SCOPE), [])
        self.assertFalse(any((state.dream_dir(SCOPE) / "done").glob("*.json")))
        st = state.load(SCOPE)
        self.assertEqual(st.get("read", {}), {})
        self.assertFalse(st.get("caught_up"))

    def test_an_act_logged_in_the_inbox_is_undone_too(self):
        self.judge(
            [{"op": "write", "name": "p", "body": "x", "from": ["c1"]}],
            [cand(1)],
            inbox=True,
        )
        self.run_undo()
        self.assertIsNone(self.mem.read("p"))

    def test_a_held_error_is_cleared_with_the_marks(self):
        self.mark(1)
        st = state.load(SCOPE)
        st.update(retry_after=time.time() + 3600, last_error="UnreadableReply")
        state.save(SCOPE, st)
        self.run_undo()
        st = state.load(SCOPE)
        self.assertNotIn("last_error", st)
        self.assertNotIn("retry_after", st)

    def test_marks_with_no_record_are_cleared(self):
        self.mark(1, 2, 3)
        self.run_undo()
        self.assertEqual(state.load(SCOPE).get("read", {}), {})

    def test_a_second_undo_changes_nothing(self):
        self.before("old-page", "the person's text")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "old-page",
                    "body": "the pass's text",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.run_undo()
        first = self.mem.project_store.path("old-page").read_text()
        self.assertEqual(self.run_undo(), [])
        self.assertEqual(
            self.mem.project_store.path("old-page").read_text(), first
        )


class AGlobalPage(_Pass):
    def test_a_page_about_the_person_is_deleted_from_the_global_store(self):
        said = "always answer me in english please"
        self.judge(
            [
                {
                    "op": "write",
                    "name": "reply-in-english",
                    "kind": "feedback",
                    "about": "person",
                    "body": "Answer in English.",
                    "from": ["c1"],
                }
            ],
            [
                cand(
                    1,
                    about="person",
                    kind="feedback",
                    source="you",
                    said=said,
                )
            ],
        )
        self.assertIsNotNone(self.mem.global_store.read("reply-in-english"))
        self.run_undo()
        self.assertIsNone(self.mem.global_store.read("reply-in-english"))


class TheLock(_Pass):
    def test_a_running_pass_refuses_the_undo(self):
        self.assertTrue(state.take_lock(SCOPE, "alpha-vega"))
        self.addCleanup(state.release_lock, SCOPE)
        with self.assertRaises(undo.Busy):
            self.run_undo()


class TheStoreRestore(_Pass):
    def test_a_restore_answers_the_index_by_itself(self):
        """`Memory.restore` is not only the undo's: it makes the index row
        again itself, without waiting for a reconcile to notice the file."""
        self.before("old-page", "zebra crossing notes")
        self.before("old-page", "zebra crossing notes and quokka facts")
        self.assertTrue(self.mem.restore("old-page", 1))
        self.assertEqual(self.mem.index.search("quokka"), [])
        self.assertEqual(self.mem.read("old-page").meta["version"], "1")

    def test_a_version_that_is_not_there_restores_nothing(self):
        self.before("old-page", "only text")
        self.assertFalse(self.mem.restore("old-page", 7))
        self.assertEqual(self.mem.read("old-page").body.strip(), "only text")


class WhatTheCardCounts(_Pass):
    def test_a_decision_logged_in_two_files_counts_once(self):
        """`run._consolidate` logs a decision on every file it cites."""
        self.before("long-old-name", "the person's text")
        self.judge(
            [
                {
                    "op": "edit",
                    "name": "long-old-name",
                    "to": "short",
                    "body": "the person's text, rewritten",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        done = state.dream_dir(SCOPE) / "done"
        (first,) = done.glob("*.json")
        (done / "999-0-9.json").write_text(first.read_text())
        self.assertEqual(undo.plan(SCOPE).counts(), (0, 1, 1, 0))

    def test_the_plan_counts_before_anything_moves(self):
        self.before("old-page", "the person's text")
        self.judge(
            [
                {"op": "write", "name": "a", "body": "x", "from": ["c1"]},
                {
                    "op": "edit",
                    "name": "old-page",
                    "body": "the pass's text",
                    "from": ["c2"],
                },
            ],
            [cand(1), cand(2)],
        )
        self.judge(
            [{"op": "write", "name": "b", "body": "y", "from": ["c3"]}],
            [cand(3), cand(4)],
            inbox=True,
        )
        self.mark(1, 2)
        p = undo.plan(SCOPE)
        self.assertEqual(p.counts(), (2, 1, 0, 0))
        self.assertEqual(p.waiting, 2)
        self.assertEqual(p.marks, 2)
        self.assertIsNotNone(self.mem.read("a"))


if __name__ == "__main__":
    unittest.main()

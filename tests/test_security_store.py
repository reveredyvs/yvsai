"""The security review's findings and its record of what it has read."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.core.security import findings as F  # noqa: E402


def _finding(**kw) -> F.Finding:
    base = dict(
        id="",
        severity="high",
        file="src/api.py",
        line=42,
        title="SQL built from the request's id",
        why="the id is formatted into the query",
        fix="pass it as a parameter",
        source="review",
    )
    base.update(kw)
    return F.Finding(**base)


class Home(unittest.TestCase):
    """A throwaway home, restored by patch rather than popped."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        patch = mock.patch.dict(
            os.environ,
            {"YVSAI_HOME": str(self.home), "YVSAI_SCOPE": "proj-a"},
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.store = F.Store("proj-a")
        self.dir = paths.security_dir("proj-a")


class TheFolder(Home):
    def test_it_is_the_projects_own(self):
        self.assertEqual(
            self.dir, self.home / "projects" / "proj-a" / "security"
        )

    def test_a_scope_that_could_climb_is_folded(self):
        self.assertEqual(
            paths.security_dir("../x").parent.parent,
            self.home / "projects",
        )


class TheHunkKey(unittest.TestCase):
    def test_it_is_the_path_and_the_text_hashed(self):
        h = F.Hunk(
            path="a.py",
            start=1,
            lines=1,
            text="@@ -1 +1 @@\n+x\n",
            added=("x",),
        )
        want = hashlib.sha256(b"a.py\0@@ -1 +1 @@\n+x\n").hexdigest()[:24]
        self.assertEqual(h.key, want)

    def test_the_same_text_in_another_file_is_another_hunk(self):
        a = F.Hunk("a.py", 1, 1, "@@ -1 +1 @@\n+x\n", ("x",))
        b = F.Hunk("b.py", 1, 1, "@@ -1 +1 @@\n+x\n", ("x",))
        self.assertNotEqual(a.key, b.key)

    def test_a_lone_surrogate_does_not_raise(self):
        # git output read with surrogateescape carries one for every
        # byte that is not UTF-8; a key that raised on it would take
        # the review down with it.
        h = F.Hunk("a.py", 1, 1, "@@ -1 +1 @@\n+\udcff\ud800\n", ("x",))
        self.assertEqual(len(h.key), 24)

    def test_a_hunk_is_frozen(self):
        h = F.Hunk("a.py", 1, 1, "t", ())
        with self.assertRaises(dataclasses.FrozenInstanceError):
            h.path = "b.py"  # type: ignore[misc]


class Ids(Home):
    def test_ids_continue_past_the_highest_ever_issued(self):
        self.store.add([_finding(line=1), _finding(line=2)])
        self.store.dismiss("S1", "a test fixture", by="person")
        self.store.add([_finding(line=3)])
        self.assertEqual(
            [f.id for f in self.store.findings()], ["S1", "S2", "S3"]
        )
        again = F.Store("proj-a").findings()
        self.assertEqual([f.id for f in again], ["S1", "S2", "S3"])
        self.assertEqual(
            [f.status for f in again], ["dismissed", "open", "open"]
        )

    def test_an_entry_that_no_longer_reads_keeps_its_id(self):
        self.store.add([_finding(line=1), _finding(line=2)])
        data = json.loads((self.dir / "findings.json").read_text())
        data["findings"][1]["line"] = "forty"
        (self.dir / "findings.json").write_text(json.dumps(data))
        self.assertEqual(
            [f.id for f in self.store.add([_finding(line=3)])], ["S3"]
        )

    def test_add_names_the_findings_it_was_handed(self):
        mine = [_finding(line=1), _finding(line=2)]
        got = self.store.add(mine)
        self.assertEqual([f.id for f in mine], ["S1", "S2"])
        self.assertIs(got[0], mine[0])
        self.assertTrue(all(f.found_at > 0 for f in got))

    def test_a_time_it_was_given_is_kept(self):
        self.store.add([_finding(found_at=1234.5)])
        self.assertEqual(self.store.findings()[0].found_at, 1234.5)

    def test_every_field_survives_the_file(self):
        f = _finding(
            source="secret",
            session=17,
            hunk="ab" * 12,
            fingerprint="cd" * 32,
            wakes=False,
        )
        self.store.add([f])
        back = F.Store("proj-a").findings()[0]
        self.assertEqual(back, f)

    def test_many_threads_adding_at_once_lose_nothing(self):
        def one(n):
            F.Store("proj-a").add([_finding(line=n + 1)])

        threads = [threading.Thread(target=one, args=(n,)) for n in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        found = self.store.findings()
        self.assertEqual(len(found), 12)
        self.assertEqual(len({f.id for f in found}), 12)
        self.assertEqual(sorted(f.line for f in found), list(range(1, 13)))


class TheSources(unittest.TestCase):
    def test_the_finding_names_every_source_and_whose_reading_it_is(self):
        """`Finding`'s list of sources said four and called the whole lot a
        review's, after `git` joined them as this program's own observation of
        a setting written under .git."""
        from yvsai.core.security import deliver

        doc = " ".join((F.Finding.__doc__ or "").split())
        for source in deliver._SOURCE:
            with self.subTest(source=source):
                self.assertIn(f"`{source}`", doc)
        self.assertIn("`review` is a model's reading of the diff", doc)
        self.assertIn("this program's own observations", doc)


class Duplicates(Home):
    def test_a_duplicate_of_an_open_finding_is_not_added(self):
        self.store.add([_finding()])
        got = self.store.add([_finding(why="said another way")])
        self.assertEqual(got, [])
        self.assertEqual(len(self.store.findings()), 1)

    def test_a_duplicate_of_a_closed_one_is_added(self):
        self.store.add([_finding()])
        self.store.dismiss("S1", "not reachable", by="model")
        got = self.store.add([_finding()])
        self.assertEqual([f.id for f in got], ["S2"])

    def test_one_batch_holding_the_same_finding_twice_adds_it_once(self):
        got = self.store.add([_finding(), _finding()])
        self.assertEqual([f.id for f in got], ["S1"])

    def test_another_line_title_file_or_source_is_another_finding(self):
        self.store.add([_finding()])
        got = self.store.add(
            [
                _finding(line=43),
                _finding(title="another"),
                _finding(file="src/b.py"),
                _finding(source="secret"),
            ]
        )
        self.assertEqual(len(got), 4)

    @staticmethod
    def vuln(**kw) -> F.Finding:
        base = dict(
            source="vuln",
            file="requirements.txt",
            line=3,
            title="flask 2.0.0 has a known vulnerability (GHSA-x)",
            package="flask",
            version="2.0.0",
            advisory="GHSA-x",
        )
        base.update(kw)
        return _finding(**base)

    def test_a_vulnerability_is_one_finding_wherever_its_line_moves(self):
        """A line put above `flask==2.0.0` moved it from 3 to 4, the same
        advisory was found there on the next turn, and the line in the key made
        it a second open finding about one vulnerability."""
        self.store.add([self.vuln()])
        got = self.store.add([self.vuln(line=4)])
        self.assertEqual(got, [])
        self.assertEqual(len(self.store.findings()), 1)

    def test_another_advisory_package_or_file_is_another(self):
        self.store.add([self.vuln()])
        got = self.store.add(
            [
                self.vuln(advisory="GHSA-y"),
                self.vuln(package="click"),
                self.vuln(file="b/requirements.txt"),
            ]
        )
        self.assertEqual(len(got), 3)

    def test_a_vulnerability_respelled_or_bumped_is_the_same(self):
        """`1.0` and `1.0.0` are one release, and an upgrade the advisory still
        covers is the same vulnerability."""
        self.store.add([self.vuln(version="2.0")])
        got = self.store.add(
            [self.vuln(version="2.0.0"), self.vuln(version="2.0.1")]
        )
        self.assertEqual(got, [])

    def test_a_vulnerability_from_before_the_key_keeps_its_line(self):
        """One written before the fields has no advisory to be keyed on, and
        keeps the old key rather than meeting every other."""
        old = dict(package="", version="", advisory="")
        self.store.add([self.vuln(**old)])
        self.assertEqual(len(self.store.add([self.vuln(line=4, **old)])), 1)


class Dismiss(Home):
    def setUp(self):
        super().setUp()
        self.store.add([_finding(line=1), _finding(line=2)])

    def test_dismiss_refuses_unknown_closed_and_empty(self):
        self.store.dismiss("S2", "a fixture", by="model")
        for fid, reason in (("S9", "why"), ("S2", "again"), ("S1", "  ")):
            with self.subTest(fid=fid):
                with self.assertRaises(ValueError) as cm:
                    self.store.dismiss(fid, reason, by="model")
                self.assertIn(fid, str(cm.exception))

    def test_a_refusal_changes_nothing(self):
        before = (self.dir / "findings.json").read_bytes()
        with self.assertRaises(ValueError):
            self.store.dismiss("S1", "", by="model")
        self.assertEqual((self.dir / "findings.json").read_bytes(), before)

    def test_it_records_who_and_why(self):
        got = self.store.dismiss("S1", "only reached from tests", by="model")
        self.assertEqual(
            (got.status, got.closed_by, got.reason),
            ("dismissed", "model", "only reached from tests"),
        )
        back = F.Store("proj-a").findings()[0]
        self.assertEqual(back.status, "dismissed")
        self.assertEqual(back.closed_by, "model")

    def test_the_id_may_be_typed_the_way_a_person_types_it(self):
        for typed, fid in (("1", "S1"), ("s2", "S2")):
            with self.subTest(typed=typed):
                self.assertEqual(
                    self.store.dismiss(typed, "fixture", by="person").id, fid
                )

    def test_an_unknown_closer_is_refused(self):
        with self.assertRaises(ValueError):
            self.store.dismiss("S1", "fixture", by="somebody")

    def test_reopen_puts_it_back_as_it_was_found(self):
        self.store.dismiss("S1", "fixture", by="model")
        got = self.store.reopen("S1")
        self.assertEqual(
            (got.status, got.closed_by, got.reason), ("open", "", "")
        )
        self.assertEqual(F.Store("proj-a").findings()[0].status, "open")

    def test_reopen_refuses_unknown_and_open(self):
        for fid in ("S9", "S1"):
            with self.subTest(fid=fid):
                with self.assertRaises(ValueError) as cm:
                    self.store.reopen(fid)
                self.assertIn(fid, str(cm.exception))


class Strikes(Home):
    def test_three_strikes_set_a_hunk_aside(self):
        self.assertEqual(self.store.strike({"k1", "k2"}), set())
        self.assertEqual(self.store.strike({"k1"}), set())
        self.assertEqual(self.store.strike({"k1", "k2"}), {"k1"})
        self.assertEqual(F.Store("proj-a").aside(), {"k1"})
        self.assertEqual(self.store.strike({"k2"}), {"k2"})

    def test_striking_one_already_aside_still_counts_it(self):
        # The row says how many hunks are set aside; a manual retry
        # that fails again is still one of them.
        for _ in range(3):
            self.store.strike({"k1"})
        self.assertEqual(self.store.strike({"k1"}), {"k1"})

    def test_a_readable_review_clears_strikes(self):
        self.store.strike({"k1"})
        self.store.strike({"k1"})
        self.store.mark_reviewed({"k1"})
        self.assertTrue(self.store.reviewed("k1"))
        self.assertFalse(self.store.reviewed("k2"))
        data = json.loads((self.dir / "reviewed.json").read_text())
        self.assertNotIn("k1", data["strikes"])

    def test_a_readable_review_takes_it_out_of_the_aside(self):
        for _ in range(3):
            self.store.strike({"k1"})
        self.store.mark_reviewed({"k1"})
        self.assertEqual(self.store.aside(), set())

    def test_a_reviewed_hunk_is_not_struck(self):
        self.store.mark_reviewed({"k1"})
        for _ in range(3):
            self.assertEqual(self.store.strike({"k1"}), set())
        self.assertEqual(self.store.aside(), set())

    def test_unaside_gives_it_three_fresh_tries(self):
        for _ in range(3):
            self.store.strike({"k1"})
        self.store.unaside({"k1"})
        self.assertEqual(self.store.aside(), set())
        self.assertEqual(self.store.strike({"k1"}), set())
        self.assertEqual(self.store.strike({"k1"}), set())
        self.assertEqual(self.store.strike({"k1"}), {"k1"})

    def test_the_file_has_the_planned_shape(self):
        self.store.strike({"k1"})
        self.store.mark_reviewed({"k2"})
        data = json.loads((self.dir / "reviewed.json").read_text())
        self.assertEqual(
            data, {"keys": ["k2"], "strikes": {"k1": 1}, "aside": []}
        )


class OwedHunks(Home):
    def test_what_is_owed_comes_back(self):
        a = F.Owed("k1", "a.py", "t0", "t1")
        b = F.Owed("k2", "b.py", "t0", "t1")
        self.store.owe([a, b])
        self.assertEqual(F.Store("proj-a").owed(), [a, b])

    def test_a_hunk_owed_twice_keeps_its_first_trees(self):
        self.store.owe([F.Owed("k1", "a.py", "t0", "t1")])
        self.store.owe([F.Owed("k1", "a.py", "t5", "t6")])
        self.assertEqual(self.store.owed(), [F.Owed("k1", "a.py", "t0", "t1")])

    def test_paid_takes_it_off(self):
        self.store.owe(
            [F.Owed("k1", "a.py", "t0", "t1"), F.Owed("k2", "b", "t0", "t1")]
        )
        self.store.paid({"k1"})
        self.assertEqual([o.key for o in self.store.owed()], ["k2"])

    def test_a_readable_review_pays_what_it_covered(self):
        # Nothing has to remember to call paid(): the review that
        # covered a hunk takes it off the list on disk, not only off
        # the read.
        self.store.owe(
            [F.Owed("k1", "a.py", "t0", "t1"), F.Owed("k2", "b", "t0", "t1")]
        )
        self.store.mark_reviewed({"k1"})
        rows = json.loads((self.dir / "owed.json").read_text())["owed"]
        self.assertEqual([r["key"] for r in rows], ["k2"])

    def test_a_reviewed_hunk_is_never_owed(self):
        # Nothing else pays a hunk a readable review covered, so
        # without this it would be sent again at every turn's end.
        self.store.owe([F.Owed("k1", "a.py", "t0", "t1")])
        self.store.mark_reviewed({"k1"})
        self.assertEqual(self.store.owed(), [])
        self.store.owe([F.Owed("k1", "a.py", "t0", "t1")])
        self.assertEqual(self.store.owed(), [])

    def test_a_hunk_set_aside_is_never_owed(self):
        # The third failure strikes and then owes, in that order; a
        # hunk set aside is "never sent again automatically" all the
        # same.
        for _ in range(3):
            self.store.strike({"k1"})
            self.store.owe([F.Owed("k1", "a.py", "t0", "t1")])
        self.assertEqual(self.store.owed(), [])

    def test_put_back_it_can_be_owed_again(self):
        for _ in range(3):
            self.store.strike({"k1"})
        self.store.unaside({"k1"})
        self.store.owe([F.Owed("k1", "a.py", "t0", "t1")])
        self.assertEqual([o.key for o in self.store.owed()], ["k1"])


class Settling(Home):
    def setUp(self):
        super().setUp()
        self.store.add(
            [
                _finding(file="a.py", title="t1", hunk="h1"),
                _finding(file="a.py", title="t2", hunk="h2", line=2),
                _finding(file="a.py", title="t3", hunk="h3", line=3),
                _finding(file="b.py", title="t4", hunk="h4"),
                _finding(file="a.py", title="t5", hunk="h5", source="vuln"),
                _finding(file="a.py", title="t6", hunk="h6", line=6),
            ]
        )
        self.store.dismiss("S6", "fixture", by="person")

    def test_settle_review_closes_the_ids_it_is_handed_and_nothing_else(
        self,
    ):
        """A positive set, so a finding another process adds in between is
        never closed by a list that predates it."""
        got = self.store.settle_review({"S1", "S4", "S5", "S6", "S9"})
        # S1 and S4 are the review's own and open. S5 is a check's, S6
        # is closed, S9 is nobody.
        self.assertEqual([f.id for f in got], ["S1", "S4"])
        by = {f.id: f for f in F.Store("proj-a").findings()}
        self.assertEqual(by["S1"].status, "fixed")
        self.assertEqual(by["S1"].closed_by, "program")
        self.assertTrue(by["S1"].reason)
        for fid, status in (
            ("S2", "open"),
            ("S3", "open"),
            ("S4", "fixed"),
            ("S5", "open"),
            ("S6", "dismissed"),
        ):
            with self.subTest(fid=fid):
                self.assertEqual(by[fid].status, status)

    def test_the_tree_a_finding_was_raised_at_survives_the_file(self):
        """Read with no tree, a finding from before the field is "unknown",
        which never settles by line."""
        self.store.add([_finding(file="z.py", tree="ab" * 20)])
        back = [f for f in F.Store("proj-a").findings() if f.file == "z.py"]
        self.assertEqual(back[0].tree, "ab" * 20)
        self.assertEqual(F.Store("proj-a").findings()[0].tree, "")

    def test_settle_secrets_by_fingerprint(self):
        store = F.Store("proj-b")
        store.add(
            [
                _finding(source="secret", file="c.py", fingerprint="f1"),
                _finding(
                    source="secret", file="c.py", fingerprint="f2", line=2
                ),
                _finding(
                    source="secret", file="d.py", fingerprint="f3", line=3
                ),
                _finding(source="review", file="c.py", line=4),
            ]
        )
        got = store.settle_secrets("c.py", present={"f2"})
        self.assertEqual([f.id for f in got], ["S1"])
        by = {f.id: f.status for f in store.findings()}
        self.assertEqual(
            by, {"S1": "fixed", "S2": "open", "S3": "open", "S4": "open"}
        )
        self.assertEqual(store.findings()[0].closed_by, "program")

    def test_settle_deps_by_what_the_manifest_still_declares(self):
        """A dependency finding stays while its manifest still declares that
        package unpinned with that requirement, and closes on the program's
        word once it does not."""
        store = F.Store("proj-c")
        dep = dict(source="dependency", file="requirements.txt")
        store.add(
            [
                _finding(**dep, title="d1", package="requests", version=""),
                _finding(**dep, title="d2", package="click", version=">=8"),
                _finding(**dep, title="d3", package="", version=""),
                _finding(
                    source="dependency",
                    file="other.txt",
                    title="d4",
                    package="requests",
                    version="",
                ),
                _finding(
                    source="vuln",
                    file="requirements.txt",
                    title="v1",
                    package="flask",
                    version="2.0.0",
                    advisory="G",
                ),
            ]
        )
        got = store.settle_deps(
            "requirements.txt", unpinned={("click", ">=8")}
        )
        self.assertEqual([f.title for f in got], ["d1"])
        by = {f.title: f for f in store.findings()}
        self.assertEqual(
            {t: f.status for t, f in by.items()},
            {
                "d1": "fixed",
                "d2": "open",
                "d3": "open",
                "d4": "open",
                "v1": "open",
            },
        )
        self.assertEqual(by["d1"].closed_by, "program")
        self.assertTrue(by["d1"].reason)

    def test_settle_vulns_by_what_the_finished_check_found(self):
        """The commit security review of I6: a vulnerability closed when the
        text of its version was no longer declared."""
        store = F.Store("proj-v")
        vul = dict(source="vuln", file="requirements.txt", version="1.0")
        store.add(
            [
                _finding(**vul, title="held", package="flask", advisory="A"),
                _finding(
                    **vul, title="cleared", package="click", advisory="B"
                ),
                _finding(
                    **vul, title="dropped", package="jinja2", advisory="C"
                ),
                _finding(**vul, title="unasked", package="lxml", advisory="D"),
                _finding(**vul, title="old", package="", advisory=""),
                _finding(
                    source="vuln",
                    file="b.txt",
                    title="elsewhere",
                    package="click",
                    advisory="B",
                ),
            ]
        )
        got = store.settle_vulns(
            "requirements.txt",
            declared={"flask", "click", "lxml"},
            looked={"flask", "click"},
            held={("flask", "A")},
        )
        self.assertEqual(sorted(f.title for f in got), ["cleared", "dropped"])
        self.assertTrue(all(f.reason for f in got))
        got = store.settle_vulns(
            "requirements.txt", set(), set(), set(), gone=True
        )
        self.assertEqual(sorted(f.title for f in got), ["held", "unasked"])
        by = {f.title: f.status for f in store.findings()}
        self.assertEqual((by["old"], by["elsewhere"]), ("open", "open"))


class Consent(Home):
    def test_none_until_somebody_answers(self):
        self.assertIsNone(self.store.consent("leave"))
        self.store.set_consent("leave", "skip")
        self.assertEqual(F.Store("proj-a").consent("leave"), "skip")
        self.assertIsNone(F.Store("proj-other").consent("leave"))


class BrokenFiles(Home):
    NAMES = ("findings.json", "reviewed.json", "owed.json", "consent.json")

    def test_a_broken_file_reads_as_empty(self):
        self.dir.mkdir(parents=True)
        for name in self.NAMES:
            (self.dir / name).write_text("{")
        s = F.Store("proj-a")
        self.assertEqual(s.findings(), [])
        self.assertFalse(s.reviewed("k1"))
        self.assertEqual(s.aside(), set())
        self.assertEqual(s.owed(), [])
        self.assertIsNone(s.consent("leave"))

    def test_a_file_of_the_wrong_shape_reads_as_empty(self):
        self.dir.mkdir(parents=True)
        for name in self.NAMES:
            (self.dir / name).write_text("[1, 2]")
        s = F.Store("proj-a")
        self.assertEqual(s.findings(), [])
        self.assertEqual(s.aside(), set())
        self.assertEqual(s.owed(), [])
        self.assertIsNone(s.consent("leave"))

    def test_a_bad_entry_is_dropped_and_the_rest_still_read(self):
        self.store.add([_finding(line=1), _finding(line=2)])
        data = json.loads((self.dir / "findings.json").read_text())
        data["findings"][0]["line"] = "forty"
        (self.dir / "findings.json").write_text(json.dumps(data))
        self.assertEqual([f.id for f in self.store.findings()], ["S2"])

    def test_a_broken_file_is_kept_before_anything_is_written_over_it(self):
        self.dir.mkdir(parents=True)
        (self.dir / "findings.json").write_text('{"findings": [')
        self.store.add([_finding()])
        kept = [
            p
            for p in self.dir.iterdir()
            if p.name.startswith("findings.json.")
        ]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(), '{"findings": [')
        self.assertEqual([f.id for f in self.store.findings()], ["S1"])

    def test_a_file_that_does_not_parse_still_keeps_its_ids(self):
        self.dir.mkdir(parents=True)
        (self.dir / "findings.json").write_text(
            '{"findings": [{"id": "S4", "severity": "high", "file": "a'
        )
        self.assertEqual([f.id for f in self.store.add([_finding()])], ["S5"])

    def test_an_id_survives_the_rewrite_that_drops_its_entry(self):
        self.store.add([_finding(line=1), _finding(line=2)])
        data = json.loads((self.dir / "findings.json").read_text())
        data["findings"][1]["line"] = "forty"
        (self.dir / "findings.json").write_text(json.dumps(data))
        self.store.dismiss("S1", "fixture", by="person")
        self.assertEqual(
            [f.id for f in self.store.add([_finding(line=3)])], ["S3"]
        )

    def test_a_missing_folder_is_not_an_error(self):
        self.assertEqual(self.store.findings(), [])
        self.assertFalse(self.dir.exists())


class NothingInTheWorkingDirectory(Home):
    def test_the_store_writes_nothing_in_the_working_directory(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        old = os.getcwd()
        os.chdir(work.name)
        self.addCleanup(os.chdir, old)
        s = F.Store("proj-a")
        s.add([_finding(line=1), _finding(line=2, source="secret")])
        s.dismiss("S1", "fixture", by="person")
        s.reopen("S1")
        s.settle_review({"S1"})
        s.settle_secrets("src/api.py", set())
        s.strike({"k1"})
        s.mark_reviewed({"k2"})
        s.unaside({"k1"})
        s.owe([F.Owed("k3", "a.py", "t0", "t1")])
        s.paid({"k3"})
        s.set_consent("leave", "send")
        self.assertEqual(os.listdir(work.name), [])
        self.assertTrue((self.dir / "findings.json").is_file())

    def test_the_folder_is_the_owners_alone(self):
        self.store.add([_finding()])
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o700)

    def test_a_folder_something_else_made_first_is_made_the_owners(self):
        # The snapshot's `objects/` may be made first, with its parents
        # at the default mode.
        (self.dir / "objects").mkdir(parents=True)
        os.chmod(self.dir, 0o755)
        self.store.add([_finding()])
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o700)


class TheSettings(Home):
    """Off by default, the session's own model by default, and coerced on load
    like every other setting."""

    def test_off_and_the_sessions_own_model_by_default(self):
        from yvsai.store import settings as st

        s = st.load_settings()
        self.assertIs(s["security_review"], False)
        self.assertEqual(s["security_model"], "")

    def test_a_typed_value_is_coerced_on_load(self):
        from yvsai.store import settings as st

        self.home.mkdir(parents=True, exist_ok=True)
        st.config_file().write_text(
            json.dumps({"security_review": "on", "security_model": " a:b "})
        )
        s = st.load_settings()
        self.assertIs(s["security_review"], True)
        self.assertEqual(s["security_model"], "a:b")

    def test_neither_goes_on_the_wire(self):
        from yvsai.core.params import ALL

        for name in ("security_review", "security_model"):
            with self.subTest(name=name):
                self.assertTrue(ALL[name].json_key.startswith("_"))

    def test_the_help_says_a_card_comes_before_code_leaves(self):
        from yvsai.core.params import ALL

        for name in ("security_review", "security_model"):
            with self.subTest(name=name):
                self.assertIn("card", ALL[name].help)


class TheRule(Home):
    def test_it_survives_the_file(self):
        self.store.add([_finding(source="secret", rule="base64")])
        self.store.add([_finding(line=7)])
        got = {f.line: f.rule for f in F.Store("proj-a").findings()}
        self.assertEqual(got, {42: "base64", 7: ""})

    def test_a_secret_is_one_finding_by_its_value_whatever_its_title(self):
        old = _finding(
            source="secret",
            title="a secret written into the code (base64)",
            fingerprint="ab" * 8,
        )
        self.store.add([old])
        new = _finding(
            source="secret",
            title="a long base64 run that may be a secret",
            fingerprint="ab" * 8,
        )
        self.store.add([new])
        self.assertEqual(len(F.Store("proj-a").findings()), 1)
        # The control: another value on the line is another finding.
        self.store.add([_finding(source="secret", fingerprint="cd" * 8)])
        self.assertEqual(len(F.Store("proj-a").findings()), 2)

    def test_every_shape_and_check_is_a_word_of_it(self):
        from yvsai.core import secret_shapes
        from yvsai.core.security import deliver

        self.assertLessEqual(set(secret_shapes.KINDS), F.RULES)
        self.assertLessEqual(set(deliver._META_KIND), F.RULES)
        self.assertLessEqual({"unpinned", "vuln"}, F.RULES)
        self.assertEqual(set(deliver._SOURCE), F.SOURCES)


class Constants(unittest.TestCase):
    def test_the_caps_and_severities_the_review_is_held_to(self):
        self.assertEqual(F.STRIKES, 3)
        self.assertEqual(F.CAPS, {"title": 120, "why": 600, "fix": 400})
        self.assertEqual(F.SEVERITIES, ("high", "medium", "low"))


if __name__ == "__main__":
    unittest.main()

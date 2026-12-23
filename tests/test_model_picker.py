"""`/model` grouped by family, newest first, with an effort dial."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.dialog_rig import Rig, press
from yvsai.backend import providers as prov
from yvsai.backend.providers import Provider
from yvsai.commands import config as C
from yvsai.commands import model as M
from yvsai.ui import dialog as D

FACTS = {
    "claude-opus-5-5": {"family": "claude-opus", "released": "2026-10-01"},
    "claude-opus-5": {"family": "claude-opus", "released": "2026-05-01"},
    "claude-opus-4-8": {"family": "claude-opus", "released": "2025-11-01"},
    "claude-sonnet-5-5": {
        "family": "claude-sonnet",
        "released": "2026-09-01",
        "efforts": ["low", "high"],
    },
    "claude-haiku-5-5": {"family": "claude-haiku", "released": "2026-08-01"},
    "claude-3-5-haiku-20241022": {
        "family": "claude-haiku",
        "released": "2024-10-22",
        "status": "deprecated",
    },
}


def _providers():
    sub = Provider(
        name="sub",
        base_url="http://127.0.0.1:8327/v1",
        model="claude-opus-5",
        kind="subscription",
        models=[
            "claude-haiku-5-5",
            "claude-opus-5",
            "claude-3-5-haiku-20241022",
            "claude-sonnet-5-5",
            "claude-opus-4-8",
            "claude-opus-5-5",
        ],
        info={m: dict(f) for m, f in FACTS.items()},
    )
    return SimpleNamespace(items={"sub": sub})


def _app(remote=None, think="medium"):
    return SimpleNamespace(
        models=[], model=None, remote=remote, settings={"think": think}
    )


class _Spec(unittest.TestCase):
    remote_model = None

    def setUp(self):
        self.ps = _providers()
        p = mock.patch.object(prov, "providers", self.ps)
        p.start()
        self.addCleanup(p.stop)
        sub = self.ps.items["sub"]
        remote = None
        if self.remote_model:
            sub.model = self.remote_model
            remote = sub
        self.app = _app(remote)
        self.spec = M._model_spec(self.app)
        self.rows = dict(self.spec.tabs)["sub"]


class Grouped(_Spec):
    def test_grouped_by_family_newest_first(self):
        groups = []
        for r in self.rows:
            if r.group and r.group not in groups:
                groups.append(r.group)
        self.assertEqual(groups[:3], ["Opus", "Sonnet", "Haiku"])
        opus = [r.label for r in self.rows if r.group == "Opus"]
        self.assertEqual(opus, ["claude-opus-5-5", "claude-opus-5"])

    def test_older_under_their_own_page(self):
        keys = [r.key for r in self.rows]
        self.assertNotIn("sub:claude-3-5-haiku-20241022", keys)
        # Older than its family's newest two.
        self.assertNotIn("sub:claude-opus-4-8", keys)
        older = next(r for r in self.rows if r.label == "Older models")
        self.assertIsNotNone(older.page)
        page = older.page()
        self.assertIsInstance(page, D.Page)
        inside = [r.key for _n, rows in page.tabs for r in rows]
        self.assertIn("sub:claude-3-5-haiku-20241022", inside)
        self.assertIn("sub:claude-opus-4-8", inside)
        # Typing an older model's id still finds the row that holds it.
        self.assertIn("claude-3-5-haiku-20241022", older.words)

    def test_dial_offers_that_models_levels(self):
        sonnet = next(r for r in self.rows if r.label == "claude-sonnet-5-5")
        self.assertEqual(list(sonnet.dial.values()), ["none", "low", "high"])
        opus = next(r for r in self.rows if r.label == "claude-opus-5-5")
        self.assertEqual(
            list(opus.dial.values()), list(C.think_levels(self.app, None, ""))
        )

    def test_a_pick_is_still_the_typed_line(self):
        r = next(r for r in self.rows if r.label == "claude-opus-5-5")
        self.assertEqual(r.line(None), "/model sub:claude-opus-5-5")


class InUse(_Spec):
    remote_model = "claude-sonnet-5-5"

    def test_in_use_first_with_a_check(self):
        first = self.rows[0]
        self.assertEqual(first.label, "claude-sonnet-5-5")
        self.assertTrue(first.value())
        self.assertEqual(
            [r.label for r in self.rows].count("claude-sonnet-5-5"), 1
        )


UNDATED = (
    "claude-3-5-haiku-20241022",
    "claude-haiku-4-5-20251001",
    "claude-haiku-5-5",
    "claude-opus-4-1-20250805",
    "claude-opus-4-6",
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-sonnet-4-20250514",
    "claude-sonnet-5",
    "claude-sonnet-5-5",
)


class Undated(unittest.TestCase):
    """The public list knows nothing of these ids: no family, no release."""

    def setUp(self):
        sub = Provider(
            name="sub",
            base_url="http://127.0.0.1:8327/v1",
            model="claude-sonnet-5-5",
            kind="subscription",
            models=list(UNDATED),
            info={m: {"owner": "anthropic"} for m in UNDATED},
        )
        p = mock.patch.object(
            prov, "providers", SimpleNamespace(items={"sub": sub})
        )
        p.start()
        self.addCleanup(p.stop)
        self.rows = dict(M._model_spec(_app(sub)).tabs)["sub"]

    def test_each_family_newest_first_by_its_version(self):
        opus = [r.label for r in self.rows if r.group == "Opus"]
        self.assertEqual(opus, ["claude-opus-5-5", "claude-opus-5"])
        haiku = [r.label for r in self.rows if r.group == "Haiku"]
        self.assertEqual(
            haiku, ["claude-haiku-5-5", "claude-haiku-4-5-20251001"]
        )

    def test_past_the_newest_two_is_older(self):
        older = next(r for r in self.rows if r.label == "Older models")
        inside = [r.label for _n, rows in older.page().tabs for r in rows]
        for m in (
            "claude-3-5-haiku-20241022",
            "claude-opus-4-1-20250805",
            "claude-opus-4-6",
        ):
            self.assertIn(m, inside)

    def test_a_shared_vendor_is_not_said_on_every_row(self):
        for r in self.rows:
            if r.label.startswith("claude-"):
                self.assertNotIn("anthropic", r.tail, r.label)


class ThinkLevels(unittest.TestCase):
    def test_a_model_that_does_not_think(self):
        p = Provider(
            name="x",
            base_url="http://h/v1",
            models=["m"],
            info={"m": {"reasoning": False}},
        )
        self.assertEqual(C.think_levels(_app(), p, "m"), [])

    def test_a_model_with_its_own_levels(self):
        p = Provider(
            name="x",
            base_url="http://h/v1",
            models=["m"],
            info={"m": {"efforts": ["high", "low"]}},
        )
        self.assertEqual(
            C.think_levels(_app(), p, "m"), ["none", "low", "high"]
        )

    def test_nothing_stated_is_every_level(self):
        self.assertEqual(
            C.think_levels(_app(), None, ""),
            ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
        )


class OnTheScreen(Rig):
    COLS, ROWS = 120, 34

    def setUp(self):
        super().setUp()
        self.ps = _providers()
        p = mock.patch.object(prov, "providers", self.ps)
        p.start()
        self.addCleanup(p.stop)

    def open(self, remote_model=None, think="medium"):
        sub = self.ps.items["sub"]
        remote = None
        if remote_model:
            sub.model = remote_model
            remote = sub
        self.app = _app(remote, think)
        self.sc.dialog.open(M._model_spec(self.app))
        return self.grid()

    def test_the_check_is_on_the_one_in_use(self):
        rows = self.open("claude-opus-5")
        self.assertIn("✓", self.row_with(rows, "claude-opus-5 "))

    def test_the_dial_steps_the_global_level(self):
        rows = self.open("claude-opus-5")
        line = self.row_with(rows, "❯ claude-opus-5")
        self.assertIn("‹ medium ›", line)
        # Only the highlighted row draws the level.
        self.assertNotIn("medium", self.row_with(rows, "claude-opus-5-5"))
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/think high"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_the_dial_reads_what_this_model_is_sent(self):
        rows = self.open("claude-sonnet-5-5")
        self.assertIn("‹ low ›", self.row_with(rows, "❯ claude-sonnet-5-5"))
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/think high"])

    def test_the_key_line_names_the_dial(self):
        rows = self.open("claude-opus-5")
        self.row_with(rows, "←/→ for effort")

    def test_enter_still_picks(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/model sub:claude-opus-5-5"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_group_headings_are_drawn(self):
        rows = self.open()
        text = "\n".join(rows)
        for g in ("Opus", "Sonnet", "Haiku"):
            self.assertIn(g, text)
        self.row_with(rows, "Older models")


if __name__ == "__main__":
    unittest.main()

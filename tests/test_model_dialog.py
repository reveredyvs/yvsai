from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_dialog import _Dialog
from yvsai.backend import providers as prov
from yvsai.backend.providers import Provider
from yvsai.commands import model as M
from yvsai.ui import dialog as D

SUB_URL = "http://127.0.0.1:8327/v1"


def _providers():
    sub = Provider(
        name="subscription",
        base_url=SUB_URL,
        model="claude-opus-4-8",
        kind="subscription",
        models=["claude-opus-4-8", "claude-sonnet-4-5"],
        info={
            "claude-opus-4-8": {"ctx": 1_000_000, "owner": "anthropic"},
            "claude-sonnet-4-5": {"ctx": 200_000, "owner": "anthropic"},
        },
    )
    ds = Provider(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        models=["deepseek-chat"],
        info={
            "deepseek-chat": {
                "ctx": 131_072,
                "in": 0.00000027,
                "out": 0.0000011,
            }
        },
    )
    return SimpleNamespace(items={"subscription": sub, "deepseek": ds})


def _app():
    return SimpleNamespace(models=[], model=None, remote=None)


class _Spec(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(prov, "providers", _providers())
        p.start()
        self.addCleanup(p.stop)
        self.spec = M._model_spec(_app())
        self.tabs = dict(self.spec.tabs)

    def row(self, key):
        for _n, rows in self.spec.tabs:
            for r in rows:
                if r.key == key:
                    return r
        self.fail(f"no row {key}")


class EachProviderIsATab(_Spec):
    def test_the_provider_is_the_tab_said_once(self):
        # The local tab holds "From Hugging Face" with no model in it,
        # so it is there, last
        # (test_dialog_gaps.AModelFromHuggingFace).
        self.assertEqual(
            [n for n, _r in self.spec.tabs],
            ["deepseek", "subscription", "local"],
        )

    def test_a_row_is_the_models_own_name(self):
        self.assertEqual(
            [r.label for r in self.tabs["subscription"]],
            ["claude-opus-4-8", "claude-sonnet-4-5"],
        )

    def test_a_pick_is_still_the_typed_line(self):
        r = self.row("deepseek:deepseek-chat")
        self.assertEqual(r.line(None), "/model deepseek:deepseek-chat")

    def test_the_provider_is_still_found_by_typing(self):
        self.assertIn("deepseek", self.row("deepseek:deepseek-chat").words)


class TheColumnTellsModelsApart(_Spec):
    def test_window_and_price(self):
        tail = self.row("deepseek:deepseek-chat").tail
        self.assertIn("128k", tail)
        self.assertIn("$0.27", tail)
        self.assertNotIn("http", tail)

    def test_a_vendor_every_row_shares_is_not_said_on_each(self):
        # Both of this plan's models are anthropic's: the vendor tells
        # nothing apart here, and the line under the list names it.
        tail = self.row("subscription:claude-opus-4-8").tail
        self.assertNotIn("anthropic", tail)
        self.assertIn("1M", tail)
        self.assertNotIn(SUB_URL, tail)
        self.assertNotIn("subscription", tail)

    def test_a_plans_vendor_leads_where_it_serves_several(self):
        ps = _providers()
        sub = ps.items["subscription"]
        sub.models.append("gpt-5")
        sub.info["gpt-5"] = {"ctx": 400_000, "owner": "openai"}
        with mock.patch.object(prov, "providers", ps):
            rows = dict(M._model_spec(_app()).tabs)["subscription"]
        tail = next(r for r in rows if r.label == "claude-opus-4-8").tail
        self.assertTrue(tail.startswith("anthropic"), tail)

    def test_the_address_is_said_under_the_list(self):
        help_ = self.row("subscription:claude-opus-4-8").said()
        self.assertIn(SUB_URL, help_)


class OnTheScreen(_Dialog):
    def test_the_address_is_on_one_line_and_the_name_whole(self):
        ps = _providers()
        app = _app()
        # Using the plan, so its tab is the one that opens.
        app.remote = ps.items["subscription"]
        with mock.patch.object(prov, "providers", ps):
            self.sc.dialog.open(M._model_spec(app))
            rows = self.grid()
        self.assertEqual(sum(SUB_URL in r for r in rows), 1, "\n".join(rows))
        line = self.row_with(rows, "claude-sonnet-4-5")
        self.assertIn("200k", line)
        self.assertNotIn("subscription · anthropic", line)


class ARowsTail(unittest.TestCase):
    def test_a_pick_says_its_tail_where_it_has_one(self):
        r = D.Row("k", "name", D.PICK, help="the long sentence", tail="1M")
        self.assertEqual(r.tail, "1M")
        self.assertEqual(r.said(), "the long sentence")


if __name__ == "__main__":
    unittest.main()


class ADatedTwinIsHidden(unittest.TestCase):
    """Typing the dated name still finds the model, by the row that stands for
    it."""

    def spec(self, models):
        sub = Provider(
            name="subscription",
            base_url=SUB_URL,
            kind="subscription",
            models=models,
        )
        with mock.patch.object(
            prov, "providers", SimpleNamespace(items={"subscription": sub})
        ):
            return dict(M._model_spec(_app()).tabs)["subscription"]

    def test_the_dated_one_goes_where_the_plain_one_is_listed(self):
        rows = self.spec(["claude-haiku-4-5", "claude-haiku-4-5-20251001"])
        self.assertEqual([r.label for r in rows], ["claude-haiku-4-5"])

    def test_typing_the_dated_name_finds_the_plain_row(self):
        (row,) = self.spec(["claude-haiku-4-5", "claude-haiku-4-5-20251001"])
        self.assertIn("claude-haiku-4-5-20251001", row.words)

    def test_a_dated_one_alone_stays(self):
        rows = self.spec(["claude-opus-4-20250514", "claude-opus-4-8"])
        # Both listed, newest first by the versions in their ids.
        self.assertEqual(
            [r.label for r in rows],
            ["claude-opus-4-8", "claude-opus-4-20250514"],
        )

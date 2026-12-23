"""What a session costs, and the three ways of not knowing."""

from __future__ import annotations

import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.commands import model as model_cmds  # noqa: E402
from yvsai.backend import providers as prov  # noqa: E402
from yvsai.core.client import Stats, billed_cost  # noqa: E402
from yvsai.ui import render  # noqa: E402

# $3 in, $15 out, $0.30 cache read
PRICED = {"in": 3e-6, "out": 15e-6, "cache_in": 3e-7}


class TheArithmetic(unittest.TestCase):
    def test_a_plain_request(self):
        # 10k in at $3/M, 2k out at $15/M.
        self.assertAlmostEqual(
            prov.cost_of({"in": 3e-6, "out": 15e-6}, 10_000, 2_000), 0.06
        )

    def test_cached_prompt_tokens_bill_at_the_cache_rate(self):
        self.assertAlmostEqual(
            prov.cost_of(PRICED, 100_000, 2_000, cached=90_000), 0.087
        )

    def test_an_unstated_cache_rate_bills_at_the_input_rate(self):
        # A discount nobody stated is not one this may assume.
        bare = {"in": 3e-6, "out": 15e-6}
        self.assertAlmostEqual(
            prov.cost_of(bare, 100_000, 0, cached=90_000),
            prov.cost_of(bare, 100_000, 0, cached=0),
        )

    def test_more_cache_hits_than_prompt_tokens_does_not_go_negative(self):
        # Providers disagree about whether the cached count is part of
        # the prompt count or beside it, and one of those readings
        # makes the fresh share negative.
        self.assertGreaterEqual(prov.cost_of(PRICED, 100, 0, cached=9_999), 0)

    def test_no_price_is_none_and_not_zero(self):
        for fact in ({}, {"ctx": 8192}, {"in": 1e-6}, None):
            with self.subTest(fact=fact):
                self.assertIsNone(prov.cost_of(fact or {}, 10, 10))

    def test_a_stated_price_of_zero_is_zero(self):
        # The control for the test above.
        self.assertEqual(prov.cost_of({"in": 0, "out": 0}, 10_000, 10_000), 0)


class TheFigureOnTheRule(unittest.TestCase):
    def test_nothing_spent_draws_nothing(self):
        # Absence is the signal, the way a healthy machine gets no
        # temperature mark.
        self.assertEqual(prov.fmt_spend(0.0), "")
        self.assertEqual(prov.fmt_spend(-1), "")

    def test_a_fraction_of_a_cent_is_not_rounded_to_free(self):
        self.assertEqual(prov.fmt_spend(0.0004), "<$0.001")

    def test_the_bands(self):
        # Three places where a session lives, two above a dollar, none
        # above a hundred
        self.assertEqual(prov.fmt_spend(0.0432), "$0.043")
        self.assertEqual(prov.fmt_spend(12.4), "$12.40")
        self.assertEqual(prov.fmt_spend(1240), "$1240")

    def test_an_estimate_says_so_in_one_cell(self):
        self.assertEqual(prov.fmt_spend(0.043, estimated=True), "~$0.043")

    def test_rubbish_does_not_raise(self):
        self.assertEqual(prov.fmt_spend(None), "")
        self.assertEqual(prov.fmt_spend("free"), "")


class WhatTheEndpointSaid(unittest.TestCase):
    def test_the_two_shapes_in_use(self):
        self.assertAlmostEqual(billed_cost({"cost": 0.0123}), 0.0123)
        self.assertAlmostEqual(
            billed_cost({"estimated_cost": 2.68e-5}), 2.68e-5
        )

    def test_a_string_is_read(self):
        # Prices arrive as strings from the same endpoints that send
        # prices as strings in /models; _price already learned this.
        self.assertAlmostEqual(billed_cost({"cost": "0.5"}), 0.5)

    def test_the_upstream_figure_is_not_yours(self):
        u = {"cost_details": {"upstream_inference_cost": 9.99}}
        self.assertEqual(billed_cost(u), 0.0)

    def test_silence_is_zero_so_a_later_chunk_cannot_be_erased(self):
        # The rule cached_prefix follows one field over: a shape nobody
        # anticipated must not wipe a figure another chunk supplied.
        st = Stats(cost=0.5)
        st.cost = billed_cost({"prompt_tokens": 10}) or st.cost
        self.assertEqual(st.cost, 0.5)

    def test_rounds_add_up(self):
        a, b = Stats(cost=0.01), Stats(cost=0.02)
        self.assertAlmostEqual(a.merge(b).cost, 0.03)


class APriceYouSetYourself(unittest.TestCase):
    """Prices are per provider and always have been."""

    def make(self):
        return prov.Provider(name="p", base_url="https://x/v1", model="m")

    def test_per_million_in_per_token_out(self):
        p = self.make()
        p.declare_price("m", 3, 15)
        self.assertAlmostEqual(p.info["m"]["in"], 3e-6)
        self.assertAlmostEqual(p.info["m"]["out"], 15e-6)

    def test_one_number_prices_both_ends(self):
        p = self.make()
        p.declare_price("m", 0.5)
        self.assertEqual(p.info["m"]["in"], p.info["m"]["out"])

    def test_it_reaches_the_arithmetic(self):
        p = self.make()
        p.declare_price("m", 3, 15)
        self.assertAlmostEqual(p.cost(10_000, 2_000), 0.06)

    def test_none_clears_it_back_to_not_stated(self):
        # Not to free. Undoing a mistake has to reach the middle
        # answer, the same three-valued rule declare_vision follows.
        p = self.make()
        p.declare_price("m", 3, 15)
        p.declare_price("m", None)
        self.assertIsNone(p.cost(10_000, 2_000))

    def test_a_negative_price_is_refused(self):
        with self.assertRaises(ValueError):
            self.make().declare_price("m", -1)

    def test_a_stale_cache_rate_does_not_survive_a_new_price(self):
        p = self.make()
        p.info["m"] = dict(PRICED)
        p.declare_price("m", 3, 15)
        self.assertNotIn("cache_in", p.info["m"])


class ADeclarationSurvivesARefresh(unittest.TestCase):
    """A fetch replaces `info` wholesale, so anything a user stated because the
    endpoint would not is lost silently."""

    def store(self):
        s = prov.Providers.__new__(prov.Providers)
        s.items = {}
        s.active = ""
        s.save = lambda: None
        return s

    def refresh(self, p, prices=False):
        s = self.store()
        s.items = {p.name: p}
        entry = {"id": "m", "context_length": 8192}
        if prices:
            entry["pricing"] = {"prompt": "0.000009", "completion": "0.00009"}
        s.remember_models(p, ["m"], [entry])
        return p.info.get("m") or {}

    def test_a_declared_price_outlives_a_fetch_that_states_none(self):
        p = prov.Provider(name="p", base_url="https://x/v1", model="m")
        p.declare_price("m", 3, 15)
        fact = self.refresh(p)
        self.assertAlmostEqual(fact["in"], 3e-6)
        self.assertTrue(fact["_price_declared"])

    def test_the_endpoint_wins_once_it_states_one(self):
        # And the marker goes with it.
        p = prov.Provider(name="p", base_url="https://x/v1", model="m")
        p.declare_price("m", 3, 15)
        fact = self.refresh(p, prices=True)
        self.assertAlmostEqual(fact["in"], 9e-6)
        self.assertNotIn("_price_declared", fact)

    def test_audio_and_video_survive_too(self):
        p = prov.Provider(name="p", base_url="https://x/v1", model="m")
        p.declare_audio("m", True)
        p.declare_video("m", False)
        fact = self.refresh(p)
        self.assertIs(fact.get("audio"), True)
        self.assertIs(fact.get("video"), False)

    def test_the_window_still_arrives(self):
        # The control: keeping declarations must not stop the fetch
        # from writing what it DID say. Compaction is keyed to this
        # number.
        p = prov.Provider(name="p", base_url="https://x/v1", model="m")
        p.declare_price("m", 3, 15)
        self.assertEqual(self.refresh(p).get("ctx"), 8192)


class LearningAPriceFromAnotherEndpoint(unittest.TestCase):
    """Most endpoints publish nothing in /models, so most models arrive
    unpriced and the readout stays blank on exactly the sessions worth
    measuring."""

    def make(self, name, model="", info=None, url="https://x/v1"):
        p = prov.Provider(name=name, base_url=url, model=model)
        p.info = dict(info or {})
        p.models = sorted(p.info) or ([model] if model else [])
        return p

    def shop(self):
        return {
            "openrouter": self.make(
                "openrouter",
                "openai/gpt-oss-120b",
                {"openai/gpt-oss-120b": {"in": 1e-7, "out": 5e-7}},
            ),
            "acme": self.make("acme", "gpt-oss-120b"),
        }

    def test_a_bare_id_learns_from_a_namespaced_one(self):
        c = self.shop()
        self.assertAlmostEqual(
            c["acme"].cost(10_000, 2_000, catalogue=c), 0.002
        )

    def test_without_a_catalogue_nothing_is_borrowed(self):
        # The control. The borrow must be something a caller opts into,
        # or every price in the program silently becomes somebody
        # else's.
        c = self.shop()
        self.assertIsNone(c["acme"].cost(10_000, 2_000))

    def test_punctuation_does_not_stop_it(self):
        c = self.shop()
        c["acme"].model = "gpt.oss.120b"
        self.assertIsNotNone(c["acme"].cost(10, 10, catalogue=c))

    def test_its_own_price_wins(self):
        c = self.shop()
        c["acme"].declare_price("gpt-oss-120b", 3, 15)
        fact, src = c["acme"].price_fact(catalogue=c)
        self.assertEqual(src, "")
        self.assertAlmostEqual(fact["in"], 3e-6)

    def test_the_dearest_wins_among_several(self):
        # Understating a bill is the direction that gets noticed late
        c = self.shop()
        c["cheap"] = self.make(
            "cheap",
            "gpt-oss-120b",
            {"gpt-oss-120b": {"in": 1e-9, "out": 1e-9}},
        )
        _fact, src = c["acme"].price_fact(catalogue=c)
        self.assertEqual(src, "openrouter")

    def test_the_source_comes_back_with_the_figure(self):
        c = self.shop()
        self.assertEqual(c["acme"].price_fact(catalogue=c)[1], "openrouter")

    def test_a_declared_price_is_lent_out_too(self):
        c = {"a": self.make("a", "m"), "b": self.make("b", "m")}
        c["a"].declare_price("m", 3, 15)
        self.assertAlmostEqual(c["b"].cost(10_000, 2_000, catalogue=c), 0.06)

    def test_a_subscription_lends_its_price_too(self):
        # Every tier lends. What a price says is what the tokens are
        # WORTH, and that is a fact about the model wherever it is
        # read.
        c = self.shop()
        c["openrouter"].kind = "subscription"
        self.assertIsNotNone(c["acme"].cost(10_000, 2_000, catalogue=c))

    def test_a_subscription_learns_a_price_it_will_not_be_charged(self):
        c = self.shop()
        c["acme"].kind = "subscription"
        self.assertAlmostEqual(
            c["acme"].cost(10_000, 2_000, catalogue=c), 0.002
        )

    def test_an_unknown_model_stays_unknown(self):
        # Not zero. Nothing about a missing entry says free.
        c = self.shop()
        c["acme"].model = "something-else-entirely"
        self.assertIsNone(c["acme"].cost(10_000, 2_000, catalogue=c))

    def test_a_variant_is_not_the_same_product(self):
        # `-opus-5` and `-opus-5:batch` share a name and not a price
        # list.
        c = self.shop()
        c["acme"].model = "gpt-oss-120b:batch"
        self.assertIsNone(c["acme"].cost(10, 10, catalogue=c))

    def test_the_index_and_the_borrow_agree(self):
        # One rule for which price wins, in one place. Two copies is
        # how a figure on the rule comes to disagree with the listing
        # that explains it.
        c = self.shop()
        idx = prov.price_index(c, skip="acme")
        got = idx[prov.price_key("gpt-oss-120b")]
        self.assertEqual(got, prov.borrow_price("gpt-oss-120b", c, "acme"))

    def test_a_borrowed_total_is_an_estimate(self):
        from yvsai import app

        c = self.shop()

        class R:
            _spent = 0.0
            _spent_estimated = False
            _worth = 0.0
            _worth_estimated = False

        r = R()
        r.remote = c["acme"]
        # The catalogue reaches charge() the way it reaches every other
        # borrow: prov.providers.items, patched here to this shop.
        old = prov.providers.items
        prov.providers.items = c
        try:
            app.Repl.charge(
                r, Stats(prompt_tokens=10_000, completion_tokens=2_000)
            )
        finally:
            prov.providers.items = old
        self.assertAlmostEqual(r._spent, 0.002)
        self.assertTrue(r._spent_estimated)


class Charging(unittest.TestCase):
    """`Repl.charge`, driven unbound against a stub."""

    def stub(self, remote=None):
        from yvsai import app

        class R:
            _spent = 0.0
            _spent_estimated = False
            _worth = 0.0
            _worth_estimated = False

        r = R()
        r.remote = remote
        r.charge = lambda st: app.Repl.charge(r, st)
        return r

    def priced(self):
        p = prov.Provider(name="p", base_url="https://x/v1", model="m")
        p.info["m"] = dict(PRICED)
        return p

    def test_the_endpoints_own_figure_wins(self):
        # It is the bill. The table is a copy of a price fetched at
        # some point in the past and nothing says when one moves.
        r = self.stub(self.priced())
        r.charge(
            Stats(prompt_tokens=10_000, completion_tokens=2_000, cost=9.0)
        )
        self.assertEqual(r._spent, 9.0)
        self.assertFalse(r._spent_estimated)

    def test_the_table_is_the_fallback_and_says_it_estimated(self):
        r = self.stub(self.priced())
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertAlmostEqual(r._spent, 0.06)
        self.assertTrue(r._spent_estimated)

    def test_one_estimated_round_makes_the_whole_total_an_estimate(self):
        r = self.stub(self.priced())
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        r.charge(Stats(cost=1.0))
        self.assertTrue(r._spent_estimated)

    def test_a_local_model_is_charged_nothing(self):
        r = self.stub(None)
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(r._spent, 0.0)
        self.assertFalse(r._spent_estimated)

    def test_a_subscription_is_charged_nothing_even_with_a_price(self):
        p = self.priced()
        p.kind = "subscription"
        r = self.stub(p)
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(r._spent, 0.0)
        self.assertFalse(r._spent_estimated)
        # The control: the same provider, billed per token, IS charged.
        api = self.priced()
        api.kind = "api"
        r2 = self.stub(api)
        r2.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertGreater(r2._spent, 0)

    def test_a_subscription_accrues_worth_instead(self):
        # Dropping it altogether is what left the rule blank on a
        # subscription
        p = self.priced()
        p.kind = "subscription"
        r = self.stub(p)
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(r._spent, 0.0)
        self.assertAlmostEqual(r._worth, 0.06)

    def test_worth_is_drawn_in_parentheses(self):
        # The accounting convention for a figure that is not a cash
        # movement.
        from yvsai.ui import status

        p = self.priced()
        p.kind = "subscription"
        r = self.stub(p)
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(status.slate_cost(r), "(~$0.060)")

    def test_a_mixed_session_shows_both(self):
        from yvsai.ui import status

        r = self.stub(self.priced())
        r._worth, r._worth_estimated = 5.0, True
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(status.slate_cost(r), "~$0.060 · (~$5.00)")

    def test_switching_tier_never_makes_the_figure_go_down(self):
        # The bug, stated as the property it violated.
        from yvsai.ui import status

        sub = self.priced()
        sub.kind = "subscription"
        api = self.priced()
        api.kind = "api"
        r = self.stub(sub)
        seen = []
        for p in (sub, sub, api, api, sub):
            r.remote = p
            r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
            seen.append(status.slate_cost(r))
        self.assertEqual(
            len(set(seen)), len(seen), f"a value repeated: {seen}"
        )
        self.assertAlmostEqual(r._spent, 0.12)
        self.assertAlmostEqual(r._worth, 0.18)

    def test_they_are_not_added_together(self):
        from yvsai.ui import status

        r = self.stub(self.priced())
        r._spent, r._worth = 1.0, 2.0
        self.assertNotIn("$3", status.slate_cost(r))

    def test_nothing_priced_draws_nothing_either_way(self):
        from yvsai.ui import status

        r = self.stub(None)
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(status.slate_cost(r), "")

    def test_an_unpriced_endpoint_is_charged_nothing(self):
        r = self.stub(prov.Provider(name="p", base_url="https://x/v1"))
        r.charge(Stats(prompt_tokens=10_000, completion_tokens=2_000))
        self.assertEqual(r._spent, 0.0)

    def test_every_round_is_charged_not_every_turn(self):
        # The trap this method exists to avoid.
        a = Stats(prompt_tokens=10_000, completion_tokens=2_000)
        b = Stats(prompt_tokens=12_000, completion_tokens=2_000)
        rounds = self.stub(self.priced())
        rounds.charge(a)
        rounds.charge(b)
        merged = self.stub(self.priced())
        merged.charge(Stats(**{}).merge(a).merge(b))
        self.assertGreater(rounds._spent, merged._spent)


class TheListing(unittest.TestCase):
    """`/provider price` with no argument, which is how you find out what the
    borrowing actually populated."""

    def rows(self, shop, active=""):
        from yvsai.ui import theme

        class S:
            t = theme.get(theme.DEFAULT)
            screen = None

        held, was = prov.providers.items, prov.providers.active
        prov.providers.items, prov.providers.active = shop, active
        out = []
        try:
            with unittest.mock.patch.object(
                render, "console", return_value=_Sink(out)
            ):
                model_cmds.show_prices(S())
        finally:
            prov.providers.items, prov.providers.active = held, was
        return "\n".join(out)

    def shop(self):
        a = prov.Provider(
            name="openrouter", base_url="https://o/api/v1", model="a/m"
        )
        a.info = {"a/m": {"in": 1e-7, "out": 5e-7}}
        a.models = ["a/m"]
        b = prov.Provider(name="acme", base_url="https://x/v1", model="m")
        c = prov.Provider(name="bare", base_url="https://y/v1", model="zzz")
        return {"openrouter": a, "acme": b, "bare": c}

    def test_it_says_whose_price_each_one_is(self):
        text = self.rows(self.shop())
        self.assertIn("· own", text)
        self.assertIn("from openrouter", text)
        self.assertIn("not stated by anyone", text)

    def test_the_tally_counts_all_three_kinds(self):
        self.assertIn("1 own · 1 borrowed · 1 unknown", self.rows(self.shop()))

    def test_a_subscription_shows_its_worth_and_says_it_is_not_charged(self):
        shop = self.shop()
        shop["acme"].kind = "subscription"
        text = self.rows(shop)
        self.assertIn("from openrouter · not charged", text)

    def test_a_price_you_set_says_so(self):
        shop = self.shop()
        shop["bare"].declare_price("zzz", 3, 15)
        self.assertIn("set here", self.rows(shop))

    def test_nothing_configured_does_not_raise(self):
        self.assertNotIn("own ·", self.rows({}))


class _Sink:
    """The two calls show_prices makes of a console when there is no panel."""

    def __init__(self, out):
        self.out = out

    def print(self, text="", **_kw):
        self.out.append(str(text))


if __name__ == "__main__":
    unittest.main()

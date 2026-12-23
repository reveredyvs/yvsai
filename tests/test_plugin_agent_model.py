"""A plugin agent's or skill's `model`, mapped onto the provider in use."""

from __future__ import annotations

import unittest

from tests.pluginrig import Rig
from yvsai.backend import providers as prov


def provider(models, info=None):
    return prov.Provider(
        name="sub",
        base_url="http://127.0.0.1:1/v1",
        model="m0",
        models=list(models),
        info=dict(info or {}),
    )


CLAUDE = [
    "claude-opus-4-1-20250805",
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-opus-5-5-20261001",
    "claude-sonnet-4-5",
    "claude-sonnet-5",
    "claude-haiku-5-5",
    "claude-fable-5-1",
    "gpt-5.2",
]


class TheFamily(unittest.TestCase):
    def test_a_family_is_its_newest_on_the_provider(self):
        p = provider(CLAUDE)
        self.assertEqual(prov.newest_of_family(p, "opus"), "claude-opus-5-5")
        self.assertEqual(prov.newest_of_family(p, "sonnet"), "claude-sonnet-5")
        self.assertEqual(prov.newest_of_family(p, "haiku"), "claude-haiku-5-5")
        self.assertEqual(prov.newest_of_family(p, "fable"), "claude-fable-5-1")

    def test_the_undated_id_is_taken_over_its_dated_twin(self):
        p = provider(["claude-opus-5-5-20261001", "claude-opus-5-5"])
        self.assertEqual(prov.newest_of_family(p, "opus"), "claude-opus-5-5")

    def test_a_routed_id_is_matched_by_its_last_part(self):
        p = provider(
            ["anthropic/claude-sonnet-4.5", "anthropic/claude-sonnet-5"]
        )
        self.assertEqual(
            prov.newest_of_family(p, "sonnet"), "anthropic/claude-sonnet-5"
        )

    def test_a_family_the_provider_does_not_list_is_nothing(self):
        p = provider(["gpt-5.2", "deepseek-chat"])
        self.assertEqual(prov.newest_of_family(p, "opus"), "")

    def test_a_word_inside_another_word_is_not_the_family(self):
        p = provider(["magnum-opusx-9"])
        self.assertEqual(prov.newest_of_family(p, "opus"), "")


class TheScoutsFacts(unittest.TestCase):
    """Where the model scout knows a model's `family` and `released`
    (`scout.fact`), they decide; the name is read where it knows none."""

    def facts(self, table):
        from unittest import mock

        return mock.patch.object(
            prov, "_scout_fact", lambda mid: dict(table.get(mid, {}))
        )

    def test_the_newest_release_of_the_family_wins_over_the_name(self):
        p = provider(["claude-opus-9", "opus-latest-alias"])
        table = {
            "claude-opus-9": {
                "family": "claude-opus",
                "released": "2026-01-01",
            },
            "opus-latest-alias": {
                "family": "claude-opus",
                "released": "2026-11-01",
            },
        }
        with self.facts(table):
            self.assertEqual(
                prov.newest_of_family(p, "opus"), "opus-latest-alias"
            )

    def test_a_family_that_only_ends_alike_is_not_matched_by_a_prefix(self):
        p = provider(["x-1"])
        with self.facts({"x-1": {"family": "magnum-opusx"}}):
            self.assertEqual(prov.newest_of_family(p, "opus"), "")

    def test_with_no_facts_the_name_decides(self):
        with self.facts({}):
            self.assertEqual(
                prov.newest_of_family(provider(CLAUDE), "opus"),
                "claude-opus-5-5",
            )


class TheSpawnsModel(unittest.TestCase):
    def setUp(self):
        from yvsai.tools import agent

        self.agent = agent

    def test_a_family_maps_to_the_newest_on_the_active_provider(self):
        p = provider(CLAUDE)
        self.assertEqual(
            self.agent.type_model("sonnet", p, plugin=True), "claude-sonnet-5"
        )

    def test_a_family_with_nothing_listed_is_the_sessions_model(self):
        p = provider(["gpt-5.2"])
        self.assertEqual(self.agent.type_model("opus", p, plugin=True), "")

    def test_a_full_id_the_provider_lists_is_used_as_given(self):
        p = provider(CLAUDE)
        self.assertEqual(
            self.agent.type_model("claude-opus-5", p, plugin=True),
            "claude-opus-5",
        )

    def test_a_plugins_full_id_the_provider_does_not_list_is_the_sessions(
        self,
    ):
        p = provider(["gpt-5.2"])
        self.assertEqual(
            self.agent.type_model("claude-opus-5", p, plugin=True), ""
        )

    def test_the_persons_own_type_keeps_what_it_wrote(self):
        """A type the user wrote may name `provider:model`, or an id the list
        has not caught up with; their word is taken, as before."""
        p = provider(["gpt-5.2"])
        self.assertEqual(
            self.agent.type_model("claude-opus-5", p, plugin=False),
            "claude-opus-5",
        )
        self.assertEqual(
            self.agent.type_model("deepseek:chat", p, plugin=False),
            "deepseek:chat",
        )

    def test_a_family_word_maps_for_the_persons_type_too(self):
        p = provider(CLAUDE)
        self.assertEqual(
            self.agent.type_model("haiku", p, plugin=False), "claude-haiku-5-5"
        )


class ThroughTheSpawn(Rig):
    def spawned(self, models):
        from unittest import mock

        from yvsai.core import agents
        from yvsai.store import agent_types
        from yvsai.tools import agent as agent_tools

        self.install()
        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(agents.create(goal="root", depth=0))
        launched = []
        for target, value in (
            (agents, "launch"),
            (prov.providers, "current"),
        ):
            fake = (
                (
                    lambda spec: (
                        launched.append(spec.id)
                        or agents.write_status(spec.id, state="idle")
                    )
                )
                if value == "launch"
                else (lambda: provider(models))
            )
            patch = mock.patch.object(target, value, fake)
            patch.start()
            self.addCleanup(patch.stop)
        out = agent_tools.AgentSpawn().run(
            role="a careful reviewer",
            goal="review the change",
            done_when="every file is read",
            report="a list of findings",
            type="p:r",
        )
        self.assertTrue(launched, out)
        return agents.read_spec(launched[-1])

    def test_the_child_runs_the_newest_sonnet(self):
        self.assertEqual(self.spawned(CLAUDE).model, "claude-sonnet-5")

    def test_with_no_sonnet_listed_it_runs_the_sessions_model(self):
        self.assertEqual(self.spawned(["gpt-5.2"]).model, "m0")

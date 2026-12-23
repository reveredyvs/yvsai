"""What subagents and workflow agents cost is on the composer's rule."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace

from tests import sandbox_home


class _Tree(unittest.TestCase):
    def setUp(self):
        from pathlib import Path

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-spend-"))
        sandbox_home(self, self.home)
        prev = os.environ.get("YVSAI_SESSION")
        os.environ["YVSAI_SESSION"] = "0123456789abcdef0123456789abcdef"
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_SESSION", prev)
                if prev
                else os.environ.pop("YVSAI_SESSION", None)
            )
        )
        from yvsai.core import agents

        self.A = agents
        was = agents.me()
        self.addCleanup(agents.set_self, was)
        self.addCleanup(agents.forget_tree_spend)

    def be(self, agent_id, depth):
        self.A.set_self(SimpleNamespace(id=agent_id, depth=depth))


class AChildRecordsWhatItSpent(_Tree):
    def test_a_child_adds_to_its_own_file(self):
        self.be("aaaa1111", 1)
        self.A.add_spend(paid=0.01, worth=0.0)
        self.A.add_spend(paid=0.02, worth=0.5, estimated=True)
        self.be("root0000", 0)
        got = self.A.tree_spend(fresh=True)
        self.assertAlmostEqual(got.paid, 0.03)
        self.assertAlmostEqual(got.worth, 0.5)
        self.assertTrue(got.worth_estimated)

    def test_the_root_records_nothing(self):
        # The terminal's own spend is on the app already; writing it
        # too would count it twice.
        self.be("root0000", 0)
        self.A.add_spend(paid=1.0, worth=0.0)
        self.assertEqual(self.A.tree_spend(fresh=True).paid, 0.0)

    def test_every_agent_in_the_tree_is_summed(self):
        for i, (aid, depth) in enumerate(
            (("aaaa1111", 1), ("bbbb2222", 2), ("cccc3333", 1))
        ):
            self.be(aid, depth)
            self.A.add_spend(paid=0.0, worth=0.1 * (i + 1))
        self.be("root0000", 0)
        self.assertAlmostEqual(self.A.tree_spend(fresh=True).worth, 0.6)

    def test_a_broken_file_counts_nothing_and_breaks_nothing(self):
        self.be("aaaa1111", 1)
        self.A.add_spend(paid=0.5, worth=0.0)
        (self.A.agent_dir("dddd4444") / "spend.json").write_text("{nope")
        self.be("root0000", 0)
        self.assertAlmostEqual(self.A.tree_spend(fresh=True).paid, 0.5)


class TheRuleShowsTheTree(_Tree):
    def app(self, spent=0.0, worth=0.0):
        return SimpleNamespace(
            _spent=spent,
            _spent_estimated=False,
            _worth=worth,
            _worth_estimated=True,
        )

    def test_children_are_added_to_the_session(self):
        from yvsai.ui import status

        self.be("aaaa1111", 1)
        self.A.add_spend(paid=0.0, worth=0.2, estimated=True)
        self.be("root0000", 0)
        self.A.tree_spend(fresh=True)
        self.assertEqual(status.slate_cost(self.app(worth=0.083)), "(~$0.283)")

    def test_with_no_children_it_is_as_before(self):
        from yvsai.ui import status

        self.be("root0000", 0)
        self.A.tree_spend(fresh=True)
        self.assertEqual(status.slate_cost(self.app(worth=0.083)), "(~$0.083)")


if __name__ == "__main__":
    unittest.main()

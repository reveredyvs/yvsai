"""An agent runs under its parent's fence, not under the settings file's."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from yvsai.core import agents, sandbox


class _Fence(unittest.TestCase):
    def setUp(self):
        saved = (
            sandbox.mode,
            sandbox.extra_roots,
            sandbox.extra_reads,
            sandbox.delegation,
            sandbox.hide,
        )

        def put_back():
            (
                sandbox.mode,
                sandbox.extra_roots,
                sandbox.extra_reads,
                sandbox.delegation,
                sandbox.hide,
            ) = saved

        self.addCleanup(put_back)


class TheParentsFenceIsRead(_Fence):
    def test_off(self):
        sandbox.configure("off")
        self.assertEqual(agents.fence_now()["sandbox"], "off")

    def test_every_value(self):
        sandbox.configure("workspace", "/w", "allow", secrets="/h", read="/r")
        self.assertEqual(
            agents.fence_now(),
            {
                "sandbox": "workspace",
                "sandbox_write": "/w",
                "sandbox_read": "/r",
                "sandbox_delegation": "allow",
                "sandbox_hide": "/h",
            },
        )


class ItRidesTheSpec(_Fence):
    def setUp(self):
        super().setUp()
        home = tempfile.mkdtemp()
        old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = home

        def back():
            if old is not None:
                os.environ["YVSAI_HOME"] = old

        self.addCleanup(back)

    def test_create_writes_the_parents_fence(self):
        sandbox.configure("off")
        spec = agents.create("look", parent=None, depth=1)
        self.assertEqual(spec.fence["sandbox"], "off")
        again = agents.read_spec(spec.id)
        self.assertEqual(again.fence["sandbox"], "off")

    def test_a_caller_that_names_one_keeps_it(self):
        sandbox.configure("off")
        spec = agents.create(
            "look", parent=None, depth=1, fence={"sandbox": "readonly"}
        )
        self.assertEqual(spec.fence, {"sandbox": "readonly"})


class TheChildUsesIt(_Fence):
    def setUp(self):
        super().setUp()
        from yvsai.core import child

        self.child = child
        # The file says what another terminal saved.
        self.file = {
            "sandbox": "workspace",
            "sandbox_write": "/elsewhere",
            "sandbox_read": "",
            "sandbox_delegation": "deny",
            "sandbox_hide": "",
        }
        self.child_setting = child._setting_text
        child._setting_text = lambda n, d: self.file.get(n, d)
        self.addCleanup(setattr, child, "_setting_text", self.child_setting)

    def spec(self, fence):
        return agents.Spec(id="x", goal="g", fence=fence)

    def test_the_parents_off_wins_over_the_file(self):
        self.child._configure_fence(self.spec({"sandbox": "off"}))
        self.assertEqual(sandbox.mode, "off")

    def test_the_parents_whole_fence(self):
        self.child._configure_fence(
            self.spec(
                {
                    "sandbox": "readonly",
                    "sandbox_write": "/w",
                    "sandbox_read": "/r",
                    "sandbox_delegation": "allow",
                    "sandbox_hide": "/h",
                }
            )
        )
        self.assertEqual(
            (
                sandbox.mode,
                sandbox.extra_roots,
                sandbox.extra_reads,
                sandbox.delegation,
                sandbox.hide,
            ),
            ("readonly", "/w", "/r", "allow", "/h"),
        )

    def test_an_older_spec_reads_the_file(self):
        self.child._configure_fence(self.spec({}))
        self.assertEqual(sandbox.mode, "workspace")
        self.assertEqual(sandbox.extra_roots, "/elsewhere")

    def test_the_child_start_asks_it(self):
        src = (
            Path(__file__).resolve().parents[1] / "src/yvsai/core/child.py"
        ).read_text()
        self.assertIn("_configure_fence(spec)", src)


if __name__ == "__main__":
    unittest.main()

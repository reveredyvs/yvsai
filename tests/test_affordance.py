"""The keys are advertised once."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SRC = Path(__file__).resolve().parents[1] / "src"


class NoRowAdvertisesAKey(unittest.TestCase):
    def test_no_summary_string_names_a_key(self):
        bad = []
        for p in sorted(SRC.rglob("*.py")):
            for n, line in enumerate(p.read_text().splitlines(), 1):
                # Comments are skipped: the claim is that no
                # code path can PRODUCE one of these, and a
                # comment produces nothing.
                if line.lstrip().startswith("#"):
                    continue
                if "ctrl" not in line.lower():
                    continue
                if "to expand" in line or "to show" in line:
                    bad.append(f"{p.relative_to(SRC)}:{n}: {line.strip()}")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_the_marker_survives(self):
        # The control.
        from yvsai.ui import render, theme

        s = render._fold_summary(
            theme.get(theme.DEFAULT),
            {"kind": "exit", "code": 0, "lines": 3, "tail": []},
            ok=True,
            elapsed="1s",
        )
        self.assertIn("⋯", s)

    def test_expanding_a_block_drops_the_marker(self):
        from yvsai.ui.screen import Block

        b = Block(kind="fog", lines=["a"], summary="  ✵ 3 calls ⋯", anchor=0)
        b.collapsed = False
        self.assertNotIn("⋯", b.header())

    def test_the_keys_are_still_somewhere(self):
        # They live in the keymap, which the footer and ? both read. If
        # this goes quiet the affordance is unlearnable rather than
        # quiet.
        from yvsai.ui import keymap

        every = " ".join(
            f"{b.key} {b.what}"
            for rows in keymap.groups().values()
            for b in rows
        )
        self.assertIn("^O", every.upper())


if __name__ == "__main__":
    unittest.main()

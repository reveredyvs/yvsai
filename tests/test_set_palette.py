"""`/set` in the palette offers what the old completer did, and more."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.core.params import defaults  # noqa: E402
from yvsai.ui import palette  # noqa: E402

commands.load()


class SetInThePalette(unittest.TestCase):
    def setUp(self):
        self.app = NS(settings=dict(defaults()))

    def test_a_parameter_row_carries_its_help(self):
        rows = {r.value: r for r in palette.rows_for(self.app, "/set ")}
        self.assertIn("Fused attention", rows["flash_attn"].hint)
        self.assertIn("on", rows["flash_attn"].hint)  # the current value

    def test_a_switch_reads_on_or_off_never_python(self):
        self.app.settings["sounds"] = False
        self.app.settings["motion"] = True
        rows = {r.value: r for r in palette.rows_for(self.app, "/set ")}
        for name, said in (("sounds", "off"), ("motion", "on")):
            if name not in rows:
                continue
            hint = rows[name].hint
            self.assertTrue(hint.lower().startswith(said + " "), hint)
            self.assertNotIn("True", hint)
            self.assertNotIn("False", hint)

    def test_fixed_values_are_a_third_level(self):
        rows = palette.rows_for(self.app, "/set flash_attn ")
        self.assertEqual([r.value for r in rows], ["on", "off", "auto"])

    def test_a_free_parameter_still_asks_for_text(self):
        rows = palette.rows_for(self.app, "/set temperature ")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].prompt)


if __name__ == "__main__":
    unittest.main()

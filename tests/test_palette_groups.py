"""Forty-nine commands with a first screen worth having."""

from __future__ import annotations

import importlib
import pkgutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def all_commands():
    from yvsai import commands as C

    for m in pkgutil.iter_modules(C.__path__):
        importlib.import_module(f"yvsai.commands.{m.name}")
    return C._REGISTRY


class EveryCommandHasASeat(unittest.TestCase):
    def test_every_declared_group_maps_to_a_world_group(self):
        from yvsai.ui.palette import WORLD

        for name, cmd in all_commands().items():
            with self.subTest(command=name):
                self.assertIn(cmd.group, WORLD, f"/{name} is homeless")

    def test_the_six_are_the_six(self):
        from yvsai.ui.palette import WORLD

        self.assertEqual(
            set(WORLD.values()),
            {
                "the record",
                "the vessel",
                "the instruments",
                "the seats",
                "the archive",
                "the rites",
            },
        )

    def test_agents_and_jobs_sit_with_the_seats(self):
        from yvsai.ui.palette import WORLD

        reg = all_commands()
        for name in ("agents", "jobs"):
            with self.subTest(command=name):
                self.assertEqual(WORLD[reg[name].group], "the seats")

    def test_the_wards_sit_with_the_rites(self):
        from yvsai.ui.palette import WORLD

        reg = all_commands()
        for name in ("yolo", "perms", "sudo"):
            with self.subTest(command=name):
                self.assertEqual(WORLD[reg[name].group], "the rites")

    def test_qq_is_in_the_record(self):
        from yvsai.ui.palette import WORLD

        self.assertEqual(WORLD[all_commands()["qq"].group], "the record")


class TheRowsArriveGrouped(unittest.TestCase):
    def rows(self, text="/"):
        from yvsai.ui import palette

        all_commands()
        return palette.rows_for(None, text)

    def test_a_row_knows_its_group(self):
        self.assertTrue(all(r.group for r in self.rows()))

    def test_rows_of_a_group_are_together(self):
        seen, order = set(), []
        for r in self.rows():
            if not order or order[-1] != r.group:
                self.assertNotIn(
                    r.group, seen, f"{r.group} appears in two runs"
                )
                seen.add(r.group)
                order.append(r.group)
        self.assertGreater(len(order), 1)

    def test_the_record_comes_first(self):
        # Conversation commands are what you reach for most; the first
        # screen should open on them rather than on whatever sorted
        # first.
        self.assertEqual(self.rows()[0].group, "the record")

    def test_filtering_still_narrows(self):
        # The control. Grouping must not break the thing the palette is
        # for.
        few = [r.value for r in self.rows("/sk")]
        self.assertTrue(few)
        self.assertLess(len(few), len(self.rows()))
        self.assertIn("skin", few)


if __name__ == "__main__":
    unittest.main()

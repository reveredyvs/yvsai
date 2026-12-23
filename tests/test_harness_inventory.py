"""The measurement tool runs, and says where each injection really lives."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

# Rows whose `name` is a concept rather than a symbol, each with the reason.
DESCRIPTIVE = {
    "memory block": "the rendered recall block; no single literal",
    "_review_ask head": "the opening of a builder, not the builder",
    "stale read (sibling)": "one branch of a note with several",
    "full envelope": "wrap()'s whole output, tags and sentence together",
    "shell_note wake": "one of shell_note's two forms, by its argument",
    "shell_note quiet": "the other form of the same builder",
}

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "harness_inventory.py"
SRC = ROOT / "src" / "yvsai"


def _run() -> tuple[subprocess.CompletedProcess, list[dict]]:
    with TemporaryDirectory() as tmp:
        out = Path(tmp) / "rows.json"
        proc = subprocess.run(
            [sys.executable, str(TOOL), str(out)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        rows = json.loads(out.read_text()) if out.exists() else []
    return proc, rows


class TheToolRuns(unittest.TestCase):
    def test_it_exits_clean(self):
        proc, _rows = _run()
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])

    def test_it_produces_a_catalogue(self):
        _proc, rows = _run()
        self.assertGreater(len(rows), 30)

    def test_it_measures_the_two_that_dominate(self):
        # HARNESS is the largest single string and among the cheapest;
        # SENTENCE is a fraction of its size and is paid per result.
        _proc, rows = _run()
        names = {r["name"] for r in rows}
        self.assertIn("HARNESS", names)
        self.assertIn("SENTENCE", names)

    def test_every_row_is_measured(self):
        _proc, rows = _run()
        for r in rows:
            self.assertGreater(r["tok"], 0, r["name"])


class EveryRowSaysWhereItReallyLives(unittest.TestCase):
    """The rot-preventer."""

    def test_the_site_file_exists(self):
        _proc, rows = _run()
        for r in rows:
            self.assertTrue(
                (SRC / r["site"]).is_file(), f"{r['name']}: {r['site']}"
            )

    def test_the_site_actually_defines_the_name(self):
        _proc, rows = _run()
        missing = []
        for r in rows:
            if r["name"] in DESCRIPTIVE:
                continue
            text = (SRC / r["site"]).read_text()
            if r["name"] not in text:
                missing.append(f"{r['name']} not in {r['site']}")
        self.assertEqual(missing, [])

    def test_every_descriptive_label_still_earns_its_exemption(self):
        # The exemption list may not outlive the rows it exempts, or it
        # becomes the second place this catalogue can rot.
        _proc, rows = _run()
        names = {r["name"] for r in rows}
        self.assertEqual(set(DESCRIPTIVE) - names, set())

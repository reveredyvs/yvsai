from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from yvsai import paths


class TheVendorDir(unittest.TestCase):
    def test_from_source_there_is_none(self):
        self.assertIsNone(paths.vendor_bin())
        env = {"PATH": "/usr/bin"}
        self.assertFalse(paths.prepend_vendor_path(env))
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_beside_a_built_binary_it_leads_the_path(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pkg = Path(tmp.name)
        (pkg / "yvsai.dist").mkdir()
        (pkg / "vendor" / "bin").mkdir(parents=True)
        exe = pkg / "yvsai.dist" / "yvsai"
        exe.write_text("")
        had = sys.executable
        sys.executable = str(exe)
        self.addCleanup(setattr, sys, "executable", had)
        self.assertEqual(paths.vendor_bin(), pkg / "vendor" / "bin")
        env = {"PATH": "/usr/bin"}
        self.assertTrue(paths.prepend_vendor_path(env))
        self.assertEqual(env["PATH"], f"{pkg / 'vendor' / 'bin'}:/usr/bin")
        # Once. A second call must not stack the entry.
        self.assertFalse(paths.prepend_vendor_path(env))
        self.assertEqual(env["PATH"].count(str(pkg / "vendor" / "bin")), 1)

    def test_main_prepends_before_anything_probes(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text()
        body = src[src.index("def main() -> None:") :]
        self.assertLess(
            body.index("paths.prepend_vendor_path()"),
            body.index('"--help"'),
        )

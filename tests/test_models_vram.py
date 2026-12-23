"""One nvidia-smi per discovery, not one per GGUF."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class OneProbePerDiscovery(unittest.TestCase):
    def test_two_profiles_cost_one_subprocess(self):
        from yvsai.backend import gguf, models

        calls = []
        real = subprocess.run

        def fake(argv, *a, **kw):
            calls.append(argv[0])
            return NS(stdout="4096\n", returncode=0)

        shape = NS(
            size_gb=2.0,
            train_ctx=32768,
            is_moe=False,
            layers=32,
            experts=0,
            experts_used=0,
        )
        prev = gguf.shape_of
        gguf.shape_of = lambda *a, **k: shape
        self.addCleanup(setattr, gguf, "shape_of", prev)
        subprocess.run = fake
        self.addCleanup(setattr, subprocess, "run", real)
        models.forget_vram()
        models._profile_for(Path("/tmp/a.gguf"), 1)
        models._profile_for(Path("/tmp/b.gguf"), 1)
        self.assertEqual(calls.count("nvidia-smi"), 1)

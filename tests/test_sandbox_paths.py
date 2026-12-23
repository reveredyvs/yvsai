"""HOME set-but-empty must not send fence paths to the filesystem root."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from yvsai import paths
from yvsai.core import sandbox

HOME = paths.home_dir()


class TestEmptyHome(unittest.TestCase):
    def test_expanduser_robust_under_empty_home(self):
        with mock.patch.dict(os.environ, {"HOME": ""}):
            self.assertEqual(
                paths.expanduser_robust("~/.cache"),
                os.path.join(HOME, ".cache"),
            )
            self.assertEqual(paths.expanduser_robust("~"), HOME)

    def test_home_under_empty_home(self):
        with mock.patch.dict(os.environ, {"HOME": ""}):
            h = str(paths.home())
            self.assertTrue(
                os.path.isabs(h) and os.path.dirname(h) != "/",
                f"paths.home() went relative or root-level: {h}",
            )

    def test_roots_for_under_empty_home(self):
        with tempfile.TemporaryDirectory() as state:
            with mock.patch.dict(
                os.environ,
                {"HOME": "", "YVSAI_HOME": state, "YVSAI_SESSION": ""},
            ):
                roots = sandbox.roots_for(HOME, "~/.cache")
        self.assertIn(os.path.join(HOME, ".cache"), roots)
        self.assertFalse(
            any(os.path.dirname(r) == "/" for r in roots),
            f"a root-level write root leaked through: {roots}",
        )

    def test_read_roots_carry_the_network_set(self):
        rr = sandbox.read_roots()
        for p in (
            "/etc/resolv.conf",
            "/run/systemd/resolve",
            "/etc/ssl/certs",
            "/etc/hosts",
            "/etc/nsswitch.conf",
        ):
            self.assertIn(
                p, rr, f"network path missing from the read set: {p}"
            )

    def test_belt_skips_nonexistent_root_level_root(self):
        with mock.patch.dict(os.environ, {"HOME": ""}):
            roots = sandbox.roots_for(HOME, "/.cache")
        self.assertNotIn(
            "/.cache", roots, "a non-existent root-level root must be skipped"
        )
        self.assertIn(
            os.path.join(HOME, ".cache"),
            roots,
            "the persisted '/.cache' residue must heal to the real cache dir",
        )
        self.assertIn(HOME, roots, "the real roots survive the skip")


if __name__ == "__main__":
    unittest.main()

"""Nothing under the state directory is readable by anyone else."""

from __future__ import annotations

import json
import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai import paths
from yvsai.store import config_io

from . import sandbox_home


def mode_of(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


class NoChmod:
    """Forbid chmod for the duration of a write."""

    def __init__(self, case: unittest.TestCase):
        self.case = case

    def __enter__(self):
        def boom(*a, **k):
            raise AssertionError(
                "chmod on the write path: the mode must be set when the "
                "file is created, not after it exists"
            )

        self._os, self._path = os.chmod, Path.chmod
        os.chmod, Path.chmod = boom, boom
        return self

    def __exit__(self, *exc):
        os.chmod, Path.chmod = self._os, self._path
        return False


class ConfigFilesArePrivate(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_a_saved_config_is_not_readable_by_the_group(self):
        p = self.dir / "telegram.json"
        config_io.save(p, {"token": "s3cret"})
        self.assertEqual(mode_of(p), 0o600, f"{p} is {oct(mode_of(p))}")

    def test_that_is_the_default_and_not_something_to_opt_into(self):
        """Every caller gets it, including ones written after this test."""
        p = self.dir / "anything.json"
        config_io.save(p, {"a": 1})
        self.assertEqual(mode_of(p), 0o600)

    def test_the_mode_is_set_at_creation_not_chmodded_after(self):
        p = self.dir / "settings.json"
        with NoChmod(self):
            config_io.save(p, {"a": 1})
        self.assertEqual(mode_of(p), 0o600)

    def test_a_wider_mode_can_be_asked_for_explicitly(self):
        """The default is tight; a caller that genuinely wants otherwise says
        so at the call site, where it can be read."""
        p = self.dir / "public.json"
        config_io.save(p, {"a": 1}, mode=0o644)
        self.assertEqual(mode_of(p), 0o644)

    def test_an_existing_loose_file_is_tightened_on_the_next_save(self):
        """A fix that only applies to files created from now on fixes nothing."""
        p = self.dir / "old.json"
        p.write_text("{}\n")
        os.chmod(p, 0o664)
        config_io.save(p, {"a": 1})
        self.assertEqual(mode_of(p), 0o600)

    def test_the_content_still_round_trips(self):
        """The control."""
        p = self.dir / "round.json"
        config_io.save(p, {"token": "x", "peers": [1, 2]}, "a header")
        self.assertEqual(config_io.load(p), {"token": "x", "peers": [1, 2]})
        self.assertIn("a header", p.read_text())

    def test_the_temp_file_does_not_survive(self):
        p = self.dir / "tmp.json"
        config_io.save(p, {"a": 1})
        self.assertEqual([f.name for f in self.dir.iterdir()], ["tmp.json"])


class TheStateDirectoryIsPrivate(unittest.TestCase):
    """0775 on the root means every file under it is reachable regardless of
    its own mode."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        sandbox_home(self, self.root)

    def test_ensure_makes_the_root_private(self):
        paths.ensure()
        self.assertEqual(mode_of(self.root), 0o700)

    def test_ensure_repairs_a_root_that_is_already_loose(self):
        self.root.mkdir(parents=True)
        os.chmod(self.root, 0o775)
        paths.ensure()
        self.assertEqual(mode_of(self.root), 0o700)

    def test_it_repairs_config_files_left_loose_by_an_older_version(self):
        self.root.mkdir(parents=True)
        loose = self.root / "telegram.json"
        loose.write_text(json.dumps({"token": "s3cret"}))
        os.chmod(loose, 0o664)
        paths.ensure()
        self.assertEqual(mode_of(loose), 0o600)

    def test_repair_does_not_touch_the_contents(self):
        self.root.mkdir(parents=True)
        loose = self.root / "providers.json"
        loose.write_text('{"a": 1}')
        os.chmod(loose, 0o664)
        paths.ensure()
        self.assertEqual(json.loads(loose.read_text()), {"a": 1})

    def test_ensure_is_still_idempotent(self):
        self.assertEqual(paths.ensure(), self.root)
        self.assertEqual(paths.ensure(), self.root)


class TheRealWritersUseIt(unittest.TestCase):
    """config_io is not the only thing that writes JSON into the root, and a
    fix in one writer is a fix in one writer."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        sandbox_home(self, self.root)
        paths.ensure()

    def test_the_mcp_config_is_private(self):
        from yvsai.mcp import config as mcpcfg

        spec = '{"x": {"command": "true", "env": {"K": "s3cret"}}}'
        mcpcfg.save(mcpcfg.parse_snippet(spec))
        self.assertEqual(mode_of(paths.mcp_file()), 0o600)

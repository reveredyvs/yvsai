"""A superseded default is dropped from the file that froze it, once."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.store import config_io  # noqa: E402
from yvsai.store import settings as st  # noqa: E402

from . import sandbox_home  # noqa: E402


class _Home(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        sandbox_home(self, self.home)

    def file(self) -> Path:
        return st.config_file()

    def write(self, d: dict) -> None:
        config_io.save(self.file(), d)

    def stored(self) -> dict:
        return json.loads(self.file().read_text())


class AFileFromBeforeIsStillCaught(_Home):
    def test_the_frozen_value_is_dropped_and_said(self):
        self.write({"max_tokens": 1024})
        s = st.load_settings()
        self.assertEqual(s["max_tokens"], -1)
        self.assertIn("max_tokens", " ".join(st.migrations_applied()))

    def test_the_load_records_what_it_has_dropped(self):
        self.write({"max_tokens": 1024})
        st.save_settings(st.load_settings())
        self.assertEqual(self.stored()["_superseded"]["max_tokens"], 1024)
        self.assertNotIn("max_tokens", self.stored())


class AValueChosenAfterwardsIsKept(_Home):
    def test_the_old_default_chosen_again_survives_a_restart(self):
        st.save_settings(st.load_settings())  # a first start
        s = st.load_settings()
        s["max_tokens"] = 1024  # `/set max_tokens 1024`
        st.save_settings(s)
        self.assertEqual(st.load_settings()["max_tokens"], 1024)
        self.assertEqual(st.migrations_applied(), [])

    def test_a_switch_turned_back_on_stays_on(self):
        old, new = st.SUPERSEDED["sounds"]
        self.assertEqual((old, new), (True, False))
        st.save_settings(st.load_settings())
        s = st.load_settings()
        s["sounds"] = True  # `/set sounds on`
        st.save_settings(s)
        self.assertIs(st.load_settings()["sounds"], True)

    def test_a_file_from_before_drops_once_then_keeps(self):
        self.write({"sounds": True})
        s = st.load_settings()
        self.assertIs(s["sounds"], False)
        st.save_settings(s)
        s = st.load_settings()
        s["sounds"] = True
        st.save_settings(s)
        self.assertIs(st.load_settings()["sounds"], True)


class ALaterEntryStillReachesTheFile(_Home):
    def test_a_new_old_default_for_the_same_key_is_caught(self):
        st.save_settings(st.load_settings())
        self.assertEqual(self.stored()["_superseded"]["max_tokens"], 1024)
        stamp = self.stored()["_superseded"]
        self.write({"_superseded": stamp, "max_tokens": -1})
        moved = dict(st.SUPERSEDED, max_tokens=(-1, 8192))
        with (
            mock.patch.object(st, "SUPERSEDED", moved),
            mock.patch.dict(
                st.ALL, {"max_tokens": _with_default(st.ALL["max_tokens"])}
            ),
        ):
            self.assertEqual(st.load_settings()["max_tokens"], 8192)


def _with_default(p):
    import dataclasses

    return dataclasses.replace(p, default=8192)


class TheProjectsLineIsTheProjects(_Home):
    def setUp(self):
        super().setUp()
        self._psc = paths.current_scope()
        self.addCleanup(paths.set_current_scope, self._psc)
        paths.set_current_scope("github.com/you/repo")
        self.proj = paths.project_root_dir()
        self.proj.mkdir(parents=True, exist_ok=True)

    def test_a_project_that_pins_the_old_default_keeps_it(self):
        config_io.save(self.proj / "settings.json", {"text_weight": "heavy"})
        s = st.load_settings()
        self.assertEqual(s["text_weight"], "heavy")
        st.save_settings(s)
        on_disk = json.loads((self.proj / "settings.json").read_text())
        self.assertEqual(on_disk["text_weight"], "heavy")


if __name__ == "__main__":
    unittest.main()

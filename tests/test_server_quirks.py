"""A flag the server threw away looked exactly like one it honoured."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.backend import server as srv  # noqa: E402


REAL = (
    "0.04.909.764 W srv    load_model: cache_reuse is not supported by "
    "this context, it will be disabled\n"
    "0.05.244.920 I srv    load_model: initializing, n_slots = 1\n"
)


class ItReadsTheServersOwnReply(unittest.TestCase):
    def test_the_real_line_is_recognised(self):
        """Pasted from the log, not invented."""
        self.assertEqual(srv.discarded_flags(REAL), ["--cache-reuse"])

    def test_an_ordinary_launch_reports_nothing(self):
        self.assertEqual(
            srv.discarded_flags(
                "I srv  llama_server: model loaded\n"
                "I srv  llama_server: listening on http://127.0.0.1:8080\n"
            ),
            [],
        )

    def test_it_does_not_fire_on_the_word_appearing(self):
        """A pattern keyed to plausible text fires on messages it does not
        understand, and here that means dropping a flag the server was
        honouring."""
        self.assertEqual(
            srv.discarded_flags("--cache-reuse 256 --spec-type none"), []
        )
        self.assertEqual(srv.discarded_flags(""), [])


class ItIsNotAskedForTwice(unittest.TestCase):
    def setUp(self):
        f = paths.server_quirks_file()
        self.saved = f.read_text() if f.exists() else None
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{}")

        def restore():
            if self.saved is None:
                f.unlink(missing_ok=True)
            else:
                f.write_text(self.saved)

        self.addCleanup(restore)

    def test_the_first_refusal_is_recorded_and_reported_as_new(self):
        fresh = srv.note_refused("some-model", ["--cache-reuse"])
        self.assertEqual(fresh, ["--cache-reuse"])
        self.assertEqual(srv.refused_flags("some-model"), ["--cache-reuse"])

    def test_the_second_is_recorded_and_not_reported(self):
        """The announcement is worth making once."""
        srv.note_refused("some-model", ["--cache-reuse"])
        self.assertEqual(srv.note_refused("some-model", ["--cache-reuse"]), [])

    def test_it_is_remembered_per_model(self):
        srv.note_refused("cannot-shift", ["--cache-reuse"])
        self.assertEqual(srv.refused_flags("can-shift"), [])

    def test_a_corrupt_file_is_not_fatal(self):
        paths.server_quirks_file().write_text("{ not json")
        self.assertEqual(srv.refused_flags("anything"), [])

    def test_it_is_readable_with_cat(self):
        srv.note_refused("some-model", ["--cache-reuse"])
        data = json.loads(paths.server_quirks_file().read_text())
        self.assertEqual(data["some-model"], ["--cache-reuse"])


class TheLaunchLineStopsAskingForIt(unittest.TestCase):
    """The half that is easy to leave untested: recording the refusal and
    acting on it are two different things, and only the second one changes what
    the server is told."""

    def setUp(self):
        f = paths.server_quirks_file()
        self.saved = f.read_text() if f.exists() else None
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{}")

        def restore():
            if self.saved is None:
                f.unlink(missing_ok=True)
            else:
                f.write_text(self.saved)

        self.addCleanup(restore)

    def _argv(self, name: str) -> list[str]:
        from yvsai.backend.models import Model

        m = Model(path=Path("/tmp/x.gguf"), name=name, size_bytes=1)
        return srv.build_argv(m, {"cache_reuse": 256})

    def test_it_is_asked_for_until_it_is_refused(self):
        self.assertIn("--cache-reuse", self._argv("fresh-model"))

    def test_it_is_not_asked_for_after(self):
        srv.note_refused("refused-model", ["--cache-reuse"])
        self.assertNotIn("--cache-reuse", self._argv("refused-model"))

    def test_only_the_refused_flag_goes(self):
        """A command line missing everything would also pass the test above."""
        srv.note_refused("refused-model", ["--cache-reuse"])
        argv = self._argv("refused-model")
        for still in ("--jinja", "-m", "--alias"):
            self.assertIn(still, argv)

    def test_another_model_still_asks(self):
        srv.note_refused("refused-model", ["--cache-reuse"])
        self.assertIn("--cache-reuse", self._argv("other-model"))


if __name__ == "__main__":
    unittest.main()

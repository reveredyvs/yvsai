"""The embeddings service: one query vector per turn, page vectors in the
background, and the boot line that says which case holds.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.backend import embedder as E  # noqa: E402

E.PORT = 18090  # see tests/test_embedder.py
from yvsai.core import embeddings as S  # noqa: E402
from yvsai.store.memory_pages import Memory  # noqa: E402
from tests.test_embedder import bag, fake_launch_factory  # noqa: E402


def store(tmp: Path) -> Memory:
    mem = Memory(
        global_dir=tmp / "g",
        project_dir=tmp / "p",
        index_path=tmp / "index.db",
        scope="proj",
    )
    mem.write(
        "project",
        "durable",
        "the cached price is served first\n\nwhy: the api is slow",
        name="cached-price",
        description="cached price",
    )
    mem.write(
        "project",
        "durable",
        "the proxy port is 8319\n\nwhy: the lan gateway",
        name="proxy-port",
        description="proxy port",
    )
    return mem


class TheBootLine(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-embs-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = store(self.dir)
        self.addCleanup(self.mem.close)

    def test_off_by_setting_says_so_and_is_inactive(self):
        svc = S.Embeddings.open(
            self.mem, {"embeddings": False}, self.dir / "index.db"
        )
        self.assertFalse(svc.active)
        self.assertIn("off", svc.status())
        self.assertIn("embeddings", svc.status())
        self.assertIsNone(svc.turn_vector("cached price"))

    def test_no_model_file_names_the_install_command(self):
        svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            installed=lambda: False,
            binary=lambda: Path("/bin/true"),
        )
        self.assertFalse(svc.active)
        self.assertIn("/server install embedder", svc.status())

    def test_no_binary_says_so(self):
        svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            installed=lambda: True,
            binary=lambda: None,
        )
        self.assertFalse(svc.active)
        self.assertIn("llama-server", svc.status())

    def test_ready_says_lazy_and_names_no_vendor(self):
        svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            installed=lambda: True,
            binary=lambda: Path("/bin/true"),
        )
        self.assertTrue(svc.active)
        low = svc.status().lower()
        self.assertIn("first need", low)
        self.assertNotIn("mongodb", low)


class TheTurnVector(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-embs-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = store(self.dir)
        self.addCleanup(self.mem.close)
        self.launch = fake_launch_factory()
        self.emb = E.Embedder(launch=self.launch, installed=lambda: True)
        self.addCleanup(self.emb.stop)
        self.svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            embedder=self.emb,
            installed=lambda: True,
            binary=lambda: Path("/bin/true"),
        )
        # Joins the page pass before the temp dir goes: a daemon thread
        # writing into a deleted store is a traceback from nowhere.
        self.addCleanup(self.svc.close)

    def test_boot_starts_nothing(self):
        self.assertEqual(self.launch.started, [])

    def test_the_first_need_starts_the_server_once(self):
        v = self.svc.turn_vector("the cached price")
        self.assertEqual(v, bag("the cached price"))
        self.assertEqual(len(self.launch.started), 1)
        # The same text again is served from the turn's cache: one
        # call.
        calls = self.launch.started[0].server.calls
        n = len(calls)
        self.assertEqual(self.svc.turn_vector("the cached price"), v)
        self.assertEqual(len(calls), n)

    def test_pages_embed_in_the_background_after_the_first_start(self):
        self.svc.turn_vector("cached price")
        th = self.svc.index_pages()
        if th is not None:
            th.join(10)
        self.assertEqual(self.svc.vectors.count(E.MODEL_ID), 2)
        hits = self.svc.rank(bag("cached price"))
        self.assertEqual(hits[0].slug, "cached-price")
        # A second pass has nothing to do.
        self.assertIsNone(self.svc.index_pages())

    def test_a_write_embeds_the_new_page_and_forget_drops_it(self):
        self.svc.turn_vector("x")
        th = self.svc.index_pages()
        th and th.join(10)
        self.mem.write(
            "project",
            "durable",
            "the booking calendar id\n\nwhy: it is required",
            name="booking-calendar",
            description="booking calendar",
        )
        self.assertIsNotNone(self.svc.vectors.get("booking-calendar"))
        self.assertEqual(
            self.svc.rank(bag("booking"))[0].slug, "booking-calendar"
        )
        self.mem.forget("booking-calendar")
        self.assertEqual(
            [
                h.slug
                for h in self.svc.rank(bag("booking"))
                if h.slug == "booking-calendar"
            ],
            [],
        )

    def test_a_failed_start_answers_none_and_says_why_once(self):
        def launch(port, logfile):
            raise FileNotFoundError("llama-server")

        emb = E.Embedder(launch=launch, installed=lambda: True)
        svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            embedder=emb,
            installed=lambda: True,
            binary=lambda: Path("/bin/true"),
        )
        self.assertIsNone(svc.turn_vector("cached price"))
        self.assertFalse(svc.active)
        self.assertIn("llama-server", svc.status())
        self.assertTrue(svc.take_notice())
        self.assertIsNone(svc.turn_vector("cached price again"))
        self.assertEqual(svc.take_notice(), "")


class ANamedCorpus(unittest.TestCase):
    """Texts that are not pages ride the same background pass."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-corp-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = store(self.dir)
        self.addCleanup(self.mem.close)
        self.launch = fake_launch_factory()
        self.emb = E.Embedder(launch=self.launch, installed=lambda: True)
        self.addCleanup(self.emb.stop)
        self.svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            embedder=self.emb,
            installed=lambda: True,
            binary=lambda: Path("/bin/true"),
        )
        self.addCleanup(self.svc.close)

    def _pass(self):
        th = self.svc.index_pages()
        if th is not None:
            th.join(10)

    def test_wanted_texts_embed_on_the_pass_and_rank(self):
        self.svc.want(
            "tools",
            {
                "grep": "search files for a pattern",
                "cached": "the cached price of a widget",
            },
        )
        # Nothing embeds before the embedder is up.
        self.assertEqual(self.launch.started, [])
        self.svc.turn_vector("warm up")
        self._pass()
        hits = self.svc.rank_corpus("tools", bag("cached price"))
        self.assertEqual(hits[0].slug, "cached")
        self.assertEqual(len(hits), 2)

    def test_a_changed_text_is_stale_and_an_unchanged_one_is_not(self):
        self.svc.want("tools", {"grep": "search files"})
        self.svc.turn_vector("x")
        self._pass()
        calls = self.launch.started[0].server.calls
        n = len(calls)
        self.svc.want("tools", {"grep": "search files"})
        self.assertIsNone(self.svc.index_pages())
        self.assertEqual(len(calls), n)
        self.svc.want("tools", {"grep": "search files for the proxy port"})
        self._pass()
        self.assertGreater(len(calls), n)
        hits = self.svc.rank_corpus("tools", bag("proxy port"))
        self.assertGreater(hits[0].score, 0.5)

    def test_a_key_no_longer_wanted_is_dropped(self):
        self.svc.want("tools", {"grep": "run the tests", "old": "proxy port"})
        self.svc.turn_vector("x")
        self._pass()
        self.assertEqual(len(self.svc.rank_corpus("tools", bag("tests"))), 2)
        self.svc.want("tools", {"grep": "run the tests"})
        self._pass()
        self.assertEqual(
            [h.slug for h in self.svc.rank_corpus("tools", bag("tests"))],
            ["grep"],
        )


class TheInstallVerb(unittest.TestCase):
    def run_verb(self, shipped=None):
        from yvsai.commands import model as M

        calls = []
        old = E.install_embedder
        E.install_embedder = lambda: calls.append(1) or Path("/x/m.gguf")
        self.addCleanup(setattr, E, "install_embedder", old)
        old_shipped = E.shipped
        E.shipped = lambda: shipped
        self.addCleanup(setattr, E, "shipped", old_shipped)
        lines = []

        class T:
            pass

        class R:
            @staticmethod
            def info(msg, t):
                lines.append(("info", msg))

            @staticmethod
            def ok(msg, t):
                lines.append(("ok", msg))

            @staticmethod
            def error(msg, t):
                lines.append(("error", msg))

            @staticmethod
            def warn(msg, t):
                lines.append(("warn", msg))

            @staticmethod
            def result_row(verb, text, t, **kw):
                tail = " ".join(map(str, kw.get("lines") or ()))
                lines.append(("ok", f"{text} {tail}".strip()))

        old_render = M.render
        M.render = R
        self.addCleanup(setattr, M, "render", old_render)

        class App:
            t = T()

        M.cmd_server(App(), "install embedder")
        return calls, lines

    def test_server_install_embedder_fetches_the_model(self):
        calls, lines = self.run_verb()
        self.assertEqual(calls, [1])
        self.assertTrue(any(k == "ok" and "installed" in m for k, m in lines))

    def test_a_build_that_ships_it_fetches_nothing(self):
        calls, lines = self.run_verb(shipped=Path("/pkg/vendor/models/m"))
        self.assertEqual(calls, [])
        said = " ".join(m for _, m in lines)
        self.assertIn("ships with this build", said)
        self.assertIn("/pkg/vendor/models/m", said)


if __name__ == "__main__":
    unittest.main()

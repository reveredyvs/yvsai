"""The embedder: a second llama-server, on CPU, started on first need."""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import inspect
import unittest
from unittest import mock
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.backend import embedder as E  # noqa: E402

# A port range of the tests' own. The machine that runs them may have a live
# embedder of this very model on 8090, and a start ADOPTS one it finds.
E.PORT = 18090

# A fake server whose vectors are word bags over a fixed vocabulary
VOCAB = "price cached calendar booking proxy port tests widget".split()


def bag(text: str) -> list[float]:
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    return [1.0 if w in words else 0.0 for w in VOCAB]


class FakeLlama(http.server.BaseHTTPRequestHandler):
    max_chars = 10_000  # inputs longer than this are refused, like -c 512

    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        elif self.path == "/props":
            self._json(
                200, {"model_path": "x.gguf", "model_alias": E.MODEL_ID}
            )
        elif self.path == "/v1/models":
            self._json(200, {"data": [{"id": E.MODEL_ID}]})
        else:
            self._json(404, {"error": "no"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n) or b"{}")
        texts = body.get("input")
        if isinstance(texts, str):
            texts = [texts]
        self.server.calls.append(list(texts))
        if any(len(t) > self.max_chars for t in texts):
            self._json(
                500,
                {"error": {"message": "input is too large to process"}},
            )
            return
        data = [
            {"object": "embedding", "index": i, "embedding": bag(t)}
            for i, t in enumerate(texts)
        ]
        self._json(200, {"object": "list", "data": data})

    def _json(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class FakeProc:
    """What `launch` returns: enough of a Popen to be polled and killed."""

    def __init__(self, server):
        self.server = server
        self.pid = 4242
        self._dead = False

    def poll(self):
        return 0 if self._dead else None

    def terminate(self):
        self._dead = True
        self.server.shutdown()
        self.server.server_close()

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminate()


def fake_launch_factory(max_chars: int = 10_000):
    """A `launch(port, logfile)` that starts the fake server on `port`."""
    started = []

    def launch(port, logfile):
        handler = type("H", (FakeLlama,), {"max_chars": max_chars})
        srv = http.server.HTTPServer(("127.0.0.1", port), handler)
        srv.calls = []
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        proc = FakeProc(srv)
        started.append(proc)
        return proc

    launch.started = started
    return launch


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-emb-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.launch = fake_launch_factory()
        self.emb = E.Embedder(launch=self.launch, installed=lambda: True)
        self.addCleanup(self.emb.stop)

    def test_start_waits_for_health_and_records_the_port(self):
        self.assertTrue(self.emb.start())
        self.assertTrue(self.emb.running)
        self.assertGreater(self.emb.port, 0)
        self.assertEqual(len(self.launch.started), 1)

    def test_a_second_start_is_a_no_op(self):
        self.emb.start()
        self.emb.start()
        self.assertEqual(len(self.launch.started), 1)

    def test_embed_returns_one_vector_per_text(self):
        vecs = self.emb.embed(["the cached price", "the proxy port"])
        self.assertEqual(len(vecs), 2)
        self.assertEqual(vecs[0], bag("the cached price"))

    def test_query_carries_the_models_prefix(self):
        self.emb.query("cached price")
        sent = self.launch.started[0].server.calls[-1][0]
        self.assertTrue(sent.startswith(E.QUERY_PREFIX))
        self.assertTrue(sent.endswith("cached price"))

    def test_stop_ends_the_process(self):
        self.emb.start()
        self.emb.stop()
        self.assertFalse(self.emb.running)
        self.assertEqual(self.launch.started[0].poll(), 0)

    def test_the_pid_is_kept_off_the_orphan_kill_list(self):
        """`ServerManager.start()` SIGKILLs every llama-server but its own on
        each /model and /restart; the embedder is a llama-server."""
        from yvsai.backend import server

        self.emb.start()
        self.assertIn(4242, server.KEEP_PIDS)
        self.emb.stop()
        self.assertNotIn(4242, server.KEEP_PIDS)


class ItOutlivesNothing(unittest.TestCase):
    """Three guards: the child asks the kernel to end it when its parent dies;
    a start reaps embedders already reparented to init."""

    def test_the_launch_binds_the_child_to_its_parent(self):
        import inspect

        src = inspect.getsource(E._launch)
        self.assertIn("preexec_fn", src)
        self.assertIn("_die_with_parent", src)

    def test_a_start_on_a_turns_thread_outlives_the_turn(self):
        """Every turn runs on a fresh worker thread, the parent-death signal
        fires when the THREAD that forked exits, and the first turn that wants
        a vector is what starts the embedder."""
        inner = fake_launch_factory()
        children = []

        def launch(port, logfile):
            proc = inner(port, logfile)
            child = subprocess.Popen(
                ["sleep", "60"],
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                preexec_fn=E._die_with_parent,
            )
            children.append(child)
            stop = proc.terminate

            def terminate():
                if child.poll() is None:
                    child.kill()
                child.wait()
                stop()

            proc.poll = child.poll
            proc.terminate = proc.kill = terminate
            return proc

        emb = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(emb.stop)
        turn = threading.Thread(target=emb.start)
        turn.start()
        turn.join()
        time.sleep(0.5)
        self.assertEqual(len(children), 1)
        self.assertIsNone(children[0].poll(), "died with the turn's thread")
        # The next turn finds it up rather than starting another.
        self.assertTrue(emb._alive())
        self.assertEqual(len(children), 1)
        self.assertEqual(emb.reason, "")

    def test_orphans_of_this_model_are_reaped(self):
        killed = []
        ours = "llama-server -m x --embeddings --alias " + E.MODEL_ID
        table = {
            7: (1, "/usr/lib/systemd/systemd --user"),
            8: (1, "python -m yvsai --child abc"),
            41: (1, ours),  # reparented to init
            42: (999, ours),
            43: (1, "llama-server -m y --alias chat-model"),  # not ours
            44: (7, ours),  # reparented to the user's subreaper
            45: (8, ours),
        }
        got = E.reap_orphans(
            processes=lambda: table.items(),
            kill=lambda pid: killed.append(pid),
        )
        self.assertEqual(got, [41, 44])
        self.assertEqual(killed, [41, 44])

    def test_an_orphan_is_killed_outright(self):
        import signal

        sent = []
        ours = "llama-server -m x --embeddings --alias " + E.MODEL_ID
        with mock.patch.object(
            os, "kill", lambda pid, sig: sent.append((pid, sig))
        ):
            E.reap_orphans(processes=lambda: {41: (1, ours)}.items())
        self.assertEqual(sent, [(41, signal.SIGKILL)])

    def test_the_chat_servers_orphan_kill_spares_any_embedder(self):
        from yvsai.backend import server

        cmds = {
            111: "llama-server -m leaf.gguf --embeddings --alias "
            + E.MODEL_ID,
            222: "llama-server -m chat.gguf -ngl 99 --port 8080",
            333: "llama-server -m other.gguf --embeddings --port 9000",
        }
        killed = []
        m = server.ServerManager()
        m._wait_vram_free = lambda: None
        n = m.kill_orphans(
            pids=lambda: list(cmds),
            cmdline=lambda pid: cmds.get(pid, ""),
            kill=killed.append,
        )
        self.assertEqual(killed, [222])
        self.assertEqual(n, 1)

    def test_a_server_of_this_model_on_the_port_is_adopted_not_started(self):
        launch = fake_launch_factory()
        first = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(first.stop)
        self.assertTrue(first.start())
        # A second embedder finds the first on the port and adopts it.
        second = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(second.stop)
        self.assertTrue(second.start())
        self.assertEqual(len(launch.started), 1)
        self.assertTrue(second.adopted)
        self.assertEqual(second.port, first.port)
        self.assertEqual(len(second.embed(["cached price"])), 1)
        second.stop()
        self.assertEqual(launch.started[0].poll(), None)
        self.assertTrue(first.health())


class WhenItCannotStart(unittest.TestCase):
    def test_no_model_file_fails_once_with_a_reason(self):
        calls = []

        def launch(port, logfile):
            calls.append(port)
            raise AssertionError("must not launch without the file")

        emb = E.Embedder(launch=launch, installed=lambda: False)
        self.assertFalse(emb.start())
        self.assertTrue(emb.failed)
        self.assertIn("install", emb.reason)
        self.assertFalse(emb.start())  # not retried
        self.assertEqual(calls, [])

    def test_with_no_chat_server_it_runs_the_one_the_package_ships(self):
        import subprocess as sp

        from yvsai import paths
        from yvsai.backend import server

        shipped = Path(tempfile.mkdtemp()) / "llama-server"
        shipped.write_text("")
        seen = []

        class Popen:
            def __init__(self, argv, **_kw):
                seen.append(argv[0])

        with (
            mock.patch.object(server, "find_binary", lambda: None),
            mock.patch.object(paths, "vendor_llama", lambda: shipped),
            mock.patch.object(sp, "Popen", Popen),
            mock.patch.object(E, "model_path", lambda: shipped),
        ):
            try:
                E._launch(1, Path(tempfile.mkdtemp()) / "log")
            except Exception:  # noqa: BLE001
                pass
        self.assertEqual(seen, [str(shipped)])

    def test_a_chat_server_still_wins(self):
        from yvsai import paths
        from yvsai.backend import server

        src = inspect.getsource(E._launch)
        self.assertIn("server.find_binary() or paths.vendor_llama()", src)
        self.assertTrue(callable(paths.vendor_llama))
        self.assertTrue(callable(server.find_binary))

    def test_a_launch_that_raises_is_a_failure_not_a_crash(self):
        def launch(port, logfile):
            raise FileNotFoundError("llama-server")

        emb = E.Embedder(launch=launch, installed=lambda: True)
        self.assertFalse(emb.start())
        self.assertIn("llama-server", emb.reason)
        self.assertEqual(emb.embed(["x"]), [])

    def test_a_dead_process_comes_back_every_time(self):
        clock = [1000.0]
        launch = fake_launch_factory()
        emb = E.Embedder(
            launch=launch, installed=lambda: True, clock=lambda: clock[0]
        )
        self.addCleanup(emb.stop)
        emb.start()
        for n in (2, 3):
            clock[0] += 60.0
            launch.started[-1].terminate()  # killed from outside, say
            vecs = emb.embed(["cached price"])
            self.assertEqual(len(vecs), 1)
            self.assertEqual(len(launch.started), n)
            self.assertIn("restarted", emb.reason)
        self.assertFalse(emb.failed)

    def test_a_crashloop_is_given_up_on(self):
        # Twice dead within seconds of its own start is a server that
        # cannot run and restarting it forever is a spinner over
        # nothing.
        clock = [1000.0]
        launch = fake_launch_factory()
        emb = E.Embedder(
            launch=launch, installed=lambda: True, clock=lambda: clock[0]
        )
        self.addCleanup(emb.stop)
        emb.start()
        clock[0] += 1.0
        launch.started[-1].terminate()
        self.assertEqual(len(emb.embed(["cached price"])), 1)
        clock[0] += 1.0
        launch.started[-1].terminate()
        self.assertEqual(emb.embed(["cached price"]), [])
        self.assertEqual(len(launch.started), 2)
        self.assertTrue(emb.failed)
        self.assertIn("crash", emb.reason)

    def test_one_short_life_is_forgiven_by_a_long_one(self):
        clock = [1000.0]
        launch = fake_launch_factory()
        emb = E.Embedder(
            launch=launch, installed=lambda: True, clock=lambda: clock[0]
        )
        self.addCleanup(emb.stop)
        emb.start()
        clock[0] += 1.0
        launch.started[-1].terminate()
        self.assertEqual(len(emb.embed(["cached price"])), 1)
        clock[0] += 600.0
        launch.started[-1].terminate()
        self.assertEqual(len(emb.embed(["cached price"])), 1)
        clock[0] += 1.0
        launch.started[-1].terminate()
        self.assertEqual(len(emb.embed(["cached price"])), 1)
        self.assertEqual(len(launch.started), 4)
        self.assertFalse(emb.failed)


class LongInputs(unittest.TestCase):
    def test_a_batch_with_one_long_item_still_embeds_the_rest(self):
        """At -c 512 an input over the window fails the WHOLE request: the
        batch is retried item by item, a long item once at half its length, and
        what still fails is None in its slot."""
        launch = fake_launch_factory(max_chars=200)
        emb = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(emb.stop)
        texts = ["cached price", "x" * 300, "y" * 500, "proxy port"]
        vecs = emb.embed_each(texts)
        self.assertEqual(len(vecs), 4)
        self.assertEqual(vecs[0], bag("cached price"))
        self.assertEqual(vecs[1], bag("x"))  # the halved retry, 150 chars
        self.assertIsNone(vecs[2])  # 250 chars halved is still over
        self.assertEqual(vecs[3], bag("proxy port"))
        calls = launch.started[0].server.calls
        # The batch; then t0; t1 and its half; t2 and its half; t3.
        self.assertEqual([len(c) for c in calls], [4, 1, 1, 1, 1, 1, 1])
        self.assertEqual(len(calls[3][0]), 150)
        self.assertEqual(len(calls[5][0]), 250)

    def test_a_long_turn_still_gets_a_query_vector(self):
        """The query went out whole, and at -c 512 a turn past the window
        failed the request: no vector, so no veto and no reorder, on exactly
        the turns with the most words to match."""
        launch = fake_launch_factory(max_chars=1000)
        emb = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(emb.stop)
        long = "cached price calendar " + "zz " * 3000
        vec = emb.query(long)
        self.assertEqual(vec, bag("cached price calendar"))
        calls = launch.started[0].server.calls
        sent = [len(c[0]) for c in calls]
        self.assertLessEqual(sent[0], len(E.QUERY_PREFIX) + E.QUERY_CHARS)
        self.assertLessEqual(sent[-1], 1000)
        self.assertTrue(all(c[0].startswith(E.QUERY_PREFIX) for c in calls))

    def test_a_short_turn_is_sent_whole_and_once(self):
        launch = fake_launch_factory(max_chars=1000)
        emb = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(emb.stop)
        self.assertEqual(emb.query("proxy port"), bag("proxy port"))
        calls = launch.started[0].server.calls
        self.assertEqual(calls, [[E.QUERY_PREFIX + "proxy port"]])

    def test_page_text_leads_with_the_description_and_cuts_the_body(self):
        text = E.page_text("what it is about", "b" * 5000)
        self.assertTrue(text.startswith("what it is about\n"))
        self.assertLessEqual(
            len(text), len("what it is about\n") + E.HEAD_CHARS
        )


class TheConverterReproducesThePin(unittest.TestCase):
    """A pin nobody can reproduce pins nothing; the folder the converter is
    handed is named for the model, whatever temporary place holds it."""

    def converted_dir(self):
        import importlib.util
        from unittest import mock

        path = (
            Path(__file__).resolve().parents[1] / "tools/convert_embedder.py"
        )
        spec = importlib.util.spec_from_file_location("conv", path)
        conv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(conv)
        seen = []
        out = Path(tempfile.mkdtemp(prefix="yvsai-conv-"))
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        llama = out / "llama"
        llama.mkdir()
        (llama / "convert_hf_to_gguf.py").write_text("")

        def run(cmd, env=None):
            seen.append(Path(cmd[2]))
            Path(cmd[cmd.index("--outfile") + 1]).write_bytes(b"gguf")
            return mock.Mock(returncode=0)

        with (
            mock.patch.object(conv, "fetch", lambda rel, into: into / rel),
            mock.patch.object(conv.subprocess, "run", run),
        ):
            self.assertEqual(
                conv.main(["--llama", str(llama), "--out", str(out)]), 0
            )
        return seen[0]

    def test_the_folder_the_converter_reads_is_named_for_the_model(self):
        a, b = self.converted_dir(), self.converted_dir()
        self.assertEqual(a.name, "mdbr-leaf-ir")
        self.assertEqual(a.name, b.name)

    def test_the_source_is_a_commit_not_a_branch(self):
        import re as _re

        src = (
            Path(__file__).resolve().parents[1] / "tools/convert_embedder.py"
        ).read_text()
        rev = _re.search(r'^REVISION = "([^"]+)"', src, _re.M).group(1)
        self.assertRegex(rev, r"^[0-9a-f]{40}$")


class TheModelFile(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-embhome-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self._old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = str(self.home)
        self.addCleanup(self._restore)

    def _restore(self):
        os.environ["YVSAI_HOME"] = self._old or ""
        if not self._old:
            os.environ.pop("YVSAI_HOME", None)

    def test_the_pin_is_a_sha256(self):
        self.assertRegex(E.MODEL_SHA, r"^[0-9a-f]{64}$")

    def test_it_is_fetched_from_the_public_npm_package(self):
        self.assertTrue(
            E.MODEL_URL.startswith("https://registry.npmjs.org/yvsagent/-/")
        )
        self.assertTrue(E.MODEL_URL.endswith("-linux-x64.tgz"))
        self.assertEqual(
            E.MODEL_MEMBER, f"package/vendor/models/{E.MODEL_FILE}"
        )

    def _pinned(self, blob: bytes) -> None:
        import hashlib

        old = E.MODEL_SHA
        E.MODEL_SHA = hashlib.sha256(blob).hexdigest()
        self.addCleanup(setattr, E, "MODEL_SHA", old)

    def test_wrong_bytes_install_nothing(self):
        from yvsai.backend.server import InstallError

        with self.assertRaises(InstallError):
            E.install_embedder(
                fetch=lambda url, on_hop: tarball({E.MODEL_MEMBER: b"nope"})
            )
        self.assertFalse(E.installed())

    def test_the_model_is_taken_out_of_the_package(self):
        blob = b"GGUF-shaped bytes"
        self._pinned(blob)
        pkg = tarball({"package/README.md": b"hi", E.MODEL_MEMBER: blob})
        got = E.install_embedder(fetch=lambda url, on_hop: pkg)
        self.assertEqual(got, E.model_path())
        self.assertTrue(E.installed())
        self.assertEqual(got.read_bytes(), blob)

    def test_a_package_without_the_model_installs_nothing(self):
        from yvsai.backend.server import InstallError

        pkg = tarball({"package/README.md": b"hi"})
        with self.assertRaises(InstallError) as e:
            E.install_embedder(fetch=lambda url, on_hop: pkg)
        self.assertIn("is not in", str(e.exception))
        self.assertFalse(E.installed())

    def test_a_link_in_the_models_place_installs_nothing(self):
        from yvsai.backend.server import InstallError

        pkg = tarball({E.MODEL_MEMBER: "/etc/passwd"}, link=True)
        with self.assertRaises(InstallError):
            E.install_embedder(fetch=lambda url, on_hop: pkg)
        self.assertFalse(E.installed())

    def test_what_is_not_a_package_installs_nothing(self):
        from yvsai.backend.server import InstallError

        with self.assertRaises(InstallError) as e:
            E.install_embedder(fetch=lambda url, on_hop: b"GGUF raw bytes")
        self.assertIn("not a package", str(e.exception))
        self.assertFalse(E.installed())


class TheSetting(unittest.TestCase):
    def test_embeddings_is_a_bool_on_by_default_and_never_on_the_wire(self):
        from yvsai.core.params import ALL

        p = ALL["embeddings"]
        self.assertIs(p.type, bool)
        self.assertTrue(p.default)
        self.assertTrue(p.json_key.startswith("_"))
        self.assertIn("install", p.help.lower())


def tarball(members: dict, link: bool = False) -> bytes:
    """A gzipped tar of `members` (name -> bytes), as npm serves a package;
    `link` makes each member a symlink to its value instead."""
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            if link:
                info.type = tarfile.SYMTYPE
                info.linkname = data
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


if __name__ == "__main__":
    unittest.main()

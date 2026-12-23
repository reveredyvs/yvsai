"""The CUDA check looks beside the binary that will actually run."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend import server as srv  # noqa: E402


class _Override(unittest.TestCase):
    def setUp(self):
        had = os.environ.get("YVSAI_LLAMA_SERVER")
        if had is None:
            self.addCleanup(os.environ.pop, "YVSAI_LLAMA_SERVER", None)
        else:
            self.addCleanup(os.environ.__setitem__, "YVSAI_LLAMA_SERVER", had)

    def fake_build(self, with_cuda: bool) -> Path:
        d = Path(tempfile.mkdtemp(prefix="yvsai-build-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        exe = d / "llama-server"
        exe.write_text("#!/bin/sh\n")
        if with_cuda:
            (d / "libggml-cuda.so").write_bytes(b"\x7fELF")
        os.environ["YVSAI_LLAMA_SERVER"] = str(exe)
        return d


class TheCheckFollowsTheBinary(_Override):
    def test_no_binary_at_all_is_said_so(self):
        os.environ["YVSAI_LLAMA_SERVER"] = ""
        ok, why = srv.cuda_ok()
        self.assertTrue(ok)
        self.assertIn("no local server", why)

    def test_a_build_without_the_backend_is_cpu_only(self):
        self.fake_build(with_cuda=False)
        ok, why = srv.cuda_ok()
        self.assertTrue(ok)
        self.assertIn("CPU only", why)

    def test_the_library_checked_is_the_one_beside_the_found_binary(self):
        d = self.fake_build(with_cuda=True)
        seen: list[list[str]] = []

        def fake_run(argv, **kw):
            seen.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        self.addCleanup(setattr, subprocess, "run", subprocess.run)
        subprocess.run = fake_run
        ok, _why = srv.cuda_ok()
        self.assertTrue(ok)
        self.assertEqual(seen[0][:2], ["ldd", str(d / "libggml-cuda.so")])


class NoPathNamesOneMachine(_Override):
    def test_no_path_in_the_module_names_one_machine(self):
        import inspect

        text = inspect.getsource(srv)
        self.assertNotIn(".unsloth", text)
        self.assertNotIn("unsloth_studio", text)

    def test_the_ld_path_comes_from_the_environment(self):
        os.environ["YVSAI_LLAMA_LD_PATH"] = "/opt/cuda13/lib"
        self.addCleanup(os.environ.pop, "YVSAI_LLAMA_LD_PATH", None)
        env = srv.build_env()
        self.assertTrue(env["LD_LIBRARY_PATH"].startswith("/opt/cuda13/lib"))

    def test_without_it_the_environment_is_left_alone(self):
        os.environ.pop("YVSAI_LLAMA_LD_PATH", None)
        had = os.environ.pop("LD_LIBRARY_PATH", None)
        if had is not None:
            self.addCleanup(os.environ.__setitem__, "LD_LIBRARY_PATH", had)
        self.assertNotIn("LD_LIBRARY_PATH", srv.build_env())


if __name__ == "__main__":
    unittest.main()

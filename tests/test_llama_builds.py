"""The best llama.cpp build for the machine, and proof that it runs."""

from __future__ import annotations

import hashlib
import io
import shutil
import stat
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from yvsai import paths
from yvsai.backend import builds as B
from yvsai.backend import server as srv


def gpu(name="NVIDIA GeForce GTX 1070", driver="595.84", cc="7.5", mib=4096):
    return B.Gpu(name=name, driver=driver, cc=cc, vram_mib=mib)


def hw(system="linux", arch="x86_64", nvidia=(), rocm=False, vulkan=True):
    return B.Hardware(
        system=system,
        arch=arch,
        nvidia=list(nvidia),
        rocm=rocm,
        vulkan=vulkan,
    )


def flavours(h):
    return [f for f, _ in B.choose(h)]


class TheTable(unittest.TestCase):
    def test_every_build_is_pinned_with_its_size(self):
        for f, (name, sha) in srv.LLAMA_ASSETS.items():
            self.assertTrue(name.startswith(f"llama-{srv.LLAMA_BUILD}-bin-"))
            self.assertEqual(len(sha), 64)
            self.assertGreater(srv.LLAMA_SIZES[f], 1_000_000)
        for f, (name, sha, size) in srv.LLAMA_RUNTIMES.items():
            self.assertIn(f, srv.LLAMA_ASSETS)
            self.assertTrue(name.startswith(f"cudart-llama-{srv.LLAMA_BUILD}"))
            self.assertEqual(len(sha), 64)
            self.assertGreater(size, 100_000_000)

    def test_the_cuda_builds_carry_their_runtime(self):
        self.assertEqual(
            set(srv.LLAMA_RUNTIMES), {"cuda-13", "cuda-13-arm64", "cuda-12"}
        )

    def test_the_two_flavours_that_were_pinned_are_unchanged(self):
        self.assertEqual(
            srv.LLAMA_ASSETS["vulkan"][1],
            "ddaa5ca038cafffd4a858488a2ca6e2b703077e4cfa55b4d3f96f8a5590afa51",
        )
        self.assertEqual(
            srv.LLAMA_ASSETS["cpu"][1],
            "26fbc713d49bea58c826160f3ce0e75bff1d8df8df544823fd40ff329db6155e",
        )


class Choosing(unittest.TestCase):
    def test_turing_on_an_r580_driver_takes_cuda_13(self):
        got = B.choose(hw(nvidia=[gpu()]))
        self.assertEqual([f for f, _ in got], ["cuda-13", "vulkan", "cpu"])
        why = got[0][1]
        self.assertIn("GTX 1070", why)
        self.assertIn("595.84", why)

    def test_pascal_takes_cuda_12_on_any_new_driver(self):
        """CUDA 13 dropped Maxwell, Pascal and Volta."""
        h = hw(nvidia=[gpu("NVIDIA GeForce GTX 1080", "590.10", "6.1")])
        self.assertEqual(flavours(h)[0], "cuda-12")

    def test_a_driver_older_than_r580_takes_cuda_12(self):
        h = hw(nvidia=[gpu(driver="575.57.08", cc="8.6")])
        self.assertEqual(flavours(h)[0], "cuda-12")

    def test_a_driver_older_than_570_26_takes_neither(self):
        h = hw(nvidia=[gpu(driver="560.35.03", cc="8.6")])
        self.assertEqual(flavours(h), ["vulkan", "cpu"])

    def test_an_unknown_compute_capability_is_not_taken_for_turing(self):
        h = hw(nvidia=[gpu(cc="")])
        self.assertEqual(flavours(h)[0], "cuda-12")

    def test_arm64_has_cuda_13_and_no_cuda_12(self):
        h = hw(arch="aarch64", nvidia=[gpu(cc="8.7", driver="580.65.06")])
        self.assertEqual(
            flavours(h), ["cuda-13-arm64", "vulkan-arm64", "cpu-arm64"]
        )
        h = hw(arch="aarch64", nvidia=[gpu(cc="6.1", driver="590.1")])
        self.assertEqual(flavours(h), ["vulkan-arm64", "cpu-arm64"])

    def test_rocm_where_it_is_installed(self):
        self.assertEqual(flavours(hw(rocm=True)), ["rocm", "vulkan", "cpu"])

    def test_no_gpu_is_cpu(self):
        self.assertEqual(flavours(hw(vulkan=False)), ["cpu"])

    def test_a_mac_has_no_pinned_build(self):
        self.assertEqual(flavours(hw(system="darwin", arch="arm64")), [])


class ReadingTheMachine(unittest.TestCase):
    def test_nvidia_smi_lines(self):
        got = B.parse_nvidia(
            "NVIDIA GeForce GTX 1070 with Max-Q Design, 595.84, 7.5, 4096\n"
            "NVIDIA RTX 4090, 595.84, [N/A], 24564\n"
        )
        self.assertEqual(
            got[0].name, "NVIDIA GeForce GTX 1070 with Max-Q Design"
        )
        self.assertEqual(
            (got[0].driver, got[0].cc, got[0].vram_mib),
            ("595.84", "7.5", 4096),
        )
        self.assertEqual(got[1].cc, "")

    def test_nothing_from_nvidia_smi_is_no_nvidia(self):
        self.assertEqual(B.parse_nvidia(""), [])
        self.assertEqual(B.parse_nvidia("NVIDIA-SMI has failed\n"), [])


def _script(tmp: Path, body: str) -> Path:
    exe = tmp / "llama-server"
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


class ABuildIsProvedByRunningIt(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="yvsai-runs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_gpu_build_that_names_a_device_works(self):
        exe = _script(
            self.tmp,
            'echo "Available devices:"\n'
            'echo "  CUDA0: NVIDIA GeForce GTX 1070 (4096 MiB, 3500 MiB free)"\n',
        )
        ok, devices = B.works(exe, "cuda-13")
        self.assertTrue(ok)
        self.assertEqual(
            devices,
            ["CUDA0: NVIDIA GeForce GTX 1070 (4096 MiB, 3500 MiB free)"],
        )

    def test_a_gpu_build_that_sees_no_device_does_not(self):
        exe = _script(self.tmp, 'echo "Available devices:"\necho "  (none)"\n')
        self.assertFalse(B.works(exe, "vulkan")[0])
        self.assertTrue(B.works(exe, "cpu")[0])

    def test_one_that_will_not_start_does_not(self):
        exe = _script(
            self.tmp, 'echo "libcudart.so.13: cannot open" >&2\nexit 127\n'
        )
        ok, devices = B.works(exe, "cpu")
        self.assertFalse(ok)
        self.assertEqual(devices, [])


def _tar(top: str, files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(top)
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        tf.addfile(info)
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class InstallingTheCudaPair(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-cuda-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.server = _tar(
            "llama-test-cuda",
            {"llama-server": b"#!/bin/sh\n", "libggml-cuda.so": b"\x7fELF"},
        )
        self.runtime = _tar(
            "cudart-llama-test", {"libcudart.so.13": b"\x7fELF-rt"}
        )
        for table, key, value in (
            (
                srv.LLAMA_ASSETS,
                "cuda-13",
                ("server.tar.gz", hashlib.sha256(self.server).hexdigest()),
            ),
            (srv.LLAMA_SIZES, "cuda-13", len(self.server)),
            (
                srv.LLAMA_RUNTIMES,
                "cuda-13",
                (
                    "cudart.tar.gz",
                    hashlib.sha256(self.runtime).hexdigest(),
                    len(self.runtime),
                ),
            ),
        ):
            p = mock.patch.dict(table, {key: value})
            p.start()
            self.addCleanup(p.stop)
        self.calls = []

    def to_file(
        self,
        url,
        dest,
        *,
        sha256,
        max_bytes,
        on_hop=None,
        on_progress=None,
        **kw,
    ):
        blob = self.runtime if url.endswith("cudart.tar.gz") else self.server
        self.calls.append((url.rsplit("/", 1)[1], max_bytes))
        if on_progress is not None:
            on_progress(len(blob))
        if hashlib.sha256(blob).hexdigest() != sha256:
            raise OSError("sha256 mismatch")
        Path(dest).write_bytes(blob)
        return len(blob)

    def test_the_runtime_lands_beside_the_server(self):
        from yvsai.core import fetching

        with mock.patch.object(fetching, "download_to_file", self.to_file):
            exe = srv.install_llama("cuda-13")
        self.assertEqual(exe, paths.llama_dir() / "bin" / "llama-server")
        self.assertTrue((exe.parent / "libcudart.so.13").exists())
        self.assertTrue((exe.parent / "libggml-cuda.so").exists())
        self.assertEqual(
            (paths.llama_dir() / "BUILD").read_text().split(),
            [srv.LLAMA_BUILD, "cuda-13"],
        )

    def test_progress_counts_both_archives_against_the_whole_build(self):
        from yvsai.core import fetching

        told = []
        with mock.patch.object(fetching, "download_to_file", self.to_file):
            srv.install_llama(
                "cuda-13", on_progress=lambda d, t: told.append((d, t))
            )
        whole = len(self.server) + len(self.runtime)
        self.assertEqual(told, [(len(self.server), whole), (whole, whole)])

    def test_each_archive_is_streamed_to_disk_capped_at_its_pinned_size(self):
        from yvsai.core import fetching

        with mock.patch.object(fetching, "download_to_file", self.to_file):
            srv.install_llama("cuda-13")
        self.assertEqual(
            self.calls,
            [
                ("server.tar.gz", len(self.server)),
                ("cudart.tar.gz", len(self.runtime)),
            ],
        )
        left = [p.name for p in paths.llama_dir().parent.iterdir()]
        self.assertNotIn("llama.download", left)

    def test_too_little_disk_installs_nothing_and_says_how_much(self):
        from yvsai.core import fetching

        small = mock.Mock(free=10)
        with (
            mock.patch.object(fetching, "download_to_file", self.to_file),
            mock.patch.object(srv.shutil, "disk_usage", lambda p: small),
        ):
            with self.assertRaises(srv.InstallError) as e:
                srv.install_llama("cuda-13")
        self.assertIn("disk", str(e.exception))
        self.assertEqual(self.calls, [])


class InstallingTheBestThatRuns(unittest.TestCase):
    @staticmethod
    def install_honouring_proof(tried):
        def install(flavour, prove=None, **kw):
            tried.append(flavour)
            exe = Path(f"/fake/{flavour}/llama-server")
            if prove is not None and not prove(exe)[0]:
                raise srv.InstallError(f"{flavour} did not run here")
            return exe

        return install

    def test_a_build_that_does_not_run_steps_down(self):
        tried = []

        def works(exe, flavour):
            return (
                flavour == "vulkan",
                ["Vulkan0: x"] if flavour == "vulkan" else [],
            )

        got = B.install_best(
            hw(nvidia=[gpu()]),
            install=self.install_honouring_proof(tried),
            works=works,
        )
        self.assertEqual(tried, ["cuda-13", "vulkan"])
        self.assertEqual(got.flavour, "vulkan")
        self.assertEqual(got.devices, ["Vulkan0: x"])
        self.assertIn("cuda-13", got.skipped[0])

    def test_a_download_that_fails_steps_down_and_a_stop_does_not(self):
        from yvsai.core import fetching

        tried = []

        def install(flavour, prove=None, **kw):
            tried.append(flavour)
            raise OSError("connection reset")

        with self.assertRaises(srv.InstallError) as e:
            B.install_best(hw(), install=install, works=lambda x, f: (1, []))
        self.assertEqual(tried, ["vulkan", "cpu"])
        self.assertIn("connection reset", str(e.exception))

        def stopped(flavour, prove=None, **kw):
            raise fetching.Stopped("stopped")

        with self.assertRaises(fetching.Stopped):
            B.install_best(hw(), install=stopped, works=lambda x, f: (1, []))

    def test_none_that_runs_is_an_error(self):
        with self.assertRaises(srv.InstallError):
            B.install_best(
                hw(vulkan=False),
                install=self.install_honouring_proof([]),
                works=lambda exe, f: (False, []),
            )


class TheProofRunsBeforeTheSwap(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-proof-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        d = paths.llama_dir() / "bin"
        d.mkdir(parents=True)
        (d / "llama-server").write_text("#!/bin/sh\necho old\n")
        (paths.llama_dir() / "BUILD").write_text(f"{srv.LLAMA_BUILD} vulkan\n")
        self.blob = _tar(
            "llama-new", {"llama-server": b"#!/bin/sh\necho new\n"}
        )
        for table, value in (
            (
                srv.LLAMA_ASSETS,
                ("n.tar.gz", hashlib.sha256(self.blob).hexdigest()),
            ),
            (srv.LLAMA_SIZES, len(self.blob)),
        ):
            p = mock.patch.dict(table, {"cpu": value})
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, url, on_hop=None):
        return self.blob

    def test_a_build_that_does_not_run_leaves_the_old_one_in_place(self):
        seen = []

        def prove(exe):
            seen.append(exe.read_text())
            return False, []

        with self.assertRaises(srv.InstallError):
            srv.install_llama("cpu", fetch=self.fetch, prove=prove)
        self.assertIn("echo new", seen[0])
        self.assertIn(
            "echo old",
            (paths.llama_dir() / "bin" / "llama-server").read_text(),
        )
        self.assertEqual(
            (paths.llama_dir() / "BUILD").read_text().split()[1], "vulkan"
        )
        left = sorted(p.name for p in paths.llama_dir().parent.iterdir())
        self.assertEqual(left, ["llama"])

    def test_one_that_runs_is_swapped_in(self):
        srv.install_llama("cpu", fetch=self.fetch, prove=lambda e: (True, []))
        self.assertIn(
            "echo new",
            (paths.llama_dir() / "bin" / "llama-server").read_text(),
        )

    def test_start_asks_for_the_binary_at_each_start(self):
        """An install is used by the next `/model N` in the same session:
        `start()` resolves the server where it runs, never at boot."""
        import inspect

        src = inspect.getsource(srv.ServerManager.start)
        self.assertIn("binary = find_binary()", src)


class TheCommand(unittest.TestCase):
    """`/server install` with no flavour installs the best build that runs
    here, a rail row for each try and one for what it ended on."""

    def setUp(self):
        from yvsai.commands import load
        from yvsai.ui import render

        load()
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)

    def run_cmd(self, arg):
        import re

        from yvsai.commands import model
        from yvsai.ui import theme

        app = mock.Mock(t=theme.get(theme.DEFAULT))
        model.cmd_server(app, arg)
        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def test_bare_installs_the_best_that_runs_and_says_what_it_ran_on(self):
        def best(hw, install=None, works=None, on_hop=None, on_try=None, **kw):
            on_try("cuda-13", "CUDA 13.5 for GTX 1070, driver 595.84")
            return B.Installed(
                "cuda-13",
                Path("/h/llama-server"),
                ["CUDA0: NVIDIA GeForce GTX 1070 (4096 MiB, 3500 MiB free)"],
                "CUDA 13.5 for GTX 1070, driver 595.84",
            )

        with (
            mock.patch.object(B, "probe", lambda: hw()),
            mock.patch.object(B, "install_best", best),
            mock.patch.object(
                srv, "find_binary", lambda: Path("/h/llama-server")
            ),
        ):
            out = self.run_cmd("install")
        self.assertIn("CUDA 13.5 for GTX 1070", out)
        self.assertIn("MB", out)
        self.assertIn("CUDA0: NVIDIA GeForce GTX 1070", out)

    def test_a_found_server_that_wins_is_named(self):
        """find_binary() takes the installed build last, so an install is not
        what runs while another llama-server is found first."""

        def best(hw, install=None, works=None, on_hop=None, on_try=None, **kw):
            return B.Installed("vulkan", Path("/h/llama-server"), ["V0"], "w")

        with (
            mock.patch.object(B, "probe", lambda: hw()),
            mock.patch.object(B, "install_best", best),
            mock.patch.object(
                srv, "find_binary", lambda: Path("/usr/local/bin/llama-server")
            ),
        ):
            out = self.run_cmd("install")
        self.assertIn("/usr/local/bin/llama-server", out)
        self.assertIn("YVSAI_LLAMA_SERVER", out)

    def test_a_named_flavour_is_any_pinned_one(self):
        def install(flavour, prove=None, **kw):
            exe = Path("/h/llama-server")
            prove(exe)
            return exe

        with (
            mock.patch.object(srv, "install_llama", install),
            mock.patch.object(B, "works", lambda exe, f: (True, ["CUDA0: x"])),
            mock.patch.object(
                srv, "find_binary", lambda: Path("/h/llama-server")
            ),
        ):
            out = self.run_cmd("install cuda-12")
        self.assertIn("CUDA0: x", out)

    def test_esc_says_stopped_not_failed(self):
        from yvsai.core import fetching

        def best(hw, **kw):
            raise fetching.Stopped("https://x: stopped")

        with (
            mock.patch.object(B, "probe", lambda: hw()),
            mock.patch.object(B, "install_best", best),
        ):
            out = self.run_cmd("install")
        self.assertIn("stopped", out)
        self.assertNotIn("failed", out)

    def test_an_unknown_flavour_lists_the_pinned_ones(self):
        out = self.run_cmd("install cuda-99")
        self.assertIn("cuda-13", out)
        self.assertIn("vulkan", out)


class AStaleBuildKeepsItsFlavour(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-stale-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        d = paths.llama_dir() / "bin"
        d.mkdir(parents=True)
        (d / "llama-server").write_text("#!/bin/sh\n")
        (paths.llama_dir() / "BUILD").write_text("b10809 cuda-13\n")

    def test_the_runtime_update_reinstalls_the_flavour_it_had(self):
        got = []
        with mock.patch.object(
            srv, "install_llama", lambda f, **k: got.append(f) or Path("/x")
        ):
            srv.ensure_current_runtime()
        self.assertEqual(got, ["cuda-13"])

    def test_a_build_from_before_the_flavour_was_written_reads_none(self):
        (paths.llama_dir() / "BUILD").write_text("b10809\n")
        self.assertEqual(srv.installed_flavour(), "")


if __name__ == "__main__":
    unittest.main()

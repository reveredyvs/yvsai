"""`/server install`: a llama.cpp build on demand, for a machine that has none."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths
from yvsai.backend import server as srv


def _tarball(binary_name: str = "llama-server") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in (
            (f"llama-test/{binary_name}", b"#!/bin/sh\necho llama\n"),
            ("llama-test/libllama-server-impl.so", b"\x7fELF"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-llama-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        had = os.environ.pop("YVSAI_LLAMA_SERVER", None)
        if had is not None:
            self.addCleanup(os.environ.__setitem__, "YVSAI_LLAMA_SERVER", had)
        self.blob = _tarball()
        self.sha = hashlib.sha256(self.blob).hexdigest()
        saved = dict(srv.LLAMA_ASSETS)
        self.addCleanup(
            lambda: (srv.LLAMA_ASSETS.clear(), srv.LLAMA_ASSETS.update(saved))
        )
        srv.LLAMA_ASSETS["cpu"] = (
            "llama-test-bin-ubuntu-x64.tar.gz",
            self.sha,
        )
        srv.LLAMA_ASSETS["vulkan"] = (
            "llama-test-bin-ubuntu-vulkan-x64.tar.gz",
            self.sha,
        )
        self.urls: list[str] = []

    def fetch(self, url, on_hop=None):
        self.urls.append(url)
        return self.blob


class TheTable(unittest.TestCase):
    def test_the_pin_is_one_build_and_every_linux_flavour(self):
        self.assertEqual(srv.LLAMA_BUILD, "b12631")
        self.assertEqual(
            set(srv.LLAMA_ASSETS),
            {
                "cuda-13",
                "cuda-13-arm64",
                "cuda-12",
                "rocm",
                "vulkan",
                "vulkan-arm64",
                "cpu",
                "cpu-arm64",
            },
        )
        for name, sha in srv.LLAMA_ASSETS.values():
            self.assertTrue(
                name.startswith(f"llama-{srv.LLAMA_BUILD}-bin-ubuntu")
            )
            self.assertEqual(len(sha), 64)

    def test_the_url_is_the_github_release_asset(self):
        name, _ = srv.LLAMA_ASSETS["cpu"]
        self.assertEqual(
            srv.llama_url("cpu"),
            "https://github.com/ggml-org/llama.cpp/releases/download/"
            f"{srv.LLAMA_BUILD}/{name}",
        )


class Installing(_Base):
    def test_it_lands_under_the_home_and_is_found_last(self):
        self.assertIsNone(srv.installed_binary())
        exe = srv.install_llama("cpu", fetch=self.fetch)
        self.assertEqual(exe, paths.llama_dir() / "bin" / "llama-server")
        self.assertTrue(os.access(exe, os.X_OK))
        self.assertEqual(srv.installed_binary(), exe)
        # Last: an explicit override still wins over the installed
        # copy.
        os.environ["YVSAI_LLAMA_SERVER"] = ""
        self.assertIsNone(srv.find_binary())
        del os.environ["YVSAI_LLAMA_SERVER"]
        if shutil.which("llama-server") is None and not any(
            p.exists() for p in srv._FALLBACK_BINS
        ):
            self.assertEqual(srv.find_binary(), exe)

    def test_a_reinstall_keeps_the_models_beside_the_build(self):
        """`models/` under the llama folder is where `/server install embedder`
        puts the embedding model and where a chat GGUF can be found, and the
        install swapped the whole folder for the new build."""
        old = srv.install_llama("cpu", fetch=self.fetch)
        stale = old.parent / "libold-only.so"
        stale.write_bytes(b"old build")
        models = paths.llama_dir() / "models"
        models.mkdir()
        (models / "mdbr-leaf-ir-q8_0.gguf").write_bytes(b"embedder")
        (models / "chat.gguf").write_bytes(b"chat")
        exe = srv.install_llama("vulkan", fetch=self.fetch)
        self.assertEqual(
            (models / "mdbr-leaf-ir-q8_0.gguf").read_bytes(), b"embedder"
        )
        self.assertEqual((models / "chat.gguf").read_bytes(), b"chat")
        self.assertFalse(stale.exists())
        self.assertTrue(os.access(exe, os.X_OK))
        self.assertIn("vulkan", (paths.llama_dir() / "BUILD").read_text())
        self.assertFalse(paths.llama_dir().with_name("llama.tmp").exists())

    def test_a_wrong_hash_installs_nothing(self):
        srv.LLAMA_ASSETS["cpu"] = (
            "llama-test-bin-ubuntu-x64.tar.gz",
            "0" * 64,
        )
        with self.assertRaises(srv.InstallError):
            srv.install_llama("cpu", fetch=self.fetch)
        self.assertIsNone(srv.installed_binary())

    def test_a_tarball_without_the_server_installs_nothing(self):
        self.blob = _tarball("not-llama")
        self.sha = hashlib.sha256(self.blob).hexdigest()
        srv.LLAMA_ASSETS["cpu"] = ("x.tar.gz", self.sha)
        with self.assertRaises(srv.InstallError):
            srv.install_llama("cpu", fetch=self.fetch)
        self.assertIsNone(srv.installed_binary())

    def test_a_path_that_escapes_the_directory_is_refused(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("../../evil")
            info.size = 1
            tf.addfile(info, io.BytesIO(b"x"))
        self.blob = buf.getvalue()
        srv.LLAMA_ASSETS["cpu"] = (
            "x.tar.gz",
            hashlib.sha256(self.blob).hexdigest(),
        )
        with self.assertRaises(srv.InstallError):
            srv.install_llama("cpu", fetch=self.fetch)
        self.assertFalse((self.home.parent / "evil").exists())
        self.assertFalse((self.home / "bin" / "evil").exists())

    def test_symlinks_inside_the_tree_survive(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, data in (
                ("llama-test/llama-server", b"#!/bin/sh\n"),
                ("llama-test/libx.so.0.4.0", b"\x7fELF"),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(data))
            link = tarfile.TarInfo("llama-test/libx.so.0")
            link.type = tarfile.SYMTYPE
            link.linkname = "libx.so.0.4.0"
            tf.addfile(link)
        self.blob = buf.getvalue()
        srv.LLAMA_ASSETS["cpu"] = (
            "x.tar.gz",
            hashlib.sha256(self.blob).hexdigest(),
        )
        exe = srv.install_llama("cpu", fetch=self.fetch)
        so = exe.parent / "libx.so.0"
        self.assertTrue(so.is_symlink())
        self.assertEqual(
            so.resolve(), (exe.parent / "libx.so.0.4.0").resolve()
        )

    def test_a_symlink_that_points_out_is_refused(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("llama-test/llama-server")
            info.size = 0
            tf.addfile(info, io.BytesIO(b""))
            link = tarfile.TarInfo("llama-test/passwd")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../../../etc/passwd"
            tf.addfile(link)
        self.blob = buf.getvalue()
        srv.LLAMA_ASSETS["cpu"] = (
            "x.tar.gz",
            hashlib.sha256(self.blob).hexdigest(),
        )
        with self.assertRaises(srv.InstallError):
            srv.install_llama("cpu", fetch=self.fetch)
        self.assertIsNone(srv.installed_binary())

    def test_the_hop_gate_is_asked(self):
        asked: list[str] = []

        def on_hop(url):
            asked.append(url)
            return True

        srv.install_llama("cpu", fetch=self.fetch, on_hop=on_hop)
        self.assertEqual(self.urls, [srv.llama_url("cpu")])


class PickingAFlavour(unittest.TestCase):
    def test_vulkan_when_an_icd_is_visible(self):
        self.assertEqual(
            srv.pick_flavour(
                icd_dirs=[Path("/nonexistent")], which=lambda n: None
            ),
            "cpu",
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "nvidia_icd.json").write_text("{}")
        self.assertEqual(
            srv.pick_flavour(icd_dirs=[Path(tmp.name)], which=lambda n: None),
            "vulkan",
        )

    def test_or_when_vulkaninfo_is_on_path(self):
        self.assertEqual(
            srv.pick_flavour(
                icd_dirs=[Path("/nonexistent")],
                which=lambda n: "/usr/bin/vulkaninfo",
            ),
            "vulkan",
        )


class RuntimeUpdateTrigger(unittest.TestCase):
    def test_adaptive_is_the_default_offload_strategy(self):
        from yvsai.core.params import defaults

        self.assertEqual(defaults()["offload_strategy"], "adaptive")

    def test_ctxw_is_an_optional_context_override(self):
        from yvsai.core.params import ALL, defaults

        self.assertEqual(defaults()["ctxw"], 0)
        self.assertEqual(ALL["ctxw"].coerce("16384"), 16384)

    def test_ctxw_overrides_ctx_in_the_server_command(self):
        from yvsai.backend.models import Model

        argv = srv.build_argv(
            Model(path=Path("/tmp/x.gguf"), name="x", size_bytes=1),
            {"ctx": 8192, "ctxw": 16384},
        )
        self.assertEqual(argv[argv.index("-c") + 1], "16384")

    def test_only_an_unknown_architecture_error_triggers_update(self):
        self.assertTrue(
            srv.needs_runtime_update(
                "E llama_model_load: error loading model: "
                "unknown model architecture: 'inkling2'"
            )
        )
        self.assertFalse(
            srv.needs_runtime_update(
                "E llama_model_load: error loading model: "
                "failed to load tensor 'blk.0.attn_norm.weight'"
            )
        )

    def test_the_old_inkling_layout_triggers_a_model_update(self):
        self.assertTrue(
            srv.needs_model_update(
                "E llama_model_load: check_tensor_dims: "
                "tensor 'blk.24.attn_q.weight' not found"
            )
        )
        self.assertFalse(srv.needs_model_update("out of memory"))

    def test_device_memory_failure_triggers_cpu_retry(self):
        self.assertTrue(
            srv.needs_cpu_retry(
                "ggml_vulkan: vk::Device::allocateMemory: "
                "ErrorOutOfDeviceMemory"
            )
        )
        self.assertFalse(srv.needs_cpu_retry("failed to load model"))

    def test_adaptive_offload_leaves_placement_to_llama_fit(self):
        from yvsai.backend.models import Model

        model = Model(
            path=Path("/tmp/inkling.gguf"),
            name="inkling",
            size_bytes=1,
        )
        argv = srv.build_argv(
            model,
            {
                "offload_strategy": "adaptive",
                "n_gpu_layers": 99,
                "n_cpu_moe": 20,
            },
        )
        self.assertNotIn("-ngl", argv)
        self.assertNotIn("-ncmoe", argv)
        self.assertIn("--fit", argv)

    def test_manual_offload_keeps_explicit_placement(self):
        from yvsai.backend.models import Model

        argv = srv.build_argv(
            Model(
                path=Path("/tmp/inkling.gguf"),
                name="inkling",
                size_bytes=1,
            ),
            {
                "offload_strategy": "manual",
                "n_gpu_layers": 99,
                "n_cpu_moe": 20,
            },
        )
        self.assertIn("-ngl", argv)
        self.assertIn("-ncmoe", argv)

    def test_cpu_retry_disables_vulkan_devices_explicitly(self):
        from yvsai.backend.models import Model

        argv = srv.build_argv(
            Model(
                path=Path("/tmp/inkling.gguf"),
                name="inkling",
                size_bytes=1,
            ),
            {},
            force_cpu=True,
        )
        self.assertEqual(argv[-2:], ["--device", "none"])

    def test_existing_mainline_file_is_rehashed_before_reuse(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-inkling-cache-"))
        self.addCleanup(shutil.rmtree, home, True)
        sandbox_home(self, home)
        blob = b"mainline"
        saved = (
            srv.INKLING_MAINLINE_SIZE,
            srv.INKLING_MAINLINE_SHA256,
        )
        self.addCleanup(setattr, srv, "INKLING_MAINLINE_SIZE", saved[0])
        self.addCleanup(setattr, srv, "INKLING_MAINLINE_SHA256", saved[1])
        srv.INKLING_MAINLINE_SIZE = len(blob)
        srv.INKLING_MAINLINE_SHA256 = hashlib.sha256(blob).hexdigest()
        dest = srv.inkling_mainline_path()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"corrupt!")
        dest.with_name(dest.name + ".sha256").write_text(
            srv.INKLING_MAINLINE_SHA256 + "\n"
        )
        calls = []

        def fetch(url, target, **kwargs):
            calls.append(url)
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            Path(target).write_bytes(blob)
            return len(blob)

        got = srv.install_inkling_mainline(fetch_to_file=fetch)
        self.assertEqual(got.read_bytes(), blob)
        self.assertEqual(len(calls), 1)

    def test_mainline_install_uses_a_separate_verified_path(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-inkling-"))
        self.addCleanup(shutil.rmtree, home, True)
        sandbox_home(self, home)
        saved = (
            srv.INKLING_MAINLINE_SIZE,
            srv.INKLING_MAINLINE_SHA256,
        )
        self.addCleanup(setattr, srv, "INKLING_MAINLINE_SIZE", saved[0])
        self.addCleanup(setattr, srv, "INKLING_MAINLINE_SHA256", saved[1])
        blob = b"mainline"
        srv.INKLING_MAINLINE_SIZE = len(blob)
        srv.INKLING_MAINLINE_SHA256 = hashlib.sha256(blob).hexdigest()

        def fetch(url, dest, **kwargs):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(blob)
            return len(blob)

        got = srv.install_inkling_mainline(fetch_to_file=fetch)
        self.assertEqual(got.name, "Inkling-2-Mini-UD-IQ1_M.gguf")
        self.assertTrue(got.exists())
        self.assertTrue(got.is_relative_to(home))

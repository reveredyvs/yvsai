"""Installing speech recognition: one line that does whatever is missing."""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

from yvsai import paths
from yvsai.core import fetching
from yvsai.core.voice import engines
from yvsai.core.voice import install as I


def _fresh_home(test):
    old = os.environ.get("YVSAI_HOME")
    d = tempfile.mkdtemp(prefix="vi-")
    os.environ["YVSAI_HOME"] = d
    test.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old or "")
    test.addCleanup(lambda: __import__("shutil").rmtree(d, True))
    return Path(d)


BODY = {"m/a.onnx": b"weights" * 10, "m/b.txt": b"vocab"}


def _pin(name, data):
    return engines.Pinned(
        name,
        f"https://huggingface.co/x/resolve/{'0' * 40}/{name}",
        len(data),
        hashlib.sha256(data).hexdigest(),
    )


TOY = engines.Engine(
    name="toy",
    title="Toy",
    languages={"en": "English"},
    packages=("toy-asr==1.0",),
    files=tuple(_pin(n, b) for n, b in BODY.items()),
    model_mb=1,
    runtime_mb=2,
)
TOY_STREAM = engines.Engine(
    name="toystream",
    title="Toy streaming",
    languages={"en": "English", "ja": "Japanese"},
    packages=("toy-stream==2.0",),
    model_mb=3,
    runtime_mb=4,
    streams=True,
    per_language=True,
)


class Rig:
    """Stands in for the commands and the downloads, and records them."""

    def __init__(self, test, *, uv="/usr/bin/uv", fail_pip=False):
        self.home = _fresh_home(test)
        self.runs: list = []
        self.fetched: list = []
        self.uv = uv
        self.fail_pip = fail_pip
        test.addCleanup(setattr, I, "_uv_places", I._uv_places)
        I._uv_places = lambda: []

    def which(self, name):
        return self.uv if name == "uv" else None

    def run(self, argv, env=None, on_line=None):
        self.runs.append(list(argv))
        if argv[1:2] == ["venv"]:
            py = Path(argv[-1]) / "bin" / "python"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
        elif argv[1:3] == ["pip", "install"]:
            if self.fail_pip:
                raise I.InstallError("pip said no: toy-asr is not here")
        elif "-c" in argv and on_line is not None:
            on_line("PROGRESS 0.5")
            on_line("PROGRESS 1.0")

    def fetch(self, url, dest, sha256, size, on_progress=None):
        self.fetched.append(url)
        name = next(n for n in BODY if url.endswith(n))
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(BODY[name])
        if on_progress:
            on_progress(size)

    def install(self, engine=TOY, lang="en", seen=None):
        return I.install(
            engine,
            lang,
            on_progress=(lambda *a: seen.append(a))
            if seen is not None
            else None,
            which=self.which,
            run=self.run,
            fetch=self.fetch,
        )


class WhatIsMissing(unittest.TestCase):
    def test_a_fresh_home_lacks_the_environment_and_the_model(self):
        r = Rig(self)
        got = I.missing(TOY, which=r.which)
        self.assertEqual([n.what for n in got], ["environment", "model"])
        self.assertEqual([n.mb for n in got], [2, 1])
        self.assertFalse(I.installed(TOY))

    def test_with_no_uv_anywhere_uv_comes_first(self):
        r = Rig(self, uv=None)
        got = I.missing(TOY, which=r.which)
        self.assertEqual(got[0].what, "uv")

    def test_a_model_file_of_the_wrong_size_is_missing(self):
        r = Rig(self)
        r.install()
        self.assertEqual(I.missing(TOY, which=r.which), [])
        f = paths.voice_models_dir() / "m" / "a.onnx"
        f.write_bytes(b"short")
        self.assertEqual(
            [n.what for n in I.missing(TOY, which=r.which)], ["model"]
        )

    def test_a_per_language_engine_lacks_each_language_apart(self):
        r = Rig(self)
        r.install(TOY_STREAM, "en")
        self.assertTrue(I.installed(TOY_STREAM, "en"))
        self.assertFalse(I.installed(TOY_STREAM, "ja"))
        got = I.missing(TOY_STREAM, "ja", which=r.which)
        self.assertEqual([n.what for n in got], ["model"])


class TheInstall(unittest.TestCase):
    def test_makes_the_environment_installs_the_packages_and_the_model(self):
        r = Rig(self)
        seen: list = []
        r.install(seen=seen)
        venv, pip = r.runs[0], r.runs[1]
        self.assertEqual(venv[:2], ["/usr/bin/uv", "venv"])
        self.assertIn("--python", venv)
        self.assertEqual(pip[:3], ["/usr/bin/uv", "pip", "install"])
        self.assertIn("--exclude-newer", pip)
        self.assertIn("toy-asr==1.0", pip)
        self.assertIn(str(I.env_python()), pip)
        # The environment is put in place whole, never half made.
        self.assertTrue(I.env_python().exists())
        self.assertFalse((paths.voice_dir() / "env.part").exists())
        for n, b in BODY.items():
            self.assertEqual((paths.voice_models_dir() / n).read_bytes(), b)
        self.assertTrue(I.installed(TOY))
        self.assertTrue(seen)

    def test_every_file_is_fetched_with_its_pin(self):
        r = Rig(self)
        calls = []

        def fetch(url, dest, sha256, size, on_progress=None):
            calls.append((url, sha256, size))
            return r.fetch(url, dest, sha256, size, on_progress)

        I.install(TOY, "en", which=r.which, run=r.run, fetch=fetch)
        self.assertEqual(
            sorted(calls), sorted((f.url, f.sha256, f.size) for f in TOY.files)
        )

    def test_a_second_engine_keeps_the_first_ones_packages(self):
        r = Rig(self)
        r.install()
        r.runs.clear()
        r.install(TOY_STREAM, "en")
        self.assertNotIn("venv", [a[1] for a in r.runs])
        pip = next(a for a in r.runs if a[1:3] == ["pip", "install"])
        self.assertIn("toy-asr==1.0", pip)
        self.assertIn("toy-stream==2.0", pip)
        self.assertTrue(I.installed(TOY))
        self.assertTrue(I.installed(TOY_STREAM, "en"))

    def test_nothing_is_done_twice(self):
        r = Rig(self)
        r.install()
        r.runs.clear()
        r.fetched.clear()
        r.install()
        self.assertEqual(r.runs, [])
        self.assertEqual(r.fetched, [])

    def test_a_per_language_model_is_its_packages_own_download(self):
        r = Rig(self)
        seen: list = []
        r.install(TOY_STREAM, "ja", seen=seen)
        got = r.runs[-1]
        self.assertEqual(got[0], str(I.env_python()))
        self.assertEqual(got[1], "-I")
        self.assertIn("ja", got)
        self.assertIn(str(paths.voice_models_dir()), " ".join(got))
        self.assertTrue(any("model" in str(a[0]) for a in seen))


class WhenItFails(unittest.TestCase):
    def test_a_failed_package_install_says_why_and_marks_nothing(self):
        r = Rig(self, fail_pip=True)
        with self.assertRaises(I.InstallError) as e:
            r.install()
        self.assertIn("toy-asr is not here", str(e.exception))
        self.assertFalse(I.installed(TOY))
        self.assertIn(
            "environment", [n.what for n in I.missing(TOY, which=r.which)]
        )

    def test_a_stop_leaves_no_model_file(self):
        r = Rig(self)

        def fetch(url, dest, sha256, size, on_progress=None):
            raise fetching.Stopped("stopped")

        with self.assertRaises(fetching.Stopped):
            I.install(TOY, "en", which=r.which, run=r.run, fetch=fetch)
        self.assertFalse((paths.voice_models_dir() / "m" / "a.onnx").exists())
        self.assertFalse(I.installed(TOY))

    def test_an_unknown_engine_is_refused(self):
        Rig(self)
        with self.assertRaises(I.InstallError):
            I.install("whisper", "en")

    def test_a_language_the_engine_lacks_is_refused(self):
        r = Rig(self)
        with self.assertRaises(I.InstallError):
            r.install(TOY_STREAM, "fr")


def _uv_tar(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = "/bin/sh"
            else:
                info.size = len(data)
            t.addfile(info, io.BytesIO(data) if kind != "link" else None)
    return buf.getvalue()


class NoUvAnywhere(unittest.TestCase):
    def _with(self, tar):
        r = Rig(self, uv=None)
        pin = engines.Pinned(
            "uv.tar.gz",
            "https://github.com/astral-sh/uv/releases/download/x/uv.tar.gz",
            len(tar),
            hashlib.sha256(tar).hexdigest(),
        )
        self.addCleanup(setattr, I, "_uv_pin", I._uv_pin)
        I._uv_pin = lambda: pin

        def fetch(url, dest, sha256, size, on_progress=None):
            if url == pin.url:
                self.assertEqual(sha256, pin.sha256)
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                Path(dest).write_bytes(tar)
                return
            r.fetch(url, dest, sha256, size, on_progress)

        return r, fetch

    def test_the_pinned_release_is_fetched_and_its_uv_used(self):
        tar = _uv_tar(
            [("uv-x/uv", b"#!uv", "file"), ("uv-x/uvx", b"x", "file")]
        )
        r, fetch = self._with(tar)
        I.install(TOY, "en", which=r.which, run=r.run, fetch=fetch)
        uv = paths.voice_dir() / "bin" / "uv"
        self.assertEqual(uv.read_bytes(), b"#!uv")
        self.assertTrue(os.access(uv, os.X_OK))
        self.assertEqual(r.runs[0][0], str(uv))

    def test_a_link_where_uv_should_be_installs_nothing(self):
        tar = _uv_tar([("uv-x/uv", b"", "link")])
        r, fetch = self._with(tar)
        with self.assertRaises(I.InstallError):
            I.install(TOY, "en", which=r.which, run=r.run, fetch=fetch)
        self.assertFalse((paths.voice_dir() / "bin" / "uv").exists())


class ThePins(unittest.TestCase):
    def test_uv_is_pinned_for_both_linux_machines(self):
        for arch, pin in I.UV_PINS.items():
            with self.subTest(arch=arch):
                self.assertRegex(pin.sha256, r"^[0-9a-f]{64}$")
                self.assertTrue(pin.url.startswith("https://github.com/"))
                self.assertIn(I.UV_VERSION, pin.url)
        self.assertEqual(set(I.UV_PINS), {"x86_64", "aarch64"})

    def test_the_package_index_is_read_as_of_a_fixed_day(self):
        # What a pinned package pulls in is resolved as the index stood
        # that day, so two installs a month apart are the same set.
        self.assertRegex(I.EXCLUDE_NEWER, r"^\d{4}-\d{2}-\d{2}")

    def test_a_hop_off_the_hosts_is_refused(self):
        self.assertTrue(I.our_host("https://huggingface.co/x/resolve/a/b"))
        self.assertTrue(I.our_host("https://cas-bridge.xethub.hf.co/x"))
        self.assertTrue(
            I.our_host("https://release-assets.githubusercontent.com/x")
        )
        self.assertTrue(I.our_host("https://github.com/astral-sh/uv/x"))
        self.assertFalse(I.our_host("http://huggingface.co/x"))
        self.assertFalse(I.our_host("https://example.com/x"))
        self.assertFalse(I.our_host("https://huggingface.co.evil.io/x"))


if __name__ == "__main__":
    unittest.main()

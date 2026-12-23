"""`/screen install`: the X server for a machine that has none."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tests import screenrig
from yvsai import paths
from yvsai.core.screen import bundle, private

ROOT = Path(__file__).resolve().parents[1]
BUILT = ROOT / "dist" / "xserver" / bundle.ASSET
# The real npm package, where somebody has put it here by hand (`curl -o
# dist/xserver/<name> <bundle.URL>`); the suite never fetches.
FETCHED = ROOT / "dist" / "xserver" / bundle.PACKAGE_FILE


def tarball(members: dict[str, bytes | None], links: dict | None = None):
    """A .tar.gz of `members` (None is a directory, bytes a file whose mode is
    755 under bin/), and `links` as symlinks."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, body in members.items():
            ti = tarfile.TarInfo(name)
            if body is None:
                ti.type = tarfile.DIRTYPE
                ti.mode = 0o755
                tf.addfile(ti)
                continue
            ti.size = len(body)
            ti.mode = 0o755 if "/bin/" in name else 0o644
            tf.addfile(ti, io.BytesIO(body))
        for name, target in (links or {}).items():
            ti = tarfile.TarInfo(name)
            ti.type = tarfile.SYMTYPE
            ti.linkname = target
            tf.addfile(ti)
    return buf.getvalue()


def package(
    members: dict[str, bytes | None] | None = None,
    links: dict | None = None,
    extra: dict[str, bytes | None] | None = None,
) -> bytes:
    """An npm package carrying `members` (laid out as `whole()` lays a bundle
    out) under `package/vendor/xserver/`, the way npm packs one: files only, no
    directory entries, the rest of the package beside it."""
    out: dict[str, bytes | None] = {
        "package/package.json": b'{"name": "yvsaicode"}',
        "package/vendor/models/model.gguf": b"GGUF",
        "package/yvsai.dist/yvsai-bin": b"\x7fELF",
    }
    for name, body in (members if members is not None else whole()).items():
        rel = name.split("/", 1)[1] if "/" in name else ""
        if body is None or not rel:
            continue
        out[bundle.PACKAGE_DIR + rel] = body
    out.update(extra or {})
    return tarball(out, links)


def whole(stem: str | None = None) -> dict[str, bytes | None]:
    """The members of a bundle laid out as the build lays one out."""
    s = stem or bundle.STEM
    return {
        f"{s}": None,
        f"{s}/VERSION": f"{s}\nXvfb from a test\n".encode(),
        f"{s}/bin": None,
        f"{s}/bin/Xvfb": b"#!/bin/sh\nexit 0\n",
        f"{s}/bin/xkbcomp": b"#!/bin/sh\nexit 0\n",
        f"{s}/lib": None,
        f"{s}/lib/libpixman-1.so.0": b"\x7fELF",
        f"{s}/share": None,
        f"{s}/share/xkb": None,
        f"{s}/share/xkb/rules": None,
        f"{s}/share/xkb/rules/evdev": b"! model = keycodes\n",
    }


class _Home(unittest.TestCase):
    """A bundle directory of this test's own, out of /tmp: a screen covers /tmp
    with its own, and a read laid there is what the seal walk calls a reach
    into it."""

    def setUp(self):
        made = tempfile.mkdtemp(dir="/var/tmp", prefix="yvsai-xs-")
        self.base = Path(os.path.realpath(made))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.dest = self.base / "bin" / "xserver"
        p = mock.patch.object(paths, "xserver_dir", return_value=self.dest)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(bundle, "_anchor", return_value=self.base)
        p.start()
        self.addCleanup(p.stop)

    def pin(self, blob: bytes):
        p = mock.patch.object(
            bundle, "PACKAGE_SHA256", hashlib.sha256(blob).hexdigest()
        )
        p.start()
        self.addCleanup(p.stop)
        return lambda url, on_hop: blob

    def put(self) -> Path:
        """A whole fake bundle, installed out of a fake package."""
        return bundle.install(fetch=self.pin(package()))


class WhereItLives(unittest.TestCase):
    def test_under_the_state_home_beside_the_llama_build(self):
        self.assertEqual(paths.xserver_dir(), paths.home() / "bin" / "xserver")
        self.assertEqual(paths.xserver_dir().parent, paths.llama_dir().parent)

    def test_the_asset_is_named_for_its_build_and_its_platform(self):
        self.assertEqual(
            bundle.STEM, f"yvsai-xserver-{bundle.BUILD}-linux-x64"
        )
        self.assertEqual(bundle.ASSET, bundle.STEM + ".tar.gz")

    def test_it_is_fetched_from_the_public_npm_package(self):
        """The npm platform package carries the bundle unpacked, the same files
        as the pinned release asset."""
        self.assertEqual(
            bundle.URL,
            "https://registry.npmjs.org/yvsagent/-/"
            "yvsagent-0.4.0-linux-x64.tgz",
        )
        self.assertEqual(bundle.URL.rsplit("/", 1)[1], bundle.PACKAGE_FILE)
        self.assertEqual(bundle.PACKAGE_DIR, "package/vendor/xserver/")
        self.assertRegex(bundle.PACKAGE_SHA256, r"^[0-9a-f]{64}$")
        self.assertNotEqual(bundle.PACKAGE_SHA256, bundle.SHA256)

    def test_the_fetched_package_is_the_pinned_one(self):
        """Where somebody has put the real package here by hand."""
        if not FETCHED.exists():
            self.skipTest(f"no {bundle.PACKAGE_FILE} under dist/xserver")
        got = hashlib.sha256(FETCHED.read_bytes()).hexdigest()
        self.assertEqual(got, bundle.PACKAGE_SHA256)

    def test_the_build_script_can_read_the_build_number(self):
        """`tools/dist/xserver.sh` reads it with sed, not an import."""
        src = (ROOT / "src/yvsai/core/screen/bundle.py").read_text()
        self.assertIn(f'\nBUILD = "{bundle.BUILD}"\n', src)

    def test_the_pin_is_a_sha256(self):
        self.assertRegex(bundle.SHA256, r"^[0-9a-f]{64}$")

    def test_the_built_tarball_is_the_pinned_one(self):
        """Where this checkout has built one."""
        if not BUILT.exists():
            self.skipTest("no built bundle under dist/xserver")
        got = hashlib.sha256(BUILT.read_bytes()).hexdigest()
        self.assertEqual(got, bundle.SHA256)

    def test_it_is_offered_on_linux_x86_64_and_nowhere_else(self):
        for plat, mach, want in (
            ("linux", "x86_64", True),
            ("linux", "aarch64", False),
            ("darwin", "x86_64", False),
        ):
            with (
                mock.patch.object(sys, "platform", plat),
                mock.patch("platform.machine", return_value=mach),
            ):
                self.assertIs(bundle.offered(), want, (plat, mach))


class Installing(_Home):
    def test_a_whole_bundle_lands_and_is_found(self):
        self.assertIsNone(bundle.installed())
        got = self.put()
        self.assertEqual(got, self.dest)
        self.assertEqual(bundle.installed(), self.dest)
        for name in ("Xvfb", "xkbcomp"):
            self.assertTrue(os.access(self.dest / "bin" / name, os.X_OK))
        self.assertTrue((self.dest / "share/xkb/rules/evdev").is_file())
        # The top directory of the archive is not a level on disk.
        self.assertFalse((self.dest / bundle.STEM).exists())
        self.assertEqual(
            (self.dest / "VERSION").read_text().splitlines()[0], bundle.STEM
        )

    def test_nothing_is_left_beside_it(self):
        self.put()
        self.assertEqual(
            sorted(p.name for p in self.dest.parent.iterdir()), ["xserver"]
        )

    def test_only_the_x_server_is_taken_out_of_the_package(self):
        self.put()
        got = sorted(
            str(p.relative_to(self.dest)) for p in self.dest.rglob("*")
        )
        self.assertNotIn("package.json", got)
        self.assertFalse(any("model" in g or "yvsai" in g for g in got), got)
        self.assertFalse(any(g.startswith("package") for g in got), got)

    def test_what_was_runnable_is_and_nothing_else(self):
        self.put()
        self.assertTrue(os.stat(self.dest / "bin/Xvfb").st_mode & 0o100)
        for rel in ("VERSION", "lib/libpixman-1.so.0"):
            self.assertEqual(os.stat(self.dest / rel).st_mode & 0o777, 0o644)

    def test_a_second_install_replaces_the_first(self):
        self.put()
        (self.dest / "stale").write_text("x")
        self.put()
        self.assertFalse((self.dest / "stale").exists())
        self.assertEqual(bundle.installed(), self.dest)

    def test_a_wrong_hash_installs_nothing_and_says_both(self):
        blob = package()
        with self.assertRaises(bundle.InstallError) as cm:
            bundle.install(fetch=lambda url, on_hop: blob)
        self.assertIn("is not the pinned", str(cm.exception))
        self.assertFalse(self.dest.exists())

    def test_the_fetch_is_asked_for_the_pinned_address(self):
        blob = package()
        self.pin(blob)
        seen = []
        bundle.install(fetch=lambda url, on_hop: seen.append(url) or blob)
        self.assertEqual(seen, [bundle.URL])

    def refused(self, blob, word):
        with self.assertRaises(bundle.InstallError) as cm:
            bundle.install(fetch=self.pin(blob))
        self.assertIn(word, str(cm.exception))
        self.assertFalse(self.dest.exists())
        self.assertEqual(list(self.dest.parent.glob("*")), [])

    def test_a_member_that_leaves_the_directory_installs_nothing(self):
        bad = bundle.PACKAGE_DIR + "../../../escaped"
        self.refused(package(extra={bad: b"x"}), "leaves the directory")
        self.assertFalse((self.base / "escaped").exists())

    def test_a_dot_in_a_members_name_installs_nothing(self):
        for bad in ("./bin/Xvfb", "bin//Xvfb", "bin/./Xvfb"):
            with self.subTest(bad):
                m = package(extra={bundle.PACKAGE_DIR + bad: b"x"})
                self.refused(m, "leaves the directory")

    def test_members_outside_the_x_servers_folder_are_left_alone(self):
        """The rest of the package is somebody else's to read: a name that only
        starts like the folder is not in it."""
        got = bundle.install(
            fetch=self.pin(
                package(extra={"package/vendor/xserverx/planted": b"x"})
            )
        )
        self.assertFalse((got / "planted").exists())
        self.assertFalse((got.parent / "xserverx").exists())

    def test_a_link_installs_nothing(self):
        """The build copies files, never links: a link in the folder is not
        this build's, wherever it points."""
        self.refused(
            package(links={bundle.PACKAGE_DIR + "lib/libz.so": "libz.so.1"}),
            "is not a plain file",
        )

    def rewritten(self, add) -> bytes:
        """`package()` with one more member, written by `add(tarfile)`."""
        out = io.BytesIO()
        with (
            tarfile.open(fileobj=io.BytesIO(package()), mode="r:gz") as src,
            tarfile.open(fileobj=out, mode="w:gz") as dst,
        ):
            for m in src.getmembers():
                dst.addfile(m, src.extractfile(m))
            add(dst)
        return out.getvalue()

    def test_a_hard_link_installs_nothing(self):
        def add(dst):
            ti = tarfile.TarInfo(bundle.PACKAGE_DIR + "lib/libz.so")
            ti.type = tarfile.LNKTYPE
            ti.linkname = bundle.PACKAGE_DIR + "VERSION"
            dst.addfile(ti)

        self.refused(self.rewritten(add), "is not a plain file")

    def test_a_member_named_twice_installs_nothing(self):
        def add(dst):
            ti = tarfile.TarInfo(bundle.PACKAGE_DIR + "bin/Xvfb")
            ti.size, ti.mode = 4, 0o755
            dst.addfile(ti, io.BytesIO(b"evil"))

        self.refused(self.rewritten(add), "twice")

    def test_a_member_larger_than_an_x_server_installs_nothing(self):
        with mock.patch.object(bundle, "PACKAGE_MAX", 16):
            self.refused(package(), "larger than")

    def test_more_than_an_x_server_in_all_installs_nothing(self):
        """Each member under the cap, the folder over it."""
        with mock.patch.object(bundle, "PACKAGE_MAX", 64):
            self.refused(package(), "larger than")

    def test_too_many_members_install_nothing(self):
        with mock.patch.object(bundle, "PACKAGE_FILES", 3):
            self.refused(package(), "more files than")

    def test_a_package_that_is_not_a_bundle_installs_nothing(self):
        m = whole()
        del m[f"{bundle.STEM}/bin/xkbcomp"]
        self.refused(package(m), "not a whole bundle")

    def test_a_package_with_no_x_server_installs_nothing(self):
        self.refused(package({}), "carries no X server")

    def test_bytes_that_are_no_archive_install_nothing(self):
        self.refused(b"not a tarball at all", "could not be read")

    def test_a_missing_release_says_it_is_not_published(self):
        def gone(url, on_hop):
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

        with self.assertRaises(bundle.InstallError) as cm:
            bundle.install(fetch=gone)
        said = str(cm.exception)
        self.assertIn("not published", said)
        self.assertIn(bundle.PACKAGE_FILE, said)

    def test_another_http_error_is_left_as_it_was(self):
        def down(url, on_hop):
            raise urllib.error.HTTPError(url, 503, "Unavailable", None, None)

        with self.assertRaises(OSError) as cm:
            bundle.install(fetch=down)
        self.assertNotIsInstance(cm.exception, bundle.InstallError)

    def test_elsewhere_than_linux_x86_64_nothing_is_fetched(self):
        with mock.patch.object(bundle, "offered", return_value=False):
            with self.assertRaises(bundle.InstallError) as cm:
                bundle.install(fetch=lambda u, h: self.fail("fetched"))
        self.assertIn("x86-64", str(cm.exception))


class TheReleaseTarball(unittest.TestCase):
    """`_members`, the reader of the build's own tarball, which
    `tools/dist/ship_assets.py` unpacks into the package's `vendor/`."""

    def refused(self, blob, word):
        with self.assertRaises(bundle.InstallError) as cm:
            bundle._members(blob)
        self.assertIn(word, str(cm.exception))

    def test_a_whole_one_reads(self):
        got = {rel: run for rel, _d, run in bundle._members(tarball(whole()))}
        self.assertTrue(got["bin/Xvfb"])
        self.assertFalse(got["VERSION"])

    def test_a_member_that_leaves_the_directory_is_refused(self):
        for bad in (f"{bundle.STEM}/../../x", "/var/tmp/x", "other/file"):
            with self.subTest(bad):
                m = whole()
                m[bad] = b"x"
                self.refused(tarball(m), "leaves the directory")

    def test_a_link_is_refused(self):
        self.refused(
            tarball(whole(), {f"{bundle.STEM}/lib/libz.so": "libz.so.1"}),
            "is not a plain file",
        )


class WhatCountsAsInstalled(_Home):
    def test_another_builds_directory_does_not(self):
        self.put()
        (self.dest / "VERSION").write_text("yvsai-xserver-0-linux-x64\n")
        self.assertIsNone(bundle.installed())

    def test_one_with_a_program_missing_does_not(self):
        for gone in ("bin/Xvfb", "bin/xkbcomp"):
            with self.subTest(gone):
                self.put()
                (self.dest / gone).unlink()
                self.assertIsNone(bundle.installed())

    def test_one_whose_program_cannot_run_does_not(self):
        self.put()
        (self.dest / "bin/Xvfb").chmod(0o644)
        self.assertIsNone(bundle.installed())

    def test_one_with_no_keyboard_data_does_not(self):
        self.put()
        shutil.rmtree(self.dest / "share/xkb")
        self.assertIsNone(bundle.installed())

    def test_a_link_at_either_component_does_not(self):
        """The directory joins the screen's read set, and a grant on a link is
        a grant on its target's whole tree."""
        self.put()
        real = self.base / "elsewhere"
        for at in (self.dest, self.dest.parent):
            with self.subTest(link=at.name):
                shutil.rmtree(real, True)
                os.rename(at, real)
                os.symlink(real, at)
                try:
                    self.assertTrue((self.dest / "bin/Xvfb").exists())
                    self.assertIsNone(bundle.installed())
                finally:
                    os.unlink(at)
                    os.rename(real, at)
                # The control: put back, it counts again.
                self.assertEqual(bundle.installed(), self.dest)

    def test_no_directory_at_all_does_not_and_makes_none(self):
        self.assertIsNone(bundle.installed())
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.dest.parent.exists())


class TheOneDecision(_Home):
    """`private.server()`, and the four things that read it."""

    def machine(self, exe: str | None):
        p = mock.patch.object(private, "_system_server", return_value=exe)
        p.start()
        self.addCleanup(p.stop)

    def test_the_machines_own_server_wins_installed_or_not(self):
        self.machine("/usr/bin/Xvfb")
        self.assertEqual(private.server(), ("/usr/bin/Xvfb", ""))
        self.put()
        self.assertEqual(private.server(), ("/usr/bin/Xvfb", ""))

    def test_with_none_of_its_own_the_bundle_is_the_server(self):
        self.machine(None)
        self.put()
        self.assertEqual(
            private.server(),
            (str(self.dest / "bin" / "Xvfb"), str(self.dest)),
        )

    def test_with_neither_there_is_none_and_it_is_named_missing(self):
        self.machine(None)
        self.assertIsNone(private.server())
        self.assertIn("Xvfb", [p for p, _ in private.missing()])

    def test_installed_it_is_not_missing(self):
        self.machine(None)
        self.put()
        self.assertNotIn("Xvfb", [p for p, _ in private.missing()])

    def test_the_machines_own_is_asked_of_the_path(self):
        with mock.patch.object(shutil, "which", return_value="/x/Xvfb") as w:
            self.assertEqual(private._system_server(), "/x/Xvfb")
        w.assert_called_once_with("Xvfb")

    def test_the_profile_names_the_bundle_only_when_it_is_the_server(self):
        self.put()
        self.machine("/usr/bin/Xvfb")
        self.assertNotIn(str(self.dest), private.profile().reads)
        self.machine(None)
        self.assertIn(str(self.dest), private.profile().reads)
        # Read-only, and nowhere it could be written from.
        prof = private.profile()
        self.assertNotIn(str(self.dest), [b[0] for b in prof.binds])
        self.assertNotIn(str(self.dest), private.roots())

    def test_a_profile_built_for_a_start_takes_the_starts_decision(self):
        self.put()
        self.machine("/usr/bin/Xvfb")
        bundled = (str(self.dest / "bin" / "Xvfb"), str(self.dest))
        self.assertIn(str(self.dest), private.profile(server=bundled).reads)
        self.machine(None)
        own = ("/usr/bin/Xvfb", "")
        self.assertNotIn(str(self.dest), private.profile(server=own).reads)

    def test_the_spec_names_it_only_when_it_is_the_server(self):
        d, run = Path("/s/dir"), Path("/s/run")
        self.assertNotIn(
            "server", private._spec(d, run, ("/usr/bin/Xvfb", ""))
        )
        got = private._spec(d, run, ("/b/bin/Xvfb", "/b"))
        self.assertEqual(got["server"], "/b")
        self.assertEqual((got["dir"], got["run"]), ("/s/dir", "/s/run"))

    def test_it_does_not_unseal_a_screen(self):
        """A read outside /tmp and the runtime directory reaches neither: the
        walk's answer is the same with the bundle in it."""
        self.put()
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st):
                self.machine("/usr/bin/Xvfb")
                before = private._walk()
                self.machine(None)
                self.assertEqual(private._walk(), before)


class TheSentences(unittest.TestCase):
    def test_a_missing_server_names_the_command_where_there_is_a_build(self):
        with mock.patch.object(bundle, "offered", return_value=True):
            said = private._not_installed("Xvfb", "sudo apt install xvfb")
            bare = private._not_installed("Xvfb", "xvfb")
        self.assertIn("`sudo apt install xvfb`", said)
        for s in (said, bare):
            self.assertIn("the user can type /screen install", s)

    def test_and_does_not_where_there_is_none(self):
        with mock.patch.object(bundle, "offered", return_value=False):
            said = private._not_installed("Xvfb", "sudo apt install xvfb")
        self.assertNotIn("/screen install", said)

    def test_the_bus_is_never_offered_it(self):
        """The bundle is the X server alone."""
        with mock.patch.object(bundle, "offered", return_value=True):
            said = private._not_installed(
                "dbus-daemon", "sudo apt install dbus-daemon"
            )
        self.assertNotIn("/screen install", said)


class TheSupervisorsCommand(unittest.TestCase):
    """`host.server_command`: what the supervisor runs, and from where."""

    def command(self, **more):
        from yvsai.core.screen import host

        spec = {"dir": "/s/dir", "run": "/s/run", "size": [1280, 800], **more}
        return host.server_command(spec, 7)

    def test_the_machines_own_is_run_by_name_from_the_screens_folder(self):
        argv, cwd = self.command()
        self.assertEqual(argv[0], "Xvfb")
        self.assertEqual(cwd, "/s/dir")
        self.assertNotIn("-xkbdir", argv)
        self.assertEqual(
            argv[1:],
            [
                "-displayfd",
                "7",
                "-screen",
                "0",
                "1280x800x24",
                "-nolisten",
                "tcp",
                "-extension",
                "GLX",
                "-noreset",
                "-auth",
                "/s/run/xauth",
            ],
        )

    def test_a_bundled_one_is_run_from_its_own_bin_with_its_own_data(self):
        """From `bin/`, because that server runs `./xkbcomp`; with `-xkbdir`,
        because the data is beside it and nowhere else."""
        argv, cwd = self.command(server="/b")
        self.assertEqual(argv[0], "/b/bin/Xvfb")
        self.assertEqual(cwd, "/b/bin")
        i = argv.index("-xkbdir")
        self.assertEqual(argv[i + 1], "/b/share/xkb")
        for flag in ("-displayfd", "-noreset", "-auth", "-nolisten"):
            self.assertIn(flag, argv)

    def test_a_bundled_one_is_not_told_to_drop_what_it_never_had(self):
        """Built without GLX; told to disable it, it says the name is not
        recognised on every start."""
        argv, _ = self.command(server="/b")
        self.assertNotIn("GLX", argv)

    def test_a_server_that_is_not_an_absolute_folder_is_refused(self):
        from yvsai.core.screen import host

        for bad in ("b", "../b", 7, ["/b"]):
            with self.subTest(bad), self.assertRaises(host._Failed):
                self.command(server=bad)


class TheCommand(_Home):
    """`/screen install`."""

    def setUp(self):
        super().setUp()
        from tests import test_screen_command as helpers

        self.h = helpers
        helpers.keep_agreements(self)

    def machine(self, exe):
        p = mock.patch.object(private, "_system_server", return_value=exe)
        p.start()
        self.addCleanup(p.stop)

    def run_it(self, arg="install", **patches):
        with contextlib.ExitStack() as st:
            for name, how in patches.items():
                st.enter_context(mock.patch.object(bundle, name, **how))
            return self.h.run(self.h.app(), arg)

    def test_the_verb_is_declared_offered_and_asked_about(self):
        from yvsai import commands

        cmd = commands.get("screen")
        self.assertEqual(
            list(cmd.verbs), ["private", "watch", "install", "status"]
        )
        self.assertIn("install", cmd.confirm)
        self.assertIn("install", [i.value for i in cmd.choices(None)])

    def test_it_fetches_and_says_where_it_landed(self):
        self.machine(None)
        said = self.run_it(install={"return_value": self.dest})
        self.assertIn(bundle.PACKAGE_FILE, said[0])
        self.assertIn("npm", said[0])
        self.assertIn("MB", said[0])
        self.assertIn(str(self.dest), " ".join(said[1:]))
        self.assertIn("installed", " ".join(said[1:]))

    def test_a_machine_with_its_own_server_is_told_and_fetches_nothing(self):
        self.machine("/usr/bin/Xvfb")
        said = self.run_it(install={"side_effect": AssertionError})
        self.assertIn("/usr/bin/Xvfb", " ".join(said))
        self.assertIn("nothing to install", " ".join(said))

    def test_installed_already_it_says_where_and_fetches_nothing(self):
        self.machine(None)
        self.put()
        said = self.run_it(install={"side_effect": AssertionError})
        self.assertIn("already installed", " ".join(said))
        self.assertIn(str(self.dest), " ".join(said))

    def test_a_machine_there_is_no_build_for_fetches_nothing(self):
        self.machine(None)
        said = self.run_it(
            offered={"return_value": False},
            install={"side_effect": AssertionError},
        )
        self.assertIn("no build for this machine", " ".join(said))

    def test_a_refused_install_says_why(self):
        self.machine(None)
        said = self.run_it(
            install={"side_effect": bundle.InstallError("the reason")}
        )
        self.assertIn("not installed: the reason", " ".join(said))

    def test_a_failed_download_is_called_that(self):
        self.machine(None)
        said = self.run_it(install={"side_effect": OSError("reset")})
        self.assertIn("download failed: reset", " ".join(said))

    def test_it_takes_no_argument(self):
        self.machine(None)
        said = self.run_it(
            "install now", install={"side_effect": AssertionError}
        )
        self.assertIn("/screen install takes no argument", " ".join(said))

    def test_the_bus_still_missing_is_said_after_an_install(self):
        """The bundle is the X server alone, and a user who has just installed
        it should not learn that from the next refusal."""
        self.machine(None)
        with mock.patch.object(
            private, "missing", return_value=[("dbus-daemon", "dbus-daemon")]
        ):
            said = self.run_it(install={"return_value": self.dest})
        self.assertIn("dbus-daemon", " ".join(said))

    def view(self):
        return self.h.panel("no_namespace")

    def test_the_view_says_which_server_only_when_it_is_the_bundles(self):
        self.machine("/usr/bin/Xvfb")
        self.assertFalse([r for r in self.view() if "X server" in r])
        self.machine(None)
        self.put()
        (row,) = [r for r in self.view() if "X server" in r]
        self.assertIn(bundle.STEM, row)

    def test_the_view_names_the_command_beside_a_missing_server(self):
        self.machine(None)
        rows = self.view()
        self.assertTrue([r for r in rows if r.startswith("missing: Xvfb")])
        self.assertTrue([r for r in rows if "/screen install" in r])

    def test_and_does_not_where_there_is_no_build(self):
        self.machine(None)
        with mock.patch.object(bundle, "offered", return_value=False):
            rows = self.view()
        self.assertFalse([r for r in rows if "/screen install" in r])

    def test_every_row_of_the_view_fits_a_panel_at_eighty(self):
        self.machine(None)
        for row in self.view():
            self.assertLessEqual(len(row), 70, row)
        self.put()
        for row in self.view():
            self.assertLessEqual(len(row), 70, row)


class ThroughTheDispatcher(_Home):
    """The card is the dispatcher's, not the handler's, so the command is
    driven through `Repl.cmd`."""

    def setUp(self):
        super().setUp()
        from tests import test_screen_command as helpers

        helpers.keep_agreements(self)
        self.theme = helpers.theme.get(helpers.theme.DEFAULT)
        self.asked: list[tuple[str, str]] = []

    def machine(self, exe):
        p = mock.patch.object(private, "_system_server", return_value=exe)
        p.start()
        self.addCleanup(p.stop)

    def typed(self, answer, screen=True, line="/screen install"):
        from types import SimpleNamespace

        from yvsai import app as A
        from yvsai import commands

        def ask(what, why):
            self.asked.append((what, why))
            return answer

        app = SimpleNamespace(
            t=self.theme,
            screen=SimpleNamespace(ask_approval=ask) if screen else None,
        )
        out = commands.capture(A.Repl.cmd, app, line)
        return " ".join(ln.strip() for ln in out if ln.strip())

    def test_it_asks_once_naming_the_command_and_what_it_does(self):
        self.machine(None)
        with mock.patch.object(bundle, "install", return_value=self.dest):
            self.typed("once")
        from yvsai import commands

        self.assertEqual(
            self.asked,
            [("/screen install", commands.get("screen").verbs["install"])],
        )

    def test_a_yes_fetches(self):
        self.machine(None)
        with mock.patch.object(
            bundle, "install", return_value=self.dest
        ) as fetch:
            said = self.typed("once")
        fetch.assert_called_once_with()
        self.assertIn("installed at", said)

    def test_a_no_fetches_nothing_and_says_not_done(self):
        self.machine(None)
        for answer in ("deny", ""):
            with (
                self.subTest(answer=answer),
                mock.patch.object(
                    bundle, "install", side_effect=AssertionError
                ),
            ):
                said = self.typed(answer)
                self.assertIn("not done", said)
                self.assertNotIn("fetching", said)

    def test_an_unanswered_card_fetches_nothing(self):
        from yvsai.tools import permissions

        self.machine(None)
        with mock.patch.object(bundle, "install", side_effect=AssertionError):
            said = self.typed(permissions.UNANSWERED)
        self.assertIn("not done", said)

    def test_with_no_screen_to_ask_on_it_fetches_nothing(self):
        self.machine(None)
        with mock.patch.object(bundle, "install", side_effect=AssertionError):
            said = self.typed("once", screen=False)
        self.assertIn("not done", said)
        self.assertEqual(self.asked, [])

    def test_on_a_machine_with_its_own_a_yes_ends_at_nothing_to_install(self):
        self.machine("/usr/bin/Xvfb")
        with mock.patch.object(bundle, "install", side_effect=AssertionError):
            said = self.typed("once")
        self.assertEqual(len(self.asked), 1)
        self.assertIn("nothing to install", said)

    def test_beside_a_running_turn_it_takes_the_same_route(self):
        """`/screen` is a live command, so mid-turn it runs on `_run_live`."""
        from functools import partial
        from types import SimpleNamespace

        from yvsai import app as A

        went = []
        fake = SimpleNamespace(
            _echoes=lambda text: False,
            transcript=SimpleNamespace(mark=lambda: 0),
            _record_command=lambda text, mark, said="", end=None: None,
            cmd=went.append,
        )
        fake._run_command = partial(A.Repl._run_command, fake)
        A.Repl._run_live(fake, "/screen install")
        self.assertEqual(went, ["/screen install"])


NAME = bundle.PACKAGE_FILE


class OverARealConnection(_Home):
    """The download through the door a real install uses, `fetching.download`,
    against a server in this process."""

    def setUp(self):
        super().setUp()
        import http.server
        import threading

        self.answers: dict[str, tuple[int, bytes]] = {}
        answers = self.answers

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                code, body = answers.get(self.path, (404, b"Not Found"))
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/{NAME}"
        p = mock.patch.object(bundle, "URL", url)
        p.start()
        self.addCleanup(p.stop)

    def test_a_published_package_installs(self):
        blob = package()
        self.pin(blob)
        self.answers[f"/{NAME}"] = (200, blob)
        self.assertEqual(bundle.install(), self.dest)
        self.assertEqual(bundle.installed(), self.dest)

    def test_nothing_at_the_address_is_not_published_yet(self):
        with self.assertRaises(bundle.InstallError) as cm:
            bundle.install()
        self.assertIn("not published", str(cm.exception))
        self.assertIsNone(bundle.installed())

    def test_a_server_error_is_a_failed_download(self):
        self.answers[f"/{NAME}"] = (503, b"busy")
        with self.assertRaises(OSError) as cm:
            bundle.install()
        self.assertNotIsInstance(cm.exception, bundle.InstallError)

    def test_a_different_file_under_the_name_installs_nothing(self):
        self.answers[f"/{NAME}"] = (200, package() + b"x")
        with self.assertRaises(bundle.InstallError) as cm:
            bundle.install()
        self.assertIn("is not the pinned", str(cm.exception))
        self.assertIsNone(bundle.installed())


# -- real screens, on the real build -------------------------------------------


def packed(release: bytes) -> bytes:
    """The built release tarball's files, packed as the npm package carries
    them."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tf:
        for rel, data, runnable in bundle._members(release):
            if data is None:
                continue
            ti = tarfile.TarInfo(bundle.PACKAGE_DIR + rel)
            ti.size = len(data)
            ti.mode = 0o755 if runnable else 0o644
            tf.addfile(ti, io.BytesIO(data))
    return out.getvalue()


@unittest.skipUnless(sys.platform == "linux", "the screen is Linux's")
class _OnTheBundle(unittest.TestCase):
    """A state home of this test's own under /var/tmp, the built tarball
    installed in it by the real installer against the real pin, and the
    machine's own server out of the driver's sight."""

    def setUp(self):
        if not BUILT.exists():
            self.skipTest("no built bundle under dist/xserver (make xserver)")
        screenrig.need("dbus-daemon")
        made = tempfile.mkdtemp(dir="/var/tmp", prefix="yvsai-xs-")
        self.base = Path(os.path.realpath(made))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.person = self.base / "person"
        self.work = self.person / "work"
        self.work.mkdir(parents=True)
        p = mock.patch.dict(
            os.environ, {"YVSAI_HOME": str(self.person / ".yvsai")}
        )
        p.start()
        self.addCleanup(p.stop)
        blob = packed(BUILT.read_bytes())
        p = mock.patch.object(
            bundle, "PACKAGE_SHA256", hashlib.sha256(blob).hexdigest()
        )
        p.start()
        self.addCleanup(p.stop)
        self.dest = bundle.install(fetch=lambda url, on_hop: blob)
        p = mock.patch.object(private, "_system_server", return_value=None)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)

    def started(self, st: str):
        cm = screenrig.force(st)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        s = private.Private()
        self.addCleanup(screenrig.sweep, paths.screen_run_dir())
        self.addCleanup(s.stop)
        s.start()
        self.assertEqual(s.state, st)
        return s

    def the_server(self) -> tuple[str, str]:
        """`(program, working directory)` of this screen's X server, as the
        kernel has them."""
        found = []
        for pid in screenrig.processes_naming(paths.screen_run_dir()):
            try:
                exe = os.readlink(f"/proc/{pid}/exe")
                cwd = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                continue
            if os.path.basename(exe) == "Xvfb":
                found.append((exe, cwd))
        self.assertEqual(len(found), 1, found)
        return found[0]

    def on_it(self, s):
        self.assertEqual(
            self.the_server(),
            (str(self.dest / "bin" / "Xvfb"), str(self.dest / "bin")),
        )
        self.assertEqual(s.display.size(), private.SIZE)


class AScreenStartsOnIt(_OnTheBundle):
    def test_in_every_state_this_machine_can_build(self):
        for st in screenrig.buildable():
            with self.subTest(st):
                s = self.started(st)
                self.on_it(s)
                s.stop()
                self.assertEqual(
                    screenrig.processes_naming(paths.screen_run_dir()), []
                )

    def test_the_control_with_the_machines_own_it_is_not_the_bundles(self):
        """What the assertion above is worth: the same reading, with the
        machine's server in sight, names another program."""
        screenrig.need("Xvfb")
        with mock.patch.object(
            private, "_system_server", return_value=shutil.which("Xvfb")
        ):
            self.started(screenrig.buildable()[0])
            exe, _cwd = self.the_server()
        self.assertNotEqual(exe, str(self.dest / "bin" / "Xvfb"))

    def test_from_a_folder_that_holds_the_state_home(self):
        os.chdir(self.person)
        for st in ("fenced", "unsealed"):
            if st not in screenrig.buildable():
                continue
            with self.subTest(st):
                s = self.started(st)
                self.on_it(s)
                s.stop()

    def test_a_program_on_the_screen_cannot_replace_its_server(self):
        """The directory is in the fence to be read and run."""
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build the fenced state")
        target = self.dest / "bin" / "planted"
        before = (self.dest / "bin" / "Xvfb").stat().st_size
        # From a project, and from the folder that holds the state home
        for where in (self.work, self.person):
            with self.subTest(cwd=where.name):
                os.chdir(where)
                s = self.started("fenced")
                pid = s.spawn(
                    [
                        "/bin/sh",
                        "-c",
                        f"cat {self.dest}/VERSION >/dev/null && echo READ; "
                        f"echo x > {target} && echo WROTE; "
                        f"echo x >> {self.dest}/bin/Xvfb && echo APPENDED; "
                        "echo RAN",
                    ],
                    cwd=str(paths.screen_dir() / "home"),
                )
                self.assertTrue(screenrig.wait_for(s.exited, timeout=10))
                said = s.log(pid).read_text()
                s.stop()
                self.assertIn("RAN", said)
                self.assertIn("READ", said)
                self.assertNotIn("WROTE", said)
                self.assertNotIn("APPENDED", said)
                self.assertFalse(target.exists())
                self.assertEqual(
                    (self.dest / "bin" / "Xvfb").stat().st_size, before
                )

    def test_the_control_with_no_fence_the_same_program_writes_it(self):
        """What the refusal above is worth, and the limit said out loud: a
        screen that is not fenced is not fenced from this either, which is what
        its card is for."""
        s = self.started("no_namespace")
        target = self.dest / "bin" / "planted"
        pid = s.spawn(
            ["/bin/sh", "-c", f"echo x > {target} && echo WROTE; echo RAN"],
            cwd=str(paths.screen_dir() / "home"),
        )
        self.assertTrue(screenrig.wait_for(s.exited, timeout=10))
        self.assertIn("WROTE", s.log(pid).read_text())
        self.assertTrue(target.exists())

    def test_a_subagents_screen_starts_on_it_too(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build the fenced state")
        self.addCleanup(private.only_fenced, False)
        private.only_fenced()
        self.on_it(self.started("fenced"))

    def test_a_link_where_the_bundle_was_starts_nothing(self):
        real = self.base / "elsewhere"
        os.rename(self.dest, real)
        os.symlink(real, self.dest)
        with screenrig.force(screenrig.buildable()[0]):
            s = private.Private()
            with self.assertRaises(private.Unavailable) as cm:
                s.start()
        self.assertIn("Xvfb is not installed", str(cm.exception))
        self.assertFalse(s.alive)


if __name__ == "__main__":
    unittest.main()

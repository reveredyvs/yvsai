"""The X server for a machine that has none: a pinned build, on request."""

from __future__ import annotations

import hashlib
import io
import os
import platform
import shutil
import stat
import sys
import tarfile
import urllib.error
from pathlib import Path
from zlib import error as zlib_error

from yvsai import paths, releases

# One number names the build: `tools/dist/xserver.sh` reads this line with sed,
# so keep it a plain assignment of a quoted string.
BUILD = "1"
STEM = f"yvsai-xserver-{BUILD}-linux-x64"
ASSET = f"{STEM}.tar.gz"
# Re-record when the build moves: `make xserver` prints it.
SHA256 = "a206422b9e521c2e8a634b6df5c1150ecd7747d0a68b8b244850b1bdac7a8791"
# Where a source install fetches it: the npm platform package of a release that
# carried it, public, with the bundle unpacked under `PACKAGE_DIR`.
PACKAGE_FILE = "yvsagent-0.4.0-linux-x64.tgz"
PACKAGE = f"https://registry.npmjs.org/yvsagent/-/{PACKAGE_FILE}"
PACKAGE_SHA256 = (
    "2e79a086dbb78ab15ef87bd48e574afb9c53a2cae95bf3ea23cf04f62dfbd07c"
)
PACKAGE_BYTES = 120_153_495
PACKAGE_DIR = "package/vendor/xserver/"
PACKAGE_FILES = 2_000
PACKAGE_MAX = 64 * 1024 * 1024
URL = PACKAGE if releases.BASE else ""
# What a whole bundle has.
_PROGRAMS = ("bin/Xvfb", "bin/xkbcomp")
_DATA = "share/xkb/rules"


class InstallError(Exception):
    """The bundle was not installed; str says why, for the user."""


def offered() -> bool:
    """Whether there is a build for this machine at all."""
    return sys.platform == "linux" and platform.machine() == "x86_64"


def _anchor() -> Path:
    """The directory the bundle's path is judged against: the state home, as
    the kernel resolves it."""
    return Path(os.path.realpath(paths.home()))


def _plain(d: Path) -> bool:
    """Whether `d` is the bundle's directory with no link in the two components
    under the home."""
    try:
        return os.path.realpath(d) == str(_anchor() / "bin" / "xserver")
    except OSError:
        return False


def installed() -> Path | None:
    """The bundle's directory, where a whole one of THIS build is there."""
    d = paths.xserver_dir()
    try:
        if d.is_dir() and _plain(d):
            mine = _whole(_anchor() / "bin" / "xserver")
            if mine is not None:
                return mine
    except OSError:
        pass
    v = paths.vendor_dir()
    return _whole(v / "xserver") if v else None


def _whole(d: Path) -> Path | None:
    """`d`, where a whole bundle of THIS build is there."""
    try:
        if not d.is_dir():
            return None
        first = (d / "VERSION").read_text(encoding="utf-8").splitlines()[:1]
        if first != [STEM]:
            return None
        for rel in _PROGRAMS:
            st = os.lstat(d / rel)
            if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o100:
                return None
        if not (d / _DATA).is_dir():
            return None
    except (OSError, UnicodeDecodeError):
        return None
    return d


def _members(blob: bytes) -> list[tuple[str, bytes | None, bool]]:
    """`(path under the bundle, bytes or None for a directory, runnable)` for
    every member, or `InstallError`."""
    out = []
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            for m in tf.getmembers():
                parts = Path(m.name).parts
                if (
                    not parts
                    or parts[0] != STEM
                    or ".." in parts
                    or m.name.startswith("/")
                ):
                    raise InstallError(
                        f"{ASSET}: member {m.name!r} leaves the directory"
                    )
                rel = "/".join(parts[1:])
                if m.isdir():
                    if rel:
                        out.append((rel, None, False))
                elif m.isfile():
                    data = tf.extractfile(m).read()
                    out.append((rel, data, bool(m.mode & 0o100)))
                else:
                    raise InstallError(
                        f"{ASSET}: member {m.name!r} is not a plain file "
                        "or a directory"
                    )
    except (tarfile.TarError, EOFError, OSError) as e:
        raise InstallError(f"{ASSET} could not be read: {e}") from None
    return out


def _from_package(blob: bytes) -> list[tuple[str, bytes | None, bool]]:
    """`_members`' answer for the npm package: the members under `PACKAGE_DIR`,
    or `InstallError`."""
    out = []
    seen: set[str] = set()
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r|gz") as tf:
            for m in tf:
                if not m.name.startswith(PACKAGE_DIR):
                    continue
                rel = m.name[len(PACKAGE_DIR) :].rstrip("/")
                if not rel:
                    continue
                parts = rel.split("/")
                if any(p in ("", ".", "..") for p in parts):
                    raise InstallError(
                        f"{PACKAGE_FILE}: member {m.name!r} leaves the "
                        "directory"
                    )
                if rel in seen:
                    raise InstallError(
                        f"{PACKAGE_FILE}: member {m.name!r} is in the "
                        "package twice"
                    )
                seen.add(rel)
                if len(seen) > PACKAGE_FILES:
                    raise InstallError(
                        f"{PACKAGE_FILE} holds more files than an X server "
                        f"has (over {PACKAGE_FILES:,})"
                    )
                if m.isdir():
                    out.append((rel, None, False))
                    continue
                if not m.isreg():
                    raise InstallError(
                        f"{PACKAGE_FILE}: member {m.name!r} is not a plain "
                        "file or a directory"
                    )
                total += m.size
                if m.size > PACKAGE_MAX or total > PACKAGE_MAX:
                    raise InstallError(
                        f"{PACKAGE_FILE}: the X server in it is larger "
                        f"than one ({PACKAGE_MAX:,} bytes)"
                    )
                got = tf.extractfile(m)
                data = got.read(m.size) if got is not None else b""
                out.append((rel, data, bool(m.mode & 0o100)))
    except (tarfile.TarError, EOFError, OSError, zlib_error) as e:
        raise InstallError(f"{PACKAGE_FILE} could not be read: {e}") from None
    if not any(data is not None for _r, data, _x in out):
        raise InstallError(f"{PACKAGE_FILE} carries no X server")
    return out


def install(fetch=None, on_hop=None) -> Path:
    """Download the pinned package, verify it, unpack the X server out of it,
    return where."""
    if not offered():
        raise InstallError(
            "there is no build for this machine: the bundle is for Linux "
            "on x86-64 — install your distribution's Xvfb package"
        )
    if not URL:
        raise InstallError(
            "this build downloads no X server: it ships one in its own "
            "package, and reinstalling the package puts it back"
        )
    if fetch is None:
        from yvsai.core import fetching

        def fetch(url, on_hop):
            return fetching.download(
                url, on_hop=on_hop, max_bytes=PACKAGE_BYTES
            )

    try:
        blob = fetch(URL, on_hop)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise InstallError(
                f"{PACKAGE_FILE} is not published: nothing is at the "
                "npm address this version names"
            ) from None
        raise
    got = hashlib.sha256(blob).hexdigest()
    if got != PACKAGE_SHA256:
        raise InstallError(
            f"{PACKAGE_FILE}: sha256 {got[:12]}… is not the pinned "
            f"{PACKAGE_SHA256[:12]}…"
        )
    members = _from_package(blob)
    dest = paths.xserver_dir()
    tmp = dest.with_name(dest.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        tmp.mkdir(parents=True)
        for rel, data, runnable in members:
            at = tmp / rel
            if data is None:
                at.mkdir(parents=True, exist_ok=True)
                continue
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(data)
            at.chmod(0o755 if runnable else 0o644)
        have = {rel for rel, data, _ in members if data is not None}
        if (
            not all(p in have for p in _PROGRAMS)
            or "VERSION" not in have
            or not (tmp / _DATA).is_dir()
        ):
            raise InstallError(
                f"the X server in {PACKAGE_FILE} is not a whole bundle"
            )
        if dest.exists():
            shutil.rmtree(dest)
        tmp.replace(dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        # The first install makes `bin/`; a refused one leaves none.
        try:
            dest.parent.rmdir()
        except OSError:
            pass
    return dest

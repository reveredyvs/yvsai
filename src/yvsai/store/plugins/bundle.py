"""An MCP bundle inside a plugin's folder, unpacked where its server runs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath

from yvsai.store.skills import unprintable


class Refused(ValueError):
    """A bundle that is not unpacked; `str()` is why, in this program's words
    with the member's name scrubbed."""


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _members(z: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    out = []
    for info in z.infolist():
        name = info.filename
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode) if mode else 0
        if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
            raise Refused(
                "it holds a link or a device, which is never unpacked"
            )
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or unprintable(name)
            or ".." in PurePosixPath(name).parts
        ):
            raise Refused(
                "a file in it names a place outside its own folder, so "
                "none of it is unpacked"
            )
        out.append(info)
    return out


def _listing(folder: Path) -> dict[str, str] | None:
    """Every regular file under `folder` with its sha256, or None where
    anything else is there or it cannot be read."""
    out: dict[str, str] = {}
    try:
        for dirpath, dirnames, filenames in os.walk(folder):
            for d in dirnames:
                if os.path.islink(os.path.join(dirpath, d)):
                    return None
            for f in filenames:
                p = Path(dirpath) / f
                st = p.lstat()
                if not stat.S_ISREG(st.st_mode):
                    return None
                out[p.relative_to(folder).as_posix()] = _sha(p)
    except OSError:
        return None
    return out


def ensure(inst, plan, key: str) -> Path:
    """The folder `key`'s bundle is unpacked in, as its archive holds it:
    unpacked now where it is not, or where it no longer matches."""
    from yvsai.store.plugins import store

    b = (getattr(plan, "bundles", None) or {}).get(key)
    if not isinstance(b, dict):
        raise Refused(f"no bundle is named {key}")
    archive = Path(inst.path) / str(b.get("path", ""))
    try:
        real = archive.resolve()
        Path(inst.path).resolve()
    except OSError:
        raise Refused("its archive cannot be read") from None
    if Path(inst.path).resolve() not in real.parents:
        raise Refused("its archive is not inside the plugin's folder")
    top = store.data_dir(inst) / "mcpb"
    store._mkdirs(top)
    folder = top / str(b.get("dir", ""))
    kept = top / (folder.name + ".json")
    try:
        want = json.loads(kept.read_text())
    except (OSError, ValueError):
        want = None
    if (
        isinstance(want, dict)
        and want.get("sha256") == b.get("sha256")
        and folder.is_dir()
        and not folder.is_symlink()
        and _listing(folder) == want.get("files")
    ):
        return folder
    if _sha(real) != b.get("sha256"):
        raise Refused("its archive is not the one the plugin was read with")
    return _unpack(real, folder, kept, str(b.get("sha256")))


def _unpack(archive: Path, folder: Path, kept: Path, sha: str) -> Path:
    staging = folder.with_name(folder.name + f".{os.getpid()}.part")
    if staging.exists() or staging.is_symlink():
        _rm(staging)
    try:
        with zipfile.ZipFile(archive) as z:
            members = _members(z)
            staging.mkdir(mode=0o700)
            files: dict[str, str] = {}
            for info in members:
                dest = staging / info.filename
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                h = hashlib.sha256()
                with z.open(info) as src, open(dest, "xb") as out:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        h.update(chunk)
                        out.write(chunk)
                mode = (info.external_attr >> 16) & 0o777
                os.chmod(dest, 0o755 if mode & 0o111 else 0o644)
                files[info.filename.rstrip("/")] = h.hexdigest()
    except zipfile.BadZipFile:
        _rm(staging)
        raise Refused("its archive is not a zip") from None
    except (OSError, Refused):
        _rm(staging)
        raise
    if folder.exists() or folder.is_symlink():
        _rm(folder)
    os.replace(staging, folder)
    kept.write_text(json.dumps({"sha256": sha, "files": files}))
    return folder


def _rm(p: Path) -> None:
    if p.is_symlink() or p.is_file():
        p.unlink()
    elif p.exists():
        shutil.rmtree(p)

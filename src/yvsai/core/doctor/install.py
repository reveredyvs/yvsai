"""The install: this program, what its package carries, the last update, and
the helpers the machine is missing.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from yvsai.core.doctor import Finding

CODES = {
    "version": "which yvsai this is and how it was installed",
    "vendor-rg-missing": "the package's ripgrep is missing",
    "vendor-bwrap-missing": "the package's bubblewrap is missing",
    "vendor-llama-missing": "the package's llama-server is missing",
    "vendor-model-missing": "the package's embedding model is missing",
    "vendor-xserver-missing": "the package's X server is missing",
    "ripgrep-missing": "no ripgrep on a source checkout",
    "update-failed": "the last update did not install",
    "update-pending": "a newer version is installed and this copy is older",
    "node-missing": "no node, so npx MCP servers cannot start",
    "helper-missing": "a helper the machine lacks",
}

# How far back a failed update is still news.
UPDATE_DAYS = 7
# The log is read from its end; one attempt is a few hundred lines.
LOG_TAIL = 64 * 1024


def _f(level, text, code, **kw) -> Finding:
    return Finding("install", level, text, code=code, **kw)


def check(quick: bool, network: bool) -> list:
    out: list[Finding] = [_version()]
    out += _vendor()
    out += _update()
    out += _helpers(quick)
    return out


def _version() -> Finding:
    from yvsai import __version__, paths

    how = "a compiled build" if paths.is_compiled() else "a source checkout"
    return _f(
        "ok",
        f"yvsai {__version__}, {how}",
        "version",
        detail=str(paths.self_executable()),
    )


def _runs(p) -> bool:
    return p is not None and Path(p).is_file() and os.access(p, os.X_OK)


def _vendor() -> list:
    from yvsai import paths

    v = paths.vendor_dir()
    if v is None:
        if shutil.which("rg"):
            return []
        return [
            _f(
                "warn",
                "ripgrep is not installed, so searches use the slower "
                "built-in walk",
                "ripgrep-missing",
            )
        ]
    from yvsai.backend import embedder
    from yvsai.core.screen import bundle

    out = []
    pieces = (
        ("rg", v / "bin" / "rg", "ripgrep, which grep and glob use"),
        ("bwrap", v / "bin" / "bwrap", "bubblewrap, which builds the fence"),
        (
            "llama",
            paths.vendor_llama(),
            "the llama-server that runs the embedding model",
        ),
    )
    for key, p, what in pieces:
        if not _runs(p):
            out.append(_missing(key, what, v))
    if embedder.shipped() is None:
        out.append(_missing("model", "the embedding model", v))
    if bundle.offered() and bundle._whole(v / "xserver") is None:
        out.append(
            _missing("xserver", "the X server a private screen runs", v)
        )
    return out


def _missing(key: str, what: str, v: Path) -> Finding:
    return _f(
        "fail",
        f"the package is missing {what}",
        f"vendor-{key}-missing",
        detail=f"looked in {v}",
        route="update",
        fix="npm i -g yvsagent",
        bug=True,
    )


_HEAD = re.compile(r"^== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \S+@(\S+)$", re.M)
_NPM_ERR = re.compile(r"^npm (?:ERR!|error) ", re.M)


def _update() -> list:
    from yvsai import __version__, paths
    from yvsai.core import update

    out = []
    state = update._load(paths.update_file())
    got = str(state.get("installed") or "")
    if update.newer(got, __version__):
        out.append(
            _f(
                "warn",
                f"yvsai {got} is installed, and this copy is still "
                f"{__version__} until it is started again",
                "update-pending",
            )
        )
    log = paths.logs_dir() / "update.log"
    try:
        with open(log, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - LOG_TAIL))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return out
    heads = list(_HEAD.finditer(tail))
    if not heads:
        return out
    last = heads[-1]
    body = tail[last.end() :]
    version = last.group(2)
    try:
        at = time.mktime(time.strptime(last.group(1), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return out
    if time.time() - at > UPDATE_DAYS * 86400:
        return out
    if got == version or not _NPM_ERR.search(body):
        return out
    from yvsai.core.doctor._text import plain

    errs = [ln for ln in body.splitlines() if _NPM_ERR.match(ln)][:6]
    out.append(
        _f(
            "warn",
            f"the update to yvsai {_text_version(version)} did not install",
            "update-failed",
            detail="\n".join(plain(ln, 200) for ln in errs),
            route="update",
            fix="npm i -g yvsagent",
        )
    )
    return out


def _text_version(v: str) -> str:
    return v if re.fullmatch(r"\d+\.\d+\.\d+", v) else "a newer version"


_ELSEWHERE = {"userns", "linger"}
# What a quick run asks: a lookup on PATH and nothing that starts a program or
# round-trips the keyring.
_QUICK_KINDS = ("apt",)


def _helpers(quick: bool) -> list:
    from yvsai.core import deps

    needs = [n for n in deps.NEEDS if n.key not in _ELSEWHERE]
    if quick:
        needs = [n for n in needs if n.kind in _QUICK_KINDS and n.probes]
    out = []
    for n in deps.missing(needs=tuple(needs)):
        out.append(
            _f(
                "warn",
                f"{n.key} is not installed: {n.why}",
                "node-missing" if n.key == "node" else "helper-missing",
                route="program",
                fix="/deps install",
            )
        )
    return out

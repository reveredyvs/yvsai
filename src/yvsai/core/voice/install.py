"""Installing speech recognition: whatever is missing, in one line."""

from __future__ import annotations

import io
import json
import os
import platform
import shutil
import signal
import subprocess
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from yvsai import paths
from yvsai.core import fetching
from yvsai.core.voice import engines

PYTHON = "3.12"
EXCLUDE_NEWER = "2026-11-16T00:00:00Z"

UV_VERSION = "0.13.8"
_UV = f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}"
UV_PINS = {
    "x86_64": engines.Pinned(
        "uv-x86_64-unknown-linux-gnu.tar.gz",
        f"{_UV}/uv-x86_64-unknown-linux-gnu.tar.gz",
        16855069,
        "5acfd9177cfecf0bf87578f059728215ccc884388988f55f7a65041b57387d91",
    ),
    "aarch64": engines.Pinned(
        "uv-aarch64-unknown-linux-gnu.tar.gz",
        f"{_UV}/uv-aarch64-unknown-linux-gnu.tar.gz",
        16065638,
        "74f2f5c6024d397481db228db8fc25eed420db192243f88438c118e7e013e585",
    ),
}
UV_MB = 17

_MARK = ".yvsai-voice.json"

# Hosts a download may hop to: Hugging Face and its CDN for a model, GitHub and
# its asset host for uv.
_HOSTS = ("huggingface.co", "hf.co", "github.com")
_SUFFIXES = (".hf.co", ".huggingface.co", ".githubusercontent.com")


class InstallError(Exception):
    """Said to the user as it is: what failed and why."""


@dataclass(frozen=True)
class Need:
    what: str  # "uv", "environment" or "model"
    mb: int


def env_python() -> Path:
    return paths.voice_env_dir() / "bin" / "python"


def _engine(engine) -> engines.Engine:
    e = engine if isinstance(engine, engines.Engine) else engines.get(engine)
    if e is None:
        raise InstallError(f"there is no speech engine called {engine!r}")
    return e


def _lang(e: engines.Engine, lang: str) -> str:
    lang = (lang or "en").strip().lower()
    if e.per_language and lang not in e.languages:
        raise InstallError(
            f"{e.title} has no model for {lang!r}; it hears "
            + ", ".join(e.languages.values())
        )
    return lang


# What is here already.


def _uv_places() -> list:
    return [
        Path(paths.home_dir()) / ".local" / "bin" / "uv",
        paths.voice_dir() / "bin" / "uv",
    ]


def find_uv(which=shutil.which) -> str | None:
    got = which("uv")
    if got:
        return got
    for p in _uv_places():
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _env_packages() -> set:
    try:
        data = json.loads((paths.voice_env_dir() / _MARK).read_text())
        return set(data.get("packages") or [])
    except (OSError, ValueError, AttributeError):
        return set()


def _env_ready(e: engines.Engine) -> bool:
    return env_python().exists() and set(e.packages) <= _env_packages()


def _lang_mark(e: engines.Engine, lang: str) -> Path:
    return paths.voice_models_dir() / e.name / f".ready-{lang}"


def _model_ready(e: engines.Engine, lang: str) -> bool:
    if e.per_language:
        return _lang_mark(e, lang).exists()
    for f in e.files:
        p = paths.voice_models_dir() / f.name
        try:
            if p.stat().st_size != f.size:
                return False
        except OSError:
            return False
    return True


def missing(engine, lang: str = "en", which=shutil.which) -> list[Need]:
    """What `install()` would do, in its order, with roughly how many megabytes
    each costs."""
    e = _engine(engine)
    lang = _lang(e, lang)
    out: list[Need] = []
    if not _env_ready(e):
        if find_uv(which) is None:
            out.append(Need("uv", UV_MB))
        out.append(Need("environment", e.runtime_mb))
    if not _model_ready(e, lang):
        out.append(Need("model", e.model_mb))
    return out


def installed(engine, lang: str = "en") -> bool:
    """Ready to transcribe: the environment holds the engine's packages and its
    model is here. uv is not needed once that is so."""
    try:
        e = _engine(engine)
        lang = _lang(e, lang)
    except InstallError:
        return False
    return _env_ready(e) and _model_ready(e, lang)


# Doing it.

_current: dict = {}
_stopping = threading.Event()
_lock = threading.Lock()


def abort() -> None:
    """Esc: stop the command running, from another thread."""
    _stopping.set()
    with _lock:
        p = _current.get("proc")
    if p is not None and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass


def resume() -> None:
    _stopping.clear()


def _run(argv, env=None, on_line=None) -> None:
    """A command in a group of its own, its output read a line at a time; the
    last lines are the error when it fails."""
    if _stopping.is_set():
        raise fetching.Stopped("stopped")
    full = dict(os.environ)
    full.update(env or {})
    p = subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=full,
        start_new_session=True,
        text=True,
        errors="replace",
    )
    with _lock:
        _current["proc"] = p
    tail: list = []
    try:
        assert p.stdout is not None
        for line in p.stdout:
            line = line.rstrip("\n")
            tail = (tail + [line])[-8:]
            if on_line is not None:
                on_line(line)
        code = p.wait()
    finally:
        with _lock:
            _current.pop("proc", None)
    if _stopping.is_set():
        raise fetching.Stopped("stopped")
    if code != 0:
        said = "\n".join(t for t in tail if t.strip())
        raise InstallError(
            f"{Path(argv[0]).name} {argv[1] if len(argv) > 1 else ''} "
            f"failed (exit {code})" + (f":\n{said}" if said else "")
        )


def our_host(url: str) -> bool:
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and (host in _HOSTS or host.endswith(_SUFFIXES))


def hop(url: str) -> bool:
    """Whether a download may go to `url`: https, the hosts above, and a public
    address (`public_hop`, which asks the resolver)."""
    from yvsai.store.skill_install import public_hop

    return our_host(url) and public_hop(url)


def _fetch(url, dest, sha256, size, on_progress=None) -> None:
    from yvsai.backend import hub

    fetching.download_to_file(
        url,
        Path(dest),
        sha256=sha256,
        max_bytes=size,
        on_hop=hop,
        timeout=30,
        extra_headers=hub.headers_for(None),
        on_progress=on_progress,
    )


def _uv_pin() -> engines.Pinned:
    pin = UV_PINS.get(platform.machine().lower())
    if pin is None:
        raise InstallError(
            f"no uv is pinned for this machine ({platform.machine()}); "
            "install uv (https://docs.astral.sh/uv/) and try again"
        )
    return pin


def _get_uv(fetch, say) -> str:
    """The pinned release, its `uv` program alone, never a link."""
    pin = _uv_pin()
    bin_dir = paths.voice_dir() / "bin"
    tar_path = bin_dir / pin.name
    say("uv", 0, pin.size)
    fetch(
        pin.url,
        tar_path,
        pin.sha256,
        pin.size,
        lambda n: say("uv", n, pin.size),
    )
    try:
        data = tar_path.read_bytes()
    finally:
        tar_path.unlink(missing_ok=True)
    body = None
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for m in t.getmembers():
            if Path(m.name).name != "uv":
                continue
            if not m.isreg():
                raise InstallError("the uv release holds no uv program")
            f = t.extractfile(m)
            body = f.read() if f is not None else None
    if not body:
        raise InstallError("the uv release holds no uv program")
    dest = bin_dir / "uv"
    part = bin_dir / "uv.part"
    part.write_bytes(body)
    part.chmod(0o755)
    part.replace(dest)
    return str(dest)


def _uv_env() -> dict:
    v = paths.voice_dir()
    return {
        # A Python uv fetches lives here, not in the user's own uv
        # folder, so removing ~/.yvsai/voice removes all of it.
        "UV_PYTHON_INSTALL_DIR": str(v / "python"),
        "UV_NO_CONFIG": "1",
    }


def _make_env(uv: str, e: engines.Engine, run, say) -> None:
    env_dir = paths.voice_env_dir()
    if not env_python().exists():
        say("environment", 0, None)
        stage = env_dir.with_name(env_dir.name + ".part")
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(env_dir, ignore_errors=True)
        try:
            run(
                [
                    uv,
                    "venv",
                    "--python",
                    PYTHON,
                    "--python-preference",
                    "managed",
                    str(stage),
                ],
                env=_uv_env(),
            )
            stage.replace(env_dir)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    have = _env_packages()
    want = sorted(have | set(e.packages))
    say("environment", 0, None)
    run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(env_python()),
            "--no-cache",
            "--exclude-newer",
            EXCLUDE_NEWER,
            *want,
        ],
        env=_uv_env(),
    )
    (env_dir / _MARK).write_text(json.dumps({"packages": want}) + "\n")


# Run by the environment's Python to fetch one language's model through the
# engine's own package, its progress a line at a time.
_LANG_MODEL = """\
import sys
from pathlib import Path
from moonshine_voice import ModelArch, get_model_for_language

def say(fraction, *_):
    print(f"PROGRESS {float(fraction):.3f}", flush=True)

get_model_for_language(
    sys.argv[2],
    ModelArch.MEDIUM_STREAMING,
    cache_root=Path(sys.argv[1]),
    on_progress=say,
)
"""


def _get_model(e: engines.Engine, lang: str, run, fetch, say) -> None:
    models = paths.voice_models_dir()
    if e.per_language:
        root = models / e.name
        root.mkdir(parents=True, exist_ok=True)

        def line(s: str) -> None:
            if s.startswith("PROGRESS "):
                try:
                    say("model", float(s.split()[1]), 1.0)
                except ValueError:
                    pass

        say("model", 0, 1.0)
        run(
            [str(env_python()), "-I", "-c", _LANG_MODEL, str(root), lang],
            on_line=line,
        )
        _lang_mark(e, lang).write_text("")
        return
    want = [f for f in e.files if not _model_ready_file(models / f.name, f)]
    total = sum(f.size for f in want)
    done = 0
    for f in want:
        base = done
        fetch(
            f.url,
            models / f.name,
            f.sha256,
            f.size,
            lambda n, b=base: say("model", b + n, total),
        )
        done += f.size


def _model_ready_file(p: Path, f: engines.Pinned) -> bool:
    try:
        return p.stat().st_size == f.size
    except OSError:
        return False


def _room(needs: list[Need]) -> None:
    want = sum(n.mb for n in needs) * 2 * (1 << 20)
    where = paths.voice_dir()
    where.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(where).free
    if free < want:
        raise InstallError(
            f"not enough free disk space: about {want >> 20} MB is needed "
            f"and {free >> 20} MB is free"
        )


def install(
    engine,
    lang: str = "en",
    on_progress=None,
    *,
    which=shutil.which,
    run=None,
    fetch=None,
) -> None:
    """Install whatever `missing()` lists."""
    e = _engine(engine)
    lang = _lang(e, lang)
    run = run or _run
    fetch = fetch or _fetch

    def say(what, done, total):
        if on_progress is not None:
            on_progress(what, done, total)

    needs = missing(e, lang, which)
    if not needs:
        return
    _room(needs)
    if not _env_ready(e):
        uv = find_uv(which) or _get_uv(fetch, say)
        _make_env(uv, e, run, say)
    if not _model_ready(e, lang):
        _get_model(e, lang, run, fetch, say)

"""Llama-server lifecycle."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Callable

from yvsai.core import owners
from yvsai.core import reasoning
from yvsai.backend import models as models_mod
from yvsai.backend import ports
from yvsai import paths
from yvsai.core.params import ALL, SERVER

# Conventional places, checked after YVSAI_LLAMA_SERVER and before PATH.
_FALLBACK_BINS = [
    Path("/usr/local/bin/llama-server"),
    Path.home() / "llama.cpp/build/bin/llama-server",
]


LLAMA_BUILD = "b12631"
_B = f"llama-{LLAMA_BUILD}-bin"
LLAMA_ASSETS: dict[str, tuple[str, str]] = {
    "cuda-13": (
        f"{_B}-ubuntu-cuda-13.5-x64.tar.gz",
        "6528abbf5bc5754d838559b1563d59afa63cb5c0f46bfccde5c776d23162d66a",
    ),
    "cuda-13-arm64": (
        f"{_B}-ubuntu-cuda-13.5-arm64.tar.gz",
        "0596eaa1a303cdf966aaa4a2c10141ee67bc26aeb47034b0069426f2d660cf09",
    ),
    "cuda-12": (
        f"{_B}-ubuntu-cuda-12.8-x64.tar.gz",
        "7d5cbac777defa888ed81bd7095da5d8eff780538254faed50ab4303eeaa7408",
    ),
    "rocm": (
        f"{_B}-ubuntu-rocm-10.0-x64.tar.gz",
        "83989624e67e6e376ddd1e65addb36cc77613278fe45c784a3befca5854bd673",
    ),
    "vulkan": (
        f"{_B}-ubuntu-vulkan-x64.tar.gz",
        "ddaa5ca038cafffd4a858488a2ca6e2b703077e4cfa55b4d3f96f8a5590afa51",
    ),
    "vulkan-arm64": (
        f"{_B}-ubuntu-vulkan-arm64.tar.gz",
        "744ddc8bf67f0824bfdcb43e1f764b5c97a2054b49f650438cc41c946b8a1e20",
    ),
    "cpu": (
        f"{_B}-ubuntu-x64.tar.gz",
        "26fbc713d49bea58c826160f3ce0e75bff1d8df8df544823fd40ff329db6155e",
    ),
    "cpu-arm64": (
        f"{_B}-ubuntu-arm64.tar.gz",
        "77624686b423bf71ff813b46f9df57998c597e98f84818d5e355e7ebb4530f44",
    ),
}
LLAMA_SIZES: dict[str, int] = {
    "cuda-13": 224448747,
    "cuda-13-arm64": 219359745,
    "cuda-12": 220074287,
    "rocm": 275499155,
    "vulkan": 36909311,
    "vulkan-arm64": 29867386,
    "cpu": 23225891,
    "cpu-arm64": 18750385,
}
# The CUDA runtime each CUDA build needs where only the driver is installed
LLAMA_RUNTIMES: dict[str, tuple[str, str, int]] = {
    "cuda-13": (
        f"cudart-{_B}-ubuntu-cuda-13.5-x64.tar.gz",
        "f044062a544a2e43baccf63f2cb8e97765abf6c896cd08763b2e5abcb58cca17",
        444078749,
    ),
    "cuda-13-arm64": (
        f"cudart-{_B}-ubuntu-cuda-13.5-arm64.tar.gz",
        "7c852c7ba057b3aaab10e325dda912ba09b50679ed51241d7d5527bee247f162",
        559872707,
    ),
    "cuda-12": (
        f"cudart-{_B}-ubuntu-cuda-12.8-x64.tar.gz",
        "5e921d59295bc67642055b73d348a6c488e375a910185523bf89fca9fb795cc6",
        594376039,
    ),
}


def build_bytes(flavour: str) -> int:
    """What a build downloads, runtime included."""
    rt = LLAMA_RUNTIMES.get(flavour)
    return LLAMA_SIZES.get(flavour, 0) + (rt[2] if rt else 0)


def needs_runtime_update(text: str) -> bool:
    """Whether a load failure names an architecture this runtime lacks."""
    return "unknown model architecture:" in (text or "").lower()


def needs_model_update(text: str) -> bool:
    """Whether the runtime found an old Inkling tensor layout."""
    low = (text or "").lower()
    return (
        "check_tensor_dims" in low
        and "tensor 'blk.24.attn_q.weight' not found" in low
    )


def needs_cpu_retry(text: str) -> bool:
    low = (text or "").lower()
    return "outofdevicememory" in low or "out of device memory" in low


def is_inkling(model: models_mod.Model) -> bool:
    from yvsai.backend.gguf import read_metadata

    meta = read_metadata(model.path)
    return str(meta.get("general.architecture", "")).lower() in {
        "inkling2",
        "inkling2_loop",
    }


INKLING_MAINLINE_URL = (
    "https://huggingface.co/unsloth/Inkling-2-Mini-GGUF/resolve/main/"
    "Mainline_Support/Inkling-2-Mini-UD-IQ1_M.gguf_file"
)
INKLING_MAINLINE_FILE = "Inkling-2-Mini-UD-IQ1_M.gguf"
INKLING_MAINLINE_SIZE = 8_024_442_304
INKLING_MAINLINE_SHA256 = (
    "af7b45e1c0097fb2602d4c69abf72a009cad78e54201da2265853f5ef11a514a"
)
_LLAMA_RELEASES = "https://github.com/ggml-org/llama.cpp/releases/download"

KEEP_PIDS: set[int] = set()


def is_embedder(cmdline: str) -> bool:
    """Whether a llama-server command line is an embedding server's."""
    return "--embeddings" in (cmdline or "").split()


def _llama_pids() -> list[int]:
    r = subprocess.run(
        ["pgrep", "-x", "llama-server"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return [int(x) for x in r.stdout.split()]


def _cmdline(pid: int) -> str:
    """The process's command line off /proc, "" when it cannot be read so the
    caller sees a chat server and kills it as before."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


_ICD_DIRS = [
    Path("/usr/share/vulkan/icd.d"),
    Path("/etc/vulkan/icd.d"),
    Path.home() / ".local/share/vulkan/icd.d",
]


class InstallError(RuntimeError):
    """A download that must not be trusted: wrong hash, no server inside, or a
    member path that leaves the directory."""


def llama_url(flavour: str) -> str:
    name, _sha = LLAMA_ASSETS[flavour]
    return f"{_LLAMA_RELEASES}/{LLAMA_BUILD}/{name}"


def pick_flavour(icd_dirs=None, which=None) -> str:
    """Vulkan when a Vulkan driver is visible, CPU otherwise."""
    which = which or shutil.which
    for d in icd_dirs if icd_dirs is not None else _ICD_DIRS:
        try:
            if any(p.suffix == ".json" for p in d.iterdir()):
                return "vulkan"
        except OSError:
            continue
    return "vulkan" if which("vulkaninfo") else "cpu"


def installed_binary() -> Path | None:
    p = paths.llama_dir() / "bin" / "llama-server"
    return p if p.exists() else None


def installed_build() -> str | None:
    try:
        return paths.llama_dir().joinpath("BUILD").read_text().split()[0]
    except (OSError, IndexError):
        return None


def installed_flavour() -> str:
    try:
        words = paths.llama_dir().joinpath("BUILD").read_text().split()
    except OSError:
        return ""
    return words[1] if len(words) > 1 and words[1] in LLAMA_ASSETS else ""


def ensure_current_runtime(flavour=None, fetch=None, on_hop=None) -> Path:
    """Return the pinned private runtime, installing it when it is stale."""
    exe = installed_binary()
    if exe is not None and installed_build() == LLAMA_BUILD:
        return exe
    flavour = flavour or installed_flavour() or pick_flavour()
    return install_llama(flavour, fetch=fetch, on_hop=on_hop)


def inkling_mainline_path() -> Path:
    return paths.llama_dir() / "models" / INKLING_MAINLINE_FILE


def install_inkling_mainline(fetch_to_file=None, on_hop=None) -> Path:
    """Download the verified mainline Inkling file without touching the old
    one."""

    dest = inkling_mainline_path()
    marker = dest.with_name(dest.name + ".sha256")
    if dest.exists() and dest.stat().st_size == INKLING_MAINLINE_SIZE:
        try:
            import hashlib

            digest = hashlib.sha256()
            with dest.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            if (
                digest.hexdigest() == INKLING_MAINLINE_SHA256
                and marker.read_text().strip() == INKLING_MAINLINE_SHA256
            ):
                return dest
            dest.unlink()
            marker.unlink(missing_ok=True)
        except OSError:
            pass
    if shutil.disk_usage(paths.home()).free < INKLING_MAINLINE_SIZE:
        raise InstallError(
            f"not enough free disk space for {INKLING_MAINLINE_FILE} "
            f"({INKLING_MAINLINE_SIZE / (1024**3):.1f} GiB)"
        )
    from yvsai.core import fetching

    fetch_to_file = fetch_to_file or fetching.download_to_file
    got_size = fetch_to_file(
        INKLING_MAINLINE_URL,
        dest,
        sha256=INKLING_MAINLINE_SHA256,
        max_bytes=INKLING_MAINLINE_SIZE,
        on_hop=on_hop,
    )
    if got_size != INKLING_MAINLINE_SIZE:
        dest.unlink(missing_ok=True)
        raise InstallError(
            f"{INKLING_MAINLINE_FILE}: got {got_size} bytes, "
            f"expected {INKLING_MAINLINE_SIZE}"
        )
    marker.write_text(INKLING_MAINLINE_SHA256 + "\n")
    return dest


def install_llama(
    flavour: str, fetch=None, on_hop=None, prove=None, on_progress=None
) -> Path:
    """Download the pinned build, verify it, unpack it, return the server."""
    name, want = LLAMA_ASSETS[flavour]
    runtime = LLAMA_RUNTIMES.get(flavour)
    need = 3 * build_bytes(flavour)
    try:
        free = shutil.disk_usage(paths.home()).free
    except OSError:
        free = need
    if free < need:
        raise InstallError(
            f"not enough free disk space for llama.cpp {LLAMA_BUILD} "
            f"({flavour}): it wants about {need / 1024**3:.1f} GiB while it "
            f"unpacks, and {free / 1024**3:.1f} GiB is free"
        )
    dest = paths.llama_dir()
    tmp = dest.with_name(dest.name + ".tmp")
    stage = dest.with_name(dest.name + ".download")
    for d in (tmp, stage):
        if d.exists():
            shutil.rmtree(d)
    tmp.mkdir(parents=True)
    stage.mkdir(parents=True)
    whole = build_bytes(flavour)
    got = [0]

    def told(base):
        if on_progress is None:
            return None
        return lambda n: on_progress(base + n, whole)

    try:
        size = LLAMA_SIZES.get(flavour, 0)
        archive = _fetch_archive(
            name, want, size, stage, fetch, on_hop, told(0)
        )
        got[0] = size
        found = _unpack(archive, name, tmp.resolve(), "llama-server")
        binroot = found.parent
        (tmp / "bin").mkdir(exist_ok=True)
        for p in list(binroot.iterdir()):
            shutil.move(str(p), str(tmp / "bin" / p.name))
        if runtime is not None:
            rname, rsha, rsize = runtime
            rt = _fetch_archive(
                rname, rsha, rsize, stage, fetch, on_hop, told(got[0])
            )
            rroot = tmp / "runtime"
            rroot.mkdir()
            _unpack(rt, rname, rroot.resolve(), None)
            for f in rroot.rglob("*"):
                if f.is_file() or f.is_symlink():
                    shutil.move(str(f), str(tmp / "bin" / f.name))
            shutil.rmtree(rroot, ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    exe = tmp / "bin" / "llama-server"
    exe.chmod(exe.stat().st_mode | 0o755)
    if prove is not None and not prove(exe)[0]:
        shutil.rmtree(tmp, ignore_errors=True)
        raise InstallError(
            f"llama.cpp {LLAMA_BUILD} {flavour} did not run on this machine"
        )
    _swap_build(tmp, dest)
    (dest / "BUILD").write_text(f"{LLAMA_BUILD} {flavour}\n")
    return dest / "bin" / "llama-server"


def _fetch_archive(
    name, want, size, stage, fetch, on_hop, on_progress=None
) -> Path:
    """One pinned archive on disk under `stage`, its hash checked."""
    import hashlib

    from yvsai.core import fetching

    url = f"{_LLAMA_RELEASES}/{LLAMA_BUILD}/{name}"
    out = stage / name
    if fetch is not None:
        blob = fetch(url, on_hop)
        got = hashlib.sha256(blob).hexdigest()
        if got != want:
            raise InstallError(
                f"{name}: sha256 {got[:12]}… is not the pinned {want[:12]}…"
            )
        out.write_bytes(blob)
        return out
    try:
        fetching.download_to_file(
            url,
            out,
            sha256=want,
            max_bytes=size or (1 << 31),
            on_hop=on_hop,
            on_progress=on_progress,
        )
    except OSError as e:
        if "sha256" in str(e):
            raise InstallError(f"{name}: not the pinned file ({e})") from e
        raise
    return out


def _unpack(archive: Path, name: str, root: Path, server: str | None):
    import tarfile

    found = None
    with tarfile.open(archive, mode="r:gz") as tf:
        for m in tf.getmembers():
            target = (root / m.name).resolve()
            if root not in target.parents and target != root:
                raise InstallError(
                    f"{name}: member {m.name!r} leaves the directory"
                )
            if m.issym():
                # Ten of b10809's sixty-one members: every
                # `libX.so.0` is a link to `libX.so.0.N.M`
                where = (root / m.name).parent / m.linkname
                if root not in where.resolve().parents:
                    raise InstallError(
                        f"{name}: link {m.name!r} points outside"
                    )
            elif not (m.isfile() or m.isdir()):
                continue
            tf.extract(m, root)
            if server and m.isfile() and Path(m.name).name == server:
                found = target
    if server and found is None:
        raise InstallError(f"{name}: no {server} inside")
    return found


# What lives in the llama folder and is not the build. Never part of a tarball.
KEPT = ("models",)


def _swap_build(tmp: Path, dest: Path) -> None:
    """Put the unpacked build at `dest`, keeping what is not the build."""
    if not dest.exists():
        tmp.rename(dest)
        return
    for p in list(dest.iterdir()):
        if p.name in KEPT:
            continue
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
    for p in list(tmp.iterdir()):
        if p.name in KEPT and (dest / p.name).exists():
            continue
        p.rename(dest / p.name)
    shutil.rmtree(tmp, ignore_errors=True)


def find_binary() -> Path | None:
    # An explicit override wins over discovery: point it at a custom build,
    # or set it empty to declare there is no local server at all
    override = os.environ.get("YVSAI_LLAMA_SERVER")
    if override is not None:
        p = Path(override)
        return p if override and p.exists() else None
    for p in _FALLBACK_BINS:
        if p.exists():
            return p
    found = shutil.which("llama-server")
    if found:
        return Path(found)
    # Last: what /server install put under the home.
    return installed_binary()


def build_env() -> dict[str, str]:
    """The server's environment."""
    env = dict(os.environ)
    extra = os.environ.get("YVSAI_LLAMA_LD_PATH", "").strip()
    if extra:
        prev = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = f"{extra}:{prev}" if prev else extra
    return env


def cuda_ok() -> tuple[bool, str]:
    """Check the CUDA backend will actually load, before we blame the model."""
    exe = find_binary()
    if exe is None:
        return True, "no local server"
    so = exe.parent / "libggml-cuda.so"
    if not so.exists():
        return True, "no CUDA backend in this build (CPU only)"
    try:
        r = subprocess.run(
            ["ldd", str(so)],
            capture_output=True,
            text=True,
            env=build_env(),
            timeout=30,
        )
        missing = [
            l.split()[0] for l in r.stdout.splitlines() if "not found" in l
        ]
        if missing:
            return False, f"unresolved CUDA libs: {', '.join(missing[:3])}"
        return True, "CUDA backend resolves"
    except Exception as e:  # noqa: BLE001
        return True, f"could not verify ({e})"


def vram_used_mib() -> int | None:
    try:
        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return int(r.stdout.strip().splitlines()[0])
    except Exception:  # noqa: BLE001
        return None


def cpu_temp_c() -> float | None:
    try:
        r = subprocess.run(
            ["sensors"], capture_output=True, text=True, timeout=15
        )
        for line in r.stdout.splitlines():
            if "Package id 0" in line:
                for tok in line.split():
                    if tok.startswith("+") and tok.endswith("C"):
                        return float(tok[1:-2])
    except Exception:  # noqa: BLE001
        pass
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        try:
            return int(zone.read_text().strip()) / 1000.0
        except Exception:  # noqa: BLE001
            continue
    return None


# What the server says when it throws a flag away, and which flag it means.
DISCARD_SIGNS = {
    "cache_reuse is not supported by this context": "--cache-reuse",
}


def discarded_flags(text: str) -> list[str]:
    low = text.lower()
    return sorted(
        {flag for sign, flag in DISCARD_SIGNS.items() if sign in low}
    )


def _quirks() -> dict[str, list[str]]:
    try:
        data = json.loads(paths.server_quirks_file().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def refused_flags(model_name: str) -> list[str]:
    """Flags this model's server has already refused once."""
    got = _quirks().get(model_name)
    return [str(f) for f in got] if isinstance(got, list) else []


def note_refused(model_name: str, flags: list[str]) -> list[str]:
    """Record flags the server threw away."""
    data = _quirks()
    had = set(refused_flags(model_name))
    fresh = [f for f in flags if f not in had]
    if not fresh:
        return []
    data[model_name] = sorted(had | set(flags))
    try:
        f = paths.server_quirks_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, indent=2, sort_keys=True))
    except OSError:
        pass
    return fresh


def build_argv(
    model: models_mod.Model,
    s: dict[str, Any],
    binary: Path | None = None,
    force_cpu: bool = False,
) -> list[str]:
    """Turn the settings dict into a llama-server command line."""
    argv: list[str] = [
        str(binary or find_binary()),
        "-m",
        str(model.path),
        "--host",
        "127.0.0.1",
        "--alias",
        model.name,
    ]

    refused = set(refused_flags(model.name))
    strategy = str(s.get("offload_strategy", "adaptive")).lower()
    if strategy not in {"adaptive", "manual", "cpu"}:
        strategy = "adaptive"
    ctxw = int(s.get("ctxw") or 0)

    for p in ALL.values():
        if p.kind != SERVER or p.flag is None or p.flag in refused:
            continue
        if strategy != "manual" and p.name in {"n_gpu_layers", "n_cpu_moe"}:
            continue
        val = ctxw if p.name == "ctx" and ctxw else s.get(p.name, p.default)
        if p.name in ("draft_model", "mmproj") and not val:
            continue
        if p.type is bool:
            if val:
                argv.append(p.flag)
        else:
            argv += [p.flag, str(val)]

    # What the model's own launch line carries that no parameter here names
    # (`backend/modelflags.py`), as written.
    from yvsai.backend import modelflags

    argv += modelflags.extra_args(s, refused)

    # --jinja is required for reasoning flags and tool calling to work.
    argv.append("--jinja")
    # Some chat templates only honour thinking through template kwargs, so
    # set both: the flag for servers that read it, the kwarg for templates.
    if reasoning.normalize(s.get("think", "none")) == "none":
        argv += ["--chat-template-kwargs", '{"enable_thinking":false}']
    if strategy == "adaptive":
        argv += ["--fit", "on", "--fit-ctx", "512"]
    if strategy == "cpu" or force_cpu:
        argv += ["--device", "none"]
    return argv


def _terminate_pid(pid: int) -> bool:
    """Stop a server this process did not spawn, by pid."""
    import signal as _signal

    try:
        os.kill(pid, _signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    for _ in range(30):
        time.sleep(0.5)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return True
    try:
        os.kill(pid, _signal.SIGKILL)
    except OSError:
        pass
    return True


@dataclass
class ServerState:
    running: bool = False
    model: models_mod.Model | None = None
    port: int = 8080
    pid: int | None = None
    settings: dict[str, Any] | None = None
    last_error: str = ""
    config_note: str = ""  # e.g. "fell back: n_cpu_moe 39 -> 40"
    loaded_model: models_mod.Model | None = None
    binary: Path | None = None
    port_note: str = ""
    port_holder: str = ""  # "python3 server.py (pid 3052072) · /path"
    # Flags this server threw away at load.
    discarded: list[str] = field(default_factory=list)


def stop_message(stopped: bool, still_up: bool) -> str:
    """What to say after a stop attempt."""
    if stopped:
        return "server stopped, VRAM released"
    if still_up:
        return (
            "a local server is still running and holding VRAM — it was not "
            "started here, so it was left alone · /server kill to free it"
        )
    return "no local server was running"


class ServerManager:
    """Owns at most one llama-server child process."""

    def __init__(self, log: Callable[[str], None] | None = None):
        self.proc: subprocess.Popen | None = None
        self.state = ServerState()
        self._log = log or (lambda m: None)
        self.logfile = paths.server_log()
        self.logfile.parent.mkdir(parents=True, exist_ok=True)

    # -- helpers ----------------------------------------------------------

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.state.port}"

    def health(self, timeout: float = 3.0) -> bool:
        try:
            with urllib.request.urlopen(
                f"{self.base_url()}/health", timeout=timeout
            ) as r:
                return b'"ok"' in r.read(256)
        except Exception:  # noqa: BLE001
            return False

    def resource(self) -> str:
        """The name this server is known by in the ownership registry."""
        return f"llama-{self.state.port}"

    def is_model_server(self, timeout: float = 3.0) -> bool:
        """Does whatever is on this port answer like a model server?"""
        for path, key in (("/v1/models", "data"), ("/props", "model_path")):
            try:
                with urllib.request.urlopen(
                    f"{self.base_url()}{path}", timeout=timeout
                ) as r:
                    body = json.loads(r.read(65536))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(body, dict) and body.get(key):
                return True
        return False

    def adopt_running(self, port: int = 8080) -> bool:
        """If a server is already up on this port, use it instead of starting
        one."""
        self.state.port = port
        if self.health() or self.is_model_server():
            self.state.running = True
            self.state.config_note = "adopted an already-running server"
            owners.claim(self.resource(), resource_pid=None, mine=False)
            return True
        return False

    def resolve_port(self, want: int) -> int:
        """The port to actually launch on, and a note if it moved."""
        if not ports.taken(want):
            return want
        got = ports.next_free(want)
        who = ports.holder(want)
        self.state.port_holder = str(who) if who else ""
        self.state.port_note = (
            f"port {want} is in use — started on {got} instead"
            if got != want
            else f"port {want} is in use, and so is every port to {want + 9}"
        )
        self._log(
            self.state.port_note
            + (f" — held by {self.state.port_holder}" if who else "")
        )
        return got

    def _wait_vram_free(
        self, below_mib: int = 400, timeout_s: int = 90
    ) -> None:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            u = vram_used_mib()
            if u is None or u < below_mib:
                return
            time.sleep(2)

    def stop(self, wait_vram: bool = True) -> bool:
        """Stop the server this process started."""
        # Ask the registry first.
        verdict = owners.release(self.resource())
        if verdict in (owners.STILL_IN_USE, owners.ADOPTED):
            self.proc = None
            self.state.running = False
            self.state.pid = None
            return False

        owned = bool(self.proc and self.proc.poll() is None)
        if not owned and verdict == owners.STOP:
            inherited = owners.resource_pid(self.resource())
            if inherited and inherited != self.state.pid:
                owned = _terminate_pid(inherited)
        if owned:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        self.proc = None
        self.state.running = False
        self.state.pid = None
        if owned and wait_vram:
            self._wait_vram_free()
        return owned

    def kill_orphans(self, pids=None, cmdline=None, kill=None) -> int:
        """Kill llama-server processes we do not own (they hold VRAM hostage)."""
        pids = pids or _llama_pids
        cmdline = cmdline or _cmdline
        kill = kill or (lambda pid: os.kill(pid, signal.SIGKILL))
        try:
            found = list(pids())
        except Exception:  # noqa: BLE001
            return 0
        mine = self.proc.pid if self.proc else -1
        n = 0
        for pid in found:
            if pid == mine or pid in KEEP_PIDS:
                continue
            if is_embedder(cmdline(pid)):
                continue
            try:
                kill(pid)
                n += 1
            except OSError:
                pass
        if n:
            self._wait_vram_free()
        return n

    # -- start ------------------------------------------------------------

    def start(
        self,
        model: models_mod.Model,
        settings: dict[str, Any],
        allow_fallback: bool = True,
        boot_timeout_s: int = 420,
    ) -> bool:
        """Start a server, walking the fallback chain if the config will not
        fit."""
        self.stop()
        self.kill_orphans()

        chain = models_mod.FALLBACKS if allow_fallback else [{}]
        base = dict(settings)
        binary = find_binary()
        self.state.loaded_model = None
        self.state.last_error = ""

        want = int(base.get("port", 8080))
        self.state.port_note = self.state.port_holder = ""
        port = self.resolve_port(want)

        attempt_model = model
        runtime_updated = False
        model_updated = False
        force_cpu = False
        i = 0
        while i < len(chain):
            step = chain[i]
            attempt = models_mod.apply_fallback(base, step)
            self.state.port = port
            # The launch line gets the resolved port. A walked 8081
            # written to settings.json is a port that never walks
            # back.
            argv = build_argv(
                attempt_model,
                dict(attempt, port=port),
                binary=binary,
                force_cpu=force_cpu,
            )

            with open(self.logfile, "a") as fh:
                fh.write(
                    f"\n=== {time.strftime('%H:%M:%S')} attempt {i}: "
                    f"{' '.join(argv)}\n"
                )
                fh.flush()
                try:
                    self.proc = subprocess.Popen(
                        argv,
                        stdout=fh,
                        stderr=subprocess.STDOUT,
                        env=build_env(),
                        start_new_session=True,
                    )
                except FileNotFoundError:
                    self.state.last_error = (
                        f"llama-server not found at {find_binary()}"
                    )
                    return False

            from yvsai.core import trace

            trace.event(
                "server_start",
                attempt=i,
                model=attempt_model.name,
                argv=" ".join(argv)[:400],
            )
            if self._await_health(boot_timeout_s):
                self.state.discarded = discarded_flags(self._tail_log())
                for flag in note_refused(
                    attempt_model.name, self.state.discarded
                ):
                    self._log(
                        f"{flag} was discarded by the server for "
                        f"{attempt_model.name} — not asking again"
                    )
                self.state.running = True
                self.state.model = attempt_model
                self.state.loaded_model = attempt_model
                self.state.settings = attempt
                self.state.binary = binary
                self.state.last_error = ""
                self.state.pid = self.proc.pid
                self.state.config_note = (
                    "" if i == 0 else f"fell back {i} step(s) to fit VRAM"
                )
                owners.claim(
                    self.resource(), resource_pid=self.proc.pid, mine=True
                )
                return True

            failure_log = self._tail_log()
            self.state.last_error = self._tail_error()
            self.stop()
            if is_inkling(attempt_model) and (
                (
                    not model_updated
                    and (
                        needs_runtime_update(self.state.last_error)
                        or needs_model_update(self.state.last_error)
                    )
                )
                or (
                    needs_cpu_retry(failure_log)
                    and not force_cpu
                    and i >= len(chain) - 1
                )
            ):
                try:
                    if not runtime_updated and (
                        needs_runtime_update(self.state.last_error)
                        or needs_model_update(self.state.last_error)
                    ):
                        binary = ensure_current_runtime()
                        runtime_updated = True
                    if needs_cpu_retry(failure_log) or needs_cpu_retry(
                        self.state.last_error
                    ):
                        force_cpu = True
                    if needs_model_update(self.state.last_error):
                        path = install_inkling_mainline()
                        attempt_model = models_mod.Model(
                            path=path,
                            name=path.stem,
                            size_bytes=path.stat().st_size,
                            profile=models_mod._profile_for(
                                path, path.stat().st_size
                            ),
                        )
                        for key, value in attempt_model.profile.items():
                            if not key.startswith("_"):
                                base[key] = value
                        model_updated = True
                    i = 0
                    continue
                except (InstallError, OSError) as e:
                    self.state.last_error = (
                        f"automatic Inkling update failed: {e}"
                    )
                    break
            self._log(f"config {i} failed: {self.state.last_error}")
            if "bind" in self.state.last_error.lower():
                # The chain cannot help.
                who = ports.holder(port)
                held = f" — held by {who}" if who else ""
                self.state.last_error = (
                    f"port {port} is in use{held}"
                ).replace("\n", " · ")
                break
            i += 1

        self.state.running = False
        return False

    def _await_health(self, timeout_s: int) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if self.proc is None or self.proc.poll() is not None:
                return False  # process died
            if self.health(timeout=2.0):
                return True
            time.sleep(2)
        return False

    def _tail_log(self, n: int = 8000) -> str:
        """The end of the server log."""
        try:
            return self.logfile.read_text(errors="ignore")[-n:]
        except OSError:
            return ""

    def _tail_error(self, n: int = 4000) -> str:
        try:
            txt = self.logfile.read_text(errors="ignore")[-n:]
        except OSError:
            return "unknown"
        for needle in (
            "out of memory",
            "cudaMalloc failed",
            "failed to allocate",
            "does not recognise",
            "error loading model",
            "unknown argument",
            "couldn't bind",
        ):
            for line in reversed(txt.splitlines()):
                if needle in line.lower():
                    return line.strip()[:200]
        return "server did not become healthy"

    # -- introspection ----------------------------------------------------

    def props(self) -> dict[str, Any]:
        """Ask the running server what it actually loaded."""
        try:
            with urllib.request.urlopen(
                f"{self.base_url()}/props", timeout=5
            ) as r:
                import json

                return json.load(r)
        except Exception:  # noqa: BLE001
            return {}

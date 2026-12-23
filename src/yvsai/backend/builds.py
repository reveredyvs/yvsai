"""The best llama.cpp build for this machine, and the proof that it runs."""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

CUDA13_DRIVER = (580,)
CUDA12_DRIVER = (570, 26)
TURING = (7, 5)

_ICD_DIRS = (
    Path("/usr/share/vulkan/icd.d"),
    Path("/etc/vulkan/icd.d"),
    Path("/usr/local/share/vulkan/icd.d"),
)


@dataclass
class Gpu:
    name: str
    driver: str
    cc: str  # compute capability, "" when nvidia-smi gives none
    vram_mib: int = 0


@dataclass
class Hardware:
    system: str  # platform.system().lower()
    arch: str  # platform.machine().lower()
    nvidia: list[Gpu] = field(default_factory=list)
    rocm: bool = False
    vulkan: bool = False


@dataclass
class Installed:
    flavour: str
    exe: Path
    devices: list[str]
    why: str
    skipped: list[str] = field(default_factory=list)


def _ver(text: str) -> tuple[int, ...]:
    out = []
    for part in str(text or "").split("."):
        if not part.isdigit():
            break
        out.append(int(part))
    return tuple(out)


def parse_nvidia(text: str) -> list[Gpu]:
    """`nvidia-smi --query-gpu=name,driver_version,compute_cap,memory.total
    --format=csv,noheader,nounits` lines; anything else is no card."""
    out = []
    for line in (text or "").splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) != 4 or not _ver(f[1]):
            continue
        cc = f[2] if _ver(f[2]) else ""
        try:
            mib = int(float(f[3]))
        except ValueError:
            mib = 0
        out.append(Gpu(name=f[0], driver=f[1], cc=cc, vram_mib=mib))
    return out


def probe() -> Hardware:
    """This machine: its system and architecture, its NVIDIA cards, and whether
    ROCm and a Vulkan driver are there."""
    nvidia: list[Gpu] = []
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            r = subprocess.run(
                [
                    smi,
                    "--query-gpu=name,driver_version,compute_cap,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                stdin=subprocess.DEVNULL,
            )
            nvidia = parse_nvidia(r.stdout) if r.returncode == 0 else []
        except (OSError, subprocess.SubprocessError):
            nvidia = []
    vulkan = bool(shutil.which("vulkaninfo"))
    for d in _ICD_DIRS:
        try:
            if any(p.suffix == ".json" for p in d.iterdir()):
                vulkan = True
                break
        except OSError:
            continue
    rocm = bool(shutil.which("rocminfo")) or Path("/opt/rocm").is_dir()
    return Hardware(
        system=platform.system().lower(),
        arch=platform.machine().lower(),
        nvidia=nvidia,
        rocm=rocm,
        vulkan=vulkan,
    )


def choose(hw: Hardware) -> list[tuple[str, str]]:
    """The builds to try, best first, each with the sentence that says why; the
    last is the floor."""
    if hw.system != "linux":
        return []
    arm = hw.arch in ("aarch64", "arm64")
    if not arm and hw.arch not in ("x86_64", "amd64"):
        return []
    sfx = "-arm64" if arm else ""
    out: list[tuple[str, str]] = []
    if hw.nvidia:
        g = hw.nvidia[0]
        drv = _ver(g.driver)
        cc = _ver(g.cc)
        card = f"{g.name}, driver {g.driver}"
        if drv >= CUDA13_DRIVER and cc and cc >= TURING:
            out.append(
                (
                    f"cuda-13{sfx}",
                    f"CUDA 13.5 for {card} — Turing or newer on an r580 driver",
                )
            )
        elif not arm and drv >= CUDA12_DRIVER:
            why = (
                "older than Turing"
                if cc and cc < TURING
                else "a driver older than r580"
                if drv < CUDA13_DRIVER
                else "a compute capability nvidia-smi does not give"
            )
            out.append(("cuda-12", f"CUDA 12.8 for {card} — {why}"))
    if hw.rocm and not arm:
        out.append(("rocm", "ROCm, which this machine has installed"))
    if hw.vulkan:
        out.append((f"vulkan{sfx}", "Vulkan, through the GPU driver here"))
    out.append((f"cpu{sfx}", "CPU only"))
    return out


def devices(exe: Path, timeout: float = 30.0) -> list[str] | None:
    """What `--list-devices` names, or None where the build will not run here
    (a runtime library it cannot load, the wrong architecture)."""
    try:
        r = subprocess.run(
            [str(exe), "--list-devices"],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = []
    for line in r.stdout.splitlines():
        s = line.strip()
        if not s or s.endswith(":") or s == "(none)":
            continue
        out.append(s)
    return out


def works(exe: Path, flavour: str) -> tuple[bool, list[str]]:
    """Whether a build runs here: it lists its devices, and a GPU build names
    one."""
    found = devices(exe)
    if found is None:
        return False, []
    if flavour.startswith("cpu"):
        return True, found
    return bool(found), found


def install_best(
    hw: Hardware,
    install=None,
    works=works,
    on_hop=None,
    on_try=None,
    on_progress=None,
):
    """Install the best build that runs, stepping down from the first that does
    not; `on_try(flavour, why)` before each."""
    from yvsai.backend import server
    from yvsai.core import fetching

    install = install or server.install_llama
    skipped: list[str] = []
    for flavour, why in choose(hw):
        if on_try is not None:
            on_try(flavour, why)
        found: list[str] = []

        def prove(exe, flavour=flavour, found=found):
            ok, got = works(exe, flavour)
            found[:] = got
            return ok, got

        try:
            exe = install(
                flavour, on_hop=on_hop, prove=prove, on_progress=on_progress
            )
        except fetching.Stopped:
            raise
        except (server.InstallError, OSError) as e:
            skipped.append(f"{flavour}: {e}")
            continue
        return Installed(flavour, exe, list(found), why, skipped)
    raise server.InstallError(
        "no pinned build runs on this machine"
        + (" — " + "; ".join(skipped) if skipped else "")
    )

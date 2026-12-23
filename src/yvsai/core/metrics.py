"""Cheap machine metrics."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

# ---------------------------------------------------------------- temperature

_TEMP_PATH: Path | None = None
_TEMP_SEARCHED = False


def _find_temp_sensor() -> Path | None:
    for hwmon in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            if (hwmon / "name").read_text().strip() != "coretemp":
                continue
        except OSError:
            continue
        for label in sorted(hwmon.glob("temp*_label")):
            try:
                if "package" in label.read_text().strip().lower():
                    p = label.with_name(label.name.replace("_label", "_input"))
                    if p.exists():
                        return p
            except OSError:
                continue
        first = hwmon / "temp1_input"
        if first.exists():
            return first
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        return zone
    return None


def cpu_temp() -> float | None:
    """Package temperature in °C."""
    global _TEMP_PATH, _TEMP_SEARCHED
    if not _TEMP_SEARCHED:
        _TEMP_PATH = _find_temp_sensor()
        _TEMP_SEARCHED = True
    if _TEMP_PATH is None:
        return None
    try:
        return int(_TEMP_PATH.read_bytes()) / 1000.0
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------------------- vram

_vram_value: int | None = None
_vram_at: float = 0.0
_VRAM_TTL = 5.0  # seconds; the status line does not need better
_vram_broken = False  # no GPU / no nvidia-smi


def vram_mib(force: bool = False) -> int | None:
    """Used VRAM."""
    global _vram_value, _vram_at, _vram_broken
    if _vram_broken:
        return None
    now = time.monotonic()
    if not force and _vram_value is not None and (now - _vram_at) < _VRAM_TTL:
        return _vram_value
    try:
        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        _vram_value = int(r.stdout.strip().splitlines()[0])
        _vram_at = now
    except (FileNotFoundError, subprocess.TimeoutExpired):
        _vram_broken = True
        return None
    except Exception:  # noqa: BLE001
        return _vram_value
    return _vram_value


def gpu_free_mib() -> int | None:
    """Free VRAM on the first GPU, or None where nvidia-smi cannot say."""
    if _vram_broken:
        return None
    try:
        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return int(r.stdout.strip().splitlines()[0])
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ ram / cpu


def ram_mib() -> tuple[int, int] | None:
    """(used, total) system memory in MiB, from /proc/meminfo."""
    try:
        vals: dict[str, int] = {}
        with open("/proc/meminfo", "rb") as fh:
            for raw in fh:
                key, _, rest = raw.partition(b":")
                if key in (b"MemTotal", b"MemAvailable"):
                    vals[key.decode()] = int(rest.split()[0])
                    if len(vals) == 2:
                        break
    except (OSError, ValueError, IndexError):
        return None
    total, avail = vals.get("MemTotal"), vals.get("MemAvailable")
    if not total or avail is None:
        return None
    return (total - avail) // 1024, total // 1024


def cpu_load() -> tuple[float, int] | None:
    """(one-minute load average, core count)."""
    try:
        return os.getloadavg()[0], os.cpu_count() or 1
    except (OSError, AttributeError):
        return None

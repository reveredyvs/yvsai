"""Find the GGUFs on this machine and remember what config each one likes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


MODEL_DIRS = [
    Path.home() / "models",
    Path.home() / ".cache" / "huggingface" / "hub",
]

# Files that are GGUFs but not chat models.
_SKIP_PAT = re.compile(
    r"(mmproj|ggml-vocab|dflash-|draft-|\.tmp$|\.part$)", re.IGNORECASE
)
# Under this a GGUF is a vocab or a test shard, never a chat model.
MIN_BYTES = 100 * 1024 * 1024


def is_chat_gguf(name: str, size: int) -> bool:
    """Whether `discover()` would list a GGUF of this name and size."""
    return not _SKIP_PAT.search(name) and size >= MIN_BYTES


@dataclass
class Model:
    path: Path
    name: str  # short display name
    size_bytes: int
    mmproj: Path | None = None  # vision projector, if one sits alongside
    drafter: Path | None = None  # DFlash/DSpark drafter, if present
    profile: dict[str, Any] = field(default_factory=dict)

    @property
    def size_gb(self) -> float:
        return self.size_bytes / (1024**3)

    def __str__(self) -> str:
        return f"{self.name} ({self.size_gb:.1f} GB)"


def model_has_mtp(path: Path) -> bool:
    """-MTP- in the path means the draft head is inside the GGUF."""
    return "-mtp-" in str(path).lower()


# --------------------------------------------------------------------------
# When a config does not fit

FALLBACKS: list[dict[str, Any]] = [
    {"n_cpu_moe": "+4"},
    {"ubatch": 128, "batch": 512},  # shrink compute buffers
    {"cache_type_k": "q4_0", "cache_type_v": "q4_0"},  # halve the KV cache
    {"no_kv_offload": True},  # KV to system RAM
    {"ctx": "half"},  # last resort: less context
]


_vram: float | None = None


def forget_vram() -> None:
    global _vram
    _vram = None


def _vram_gb() -> float:
    """Usable VRAM, leaving headroom for the KV cache and compute buffers."""
    global _vram
    if _vram is not None:
        return _vram
    _vram = _probe_vram_gb()
    return _vram


def _probe_vram_gb() -> float:
    try:
        import subprocess

        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        total = int(r.stdout.strip().splitlines()[0]) / 1024.0
        return max(0.0, total - 0.9)  # driver + context + buffers
    except Exception:  # noqa: BLE001
        return 0.0


def _profile_for(path: Path, size_bytes: int = 0) -> dict[str, Any]:
    """Derive load settings from what the model declares, not from its name."""
    from yvsai.backend.gguf import shape_of

    sh = shape_of(path, size_bytes)
    vram = _vram_gb()
    prof: dict[str, Any] = {
        "n_gpu_layers": 99,
        "threads": 6,
        "cache_type_k": "q8_0",
        "cache_type_v": "q8_0",
        "ubatch": 256,
        "batch": 1024,
        "cache_reuse": 256,
        "spec_type": "none",
    }

    ctx_cap = 32768
    if vram > 0 and sh.size_gb > vram * 0.55:
        ctx_cap = min(
            ctx_cap, max(8192, int(32768 * vram * 0.55 / sh.size_gb))
        )
    if sh.train_ctx:
        prof["ctx"] = min(sh.train_ctx, ctx_cap)

    if sh.is_moe and sh.layers:
        # Experts dominate an MoE's weights and are the cheapest thing
        # to keep in system RAM, since only a few are active per token.
        if vram > 0 and sh.size_gb > vram:
            # Reserve ~2.5GB of the card for what is not experts:
            # attention weights, the KV cache and compute buffers.
            usable = max(0.5, vram - 2.5)
            overflow = (sh.size_gb - usable) / max(sh.size_gb, 0.1)
            prof["n_cpu_moe"] = min(
                sh.layers, max(1, int(sh.layers * overflow))
            )
        else:
            prof["n_cpu_moe"] = 0
        prof["_note"] = (
            f"MoE, {sh.layers} layers, "
            f"{sh.experts_used}/{sh.experts} experts active"
        )
    else:
        prof["n_cpu_moe"] = 0
        fits = vram <= 0 or sh.size_gb < vram
        prof["_note"] = (
            "dense, fits in VRAM"
            if fits
            else "dense, larger than VRAM — layers will spill"
        )

    if model_has_mtp(path):
        prof["spec_type"] = "draft-mtp"
        prof["spec_draft_n_max"] = 1

    return prof


def _find_companion(model_path: Path, kind: str) -> Path | None:
    """Look for an mmproj / dflash drafter sitting next to the model."""
    for f in sorted(model_path.parent.glob("*.gguf")):
        if kind in f.name.lower():
            return f
    return None


def discover(extra_dirs: list[Path] | None = None) -> list[Model]:
    """Scan for chat-capable GGUFs."""
    from yvsai import paths

    forget_vram()
    seen: set[Path] = set()
    out: list[Model] = []
    roots = (
        (extra_dirs or [])
        + MODEL_DIRS
        + [paths.models_dir(), paths.llama_dir() / "models"]
    )

    for root in roots:
        if not root.exists():
            continue
        for f in root.rglob("*.gguf"):
            try:
                st = f.stat()
                if not is_chat_gguf(f.name, st.st_size):
                    continue
                real = f.resolve()
                if real in seen:
                    continue
                # Multi-part models: only surface part 1.
                if re.search(r"-0000[2-9]-of-", f.name):
                    continue
                seen.add(real)
                out.append(
                    Model(
                        path=f,
                        name=f.stem,
                        size_bytes=st.st_size,
                        mmproj=_find_companion(f, "mmproj"),
                        drafter=_find_companion(f, "dflash"),
                        profile=_profile_for(f, f.stat().st_size),
                    )
                )
            except OSError:
                continue

    out.sort(key=lambda m: m.size_bytes)
    return out


def apply_fallback(
    settings: dict[str, Any], step: dict[str, Any]
) -> dict[str, Any]:
    """Apply one fallback step, resolving the '+N' / 'half' shorthands."""
    new = dict(settings)
    for k, v in step.items():
        if isinstance(v, str) and v.startswith("+"):
            new[k] = int(new.get(k, 0)) + int(v[1:])
        elif v == "half":
            new[k] = max(4096, int(new.get(k, 8192)) // 2)
        else:
            new[k] = v
    return new

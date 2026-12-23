"""Benchmarking, with the thermal caveat built in."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable

from yvsai.core.client import ChatClient
from yvsai.backend.server import cpu_temp_c, vram_used_mib

WARN_TEMP_C = 80.0

PROMPTS = {
    "short": "Write three sentences about databases.",
    "medium": (
        "Explain how a B-tree index speeds up database lookups, "
        "including insertion and node splitting."
    ),
    "long": (
        "Write a detailed technical explanation of write-ahead logging, "
        "MVCC, and how they interact during crash recovery."
    ),
}


@dataclass
class BenchResult:
    label: str
    tps: float
    tokens: int
    temp_before: float | None
    temp_after: float | None
    vram_mib: int | None
    reliable: bool
    note: str = ""

    def line(self) -> str:
        t = f"{self.tps:6.2f} t/s"
        temps = ""
        if self.temp_before is not None:
            temps = f"  {self.temp_before:.0f}°C"
            if self.temp_after is not None:
                temps += f"→{self.temp_after:.0f}°C"
        flag = "" if self.reliable else "  ⚠ thermally suspect"
        return f"{self.label:10} {t}{temps}{flag}"


def run_once(
    client: ChatClient, prompt_key: str = "short", n_predict: int = 120
) -> BenchResult:
    tb = cpu_temp_c()
    prompt = PROMPTS.get(prompt_key, PROMPTS["short"])
    try:
        _, st = client.complete(prompt, n_predict=n_predict)
    except Exception as e:  # noqa: BLE001
        return BenchResult(
            prompt_key,
            0.0,
            0,
            tb,
            cpu_temp_c(),
            vram_used_mib(),
            False,
            f"failed: {e}",
        )
    ta = cpu_temp_c()
    tps = st.completion_tokens / st.elapsed_s if st.elapsed_s else 0.0
    reliable = tb is not None and tb <= WARN_TEMP_C
    note = (
        ""
        if reliable
        else (
            f"CPU was at {tb:.0f}°C — above {WARN_TEMP_C:.0f}°C results vary by "
            f"up to 60% on this machine"
        )
    )
    return BenchResult(
        prompt_key,
        tps,
        st.completion_tokens,
        tb,
        ta,
        vram_used_mib(),
        reliable,
        note,
    )


def run_suite(
    client: ChatClient,
    repeats: int = 3,
    on_progress: Callable[[str], None] | None = None,
) -> list[BenchResult]:
    """Repeat the same prompt so the spread is visible, not hidden by one
    sample."""
    out: list[BenchResult] = []
    for i in range(repeats):
        if on_progress:
            temp = cpu_temp_c()
            on_progress(
                f"run {i + 1}/{repeats}"
                + (f" (CPU {temp:.0f}°C)" if temp else "")
            )
        r = run_once(client)
        r.label = f"run {i + 1}"
        out.append(r)
    return out


def run_prefill(
    client: ChatClient,
    sizes=(500, 4000, 16000),
    on_progress: Callable[[str], None] | None = None,
) -> list[BenchResult]:
    """Measure prompt processing, not generation."""
    import time as _t

    out: list[BenchResult] = []
    for n in sizes:
        tb = cpu_temp_c()
        # ~4 chars per token, and a unique prefix so nothing is cached.
        seed = f"{_t.time():.6f}"
        prompt = (
            f"[{seed}] "
            + "the quick brown fox jumps over the lazy dog. " * max(1, n // 11)
        )[: n * 4]
        if on_progress:
            on_progress(
                f"prefill ~{n} tokens" + (f" (CPU {tb:.0f}°C)" if tb else "")
            )
        t0 = _t.time()
        try:
            _, st = client.complete(
                prompt + "\n\nReply with one word.", n_predict=1
            )
        except Exception as e:  # noqa: BLE001
            out.append(
                BenchResult(
                    f"prefill {n}",
                    0.0,
                    0,
                    tb,
                    cpu_temp_c(),
                    vram_used_mib(),
                    False,
                    f"failed: {e}",
                )
            )
            continue
        el = _t.time() - t0
        toks = st.prompt_tokens or n
        tps = toks / el if el else 0.0
        reliable = tb is not None and tb <= WARN_TEMP_C
        out.append(
            BenchResult(
                f"prefill {n}",
                tps,
                toks,
                tb,
                cpu_temp_c(),
                vram_used_mib(),
                reliable,
                f"{toks} prompt tokens in {el:.2f}s",
            )
        )
    return out


def cache_note(results: list[BenchResult]) -> str:
    vals = [r for r in results if r.tps > 0 and r.label.startswith("prefill")]
    if not vals:
        return ""
    rate = max(r.tps for r in vals)
    lines = [f"prefill ≈ {rate:.0f} tok/s"]
    for ctx in (8000, 32000):
        lines.append(
            f"  a cold prefill of {ctx // 1000}k costs {ctx / rate:.1f}s"
        )
    lines.append(
        "  that is what changing the system prompt mid-session buys "
        "you, per turn"
    )
    return "\n".join(lines)


def spread_note(results: list[BenchResult]) -> str:
    vals = [r.tps for r in results if r.tps > 0]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    spread = 100 * (hi - lo) / lo if lo else 0
    verdict = (
        "consistent"
        if spread < 15
        else "NOISY — treat differences under this as meaningless"
    )
    return (
        f"{lo:.2f}–{hi:.2f} t/s across {len(vals)} runs "
        f"({spread:.0f}% spread, {verdict})"
    )

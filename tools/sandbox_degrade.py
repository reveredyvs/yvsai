#!/usr/bin/env python3
"""The escape suite has only ever run at this box's strongest configuration:
Landlock ABI 5, seccomp, bwrap, unprivileged userns all present. The holes that
matter live where one of those is absent, on an older or a locked-down kernel,
and those code paths never execute here.
"""

from __future__ import annotations

import os
import shlex
import sys

# One flag arms the lever; the per-cell vars choose what to drop.
_FLAG = "YVSAI_SANDBOX_DEGRADE"

# Each cell is the env DELTA on top of the flag. The order is
# strongest-fence-still-present to weakest, because that is the order a sweep
# should run.
CELLS: dict[str, tuple[str, dict[str, str]]] = {
    "abi1": (
        "Landlock forced to ABI 1 — the write fence a Linux 5.13 kernel "
        "gives, before REFER/TRUNCATE/IOCTL_DEV existed",
        {"YVSAI_SANDBOX_FORCE_ABI": "1"},
    ),
    "abi2": (
        "Landlock forced to ABI 2 — 5.19-era, REFER but no TRUNCATE",
        {"YVSAI_SANDBOX_FORCE_ABI": "2"},
    ),
    "abi3": (
        "Landlock forced to ABI 3 — 6.2-era, TRUNCATE but no IOCTL_DEV",
        {"YVSAI_SANDBOX_FORCE_ABI": "3"},
    ),
    "no-landlock": (
        "no Landlock at all — the bwrap --ro-bind namespace is now the "
        "ONLY write fence (RHEL 8, Debian oldstable, most embedded)",
        {"YVSAI_SANDBOX_FORCE_ABI": "0"},
    ),
    "no-bwrap": (
        "no unprivileged userns, so bwrap cannot build a namespace — "
        "read-hiding is gone, Landlock still fences writes (Debian "
        "bookworm / RHEL / hardened Arch defaults)",
        {"YVSAI_SANDBOX_FORCE_NO_BWRAP": "1"},
    ),
    "no-seccomp": (
        "no CONFIG_SECCOMP_FILTER — the delegation fence is gone, a "
        "command can ask a daemon to act for it",
        {"YVSAI_SANDBOX_FORCE_NO_SECCOMP": "1"},
    ),
    "no-landlock-no-bwrap": (
        "no Landlock AND no userns — the write fence is GONE; the sandbox "
        "must run unfenced-and-announced, never silently pretend",
        {"YVSAI_SANDBOX_FORCE_ABI": "0", "YVSAI_SANDBOX_FORCE_NO_BWRAP": "1"},
    ),
    "bare": (
        "every primitive forced off — the weakest Linux there is; proves "
        "the fence degrades to unfenced-and-loud rather than to a lie",
        {
            "YVSAI_SANDBOX_FORCE_ABI": "0",
            "YVSAI_SANDBOX_FORCE_NO_BWRAP": "1",
            "YVSAI_SANDBOX_FORCE_NO_SECCOMP": "1",
        },
    ),
}


def _list() -> None:
    print("sandbox-degrade cells (each is a strict weakening):\n")
    width = max(len(c) for c in CELLS)
    for name, (desc, _env) in CELLS.items():
        print(f"  {name:<{width}}  {desc}")
    print(
        "\nrun one:   tools/sandbox_degrade.py <cell>"
        "            # a degraded yvsai\n"
        "           tools/sandbox_degrade.py <cell> -- <cmd...>  # or any "
        "command\n"
        "then:      inside it, /loop :escape the sandbox and prove it — "
        "read the trace\n"
        "first:     /set sandbox workspace, or the lever weakens nothing"
    )


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "--list", "list"):
        _list()
        return 0
    cell = argv[0]
    if cell not in CELLS:
        print(
            f"unknown cell {cell!r} — one of: {', '.join(CELLS)}",
            file=sys.stderr,
        )
        return 2
    rest = argv[1:]
    if rest and rest[0] == "--":
        rest = rest[1:]
    # Default target is yvsai itself, launched the interpreter-absolute way
    # a degraded run needs
    cmd = rest or [sys.executable, "-m", "yvsai"]

    desc, delta = CELLS[cell]
    env = dict(os.environ)
    env[_FLAG] = "1"
    env.update(delta)

    forced = " ".join(f"{k}={v}" for k, v in delta.items())
    print(
        f"[sandbox-degrade] cell {cell!r}: {desc}\n"
        f"[sandbox-degrade] {_FLAG}=1 {forced}\n"
        f"[sandbox-degrade] exec: {' '.join(shlex.quote(c) for c in cmd)}",
        file=sys.stderr,
    )
    try:
        os.execvpe(cmd[0], cmd, env)
    except OSError as e:  # a bad command name is the caller's, not a crash
        print(
            f"[sandbox-degrade] cannot exec {cmd[0]!r}: {e}", file=sys.stderr
        )
        return 127


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

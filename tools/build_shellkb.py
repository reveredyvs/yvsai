#!/usr/bin/env python3
"""Everything here is *derived* from the machine it runs on. Authored knowledge
lives in ``yvsai/core/shellkb.py`` next to the code that uses it, because a
rule you cannot read beside its dispatcher is a rule nobody maintains.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# A path on the command line overrides it: tools/build_shellkb_clean.sh runs
# this inside a container and writes to a mounted folder.
OUT = (
    Path(sys.argv[1])
    if len(sys.argv) > 1
    else REPO / "src" / "yvsai" / "data" / "shell.json.gz"
)

# man renders a broken word as U+2010 HYPHEN at end of line; joining lines
# without stripping it leaves "expres-sions" in the middle of a sentence.
_HYPHEN_BREAK = re.compile(r"[‐-]\n\s*")
_WS = re.compile(r"\s+")

BASH = shutil.which("bash") or "/bin/bash"


def sh(cmd: str, timeout: int = 60) -> str:
    """Run a read-only helper command and return stdout."""
    try:
        p = subprocess.run(
            [BASH, "-c", cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={
                **os.environ,
                "LC_ALL": "C",
                "MANWIDTH": "200",
                "COLUMNS": "200",
            },
        )
        return p.stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def unwrap(text: str) -> str:
    """Join a man-page paragraph back into one line."""
    return _WS.sub(" ", _HYPHEN_BREAK.sub("", text)).strip()


def collect_builtins() -> tuple[dict, dict]:
    """{name: {"s": summary, "u": usage}} for builtins, and {name: summary} for
    reserved words."""
    builtins: dict[str, dict] = {}
    keywords: dict[str, str] = {}

    names = sh("compgen -b").split()
    kw = sh("compgen -k").split()

    for name in sorted(set(names) | set(kw)):
        # help's argument is a pattern; `[` and `[[` would glob, so
        # quote hard.
        q = name.replace("\\", "\\\\").replace("'", "'\\''")
        desc = sh(f"help -d '{q}' 2>/dev/null").strip().splitlines()
        usage = sh(f"help -s '{q}' 2>/dev/null").strip().splitlines()
        summary = ""
        if desc:
            # "cd - Change the shell working directory."
            summary = (
                desc[0].split(" - ", 1)[-1].strip() if " - " in desc[0] else ""
            )
        use = ""
        if usage:
            # "cd: cd [-L|[-P [-e]] [-@]] [dir]"
            use = (
                usage[0].split(": ", 1)[-1].strip() if ": " in usage[0] else ""
            )
        if not summary:
            continue
        if name in kw and name not in names:
            keywords[name] = summary
        else:
            entry = {"s": summary}
            if use and use != name:
                entry["u"] = use
            builtins[name] = entry
    return builtins, keywords


# ---------------------------------------------------------------------------
# man bash


def man_bash() -> str:
    return sh("man bash 2>/dev/null | col -bx", timeout=120)


def collect_conditionals(page: str) -> dict[str, str]:
    """The [ / [[ test primaries, as {"-e file": "True if file exists."}."""
    m = re.search(
        r"^CONDITIONAL EXPRESSIONS\n(.*?)(?=^[A-Z][A-Z ]*$)", page, re.S | re.M
    )
    if not m:
        return {}
    out: dict[str, str] = {}
    term: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if term and buf:
            out[term] = unwrap(" ".join(buf))

    for line in m.group(1).splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 7:
            head = line.strip()
            # only definition entries, not the surrounding prose
            if not re.match(
                r"^(-[a-zA-Z]\b|file\d|string|arg\d|\S+\s+-(?:ef|nt|ot|eq|ne|lt|le|gt|ge)\b|!|\(\()",
                head,
            ):
                flush()
                term, buf = None, []
                continue
            flush()
            # "-t fd True if ...": two or more spaces separate term
            # from text
            parts = re.split(r"\s{2,}", head, maxsplit=1)
            term = parts[0].strip()
            buf = [parts[1]] if len(parts) > 1 else []
        elif indent >= 14 and term:
            buf.append(line.strip())
        else:
            flush()
            term, buf = None, []
    flush()
    return {k: v for k, v in out.items() if v}


def path_executables() -> list[str]:
    """Every executable name on PATH, PATH order, deduped."""
    seen: dict[str, None] = {}
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name in seen:
                        continue
                    try:
                        if e.is_file() and os.access(e.path, os.X_OK):
                            seen[e.name] = None
                    except OSError:
                        continue
        except OSError:
            continue
    return sorted(seen)


_WHATIS = re.compile(r"^(\S+)\s+\((\w+)\)\s+-\s+(.*)$")


def collect_descriptions(names: list[str], batch: int = 400) -> dict[str, str]:
    """One-line summary per command, from the man whatis database."""
    rank = {"1": 0, "8": 1, "6": 2}
    best: dict[str, tuple[int, str]] = {}
    for i in range(0, len(names), batch):
        chunk = names[i : i + batch]
        args = " ".join("'" + n.replace("'", "'\\''") + "'" for n in chunk)
        for line in sh(f"whatis {args} 2>/dev/null").splitlines():
            m = _WHATIS.match(line.strip())
            if not m:
                continue
            nm, sec, desc = m.group(1), m.group(2), m.group(3).strip()
            desc = unwrap(desc)
            if not desc or desc == "-":
                continue
            score = rank.get(sec[:1], 5)
            cur = best.get(nm)
            if cur is None or score < cur[0]:
                best[nm] = (score, desc)
    # whatis answers for the name it knows; keep only names actually on
    # PATH, and match case-sensitively so `Git(3pm)` never becomes `git`'s
    # summary.
    on_path = set(names)
    return {n: d for n, (_, d) in sorted(best.items()) if n in on_path}


CNF_DB = "/var/lib/command-not-found/commands.db"


def collect_packages(db: str = CNF_DB) -> dict[str, list[str]]:
    """{package: [commands]} for the `main` component only."""
    if not Path(db).exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = con.execute(
            "SELECT cm.command, p.name, p.priority FROM commands cm "
            "JOIN packages p ON p.pkgID = cm.pkgID WHERE p.component = 'main'"
        ).fetchall()
        con.close()
    except sqlite3.Error:
        return {}

    best: dict[str, tuple[tuple, str]] = {}
    for cmd, pkg, pri in rows:
        if not cmd or not pkg:
            continue
        if not all(ch.isalnum() or ch in "-_.+" for ch in cmd):
            continue
        # Deterministic pick when several packages ship the same
        # command: highest apt priority, then shortest name, then
        # alphabetical.
        key = (-(pri or 0), len(pkg), pkg)
        cur = best.get(cmd)
        if cur is None or key < cur[0]:
            best[cmd] = (key, pkg)

    grouped: dict[str, list[str]] = defaultdict(list)
    for cmd, (_, pkg) in best.items():
        grouped[pkg].append(cmd)
    return {p: sorted(c) for p, c in sorted(grouped.items())}


# ---------------------------------------------------------------------------


def main() -> int:
    print("collecting bash builtins …", flush=True)
    builtins, keywords = collect_builtins()

    print("parsing man bash …", flush=True)
    page = man_bash()
    conditionals = collect_conditionals(page)

    print("walking PATH …", flush=True)
    names = path_executables()

    print(f"describing {len(names)} commands via whatis …", flush=True)
    commands = collect_descriptions(names)

    print("reading command->package index …", flush=True)
    packages = collect_packages()

    data = {
        "meta": {
            "generated": date.today().isoformat(),
            "bash": sh("echo $BASH_VERSION").strip(),
            "os": (
                re.search(
                    r'PRETTY_NAME="([^"]+)"',
                    Path("/etc/os-release").read_text(),
                ).group(1)
                if Path("/etc/os-release").exists()
                else ""
            ),
            "schema": 1,
            "source": os.environ.get("SHELLKB_SOURCE", "this machine's PATH"),
        },
        "path": names,
        "commands": commands,
        "builtins": builtins,
        "keywords": keywords,
        "conditionals": conditionals,
        "packages": packages,
    }

    blob = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # mtime=0 so rebuilding identical data produces an identical file.
    with gzip.GzipFile(OUT, "wb", compresslevel=9, mtime=0) as f:
        f.write(blob)

    print(f"\n{OUT}")
    print(f"  path executables : {len(names)}")
    print(
        f"  with description : {len(commands)} "
        f"({100 * len(commands) // max(1, len(names))}%)"
    )
    print(f"  builtins         : {len(builtins)}")
    print(f"  reserved words   : {len(keywords)}")
    print(f"  test primaries   : {len(conditionals)}")
    print(
        f"  packages         : {len(packages)} "
        f"({sum(len(v) for v in packages.values())} commands)"
    )
    print(
        f"  size             : {len(blob):,} raw -> {OUT.stat().st_size:,} gzip"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

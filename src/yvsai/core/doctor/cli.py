"""`yvsai doctor`: the checks from the shell, before and without a boot."""

from __future__ import annotations

import os
import sys

USAGE = "usage: yvsai doctor [-v] [--json] [--quick] [--offline]"
_FLAGS = {"-v", "--verbose", "--json", "--quick", "--offline"}


def main(argv: list[str], out=None, err=None) -> int:
    from yvsai.core import doctor

    out = out or sys.stdout
    err = err or sys.stderr
    words = list(argv or [])
    if any(w in ("-h", "--help") for w in words):
        print(USAGE, file=out)
        return 0
    unknown = [w for w in words if w not in _FLAGS]
    if unknown:
        print(f"yvsai doctor: no option {unknown[0]!r}\n{USAGE}", file=err)
        return 2
    verbose = "-v" in words or "--verbose" in words
    found = doctor.run(
        quick="--quick" in words, network="--offline" not in words
    )
    if "--json" in words:
        print(doctor.as_json(found), file=out)
    else:
        print(doctor.report(found, verbose=verbose, ascii=_ascii()), file=out)
    fails, _ = doctor.counts(found)
    return 1 if fails else 0


def _ascii() -> bool:
    try:
        from yvsai.ui import caps

        return bool(caps.detect(os.environ))
    except Exception:  # noqa: BLE001
        return False

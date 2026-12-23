"""Write the shipped themes to src/yvsai/data/themes/."""

#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# `build` and `palette` are the package's own, re-exported
from yvsai.ui.themefit import build, palette  # noqa: E402

OUT = ROOT / "src" / "yvsai" / "data" / "themes"

__all__ = ["build", "main", "palette"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    for skin, payload in build().items():
        path = args.out / f"{skin}.json"
        path.write_text(
            json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False)
            + "\n"
        )
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The test modules of one part of the suite, for running parts side by side.

python3 tools/test_part.py 3/12
"""

import sys
from pathlib import Path


def part(which: int, of: int) -> list[str]:
    """Neighbours stay together, in the order the whole suite runs them."""
    root = Path(__file__).resolve().parent.parent
    names = sorted(p.stem for p in (root / "tests").glob("test_*.py"))
    start, end = (len(names) * n // of for n in (which - 1, which))
    return [f"tests.{n}" for n in names[start:end]]


if __name__ == "__main__":
    which, of = (int(n) for n in sys.argv[1].split("/"))
    print(*part(which, of))

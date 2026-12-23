"""Whether a package imports whole, asked of the binary that ships it."""

from __future__ import annotations

import importlib
import pkgutil
import sys
import warnings

STDLIB = frozenset(sys.stdlib_module_names)
LEFT_OUT = frozenset({"readline", "rlcompleter", "winreg", "msvcrt"})


def _standard(err: ImportError) -> str | None:
    name = (getattr(err, "name", None) or "").split(".")[0]
    if name in STDLIB and name not in LEFT_OUT:
        return err.name
    return None


def missing_stdlib(packages: list[str]) -> list[tuple[str, str]]:
    """(module, the standard module it could not find) for every miss."""
    found: list[tuple[str, str]] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for top in packages:
            try:
                pkg = importlib.import_module(top)
            except ImportError as e:
                if miss := _standard(e):
                    found.append((top, miss))
                continue
            for info in pkgutil.walk_packages(
                getattr(pkg, "__path__", []), f"{top}.", onerror=lambda n: None
            ):
                if ".tests" in info.name or ".test_" in info.name:
                    continue
                # A command line and an easter egg:
                # pygments.__main__ runs pygments on this
                # program's own argv, sympy.this prints its
                # Zen.
                if info.name.rsplit(".", 1)[-1] in ("__main__", "this"):
                    continue
                try:
                    importlib.import_module(info.name)
                except ImportError as e:
                    if miss := _standard(e):
                        found.append((info.name, miss))
                except (Exception, SystemExit):  # noqa: BLE001
                    continue
    return found

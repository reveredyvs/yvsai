"""Every process-wide hook a Repl's registration sets, put back."""

from __future__ import annotations

import unittest

from tools import screen_tasks as _st


def now() -> list:
    """Each hook as it is this moment: (owner, name, value)."""
    return [(o, a, vars(o).get(a, _st._MISSING)) for o, a in _st._repl_hooks()]


def put(was: list) -> None:
    for owner, name, value in was:
        if value is _st._MISSING:
            if name in vars(owner):
                delattr(owner, name)
        else:
            setattr(owner, name, value)


# Taken when the first test module imports this one, which is while the suite
# is being collected and before any test has run.
_AT_IMPORT = now()


def keep(test: unittest.TestCase) -> None:
    """Put the hooks back when `test` ends."""
    test.addCleanup(put, now())


def pristine() -> None:
    from yvsai.core.screen import private

    put(_AT_IMPORT)
    private.resume()

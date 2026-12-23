"""Tests for yvsai. Run: .venv/bin/python -m unittest discover -s tests -t ."""

import atexit
import os
import shutil
import tempfile

if not os.environ.get("YVSAI_HOME"):
    _sandbox = tempfile.mkdtemp(prefix="yvsai-tests-")
    os.environ["YVSAI_HOME"] = _sandbox
    atexit.register(shutil.rmtree, _sandbox, ignore_errors=True)

os.environ["YVSAI_TEST_SANDBOX"] = "1"

# What a speed test multiplies its wall by. The walls are set for a quiet
# desktop; a shared build machine is several times slower, and the regressions
# they guard against (a quadratic scan) are hundreds of times slower.
SLACK = float(os.environ.get("YVSAI_TEST_SLACK") or 1)

# The suite has no display of the user's to reach.
for _name in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"):
    os.environ.pop(_name, None)

for _name in [k for k in os.environ if k.startswith("GIT_")]:
    os.environ.pop(_name, None)

# The colours a test reads back are the ones a colour terminal is sent, and a
# build machine names no terminal at all. A test of another kind sets its own.
os.environ["TERM"] = "xterm-256color"
os.environ["COLORTERM"] = "truecolor"
os.environ.pop("NO_COLOR", None)

# A fresh home seeds three npx MCP servers into mcp.json (mcp.config.seed).
os.environ["YVSAI_NO_SEED"] = "1"
# Every home a test makes is a first start, and the first-start setup card
# would sit over every pty-driven boot; `test_setup` switches it back on.
os.environ["YVSAI_NO_SETUP"] = "1"
# Nothing the suite does may reach the telemetry endpoint
os.environ["YVSAI_NO_REPORTS"] = "1"
# And telemetry's first-start card, which would sit over every pty-driven boot
# as the setup card would; `test_telemetry_command` unsets it.
os.environ["YVSAI_NO_NOTICE"] = "1"
# Every home a test makes would be checked by the doctor's automatic runs
# (`core/doctor/auto.py`), and a pty boot after a killed one would say a crash
os.environ["YVSAI_NO_DOCTOR"] = "1"
# Every pty-driven boot would ask OpenRouter for its public model list
# (`backend/scout.py`); a network fetch inside make test.
os.environ["YVSAI_NO_SCOUT"] = "1"
# Every home a test makes is a folder nobody trusted
os.environ["YVSAI_NO_TRUST"] = "1"

os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"

# Neutralize the project scope, exactly like YVSAI_HOME above. Pinned to
# 'global' so a test that never sets it sees one predictable bucket.
os.environ["YVSAI_SCOPE"] = "global"


import unittest as _unittest  # noqa: E402

if not hasattr(_unittest.TestCase, "enterContext"):

    def _enter_context(self, cm):
        # CPython's own shape: enter through the class, register
        # __exit__ with the null exc-info a successful cleanup carries.
        result = type(cm).__enter__(cm)
        self.addCleanup(type(cm).__exit__, cm, None, None, None)
        return result

    _unittest.TestCase.enterContext = _enter_context


# The tool registry is one object for the whole process, and a test that
# registers on it and leaves what it registered changes every test after it.
def _registry_state() -> dict:
    from yvsai.tools.registry import registry

    return {
        k: (v.copy() if isinstance(v, (dict, set, list)) else v)
        for k, v in vars(registry).items()
    }


def _registry_restore(state: dict) -> None:
    from yvsai.tools.registry import registry

    for k in [k for k in vars(registry) if k not in state]:
        delattr(registry, k)
    for k, v in state.items():
        cur = getattr(registry, k, None)
        if isinstance(cur, (dict, set)) and type(cur) is type(v):
            cur.clear()
            cur.update(v)
        elif isinstance(v, list) and isinstance(cur, list):
            cur[:] = v
        else:
            setattr(registry, k, v)


_unrestored_run = _unittest.TestCase.run


def _environ_restore(saved: dict) -> None:
    for k in [k for k in os.environ if k not in saved]:
        os.environ.pop(k, None)
    for k, v in saved.items():
        if os.environ.get(k) != v:
            os.environ[k] = v


_STOPS = (
    ("yvsai.tools.builtin", lambda m: m._WALK_STOP.is_set(), "resume_walks"),
    ("yvsai.core.fetching", lambda m: m._aborted, "resume"),
    ("yvsai.core.doctor.providers", lambda m: m._stop.is_set(), "resume"),
    ("yvsai.core.screen.private", lambda m: m._aborted.is_set(), "resume"),
)


def _stops_state() -> dict:
    import sys

    out = {}
    for name, is_set, _ in _STOPS:
        if (mod := sys.modules.get(name)) is not None:
            out[name] = bool(is_set(mod))
    return out


def _stops_restore(before: dict) -> None:
    import sys

    for name, is_set, resume in _STOPS:
        mod = sys.modules.get(name)
        if mod is None or before.get(name) or not is_set(mod):
            continue
        getattr(mod, resume)()


def _run_restoring(self, result=None):
    saved = _registry_state()
    env = dict(os.environ)
    stops = _stops_state()
    try:
        return _unrestored_run(self, result)
    finally:
        _registry_restore(saved)
        _environ_restore(env)
        _stops_restore(stops)


_unittest.TestCase.run = _run_restoring


def sandbox_home(case, path) -> None:
    """Point YVSAI_HOME at `path` for one test, and put it back afterwards."""
    import os

    prev = os.environ.get("YVSAI_HOME")
    os.environ["YVSAI_HOME"] = str(path)

    def _restore():
        if prev is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = prev

    case.addCleanup(_restore)

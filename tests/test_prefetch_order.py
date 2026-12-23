"""Prefetch runs the leading read-only calls early."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

EXECUTED: list[str] = []


def _make(name: str, *, read_only: bool = False, dangerous: bool = False):
    from yvsai.tools.registry import Tool

    class _Fake(Tool):
        def run(self, **kw):
            EXECUTED.append(self.name)
            return "ok"

    _Fake.name = name
    _Fake.read_only = read_only
    _Fake.dangerous = dangerous
    _Fake.parameters = {"type": "object", "properties": {}}
    return _Fake()


def _call(cid: str, name: str) -> dict:
    return {"id": cid, "function": {"name": name, "arguments": "{}"}}


class PrefetchRunsOnlyTheLeadingReadOnlyRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        EXECUTED.clear()

        from yvsai.app import Repl
        from yvsai.tools.registry import registry

        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        registry.tools.clear()
        for t in (
            _make("read_a", read_only=True),
            _make("read_b", read_only=True),
            _make("read_c", read_only=True),
            _make("shell", dangerous=True),  # bash-like: gated + mutates
            _make("kill", read_only=False),  # job_kill-like: ungated + mutates
        ):
            registry.tools[t.name] = t
        self.repl = Repl.__new__(
            Repl
        )  # no full boot; _prefetch needs no state
        self.repl._prefetched = {}

    def _prefetch(self, *names):
        calls = [_call(f"c{i}", n) for i, n in enumerate(names)]
        self.repl._prefetch(calls)
        return set(self.repl._prefetched)

    def test_a_leading_run_of_reads_is_prefetched(self):
        got = self._prefetch("read_a", "read_b")
        self.assertEqual(got, {"c0", "c1"})
        self.assertEqual(sorted(EXECUTED), ["read_a", "read_b"])

    def test_a_read_after_a_shell_call_is_not_run_early(self):
        # The core bug: two reads placed AFTER a mutating shell must
        # NOT execute during prefetch
        got = self._prefetch("shell", "read_a", "read_b")
        self.assertEqual(
            got, set(), "reads after a shell call were prefetched"
        )
        self.assertEqual(
            EXECUTED, [], "a read ran before the shell it follows"
        )

    def test_a_mutating_but_ungated_tool_is_never_prefetched(self):
        # job_kill is ungated (no approval) yet mutates; running it
        # early or in parallel is a side effect out of order.
        self._prefetch("kill", "read_a", "read_b")
        self.assertNotIn(
            "kill", EXECUTED, "an ungated mutator ran during prefetch"
        )

    def test_reads_after_a_mutator_stay_in_the_loop(self):
        got = self._prefetch("read_a", "read_b", "kill", "read_c")
        self.assertEqual(got, {"c0", "c1"})
        self.assertNotIn("read_c", EXECUTED)
        self.assertNotIn("kill", EXECUTED)


class ThePoolDoesNotOutliveAStop(unittest.TestCase):
    """`with ThreadPoolExecutor(...)` is `shutdown(wait=True)`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        from yvsai.tools import builtin

        builtin.resume_walks()
        self.addCleanup(builtin.resume_walks)

    def test_it_returns_as_soon_as_the_calls_do(self):
        import threading
        import time as _t

        from yvsai.app import Repl
        from yvsai.tools import builtin
        from yvsai.tools.registry import Tool, registry

        class _Slow(Tool):
            """A tool that stops when it is told to, as grep now does."""

            name = "slow_read"
            read_only = True
            parameters = {"type": "object", "properties": {}}

            def run(self, **kw):
                end = _t.monotonic() + 30
                while _t.monotonic() < end:
                    if builtin.walks_stopped():
                        return builtin.WALK_STOPPED
                    _t.sleep(0.01)
                return "finished"

        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        registry.tools.clear()
        registry.tools["slow_read"] = _Slow()
        repl = Repl.__new__(Repl)
        repl._prefetched = {}
        threading.Timer(0.2, builtin.abort_walks).start()
        t0 = _t.monotonic()
        repl._prefetch([_call("c0", "slow_read"), _call("c1", "slow_read")])
        self.assertLess(_t.monotonic() - t0, 5.0, "the pool held the turn")
        self.assertEqual(set(repl._prefetched), {"c0", "c1"})
        for res, _view in repl._prefetched.values():
            self.assertEqual(res, builtin.WALK_STOPPED)

    def test_every_prefetchable_tool_is_one_the_key_can_reach(self):
        # Every tool a terminal registers, parked ones loaded, and not
        # BUILTIN_TOOLS alone
        from tests.test_approval_keys_frozen import every_tool

        # Why each of these ends: a walk that breaks at its next file,
        # a read bounded by the file, a query bounded by the database,
        # or arithmetic.
        REACHABLE = {
            "compute",
            "doctor",
            "glob",
            "grep",
            "job_status",
            "list_dir",
            "read_file",
            "session_search",
            "skill_list",
            "skill_load",
        }
        with every_tool() as tools:
            eligible = {
                n
                for n, t in tools.items()
                if getattr(t, "read_only", False)
                and not getattr(t, "dangerous", False)
                and not hasattr(t, "approval_hook")
            }
        self.assertEqual(
            eligible,
            REACHABLE,
            "a tool joined or left the prefetch — if it can block on a "
            "socket or a child, Esc cannot reach it and the pool waits",
        )


if __name__ == "__main__":
    unittest.main()

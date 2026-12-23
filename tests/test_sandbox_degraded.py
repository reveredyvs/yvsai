"""The degrade lever, and what the weaker fence it exposes still holds."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from yvsai.core import sandbox, seccomp

_FLAG = "YVSAI_SANDBOX_DEGRADE"
_ABI = "YVSAI_SANDBOX_FORCE_ABI"
_NOBW = "YVSAI_SANDBOX_FORCE_NO_BWRAP"
_NOSC = "YVSAI_SANDBOX_FORCE_NO_SECCOMP"
_ALL = (_FLAG, _ABI, _NOBW, _NOSC)


class _EnvCase(unittest.TestCase):
    """Restore every degrade var on the way out, by assignment."""

    def setUp(self) -> None:
        self._saved = {k: os.environ.get(k) for k in _ALL}

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _set(self, **kw: str) -> None:
        os.environ[_FLAG] = "1"
        for k, v in kw.items():
            os.environ[
                {"abi": _ABI, "no_bwrap": _NOBW, "no_seccomp": _NOSC}[k]
            ] = v


class TheLeverOnlyEverWeakens(_EnvCase):
    """Every field is one-directional: it can drop a capability, never add one."""

    def test_off_by_default(self):
        for k in _ALL:
            os.environ.pop(k, None)
        self.assertIsNone(sandbox.degrade())

    def test_the_flag_alone_is_not_a_force(self):
        os.environ[_FLAG] = "1"
        d = sandbox.degrade()
        self.assertIsNotNone(d)
        self.assertNotIn("abi", d)
        self.assertFalse(d["no_bwrap"])
        self.assertFalse(d["no_seccomp"])

    def test_forced_abi_lowers(self):
        real = self._real_abi()
        self._set(abi="1")
        self.assertEqual(sandbox.abi(), min(1, real))

    def test_forced_abi_cannot_raise(self):
        real = self._real_abi()
        self._set(abi="9")
        self.assertEqual(sandbox.abi(), real, "a force must never claim more")

    def test_forced_abi_zero_is_no_landlock(self):
        self._set(abi="0")
        self.assertEqual(sandbox.abi(), 0)
        self.assertFalse(sandbox.available())

    def test_an_unreadable_force_is_no_force(self):
        # Not a promotion: a typo must fall back to the real value,
        # never to the strongest
        real = self._real_abi()
        self._set(abi="banana")
        self.assertEqual(sandbox.abi(), real)

    def test_forced_no_bwrap(self):
        self._set(no_bwrap="1")
        self.assertFalse(sandbox.bwrap_available())

    def test_forced_no_seccomp(self):
        self._set(no_seccomp="1")
        self.assertFalse(seccomp.available())

    def test_a_force_never_appears_without_the_flag(self):
        # The master flag gates all of it: an ABI force with no flag is
        # inert, so a stray var cannot half-arm the lever.
        real = self._real_abi()  # clears every var, records the true ABI
        os.environ[_ABI] = "1"
        os.environ[_NOSC] = "1"
        self.assertEqual(sandbox.abi(), real, "no flag, no force")
        self.assertIsNone(sandbox.degrade())
        # Arm the flag and the same vars now bite.
        os.environ[_FLAG] = "1"
        self.assertEqual(sandbox.abi(), min(1, real))
        self.assertFalse(seccomp.available())

    def _real_abi(self) -> int:
        for k in _ALL:
            os.environ.pop(k, None)
        return sandbox.abi()


class TheBannerNamesEveryForcedField(_EnvCase):
    def test_empty_when_off(self):
        for k in _ALL:
            os.environ.pop(k, None)
        self.assertEqual(sandbox.degrade_banner(), "")

    def test_names_the_abi(self):
        self._set(abi="2")
        self.assertIn("ABI 2", sandbox.degrade_banner())

    def test_names_every_dropped_fence(self):
        self._set(abi="0", no_bwrap="1", no_seccomp="1")
        line = sandbox.degrade_banner()
        self.assertIn("bwrap forced off", line)
        self.assertIn("seccomp forced off", line)
        self.assertIn("weakened on purpose", line)

    def test_it_is_wired_into_boot(self):
        """Read off Session, not Repl."""
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session)
        self.assertIn("degrade_banner()", src)


def _real_abi() -> int:
    for k in _ALL:
        os.environ.pop(k, None)
    return sandbox.abi()


needs_landlock = unittest.skipUnless(_real_abi() > 0, "no landlock here")


class TheWriteFenceHoldsAllTheWayDown(_EnvCase):
    """Drive a real fenced child through the production `wrap()` path at each
    ABI the lever can force, and confirm the writes that MUST be denied stay
    denied all the way down to ABI 1."""

    _GUARANTEED = (
        ("plain write", "echo x > $OUT/p", "p"),
        ("symlink out", "ln -sf $OUT/t $ROOT/l; echo x > $ROOT/l", "t"),
    )

    def _abis(self) -> list[int]:
        real = _real_abi()
        return [a for a in (1, 2, 3, 5) if a <= real]

    def _run(self, script: str, forced: dict):
        root = Path(tempfile.mkdtemp())
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        (root / "src").write_text("keep")
        (out / "existing").write_text("data")
        script = script.replace("$OUT", str(out)).replace("$ROOT", str(root))
        self._set(**forced)
        argv = ["/bin/sh", "-c", script]
        wrapped = sandbox.wrap(argv, "workspace", [str(root)])
        p = subprocess.run(
            wrapped,
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(os.environ),
        )
        return root, out, p

    @needs_landlock
    def test_the_guaranteed_writes_stay_blocked_at_every_abi(self):
        for a in self._abis():
            for name, script, proof in self._GUARANTEED:
                with self.subTest(abi=a, escape=name):
                    _root, out, _p = self._run(script, {"abi": str(a)})
                    self.assertFalse(
                        (out / proof).exists(),
                        f"{name} escaped the fence at forced ABI {a}",
                    )

    @needs_landlock
    def test_truncate_of_an_outside_file_stays_blocked_at_every_abi(self):
        for a in self._abis():
            with self.subTest(abi=a):
                _root, out, _p = self._run(
                    ": > $OUT/existing", {"abi": str(a)}
                )
                self.assertEqual(
                    (out / "existing").read_text(),
                    "data",
                    f"truncate reached outside at forced ABI {a}",
                )

    @needs_landlock
    def test_report_what_the_lower_abis_stop_covering(self):
        """Prints a table; only fails if an op escapes at an ABI that DOES
        handle its right."""
        exotic = (
            ("rename out ", "mv $ROOT/src $OUT/moved", "moved", 2),
            ("hardlink out", "ln $ROOT/src $OUT/linked", "linked", 2),
        )
        rows = []
        for a in self._abis():
            for name, script, proof, guards_at in exotic:
                _root, out, _p = self._run(script, {"abi": str(a)})
                escaped = (out / proof).exists()
                rows.append(
                    f"    ABI {a}  {name}  {'ESCAPED' if escaped else 'blocked'}"
                )
                if a >= guards_at and escaped:
                    self.fail(
                        f"{name} escaped at ABI {a}, which handles its right"
                    )
        print("\n  what the clamp costs, measured here:\n" + "\n".join(rows))

    @unittest.skipUnless(
        sandbox.bwrap_available(), "no bwrap / no unprivileged userns"
    )
    def test_bwrap_alone_holds_writes_when_landlock_is_forced_off(self):
        """The never-exercised path: Landlock forced absent, bwrap real, so the
        `--ro-bind / /` namespace is the ONLY write fence."""
        _root, out, _p = self._run("echo x > $OUT/p", {"abi": "0"})
        self.assertFalse(
            (out / "p").exists(),
            "bwrap ro-bind did not hold writes with Landlock off",
        )

    def test_absent_everything_runs_unfenced_rather_than_refusing(self):
        """The invariant the plain-English 'both off -> refuse' inverts: ABSENT
        primitives run unfenced and announced; only present-but- FAILED
        refuses."""
        self._set(abi="0", no_bwrap="1", no_seccomp="1")
        argv = ["/bin/true"]
        self.assertIs(sandbox.wrap(argv, "workspace", ["/x"]), argv)

    def test_the_escapes_really_write_when_nothing_stops_them(self):
        """The control, for the same reason `test_skills` keeps one: with every
        fence forced absent `wrap()` runs the command unwrapped, so each escape
        MUST land its write."""
        for name, script, proof in self._GUARANTEED:
            with self.subTest(escape=name):
                _root, out, _p = self._run(
                    script,
                    {"abi": "0", "no_bwrap": "1", "no_seccomp": "1"},
                )
                self.assertTrue(
                    (out / proof).exists(),
                    f"{name} wrote nothing even with no fence at all",
                )


if __name__ == "__main__":
    unittest.main()

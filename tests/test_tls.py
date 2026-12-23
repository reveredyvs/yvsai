"""The CA store the compiled binary must find at runtime."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import tls  # noqa: E402


class FindingAStore(unittest.TestCase):
    def test_the_debian_bundle_is_first(self):
        # The miss that started this: Debian's path must be tried
        # before the RHEL one, or a machine with both loses its own
        # store.
        self.assertLess(
            tls.BUNDLES.index("/etc/ssl/certs/ca-certificates.crt"),
            tls.BUNDLES.index("/etc/pki/tls/certs/ca-bundle.crt"),
        )

    def test_find_bundle_returns_the_first_that_exists(self):
        d = Path(tempfile.mkdtemp(prefix="yvsai-tls-"))
        real = d / "real.pem"
        real.write_text("x")
        got = tls.find_bundle(candidates=(str(d / "nope.pem"), str(real)))
        self.assertEqual(got, str(real))

    def test_find_bundle_is_none_when_nothing_exists(self):
        self.assertIsNone(
            tls.find_bundle(candidates=("/no/such/a", "/no/such/b"))
        )


class Ensure(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-tls-"))
        self.store = self.dir / "host.pem"
        self.store.write_text("host bundle")
        self.vendored = self.dir / "cacert.pem"
        self.vendored.write_text("vendored bundle")

    def test_a_working_default_is_left_alone(self):
        env = {}
        got = tls.ensure(
            env=env, candidates=(str(self.store),), default_ok=lambda: True
        )
        self.assertIsNone(got)
        self.assertNotIn("SSL_CERT_FILE", env)

    def test_a_users_own_SSL_CERT_FILE_is_never_overridden(self):
        env = {"SSL_CERT_FILE": str(self.store)}
        got = tls.ensure(
            env=env, candidates=("/other",), default_ok=lambda: False
        )
        self.assertIsNone(got)
        self.assertEqual(env["SSL_CERT_FILE"], str(self.store))

    def test_a_broken_default_is_pointed_at_the_host_store(self):
        env = {}
        got = tls.ensure(
            env=env, candidates=(str(self.store),), default_ok=lambda: False
        )
        self.assertEqual(got, str(self.store))
        self.assertEqual(env["SSL_CERT_FILE"], str(self.store))

    def test_the_vendored_bundle_is_the_fallback(self):
        env = {}
        got = tls.ensure(
            env=env,
            candidates=("/no/such",),
            vendored=str(self.vendored),
            default_ok=lambda: False,
        )
        self.assertEqual(got, str(self.vendored))
        self.assertEqual(env["SSL_CERT_FILE"], str(self.vendored))

    def test_nothing_to_point_at_sets_nothing(self):
        env = {}
        got = tls.ensure(
            env=env, candidates=("/no/such",), default_ok=lambda: False
        )
        self.assertIsNone(got)
        self.assertNotIn("SSL_CERT_FILE", env)

    def test_a_stale_SSL_CERT_FILE_that_does_not_exist_is_replaced(self):
        env = {"SSL_CERT_FILE": "/gone.pem"}
        got = tls.ensure(
            env=env, candidates=(str(self.store),), default_ok=lambda: False
        )
        self.assertEqual(env["SSL_CERT_FILE"], str(self.store))


class TheRealDefaultCheck(unittest.TestCase):
    def test_default_ok_reads_the_ssl_layer(self):
        # A smoke over the real function: it returns a bool and does
        # not raise wherever the suite runs (the venv has a working
        # store).
        self.assertIsInstance(tls.default_ok(), bool)


if __name__ == "__main__":
    unittest.main()


class NoContextAtImport(unittest.TestCase):
    """`ensure()` runs in `main()`, after every module has been imported, and
    Python 3.12's `HTTPSHandler.__init__` builds its context when it is made.
    """

    def test_importing_the_program_builds_no_https_context(self):
        import subprocess

        probe = (
            "import http.client, importlib, pkgutil, ssl, sys\n"
            "made = []\n"
            # Where Python 3.12 builds it, and where 3.10 and 3.11 do.
            "where, name = http.client, '_create_https_context'\n"
            "if not hasattr(where, name):\n"
            "    where, name = ssl, '_create_default_https_context'\n"
            "real = getattr(where, name)\n"
            "def spy(*a, **k):\n"
            "    import traceback\n"
            "    made.append(traceback.format_stack(limit=6)[-3])\n"
            "    return real(*a, **k)\n"
            "setattr(where, name, spy)\n"
            "import yvsai.app\n"
            "for name in ('yvsai.backend.providers', 'yvsai.mcp.oauth',\n"
            "             'yvsai.core.fetching', 'yvsai.core.client'):\n"
            "    importlib.import_module(name)\n"
            "print(len(made))\n"
            "for m in made: print(m.strip())\n"
        )
        r = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(Path(__file__).resolve().parent.parent),
        )
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        lines = r.stdout.strip().splitlines()
        self.assertEqual(lines[0], "0", "\n".join(lines[1:]))

"""A signed-in server at work: the token sent, renewed when it runs out, and
the two states a refusal can leave a server in.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.oauth_stub import Stub, browse  # noqa: E402
from tests.test_mcp_oauth import _Keys  # noqa: E402
from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp import oauth as O  # noqa: E402
from yvsai.mcp.manager import Manager, Server  # noqa: E402
from yvsai.mcp.transport import Challenge, parse_challenge  # noqa: E402


class _Wired(unittest.TestCase):
    def setUp(self):
        from yvsai.backend import providers as prov

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        os.environ["YVSAI_HOME"] = tmp.name
        self.keys: dict[str, str] = {}
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = _Keys(self.keys)
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.mgr = Manager()
        self.addCleanup(self.mgr.shutdown)

    def signed_in(self):
        O.sign_in(
            "notes",
            self.stub.url,
            Challenge(),
            open_browser=lambda url: browse(url) or True,
            timeout=10,
        )

    def add(self, **kw) -> Server:
        spec = mcp_config.ServerSpec(name="notes", url=self.stub.url, **kw)
        self.mgr.servers["notes"] = Server(spec)
        self.mgr.start("notes")
        return self.mgr.servers["notes"]

    def echo(self) -> tuple[str, bool]:
        return self.mgr.call("notes", "echo", {"text": "hello"})


class TheEntrySaysItSignsIn(unittest.TestCase):
    def test_auth_is_read_and_written(self):
        spec = mcp_config._spec(
            "n", {"url": "https://x.example/mcp", "auth": "oauth"}
        )
        self.assertEqual(spec.auth, "oauth")
        self.assertEqual(spec.to_json()["auth"], "oauth")
        self.assertNotIn(
            "auth", mcp_config._spec("n", {"url": "https://x"}).to_json()
        )

    def test_a_stdio_server_never_signs_in_this_way(self):
        spec = mcp_config._spec("n", {"command": "x", "auth": "oauth"})
        self.assertEqual(spec.auth, "")


class ASignedInServerWorks(_Wired):
    def test_it_starts_and_calls_with_the_kept_token(self):
        self.signed_in()
        s = self.add(auth="oauth")
        self.assertEqual(s.error, "")
        self.assertEqual(self.echo(), ("hello", True))

    def test_an_expired_token_is_renewed_once_and_the_call_goes_through(self):
        self.signed_in()
        self.add(auth="oauth")
        self.stub.expire_all()
        self.assertEqual(self.echo(), ("hello", True))
        refreshes = [
            c
            for c in self.stub.token_calls
            if c["grant_type"] == "refresh_token"
        ]
        self.assertEqual(len(refreshes), 1)


class ARefreshThatWasRefusedNeedsSigningIn(_Wired):
    def test_mid_session(self):
        self.signed_in()
        s = self.add(auth="oauth")
        self.stub.expire_all()
        self.stub.refresh.clear()
        text, ok = self.echo()
        self.assertFalse(ok)
        self.assertIn("/mcp login notes", text)
        self.assertEqual(s.auth_state, "sign_in")

    def test_never_signed_in(self):
        s = self.add(auth="oauth")
        self.assertEqual(s.auth_state, "sign_in")
        self.assertIn("/mcp login notes", s.error)
        self.assertEqual(self.stub.token_calls, [])


class ARefreshThatCouldNotAskIsNotASignIn(_Wired):
    def test_it(self):
        self.signed_in()
        s = self.add(auth="oauth")
        self.stub.expire_all()
        self.stub.token_status = 503
        text, ok = self.echo()
        self.assertFalse(ok)
        self.assertNotIn("/mcp login", text)
        self.assertIn("127.0.0.1", text)
        self.assertEqual(s.auth_state, "")


class TwoStatesNotOne(_Wired):
    def test_no_token_and_a_challenge_naming_metadata_signs_in(self):
        s = self.add()
        self.assertEqual(s.auth_state, "sign_in")
        self.assertIn("/mcp login notes", s.error)
        self.assertTrue(s.auth_refused)

    def test_a_server_with_its_own_token_needs_a_token(self):
        self.keys["mcp.notes"] = "static"
        s = self.add(token="${secret:mcp.notes}")
        self.assertEqual(s.auth_state, "token")
        self.assertIn("/mcp token notes", s.error)
        self.assertNotIn("/mcp login", s.error)

    def test_a_challenge_naming_nothing_needs_a_token(self):
        self.stub.close()
        self.stub = Stub(challenge=False)
        self.addCleanup(self.stub.close)
        s = self.add()
        self.assertEqual(s.auth_state, "token")


class AScopeRefusalAsksForASignInThatCoversIt(_Wired):
    def test_the_state_and_the_scope(self):
        from yvsai.mcp import transport as T

        self.signed_in()
        s = self.add(auth="oauth")
        real = s.client.transport._post_once

        def refuse(msg, timeout):
            if msg.get("method") == "tools/call":
                raise T.ScopeRefused(
                    "notes: 403 — the token's scopes are not enough",
                    parse_challenge(
                        'Bearer error="insufficient_scope", scope="admin"'
                    ),
                )
            return real(msg, timeout)

        s.client.transport._post_once = refuse
        text, ok = self.echo()
        self.assertFalse(ok)
        self.assertEqual(s.auth_state, "scope")
        self.assertEqual(s.wanted_scope, "admin")
        self.assertIn("/mcp login notes", text)


class AScopeIsKeptAsScopeTokens(unittest.TestCase):
    def test_it(self):
        from types import SimpleNamespace as NS

        from yvsai.mcp import manager as M
        from yvsai.mcp.transport import ScopeRefused

        server = NS(challenge=None, auth_state="", wanted_scope="")
        raw = (
            'read "quoted" a\\b '
            + "x" * 300
            + " write\x07bell "
            + (" ".join(f"s{i}" for i in range(40)))
        )
        M._note_refusal(server, ScopeRefused("403", Challenge(scope=raw)))
        kept = server.wanted_scope.split()
        self.assertEqual(kept[0], "read")
        for word in ('"quoted"', "a\\b", "x" * 300, "write\x07bell"):
            self.assertNotIn(word, kept)
        self.assertLessEqual(len(kept), O.SCOPE_TOKENS)


class AGrantGoesOnlyWhereItWasMade(_Wired):
    def test_an_entry_moved_to_another_host(self):
        self.signed_in()
        other = Stub()
        self.addCleanup(other.close)
        seen = []
        spec = mcp_config.ServerSpec(name="notes", url=other.url, auth="oauth")
        self.mgr.servers["notes"] = Server(spec)

        import yvsai.mcp.http as H

        orig = H.HttpTransport._headers

        def spy(self_, msg):
            h = orig(self_, msg)
            seen.append(h.get("Authorization", ""))
            return h

        H.HttpTransport._headers = spy
        self.addCleanup(setattr, H.HttpTransport, "_headers", orig)
        self.mgr.start("notes")
        s = self.mgr.servers["notes"]
        self.assertFalse(any("at-1" in a for a in seen), seen)
        self.assertEqual(s.auth_state, "sign_in")
        self.assertIn("/mcp login notes", s.error)
        self.assertIn("another address", s.error)

    def test_plain_http_off_this_machine(self):
        from yvsai.mcp.oauth import Bearer, Grant, save_grant

        save_grant(
            "far",
            Grant(
                issuer="http://example.org",
                client_id="c",
                token_endpoint="http://example.org/token",
                resource="http://example.org/mcp",
                access_token="secret-token",
            ),
        )
        self.assertIsNone(Bearer("far", "http://example.org/mcp").token())
        self.assertIsNone(Bearer("far", "https://elsewhere.org/mcp").token())


if __name__ == "__main__":
    unittest.main()

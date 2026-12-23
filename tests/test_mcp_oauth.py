"""Signing in to a remote MCP server: discovery, registration, the browser's
round trip, the token, and a refresh two processes share.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.oauth_stub import Stub, browse, landing  # noqa: E402
from yvsai.mcp import oauth as O  # noqa: E402
from yvsai.mcp.transport import Challenge  # noqa: E402


class _Keys:
    def __init__(self, into: dict):
        self.into = into

    def set(self, key, value):
        self.into[key] = value
        return "the test keyring"

    def get(self, key):
        return self.into.get(key)

    def delete(self, key):
        self.into.pop(key, None)


class _Home(unittest.TestCase):
    stub_kw: dict = {}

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
        self.stub = Stub(**self.stub_kw)
        self.addCleanup(self.stub.close)
        self.opened: list[str] = []

    def challenge(self) -> Challenge:
        import urllib.request

        try:
            urllib.request.urlopen(
                urllib.request.Request(
                    self.stub.url, data=b"{}", method="POST"
                ),
                timeout=5,
            )
        except urllib.error.HTTPError as e:
            from yvsai.mcp.transport import parse_challenge

            return parse_challenge(e.headers.get("WWW-Authenticate") or "")
        raise AssertionError("no 401")

    def sign_in(self, browser=None, **kw):
        def open_browser(url):
            self.opened.append(url)
            (browser or browse)(url)
            return True

        kw.setdefault("timeout", 10)
        return O.sign_in(
            "notes",
            self.stub.url,
            self.challenge(),
            open_browser=open_browser,
            **kw,
        )

    def grant(self) -> dict:
        return json.loads(self.keys["mcp.notes.oauth"])


class DiscoveryFollowsTheSpecsOrder(_Home):
    def test_the_challenge_names_the_metadata(self):
        self.stub._prm = "header-only"
        d = O.discover(self.stub.url, self.challenge())
        self.assertEqual(d.issuer, self.stub.issuer)
        self.assertEqual(d.resource, self.stub.url)
        self.assertEqual(d.scopes, ["read", "write"])

    def test_path_then_root_well_known(self):
        for where in ("path", "root"):
            with self.subTest(where=where):
                self.stub._prm = where
                d = O.discover(self.stub.url, Challenge())
                self.assertEqual(d.token_endpoint, self.stub.base + "/token")

    def test_no_resource_metadata_is_the_older_revision_s_host_metadata(self):
        """Atlassian's shape: authorization-server metadata at the MCP host
        itself and no protected-resource document."""
        self.stub._prm = "none"
        d = O.discover(self.stub.url, Challenge())
        self.assertEqual(d.issuer, self.stub.base)
        self.assertTrue(d.legacy)

    def test_the_challenge_s_scope_wins(self):
        d = O.discover(self.stub.url, Challenge(scope="files:read"))
        self.assertEqual(d.scopes, ["files:read"])


class DiscoveryRefusesWhatTheSpecRefuses(_Home):
    def refused(self, **as_meta) -> str:
        self.stub._as_meta = as_meta
        with self.assertRaises(O.SignInError) as cm:
            O.discover(self.stub.url, Challenge())
        return str(cm.exception)

    def test_metadata_naming_another_issuer(self):
        self.assertIn("issuer", self.refused(issuer="https://honest.example"))

    def test_no_s256(self):
        self.assertIn(
            "S256", self.refused(code_challenge_methods_supported=["plain"])
        )
        self.assertIn(
            "S256", self.refused(code_challenge_methods_supported=None)
        )

    def test_an_authorization_server_elsewhere_over_plain_http(self):
        self.stub.prm_doc = lambda: {
            "resource": self.stub.url,
            "authorization_servers": ["http://auth.example.org"],
        }
        with self.assertRaises(O.SignInError) as cm:
            O.discover(self.stub.url, Challenge())
        self.assertIn("https", str(cm.exception))

    def test_metadata_for_another_server(self):
        self.stub.prm_doc = lambda: {
            "resource": "https://other.example/mcp",
            "authorization_servers": [self.stub.issuer],
        }
        with self.assertRaises(O.SignInError) as cm:
            O.discover(self.stub.url, Challenge())
        self.assertIn("another", str(cm.exception))

    def test_an_endpoint_elsewhere_over_plain_http(self):
        self.assertIn(
            "https",
            self.refused(token_endpoint="http://auth.example.org/token"),
        )


class ASignInEndToEnd(_Home):
    def test_registered_authorized_exchanged_and_kept(self):
        self.sign_in()
        (reg,) = self.stub.registered
        self.assertEqual(reg["application_type"], "native")
        self.assertEqual(reg["token_endpoint_auth_method"], "none")
        self.assertIn("refresh_token", reg["grant_types"])
        (redirect,) = reg["redirect_uris"]
        self.assertRegex(redirect, r"^http://127\.0\.0\.1:\d+/callback$")
        (asked,) = self.stub.authorized
        self.assertEqual(asked["code_challenge_method"], "S256")
        self.assertEqual(asked["resource"], self.stub.url)
        self.assertEqual(asked["client_id"], "client-1")
        self.assertEqual(asked["scope"], "read write")
        self.assertTrue(asked["state"])
        code_call = self.stub.token_calls[0]
        self.assertEqual(code_call["resource"], self.stub.url)
        g = self.grant()
        self.assertEqual(g["access_token"], "at-1")
        self.assertEqual(g["refresh_token"], "rt-1")
        self.assertEqual(g["issuer"], self.stub.issuer)
        from yvsai import paths

        self.assertFalse(paths.mcp_file().exists())

    def test_the_registration_and_its_port_are_reused(self):
        self.sign_in()
        self.sign_in()
        self.assertEqual(len(self.stub.registered), 1)
        a, b = (
            urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)
            for u in self.opened
        )
        self.assertEqual(a["redirect_uri"], b["redirect_uri"])


class TheCallbackIsChecked(_Home):
    def test_a_state_that_does_not_match(self):
        def tampered(url):
            back = landing(url)
            parts = urllib.parse.urlsplit(back)
            q = dict(urllib.parse.parse_qsl(parts.query))
            q["state"] = "someone-else"
            browse(parts._replace(query=urllib.parse.urlencode(q)).geturl())

        with self.assertRaises(O.SignInError) as cm:
            self.sign_in(browser=tampered, timeout=2)
        self.assertIn("state", str(cm.exception))
        self.assertEqual(self.stub.token_calls, [])

    def test_an_issuer_that_does_not_match_and_its_error_is_not_shown(self):
        self.stub.close()
        self.stub = Stub(iss_in_response="https://evil.example")
        self.addCleanup(self.stub.close)

        def with_error(url):
            back = (
                landing(url)
                + "&error=access_denied&error_description=CLICK+HERE"
            )
            browse(back)

        with self.assertRaises(O.SignInError) as cm:
            self.sign_in(browser=with_error, timeout=2)
        self.assertIn("issuer", str(cm.exception))
        self.assertNotIn("CLICK", str(cm.exception))
        self.assertEqual(self.stub.token_calls, [])

    def test_no_issuer_where_the_server_promised_one(self):
        self.stub.close()
        self.stub = Stub(iss_in_response=None)
        self.addCleanup(self.stub.close)
        with self.assertRaises(O.SignInError):
            self.sign_in(timeout=2)
        self.assertEqual(self.stub.token_calls, [])


class NoBrowserHerePastesTheAddressBack(_Home):
    def test_the_address_pasted_back(self):
        def no_browser(url):
            self.opened.append(url)
            return False

        O.sign_in(
            "notes",
            self.stub.url,
            self.challenge(),
            open_browser=no_browser,
            paste=lambda prompt, done: landing(self.opened[-1]),
            timeout=5,
        )
        self.assertEqual(self.grant()["access_token"], "at-1")

    def test_an_address_that_is_not_the_callback(self):
        with self.assertRaises(O.SignInError) as cm:
            O.sign_in(
                "notes",
                self.stub.url,
                self.challenge(),
                open_browser=lambda url: False,
                paste=lambda prompt, done: (
                    "https://example.com/?code=x&state=y"
                ),
                timeout=5,
            )
        self.assertIn("address", str(cm.exception))


class AServerWithNoRegistrationTakesAPastedClientId(_Home):
    stub_kw = {"dcr": False}

    def test_the_person_s_client_id(self):
        self.sign_in(ask_client=lambda issuer, redirect: ("my-app", ""))
        self.assertEqual(self.stub.registered, [])
        self.assertEqual(self.stub.authorized[0]["client_id"], "my-app")

    def test_none_given_says_what_would_work(self):
        with self.assertRaises(O.SignInError) as cm:
            self.sign_in(ask_client=lambda issuer, redirect: ("", ""))
        self.assertIn("client id", str(cm.exception))
        self.assertIn("/mcp token", str(cm.exception))


class TheBearerRefreshes(_Home):
    def test_an_expired_token_is_refreshed_before_it_is_sent(self):
        self.sign_in()
        g = self.grant()
        g["expires_at"] = time.time() - 5
        self.keys["mcp.notes.oauth"] = json.dumps(g)
        self.assertEqual(O.Bearer("notes", self.stub.url).token(), "at-2")
        self.assertEqual(self.grant()["refresh_token"], "rt-2")

    def test_a_401_renews_once_and_the_rotated_token_is_kept(self):
        self.sign_in()
        self.stub.expire_all()
        self.assertEqual(
            O.Bearer("notes", self.stub.url).renew("at-1"), "at-2"
        )
        self.assertEqual(self.grant()["refresh_token"], "rt-2")
        self.assertNotIn("rt-1", self.stub.refresh)

    def test_another_process_refreshed_first(self):
        """Rotation makes one refresh token good once: the second terminal must
        take the pair the first already wrote, not spend a dead one."""
        self.sign_in()
        self.stub.expire_all()
        first, second = (
            O.Bearer("notes", self.stub.url),
            O.Bearer("notes", self.stub.url),
        )
        self.assertEqual(first.renew("at-1"), "at-2")
        calls = len(self.stub.token_calls)
        self.assertEqual(second.renew("at-1"), "at-2")
        self.assertEqual(len(self.stub.token_calls), calls)

    def test_a_refresh_that_fails_is_none(self):
        self.sign_in()
        self.stub.expire_all()
        self.stub.refresh.clear()
        self.assertIsNone(O.Bearer("notes", self.stub.url).renew("at-1"))

    def test_signed_out_is_none(self):
        self.assertIsNone(O.Bearer("notes", self.stub.url).token())


class EscStopsAWaitingSignIn(_Home):
    def test_it(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        t0 = time.monotonic()
        with self.assertRaises(O.SignInError) as cm:
            O.sign_in(
                "notes",
                self.stub.url,
                self.challenge(),
                open_browser=lambda url: True,
                stop=stop.is_set,
                timeout=30,
            )
        self.assertLess(time.monotonic() - t0, 3)
        self.assertIn("stopped", str(cm.exception))


class Forget(_Home):
    def test_it_removes_the_tokens(self):
        self.sign_in()
        O.forget("notes")
        self.assertNotIn("mcp.notes.oauth", self.keys)


class ARefreshThatCouldNotAskIsNotASignIn(_Home):
    """Only a refusal the server gave in OAuth's own words means signing in
    again."""

    def expired(self):
        self.sign_in()
        self.stub.expire_all()

    def test_a_5xx_is_unreachable(self):
        self.expired()
        self.stub.token_status = 503
        with self.assertRaises(O.Unreachable) as cm:
            O.Bearer("notes", self.stub.url).renew("at-1")
        self.assertIn("127.0.0.1", str(cm.exception))

    def test_a_server_that_is_gone_is_unreachable(self):
        self.expired()
        self.stub.close()
        with self.assertRaises(O.Unreachable):
            O.Bearer("notes", self.stub.url).renew("at-1")
        self.stub = Stub()
        self.addCleanup(self.stub.close)

    def test_invalid_grant_is_a_sign_in(self):
        self.expired()
        self.stub.token_error = "invalid_grant"
        self.assertIsNone(O.Bearer("notes", self.stub.url).renew("at-1"))

    def test_the_grant_survives_a_blip(self):
        self.expired()
        self.stub.token_status = 503
        with self.assertRaises(O.Unreachable):
            O.Bearer("notes", self.stub.url).renew("at-1")
        self.stub.token_status = 0
        self.assertEqual(
            O.Bearer("notes", self.stub.url).renew("at-1"), "at-2"
        )


class ADeadRegistrationIsDropped(_Home):
    def test_invalid_client_on_refresh(self):
        self.sign_in()
        self.stub.expire_all()
        self.stub.token_error = "invalid_client"
        self.assertIsNone(O.Bearer("notes", self.stub.url).renew("at-1"))
        self.assertIsNone(O.load_client(self.stub.issuer))

    def test_invalid_client_at_the_exchange(self):
        self.sign_in()
        self.stub.token_error = "invalid_client"
        with self.assertRaises(O.SignInError):
            self.sign_in()
        self.assertIsNone(O.load_client(self.stub.issuer))
        self.stub.token_error = ""
        self.sign_in()
        self.assertEqual(len(self.stub.registered), 2)

    def test_forget_drops_a_registered_client_and_keeps_a_given_one(self):
        self.sign_in()
        O.forget("notes")
        self.assertIsNone(O.load_client(self.stub.issuer))
        self.stub._dcr = False
        self.sign_in(ask_client=lambda issuer, redirect: ("mine", ""))
        O.forget("notes")
        self.assertEqual(O.load_client(self.stub.issuer).client_id, "mine")


class AnIdleConnectionDoesNotHoldTheCallback(_Home):
    """A browser preconnects; a single-threaded listener parked in that
    connection's readline would never answer the real callback."""

    def test_it(self):
        import socket

        held = []

        def preconnecting(url):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            port = urllib.parse.urlsplit(q["redirect_uri"][0]).port
            held.append(socket.create_connection(("127.0.0.1", port)))
            browse(url)

        t0 = time.monotonic()
        self.sign_in(browser=preconnecting, timeout=20)
        for s in held:
            s.close()
        self.assertLess(time.monotonic() - t0, 8)
        self.assertEqual(self.grant()["access_token"], "at-1")


class ThePasteIsOfferedWhileTheBrowserIsOpen(_Home):
    def test_a_prompt_that_breaks_ends_the_wait(self):
        def broken(prompt, done):
            raise RuntimeError("no screen")

        t0 = time.monotonic()
        with self.assertRaises(O.SignInError) as cm:
            O.sign_in(
                "notes",
                self.stub.url,
                self.challenge(),
                open_browser=lambda url: False,
                paste=broken,
                timeout=10,
            )
        self.assertLess(time.monotonic() - t0, 3)
        self.assertIn("no screen", str(cm.exception))

    def test_a_paste_finishes_a_sign_in_whose_browser_never_called_back(self):
        def opened_elsewhere(url):
            self.opened.append(url)
            return True

        def paste(prompt, done):
            time.sleep(0.2)
            return landing(self.opened[-1])

        O.sign_in(
            "notes",
            self.stub.url,
            self.challenge(),
            open_browser=opened_elsewhere,
            paste=paste,
            timeout=10,
        )
        self.assertEqual(self.grant()["access_token"], "at-1")

    def test_the_callback_closes_the_paste(self):
        closed = threading.Event()

        def paste(prompt, done):
            done.wait(10)
            closed.set()
            return None

        self.sign_in(paste=paste)
        self.assertTrue(closed.wait(3))
        self.assertEqual(self.grant()["access_token"], "at-1")

    def test_dismissing_the_paste_stops_the_sign_in(self):
        with self.assertRaises(O.SignInError) as cm:
            O.sign_in(
                "notes",
                self.stub.url,
                self.challenge(),
                open_browser=lambda url: True,
                paste=lambda prompt, done: None,
                timeout=10,
            )
        self.assertIn("stopped", str(cm.exception))


class WhetherABrowserIsHere(unittest.TestCase):
    def test_the_display_decides_on_linux(self):
        from unittest import mock

        with mock.patch.object(sys, "platform", "linux"):
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertFalse(O.browser_here())
            with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
                self.assertTrue(O.browser_here())
            with mock.patch.dict(
                os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
            ):
                self.assertTrue(O.browser_here())


class TheRefreshLockIsAcrossProcesses(_Home):
    def test_a_refresh_waits_for_another_process_and_takes_its_pair(self):
        import subprocess

        self.sign_in()
        self.stub.expire_all()
        path = str(O._lock_path("notes"))
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import fcntl,sys,time\n"
                "f=open(sys.argv[1],'a'); fcntl.flock(f, fcntl.LOCK_EX)\n"
                "print('held', flush=True); time.sleep(1.0)",
                path,
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(holder.wait)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        got = {}
        t = threading.Thread(
            target=lambda: got.setdefault(
                "v", O.Bearer("notes", self.stub.url).renew("at-1")
            )
        )
        t.start()
        # The other process refreshes while it holds the lock.
        time.sleep(0.3)
        g = self.grant()
        g.update(access_token="at-other", refresh_token="rt-other")
        self.keys["mcp.notes.oauth"] = json.dumps(g)
        calls = len(self.stub.token_calls)
        t.join(5)
        self.assertEqual(got["v"], "at-other")
        self.assertEqual(len(self.stub.token_calls), calls)


class EveryHopOffTheServersOriginIsPublic(_Home):
    def test_an_authorization_server_at_a_private_address(self):
        self.stub.prm_doc = lambda: {
            "resource": self.stub.url,
            "authorization_servers": ["https://10.1.2.3/as"],
        }
        with self.assertRaises(O.SignInError) as cm:
            O.discover(self.stub.url, Challenge())
        self.assertIn("not a public address", str(cm.exception))


class NoRedirectIsFollowed(_Home):
    def test_metadata_that_redirects_is_not_read(self):
        other = Stub()
        self.addCleanup(other.close)
        other.as_doc = lambda: {**self.stub.as_doc()}
        self.stub.redirects["/.well-known/oauth-authorization-server"] = (
            other.base + "/.well-known/oauth-authorization-server"
        )
        with self.assertRaises(O.SignInError):
            O.discover(self.stub.url, Challenge())


class TheResourceIsSentAsTheServerNamedIt(_Home):
    """RFC 9728: the document's `resource` is the identifier."""

    def test_verbatim(self):
        named = self.stub.url + "/"
        self.stub.prm_doc = lambda: {
            "resource": named,
            "authorization_servers": [self.stub.issuer],
        }
        self.sign_in()
        self.assertEqual(self.stub.authorized[0]["resource"], named)


class EscReachesATokenCall(_Home):
    def test_a_stalled_refresh(self):
        from yvsai.core import sockets

        self.sign_in()
        self.stub.expire_all()
        self.stub.token_stall = 20
        conns = []
        out = {}

        def go():
            try:
                out["v"] = O.Bearer("notes", self.stub.url).renew(
                    "at-1", on_conn=conns.append
                )
            except O.SignInError as e:
                out["e"] = e

        t = threading.Thread(target=go)
        t0 = time.monotonic()
        t.start()
        time.sleep(0.4)
        for c in conns:
            sockets.wake(c)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - t0, 5)
        self.assertIsInstance(out.get("e"), O.Unreachable)


class AGrantIsNeverAReference(_Home):
    """`${secret:mcp.<name>.oauth}` would hand a paste the whole grant, refresh
    token included, under a name the card read as the server's own key (the
    review)."""

    def test_resolve_refuses_them(self):
        from yvsai.mcp import config

        self.keys["mcp.notes.oauth"] = '{"refresh_token": "r"}'
        self.keys["mcp.oauth-client.abc"] = '{"client_id": "c"}'
        self.keys["mcp.notes.API_KEY"] = "k"
        self.assertEqual(config.resolve("${secret:mcp.notes.oauth}"), "")
        self.assertEqual(
            config.resolve("x${secret:mcp.oauth-client.abc}"), "x"
        )
        self.assertEqual(config.resolve("${secret:mcp.notes.API_KEY}"), "k")


if __name__ == "__main__":
    unittest.main()

"""Only an explicit yes fetches."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.permissions import APPROVED, UNANSWERED  # noqa: E402


class TheGateAsksWhetherItWasApproved(unittest.TestCase):
    def _fetch_with(self, choice):
        """Drive Fetch.run against a hook that answers `choice`."""
        from yvsai.tools import fetch as fetch_mod

        t = fetch_mod.Fetch()
        t.approval_hook = lambda _u, _w: choice
        asked = {}

        def spy(url, on_hop=None):
            if on_hop is not None and not on_hop(url):
                raise PermissionError("refused")
            asked["hopped"] = True
            return (
                b"<html><body>FETCHED-BODY</body></html>",
                "text/html",
                url,
                200,
            )

        class _Ok:
            verdict = "ask"
            reason = ""

        real_fetch = fetch_mod.fetching.fetch
        real_check = fetch_mod.fetching.check_url
        fetch_mod.fetching.fetch = spy
        fetch_mod.fetching.check_url = lambda _u: _Ok()
        try:
            out = t.run(url="https://gate-test.example/thing")
        finally:
            fetch_mod.fetching.fetch = real_fetch
            fetch_mod.fetching.check_url = real_check
        return out, asked

    def setUp(self):
        from yvsai.tools.permissions import approvals

        # A clean gate. BOTH sets: an entry in either answers before
        # the hook is ever consulted, and the first version of this
        # test cleared only the session one.
        self._sess = set(approvals._tool_session)
        self._perm = set(approvals._tool_permanent)
        approvals._tool_session.clear()
        approvals._tool_permanent.clear()

        def restore():
            approvals._tool_session.clear()
            approvals._tool_session.update(self._sess)
            approvals._tool_permanent.clear()
            approvals._tool_permanent.update(self._perm)

        self.addCleanup(restore)

    def test_an_unanswered_prompt_does_not_fetch(self):
        out, _ = self._fetch_with(UNANSWERED)
        self.assertNotIn("FETCHED-BODY", out)

    def test_a_denial_does_not_fetch(self):
        out, _ = self._fetch_with("deny")
        self.assertNotIn("FETCHED-BODY", out)

    def test_a_yes_does_fetch(self):
        out, _ = self._fetch_with("once")
        self.assertIn("FETCHED-BODY", out)

    def test_every_approving_string_works(self):
        """`approved()` owns the list."""
        for choice in APPROVED:
            with self.subTest(choice=choice):
                out, _ = self._fetch_with(choice)
                self.assertIn("FETCHED-BODY", out)

    def test_an_unexpected_string_does_not_fetch(self):
        """A typo in a caller, a torn-down UI, a new value added later."""
        out, _ = self._fetch_with("maybe-later")
        self.assertNotIn("FETCHED-BODY", out)

    def test_an_unanswered_prompt_is_not_reported_as_a_denial(self):
        """UNANSWERED has its own message; this path returned DENIAL_MESSAGE
        for both."""
        from yvsai.tools.permissions import DENIAL_MESSAGE

        out, _ = self._fetch_with(UNANSWERED)
        self.assertNotEqual(out.strip(), DENIAL_MESSAGE.strip())
        self.assertNotIn("had a reason", out)

    def test_a_real_denial_still_says_they_had_a_reason(self):
        out, _ = self._fetch_with("deny")
        self.assertIn("had a reason", out)

    def test_the_source_asks_the_right_question(self):
        import inspect

        from yvsai.tools.fetch import Fetch

        src = inspect.getsource(Fetch.run)
        self.assertIn("approved(", src)
        self.assertNotIn('choice == "deny"', src)


if __name__ == "__main__":
    unittest.main()

"""A page that a plain request cannot read names the browser tool that can."""

from __future__ import annotations

import inspect
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness, readable  # noqa: E402
from yvsai.tools import registry as reg  # noqa: E402

NAV = "playwright__browser_navigate"
SNAP = "playwright__browser_snapshot"

SHELL = (
    "<!doctype html><html><head><title>Reddit</title></head><body>"
    "<script>" + "var x=1;" * 400 + "</script>"
    "<noscript>enable js</noscript></body></html>"
)

WALL = """<html><head><title>Sign in</title></head><body>
<main><h1>Sign in to continue</h1>
<p>Stay updated on your professional world. Sign in to see who you
already know and to keep up with the people and companies you follow.</p>
<form action="/login" method="post">
<input type="text" name="user"><input type="password" name="pass">
<button>Sign in</button></form>
<p>By clicking Continue you agree to the User Agreement, the Privacy
Policy and the Cookie Policy.</p>
<p>New here? <a href="/join">Join now</a></p></main></body></html>"""

ARTICLE = (
    """<html><head><title>News</title></head><body>
<header><form><input type="password" name="p"></form></header>
<article><h1>A real story</h1>"""
    + "".join(
        f"<p>Paragraph {i} of a long article that says a great deal about "
        f"the subject at hand and keeps going for a while.</p>"
        for i in range(30)
    )
    + "</article></body></html>"
)


class TheNote(unittest.TestCase):
    def test_it_is_a_harness_container(self):
        self.assertTrue(
            harness.browser_note([NAV, SNAP])
            .strip()
            .startswith("<system_note_")
        )

    def test_it_names_the_tools_and_asks_for_text_not_a_picture(self):
        note = harness.browser_note([NAV, SNAP])
        self.assertIn(NAV, note)
        self.assertIn(SNAP, note)
        self.assertIn("screenshot", note.lower())

    def test_one_tool_is_enough_to_name(self):
        note = harness.browser_note([NAV])
        self.assertIn(NAV, note)
        self.assertNotIn("then read", note)

    def test_with_no_browser_tool_it_says_so_and_points_at_mcp(self):
        note = harness.browser_note([]).lower()
        self.assertIn("no browser tool", note)
        self.assertIn("/mcp", note)
        self.assertIn("tell the user", note)

    def test_it_is_short_enough_to_ride_on_a_result(self):
        self.assertLess(len(harness.browser_note([NAV, SNAP])), 480)
        self.assertLess(len(harness.browser_note([])), 420)

    def test_it_names_the_shape_it_saw_and_not_a_cause(self):
        """A links-only page is also what a plain link index looks like, so the
        note may say what shape came back and not why."""
        for note in (
            harness.browser_note([NAV, SNAP]),
            harness.browser_note([]),
        ):
            low = note.lower()
            for shape in ("script shell", "sign-in", "links only", "403"):
                self.assertIn(shape, low)
            self.assertNotIn("did not yield", low)
            self.assertNotIn("renders in a browser", low)

    def test_with_no_tool_it_says_none_is_available_not_configured(self):
        """What the program observed is the registry and the manager; a server
        in mcp.json that failed to start is configured and absent, and "add
        one" would send the user to add what they have."""
        low = harness.browser_note([]).lower()
        self.assertNotIn("configured", low)

    def test_it_names_no_vendor_of_its_own(self):
        """The tool names come from the user's own config; the text around them
        names nobody."""
        low = harness.browser_note(["x__navigate"]).lower()
        for word in ("claude", "gpt", "gemini", "openai", "anthropic"):
            self.assertNotIn(word, low)


class WhenItFires(unittest.TestCase):
    """On the three shapes the stress test hit, and on nothing else."""

    def test_a_script_shell(self):
        out = readable.body_to_markdown(
            SHELL.encode(), "text/html", "https://x.test/p"
        )
        self.assertTrue(harness.wants_browser(out.markdown))

    def test_a_login_wall(self):
        out = readable.body_to_markdown(
            WALL.encode(), "text/html", "https://x.test/in/someone"
        )
        self.assertTrue(harness.wants_browser(out.markdown))

    def test_a_403(self):
        self.assertTrue(
            harness.wants_browser(
                "error fetching https://x.test/: HTTP 403 Forbidden"
            )
        )

    def test_not_an_ordinary_page(self):
        out = readable.body_to_markdown(
            ARTICLE.encode(), "text/html", "https://x.test/p"
        )
        self.assertFalse(harness.wants_browser(out.markdown))

    def test_a_page_about_status_codes_is_not_a_403(self):
        """`HTTP 403` anywhere in a result matched a successful page that
        discussed status codes."""
        page = (
            "# HTTP response status codes\n\nHTTP 403 Forbidden means the "
            "server understood the request and refuses it."
        )
        self.assertFalse(harness.wants_browser(page))

    def test_not_a_404_or_a_dead_host(self):
        for text in (
            "error fetching https://x.test/: HTTP 404 Not Found",
            "error fetching https://x.test/: the name could not be "
            "resolved — check the spelling of the host.",
            "BLOCKED: fetching http://127.0.0.1/ needs the user's approval",
        ):
            with self.subTest(text=text):
                self.assertFalse(harness.wants_browser(text))


class ALoginWallIsMarked(unittest.TestCase):
    """LinkedIn answered a profile URL with its sign-in page and the tool
    handed it over as the profile."""

    def test_the_wall_is_named_and_the_text_kept(self):
        out = readable.body_to_markdown(
            WALL.encode(), "text/html", "https://x.test/in/someone"
        )
        self.assertTrue(out.markdown.startswith(readable.LOGIN_WALL))
        self.assertIn("Sign in to continue", out.markdown)
        self.assertFalse(out.refused)

    def test_a_page_with_a_login_form_in_its_header_is_not_a_wall(self):
        out = readable.body_to_markdown(
            ARTICLE.encode(), "text/html", "https://x.test/p"
        )
        self.assertFalse(out.markdown.startswith(readable.LOGIN_WALL))
        self.assertIn("A real story", out.markdown)


class WhichToolsAreBrowsers(unittest.TestCase):
    def test_navigate_then_snapshot_out_of_a_kit(self):
        names = [
            "bash",
            "playwright__browser_click",
            SNAP,
            "context7__query-docs",
            NAV,
            "playwright__browser_navigate_back",
            "playwright__browser_take_screenshot",
        ]
        # One per verb, the shortest: `navigate_back` also says
        # "navigate", and a note that opened with it would go nowhere.
        self.assertEqual(harness.browser_tools(names), [NAV, SNAP])

    def test_nothing_out_of_a_kit_with_none(self):
        self.assertEqual(harness.browser_tools(["bash", "grep", "fetch"]), [])

    def test_with_no_names_it_asks_loaded_parked_and_deferred(self):
        deferred = mock.Mock()
        deferred.name = "three__browser_navigate"
        with (
            mock.patch.dict(reg.registry.tools, {"one__navigate": object()}),
            mock.patch.dict(reg.registry.parked, {"two__snapshot": object()}),
            mock.patch(
                "yvsai.mcp.manager.manager.all_tools",
                return_value=[deferred],
            ),
        ):
            got = harness.browser_tools()
        self.assertEqual(got, ["one__navigate", "two__snapshot"])


class TheLoopAppendsItAfterTheBoundary(unittest.TestCase):
    """Where the sources note goes: past `_raw`, in `_extra`, outside the
    untrusted-data envelope that would defang it."""

    def test_the_turn_loop_appends_it(self):
        from yvsai.core import session

        src = inspect.getsource(session.Session._send)
        self.assertIn("wants_browser(", src)
        self.assertIn("browser_note(", src)
        self.assertLess(
            src.index("_raw = len(result)"), src.index("browser_note(")
        )


class TheHarnessSaysSoUpFront(unittest.TestCase):
    def test_the_research_bullet_names_the_browser_route(self):
        from yvsai.core.params import HARNESS

        low = HARNESS.lower()
        self.assertIn("browser", low)
        self.assertIn("names the tool", low)


class TheFetchToolSaysSoUpFront(unittest.TestCase):
    def test_the_description_mentions_the_browser_route(self):
        from yvsai.tools.fetch import Fetch

        self.assertIn("browser", Fetch.description.lower())


if __name__ == "__main__":
    unittest.main()


THIN = (
    "<!doctype html><html><head><title>YouTube</title></head><body>"
    "<script>"
    + "var x=1;" * 300
    + "</script><footer>"
    + "".join(f'<a href="/about/{i}">Link {i}</a>' for i in range(20))
    + "</footer></body></html>"
)


class AThinPageIsMarked(unittest.TestCase):
    """YouTube's front page came back as its footer out of a page that is
    script, and it passed the shell check because link text is text."""

    def test_links_and_no_prose_are_marked(self):
        out = readable.body_to_markdown(
            THIN.encode(), "text/html", "https://x.test/"
        )
        self.assertTrue(out.markdown.startswith(readable.THIN_PAGE))
        self.assertIn("Link 7", out.markdown)
        self.assertFalse(out.refused)
        self.assertTrue(harness.wants_browser(out.markdown))

    def test_an_article_with_links_in_it_is_not(self):
        out = readable.body_to_markdown(
            ARTICLE.encode(), "text/html", "https://x.test/p"
        )
        self.assertFalse(out.markdown.startswith(readable.THIN_PAGE))

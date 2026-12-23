"""What kind of call this is, on the wire."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from yvsai.core.client import KIND_HEADER, ChatClient

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"


class TestTheHeaderIsBuilt(unittest.TestCase):
    def setUp(self):
        self.c = ChatClient(base_url="http://x/v1", api_key="k")

    def test_a_kind_becomes_a_header(self):
        self.assertEqual(
            self.c._headers("compaction")[KIND_HEADER], "compaction"
        )

    def test_no_kind_sends_no_header(self):
        # Absent rather than empty: a llama-server or a provider that
        # is not our gateway has no business receiving a field it
        # cannot read
        self.assertNotIn(KIND_HEADER, self.c._headers())

    def test_it_cannot_displace_the_credential(self):
        h = self.c._headers("turn")
        self.assertEqual(h["Authorization"], "Bearer k")
        self.assertEqual(h["Content-Type"], "application/json")

    def test_extra_headers_cannot_forge_it(self):
        # extra_headers is config, and config that can relabel a call
        # is config that can hide what it spent.
        c = ChatClient(
            base_url="http://x/v1",
            api_key="k",
            extra_headers={KIND_HEADER: "turn"},
        )
        self.assertEqual(c._headers("advisor")[KIND_HEADER], "advisor")

    def test_a_kind_is_bounded(self):
        # The gateway stores 32 characters. Sending more is sending
        # something that will be silently cut.
        h = self.c._headers("x" * 100)
        self.assertLessEqual(len(h[KIND_HEADER]), 32)

    def test_a_newline_cannot_smuggle_a_second_header(self):
        h = self.c._headers("turn\r\nX-Injected: yes")
        self.assertNotIn("\n", h[KIND_HEADER])
        self.assertNotIn("\r", h[KIND_HEADER])


class TestEveryCallSaysWhatItIs(unittest.TestCase):
    """A ninth call site would bill itself as a turn and say nothing."""

    KNOWN = {
        "turn",
        "compaction",
        "advisor",
        "aside",
        "title",
        "memory",
        "check",
        # The security review's one call (`core/security/review.py`): a
        # turn's changed code read by the session's model or a named
        # one.
        "security",
    }

    def _calls(self):
        for f in sorted(SRC.rglob("*.py")):
            tree = ast.parse(f.read_text())
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "stream_chat"
                ):
                    yield f, node

    def test_every_call_site_passes_a_kind(self):
        missing = [
            f"{f.relative_to(SRC)}:{n.lineno}"
            for f, n in self._calls()
            if not any(k.arg == "kind" for k in n.keywords)
        ]
        self.assertEqual(missing, [], f"stream_chat with no kind: {missing}")

    def test_there_are_still_eight_of_them(self):
        # A control on the control.
        self.assertEqual(len(list(self._calls())), 10)

    def test_the_kinds_are_the_ones_the_ledger_knows(self):
        for f, n in self._calls():
            for k in n.keywords:
                if k.arg == "kind":
                    self.assertIsInstance(k.value, ast.Constant, f"{f}")
                    self.assertIn(k.value.value, self.KNOWN, f"{f}:{n.lineno}")

    def test_the_scan_would_notice_an_unlabelled_call(self):
        # The control. Without it, a scan that silently matched nothing
        # would pass for ever.
        tree = ast.parse("client.stream_chat(msgs, settings)")
        call = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "stream_chat"
        )
        self.assertFalse(any(k.arg == "kind" for k in call.keywords))


if __name__ == "__main__":
    unittest.main()

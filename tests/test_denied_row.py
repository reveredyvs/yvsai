"""A user's no at the loop's card is drawn `denied`, never `failed`."""

from __future__ import annotations

import unittest

from tests.test_plugin_hooks_turn import DONE, Turn, _Hook, calls


class ThePersonsNo(Turn):
    def setUp(self):
        super().setUp()
        self.drawn: list[dict] = []

    def run_write(self, answer: str) -> dict:
        from yvsai.tools.builtin import WriteFile

        f = self.work / "made.txt"
        s = self.session("manual", [WriteFile()])
        s.approval_prompt = _Hook(answer)
        real = s._tool_block

        def record(display, header, result, t, **kw):
            self.drawn.append(dict(display=display, result=result, **kw))
            return real(display, header, result, t, **kw)

        s._tool_block = record
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "hi"})),
            DONE,
        ]
        s._send("go")
        self.assertFalse(f.exists())
        (row,) = [d for d in self.drawn if d["display"] == "Write"]
        return row

    def test_a_deny_on_the_card_is_drawn_denied(self):
        row = self.run_write("deny")
        self.assertFalse(row["ok"])
        self.assertTrue(row["denied"], row)

    def test_a_card_nobody_answered_is_not_called_a_denial(self):
        from yvsai.tools import permissions as P

        row = self.run_write(P.UNANSWERED)
        self.assertFalse(row["ok"])
        self.assertFalse(row["denied"], row)


if __name__ == "__main__":
    unittest.main()

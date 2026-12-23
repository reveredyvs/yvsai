"""Two children reporting the same finding: the later one is marked."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import parent  # noqa: E402

TOPIC = {
    "proxy": [1.0, 0.0, 0.0],
    "chimes": [0.0, 1.0, 0.0],
    "tests": [0.0, 0.0, 1.0],
}


def embed(texts):
    out = []
    for t in texts:
        low = t.lower()
        vec = next((v for w, v in TOPIC.items() if w in low), [0.3, 0.3, 0.3])
        out.append(list(vec))
    return out


def rows():
    return [
        {"from": "a1", "text": "The proxy drops guests. The chimes are fine."},
        {"from": "b2", "text": "Guests are dropped by the proxy. Tests pass."},
    ]


class Marks(unittest.TestCase):
    def test_the_later_repeat_is_marked_and_nothing_is_dropped(self):
        rs = rows()
        n = parent.mark_repeats(rs, embed, name_of=lambda fid: f"agent {fid}")
        self.assertEqual(n, 1)
        self.assertEqual(
            rs[0]["text"], "The proxy drops guests. The chimes are fine."
        )
        self.assertIn(
            "Guests are dropped by the proxy. (also reported by agent a1)",
            rs[1]["text"],
        )
        self.assertIn("Tests pass.", rs[1]["text"])

    def test_one_report_marks_nothing(self):
        rs = rows()[:1]
        self.assertEqual(parent.mark_repeats(rs, embed), 0)
        self.assertEqual(rs[0]["text"], rows()[0]["text"])

    def test_the_same_sender_twice_is_not_a_repeat(self):
        rs = rows()
        rs[1]["from"] = "a1"
        self.assertEqual(parent.mark_repeats(rs, embed), 0)

    def test_no_embedder_no_marks(self):
        rs = rows()
        self.assertEqual(parent.mark_repeats(rs, None), 0)
        self.assertEqual(rs[1]["text"], rows()[1]["text"])

    def test_the_drain_calls_it_before_the_envelope(self):
        import inspect

        src = inspect.getsource(parent.take_reports)
        self.assertIn("mark_repeats(", src)
        self.assertLess(src.index("mark_repeats("), src.index("_ag.envelope("))


if __name__ == "__main__":
    unittest.main()

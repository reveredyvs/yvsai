"""A kept body's row never shows an envelope."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import provenance  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402

VERDICT = (
    "Two problems.\n"
    "- The retry loop backs off on ANY exception, so a 400 retries "
    "three times before failing.\n"
    "- The jitter is applied after the cap, so max_delay is not a cap.\n"
)

TAG = re.compile(
    r"</?(?:agent_message|untrusted_data|peer_message|user_message|"
    r"tool_result|system_note)_"
)


def advised(text: str = VERDICT) -> str:
    """The advisor's result exactly as `Session._advisor` returns it."""
    return provenance.agent_message(
        provenance.defang(text), source="advisor", kind="advice"
    )


def _plain(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


class TheAdvisorsView(unittest.TestCase):
    def view(self, result, mode="critic"):
        from yvsai.tools.advisor import AdvisorTool

        return AdvisorTool().view({"mode": mode}, result)

    def test_it_counts_what_the_advisor_said_not_its_envelope(self):
        v = self.view(advised())
        self.assertEqual(v["summary"], "2 concerns")
        self.assertFalse([x for x in v["items"] if TAG.search(x)], v)
        self.assertEqual(v["items"][0], "Two problems.")

    def test_its_words_are_the_answers(self):
        v = self.view(advised("Looks right to me, ship it."))
        self.assertEqual(v["summary"], "6 words")

    def test_the_lead_sentence_is_not_the_answer(self):
        v = self.view(advised())
        self.assertFalse(
            [x for x in v["items"] if "report from another agent" in x]
        )


class _Band(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 82)
        self.use(Transcript())
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def use(self, tr):
        self.tr = tr
        render.set_transcript(tr)
        render.set_sink(tr)
        render.end_batch()

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def draw(self, display, header, result, view):
        render.tool_start(display, header, self.t)
        render.tool_block(
            display,
            header,
            result,
            self.t,
            ok=True,
            header_printed=True,
            view=view,
        )

    def rows(self) -> list[str]:
        return [r for r in _plain(self.tr._compose()).splitlines() if r]


class AKeptRowSaysTheAnswer(_Band):
    def advice(self):
        from yvsai.tools.advisor import AdvisorTool

        result = advised()
        view = AdvisorTool().view({"mode": "critic"}, result)
        self.draw("Advisor", "critique", result, view)

    def test_the_advice_row_starts_with_what_the_advisor_said(self):
        self.advice()
        kept = [r for r in self.rows() if "◈ Advice" in r]
        self.assertEqual(len(kept), 1, self.rows())
        self.assertIn("Two problems.", kept[0])
        self.assertTrue(kept[0].endswith("3 lines ⋯"), kept[0])
        for r in self.rows():
            self.assertIsNone(TAG.search(r), r)

    def test_opened_it_holds_no_tag_and_no_lead(self):
        self.advice()
        for blk in list(self.tr.blocks.values()):
            if blk.collapsed:
                self.tr.toggle(blk)
        shown = "\n".join(self.rows())
        self.assertIn("retry loop", shown)
        self.assertIsNone(TAG.search(shown), shown)
        self.assertNotIn("report from another agent", shown)

    def test_any_tier_is_taken_off_a_kept_body(self):
        """The general place: whatever tool keeps a body, a container this
        program wrote round its text is not the subject."""
        body = "The page says hello.\nline two"
        for wrapped in (
            provenance.wrap("fetch", body),
            provenance.peer_message(body, "bravo"),
            provenance.tool_result("x", body),
        ):
            with self.subTest(wrapped=wrapped[:30]):
                self.use(Transcript())
                self.draw(
                    "Browser",
                    "a page",
                    wrapped,
                    {
                        "kind": "text",
                        "summary": "read",
                        "items": [],
                        "keep_body": True,
                        "kept_verb": "Reply",
                    },
                )
                kept = [r for r in self.rows() if "◈ Reply" in r]
                self.assertEqual(len(kept), 1, self.rows())
                self.assertIn("The page says hello.", kept[0])
                self.assertTrue(kept[0].endswith("2 lines ⋯"), kept[0])


class Bare(unittest.TestCase):
    def test_every_tier_comes_off_with_its_lead(self):
        for wrapped in (
            advised("hi\nthere"),
            provenance.wrap("fetch", "hi\nthere"),
            provenance.peer_message("hi\nthere", "bravo", did="read a.py"),
            provenance.tool_result("x", "hi\nthere"),
            provenance.user_approved_message("hi\nthere", "bravo"),
            provenance.user_message("hi\nthere"),
        ):
            with self.subTest(wrapped=wrapped[:30]):
                self.assertEqual(provenance.bare(wrapped), "hi\nthere")

    def test_a_note_keeps_its_words(self):
        note = provenance.system_note("[System: the job ended.]")
        self.assertEqual(provenance.bare(note), "the job ended.")

    def test_text_with_no_envelope_is_itself(self):
        self.assertEqual(provenance.bare("plain\n\ntext"), "plain\n\ntext")

    def test_a_paragraph_that_is_not_after_a_tag_stays(self):
        s = "intro\n\n" + provenance.wrap("fetch", "body")
        self.assertEqual(provenance.bare(s), "intro\n\nbody")

    def test_a_cut_envelope_with_no_close_still_reads(self):
        s = provenance.wrap("fetch", "body\nmore")
        cut = s[: s.rindex("</")]
        self.assertEqual(provenance.bare(cut), "body\nmore")


class StripTakesTheReportsLead(unittest.TestCase):
    def test_the_reports_lead_goes(self):
        rep = provenance.agent_message("found it", "kid", status="done")
        self.assertEqual(provenance.strip(rep), "found it")

    def test_a_data_envelope_still_reads_its_body(self):
        self.assertEqual(
            provenance.strip(provenance.wrap("ls", "a\nb")), "a\nb"
        )


if __name__ == "__main__":
    unittest.main()

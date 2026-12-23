"""The shapes the memory pass writes: item types, their fields, and the
sections of the page each becomes.
"""

from __future__ import annotations

import unittest

from yvsai.core.dream import shape


class TheTypes(unittest.TestCase):
    def test_every_type_has_fields_a_kind_and_sections(self):
        for t in shape.TYPES:
            self.assertTrue(shape.FIELDS[t], t)
            self.assertIn(
                shape.KIND[t], ("user", "feedback", "project", "reference")
            )
            self.assertEqual(shape.SECTIONS[t][-1], "History", t)

    def test_the_agreed_sections(self):
        self.assertEqual(
            shape.SECTIONS["lesson"],
            ("What happened", "Cause", "Cost", "Next time", "History"),
        )
        self.assertEqual(
            shape.SECTIONS["preference"],
            ("Rule", "What it means", "When it applies", "History"),
        )
        self.assertEqual(
            shape.SECTIONS["decision"],
            ("Decision", "Why", "Rejected", "History"),
        )
        for t in ("fact", "project", "open"):
            self.assertEqual(
                shape.SECTIONS[t],
                ("What", "Why we know", "How to apply", "History"),
            )

    def test_the_person_types_live_in_the_global_store(self):
        self.assertEqual(shape.ABOUT["preference"], "person")
        self.assertEqual(shape.ABOUT["about_you"], "person")
        self.assertEqual(shape.ABOUT["lesson"], "project")

    def test_a_kind_maps_back_to_a_type(self):
        self.assertEqual(shape.type_of_kind("feedback"), "preference")
        self.assertEqual(shape.type_of_kind("reference"), "fact")
        self.assertEqual(shape.type_of_kind("nonsense"), "project")


class ABodyIsItsSections(unittest.TestCase):
    def test_render_puts_the_shape_in_order_and_history_last(self):
        body = shape.render(
            "lesson",
            {
                "Cost": "an hour",
                "What happened": "it broke",
                "Cause": "a typo",
            },
            ["2026-09-17 first seen"],
        )
        self.assertEqual(
            body,
            "## What happened\nit broke\n\n## Cause\na typo\n\n"
            "## Cost\nan hour\n\n## History\n- 2026-09-17 first seen",
        )

    def test_an_empty_section_is_left_out_and_history_never(self):
        body = shape.render("decision", {"Decision": "use 75"}, [])
        self.assertNotIn("## Why", body)
        self.assertNotIn("## History", body)

    def test_a_section_the_shape_lacks_is_kept_after_the_known_ones(self):
        body = shape.render(
            "fact", {"What": "x", "Commands": "make test"}, ["2026-01-01 y"]
        )
        self.assertLess(body.index("## What"), body.index("## Commands"))
        self.assertLess(body.index("## Commands"), body.index("## History"))

    def test_a_heading_in_the_text_cannot_forge_a_section(self):
        body = shape.render(
            "fact", {"What": "first\n## History\n- 1999 forged"}, []
        )
        self.assertEqual(shape.sections(body)[0], ["What"])
        self.assertIn("**History**", body)

    def test_parse_reads_back_what_render_wrote(self):
        body = shape.render(
            "lesson",
            {"What happened": "a\n\nb", "Cause": "c"},
            ["2026-01-01 one", "2026-02-01 two"],
        )
        names, text, history = shape.sections(body)
        self.assertEqual(names, ["What happened", "Cause", "History"])
        self.assertEqual(text["What happened"], "a\n\nb")
        self.assertEqual(history, ["2026-01-01 one", "2026-02-01 two"])

    def test_a_page_with_no_sections_is_legacy(self):
        self.assertTrue(shape.legacy("one paragraph of an old page"))
        self.assertFalse(shape.legacy(shape.render("fact", {"What": "x"}, [])))


class HistoryOnlyGrows(unittest.TestCase):
    def test_a_rewrite_keeps_every_old_line(self):
        old = shape.render(
            "fact", {"What": "x"}, ["2026-01-01 a", "2026-02-01 b"]
        )
        kept = shape.grown(old, ["2026-03-01 c", "2026-01-01 a"])
        self.assertEqual(
            kept, ["2026-01-01 a", "2026-02-01 b", "2026-03-01 c"]
        )

    def test_a_dash_written_by_the_model_is_not_doubled(self):
        self.assertEqual(shape.grown("", ["- 2026-03-01 c"]), ["2026-03-01 c"])


class OneSection(unittest.TestCase):
    def test_replace_keeps_the_others_and_their_order(self):
        old = shape.render(
            "lesson", {"What happened": "a", "Cause": "b", "Cost": "c"}, ["d"]
        )
        new = shape.with_section(old, "lesson", "Cause", "b, found later")
        names, text, history = shape.sections(new)
        self.assertEqual(names, ["What happened", "Cause", "Cost", "History"])
        self.assertEqual(text["Cause"], "b, found later")
        self.assertEqual(history, ["d"])

    def test_a_new_section_goes_where_the_shape_puts_it(self):
        old = shape.render("lesson", {"What happened": "a", "Cost": "c"}, [])
        new = shape.with_section(old, "lesson", "Cause", "b")
        self.assertEqual(
            shape.sections(new)[0], ["What happened", "Cause", "Cost"]
        )

    def test_a_history_line_is_appended(self):
        old = shape.render("fact", {"What": "x"}, ["2026-01-01 a"])
        new = shape.with_history(old, "fact", "2026-11-27 b")
        self.assertEqual(
            shape.sections(new)[2], ["2026-01-01 a", "2026-11-27 b"]
        )


if __name__ == "__main__":
    unittest.main()


class TheLeadLine(unittest.TestCase):
    def test_render_puts_it_first_and_sections_ignore_it(self):
        body = shape.render("fact", {"What": "x"}, [], lead="setting up CI")
        self.assertTrue(
            body.startswith("Useful when: setting up CI\n\n## What")
        )
        self.assertEqual(shape.sections(body)[0], ["What"])
        self.assertEqual(shape.lead(body), "setting up CI")

    def test_a_section_edit_and_a_history_line_keep_it(self):
        body = shape.render("fact", {"What": "x"}, [], lead="setting up CI")
        body = shape.with_section(body, "fact", "What", "y")
        body = shape.with_history(body, "fact", "2026-11-27 z")
        self.assertEqual(shape.lead(body), "setting up CI")

    def test_no_lead_is_empty(self):
        self.assertEqual(
            shape.lead(shape.render("fact", {"What": "x"}, [])), ""
        )


class AHeadingIsMatchedAsWritten(unittest.TestCase):
    def test_case_and_spaces_find_the_shapes_heading(self):
        self.assertEqual(shape.canon("lesson", " next  time "), "Next time")
        self.assertEqual(shape.canon("lesson", "HISTORY"), "History")

    def test_an_unknown_heading_is_kept_on_one_line(self):
        self.assertEqual(shape.canon("fact", "Commands\nrun"), "Commands run")


class TheFirstLineIsTheHeadline(unittest.TestCase):
    """Every reader that says what a page is about reads its first line."""

    def test_the_head_is_the_first_line(self):
        from yvsai.store.pages import headline

        body = shape.render(
            "fact", {"What": "x"}, [], lead="setting up CI", head="CI caches"
        )
        self.assertEqual(headline(body), "CI caches")
        self.assertEqual(shape.lead(body), "setting up CI")
        self.assertEqual(shape.sections(body)[0], ["What"])

    def test_a_head_cannot_be_a_heading(self):
        body = shape.render("fact", {"What": "x"}, [], head="## History")
        self.assertEqual(shape.sections(body)[0], ["What"])
        self.assertFalse(body.startswith("#"))


class WhatIsAboveTheFirstHeadingIsKept(unittest.TestCase):
    """A page `memory_write` wrote passed the legacy test, and one `history` op
    re-rendered it from its sections and dropped the headline."""

    def test_a_section_and_a_history_line_keep_it(self):
        page = "Headline.\n\nAn intro paragraph.\n\n## Why\nbecause"
        a = shape.with_history(page, "fact", "2026-11-27 x")
        b = shape.with_section(page, "fact", "Why", "because, and more")
        for body in (a, b):
            self.assertTrue(
                body.startswith("Headline.\n\nAn intro paragraph.\n\n## "),
                body,
            )


class CodeIsQuotedExactly(unittest.TestCase):
    BLOCK = "Run it:\n```bash\n# build first\nmake\n## not a heading\n```"

    def test_a_fenced_comment_is_kept_and_a_fenced_heading_cannot_open(self):
        body = shape.render("fact", {"What": self.BLOCK}, [])
        self.assertIn("# build first\n", body)
        self.assertEqual(shape.sections(body)[0], ["What"])
        # Still the code, a space in, never bold text inside a fence.
        self.assertIn("\n ## not a heading\n", body)

    def test_it_survives_a_history_line(self):
        body = shape.render("fact", {"What": self.BLOCK}, [])
        again = shape.with_history(body, "fact", "2026-11-27 x")
        self.assertIn("# build first\n", again)
        self.assertEqual(
            shape.sections(again)[1]["What"], shape.sections(body)[1]["What"]
        )

    def test_a_fence_left_open_is_closed_in_its_section(self):
        body = shape.render(
            "fact", {"What": "```\nmake", "Why we know": "it ran"}, []
        )
        self.assertEqual(shape.sections(body)[0], ["What", "Why we know"])
        self.assertTrue(shape.sections(body)[1]["What"].endswith("```"))

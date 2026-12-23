"""What a tool says when the arguments are wrong, and why it matters."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import registry  # noqa: E402


def _edit():
    from yvsai.tools.registry import Tool

    class _Fake(Tool):
        name = "edit_file"
        description = "x"
        parameters = {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
            "required": ["path", "old_string", "new_string"],
        }

        def run(self, **kw):  # pragma: no cover
            return ""

    return _Fake()


def _err(args) -> str:
    return registry._missing(_edit(), args)


class AnUnknownParameterIsNamed(unittest.TestCase):
    def test_it_says_which_one_is_not_recognised(self):
        out = _err({"path": "/tmp/x", "edits": [{"old": "a", "new": "b"}]})
        self.assertIn("edits", out)

    def test_it_does_not_claim_the_arguments_were_nested(self):
        """Nothing was nested."""
        out = _err({"path": "/tmp/x", "edits": [{"old": "a", "new": "b"}]})
        self.assertNotIn("nested", out.lower())

    def test_it_still_says_what_is_missing(self):
        out = _err({"path": "/tmp/x", "edits": []})
        self.assertIn("old_string", out)
        self.assertIn("new_string", out)

    def test_it_shows_the_shape_to_send(self):
        out = _err({"path": "/tmp/x", "edits": []})
        self.assertIn('"old_string"', out)
        self.assertIn('"new_string"', out)


class ABatchIsAnsweredAsABatch(unittest.TestCase):
    """`edits: [...]` is a coherent request for a feature that is absent."""

    def test_it_says_there_is_one_replacement_per_call(self):
        out = _err({"path": "/tmp/x", "edits": [{"old": "a", "new": "b"}]})
        self.assertIn("one", out.lower())
        self.assertIn("call", out.lower())

    def test_it_is_not_said_when_no_batch_was_attempted(self):
        out = _err({"path": "/tmp/x"})
        self.assertNotIn("once per edit", out.lower())


class TheNestingSentenceSurvivesWhereItIsTrue(unittest.TestCase):
    def test_a_real_envelope_still_says_nested(self):
        out = _err({"parameters": {"path": "/tmp/x", "old_string": "a"}})
        self.assertIn("nested", out.lower())

    def test_a_json_string_envelope_counts_too(self):
        out = _err({"arguments": json.dumps({"path": "/tmp/x"})})
        self.assertIn("nested", out.lower())

    def test_a_plain_omission_says_nothing_about_nesting(self):
        """Forgetting `path` is forgetting `path`."""
        out = _err({"old_string": "a", "new_string": "b"})
        self.assertIn("path", out)
        self.assertNotIn("nested", out.lower())


class NothingIsSaidWhenNothingIsWrong(unittest.TestCase):
    def test_a_complete_call_produces_no_error(self):
        self.assertEqual(
            _err({"path": "/tmp/x", "old_string": "a", "new_string": "b"}), ""
        )

    def test_an_extra_parameter_alone_is_not_an_error(self):
        """Tools take **kw."""
        self.assertEqual(
            _err(
                {
                    "path": "/tmp/x",
                    "old_string": "a",
                    "new_string": "b",
                    "replace_all": True,
                }
            ),
            "",
        )


if __name__ == "__main__":
    unittest.main()

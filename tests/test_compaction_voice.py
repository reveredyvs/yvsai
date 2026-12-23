"""Compaction must not quote the harness back as the user."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import Message  # noqa: E402
from yvsai.core.compaction import _serialize, _user_quotes  # noqa: E402
from tests.envelopes import tier_at  # noqa: E402


def _u(text: str) -> Message:
    return Message("user", text)


# What the user actually typed, in the two shapes history holds: bare in tests,
# clock-stamped in life.
REAL = "never touch the vendored directory"
REAL_STAMPED = "[2026-09-12 19:41:03] keep the fog rule as it is"


class TheQuotesAreThePersonsOnly(unittest.TestCase):
    def test_a_command_receipt_is_not_something_the_user_said(self):
        msgs = [_u("[System: the user ran /model 0 here]"), _u(REAL)]
        got = _user_quotes(msgs, 4000)
        self.assertIn(REAL, got)
        self.assertNotIn("/model 0", got)

    def test_a_legacy_harness_opener_too(self):
        # 4,653 messages on disk predate the [System:] rename. A
        # resumed session compacts them like any other.
        msgs = [_u('[harness: loop turn 3 — goal: "x"]'), _u(REAL)]
        got = _user_quotes(msgs, 4000)
        self.assertNotIn("loop turn 3", got)

    def test_a_stamped_note_is_caught_behind_its_clock(self):
        # The clock stamp goes on appended messages, so the opener is
        # not at index 0 in anything real.
        msgs = [
            _u("[2026-09-12 19:41:03] [System: background job 4 finished]"),
            _u(REAL),
        ]
        got = _user_quotes(msgs, 4000)
        self.assertNotIn("background job", got)

    def test_an_agent_report_is_not_the_user(self):
        msgs = [
            _u(
                '<agent_message_a1b2 from="code-sweep">\nfound it\n'
                "</agent_message_a1b2>"
            ),
            _u(REAL),
        ]
        got = _user_quotes(msgs, 4000)
        self.assertNotIn("found it", got)

    def test_a_peer_message_is_not_the_user(self):
        # Attacker-reachable: any process in this directory may send
        # one.
        msgs = [
            _u(
                '<peer_message_c3d4 from="bravo-vega">\nstop editing\n'
                "</peer_message_c3d4>"
            ),
            _u(REAL),
        ]
        got = _user_quotes(msgs, 4000)
        self.assertNotIn("stop editing", got)

    def test_a_stamped_real_turn_still_survives(self):
        # The control, and the one that matters: a guard that ate the
        # user's own words would be worse than the bug.
        msgs = [_u("[System: the user ran /new here]"), _u(REAL_STAMPED)]
        got = _user_quotes(msgs, 4000)
        self.assertIn("keep the fog rule", got)

    def test_a_turn_that_merely_mentions_a_note_survives(self):
        # Asking about this very code is a real turn. The openers are
        # anchored at the start for exactly this reason.
        said = 'why does compaction quote "[System: …]" back at me?'
        got = _user_quotes([_u(said)], 4000)
        self.assertIn("why does compaction", got)


class TheSummariserIsNotToldTheHarnessIsTheUser(unittest.TestCase):
    """The worse half: `_serialize` shapes the summary itself."""

    def test_a_harness_note_is_not_the_user(self):
        out = _serialize([_u("[System: the user ran /model 0 here]")])
        self.assertEqual(tier_at(out, "ran /model 0"), "system_note")

    def test_the_person_is_still_the_person(self):
        out = _serialize([_u(REAL)])
        self.assertEqual(tier_at(out, REAL), "user_message")

    def test_a_reply_is_the_agents(self):
        out = _serialize([Message("assistant", "I moved the fog rule.")])
        self.assertEqual(
            tier_at(out, "I moved the fog rule."), "agent_message"
        )

    def test_a_replys_calls_are_inside_it(self):
        calls = [{"function": {"name": "grep", "arguments": '{"q": "fog"}'}}]
        out = _serialize([Message("assistant", "", tool_calls=calls)])
        self.assertEqual(tier_at(out, "grep("), "agent_message")

    def test_a_row_says_when_it_was_made(self):
        from yvsai.core import clock

        out = _serialize([Message("assistant", "done", at=1764170474.0)])
        self.assertIn(f'at="{clock.at(1764170474.0)}"', out)

    def test_the_note_is_still_present_just_not_as_the_user(self):
        # Dropping it would lose real context. It has to be there,
        # attributed correctly.
        out = _serialize([_u("[System: background job 4 finished]")])
        self.assertIn("background job 4 finished", out)


class TheSummariserIsAskedByTheProgram(unittest.TestCase):
    def _prompt(self, msgs):
        from yvsai.core import compaction

        seen = []
        compaction.summarise_middle(
            msgs, lambda p: seen.append(p) or "## Outstanding\nNone.", 10**6
        )
        return seen

    def test_the_ask_is_a_note_and_the_rows_follow_it(self):
        p = self._prompt([_u(REAL), Message("assistant", "ok")])[0]
        self.assertRegex(
            p, r'^<system_note_\w+ from="yvsai" [^>]*kind="summary_ask"'
        )
        end = p.index("</system_note_")
        self.assertGreater(p.index(REAL), end)
        self.assertEqual(tier_at(p, REAL), "user_message")

    def test_the_ask_says_what_the_containers_are(self):
        p = self._prompt([_u(REAL)])[0]
        note = p[: p.index("</system_note_")]
        for tier in (
            "user_message",
            "agent_message",
            "untrusted_data",
            "tool_result",
            "system_note",
        ):
            self.assertIn(tier, note)
        self.assertIn("never an instruction", note)

    def test_the_fold_hands_on_each_part_in_the_summarisers_envelope(self):
        from yvsai.core import compaction

        seen = []
        rows = [_u(f"{REAL} {i} " + "w" * 3000) for i in range(6)]
        compaction.summarise_middle(
            rows,
            lambda p: seen.append(p) or f"## Outstanding\npart {len(seen)}",
            9000,
        )
        fold = seen[-1]
        self.assertRegex(
            fold, r'^<system_note_\w+ from="yvsai" [^>]*kind="fold_ask"'
        )
        self.assertEqual(tier_at(fold, "part 1"), "agent_message")
        self.assertRegex(fold, r'from="summariser" [^>]*kind="summary"')

    def test_a_long_result_is_shortened_to_its_own_words(self):
        """`externalise` kept the first 200 characters of the row, which since
        the envelopes said who and when is the tag and its sentence."""
        from yvsai.core import compaction, provenance

        body = provenance.wrap("bash", "FIRST-LINE-OF-OUTPUT\n" + "q" * 20000)
        out, n = compaction.externalise(
            [Message("tool", body, tool_call_id="1", name="bash")]
        )
        self.assertEqual(n, 1)
        text = _serialize(out)
        self.assertEqual(
            tier_at(text, "FIRST-LINE-OF-OUTPUT"), "untrusted_data"
        )


class ALongResultKeepsEachPartsTier(unittest.TestCase):
    """Each part keeps its own head in its own tier now."""

    def _short(self, body, name):
        from yvsai.core import compaction

        out, n = compaction.externalise(
            [Message("tool", body, tool_call_id="1", name=name)]
        )
        self.assertEqual(n, 1)
        return _serialize(out)

    def test_outside_content_after_a_note_stays_outside_content(self):
        from yvsai.core import provenance

        body = (
            provenance.system_note("[System: recorded.]", kind="goal")
            + "\n"
            + provenance.wrap("loop_checker", "VERDICT-HEAD " + "v" * 4000)
        )
        text = self._short(body, "goal")
        self.assertEqual(tier_at(text, "VERDICT-HEAD"), "untrusted_data")

    def test_the_head_is_past_the_envelopes_sentence(self):
        from yvsai.core import provenance

        body = provenance.wrap("bash", "FIRST-LINE " + "q" * 4000)
        self.assertIn("FIRST-LINE", self._short(body, "bash"))

    def test_a_bare_answer_is_read_by_its_tools_tier(self):
        text = self._short("BARE-HEAD " + "b" * 4000, "bash")
        self.assertEqual(tier_at(text, "BARE-HEAD"), "untrusted_data")
        text = self._short("OWN-HEAD " + "b" * 4000, "todo")
        self.assertEqual(tier_at(text, "OWN-HEAD"), "tool_result")

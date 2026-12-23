"""What is kept when a turn produces nothing, and where the tail blocks sit."""

from __future__ import annotations

import inspect
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core.client import Message  # noqa: E402
from yvsai.core.session import splice_tail  # noqa: E402

_TALK = [
    Message("system", "prefix"),
    Message("user", "older"),
    Message("assistant", "reply"),
    Message("user", "now"),
]


def _stats(**kw):
    from yvsai.core.client import Stats

    base = dict(
        finish="stop",
        prompt_tokens=13393,
        completion_tokens=223,
        reasoning_tokens=196,
        cached_tokens=0,
        terminated=True,
    )
    base.update(kw)
    return Stats(**base)


class TheTurnLeavesEvidence(unittest.TestCase):
    def dump(self, msgs=None, stats=None, raw=None):
        from yvsai.core.harness import dump_empty_turn
        from yvsai.core.client import Message

        st = stats or _stats()
        st.raw = raw if raw is not None else ['data: {"x":1}', "data: [DONE]"]
        msgs = msgs or [
            Message("system", "s" * 40000),
            Message("user", "[System: the user ran /model here]"),
            Message("system", "a memory block"),
            Message("user", "hi"),
        ]
        path = dump_empty_turn(msgs, st, "", [])
        self.assertTrue(path, "no dump written")
        return path, json.load(open(path))

    def test_it_writes_the_stream_as_it_arrived(self):
        raw = ['data: {"choices":[{"delta":{"reasoning_content":"hm"}}]}']
        _p, d = self.dump(raw=raw)
        self.assertEqual(d["raw"], raw)

    def test_it_answers_the_question_that_took_an_hour(self):
        """`messages: 4` against three anyone could name."""
        _p, d = self.dump()
        self.assertEqual(d["messages"], 4)
        self.assertEqual(
            [m["role"] for m in d["skeleton"]],
            ["system", "user", "system", "user"],
        )

    def test_it_records_roles_and_sizes_never_content(self):
        """A dump holds the conversation; a skeleton holds its shape."""
        _p, d = self.dump()
        blob = json.dumps(d["skeleton"])
        self.assertNotIn("a memory block", blob)
        self.assertIn("40000", blob)

    def test_it_names_why_the_model_stopped(self):
        _p, d = self.dump()
        self.assertEqual(d["finish"], "stop")
        self.assertEqual(d["completion_tokens"], 223)
        self.assertEqual(d["text_len"], 0)

    def test_it_is_owner_only(self):
        p, _d = self.dump()
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)

    def test_it_lands_under_the_state_directory(self):
        from yvsai import paths

        p, _d = self.dump()
        self.assertTrue(str(p).startswith(str(paths.home())))

    def test_a_post_mortem_never_costs_the_turn(self):
        from yvsai.core.harness import dump_empty_turn

        self.assertEqual(dump_empty_turn(None, _stats(), "", []), "")

    def test_the_raw_buffer_is_bounded(self):
        from yvsai.core.client import RAW_CAP

        self.assertLess(RAW_CAP, 100_000)
        self.assertGreater(RAW_CAP, 100)

    def test_it_fires_on_the_failure_and_not_on_a_flag(self):
        """An opt-in switch means running fifty turns hoping to re-hit an event
        that happens on about one in fifty."""
        from yvsai import app

        src = inspect.getsource(app.Repl._send)
        self.assertIn("dump_empty_turn(msgs, stats", src)
        self.assertIn("if not text_out and not calls:", src)


class TheConversationEndsOnThePerson(unittest.TestCase):
    """Memory, RAG, the stale-file notice and the context-pressure line are all
    appended BELOW the history."""

    def test_they_go_in_above_the_final_user_turn(self):
        out = splice_tail(_TALK, ["[System: memory]"])
        self.assertEqual(out[-1].content, "now")
        self.assertIn("[System: memory]", out[-2].content)

    def test_but_only_when_there_is_one_to_stay_behind(self):
        """A tool result or an assistant turn at the end is a turn still in
        progress; there is no user message for them to sit above."""
        running = _TALK + [Message("assistant", "still going")]
        out = splice_tail(running, ["[System: memory]"])
        self.assertIn("[System: memory]", out[-1].content)

    def test_everything_above_them_is_unchanged(self):
        # The whole reason they are collected rather than appended as
        # they are built: the prefix they sit below stays
        # byte-identical.
        out = splice_tail(_TALK, ["[System: memory]"])
        self.assertEqual(out[: len(_TALK) - 1], _TALK[:-1])


class ARecoveryIsQuietNotInvisible(unittest.TestCase):
    """`_turn` already hides the re-ask's stats and its warning ("announcing an
    attempt and then its success is two lines about nothing"); the block was
    the leftover."""

    def test_turn_takes_what_it_is_recovering(self):
        from yvsai import app

        self.assertIn(
            "recovery_of", inspect.signature(app.Repl._turn).parameters
        )

    def test_the_retry_passes_the_time_already_spent(self):
        from yvsai import app

        self.assertIn(
            "recovery_of=stats.reasoning_s",
            inspect.getsource(app.Repl._reask_empty),
        )

    def test_the_fold_says_it_was_recovered(self):
        from yvsai import app

        src = inspect.getsource(app.Repl._turn)
        self.assertIn('" (recovered)" if recovery_of', src)


if __name__ == "__main__":
    unittest.main()

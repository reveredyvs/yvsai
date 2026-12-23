"""A conversation the API will refuse, and how it stops being one."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import (  # noqa: E402
    Message,
    http_error_detail,
    repair_history,
)


def _call(cid="c1", name="bash"):
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": "{}"},
    }


class ATurnThatWasCutOffIsStillSendable(unittest.TestCase):
    def test_a_call_with_no_reply_gets_one(self):
        msgs = [
            Message("user", "go"),
            Message("assistant", "", tool_calls=[_call()]),
        ]
        out = repair_history(msgs)
        self.assertEqual(out[-1].role, "tool")
        self.assertEqual(out[-1].tool_call_id, "c1")

    def test_the_reply_says_what_happened(self):
        msgs = [Message("assistant", "", tool_calls=[_call()])]
        said = repair_history(msgs)[-1].content
        self.assertIn("did not run", said.lower())

    def test_only_the_missing_ones(self):
        msgs = [
            Message("assistant", "", tool_calls=[_call("a"), _call("b")]),
            Message("tool", "real output", tool_call_id="a", name="bash"),
        ]
        out = repair_history(msgs)
        replies = [m for m in out if m.role == "tool"]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0].content, "real output")
        self.assertEqual(replies[1].tool_call_id, "b")

    def test_the_filler_goes_before_the_next_turn_not_at_the_end(self):
        # Appending at the end puts a tool reply after a user message,
        # which is its own rejected shape.
        msgs = [
            Message("assistant", "", tool_calls=[_call()]),
            Message("user", "go"),
        ]
        out = repair_history(msgs)
        self.assertEqual([m.role for m in out], ["assistant", "tool", "user"])

    def test_an_orphan_reply_is_dropped(self):
        # The other half: a tool message with no call before it is
        # rejected just as hard.
        msgs = [
            Message("user", "go"),
            Message("tool", "output", tool_call_id="ghost", name="bash"),
        ]
        self.assertEqual([m.role for m in repair_history(msgs)], ["user"])

    def test_a_healthy_conversation_is_returned_unchanged(self):
        msgs = [
            Message("user", "go"),
            Message("assistant", "", tool_calls=[_call()]),
            Message("tool", "out", tool_call_id="c1", name="bash"),
            Message("assistant", "done"),
        ]
        out = repair_history(msgs)
        self.assertEqual(len(out), 4)
        self.assertEqual([m.role for m in out], [m.role for m in msgs])

    def test_it_does_not_mutate_what_it_was_given(self):
        msgs = [Message("assistant", "", tool_calls=[_call()])]
        repair_history(msgs)
        self.assertEqual(len(msgs), 1)


class TheRequestIsBuiltFromTheRepairedList(unittest.TestCase):
    def test_chat_body_pairs_before_sending(self):
        # At the door, not at each of the places that can break it.
        from yvsai.core.client import ChatClient

        c = ChatClient("http://x/v1")
        body = c.chat_body(
            [
                Message("user", "go"),
                Message("assistant", "", tool_calls=[_call()]),
            ],
            {"_model_id": "m"},
        )
        roles = [m["role"] for m in body["messages"]]
        self.assertEqual(roles[-1], "tool")


if __name__ == "__main__":
    unittest.main()


class AnHTTPErrorSaysWhatTheProviderSaid(unittest.TestCase):
    """ "HTTP Error 400: Bad Request" and nothing else."""

    def _raise(self, code, body):
        import io
        import urllib.error

        return urllib.error.HTTPError(
            "http://x/v1/chat/completions",
            code,
            "Bad Request",
            {},
            io.BytesIO(body.encode()),
        )

    def test_the_body_is_included(self):
        from yvsai.core.client import http_error_detail

        said = http_error_detail(
            self._raise(
                400,
                '{"error":{"message":"messages[7]: tool_call_id not found"}}',
            )
        )
        self.assertIn("400", said)
        self.assertIn("tool_call_id not found", said)

    def test_an_unreadable_body_still_gives_the_code(self):
        import urllib.error

        e = urllib.error.HTTPError("http://x", 500, "Server Error", {}, None)
        said = http_error_detail(e)
        self.assertIn("500", said)

    def test_it_does_not_dump_a_whole_html_page(self):
        from yvsai.core.client import http_error_detail

        said = http_error_detail(self._raise(502, "<html>" + "x" * 9000))
        self.assertLess(len(said), 1200)


class TheCrashThatCausedIt(unittest.TestCase):
    """_w0 was assigned inside the branch that dispatches, and read by all of
    them."""

    def _tool_loop(self) -> str:
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("        while calls and not self._interrupt.is_set()")
        return src[i : src.index("\n    # ----", i)]

    def test_the_stamp_is_set_before_the_branch_that_reads_it(self):
        body = self._tool_loop()
        self.assertLess(
            body.index("_w0 = _time.time()"),
            body.index("kind, said,"),
        )

    def test_a_failed_turn_leaves_a_trace_event(self):
        body = self._tool_loop()
        i = body.index("except Exception as e:")
        self.assertIn("trace.event", body[i : i + 400])


def _bad_call(cid="c1", name="edit_file", args=""):
    """A tool call whose arguments string is not valid JSON."""
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


class AMalformedToolCallDoesNotPoisonTheConversation(unittest.TestCase):
    """The second failure a bad tool call causes, after the pairing one."""

    def _args(self, msgs, cid="c1"):
        out = repair_history(msgs)
        for m in out:
            for c in m.tool_calls or []:
                if c.get("id") == cid:
                    return c["function"]["arguments"]
        raise AssertionError("call not found")

    def convo(self, args):
        return [
            Message("user", "edit the file"),
            Message("assistant", "", tool_calls=[_bad_call(args=args)]),
            Message("tool", "error: needs path", tool_call_id="c1"),
        ]

    def test_empty_arguments_become_an_empty_object(self):
        self.assertEqual(self._args(self.convo("")), "{}")

    def test_arguments_that_are_not_json_are_replaced(self):
        self.assertEqual(self._args(self.convo("path=foo")), "{}")

    def test_truncated_json_is_replaced(self):
        """A stream cut off mid-arguments leaves a fragment."""
        self.assertEqual(self._args(self.convo('{"path": "app')), "{}")

    def test_valid_arguments_are_left_exactly_as_they_were(self):
        good = '{"path": "app.py", "content": "x"}'
        self.assertEqual(self._args(self.convo(good)), good)

    def test_a_dict_where_a_string_belongs_is_serialised(self):
        """Some paths build the call with an object, not the JSON text of one."""
        m = [
            Message("user", "go"),
            Message(
                "assistant",
                "",
                tool_calls=[
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "bash",
                            "arguments": {"cmd": "ls"},
                        },
                    }
                ],
            ),
            Message("tool", "ok", tool_call_id="c1"),
        ]
        got = self._args(m)
        self.assertIsInstance(got, str)
        self.assertEqual(json.loads(got), {"cmd": "ls"})

    def test_the_pairing_still_holds(self):
        out = repair_history(self.convo(""))
        ids = [m.tool_call_id for m in out if m.role == "tool"]
        self.assertEqual(ids, ["c1"])
        self.assertEqual(sum(1 for m in out if m.role == "tool"), 1)

    def test_a_missing_reply_is_still_filled(self):
        msgs = [
            Message("user", "go"),
            Message("assistant", "", tool_calls=[_bad_call(args="")]),
        ]
        out = repair_history(msgs)
        tool = [m for m in out if m.role == "tool"]
        self.assertEqual(len(tool), 1)
        self.assertEqual(
            [
                c["function"]["arguments"]
                for m in out
                for c in m.tool_calls or []
            ],
            ["{}"],
        )

    def test_it_does_not_mutate_the_caller_list(self):
        """The invariant the whole function is built on: history is what you
        can still scroll, and repairing it in place rewrites what you saw."""
        msgs = self.convo("")
        repair_history(msgs)
        self.assertEqual(msgs[1].tool_calls[0]["function"]["arguments"], "")

    def test_a_call_with_no_function_object_does_not_crash(self):
        """Malformed all the way down."""
        m = [
            Message("user", "go"),
            Message(
                "assistant", "", tool_calls=[{"id": "c1", "type": "function"}]
            ),
            Message("tool", "ok", tool_call_id="c1"),
        ]
        out = repair_history(m)  # must not raise
        self.assertTrue(out)

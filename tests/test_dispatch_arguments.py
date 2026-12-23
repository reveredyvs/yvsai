"""This client is aimed at small local models, and two of their failure modes
reach dispatch as an argument dict nobody wrote by hand.
"""

from __future__ import annotations

import json
import unittest

from yvsai.tools.registry import Registry, Tool


class Echo(Tool):
    name = "echo_tool"
    description = "echo"
    parameters = {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    }

    def run(self, command: str = "", **kw) -> str:
        return f"ran:{command}"


class TakesAnInput(Tool):
    """An MCP-shaped tool whose real parameter is called `input`."""

    name = "wrapped_tool"
    description = "takes a genuine input object"
    parameters = {
        "type": "object",
        "properties": {"input": {"type": "object"}},
        "required": ["input"],
    }

    def run(self, input=None, **kw) -> str:
        return f"got:{sorted((input or {}).keys())}"


class Envelopes(unittest.TestCase):
    def setUp(self):
        self.reg = Registry()
        self.reg.add_tool(Echo())
        self.reg.add_tool(TakesAnInput())

    def test_plain_arguments_still_work(self):
        out = self.reg.dispatch("echo_tool", '{"command": "ls"}')
        self.assertEqual(out, "ran:ls")

    def test_an_envelope_is_unwrapped(self):
        for key in ("params", "parameters", "input", "arguments", "args"):
            with self.subTest(key=key):
                args = json.dumps({key: {"command": "ls"}})
                self.assertEqual(
                    self.reg.dispatch("echo_tool", args), "ran:ls"
                )

    def test_a_real_parameter_is_not_unwrapped(self):
        """`input` is this tool's actual parameter, so the envelope rule must
        not reach inside it."""
        args = json.dumps({"input": {"command": "ls"}})
        self.assertEqual(
            self.reg.dispatch("wrapped_tool", args), "got:['command']"
        )

    def test_an_envelope_with_company_is_left_alone(self):
        """Two keys is not an envelope, it is a call that got one wrong."""
        args = json.dumps({"params": {"command": "ls"}, "timeout": 5})
        out = self.reg.dispatch("echo_tool", args)
        self.assertIn("needs", out)


class MissingArguments(unittest.TestCase):
    def setUp(self):
        self.reg = Registry()
        self.reg.add_tool(Echo())

    def test_the_error_names_what_was_wanted(self):
        out = self.reg.dispatch("echo_tool", "{}")
        self.assertIn("command", out)
        self.assertIn("echo_tool", out)

    def test_the_error_shows_the_shape(self):
        out = self.reg.dispatch("echo_tool", '{"nope": {"command": "ls"}}')
        self.assertIn('"command"', out)
        self.assertIn("nope", out)


class Kwargs(Tool):
    name = "kwargs_tool"
    description = "says what it was handed"
    parameters = {"type": "object", "properties": {"x": {"type": "string"}}}

    def run(self, **kw) -> str:
        return json.dumps(kw, sort_keys=True)


class ArgumentsAreNormalisedOnce(unittest.TestCase):
    """`Registry.arguments` is the door's own reading of a call's arguments for
    a caller that must show them to somebody before dispatch: a plugin's
    PreToolUse hook, the gate."""

    def setUp(self):
        self.reg = Registry()
        self.reg.add_tool(Echo())
        self.reg.add_tool(Kwargs())

    def test_a_repair_a_decode_and_an_unwrap(self):
        for raw in (
            '{"command": "ls",}',
            json.dumps(json.dumps({"command": "ls"})),
            json.dumps({"params": {"command": "ls"}}),
        ):
            args, why = self.reg.arguments("echo_tool", raw)
            self.assertEqual((dict(args), why), ({"command": "ls"}, ""), raw)

    def test_nothing_usable_is_the_doors_own_error(self):
        for raw in ("not json", '{"command": "ls"', "{}"):
            args, why = self.reg.arguments("echo_tool", raw)
            self.assertIsNone(args, raw)
            self.assertEqual(why, self.reg.dispatch("echo_tool", raw), raw)
            self.assertTrue(why.startswith("error"), why)

    def test_dispatch_hands_on_what_it_gave_without_reading_it_again(self):
        from yvsai.tools.registry import MAX_UNWRAP

        raw: dict = {"x": "inner"}
        for _ in range(MAX_UNWRAP + 1):
            raw = {"params": raw}
        args, why = self.reg.arguments("kwargs_tool", json.dumps(raw))
        self.assertEqual(why, "")
        self.assertEqual(
            json.loads(self.reg.dispatch("kwargs_tool", args)), dict(args)
        )


if __name__ == "__main__":
    unittest.main()


class EveryToolAnswersTheSameWay(unittest.TestCase):
    """The loop in the report was not about one tool."""

    def _tools(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.job_tools import JOB_TOOLS

        return [
            t
            for t in list(BUILTIN_TOOLS) + list(JOB_TOOLS)
            if (t.parameters or {}).get("required")
        ]

    def test_a_nested_call_is_understood(self):
        """Checked at the seam rather than by dispatching."""
        from yvsai.tools.registry import _missing, _unwrap

        for tool in self._tools():
            inner = {k: "x" for k in tool.parameters["required"]}
            encoded = json.dumps(inner)
            with self.subTest(tool=tool.name):
                self.assertEqual(_unwrap(tool, {"arguments": inner}), inner)
                self.assertEqual(_unwrap(tool, {"arguments": encoded}), inner)
                self.assertEqual(_missing(tool, inner), "")

    def test_a_missing_argument_names_the_parameters(self):
        for tool in self._tools():
            reg = Registry()
            reg.add_tool(tool)
            out = reg.dispatch(tool.name, "{}")
            with self.subTest(tool=tool.name):
                self.assertIn(tool.name, out)
                for k in tool.parameters["required"]:
                    self.assertIn(k, out)


class TheHarnessSaysSo(unittest.TestCase):
    """Recovery is the wrong layer to fix this at on its own."""

    def test_the_argument_shape_is_stated(self):
        from yvsai.core.params import HARNESS

        self.assertIn("flat", HARNESS)  # "one flat JSON object"
        self.assertIn("nest", HARNESS)  # "Never nest"


class AnEmptyPathSaysSo(unittest.TestCase):
    """Defence in depth for the message in the report."""

    def test_write_file_names_the_missing_parameter(self):
        from yvsai.tools.builtin import WriteFile

        out = WriteFile().run(path="", content="hello")
        self.assertIn("path", out)
        self.assertNotIn("is a directory", out)

    def test_read_file_names_the_missing_parameter(self):
        from yvsai.tools.builtin import ReadFile

        out = ReadFile().run(path="")
        self.assertIn("path", out)


class ShapesFromTheTrace(unittest.TestCase):
    """The arguments a real model really sent, copied out of trace.jsonl."""

    def setUp(self):
        self.reg = Registry()
        self.reg.add_tool(Echo())

    def test_the_envelope_holds_a_json_string(self):
        """Observed verbatim."""
        args = json.dumps({"arguments": '{"command": "ls"}'})
        self.assertEqual(self.reg.dispatch("echo_tool", args), "ran:ls")

    def test_an_envelope_inside_an_envelope(self):
        args = json.dumps({"arguments": '{"arguments": {"command": "ls"}}'})
        self.assertEqual(self.reg.dispatch("echo_tool", args), "ran:ls")

    def test_the_whole_thing_double_encoded(self):
        """The same mistake one level out."""
        args = json.dumps('{"command": "ls"}')
        self.assertEqual(self.reg.dispatch("echo_tool", args), "ran:ls")

    def test_empty_arguments_still_say_what_was_wanted(self):
        """There is nothing to recover, so the message is the whole of the
        answer."""
        out = self.reg.dispatch("echo_tool", "{}")
        self.assertIn('"command"', out)

    def test_a_string_that_is_not_json_is_not_forced(self):
        """Only unwrap what parses."""
        args = json.dumps({"arguments": "not json at all"})
        out = self.reg.dispatch("echo_tool", args)
        self.assertIn("needs", out)

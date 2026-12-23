"""A tool loaded mid-conversation does not move the front of the prompt."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from tests.test_screen_in_prompt import (  # noqa: E402
    LOW,
    _call,
    kit,
    run_send,
    system_of,
)
from yvsai.mcp.manager import Manager, ToolCall, add_doors  # noqa: E402
from yvsai.tools.registry import Registry, Tool, registry  # noqa: E402


class _T(Tool):
    def __init__(self, name, rules=""):
        self.name = name
        self.description = f"the {name} tool"
        self.parameters = {
            "type": "object",
            "properties": {"x": {"type": "string"}},
        }
        self._rules = rules
        self.ran: list[dict] = []

    def rules(self):
        return self._rules

    def run(self, **kw):
        self.ran.append(kw)
        return "ok"


def names(schemas) -> list[str]:
    return [s["function"]["name"] for s in schemas or []]


class _Kit(unittest.TestCase):
    """A registry with two tools in the array and three parked, and a manager
    of no servers over it."""

    def setUp(self):
        self.reg = Registry()
        self.reg.tools_enabled = True
        self.m = Manager()
        for n in ("alpha", "beta"):
            self.reg.add_tool(_T(n))
        add_doors(self.reg, self.m)
        self.parked = {
            n: _T(n, rules="RULES OF THE PAIR" if n != "solo" else "")
            for n in ("solo", "pair_a", "pair_b")
        }
        self.reg.parked.update(self.parked)
        p = mock.patch("yvsai.tools.registry.registry", self.reg)
        p.start()
        self.addCleanup(p.stop)


class ALoadLeavesTheArrayAlone(_Kit):
    def test_the_array_is_the_same_after_a_search(self):
        before = json.dumps(self.reg.tool_schemas())
        self.m.search_tools("", ["solo"])
        self.assertEqual(json.dumps(self.reg.tool_schemas()), before)

    def test_and_the_tool_is_there_to_run(self):
        self.m.search_tools("", ["solo"])
        self.assertIn("solo", self.reg.tools)
        self.assertEqual(self.reg.late, {"solo"})
        self.assertEqual(self.reg.dispatch("solo", {"x": "1"}), "ok")

    def test_it_is_loaded_and_not_sent(self):
        self.m.search_tools("", ["solo"])
        self.assertFalse(self.reg.sends("solo"))
        self.assertTrue(self.reg.loaded("solo"))
        self.assertTrue(self.reg.loaded("alpha"))
        self.assertFalse(self.reg.loaded("pair_a"))

    def test_the_index_in_the_prompt_does_not_move(self):
        before = self.m.index_block()
        self.assertIn("solo", before)
        self.m.search_tools("", ["solo"])
        self.assertEqual(self.m.index_block(), before)

    def test_the_index_says_how_a_loaded_tool_is_called(self):
        self.assertIn("tool_call", self.m.index_block())

    def test_a_load_this_program_makes_for_a_note_joins_the_array(self):
        # `job_watch` after a background job, an agent's finish: the
        # note names the tool and gives no definition to call it by.
        self.reg.unpark(["solo"])
        self.assertEqual(self.reg.late, set())
        self.assertIn("solo", names(self.reg.tool_schemas()))


class AColdPointPutsItInTheArray(_Kit):
    def test_settle_moves_what_was_loaded(self):
        self.m.search_tools("", ["solo"])
        self.assertEqual(self.reg.settle(), ["solo"])
        self.assertEqual(self.reg.late, set())
        self.assertIn("solo", names(self.reg.tool_schemas()))
        self.assertTrue(self.reg.sends("solo"))

    def test_the_index_is_taken_again_then(self):
        self.m.search_tools("", ["solo"])
        self.reg.settle()
        self.m.invalidate()
        self.assertNotIn("solo", self.m.index_block())

    def test_nothing_loaded_settles_nothing(self):
        self.assertEqual(self.reg.settle(), [])

    def test_a_fresh_attach_forgets_it(self):
        self.m.search_tools("", ["solo"])
        self.reg.park_extras(fresh=True)
        self.assertEqual(self.reg.late, set())

    def test_every_cold_point_settles(self):
        import inspect

        from yvsai.commands import session as C
        from yvsai.core.session import Session

        self.assertIn("registry.settle()", inspect.getsource(Session))
        self.assertIn(".settle()", inspect.getsource(C.reset_for_new))
        # And a conversation resumed never saw the definitions.
        self.assertIn(".settle()", inspect.getsource(C.cmd_resume))


class WhatTheSearchAnswers(_Kit):
    def test_how_to_call_it_and_its_definition(self):
        out = self.m.search_tools("", ["solo"])
        self.assertIn("Loaded 1 tool", out)
        self.assertIn("tool_call(name=", out)
        self.assertIn('{"name": "solo"', out)
        self.assertNotIn("by name now", out)

    def test_a_second_search_says_how_it_is_called(self):
        self.m.search_tools("", ["solo"])
        out = self.m.search_tools("", ["solo"])
        self.assertIn("Already loaded, call through tool_call: solo", out)
        self.assertNotIn("error", out)

    def test_a_tool_in_the_array_is_called_directly(self):
        out = self.m.search_tools("", ["alpha"])
        self.assertIn("Already loaded, call directly: alpha", out)

    def test_the_row_still_reads_it(self):
        from yvsai.mcp.manager import ToolSearchTool

        tool = ToolSearchTool(self.m)
        out = self.m.search_tools("", ["solo"])
        self.assertEqual(tool.view({}, out)["summary"], "loaded")
        again = self.m.search_tools("", ["solo"])
        self.assertEqual(tool.view({}, again)["summary"], "already loaded")


class RulesComeWithTheDefinition(_Kit):
    """A tool's rules ride the system prompt while the array carries the tool."""

    def test_they_are_owed_once_a_tool_with_rules_is_loaded(self):
        self.m.search_tools("", ["pair_a"])
        self.assertEqual(self.reg.owed_rules(), ["RULES OF THE PAIR"])

    def test_and_are_not_in_the_searchs_answer(self):
        self.assertNotIn("RULES", self.m.search_tools("", ["pair_a"]))

    def test_once_for_tools_that_share_them(self):
        self.m.search_tools("", ["pair_a", "pair_b"])
        self.assertEqual(self.reg.owed_rules(), ["RULES OF THE PAIR"])
        self.assertEqual(self.reg.owed_rules(), [])

    def test_and_not_again_for_the_second_of_the_pair(self):
        self.m.search_tools("", ["pair_a"])
        self.reg.owed_rules()
        self.m.search_tools("", ["pair_b"])
        self.assertEqual(self.reg.owed_rules(), [])

    def test_a_tool_with_none_owes_none(self):
        self.m.search_tools("", ["solo"])
        self.assertEqual(self.reg.owed_rules(), [])

    def test_a_tool_in_the_array_already_brought_them(self):
        self.reg.unpark(["pair_a"])  # this program's load: in the array
        self.m.search_tools("", ["pair_b"])
        self.assertEqual(self.reg.owed_rules(), [])

    def test_a_cold_point_forgets_what_was_said(self):
        self.m.search_tools("", ["pair_a"])
        self.reg.owed_rules()
        self.reg.settle()
        self.reg.parked["pair_a"] = self.reg.tools.pop("pair_a")
        self.m.search_tools("", ["pair_a"])
        self.assertEqual(self.reg.owed_rules(), ["RULES OF THE PAIR"])


class TheCallItStandsFor(_Kit):
    def setUp(self):
        super().setUp()
        self.m.search_tools("", ["solo"])

    def proxied(self, args):
        return self.reg.proxied("tool_call", json.dumps(args))

    def test_the_name_and_the_arguments_are_the_real_tools(self):
        fn, raw = self.proxied({"name": "solo", "arguments": {"x": "1"}})
        self.assertEqual(fn, "solo")
        self.assertEqual(json.loads(raw), {"x": "1"})

    def test_the_step_is_carried_in(self):
        fn, raw = self.proxied(
            {"name": "solo", "arguments": {"x": "1"}, "doing": "why"}
        )
        self.assertEqual(json.loads(raw), {"x": "1", "doing": "why"})

    def test_arguments_written_as_text_are_read(self):
        _fn, raw = self.proxied({"name": "solo", "arguments": '{"x": "1"}'})
        self.assertEqual(json.loads(raw), {"x": "1"})

    def test_no_arguments_is_none(self):
        fn, raw = self.proxied({"name": "solo"})
        self.assertEqual((fn, json.loads(raw)), ("solo", {}))

    def test_a_dict_is_read_as_text_is(self):
        fn, _raw = self.reg.proxied("tool_call", {"name": "solo"})
        self.assertEqual(fn, "solo")

    def test_any_other_call_is_itself(self):
        self.assertEqual(
            self.reg.proxied("alpha", '{"x":1}'), ("alpha", '{"x":1}')
        )

    def test_a_name_nothing_loaded_holds_stays_the_door(self):
        for args in (
            {"name": "pair_a"},  # parked, not loaded
            {"name": "nope"},
            {"name": "tool_call", "arguments": {"name": "solo"}},
            {"name": 7},
            {},
        ):
            fn, _raw = self.proxied(args)
            self.assertEqual(fn, "tool_call", args)

    def test_text_that_is_not_json_stays_the_door(self):
        self.assertEqual(
            self.reg.proxied("tool_call", "not json at all {")[0], "tool_call"
        )


class TheDoorRunsNothing(_Kit):
    def run_door(self, **kw):
        with mock.patch("yvsai.mcp.manager.manager", self.m):
            return ToolCall().run(**kw)

    def test_a_parked_name_is_told_to_load_it(self):
        out = self.run_door(name="solo")
        self.assertTrue(out.startswith("error"))
        self.assertIn('tool_search(names=["solo"])', out)
        self.assertEqual(self.parked["solo"].ran, [])

    def test_an_unknown_name_is_said(self):
        self.assertIn("no tool is named nope", self.run_door(name="nope"))

    def test_a_loaded_name_reaching_run_is_not_run(self):
        # Only a caller that skipped `proxied` gets here: answered,
        # never run without the gate.
        self.m.search_tools("", ["solo"])
        out = self.run_door(name="solo", arguments={"x": "1"})
        self.assertTrue(out.startswith("error"))
        self.assertEqual(self.parked["solo"].ran, [])

    def test_no_name_is_an_error(self):
        self.assertTrue(self.run_door().startswith("error"))

    def test_it_is_not_dangerous_and_never_parked(self):
        from yvsai.tools.registry import DOORS

        self.assertFalse(ToolCall.dangerous)
        self.assertEqual(DOORS, ("tool_search", "tool_call"))
        self.reg.kit_defer_count = 0
        self.reg.park_extras()
        self.assertIn("tool_call", self.reg.tools)
        self.assertIn("tool_search", self.reg.tools)

    def test_both_doors_come_together(self):
        reg = Registry()
        add_doors(reg, self.m)
        self.assertEqual(sorted(reg.tools), ["tool_call", "tool_search"])


class ATurn(unittest.TestCase):
    """A real `_send`: the model searches, then calls what it loaded through
    the door."""

    def turn(self, script, gated=False):
        kit(self)
        self.probe = _T("late_probe")
        self.probe.dangerous = gated
        registry.parked["late_probe"] = self.probe
        self.other = "late_probe"
        return run_send(self, script(self.other))

    def test_the_requests_after_the_load_carry_the_same_front(self):
        _s, reqs = self.turn(
            lambda o: [
                (LOW, _call(1, "tool_search", {"names": [o]})),
                (LOW, _call(2, "tool_call", {"name": o, "arguments": {}})),
                (LOW, None),
            ]
        )
        self.assertEqual(len(reqs), 3)
        self.assertEqual(reqs[0][1], reqs[1][1])
        self.assertEqual(reqs[1][1], reqs[2][1])
        self.assertNotIn(self.other, reqs[2][1])
        self.assertIn("tool_call", reqs[0][1])
        first = system_of(reqs[0][0])
        self.assertEqual(system_of(reqs[1][0]), first)
        self.assertEqual(system_of(reqs[2][0]), first)

    def test_the_gate_and_the_tool_see_the_real_call(self):
        from yvsai.core.session import Session

        asked: list[str] = []
        ran: list[tuple[str, dict]] = []
        real_view = registry.dispatch_view

        def view(fn, args):
            ran.append((fn, dict(args)))
            return real_view(fn, args)

        real_gate = Session._call_permitted

        def gate(inner, fn, *a, **kw):
            asked.append(fn)
            return real_gate(inner, fn, *a, **kw)

        with (
            mock.patch.object(registry, "dispatch_view", view),
            mock.patch.object(Session, "_call_permitted", gate),
        ):
            _s, reqs = self.turn(
                lambda o: [
                    (LOW, _call(1, "tool_search", {"names": [o]})),
                    (
                        LOW,
                        _call(
                            2,
                            "tool_call",
                            {"name": o, "arguments": {}, "doing": "x"},
                        ),
                    ),
                    (LOW, None),
                ],
                gated=True,
            )
        # The card is the real tool's.
        self.assertEqual(asked, ["tool_search", self.other])
        self.assertEqual(self.probe.ran, [])
        self.assertNotIn(self.other, [fn for fn, _a in ran])
        said = [str(m.content) for m in reqs[-1][0] if m.role == "tool"]
        self.assertTrue(any("was not answered" in t for t in said), said)

    def test_an_ungated_tool_runs_with_its_own_arguments(self):
        self.turn(
            lambda o: [
                (LOW, _call(1, "tool_search", {"names": [o]})),
                (
                    LOW,
                    _call(
                        2,
                        "tool_call",
                        {"name": o, "arguments": {"x": "1"}, "doing": "y"},
                    ),
                ),
                (LOW, None),
            ]
        )
        self.assertEqual(self.probe.ran, [{"x": "1"}])

    def test_history_keeps_the_models_own_spelling(self):
        s, _reqs = self.turn(
            lambda o: [
                (LOW, _call(1, "tool_search", {"names": [o]})),
                (LOW, _call(2, "tool_call", {"name": o, "arguments": {}})),
                (LOW, None),
            ]
        )
        said = [
            c["function"]["name"]
            for m in s.history
            for c in (getattr(m, "tool_calls", None) or [])
        ]
        self.assertEqual(said, ["tool_search", "tool_call"])

    def test_a_call_under_the_real_name_still_runs(self):
        ran: list[str] = []
        real_view = registry.dispatch_view

        def view(fn, args):
            ran.append(fn)
            return real_view(fn, args)

        with mock.patch.object(registry, "dispatch_view", view):
            _s, reqs = self.turn(
                lambda o: [
                    (LOW, _call(1, "tool_search", {"names": [o]})),
                    (LOW, _call(2, o, {})),
                    (LOW, None),
                ]
            )
        said = [str(m.content)[:400] for m in reqs[-1][0] if m.role == "tool"]
        self.assertIn(self.other, ran, said)

    def test_the_door_for_a_tool_never_loaded_runs_nothing(self):
        s, reqs = self.turn(
            lambda o: [
                (LOW, _call(1, "tool_call", {"name": o, "arguments": {}})),
                (LOW, None),
            ]
        )
        answer = [
            m.content
            for m in reqs[1][0]
            if m.role == "tool" and isinstance(m.content, str)
        ]
        self.assertTrue(any("is not loaded" in a for a in answer), answer)


if __name__ == "__main__":
    unittest.main()

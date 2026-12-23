"""The tools array stays put across requests, and the kit knob is honoured."""

from __future__ import annotations

import unittest

from yvsai.tools.registry import KIT_DEFER_COUNT, Registry


class FakeTool:
    def __init__(self, name: str):
        self.name = name
        self.description = f"tool {name}"

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {"type": "object", "properties": {}},
            },
        }


def _names(schemas) -> list[str]:
    return sorted(s["function"]["name"] for s in schemas)


def _offered(registry: Registry) -> list[str]:
    """The offered set, the way tool_schemas() builds it, without the
    tool_search side effects a unit test must not drag in."""
    return _names([t.schema() for t in registry.tools.values()])


def _filled(registry: Registry, count: int) -> None:
    for i in range(count):
        registry.add_tool(FakeTool(f"tool_{i:02d}"))


class TestKitKnob(unittest.TestCase):
    def test_default_is_the_shipped_constant(self):
        self.assertEqual(Registry.kit_defer_count, KIT_DEFER_COUNT)

    def test_parking_honours_the_knob(self):
        r = Registry()
        r.tools_enabled = True
        _filled(r, 40)
        moved = r.park_extras()
        self.assertTrue(moved, "a 40-tool kit must park past the default")
        self.assertEqual(len(r.tools), 0)

        big = Registry()
        big.tools_enabled = True
        big.kit_defer_count = 999
        _filled(big, 40)
        self.assertEqual(
            big.park_extras(), [], "a knob above the kit must park nothing"
        )
        self.assertEqual(len(big.tools), 40)

    def test_array_stable_across_requests_after_unpark(self):
        r = Registry()
        r.tools_enabled = True
        _filled(r, 40)
        r.park_extras()
        self.assertEqual(_offered(r), [], "everything parks past the default")

        r.unpark(["tool_05", "tool_06"])
        first = _offered(r)
        r.park_extras()  # the next request's re-park pass
        second = _offered(r)
        self.assertEqual(first, second, "a load must survive the next request")
        self.assertIn("tool_05", second)
        self.assertIn("tool_06", second)
        self.assertNotIn("tool_07", second)

    def test_a_load_before_the_first_parking_holds(self):
        r = Registry()
        r.tools_enabled = True
        _filled(r, 40)
        self.assertEqual(r.unpark(["tool_05"]), [])
        r.park_extras()
        self.assertEqual(_offered(r), ["tool_05"])


if __name__ == "__main__":
    unittest.main()

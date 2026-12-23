"""What the model is told about the screen, and when the prefix may move."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import replhooks
from yvsai.core.compaction import est_tokens  # noqa: E402
from yvsai.core.params import HARNESS, SCREEN_RULES  # noqa: E402
from yvsai.core.screen import consent, private  # noqa: E402
from yvsai.tools.builtin import BUILTIN_TOOLS  # noqa: E402
from yvsai.tools.registry import KIT_CORE, registry  # noqa: E402
from yvsai.tools.screen import SCREEN_TOOLS, ScreenAct, ScreenLook  # noqa: E402

NAMES = tuple(t.name for t in SCREEN_TOOLS)
HEAD = "## The screen"
LINE = "Private screen:"
CTX = 32768
LOW = int(CTX * 0.10)
HIGH = int(CTX * 0.85)

# The vendors test_prompt holds HARNESS to, and the advisor's own list.
VENDORS = (
    "claude",
    "gpt",
    "qwen",
    "llama",
    "gemini",
    "openai",
    "anthropic",
    "mistral",
    "deepseek",
)


def keep_registry(test: unittest.TestCase) -> None:
    """Snapshot the process-wide registry and put it back after the test."""
    saved = (
        dict(registry.tools),
        dict(registry.parked),
        set(registry.unparked),
        registry.kit_defer_count,
        registry.tools_enabled,
        set(registry.late),
    )

    def restore():
        registry.tools.clear()
        registry.tools.update(saved[0])
        registry.parked.clear()
        registry.parked.update(saved[1])
        registry.unparked.clear()
        registry.unparked.update(saved[2])
        registry.kit_defer_count = saved[3]
        registry.tools_enabled = saved[4]
        registry.late.clear()
        registry.late.update(saved[5])

    test.addCleanup(restore)


def kit(test: unittest.TestCase, defer: int = 5, park: bool = True) -> None:
    """The built-ins, the three screen tools and tool_search, in a kit small
    enough to park (`defer` below its size) unless told otherwise."""
    from yvsai.mcp.manager import add_doors, manager

    keep_registry(test)
    registry.tools.clear()
    registry.parked.clear()
    registry.unparked.clear()
    registry.late.clear()
    for tl in BUILTIN_TOOLS:
        registry.add_tool(tl)
    for tl in SCREEN_TOOLS:
        registry.add_tool(tl)
    add_doors(registry, manager)
    registry.tools_enabled = True
    registry.kit_defer_count = defer
    if park:
        registry.park_extras(fresh=True)


def judged_as(test: unittest.TestCase, state: str) -> None:
    """The one answer to "which state is judged", fixed for a test that is
    about the prefix and not about the machine."""
    p = mock.patch.object(consent, "judged", return_value=(state, False))
    p.start()
    test.addCleanup(p.stop)
    startable(test)


def startable(test: unittest.TestCase) -> None:
    """A machine that has what a screen needs (`private.missing()` names
    nothing), for a test about the prefix and not about the machine."""
    from yvsai.core.screen import private

    p = mock.patch.object(private, "missing", return_value=[])
    p.start()
    test.addCleanup(p.stop)


def session():
    from yvsai.core.session import Session

    return Session()


def blocks(s) -> str:
    return "\n\n".join(s._system_blocks())


def _call(n: int, name: str, args: dict) -> dict:
    return {
        "id": f"c{n}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def run_send(test: unittest.TestCase, script, history=None, text="go"):
    from yvsai.core.client import Stats

    s = session()
    s.settings = {**s.settings, "ctx": CTX}
    s.srv.state.running = True
    s._ctx_cache = CTX
    s._session_id = None
    # Session() reads the kit size off its settings; the test's is the one
    # that decides what parks.
    seen: list[tuple[str, list, list]] = []
    it = iter(enumerate(script, 1))
    summary = (
        "## Outstanding\nNone.\n\n## Goal\nship it\n\n"
        "## Constraints & preferences\n- none\n\n## Done\n1. read a.py\n\n"
        "## State\ncwd /work\n\n## Blocked\nnone\n"
    )

    class Client:
        def stream_chat(inner, messages, settings, **kw):
            kind = kw.get("kind")
            names = [t["function"]["name"] for t in (kw.get("tools") or [])]
            seen.append((kind, list(messages), names))
            if kind == "compaction":
                return summary, Stats(), []
            if kind != "turn":
                return "", Stats(), []
            _n, (tokens, call) = next(it)
            st = Stats(prompt_tokens=tokens)
            if call is not None:
                return "", st, call if isinstance(call, list) else [call]
            return "done", st, []

    s.client = Client()
    if history is not None:
        s.history = history
    s._send(text)
    return s, [(m, n) for k, m, n in seen if k == "turn"]


def system_of(msgs) -> str:
    return msgs[0].content if msgs and msgs[0].role == "system" else ""


def a_parked_builtin() -> str:
    """A built-in that parks and is no screen tool: the control's load."""
    for tl in BUILTIN_TOOLS:
        if tl.name not in KIT_CORE and tl.name not in NAMES:
            return tl.name
    raise unittest.SkipTest("every built-in is in the core")


class TheRules(unittest.TestCase):
    def setUp(self):
        kit(self)
        judged_as(self, "fenced")
        self.s = session()
        registry.kit_defer_count = 5

    def test_a_session_that_never_loaded_a_screen_tool_carries_neither_block(
        self,
    ):
        # The precondition, or this passes for a kit that never parked.
        self.assertIn("screen_look", registry.parked)
        text = blocks(self.s)
        self.assertNotIn(HEAD, text)
        self.assertNotIn(LINE, text)

    def test_loading_one_screen_tool_brings_the_rules_and_the_line(self):
        registry.unpark(["screen_look"])
        text = blocks(self.s)
        self.assertIn(HEAD, text)
        self.assertIn("Private screen: fenced.", text)

    def test_the_rules_sit_after_harness(self):
        registry.unpark(["screen_look"])
        parts = self.s._system_blocks()
        self.assertGreater(parts.index(SCREEN_RULES), parts.index(HARNESS))

    def test_a_fresh_attach_drops_them_again(self):
        registry.unpark(["screen_look"])
        self.assertIn(HEAD, blocks(self.s))
        registry.park_extras(fresh=True)
        self.assertIn("screen_look", registry.parked)
        text = blocks(self.s)
        self.assertNotIn(HEAD, text)
        self.assertNotIn(LINE, text)

    def test_three_builds_after_the_load_are_equal(self):
        registry.unpark(["screen_look"])
        a, b, c = (self.s._system_blocks() for _ in range(3))
        self.assertEqual(a, b)
        self.assertEqual(b, c)


class TheTurns(unittest.TestCase):
    """A real `_send`, read off the requests the stub was sent."""

    def setUp(self):
        judged_as(self, "fenced")

    def test_a_fresh_boots_first_turn_carries_neither(self):
        # Tools just added, nothing parked yet
        kit(self, park=False)
        self.assertIn("screen_look", registry.tools)
        _s, reqs = run_send(self, [(LOW, None)])
        msgs, names = reqs[0]
        self.assertNotIn("screen_look", names)
        self.assertNotIn(HEAD, system_of(msgs))
        self.assertNotIn(LINE, system_of(msgs))

    def test_the_turn_that_loads_the_tools_gets_the_rules(self):
        # With the definition, in the search's answer, and nowhere in
        # front of it
        kit(self)
        load = _call(1, "tool_search", {"names": ["screen_look"]})
        _s, reqs = run_send(self, [(LOW, load), (LOW, None)])
        self.assertEqual(len(reqs), 2)
        self.assertEqual(system_of(reqs[0][0]), system_of(reqs[1][0]))
        self.assertEqual(reqs[0][1], reqs[1][1])
        self.assertNotIn(HEAD, system_of(reqs[1][0]))
        answer = [
            m.content
            for m in reqs[1][0]
            if m.role == "tool" and isinstance(m.content, str)
        ]
        self.assertTrue(any("tool_call" in a for a in answer))
        # As this program's note beside the answer, outside the
        # envelope that marks the answer as somebody else's text.
        (said,) = [a for a in answer if HEAD in a]
        note = said.index('kind="tool_rules"')
        self.assertLess(said.index("</untrusted_data_"), note)
        self.assertLess(note, said.index(HEAD))

    def test_a_round_that_loads_some_other_tool_leaves_the_system_message_alone(
        self,
    ):
        # The control: a load that is not a screen tool's is no reason
        # to rebuild, and the system message goes out byte-identical.
        kit(self)
        other = a_parked_builtin()
        load = _call(1, "tool_search", {"names": [other]})
        _s, reqs = run_send(self, [(LOW, load), (LOW, None)])
        self.assertNotIn(other, reqs[1][1])
        self.assertEqual(reqs[0][1], reqs[1][1])
        self.assertEqual(system_of(reqs[0][0]), system_of(reqs[1][0]))

    def test_the_next_turn_sends_the_same_system_message(self):
        kit(self)
        load = _call(1, "tool_search", {"names": ["screen_look"]})
        s, reqs = run_send(self, [(LOW, load), (LOW, None)])
        first = system_of(reqs[1][0])
        from yvsai.core.client import Stats

        sent: list[str] = []

        class Again:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") == "turn":
                    sent.append(system_of(messages))
                return "done", Stats(prompt_tokens=LOW), []

        s.client = Again()
        s._send("and again")
        s._send("and once more")
        self.assertEqual(sent, [first, first])

    def test_a_compaction_after_the_load_keeps_the_rules(self):
        from yvsai.core.client import Message

        kit(self)
        h = [Message("user", "start"), Message("assistant", "ok")]
        h += [Message("user", f"turn {i} " + "x" * 900) for i in range(60)]
        h += [Message("assistant", "reply")]
        load = _call(1, "tool_search", {"names": ["screen_look"]})
        work = _call(2, "compute", {"expression": "2+2"})
        _s, reqs = run_send(
            self, [(LOW, load), (HIGH, work), (LOW, None)], history=h
        )
        self.assertEqual(len(reqs), 3)
        last = reqs[2][0]
        texts = [m.content for m in last if isinstance(m.content, str)]
        self.assertTrue(any('kind="compacted"' in t for t in texts))
        self.assertIn(HEAD, system_of(last))

    def test_a_kit_that_parks_nothing_carries_the_rules_from_the_start(self):
        # It carries the schemas from the start, so it carries the
        # rules.
        kit(self, defer=1000, park=False)
        _s, reqs = run_send(self, [(LOW, None)])
        self.assertIn("screen_look", reqs[0][1])
        self.assertIn(HEAD, system_of(reqs[0][0]))


class TheRegistrysAnswer(unittest.TestCase):
    def setUp(self):
        kit(self, park=False)

    def test_sends_is_false_for_an_extra_not_yet_parked(self):
        self.assertIn("screen_look", registry.tools)
        self.assertFalse(registry.sends("screen_look"))
        # And the core is sent whatever the count.
        self.assertTrue(registry.sends("bash"))

    def test_sends_is_true_after_a_search_loaded_it_and_moves_nothing(self):
        registry.park_extras(fresh=True)
        registry.unpark(["screen_look"])
        before = (
            dict(registry.tools),
            dict(registry.parked),
            set(registry.unparked),
        )
        self.assertTrue(registry.sends("screen_look"))
        self.assertFalse(registry.sends("screen_act"))
        self.assertEqual(
            before,
            (
                dict(registry.tools),
                dict(registry.parked),
                set(registry.unparked),
            ),
        )

    def test_it_agrees_with_what_tool_schemas_sends(self):
        registry.park_extras(fresh=True)
        registry.unpark(["screen_open"])
        claimed = {
            n
            for n in list(registry.tools) + list(registry.parked)
            if registry.sends(n)
        }
        sent = {t["function"]["name"] for t in registry.tool_schemas()}
        self.assertEqual(claimed, sent)

    def test_nothing_is_sent_with_tools_off(self):
        registry.kit_defer_count = 1000
        registry.tools_enabled = False
        self.assertIsNone(registry.tool_schemas())
        self.assertFalse(registry.sends("screen_look"))


class _Live(unittest.TestCase):
    """A real screen, installed as the process's one screen."""

    STATE = "fenced"

    def setUp(self):
        from tests import screenrig

        screenrig.need("Xvfb", "dbus-daemon")
        if self.STATE not in screenrig.buildable():
            self.skipTest(f"this machine cannot build a {self.STATE} screen")
        cm = screenrig.force(self.STATE)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.p = private.Private()
        pp = mock.patch.object(private, "_current", self.p)
        pp.start()
        self.addCleanup(pp.stop)


class TheScreenDoesNotMoveThePrefix(_Live):
    def test_starting_and_stopping_a_screen_does_not_move_the_prefix(self):
        kit(self)
        registry.unpark(["screen_look"])
        s = session()
        registry.kit_defer_count = 5
        before = s._system_blocks()
        self.assertIn(SCREEN_RULES, before)
        self.addCleanup(self.p.stop)
        self.p.start()
        self.assertTrue(self.p.alive)
        mid = s._system_blocks()
        self.p.stop()
        self.assertEqual(before, mid)
        self.assertEqual(before, s._system_blocks())


class TheLine(unittest.TestCase):
    def setUp(self):
        kit(self)
        registry.unpark(["screen_look"])

    def line(self, state: str) -> str:
        from tests import screenrig
        from yvsai.core.session import _screen_line

        cm = screenrig.force(state)
        cm.__enter__()
        try:
            return _screen_line()
        finally:
            cm.__exit__(None, None, None)

    def test_the_line_has_its_own_word_in_each_state(self):
        from tests import screenrig

        for forced, word in (
            ("fenced", "fenced."),
            ("unsealed", "not sealed."),
            ("no_namespace", "not fenced."),
        ):
            with self.subTest(state=forced):
                if forced not in screenrig.buildable():
                    continue
                line = self.line(forced)
                self.assertTrue(line.startswith(f"{LINE} {word}"), line)
                self.assertTrue(line.endswith("\n"))
                self.assertEqual(line.count("\n"), 1)

    def test_only_the_fenced_state_is_called_fenced(self):
        from yvsai.core.session import _SCREEN_LINES

        for state, line in _SCREEN_LINES.items():
            with self.subTest(state=state):
                head = line.split(".")[0]
                if state == "fenced":
                    self.assertEqual(head, f"{LINE} fenced")
                else:
                    self.assertNotEqual(head, f"{LINE} fenced")

    def test_it_never_says_whether_one_is_running(self):
        from yvsai.core.session import _SCREEN_LINES

        for line in _SCREEN_LINES.values():
            low = line.lower()
            for word in ("running", "started", "stopped", "is up"):
                self.assertNotIn(word, low)

    def test_an_unknown_state_is_never_called_fenced(self):
        from yvsai.core.session import _screen_line

        judged_as(self, "")
        self.assertIn("not fenced.", _screen_line())

    def test_the_line_is_empty_without_the_tools(self):
        from yvsai.core.session import _screen_line

        registry.park_extras(fresh=True)
        self.assertEqual(_screen_line(), "")

    def test_the_line_sits_after_the_sandbox_line(self):
        from tests import screenrig

        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        cm = screenrig.force("fenced")
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        env = session()._env_block()
        self.assertGreater(env.index(LINE), env.index("Sandbox: workspace."))


class TheRulesText(unittest.TestCase):
    def test_the_rules_fit_their_ceiling_and_name_no_vendor(self):
        self.assertLessEqual(est_tokens(SCREEN_RULES), 450)
        low = SCREEN_RULES.lower()
        for word in VENDORS:
            self.assertNotIn(word, low)

    def test_the_rules_and_the_tool_say_what_a_press_is_for(self):
        """The rule, the description and the refusal say one thing."""
        from yvsai.tools.screen import ScreenAct

        self.assertIn(
            "by id: press a button, set_text a field,\n  click anything else",
            SCREEN_RULES,
        )
        self.assertNotIn("press and set_text by id", SCREEN_RULES)
        d = ScreenAct.description
        self.assertIn("a list row, a tab, a label — is clicked", d)

    def test_it_is_a_section_of_nine_rules(self):
        self.assertTrue(SCREEN_RULES.startswith(HEAD + "\n"))
        bullets = [
            ln for ln in SCREEN_RULES.splitlines() if ln.startswith("- ")
        ]
        self.assertEqual(len(bullets), 9)

    def test_harness_did_not_grow(self):
        self.assertNotIn("screen_", HARNESS)
        self.assertNotIn(HEAD, HARNESS)

    def test_every_tool_the_rules_name_exists(self):
        named = set(re.findall(r"screen_[a-z]+", SCREEN_RULES))
        self.assertTrue(named)
        for name in named:
            self.assertIn(name, NAMES)

    def test_every_act_and_parameter_the_rules_name_is_in_a_schema(self):
        # Computed from the schemas, not a list here
        acts = set(ScreenAct.parameters["properties"]["act"]["enum"])
        params = {p for t in SCREEN_TOOLS for p in t.parameters["properties"]}
        for word in ("press", "set_text", "click", "type"):
            with self.subTest(act=word):
                self.assertIn(word, SCREEN_RULES.lower())
                self.assertIn(word, acts)
        known = set(NAMES) | acts | params
        for ident in re.findall(r"\b[a-z]+_[a-z_]+\b", SCREEN_RULES):
            with self.subTest(identifier=ident):
                self.assertIn(ident, known)
        # And anything set as code is a name the model can type.
        for code in re.findall(r"`([^`]+)`", SCREEN_RULES):
            with self.subTest(code=code):
                self.assertIn(code, known)

    def test_the_rules_name_wait_and_the_look_tool_has_it(self):
        self.assertIn("`screen_look` with `wait`", SCREEN_RULES)
        self.assertIn("wait", ScreenLook.parameters["properties"])
        self.assertIn("picture", ScreenLook.parameters["properties"])

    def test_no_rule_promises_always(self):
        # The guard reads labels; a keystroke can still send. The act
        # tool's description says the same and neither says "always".
        self.assertNotIn("always", SCREEN_RULES.lower())
        self.assertNotIn("always", ScreenAct.description.lower())


class TheContextReport(unittest.TestCase):
    def setUp(self):
        kit(self)
        judged_as(self, "fenced")

    def test_context_counts_the_block_in_the_system_prompt_while_it_is_sent(
        self,
    ):
        from yvsai.core import compaction

        s = session()
        registry.kit_defer_count = 5

        def system_bucket() -> int:
            out = compaction.breakdown(
                system_prompt=blocks(s),
                memory_block="",
                skills_block="",
                tools=None,
                history=[],
                ctx_limit=CTX,
            )
            return next(b.tokens for b in out["buckets"] if b.id == "system")

        before = system_bucket()
        registry.unpark(["screen_look"])
        after = system_bucket()
        self.assertGreaterEqual(after - before, est_tokens(SCREEN_RULES))


class TheDesktopLine(unittest.TestCase):
    ENDING = " screen_open starts one on a private screen instead."

    def setUp(self):
        from tests import screenrig

        kit(self)
        startable(self)
        self.states = screenrig.buildable()

    def line(self, state: str) -> str:
        from tests import screenrig
        from yvsai.core import sandbox
        from yvsai.core.session import _desktop_line

        cm = screenrig.force(state)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        if not sandbox.desktop_closed():
            self.skipTest(f"the desktop is not closed in {state} here")
        return _desktop_line()

    def test_a_fenced_session_is_told_where_a_window_can_open(self):
        if "fenced" not in self.states:
            self.skipTest("this machine cannot build a fenced screen")
        self.assertTrue(self.line("fenced").endswith(self.ENDING))

    def test_a_session_whose_screen_needs_a_card_is_not_sent_to_the_tool(
        self,
    ):
        if "unsealed" not in self.states:
            self.skipTest("this machine cannot build an unsealed screen")
        line = self.line("unsealed")
        self.assertTrue(line)
        self.assertNotIn("screen_open", line)

    def test_without_the_tools_the_line_is_as_it_was(self):
        if "fenced" not in self.states:
            self.skipTest("this machine cannot build a fenced screen")
        for n in NAMES:
            registry.tools.pop(n, None)
            registry.parked.pop(n, None)
        line = self.line("fenced")
        self.assertTrue(line)
        self.assertNotIn("screen_open", line)
        self.assertTrue(line.endswith("not a missing package."))

    def test_with_the_sandbox_off_there_is_still_no_line(self):
        """About the SHELL: with the setting off a command is not fenced, and
        reaches whatever display the terminal has."""
        from tests import screenrig
        from yvsai.core import sandbox
        from yvsai.core.session import _desktop_line

        # `force` puts the five fields back; the setting is off inside.
        with screenrig.force("no_namespace"):
            sandbox.configure("off", "", "deny")
            self.assertEqual(_desktop_line(), "")


class TheParkedList(unittest.TestCase):
    def test_each_screen_tools_line_holds_its_whole_first_sentence(self):
        kit(self)
        lines = "\n".join(registry.parked_lines())
        for t in SCREEN_TOOLS:
            with self.subTest(tool=t.name):
                first = t.description.split(". ")[0] + "."
                self.assertIn(f"- {t.name}: {first}", lines)


class AChild(unittest.TestCase):
    def test_a_registry_without_the_tools_carries_neither_block(self):
        # A child registers no screen tool (Repl does), so neither
        # block.
        from yvsai.core.session import _screen_line, _screen_loaded

        keep_registry(self)
        for n in NAMES:
            registry.tools.pop(n, None)
            registry.parked.pop(n, None)
        self.assertFalse(_screen_loaded())
        self.assertEqual(_screen_line(), "")


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()

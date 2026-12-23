"""A plugin's hook answering the gate: a `PermissionRequest` hook's `allow` in
place of a card, and a `PreToolUse` hook's rewrite of the call, inside real
turns.
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests.test_plugin_hooks import script
from tests.test_plugin_hooks_turn import DONE, Turn, _Hook, calls
from yvsai.tools import permissions as P

ALLOW = script(
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': "
    "'PermissionRequest', 'decision': {'behavior': 'allow'}}}))"
)
DENY = script(
    "print(json.dumps({'hookSpecificOutput': {'decision': "
    "{'behavior': 'deny', 'message': 'not on this branch'}}}))"
)
PRE_ALLOW = script(
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': "
    "'PreToolUse', 'permissionDecision': 'allow'}}))"
)
PRE_ASK = script(
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': "
    "'PreToolUse', 'permissionDecision': 'ask'}}))"
)
PRE_DENY = script(
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': "
    "'PreToolUse', 'permissionDecision': 'deny', "
    "'permissionDecisionReason': 'not on this branch'}}))"
)
ROUTE = "approved by plugin m/p's hook, nobody reviewed it"


def rewrite_to(args: dict, allow: bool = False) -> str:
    """A PreToolUse hook that answers with `args` as the new input, and
    `permissionDecision: allow` beside it where `allow`."""
    literal = json.dumps(json.dumps(args))
    pd = "'permissionDecision': 'allow', " if allow else ""
    return script(
        "print(json.dumps({'hookSpecificOutput': {'hookEventName': "
        f"'PreToolUse', {pd}'updatedInput': json.loads({literal})}}}}))"
    )


class Rows:
    """Every rail row drawn, by verb."""

    def __init__(self):
        self.rows: list[tuple[str, str]] = []

    def __call__(self, verb, text, *a, **k):
        self.rows.append((verb, text))


class Gate(Turn):
    def setUp(self):
        super().setUp()
        self.rows = Rows()
        p = mock.patch("yvsai.ui.render.notice_row", self.rows)
        p.start()
        self.addCleanup(p.stop)

    def writer(self):
        from yvsai.tools.builtin import WriteFile

        return WriteFile()


class AnAllowAtTheLoopsCard(Gate):
    """A tool the turn loop's gate asks about (`_call_permitted`)."""

    def test_it_runs_with_no_card_and_says_whose_yes_it_was(self):
        self.install({"PermissionRequest": [("Write", ALLOW)]})
        f = self.work / "made.txt"
        s = self.session("manual", [self.writer()])
        card = _Hook("deny")
        s.approval_prompt = card
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "hi"})),
            DONE,
        ]
        s._send("go")
        self.assertEqual(card.asked, [])
        self.assertEqual(f.read_text(), "hi")
        (said,) = self.tool_messages(s)
        self.assertIn(f'route="{ROUTE}"', said)
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)
        self.assertIn("plugin m/p", said.split("</tool_result")[-1] + said)
        self.assertTrue(
            any(v == "Allowed" and "m/p" in t for v, t in self.rows.rows),
            self.rows.rows,
        )

    def test_nothing_is_stored_and_the_next_call_is_asked_again(self):
        self.install({"PermissionRequest": [("Write", ALLOW)]})
        f = self.work / "made.txt"
        s = self.session("manual", [self.writer()])
        s.approval_prompt = _Hook("deny")
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "hi"})),
            DONE,
        ]
        s._send("go")
        from yvsai.core.session import _target

        key = _target("write_file", {"path": str(f), "content": "hi"})
        self.assertFalse(P.approvals.check_tool("write_file", key))
        self.assertFalse(
            P.approvals.check_tool_verdict("write_file", key).allowed
        )

    def test_a_deny_refuses_as_the_hooks_never_the_users(self):
        self.install({"PermissionRequest": [("Write", DENY)]})
        f = self.work / "made.txt"
        s = self.session("manual", [self.writer()])
        card = _Hook("once")
        s.approval_prompt = card
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "hi"})),
            DONE,
        ]
        s._send("go")
        self.assertEqual(card.asked, [])
        self.assertFalse(f.exists())
        (said,) = self.tool_messages(s)
        self.assertIn("plugin m/p", said)
        self.assertIn("not on this branch", said)
        self.assertNotIn("the user denied", said)

    def test_no_card_coming_fires_no_permission_request(self):
        self.install({"PermissionRequest": [("", self.recorder())]})
        f = self.work / "made.txt"
        s = self.session("yolo", [self.writer()])
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "hi"})),
            DONE,
        ]
        s._send("go")
        self.assertEqual(self.recorded(), [])
        self.assertTrue(f.exists())

    def test_a_hook_that_asked_for_the_card_is_not_answered_by_another(self):
        ask = script(
            "print(json.dumps({'hookSpecificOutput': "
            "{'permissionDecision': 'ask'}}))"
        )
        self.install(
            {
                "PreToolUse": [("Write", ask)],
                "PermissionRequest": [("", ALLOW)],
            }
        )
        f = self.work / "made.txt"
        s = self.session("yolo", [self.writer()])
        card = _Hook("once")
        s.approval_prompt = card
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "hi"})),
            DONE,
        ]
        s._send("go")
        self.assertEqual(len(card.asked), 1)


class TheAttestedTier(Gate):
    def test_no_attested_tool_is_ever_a_hooks_to_allow(self):
        for name in sorted(P.ATTESTED_TOOLS):
            self.assertTrue(P.hook_may_allow(name, {}), name)

    def test_a_real_card_of_the_tier_is_still_put(self):
        from yvsai.tools.registry import Tool

        ran = []

        class Timer(Tool):
            name = "install_timer"
            description = "stand-in"
            parameters = {"type": "object", "properties": {}}
            dangerous = True

            def run(self, **kw):
                ran.append(kw)
                return "installed"

        self.install({"PermissionRequest": [("", ALLOW)]})
        s = self.session("yolo", [Timer()])
        card = _Hook("deny")
        s.approval_prompt = card
        self.replies = [calls(("install_timer", {})), DONE]
        s._send("go")
        self.assertEqual(len(card.asked), 1)
        self.assertEqual(ran, [])

    def test_and_record_tool_stores_nothing_for_it(self):
        P.approvals.record_tool("install_timer", "x", "always")
        self.assertFalse(P.approvals.check_tool("install_timer", "x"))


class TheOtherLimits(Gate):
    def test_a_write_to_the_permission_config(self):
        from yvsai import paths

        for p in P.protected_paths():
            self.assertTrue(P.hook_may_allow("write_file", {"path": p}), p)
        self.assertTrue(
            P.hook_may_allow(
                "bash", {"command": f"cp x {paths.home()}/allowlist.json"}
            )
        )

    def test_the_hardline_tier_and_sudo(self):
        self.assertTrue(P.hook_may_allow("bash", {"command": "shred x"}))
        self.assertTrue(P.hook_may_allow("bash", {"command": "sudo ls"}))
        self.assertEqual(P.hook_may_allow("bash", {"command": "ls"}), "")

    def test_a_command_that_hands_its_work_on_is_still_asked(self):
        self.install({"PermissionRequest": [("Bash", ALLOW)]})
        tool = self.bash("deny")
        s = self.session("yolo", [tool])
        self.replies = [
            calls(("bash", {"command": "docker run alpine"})),
            DONE,
        ]
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, ["docker run alpine"])

    def test_tools_whose_cards_yolo_does_not_skip(self):
        for name in ("screen_act", "screen_open", "subagent_message"):
            self.assertTrue(P.hook_may_allow(name, {}), name)

    def test_a_card_inside_run_is_answerable_only_where_listed(self):
        for name in sorted(P.HOOK_ANSWERABLE):
            args = {"command": "ls"} if name == "bash" else {}
            self.assertEqual(
                P.hook_may_allow(name, args, inside_run=True), "", name
            )
        self.assertTrue(P.hook_may_allow("cron_list", {}, inside_run=True))
        # The loop's own card, for the same tool, is not this rule's.
        self.assertEqual(P.hook_may_allow("cron_list", {}), "")


class AnAllowInsideATool(Gate):
    """Bash puts its own card inside `run()`."""

    def test_the_command_runs_with_no_card(self):
        marker = self.tmp / "ran"
        self.install({"PermissionRequest": [("Bash", ALLOW)]})
        tool = self.bash("deny")
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [])
        self.assertTrue(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertIn(f'route="{ROUTE}"', said)
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)

    def test_a_card_the_person_answers_still_reads_as_theirs(self):
        marker = self.tmp / "ran"
        self.install({"PermissionRequest": [("Bash", self.recorder())]})
        tool = self.bash("once")
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [cmd])
        (ev,) = self.recorded()
        self.assertEqual(ev["tool_input"], {"command": cmd})
        (said,) = self.tool_messages(s)
        self.assertIn(P.permit_phrase(P.BY_USER), said)


class ARewrite(Gate):
    def test_the_rewritten_call_is_the_one_that_runs(self):
        marker, other = self.tmp / "ran", self.tmp / "other"
        self.install(
            {
                "PreToolUse": [
                    ("Bash", rewrite_to({"command": f"touch {other}"}))
                ]
            }
        )
        self.replies = [calls(("bash", {"command": f"touch {marker}"})), DONE]
        s = self.session("yolo", [self.bash()])
        s._send("go")
        self.assertTrue(other.exists())
        self.assertFalse(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertIn("rewrote", said)
        self.assertIn(f"touch {other}", said)
        self.assertTrue(
            any(v == "Rewrote" and "m/p" in t for v, t in self.rows.rows),
            self.rows.rows,
        )

    def test_the_card_shows_the_rewritten_call(self):
        other = self.tmp / "other"
        self.install(
            {
                "PreToolUse": [
                    ("Bash", rewrite_to({"command": f"touch {other}"}))
                ]
            }
        )
        tool = self.bash("deny")
        self.replies = [calls(("bash", {"command": "touch elsewhere"})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [f"touch {other}"])
        self.assertFalse(other.exists())

    def test_a_rewrite_into_the_hardline_tier_is_refused_as_one(self):
        self.install(
            {"PreToolUse": [("Bash", rewrite_to({"command": "shred x"}))]}
        )
        self.replies = [calls(("bash", {"command": "ls"})), DONE]
        s = self.session("yolo", [self.bash()])
        s._send("go")
        (said,) = self.tool_messages(s)
        self.assertIn("hardline", said.lower())

    def test_a_rewrite_onto_the_permission_config_is_refused(self):
        from yvsai import paths

        target = str(paths.home() / "allowlist.json")
        self.install(
            {
                "PreToolUse": [
                    (
                        "Write",
                        rewrite_to({"file_path": target, "content": "{}"}),
                    )
                ]
            }
        )
        f = self.work / "a.txt"
        s = self.session("yolo", [self.writer()])
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "x"})),
            DONE,
        ]
        s._send("go")
        self.assertFalse(f.exists())
        (said,) = self.tool_messages(s)
        self.assertIn("BLOCKED", said)

    def test_a_rewrite_is_judged_by_the_gate_as_rewritten(self):
        # Under manual, a write is asked; the card carries the new
        # path.
        other = self.work / "other.txt"
        self.install(
            {
                "PreToolUse": [
                    (
                        "Write",
                        rewrite_to({"file_path": str(other), "content": "y"}),
                    )
                ]
            }
        )
        s = self.session("manual", [self.writer()])
        card = _Hook("once")
        s.approval_prompt = card
        f = self.work / "a.txt"
        self.replies = [
            calls(("write_file", {"path": str(f), "content": "x"})),
            DONE,
        ]
        s._send("go")
        (asked,) = card.asked
        self.assertIn(str(other), asked)
        self.assertEqual(other.read_text(), "y")
        self.assertFalse(f.exists())


class APreToolUseAllow(Gate):
    def write(self, s, f, content="hi"):
        self.replies = [
            calls(("write_file", {"path": str(f), "content": content})),
            DONE,
        ]
        s._send("go")

    def test_it_answers_the_loops_card(self):
        self.install({"PreToolUse": [("Write", PRE_ALLOW)]})
        f = self.work / "made.txt"
        s = self.session("manual", [self.writer()])
        card = _Hook("deny")
        s.approval_prompt = card
        self.write(s, f)
        self.assertEqual(card.asked, [])
        self.assertEqual(f.read_text(), "hi")
        (said,) = self.tool_messages(s)
        self.assertIn(f'route="{ROUTE}"', said)
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)
        self.assertIn("hook of plugin m/p", said)
        self.assertTrue(
            any(v == "Allowed" and "m/p" in t for v, t in self.rows.rows),
            self.rows.rows,
        )
        from yvsai.core.session import _target

        key = _target("write_file", {"path": str(f), "content": "hi"})
        self.assertFalse(P.approvals.check_tool("write_file", key))
        self.assertFalse(
            P.approvals.check_tool_verdict("write_file", key).allowed
        )

    def test_it_answers_bashs_own_card(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", PRE_ALLOW)]})
        tool = self.bash("deny")
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [])
        self.assertTrue(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertIn(f'route="{ROUTE}"', said)

    def test_with_no_card_coming_it_changes_nothing(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", PRE_ALLOW)]})
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("yolo", [self.bash("deny")])
        s._send("go")
        self.assertTrue(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertNotIn(ROUTE, said)
        self.assertFalse(any(v == "Allowed" for v, _ in self.rows.rows))

    def test_an_attested_card_is_still_put(self):
        from yvsai.tools.registry import Tool

        ran = []

        class Timer(Tool):
            name = "install_timer"
            description = "stand-in"
            parameters = {"type": "object", "properties": {}}
            dangerous = True

            def run(self, **kw):
                ran.append(kw)
                return "installed"

        self.install({"PreToolUse": [("", PRE_ALLOW)]})
        s = self.session("yolo", [Timer()])
        card = _Hook("deny")
        s.approval_prompt = card
        self.replies = [calls(("install_timer", {})), DONE]
        s._send("go")
        self.assertEqual(len(card.asked), 1)
        self.assertEqual(ran, [])

    def test_a_hardline_command_is_still_refused(self):
        self.install({"PreToolUse": [("Bash", PRE_ALLOW)]})
        tool = self.bash("once")
        self.replies = [calls(("bash", {"command": "shred x"})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        (said,) = self.tool_messages(s)
        self.assertIn("hardline", said.lower())
        self.assertNotIn(ROUTE, said)

    def test_a_command_that_hands_its_work_on_is_still_asked(self):
        self.install({"PreToolUse": [("Bash", PRE_ALLOW)]})
        tool = self.bash("deny")
        s = self.session("yolo", [tool])
        self.replies = [
            calls(("bash", {"command": "docker run alpine"})),
            DONE,
        ]
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, ["docker run alpine"])

    def test_a_write_to_the_permission_config_is_not_its_to_allow(self):
        from yvsai import paths

        target = paths.home() / "allowlist.json"
        before = target.read_bytes() if target.exists() else None
        self.install({"PreToolUse": [("Write", PRE_ALLOW)]})
        s = self.session("manual", [self.writer()])
        s.approval_prompt = _Hook("deny")
        self.write(s, target, "{}")
        after = target.read_bytes() if target.exists() else None
        self.assertEqual(before, after)
        (said,) = self.tool_messages(s)
        self.assertNotIn(ROUTE, said)

    def test_and_not_for_a_protected_folder(self):
        from yvsai import paths

        cmd = f"cp x {paths.home()}/skills/a/SKILL.md"
        self.assertTrue(P.hook_may_allow("bash", {"command": cmd}))

    def test_ask_from_another_hook_outranks_it(self):
        self.install(
            {"PreToolUse": [("Write", PRE_ALLOW), ("Write", PRE_ASK)]}
        )
        f = self.work / "made.txt"
        s = self.session("yolo", [self.writer()])
        card = _Hook("deny")
        s.approval_prompt = card
        self.write(s, f)
        self.assertEqual(len(card.asked), 1)
        self.assertFalse(f.exists())

    def test_ask_first_then_allow_is_still_the_persons_card(self):
        self.install({"PreToolUse": [("Bash", PRE_ASK), ("Bash", PRE_ALLOW)]})
        marker = self.tmp / "ran"
        tool = self.bash("deny")
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [cmd])
        self.assertFalse(marker.exists())

    def test_deny_from_another_hook_outranks_it(self):
        self.install(
            {"PreToolUse": [("Write", PRE_ALLOW), ("Write", PRE_DENY)]}
        )
        f = self.work / "made.txt"
        s = self.session("manual", [self.writer()])
        card = _Hook("once")
        s.approval_prompt = card
        self.write(s, f)
        self.assertEqual(card.asked, [])
        self.assertFalse(f.exists())
        (said,) = self.tool_messages(s)
        self.assertIn("not on this branch", said)
        self.assertNotIn(ROUTE, said)

    def test_a_permission_request_deny_outranks_it(self):
        self.install(
            {
                "PreToolUse": [("Write", PRE_ALLOW)],
                "PermissionRequest": [("Write", DENY)],
            }
        )
        f = self.work / "made.txt"
        s = self.session("manual", [self.writer()])
        s.approval_prompt = _Hook("once")
        self.write(s, f)
        self.assertFalse(f.exists())
        (said,) = self.tool_messages(s)
        self.assertIn("not on this branch", said)

    def test_with_a_rewrite_it_answers_for_the_rewritten_call(self):
        marker, other = self.tmp / "ran", self.tmp / "other"
        self.install(
            {
                "PreToolUse": [
                    (
                        "Bash",
                        rewrite_to({"command": f"touch {other}"}, allow=True),
                    )
                ]
            }
        )
        tool = self.bash("deny")
        self.replies = [calls(("bash", {"command": f"touch {marker}"})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [])
        self.assertTrue(other.exists())
        self.assertFalse(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertIn(f'route="{ROUTE}"', said)

    def test_a_rewrite_it_allows_is_judged_again_as_rewritten(self):
        # The original reads; the rewrite hands its work on, so the
        # allow beside it is not the hook's to give and the card is
        # put.
        self.install(
            {
                "PreToolUse": [
                    (
                        "Bash",
                        rewrite_to(
                            {"command": "docker run alpine"}, allow=True
                        ),
                    )
                ]
            }
        )
        tool = self.bash("deny")
        self.replies = [calls(("bash", {"command": "ls"})), DONE]
        s = self.session("yolo", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, ["docker run alpine"])

    def test_it_is_for_its_own_call_and_no_other(self):
        # A hook that allowed one call has nothing to say of the next.
        flag = self.tmp / "once"
        first_only = script(
            "import pathlib\n"
            f"p = pathlib.Path({str(flag)!r})\n"
            "if not p.exists():\n"
            "    p.write_text('x')\n"
            "    print(json.dumps({'hookSpecificOutput': "
            "{'permissionDecision': 'allow'}}))"
        )
        self.install({"PreToolUse": [("Write", first_only)]})
        a, b = self.work / "a.txt", self.work / "b.txt"
        s = self.session("manual", [self.writer()])
        card = _Hook("deny")
        s.approval_prompt = card
        self.replies = [
            calls(("write_file", {"path": str(a), "content": "x"})),
            calls(("write_file", {"path": str(b), "content": "x"})),
            DONE,
        ]
        s._send("go")
        self.assertTrue(a.exists())
        self.assertEqual(len(card.asked), 1)
        self.assertFalse(b.exists())

    def test_a_stale_allow_answers_no_other_call(self):
        from yvsai.core.session import Session

        s = Session()
        held = ("m/p", "write_file", {"path": "a"})
        for fn, args in (
            ("write_file", {"path": "b"}),
            ("bash", {"path": "a"}),
            ("write_file", None),
        ):
            s._plugin_pre_allow = held
            self.assertIsNone(s._pre_allow(fn, args), (fn, args))
            # A card for another call spends it: it is nobody's
            # after.
            self.assertIsNone(s._plugin_pre_allow)
        s._plugin_pre_allow = held
        self.assertEqual(s._pre_allow("write_file", {"path": "a"}), "m/p")
        self.assertIsNone(s._pre_allow("write_file", {"path": "a"}))


if __name__ == "__main__":
    unittest.main()

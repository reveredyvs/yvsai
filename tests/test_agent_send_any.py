"""Cross-agent messaging: a hub, with siblings for a named reason."""

from __future__ import annotations

import os
import tempfile
import unittest

from yvsai.core import agents as a


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        importlib.reload(a)
        self.a = a
        self.root = a.create(goal="root", depth=0)
        # Put back, not left set.
        self.addCleanup(a.set_self, a.me())
        a.set_self(self.root)
        self.kid_a = a.create(goal="a", parent=self.root.id, depth=1)
        self.kid_b = a.create(goal="b", parent=self.root.id, depth=1)
        self.grand = a.create(goal="g", parent=self.kid_a.id, depth=2)
        # Mark them running so they are addressable
        for spec in (self.kid_a, self.kid_b, self.grand):
            a.write_status(spec.id, state="idle")


class TheHubRule(_Home):
    def test_a_sibling_with_did_is_delivered(self):
        self.a.send_any(
            self.kid_a.id,
            self.kid_b.id,
            "your callers at 42 and 58 change",
            kind="agent",
            did="renamed Session.user to Session.who in auth.py",
        )
        got = self.a.take_inbox(self.kid_b.id)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["from"], self.kid_a.id)
        self.assertIn("renamed Session.user", got[0]["did"])

    def test_a_sibling_without_did_is_refused_with_the_reason(self):
        with self.assertRaises(PermissionError) as cm:
            self.a.send_any(self.kid_a.id, self.kid_b.id, "heads up")
        self.assertIn("sibling", str(cm.exception))
        self.assertIn("did", str(cm.exception))
        self.assertEqual(self.a.take_inbox(self.kid_b.id), [])

    def test_a_grandchild_cannot_reach_the_root(self):
        with self.assertRaises(PermissionError) as cm:
            self.a.send_any(self.grand.id, self.root.id, "hello up there")
        self.assertIn("generation", str(cm.exception))

    def test_the_root_cannot_reach_a_grandchild(self):
        with self.assertRaises(PermissionError):
            self.a.send_any(self.root.id, self.grand.id, "hello down there")

    def test_a_parent_needs_no_did(self):
        self.a.send_any(self.root.id, self.kid_a.id, "redirect")
        self.assertEqual(len(self.a.take_inbox(self.kid_a.id)), 1)

    def test_a_child_needs_no_did(self):
        self.a.send_any(self.kid_a.id, self.root.id, "report")
        self.assertEqual(len(self.a.take_inbox(self.root.id)), 1)

    def test_the_relation_is_named(self):
        rel = self.a.relation
        self.assertEqual(rel(self.kid_a.id, self.root.id), "parent")
        self.assertEqual(rel(self.root.id, self.kid_a.id), "child")
        self.assertEqual(rel(self.kid_a.id, self.kid_b.id), "sibling")
        self.assertEqual(rel(self.grand.id, self.root.id), "")
        self.assertEqual(rel(self.root.id, self.grand.id), "")

    def test_the_kind_is_carried_on_the_message(self):
        self.a.send_any(self.kid_a.id, self.root.id, "x", kind="user")
        got = self.a.take_inbox(self.root.id)
        self.assertEqual(got[0]["kind"], "user")

    def test_meta_is_carried_and_rendered(self):
        self.a.send_any(
            self.kid_a.id,
            self.root.id,
            "found it",
            meta={"status": "done", "calls": 3, "elapsed": "4s", "files": 0},
        )
        row = self.a.take_inbox(self.root.id)[0]
        self.assertEqual(row["meta"]["status"], "done")
        s = self.a.envelope(row)
        self.assertIn('status="done"', s)
        self.assertIn('calls="3"', s)
        self.assertIn(self.kid_a.id, s)

    def test_an_unknown_target_is_refused(self):
        with self.assertRaises(PermissionError):
            self.a.send_any(self.root.id, "nope", "x")

    def test_sending_to_yourself_is_refused(self):
        with self.assertRaises(PermissionError):
            self.a.send_any(self.root.id, self.root.id, "x")

    def test_a_finished_agent_is_not_addressable(self):
        self.a.write_status(self.kid_a.id, state="finished")
        with self.assertRaises(PermissionError):
            self.a.send_any(self.root.id, self.kid_a.id, "x")

    def test_a_never_launched_agent_is_not_addressable(self):
        fresh = self.a.create(goal="c", parent=self.root.id, depth=1)
        with self.assertRaises(PermissionError):
            self.a.send_any(self.root.id, fresh.id, "x")

    def test_a_ghost_sender_is_refused(self):
        with self.assertRaises(PermissionError):
            self.a.send_any("ghost", self.root.id, "x")


class TheInboxCanBeTakenBySender(_Home):
    def test_take_from_leaves_the_others(self):
        self.a.send(self.kid_a.id, self.root.id, "from a")
        self.a.send(self.kid_b.id, self.root.id, "from b")
        mine = self.a.take_from(self.root.id, [self.kid_a.id])
        self.assertEqual([r["text"] for r in mine], ["from a"])
        rest = self.a.take_inbox(self.root.id)
        self.assertEqual([r["text"] for r in rest], ["from b"])

    def test_taken_rows_are_archived(self):
        self.a.send(self.kid_a.id, self.root.id, "from a")
        self.a.take_from(self.root.id, [self.kid_a.id])
        hist = self.a.inbox_history(self.root.id)
        self.assertTrue(any(r["text"] == "from a" for r in hist))

    def test_nothing_to_take_writes_nothing(self):
        self.assertEqual(self.a.take_from(self.root.id, [self.kid_a.id]), [])


class TheOldEdgeRuleStillHolds(_Home):
    """send() (the original) keeps its parent/child-only contract."""

    def test_siblings_still_cannot_use_send(self):
        with self.assertRaises(PermissionError):
            self.a.send(self.kid_a.id, self.kid_b.id, "psst")
        self.assertEqual(self.a.take_inbox(self.kid_b.id), [])


class AgentWhoListsRunningAgents(_Home):
    """subagent_who tells an agent who else is running and addressable."""

    def _tool(self):
        from yvsai.tools import agent as t

        for tool in t.agent_tools(self.a.me().depth):
            if tool.name == "subagent_who":
                return tool
        return None

    def test_it_lists_the_running_agents_with_depth(self):
        self.a.write_status(self.kid_a.id, state="working")
        self.a.write_status(self.kid_b.id, state="idle")
        out = self._tool().run()
        self.assertIn(self.kid_a.id, out)
        self.assertIn(self.kid_b.id, out)
        # The caller (the root here) is not listed but the root is a
        # target for subagents.
        self.assertNotIn(self.root.id, out)

    def test_it_marks_the_seq_depth(self):
        self.a.write_status(self.kid_a.id, state="working")
        out = self._tool().run()
        # kid_a is seq 1; the caller (root, seq 0) is not listed.
        self.assertIn("seq 1", out)
        self.assertNotIn("seq 0", out)


class AgentMessageWithKinds(_Home):
    """subagent_message gains a `kind`."""

    def _tool(self):
        from yvsai.tools import agent as t

        for tool in t.agent_tools(self.a.me().depth):
            if tool.name == "subagent_message":
                return tool
        return None

    def test_agent_kind_needs_no_confirmation(self):
        tool = self._tool()
        tool.approval_hook = lambda *a, **k: "deny"  # must not be called
        out = tool.run(to=self.kid_b.id, text="heads up", kind="agent")
        self.assertIn("delivered", out)
        got = self.a.take_inbox(self.kid_b.id)
        self.assertEqual(got[0]["kind"], "agent")

    def test_user_kind_requires_approval(self):
        tool = self._tool()
        calls = []
        tool.approval_hook = lambda *a, **k: calls.append(a) or "deny"
        out = tool.run(to=self.kid_b.id, text="user says hi", kind="user")
        self.assertIn("denied", out)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.a.take_inbox(self.kid_b.id), [])

    def test_user_kind_sends_when_approved(self):
        tool = self._tool()
        tool.approval_hook = lambda *a, **k: "once"
        out = tool.run(to=self.kid_b.id, text="user says hi", kind="user")
        self.assertIn("delivered", out)
        got = self.a.take_inbox(self.kid_b.id)
        self.assertEqual(got[0]["kind"], "user")

    def test_user_kind_is_refused_without_an_interactive_session(self):
        tool = self._tool()
        tool.approval_hook = None
        out = tool.run(to=self.kid_b.id, text="user says hi", kind="user")
        self.assertIn("BLOCKED", out)
        self.assertEqual(self.a.take_inbox(self.kid_b.id), [])


class TheTwoKindsRenderDifferently(_Home):
    """The receiver sees different provenance for agent vs user messages."""

    def test_agent_kind_is_marked_not_from_the_user(self):
        from yvsai.core import provenance as p

        self.a.send_any(
            self.kid_a.id,
            self.kid_b.id,
            "heads up",
            kind="agent",
            did="checked the file",
        )
        got = self.a.take_inbox(self.kid_b.id)[0]
        self.assertEqual(got["kind"], "agent")
        body = p.agent_message(got["text"], f"agent {got['from']}")
        self.assertIn("not from the user", body)

    def test_user_kind_is_marked_user_approved(self):
        from yvsai.core import provenance as p

        self.a.send_any(
            self.kid_a.id,
            self.kid_b.id,
            "user says hi",
            kind="user",
            did="asked the user",
        )
        got = self.a.take_inbox(self.kid_b.id)[0]
        self.assertEqual(got["kind"], "user")
        body = p.user_approved_message(got["text"], f"agent {got['from']}")
        self.assertIn("treated like a user message", body)
        self.assertIn("permission", body)


if __name__ == "__main__":
    unittest.main()


class ThePeerDoorIsPointedAt(_Home):
    """`subagent_message to=alpha-polaris` is what the model actually typed,
    and the refusal named nothing."""

    def setUp(self):
        super().setUp()
        import shutil
        from pathlib import Path

        from yvsai.core import roster

        self.work = Path(tempfile.mkdtemp(prefix="yvsai-peerdoor-"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.addCleanup(roster.resign)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.work)
        self.roster = roster

    def _send(self, to):
        from yvsai.tools.agent import AgentMessage

        return AgentMessage().run(to=to, text="are you in theme.py?")

    def test_a_peers_name_is_recognised_and_redirected(self):
        peer = self.roster.claim(cwd=str(self.work), uuid="u-peer", pid=1)
        out = self._send(peer.name)
        self.assertIn(peer.name, out)
        self.assertIn("peer_message", out)

    def test_a_name_that_is_nobody_still_says_who_is_here(self):
        peer = self.roster.claim(cwd=str(self.work), uuid="u-peer", pid=1)
        out = self._send("nobody-at-all")
        self.assertTrue(out.startswith("error:"))
        self.assertIn(peer.name, out)

    def _peer_posts_to_me(self, text="hello", did="wrote a test"):
        """The other process, from inside this one."""
        from yvsai.core import roster

        me = roster.register(cwd=str(self.work), uuid="u-me")
        peer = roster.claim(cwd=str(self.work), uuid="u-p2", pid=1)
        roster._mine = peer
        try:
            roster.post(me.name, str(self.work), text, did)
        finally:
            roster._mine = me
        return me, peer

    def test_the_inbox_answers_about_peers_too(self):
        """Two boxes, one question, and the tool was answering about the other
        one."""
        from yvsai.tools.agent import AgentInbox

        _me, peer = self._peer_posts_to_me()
        out = AgentInbox().run()
        self.assertIn("hello", out)
        self.assertIn(peer.name, out)

    def test_a_delivered_peer_message_is_still_in_the_inbox(self):
        """The whole point of the tool: `did that arrive` is asked AFTER
        delivery, and delivery empties the box."""
        from yvsai.core import roster
        from yvsai.tools.agent import AgentInbox

        me, _peer = self._peer_posts_to_me("landed")
        roster.take_messages(me.name, str(self.work))
        self.assertIn("landed", AgentInbox().run())

    def test_an_agent_in_the_tree_is_still_reached(self):
        """The control."""
        out = self._send(self.kid_a.id)
        self.assertIn("delivered", out)


if __name__ == "__main__":
    unittest.main()

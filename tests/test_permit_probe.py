from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import permissions as P  # noqa: E402
from yvsai.tools.builtin import Command  # noqa: E402


class _Probe(unittest.TestCase):
    def setUp(self):
        self.prev = (P.approvals.session_mode, P.approvals.session_yolo)
        self.addCleanup(setattr, P.approvals, "session_mode", self.prev[0])
        self.addCleanup(setattr, P.approvals, "session_yolo", self.prev[1])
        self.tool = Command()
        # Somebody to ask, as in a session with a screen. The probe
        # promises a prompt only where `run()` can put one, so with no
        # hook it promises none.
        self.tool.approval_hook = lambda *a, **k: "deny"

    def probe(self, command: str, yolo: bool):
        P.approvals.session_mode = "yolo" if yolo else "manual"
        P.approvals.session_yolo = yolo
        return self.tool.permit_probe({"command": command})


class TheProbeReportsTheRoute(_Probe):
    def test_yolo_runs_it_unreviewed(self):
        route, asked = self.probe("rm -rf build", yolo=True)
        self.assertEqual(route, P.BY_YOLO)
        self.assertFalse(asked)

    def test_manual_will_ask_about_a_dangerous_command(self):
        route, asked = self.probe("rm -rf build", yolo=False)
        self.assertTrue(asked, "a destructive command asked nobody")
        self.assertEqual(route, "")

    def test_a_harmless_command_in_manual_needs_no_prompt(self):
        # The safelist is opt-in, so an unrecognised command still asks
        route, asked = self.probe("echo hi", yolo=False)
        self.assertEqual(asked, P.approvals.check("echo hi").needs_prompt)

    def test_it_permits_nothing(self):
        # The control, and the reason a probe is allowed to exist
        # beside a gate at all. Asking it must not change what the gate
        # says.
        before = P.approvals.check("rm -rf build")
        self.probe("rm -rf build", yolo=False)
        after = P.approvals.check("rm -rf build")
        self.assertEqual(
            (before.allowed, before.needs_prompt),
            (after.allowed, after.needs_prompt),
        )

    def test_a_hardline_command_is_not_reported_as_permitted(self):
        # Refused outright, by no route at all.
        route, asked = self.probe("sudo rm -rf /", yolo=True)
        self.assertEqual(route, "")


class AGrantIsToldFromARule(_Probe):
    def setUp(self):
        super().setUp()
        a = P.approvals
        self.had = set(a.permanent), set(a._session)
        own, trust = list(a.literal_allow), a.trust_read_only

        def restore():
            a.permanent.clear()
            a.permanent.update(self.had[0])
            a._session.clear()
            a._session.update(self.had[1])
            a.literal_allow[:] = own
            a.trust_read_only = trust

        self.addCleanup(restore)
        # Nothing stored by another module answers for these.
        a.permanent.clear()
        a._session.clear()
        a.literal_allow[:] = []
        a.trust_read_only = False

    def manual(self):
        P.approvals.session_mode = "manual"
        P.approvals.session_yolo = False

    def test_a_saved_grant_says_it_was_saved(self):
        P.approvals.session_mode = "manual"
        P.approvals.session_yolo = False
        P.approvals.record("cmd:npm test", "always")
        route, asked = P.approvals.command_route("npm test")
        self.assertEqual(route, P.BY_ALWAYS)
        self.assertFalse(asked)

    def test_a_session_grant_says_it_dies_with_the_session(self):
        P.approvals.session_mode = "manual"
        P.approvals.session_yolo = False
        P.approvals.record("cmd:npm run lint", "session")
        route, _ = P.approvals.command_route("npm run lint")
        self.assertEqual(route, P.BY_SESSION)

    def test_yolo_outranks_a_stored_grant(self):
        P.approvals.record("cmd:npm test", "always")
        P.approvals.session_mode = "yolo"
        P.approvals.session_yolo = True
        route, _ = P.approvals.command_route("npm test")
        self.assertEqual(route, P.BY_YOLO)


class TheAllowlistIsNotTheSafelist(AGrantIsToldFromARule):
    """The same sentence, about the two branches the first fix missed."""

    def test_the_persons_own_allowlist_is_a_saved_decision(self):
        self.manual()
        P.approvals.literal_allow[:] = ["git status"]
        self.assertEqual(
            P.approvals.command_route("git status"), (P.BY_ALWAYS, False)
        )

    def test_and_so_is_a_pattern_on_it(self):
        self.manual()
        P.approvals.literal_allow[:] = ["npm run *"]
        self.assertEqual(
            P.approvals.command_route("npm run lint"), (P.BY_ALWAYS, False)
        )

    def test_a_saved_answer_about_a_dangerous_pattern_says_saved(self):
        self.manual()
        hit = P.check_dangerous("rm -rf build")
        self.assertTrue(hit)
        P.approvals.record(hit, "always")
        self.assertEqual(
            P.approvals.command_route("rm -rf build"), (P.BY_ALWAYS, False)
        )

    def test_and_one_for_the_session_says_the_session(self):
        self.manual()
        hit = P.check_dangerous("rm -rf build")
        P.approvals.record(hit, "session")
        self.assertEqual(
            P.approvals.command_route("rm -rf build"), (P.BY_SESSION, False)
        )

    def test_through_the_screens_door_too(self):
        self.manual()
        hit = P.check_dangerous("rm -rf build")
        P.approvals.record("private:" + hit, "session")
        self.assertEqual(
            P.approvals.command_route("rm -rf build", door="private"),
            (P.BY_SESSION, False),
        )
        # And is not an answer at the other.
        self.assertEqual(P.approvals.command_route("rm -rf build"), ("", True))
        P.approvals.literal_allow[:] = ["xeyes"]
        self.assertEqual(
            P.approvals.command_route("xeyes", door="private"),
            (P.BY_ALWAYS, False),
        )

    def test_the_control_a_proved_read_still_says_proved(self):
        self.manual()
        P.approvals.trust_read_only = True
        self.assertEqual(
            P.approvals.command_route("ls -la"), (P.BY_SAFELIST, False)
        )

    def test_the_control_plan_mode_still_says_plan(self):
        P.approvals.session_mode = "plan"
        P.approvals.session_yolo = False
        self.assertEqual(
            P.approvals.command_route("ls -la"), (P.BY_PLAN_READ, False)
        )

    def test_a_verdict_that_names_no_route_is_given_none(self):
        """Never the safelist's sentence by default: a positive claim about a
        command is made by the branch that can make it."""
        self.manual()
        with mock.patch.object(
            P.approvals,
            "check",
            lambda cmd, door="": P.Verdict(True, reason="something new"),
        ):
            self.assertEqual(P.approvals.command_route("x"), ("", False))


class ARefusalIsRecognisedExactly(unittest.TestCase):
    def test_a_denial_is_a_refusal(self):
        self.assertTrue(P.is_refusal(P.refusal_message("deny")))

    def test_an_unanswered_prompt_is_a_refusal(self):
        self.assertTrue(P.is_refusal(P.refusal_message(P.UNANSWERED)))

    def test_a_hook_denial_is_a_refusal(self):
        self.assertTrue(
            P.is_refusal(P.refusal_message(P.hook_denial("no thanks")))
        )

    def test_ordinary_output_is_not(self):
        self.assertFalse(P.is_refusal("exit 0\nhello"))
        self.assertFalse(P.is_refusal(""))

    def test_output_that_merely_quotes_a_refusal_is_not_one(self):
        self.assertFalse(
            P.is_refusal("here is the text: " + P.refusal_message("deny"))
        )


if __name__ == "__main__":
    unittest.main()

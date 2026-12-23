"""The runner's half of the workflows engine: a script sent down the pipe, the
clock and the dice refused, `workflow()` one level deep, the journal a resume
replays, and the token budget.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_workflow_run import NEEDS_NODE, Host


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def go(self, body, host=None, args=None, **kw):
        """Run `body` sent down the pipe: the path is a placeholder that is
        never opened."""
        from yvsai.core import workflow

        host = host or Host()
        src = "export const meta = {name: 'x', description: 'd'}\n" + body
        out = workflow.run_script(
            self.tmp / "never-there.js", args, host, source=src, **kw
        )
        return out, host


@NEEDS_NODE
class TheSourceRidesThePipe(Rig):
    def test_a_script_with_no_file_runs_from_its_text(self):
        out, host = self.go("return await agent('hi')")
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value, "HI")
        self.assertFalse((self.tmp / "never-there.js").exists())

    def test_its_name_is_the_one_in_a_stack(self):
        out, _ = self.go("throw new Error('boom')", name="my-flow")
        self.assertIn("my-flow", out.error)


@NEEDS_NODE
class TheClockAndTheDice(Rig):
    def test_each_throws_with_the_reason(self):
        for expr in ("Date.now()", "Math.random()", "new Date()", "Date()"):
            with self.subTest(expr=expr):
                out, _ = self.go(f"return {expr}")
                self.assertIsNotNone(out.error)
                self.assertIn("resumed", out.error)
                self.assertIn("args", out.error)

    def test_a_date_with_an_argument_still_works(self):
        out, _ = self.go(
            "return [new Date(0).toISOString(), Date.UTC(2020, 0, 1),"
            " Math.max(1, 2)]"
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(
            out.value, ["1970-01-01T00:00:00.000Z", 1577836800000, 2]
        )

    def test_a_caught_throw_is_the_scripts_business(self):
        out, _ = self.go(
            "try { Date.now() } catch (e) { return 'caught' }\nreturn 1"
        )
        self.assertEqual(out.value, "caught")


@NEEDS_NODE
class Nesting(Rig):
    CHILD = (
        "export const meta = {name: 'child'}\n"
        "phase('Inner')\n"
        "return (await agent('inner ' + args.n)) + '!'"
    )

    def resolver(self, seen):
        from yvsai.core.workflow import AgentRefused

        def resolve(name):
            seen.append(name)
            if name == "child":
                return "shipped:child", self.CHILD
            raise AgentRefused(f"there is no workflow {name!r} here")

        return resolve

    def test_a_workflow_runs_another_and_shares_its_counters(self):
        seen: list = []
        out, host = self.go(
            "const a = await agent('outer')\n"
            "const b = await workflow('child', {n: 2})\n"
            "return [a, b]",
            resolver=self.resolver(seen),
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value, ["OUTER", "INNER 2!"])
        self.assertEqual(seen, ["child"])
        # One run's count: the child's agent is this run's agent.
        self.assertEqual(out.agents, 2)
        self.assertIn(("phase", "Inner"), host.events)

    def test_an_unknown_name_rejects_with_the_resolvers_words(self):
        out, _ = self.go(
            "try { await workflow('nope') } catch (e) { return e.message }",
            resolver=self.resolver([]),
        )
        self.assertIn("no workflow 'nope'", out.value)

    def test_it_is_one_level_deep(self):
        from yvsai.core.workflow import AgentRefused

        def resolve(name):
            if name == "child":
                return "child", (
                    "try { await workflow('child') } catch (e) "
                    "{ return e.message }"
                )
            raise AgentRefused("no")

        out, _ = self.go("return await workflow('child')", resolver=resolve)
        self.assertIn("one level deep", out.value)

    def test_without_a_resolver_it_is_refused_in_words(self):
        out, _ = self.go(
            "try { await workflow('child') } catch (e) { return e.message }"
        )
        self.assertIn("not available here", out.value)


@NEEDS_NODE
class TheJournal(Rig):
    BODY = (
        "const xs = await parallel([1, 2, 3].map(n => () =>"
        " agent('item ' + n)))\n"
        "const last = await agent('sum ' + xs.join(','))\n"
        "return [xs, last]"
    )

    def first_run(self, body=None):
        from yvsai.core import workflow

        path = self.tmp / "journal.jsonl"
        j = workflow.Journal(path)
        out, host = self.go(body or self.BODY, journal=j)
        self.assertIsNone(out.error, out.error)
        return path, out, host

    def test_every_answer_is_appended_as_it_lands(self):
        path, _, _ = self.first_run()
        rows = workflow_rows(path)
        self.assertEqual(len(rows), 4)
        self.assertEqual(
            sorted(r["value"] for r in rows),
            ["ITEM 1", "ITEM 2", "ITEM 3", "SUM ITEM 1,ITEM 2,ITEM 3"],
        )
        self.assertTrue(all(len(r["key"]) == 64 for r in rows))

    def test_a_resume_replays_what_did_not_change(self):
        from yvsai.core import workflow

        path, first, _ = self.first_run()
        again = workflow.Journal(
            self.tmp / "j2.jsonl", workflow.Journal.read(path)
        )
        out, host = self.go(self.BODY, journal=again)
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value, first.value)
        self.assertEqual(out.replayed, 4)
        self.assertEqual(host.asked, [])
        # The resume's own journal carries the replayed answers
        # forward.
        self.assertEqual(len(workflow_rows(self.tmp / "j2.jsonl")), 4)

    def test_the_first_changed_call_and_everything_after_run_live(self):
        from yvsai.core import workflow

        path, _, _ = self.first_run()
        changed = self.BODY.replace("'item ' + n", "'thing ' + n")
        j = workflow.Journal(
            self.tmp / "j3.jsonl", workflow.Journal.read(path)
        )
        out, host = self.go(changed, journal=j)
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.replayed, 0)
        self.assertEqual(len(host.asked), 4)

    def test_an_unchanged_head_replays_and_a_new_tail_runs(self):
        from yvsai.core import workflow

        path, _, _ = self.first_run()
        longer = self.BODY.replace(
            "return [xs, last]",
            "const more = await agent('more')\nreturn [xs, last, more]",
        )
        j = workflow.Journal(
            self.tmp / "j4.jsonl", workflow.Journal.read(path)
        )
        out, host = self.go(longer, journal=j)
        self.assertEqual(out.replayed, 4)
        self.assertEqual([p for p, _ in host.asked], ["more"])

    def test_a_failed_agent_runs_again_and_its_siblings_replay(self):
        from yvsai.core import workflow

        def flaky(prompt, opts):
            if prompt == "item 2":
                raise RuntimeError("fell over")
            return prompt.upper()

        path = self.tmp / "journal.jsonl"
        out, _ = self.go(
            self.BODY, host=Host(flaky), journal=workflow.Journal(path)
        )
        self.assertEqual(out.value[0], ["ITEM 1", None, "ITEM 3"])
        j = workflow.Journal(
            self.tmp / "j5.jsonl", workflow.Journal.read(path)
        )
        out, host = self.go(self.BODY, journal=j)
        asked = [p for p, _ in host.asked]
        self.assertEqual(asked[0], "item 2")
        self.assertEqual(out.value[0], ["ITEM 1", "ITEM 2", "ITEM 3"])
        self.assertEqual(out.replayed, 2)

    def test_a_refusal_is_not_an_answer(self):
        from yvsai.core import workflow

        def refuse(prompt, opts):
            raise workflow.AgentRefused("BLOCKED: plan mode")

        path = self.tmp / "journal.jsonl"
        self.go(
            "try { await agent('a') } catch (e) {}\nreturn 1",
            host=Host(refuse),
            journal=workflow.Journal(path),
        )
        self.assertEqual(workflow_rows(path), [])

    def test_the_key_is_the_prompt_and_its_options(self):
        from yvsai.core.workflow import journal_key

        a = journal_key("p", {"label": "x", "schema": {"type": "object"}})
        b = journal_key("p", {"schema": {"type": "object"}, "label": "x"})
        self.assertEqual(a, b)
        self.assertNotEqual(a, journal_key("p", {"label": "y"}))
        self.assertNotEqual(a, journal_key("q", {"label": "x"}))


@NEEDS_NODE
class TheBudget(Rig):
    class Spender(Host):
        """Each agent spends 400 tokens."""

        def __init__(self):
            super().__init__()
            self.tokens = 0

        def agent(self, prompt, opts):
            got = super().agent(prompt, opts)
            with self.lock:
                self.tokens += 400
            return got

        def spent(self):
            return self.tokens

    def test_the_script_sees_it(self):
        out, _ = self.go(
            "const a = budget.total\nawait agent('x')\n"
            "return [a, budget.spent(), budget.remaining()]",
            host=self.Spender(),
            budget=1000,
        )
        self.assertEqual(out.value, [1000, 400, 600])

    def test_past_it_a_new_agent_throws(self):
        out, host = self.go(
            "const r = []\nfor (let i = 0; i < 5; i++) {\n"
            "  try { r.push(await agent('a' + i)) }"
            " catch (e) { r.push(e.message) }\n}\nreturn r",
            host=self.Spender(),
            budget=1000,
        )
        self.assertEqual(out.value[:3], ["A0", "A1", "A2"])
        self.assertIn("budget", out.value[3])
        self.assertEqual(len(host.asked), 3)
        self.assertEqual(out.tokens, 1200)

    def test_no_budget_is_null_and_infinite(self):
        out, _ = self.go(
            "return [budget.total, budget.remaining() === Infinity]"
        )
        self.assertEqual(out.value, [None, True])


def workflow_rows(path) -> list[dict]:
    try:
        text = Path(path).read_text()
    except OSError:
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


if __name__ == "__main__":
    unittest.main()

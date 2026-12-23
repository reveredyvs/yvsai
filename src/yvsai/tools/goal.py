"""The goal, as the model may touch it."""

from __future__ import annotations

import os

from yvsai.core import backend, goalcheck, provenance
from yvsai.store import checklist, goals
from yvsai.tools.registry import Tool

# Said on every result, not only in the description.
CANNOT_CLEAR = "Only the user removes a goal, with /goal clear."

ACCOUNT = ("asked", "did", "not_done")


_ACCOUNT_REFUSAL = (
    "error: not done — in a smart /loop a done needs your account for the "
    "checker, and this one is missing {missing}. `asked`: every request "
    "the user made in this conversation, in their terms — not the goal you "
    "wrote. `did`: what you did for each and where it is (files, commands, "
    "results). `not_done`: what you did not do, did partly or did "
    'differently, and why — or "nothing". The checker holds it against '
    "the user's own messages and the files. Nothing was checked or "
    "recorded; mark it done again with all three."
)


class GoalTool(Tool):
    display = "Goal"
    name = "goal"
    dangerous = False
    description = (
        "What this conversation is working towards. It follows the "
        "conversation: /new starts without one, and the next session is "
        "offered the last open goal rather than inheriting it. Call it with "
        "no arguments to read the current goal.\n"
        "Set one at the start of any task that changes something and takes "
        "three or more tool calls — after the reads that show what it is, "
        "before the first change — or once reading runs past eight calls, "
        "and set it again when the work turns out to be something else. "
        "Setting over an existing goal records what it replaced and the user "
        "can undo it, so this is safe.\n"
        "You may not clear a goal — there is no argument for it. If the user "
        "asks, tell them /goal clear.\n"
        "Mark it done only when it is actually done. `evidence` is required: "
        "the tests that passed, the output you checked, the user confirming. "
        "If you cannot name it, say what is left instead.\n"
        "Marking it done checks the goal's `checks` itself: it reads the "
        "files, fetches the pages and runs the commands (through the same "
        "approval and sandbox as yours) unless a run since the last change "
        "already proves them. All passing closes it as verified; a "
        "`review:` or `you:` line closes it as claimed, waiting on the "
        "user; anything failing sends it back with what was seen. Refused "
        "twice with nothing changed between, it goes to the user.\n"
        "In a smart /loop a checker then judges the work, before anything "
        "is recorded, so a done there also needs your account: `asked`, "
        "`did` and `not_done`. The checker reads every message the user "
        "sent and the files themselves, and holds your account against "
        "both: the done counts only if it agrees, and if it does not, its "
        "reason is the answer and the goal stays open. Something it finds "
        "missing that `not_done` left out counts against you. Mark it done "
        "when you believe it is — that is what calls the checker."
    )
    parameters = {
        "type": "object",
        "properties": {
            "goal": {
                "type": "string",
                "description": (
                    "The new goal, in a sentence. Setting one REQUIRES "
                    "route, proof and checks in the same call — a goal "
                    "with no test is one whose completion you decide "
                    "later. Omit to read the current one without changing "
                    "it."
                ),
            },
            "done": {
                "type": "boolean",
                "description": (
                    "True to record the goal as finished. Requires "
                    "evidence, and is not a way to remove one."
                ),
            },
            "evidence": {
                "type": "string",
                "description": (
                    "What shows the work is finished — tests that ran, "
                    "output you checked, or the user saying so."
                ),
            },
            "route": {
                "type": "string",
                "description": (
                    "What you will do, in order. Called `route` and not "
                    "`plan` because the todo list is also a plan, and one "
                    "word for two things is how a model updates the wrong "
                    "one."
                ),
            },
            "rules": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Bounds that hold for the whole task. Yours are kept "
                    "beside the user's and marked as yours; theirs are "
                    "never overwritten."
                ),
            },
            "proof": {
                "type": "string",
                "description": (
                    "What would show this is finished, written NOW. It is "
                    "quoted back when you claim to be done, so a standard "
                    "settled in advance is the one you are held to."
                ),
            },
            "risks": {
                "type": "string",
                "description": "What would make this go wrong.",
            },
            "asked": {
                "type": "string",
                "description": (
                    "With done, in a smart /loop: every request the user "
                    "made in this conversation, in their terms — each "
                    "requirement, constraint and correction, not the goal "
                    "you wrote."
                ),
            },
            "did": {
                "type": "string",
                "description": (
                    "With done, in a smart /loop: what you did for each "
                    "request and where it is — files, commands, results."
                ),
            },
            "not_done": {
                "type": "string",
                "description": (
                    "With done, in a smart /loop: what you did not do, did "
                    "partly, or did differently from what was asked, and "
                    'why — or "nothing".'
                ),
            },
            "checks": {
                "type": "string",
                "description": (
                    "What establishes `proof`, one per line, each starting "
                    "with who can settle it. The harness settles these "
                    "itself when you mark it done: `run: <command>` (judged "
                    "by its own exit code — no `| tail`), `file: <path>` or "
                    "`file: <path> contains <text>`, `absent: <path>` (or "
                    "`... contains <text>`), `lines: <path> >= <n>`, "
                    "`url: <address>` (or `... contains <text>`). The user "
                    "settles `review: <a judgement>` and `you: <a step only "
                    "they can do>`. A goal whose proof is a judgement says "
                    "so; it does not need a command."
                ),
            },
        },
        "required": [],
    }

    # Set by the REPL, so the store does not have to guess which project
    # this conversation is about.
    scope_hook = None
    # Set beside it: the session the goal is checked for, whose plugin
    # hooks the checklist's commands and fetches meet (`goalcheck`).
    session_hook = None

    done_gate = None
    # Set beside `done_gate` (`loopdriver.install_gate`): True while a
    # checker will judge a done, which is when the done needs `ACCOUNT`.
    account_wanted = None

    def _scope(self) -> str:
        hook = type(self).__dict__.get("scope_hook") or self.scope_hook
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        return str(hook()) if hook else ""

    def _session(self):
        hook = type(self).__dict__.get("session_hook") or self.session_hook
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        try:
            return hook() if hook else None
        except Exception:  # noqa: BLE001
            return None

    def _account_missing(self, account: dict) -> list[str]:
        hook = type(self).__dict__.get("account_wanted") or self.account_wanted
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        if not (hook and hook()):
            return []
        return [k for k in ACCOUNT if not account.get(k)]

    def header(self, args: dict) -> str:
        if args.get("done"):
            return "done"
        return str(args.get("goal", ""))[:60]

    def row(self, args: dict) -> str | None:
        """The aim as a sentence, or what the call does to it."""
        from yvsai.ui import fog

        if args.get("done"):
            return "mark it done"
        aim = " ".join(str(args.get("goal") or "").split())
        if aim:
            return fog.Prose(aim)
        named = sorted(
            k
            for k in ("route", "proof", "risks", "checks", "rules")
            if args.get(k) and str(args.get(k)).strip()
        )
        if named:
            return "plan: " + ", ".join(named)
        return "the current goal"

    def run(self, goal: str = "", done: bool = False, **kw) -> str:
        out = self._run(goal, done, **kw)
        # The goals file could not be read and this call set it aside.
        # The store has no screen, and the model is the one here to say
        # so.
        if problem := goals.take_problem():
            out += "\n" + provenance.harness(f"{problem}. Tell the user.")
        return out

    def _run(self, goal: str = "", done: bool = False, **kw) -> str:
        scope = self._scope()
        self._summary = ""
        if done:
            return self._done(
                scope,
                str(kw.get("evidence", "") or "").strip(),
                {k: str(kw.get(k) or "").strip() for k in ACCOUNT},
            )

        # A plan field may be set without touching the aim.
        if isinstance(kw.get("checks"), (list, tuple)):
            kw["checks"] = "\n".join(str(c) for c in kw["checks"])
        fields = {
            k: kw.get(k)
            for k in ("route", "proof", "risks", "checks")
            if str(kw.get(k) or "").strip()
        }
        read_as, tidied = "", []
        if fields.get("checks"):
            raw = str(fields["checks"]).strip()
            fields["checks"], tidied = checklist.read(raw)
            if not checklist.has_kinds(raw):
                read_as = str(fields["checks"])
        if fields.get("checks") and (
            bad := checklist.problems(str(fields["checks"]))
        ):
            return (
                "error: the checks were not set — "
                + "; ".join(bad)
                + ". Each line starts with who can settle it: run:, file:, "
                "absent:, lines:, url: (the harness settles these) or "
                "review:, you: (the user does)."
            )
        changed_from = ""
        here = goals.current(scope)
        if (
            fields.get("checks")
            and here is not None
            and here.checks.strip()
            and here.checks.strip() != str(fields["checks"]).strip()
            and not str(goal or "").strip()
        ):
            changed_from = here.checks.strip()
        rules = [
            str(r).strip()
            for r in (kw.get("rules") or [])
            if str(r or "").strip()
        ]
        text = str(goal or "").strip()
        if why := goals.overlong(text=text, rules=rules, **fields):
            return f"error: {why}"
        if (fields or rules) and not text:
            here = goals.current(scope)
            if here is None:
                return provenance.harness(
                    "there is no goal to plan yet — set one first, in a "
                    "sentence, then fill the rest."
                )
            got = goals.set_plan(scope, rules=rules, by="model", **fields)
            named = ", ".join(sorted({*fields, *(["rules"] if rules else [])}))
            moved = (
                f" The checks changed after the work started; the user "
                f"sees what they were: {changed_from!r}."
                if changed_from
                else ""
            )
            if changed_from:
                was = " · ".join(changed_from.splitlines())
                self._summary = f"checks changed · were {was[:50]}"
            return provenance.harness(
                f"plan updated ({named}) for {got.text!r}.{moved}"
                f"{_read_note(read_as, tidied)} The user "
                f"can see it with /goal and change any of it."
            )
        if not text:
            # Reading, or trying to clear by writing nothing. Both
            # answered the same way, because the second is the one
            # worth naming.
            here = goals.current(scope)
            if here is None:
                return provenance.harness(f"no goal is set. {CANNOT_CLEAR}")
            age = goals.age_label(here)
            when = f", set {age} ago" if age else ""
            return provenance.harness(
                f"the goal is {here.text!r}{when}, set by {here.by}. "
                f"It is not finished. {CANNOT_CLEAR}"
            )

        # The frame is not optional.
        need = [
            (name, val)
            for name, val in (
                ("route (what you will do, in order)", fields.get("route")),
                ("proof (what would show this finished)", fields.get("proof")),
                (
                    "checks (what settles it, one per line: run:, file:, "
                    "absent:, lines:, url:, review: or you:)",
                    fields.get("checks"),
                ),
            )
            if not str(val or "").strip()
        ]
        if need:
            return (
                f"error: a goal needs its frame. Missing: "
                f"{'; '.join(n for n, _ in need)}. Set them in this same "
                f"call. If you cannot say what would show this finished, "
                f"you do not yet know what is being asked — work that out "
                f"first. `risks` and `rules` stay optional: a field with "
                f"nothing real to put in it gets filler, and a plan "
                f"written to look busy is worse than none."
            )
        was = goals.current(scope)
        goals.set_goal(scope, text, by="model")
        if fields or rules:
            goals.set_plan(scope, rules=rules, by="model", **fields)
        replaced = f" It replaces {was.text!r}." if was else ""
        gone = [
            "your rules" if n == "the model's rules" else n
            for n in goals.dropped(was)
            if n not in ("route", "proof", "checks")
        ]
        if gone:
            replaced += f" Its {goals.said_as_list(gone)} were for it and went with it."
        # What is still missing, named.
        here = goals.current(scope)
        # route, proof and checks are guaranteed by the refusal above.
        gaps = [
            name
            for name, val in (
                ("risks (what would make this go wrong)", here.risks),
                ("rules (bounds that hold throughout)", here.rules),
            )
            if not val
        ]
        ask = (
            f" Not set, and worth a thought: {'; '.join(gaps)}."
            if gaps
            else ""
        )
        return provenance.harness(
            f"the goal is now {text!r}.{replaced}{ask}{_read_note(read_as, tidied)} "
            f"The user can undo "
            f"this with /goal undo. {CANNOT_CLEAR}"
        )

    def _done(
        self, scope: str, evidence: str, account: dict | None = None
    ) -> str:
        """Ask the work whether the goal is finished, and record the answer."""
        if why := goals.overlong(evidence=evidence):
            return f"error: {why}"
        if not evidence:
            return (
                "error: done needs evidence — what shows the work is "
                "finished? Tests that ran, output you checked, or the user "
                "saying so. If you cannot name it, it is not done."
            )
        goal = goals.current(scope)
        if goal is None:
            return "error: no goal is set, so there is nothing to finish"
        account = dict(account or {})
        if missing := self._account_missing(account):
            # Before any check runs and before anything is counted
            self._summary = "needs your account"
            return _ACCOUNT_REFUSAL.format(
                missing=", ".join(f"`{k}`" for k in missing)
            )
        rv = goals.review(scope)
        if rv is not None and rv["state"] == "stuck":
            self._summary = "with the user"
            return (
                "error: this goal is with the user — done was refused twice "
                "with nothing changed between, and calling it again changes "
                "nothing. Tell them what is failing; they can /goal accept "
                "it as it is, /goal reopen it, or /goal clear it."
            )
        root = backend.cwd() or os.getcwd()
        n, last_at = goals.refusals(scope)
        latest = goalcheck.last_change(root)
        changed = n == 0 or latest is None or latest > last_at
        out = goalcheck.evaluate(
            goal, evidence, cwd=root, sess=self._session()
        )
        lines = out.lines()
        hooks = out.after()
        if was := goals.checks_changed(scope):
            lines.append(
                f"⚠ the checks were changed after the work started; they "
                f"were: {was['checks']!r}"
            )
        shown = "\n".join(f"  {ln}" for ln in lines)
        flags = (
            "\nNot borne out by what happened (flagged, not refused):\n"
            + "\n".join(f"  - {f}" for f in out.flags)
            if out.flags
            else ""
        )
        self._summary = out.summary()
        state = out.state
        agreed = ""
        if state in ("verified", "claimed") and (gate := self.done_gate):
            # A running smart loop's checker reads the work first.
            answer = gate(
                goal=goal, evidence=evidence, checks=lines, account=account
            )
            if answer is not None:
                ok, said = answer
                if not ok:
                    self._summary = "not recorded · the loop's checker"
                    return said + hooks
                agreed = f"\n{said}"
        if state == "verified":
            goals.verified(scope, evidence)
            return (
                provenance.harness(
                    f"goal verified and closed: {goal.text!r}.\n{shown}"
                    f"{flags}\nNothing is set now."
                )
                + agreed
                + hooks
            )
        if state == "claimed":
            goals.claim(scope, evidence, lines, out.flags)
            owed = out.pending()
            what = (
                "the rest is the user's to settle"
                if owed
                else "no check was named, so nothing here could settle it"
            )
            return (
                provenance.harness(
                    f"goal claimed: {goal.text!r} — the harness checked what "
                    f"it could and {what}:\n{shown}{flags}\nIt is closed for "
                    f"you now and waits on the user: tell them what to check. "
                    f"They accept it with /goal accept or send it back with "
                    f"/goal reopen."
                )
                + agreed
                + hooks
            )
        if state == "verifying":
            goals.note_verifying(scope, lines)
            return (
                provenance.harness(
                    f"not closed yet: a check is still running.\n{shown}\nWhen "
                    f"the job's notice arrives, mark it done again — the result "
                    f"is read off the record, not run twice."
                )
                + hooks
            )
        tails = "".join(
            f"\nThe last of `{r.item.text}`'s output:\n{r.tail.rstrip()}"
            for r in out.results
            if r.tail.strip()
        )
        # Counted only when the model's work is what failed.
        if not any(
            r.counts for r in out.results if r.status in ("fail", "unrun")
        ):
            return (
                f"error: not done — a check could not be run, by the "
                f"user's choice:\n{shown}{flags}\nAsk them how they want "
                f"it checked; this refusal does not count toward handing "
                f"the goal to them."
            ) + hooks
        count = goals.note_refusal(scope, changed, lines)
        if count >= goals.STUCK_AFTER:
            self._summary = "refused twice · with the user"
            return (
                f"error: not done, and refused twice with nothing changed "
                f"between — this goal is with the user now.\n{shown}"
                f"{tails}{flags}\nTell them what is failing. They can /goal "
                f"accept it as it is, /goal reopen it, or /goal clear it."
            ) + hooks
        if any(r.hooked for r in out.results):
            return (
                f"error: not done — a plugin's hook refused a check, so it "
                f"did not run.\n{shown}{tails}{flags}\nThe user was not "
                f"asked. Do not reword the check or reach the same outcome "
                f"another way: tell them which check a plugin's hook refused "
                f"and what it said. They can turn that plugin off with "
                f"/plugin off and its name, settle the check themselves and "
                f"/goal accept it, or /goal clear it."
            ) + hooks
        return (
            f"error: not done — the checks say otherwise.\n{shown}{tails}"
            f"{flags}\nFix it and mark it done again; the harness re-runs "
            f"what the record cannot vouch for. If a check is wrong, change "
            f"it with `checks` — the user sees that it changed."
        ) + hooks

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        scope = self._scope()
        if args.get("done"):
            summary = getattr(self, "_summary", "") or ""
            if not summary:
                return None
            rv = goals.review(scope) or {}
            return {
                "kind": "text",
                "summary": summary,
                "short": summary.split(" · ")[0],
                "items": list(rv.get("lines") or []),
            }
        if text.startswith("error"):
            return None
        if summary := getattr(self, "_summary", ""):
            was = ""
            if summary.startswith("checks changed · were "):
                was = summary[len("checks changed · were ") :]
                summary = "checks changed"
            return {
                "kind": "text",
                "summary": summary,
                "short": "checks changed" if was else "plan",
                "items": [f"were: {was}"] if was else [],
            }
        here = goals.current(scope)
        if not str(args.get("goal", "")).strip():
            if text.startswith("plan updated"):
                return {
                    "kind": "text",
                    "summary": "plan updated",
                    "short": "plan updated",
                    "items": [],
                }
            # A read.
            if here is None:
                return {
                    "kind": "text",
                    "summary": "no goal set",
                    "short": "no goal",
                    "items": [],
                }
            from yvsai.core.roster import ago

            age = ago(getattr(here, "at", 0.0))
            return {
                "kind": "text",
                "summary": f"set {age} ago" if age else "set",
                "short": "set",
                "items": [here.text],
            }
        return {
            "kind": "text",
            "summary": "goal set",
            "short": "set",
            "items": (
                [f"was: {here.was}", "set by: model"]
                if here and here.was
                else ["set by: model"]
            ),
        }


def _read_note(read_as: str, tidied: list[str]) -> str:
    """How the checklist was read, said back so a wrong reading can be
    corrected while the model still knows what it meant."""
    out = ""
    if read_as:
        lines = "; ".join(read_as.splitlines())
        out += (
            f" The checks had no kinds and were read as: {lines}. If that "
            f"is wrong, set `checks` again with the kinds."
        )
    for note in tidied:
        out += f" {note}."
    return out


GOAL_TOOLS = [GoalTool()]

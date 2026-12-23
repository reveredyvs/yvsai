"""Every string this program says to the model, found rather than listed."""

from __future__ import annotations

import functools

import ast
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"

# Screen surfaces. Their brackets are rich markup, not messages.
SKIP_DIRS = {"ui", "commands", "mcp"}

LIMIT = 300

# The one opener, as `test_harness_voice` states it.
PREFIX = "[System:"

ALLOWED_LONG: dict[str, str] = {
    "[System: after this edit the language server": (
        "A language server's findings, longer only when most are missing "
        "imports."
    ),
    "[System: ## The screen": (
        "The screen's rules, handed over once with the definition of a "
        "screen tool that tool_search loaded mid-conversation."
    ),
    "[System: a security review of this turn's changes": (
        "The security review's note, once per review that found something."
    ),
    "[EARLIER CONVERSATION — REFERENCE ONLY]": (
        "The compaction preamble, once per compaction, ahead of a long "
        "summary."
    ),
    "[System: plan mode is on. Nothing writes: reads, searches and fetches "
    "run,\nevery other tool is BLOCKED. Only the user leaves the mode": (
        "The plan-mode method brief, sent once per stretch of plan mode and"
        " replaced by an 81-token reminder on every turn after it."
    ),
    "[System: the conversation was just compacted:": (
        "Once per compaction: facts the model no longer holds."
    ),
    "[System: Summarise the conversation below into a compact handoff "
    "record.": (
        "Once per compaction: SUMMARY_PROMPT and the key to the containers."
    ),
    "[System: name this conversation in under eight words, as a title.": (
        "A side call: one line, and the key to the containers its rows ride"
        " in."
    ),
    "[System: Stop the work for a moment: this conversation is being "
    "compacted.": (
        "Once per compaction: what is happening, and SUMMARY_PROMPT's "
        "sections."
    ),
    "[System: This is a side consultation — your answer is shown to the "
    "agent as": (
        "Once per consult: the advisor's whole role, which is nowhere else."
    ),
    "[System: Merge the summaries below — consecutive parts of one "
    "conversation,": (
        "The fold, once per long compaction and only after N slices."
    ),
    "[System: the case for your ruling, in the containers below, in this "
    "order:": (
        "The loop judge's case, once per declared done and to a side call."
    ),
    "[System: another session is working in this same directory:": (
        "The collision offer, once per peer per session."
    ),
    "[System: the user approved the plan and left plan mode, and writing "
    "works\nagain. Set the work up before you touch anything.": (
        "The handover from planning to building, sent once and never again."
    ),
}


def _fold(node) -> str:
    """A `+` chain of string pieces, as one string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            p.value for p in node.values if isinstance(p, ast.Constant)
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _fold(node.left) + _fold(node.right)
    return ""


def _strings(path: Path):
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError):  # pragma: no cover
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):
            parts = [
                p.value for p in node.values if isinstance(p, ast.Constant)
            ]
            if parts:
                yield node.lineno, "".join(parts)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            # A note assembled with `+` is still a note.
            joined = _fold(node)
            if joined:
                yield node.lineno, joined


def _note_args(path: Path) -> tuple[set, set]:
    """Every string node handed to `system_note`/`harness`, and by what name."""
    out: set = set()
    names: set = set()
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError):  # pragma: no cover
        return out, names
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = getattr(fn, "attr", None) or getattr(fn, "id", None)
        if name not in ("system_note", "prefix_note", "harness"):
            continue
        for arg in list(node.args) + [k.value for k in node.keywords]:
            for inner in ast.walk(arg):
                if hasattr(inner, "lineno"):
                    out.add((inner.lineno, inner.col_offset))
                if isinstance(inner, ast.Name):
                    names.add(inner.id)
    return out, names


def _fragments(tree, names: set) -> set:
    """Where the fragments named by `_note_args` are written."""
    out: set = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(t, ast.Name) and t.id in names for t in node.targets
        ):
            continue
        for inner in ast.walk(node.value):
            if hasattr(inner, "lineno"):
                out.add((inner.lineno, inner.col_offset))
    return out


def unwrapped_notes() -> list[tuple[str, int, str]]:
    """Note-shaped literals that reach no `system_note()` call."""
    out = []
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC)
        if set(rel.parts[:-1]) & SKIP_DIRS:
            continue
        if f.name == "provenance.py":
            # The module that DEFINES the markers. Its `"[System:"`
            # are search needles and strip-prefixes, not notes.
            continue
        wrapped, named = _note_args(f)
        try:
            tree = ast.parse(f.read_text())
        except (OSError, SyntaxError):  # pragma: no cover
            continue
        wrapped |= _fragments(tree, named)
        # A JoinedStr's own pieces are Constants and would each be
        # reported again; the group is the note, not its fragments.
        inside = {
            (c.lineno, c.col_offset)
            for n in ast.walk(tree)
            if isinstance(n, ast.JoinedStr)
            for c in ast.walk(n)
            if c is not n and hasattr(c, "lineno")
        }
        for node in ast.walk(tree):
            if (
                (node.lineno, node.col_offset) in inside
                if hasattr(node, "lineno")
                else False
            ):
                continue
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            elif isinstance(node, ast.JoinedStr):
                parts = [
                    v.value for v in node.values if isinstance(v, ast.Constant)
                ]
                text = "".join(parts)
            else:
                continue
            if not text.lstrip("\n").startswith(PREFIX):
                continue
            if (node.lineno, node.col_offset) in wrapped:
                continue
            out.append((str(rel), node.lineno, text[:70]))
    return out


def _composed(path: Path) -> list[tuple[int, str]]:
    """Notes the door is handed as `A + B + C`, put back together."""
    out: list[tuple[int, str]] = []
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError):  # pragma: no cover
        return out
    lits: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(
            node.value, ast.Constant
        ):
            if isinstance(node.value.value, str):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        lits[t.id] = node.value.value

    def piece(n) -> str | None:
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        if isinstance(n, ast.Name):
            return lits.get(n.id)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr == "format":
                return piece(n.func.value)
            return None
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            a, b = piece(n.left), piece(n.right)
            return None if a is None or b is None else a + b
        return None

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = getattr(fn, "attr", None) or getattr(fn, "id", None)
        if name not in ("system_note", "prefix_note", "harness"):
            continue
        if not node.args or isinstance(node.args[0], ast.Constant):
            continue  # a plain literal: the filter below already has it
        text = piece(node.args[0])
        if text:
            out.append((node.lineno, text))
    return out


def _unrendered() -> list[str]:
    """Builders whose note the AST cannot put back together."""
    out: list[str] = []
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC)
        if set(rel.parts[:-1]) & SKIP_DIRS:
            continue
        try:
            tree = ast.parse(f.read_text())
        except (OSError, SyntaxError):  # pragma: no cover
            continue
        folded = {ln for ln, _t in _composed(f)}
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                name = getattr(node.func, "attr", None) or getattr(
                    node.func, "id", None
                )
                if name not in ("system_note", "prefix_note"):
                    continue
                head = node.args[0]
                if isinstance(head, (ast.Constant, ast.JoinedStr)):
                    continue
                if node.lineno in folded:
                    continue
                out.append(f"{rel}:{fn.name}")
    return sorted(set(out))


def _render_stale() -> str:
    from yvsai.core import harness

    return harness.stale_reads_note(["/w/x.py"], gone=["/w/y.py"])


def _the_note(text: str) -> str:
    """The note at the head of a message whose parts ride containers after it:
    the note alone is what the sweep measures."""
    import re

    pat = r"<system_note_\w+[^>]*>.*?</system_note_\w+>"
    return re.match(pat, text, re.S)[0]


def _advisor_turn(mode: str, focus: str = "", think: bool = False) -> str:
    from yvsai.core import advisor

    return advisor.advisor_turn(mode, focus, has_think=think)


def _summary_ask(instructions: str = "") -> str:
    from yvsai.core import compaction

    return compaction.summary_ask(instructions)


def _compaction():
    from yvsai.core import compaction

    return compaction


def _title_ask() -> str:
    from yvsai import app

    return app._title_ask()


def _render_row(stored: str) -> str:
    from yvsai.core import provenance

    return provenance.row("user", stored, at=None)


def _render_judge(goal_by: str) -> str:
    from yvsai.core import loop

    return loop.judge_prompt(
        ["make it fast", "and no classes"],
        want="a fast parser",
        goal="ship the parser",
        goal_by=goal_by,
        history="- (no earlier goals)",
        todo="- write the lexer",
        evidence="it parses",
        account={"asked": "a", "did": "b", "not_done": "-"},
        checks=["✓ file: parser.py — exists"],
        written=["/w/parser.py"],
        left_out=2,
        scratch="/w/scratch",
    )


def _render_reorient() -> str:
    from yvsai.core import harness

    return harness.reorient_note(
        folded=12,
        cwd="/w",
        branch="main",
        status=["M x.py"],
        dropped=["/w/x.py"],
        session_id=3,
        advisor=True,
    )


def _render_security() -> str:
    from yvsai.core.security import deliver
    from yvsai.core.security.findings import Finding

    return deliver.note(
        [
            Finding("S1", "high", "src/api.py", 42, "t", "w", "f", "review"),
            Finding("S2", "low", "src/api.py", 9, "t", "w", "f", "review"),
        ]
    )


def _render_edits() -> str:
    from yvsai.core import roster

    row = {
        "who": "bravo-vega",
        "owner": "bravo-vega",
        "path": "/w/x.py",
        "verb": "edited",
        "at": 0,
    }
    return roster.edits_note([row])


def _render_tree_edits() -> str:
    from yvsai.core import roster

    rows = [
        {"who": "scout", "path": p, "verb": "edited", "at": 0}
        for p in ("/w/x.py", "/w/AGENTS.md")
    ]
    return roster.tree_edits_note(rows)


@functools.cache
def _render_collision(repo: bool) -> str:
    """Rendered once per process and reused."""
    import tempfile

    from yvsai.core import roster

    d = Path(tempfile.mkdtemp())
    if repo:
        (d / ".git").mkdir()
        (d / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    peer = roster.Row("bravo-vega", pid=1, started=100.0, goal="fix x")
    mine = roster.Row("alpha-polaris", pid=2, started=200.0)
    return roster.collision_note(peer, mine, str(d))


def _render_sign_in(state: str) -> str:
    from types import SimpleNamespace as NS

    from yvsai.core.session import Session
    from yvsai.mcp import config as mcp_config
    from yvsai.mcp.manager import Server, manager

    saved, was = dict(manager.servers), manager.login_tool
    try:
        manager.servers.clear()
        manager.login_tool = True
        a = Server(mcp_config.ServerSpec(name="n", url="https://n.example/m"))
        a.auth_state, a.wanted_scope = state, "admin"
        manager.servers["n"] = a
        return Session._mcp_sign_in_note(NS(_signin_told=set()))
    finally:
        manager.servers.clear()
        manager.servers.update(saved)
        manager.login_tool = was


# The runtime-joined notes, rendered with the smallest payload that exercises
# every line so the measure is the prose plus one of each thing it names.
def _tool_rules() -> str:
    from yvsai.core import harness
    from yvsai.core.params import SCREEN_RULES

    return harness.tool_rules_note(SCREEN_RULES)


def _lsp_found(unresolved: bool) -> str:
    """An edit's findings from a language server: one error, or two imports it
    could not find (the sentence that names `lsp`'s root)."""
    import os
    from pathlib import Path

    from yvsai.core.lsp import servers

    conf = servers.Conf("p@m", "p", "fake", {})
    word = 'Import "x" could not be resolved' if unresolved else "bad"
    one = {
        "range": {"start": {"line": 0, "character": 0}},
        "severity": 1,
        "message": word,
    }
    found = [one, dict(one)] if unresolved else [one]
    root = Path(os.getcwd()) / "a"
    return servers._diagnosis(conf, str(root / "m.py"), found, root).note


RENDERED: dict[str, list] = {
    "core/harness.py:stale_reads_note": [_render_stale],
    "core/harness.py:reorient_note": [_render_reorient],
    "core/roster.py:edits_note": [_render_edits],
    "core/roster.py:tree_edits_note": [_render_tree_edits],
    "core/roster.py:collision_note": [
        lambda: _render_collision(repo=True),
        lambda: _render_collision(repo=False),
    ],
    # A note from before the containers, handed on to a side reader in one:
    # the text is the stored note's own.
    "core/provenance.py:_row": [
        lambda: _render_row("[System: background job 4 finished]"),
    ],
    "core/compaction.py:summary_ask": [
        lambda: _the_note(_summary_ask()),
        lambda: _the_note(_summary_ask("keep the auth work")),
    ],
    "core/compaction.py:fold_ask": [
        lambda: _the_note(_compaction().fold_ask()),
        lambda: _the_note(_compaction().fold_ask("keep the auth work")),
    ],
    "core/compaction.py:inplace_ask": [
        lambda: _the_note(_compaction().inplace_ask()),
        lambda: _the_note(
            _compaction().inplace_ask("keep the auth work", carried=True)
        ),
    ],
    "core/advisor.py:advisor_turn": [
        lambda: _the_note(_advisor_turn("critic")),
        lambda: _the_note(_advisor_turn("advise", "the retry", True)),
    ],
    "app.py:_title_ask": [lambda: _the_note(_title_ask())],
    # The rules of a tool a search loaded: the screen's, the one text there
    # is.
    "core/harness.py:tool_rules_note": [lambda: _the_note(_tool_rules())],
    # After an edit: the plain count, and with the sentence that says the
    # server may not see the project's packages.
    "core/lsp/servers.py:_diagnosis": [
        lambda: _the_note(_lsp_found(False)),
        lambda: _the_note(_lsp_found(True)),
    ],
    "core/security/deliver.py:note": [lambda: _the_note(_render_security())],
    "core/session.py:_mcp_sign_in_note": [
        lambda: _render_sign_in("sign_in"),
        lambda: _render_sign_in("scope"),
    ],
    "core/loop.py:judge_prompt": [
        lambda: _the_note(_render_judge(goal_by="model")),
        lambda: _the_note(_render_judge(goal_by="user")),
    ],
}


def rendered() -> list[tuple[str, int, str]]:
    """The runtime-joined notes as the sweep reads a literal: the authoring
    form, `[System: …]`, put back round the body the door wrapped."""
    from yvsai.core import provenance

    out = []
    for key, builders in RENDERED.items():
        for i, build in enumerate(builders):
            body = provenance.unharness(build())
            out.append((f"{key}[{i}]", 0, "[System: " + body + "]"))
    return out


def injections() -> list[tuple[str, int, str]]:
    """Every bracketed string that reaches the model, discovered."""
    out = []
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC)
        if set(rel.parts[:-1]) & SKIP_DIRS:
            continue
        for lineno, raw in [*_strings(f), *_composed(f)]:
            text = raw.lstrip("\n").lstrip()
            if not text.startswith("[") or "]" not in text:
                continue
            if len(text) <= 25:
                continue
            if "[/]" in text or "[{" in text:
                continue  # rich markup
            if any(x in text for x in ("[^", "(?:", "\\s", "\\x1b")):
                continue  # a regex, not a sentence
            if "[A-Za-z" in text or "]{" in text:
                continue  # a character class, same
            if re.match(r"^\[[A-Z][a-z]+\]\n", text):
                continue  # `[Unit]`, `[Install]`: a systemd file, not prose
            out.append((str(rel), lineno, text))
    out.extend(rendered())
    return out


class ThereAreFarMoreThanTheListKnew(unittest.TestCase):
    def test_the_sweep_finds_them(self):
        self.assertGreater(
            len(injections()),
            20,
            "the discovery filter has stopped finding anything — check it "
            "before assuming the injections went away",
        )

    def test_the_handwritten_list_is_a_subset(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_injection_style import injections as listed

        self.assertLess(len(listed()), len(injections()))


class EveryOneIsShortOrExcused(unittest.TestCase):
    def test_none_runs_long_without_a_reason(self):
        for rel, lineno, text in injections():
            if len(text) <= LIMIT:
                continue
            excuse = next(
                (v for k, v in ALLOWED_LONG.items() if text.startswith(k)),
                None,
            )
            with self.subTest(where=f"{rel}:{lineno}"):
                self.assertIsNotNone(
                    excuse,
                    f"{len(text)} chars and not in ALLOWED_LONG. Shorten it, "
                    f"or add it there with the reason it has to be long: "
                    f"{text[:80]!r}",
                )

    def test_the_exemptions_are_all_still_used(self):
        """An exemption for a string that no longer exists is a note about
        nothing, and the next reader will believe it."""
        live = [t for _r, _l, t in injections()]
        for key in ALLOWED_LONG:
            with self.subTest(key=key[:40]):
                self.assertTrue(
                    any(t.startswith(key) for t in live),
                    "exempted string is gone — drop the exemption",
                )

    def test_none_of_them_is_excused_for_nothing(self):
        live = [t for _r, _l, t in injections()]
        for key in ALLOWED_LONG:
            # The longest: a note joined at runtime is in the
            # corpus twice, as the AST's fold of its literal pieces
            # and as `RENDERED`'s real text
            match = max(
                (t for t in live if t.startswith(key)), key=len, default=None
            )
            if match is None:
                continue  # the test above owns that case
            with self.subTest(key=key[:40]):
                self.assertGreater(
                    len(match),
                    LIMIT,
                    f"{len(match)} chars now fits — drop the exemption",
                )


class NoneOfThemExplainsTheDesign(unittest.TestCase):
    """Rationale belongs in the comment above it, read once by a user."""

    TELLS = ("this program is", "which is why", "the reason this")

    def test_none_of_them(self):
        for rel, lineno, text in injections():
            low = text.lower()
            for tell in self.TELLS:
                with self.subTest(where=f"{rel}:{lineno}", tell=tell):
                    self.assertNotIn(tell, low)


class NoneOfThemIsAnEmptyPromise(unittest.TestCase):
    def test_none_names_a_slash_command_that_does_not_exist(self):
        """An injection telling the model to suggest `/foo` when there is no
        /foo is the harness naming a mechanism that does not exist."""
        import re

        # Every command module, discovered
        import importlib
        import pkgutil

        import yvsai.commands as cmds
        from yvsai.commands import all_commands

        for m in pkgutil.iter_modules(cmds.__path__):
            importlib.import_module(f"yvsai.commands.{m.name}")
        known = {c.name for c in all_commands()}
        if not known:  # pragma: no cover
            self.skipTest("command table unavailable")
        # A slash command STARTS its token.
        for rel, lineno, text in injections():
            for name in re.findall(r"(?<![\w/.-])/([a-z_]{2,})\b", text):
                with self.subTest(where=f"{rel}:{lineno}", cmd=name):
                    self.assertIn(name, known)


# Bracketed, model-facing, and NOT opened with `[System:`.
ALLOWED_BARE: dict[str, str] = {
    "[blocked — I need an answer from you to continue": (
        "A child's own voice, inside <agent_message_…> which already says "
        "who is speaking."
    ),
    "[not fully done — the goal was not met": (
        "The same, and the same reason."
    ),
    "[not fully done — I stopped at my limit of": ("The same again."),
    "[the setting  is a secret and is not shown here]": ("Not a note."),
    "[agent failed — ": (
        "A refused child's last report, inside the <agent_message_…> that "
        "names it."
    ),
    "[voice note, transcribed by speech recognition": (
        "The label in front of a phone voice note's words."
    ),
    "[no answer — the agent's turns produced no text": ("The same again."),
    "[EARLIER CONVERSATION — REFERENCE ONLY]": (
        "A structural marker: rewind.py and session.py both key on it."
    ),
    "[ more characters were produced and could not be written": (
        "A footnote on the output it truncates."
    ),
    "[cut here — showing": ("The same, one surface over."),
    "[ more matches, a few shown from each": "A footnote on grep's result.",
    "[ more files — pass a glob to narrow": "A footnote on glob's result.",
    "[ more dropped: the list holds": (
        "A footnote on the todo list it just rendered."
    ),
    "[timeout s was capped at s": ("A footnote on the bash call it modified."),
    "[Queued as #": "Sudo_request describing what it just did.",
    "[ older lines dropped to fit]": (
        "A carried summary section's own footnote."
    ),
    "[the summary was cut at its length limit": (
        "The end of a summary that came back cut twice, inside the summary "
        "block."
    ),
    "[the person's message this work answers, word for word:]": (
        "The caption on a request quoted into a mid-turn summary, directly "
        "above the quote it describes, inside the summary block."
    ),
    "[Drafted  at ": "Skill_draft describing what it just wrote.",
    "[Drafted agent type  at ": "Agent_type_draft describing what it just wrote.",
    "[ is offered by ": (
        "The agent tool naming the ambiguity in the arguments it was handed."
    ),
    "[sent a , which could not be downloaded]": (
        "Stands in for a file the phone daemon could not fetch, inside the "
        "phone line that carried it."
    ),
}


class OneOpenerOrAStatedReason(unittest.TestCase):
    """`test_harness_voice` says there is one opener."""

    def test_every_injection_opens_with_it_or_is_excused(self):
        for rel, lineno, text in injections():
            if text.startswith(PREFIX):
                continue
            excuse = next(
                (v for k, v in ALLOWED_BARE.items() if text.startswith(k)),
                None,
            )
            with self.subTest(where=f"{rel}:{lineno}"):
                self.assertIsNotNone(
                    excuse,
                    f"not `{PREFIX} …` and not in ALLOWED_BARE. Give it the "
                    f"opener, or add it there with the reason it is a "
                    f"footnote on its own output: {text[:80]!r}",
                )

    def test_no_exemption_outlives_the_string_it_excused(self):
        """The same rule ALLOWED_LONG follows: a reason left behind about a
        string that is gone is a note the next reader will believe."""
        live = [t for _r, _l, t in injections()]
        for key in ALLOWED_BARE:
            with self.subTest(key=key[:40]):
                self.assertTrue(
                    any(t.startswith(key) for t in live),
                    "exempted string is gone — drop the exemption",
                )

    def test_and_none_of_them_quietly_grew_the_opener(self):
        """An exemption on a string that now opens with `[System:` says "this
        one is different" about one that is not."""
        live = [t for _r, _l, t in injections()]
        for key in ALLOWED_BARE:
            match = next((t for t in live if t.startswith(key)), None)
            if match is None:
                continue
            with self.subTest(key=key[:40]):
                self.assertFalse(match.startswith(PREFIX))


class NoneOfThemAddressesTheModelAsASuspect(unittest.TestCase):
    """The register rule, over every note rather than over a chosen few."""

    ACCUSES = re.compile(
        r"\byou(?:'ve| have| were| are|'re)?\s+(?:not\s+|never\s+)?"
        r"(?:did\s*n[o']t|didn'?t|failed|edited|searched|said|ran|"
        r"reasoned|signed|declared|sent|wrote|called|skipped|forgot|"
        r"claimed)\b|\bnothing you\b",
        re.I,
    )

    # : And the openers: a note that starts on the model's failure, or on a
    # : prohibition, has set the register before its first comma.
    OPENS_AS_A_CHARGE = re.compile(r"^(you\b|you'|don'?t\b|do not\b)", re.I)

    ALLOWED: dict[str, str] = {}

    def notes(self):
        return [
            (r, ln, t) for r, ln, t in injections() if t.startswith(PREFIX)
        ]

    def test_none_of_them_accuses(self):
        for rel, lineno, text in self.notes():
            if any(text.startswith(k) for k in self.ALLOWED):
                continue
            hit = self.ACCUSES.search(text)
            with self.subTest(where=f"{rel}:{lineno}"):
                self.assertIsNone(
                    hit,
                    f"{hit.group(0) if hit else ''!r} — say what this "
                    f"program observed instead, or add it to ALLOWED with "
                    f"the reason the second person is right here: "
                    f"{text[:90]!r}",
                )

    def test_none_of_them_opens_as_a_charge(self):
        for rel, lineno, text in self.notes():
            if any(text.startswith(k) for k in self.ALLOWED):
                continue
            opener = text[len(PREFIX) :].lstrip()
            with self.subTest(where=f"{rel}:{lineno}"):
                self.assertIsNone(
                    self.OPENS_AS_A_CHARGE.match(opener),
                    f"opens on the model's failure or on a prohibition: "
                    f"{opener[:80]!r}",
                )

    def test_no_exemption_outlives_its_string(self):
        live = [t for _r, _l, t in self.notes()]
        for key in self.ALLOWED:
            with self.subTest(key=key[:40]):
                self.assertTrue(
                    any(t.startswith(key) for t in live),
                    "exempted note is gone — drop the exemption",
                )

    def test_and_none_is_excused_for_nothing(self):
        """An exemption on a note that no longer accuses says "this one has to"
        about one that does not."""
        live = [t for _r, _l, t in self.notes()]
        for key in self.ALLOWED:
            match = next((t for t in live if t.startswith(key)), None)
            if match is None:
                continue
            opener = match[len(PREFIX) :].lstrip()
            with self.subTest(key=key[:40]):
                self.assertTrue(
                    self.ACCUSES.search(match)
                    or self.OPENS_AS_A_CHARGE.match(opener),
                    "reads clean now — drop the exemption",
                )


class NotesBuiltAtRuntimeAreMeasuredToo(unittest.TestCase):
    """A note joined from a list at runtime has no length in the source."""

    def test_every_unrendered_builder_is_rendered(self):
        missing = [k for k in _unrendered() if k not in RENDERED]
        self.assertEqual(
            missing,
            [],
            "note builders the sweep cannot read — add each to RENDERED "
            "with the smallest payload that exercises every line",
        )

    def test_and_every_entry_names_a_live_builder(self):
        live = set(_unrendered())
        stale = [k for k in RENDERED if k not in live]
        self.assertEqual(stale, [], "RENDERED entry with no builder")

    def test_they_are_in_the_corpus_as_notes(self):
        texts = {t for _r, _l, t in rendered()}
        self.assertGreaterEqual(len(texts), len(RENDERED))
        for t in texts:
            self.assertTrue(t.startswith(PREFIX))
        swept = {t for _r, _l, t in injections()}
        self.assertTrue(texts <= swept)


class EveryNoteGoesThroughTheOneDoor(unittest.TestCase):
    def test_not_one_of_them_bypasses_it(self):
        missed = unwrapped_notes()
        self.assertEqual(
            [f"{r}:{ln} {t}" for r, ln, t in missed],
            [],
            "note-shaped literals that reach no system_note()/prefix_note() "
            "call — they would go out as a bracket and collect no trailer",
        )

    def test_and_the_sweep_still_sees_the_corpus(self):
        """The control."""
        notes = [t for _r, _l, t in injections() if t.startswith(PREFIX)]
        self.assertGreater(len(notes), 40)


if __name__ == "__main__":
    unittest.main()

"""`/security`, the user's door to the review, and `security_dismiss`, the
model's.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests import SLACK
from tests import sandbox_home
from tests.test_dialog import _Dialog, press
from yvsai import commands
from yvsai.core.security import findings as F
from yvsai.ui import render, theme

commands.load()

SCOPE = "sec-cmd"

# An AWS-shaped access key: a shape the shared redaction knows.
KEY = "AKIA" + "IOSFODNN7EXAMPLE"


def finding(**kw) -> F.Finding:
    base = dict(
        id="",
        severity="high",
        file="src/api.py",
        line=42,
        title="SQL built from the request's id",
        why="the id is formatted into the query",
        fix="pass it as a parameter",
        source="review",
    )
    base.update(kw)
    return F.Finding(**base)


class _Home(unittest.TestCase):
    """A throwaway home and scope, the store in it, and the user's lines
    collected off `render` rather than drawn."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-seccmd-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        env = mock.patch.dict(os.environ, {"YVSAI_SCOPE": SCOPE})
        env.start()
        self.addCleanup(env.stop)
        self.store = F.Store(SCOPE)
        self.lines: list[str] = []
        for kind in ("info", "error", "warn", "ok"):
            real = getattr(render, kind)
            setattr(
                render,
                kind,
                lambda text, _t=None, _k=kind: self.lines.append(
                    f"{_k}: {text}"
                ),
            )
            self.addCleanup(setattr, render, kind, real)
        real_row = render.result_row

        def row(verb, text, _t=None, *, tail="", mark="", lines=(), **_k):
            kind = "error" if mark == "✗" else "row"
            self.lines.append(f"{kind}: {text} {tail} {' '.join(lines)}")

        render.result_row = row
        self.addCleanup(setattr, render, "result_row", real_row)
        self.saved: list[dict] = []
        patcher = mock.patch(
            "yvsai.store.settings.save_settings",
            lambda s: self.saved.append(dict(s)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)

    def chdir_repo(self) -> Path:
        repo = self.home / "repo"
        repo.mkdir()
        subprocess.run(
            ["git", "init", "-q", str(repo)], check=True, capture_output=True
        )
        os.chdir(repo)
        return repo

    def chdir_plain(self) -> Path:
        plain = self.home / "plain"
        plain.mkdir()
        os.chdir(plain)
        return plain

    def seed(self) -> dict[str, F.Finding]:
        made = self.store.add(
            [
                finding(title="old open", line=3, found_at=100.0),
                finding(title="was dismissed", line=5, found_at=200.0),
                finding(
                    title="new open",
                    severity="medium",
                    file="web/app.js",
                    line=88,
                    found_at=300.0,
                ),
                finding(title="was fixed", line=7, found_at=400.0),
            ]
        )
        by = {f.title: f for f in made}
        self.store.dismiss(by["was dismissed"].id, "test fixture", "model")
        self.store.settle_review({by["was fixed"].id})
        return by


class _Panel:
    """A screen that draws panels and has no dialog."""

    def __init__(self):
        self.panels: list[dict] = []
        self.opened: list[str] = []
        self.asked: list = []
        self.answer = ""
        self.busy = False

    def show_aside(self, title, text, rows=None, wrap=True, pick=None, **kw):
        self.panels.append(
            {"title": title, "rows": text.split("\n"), "pick": pick}
        )
        return {}

    def ask_question(self, q, timeout=600.0):
        self.asked.append(q)
        return [([], self.answer)]

    def invalidate(self):
        pass


def app(screen=None, **settings):
    st = {"security_review": False, "security_model": ""}
    st.update(settings)
    return NS(settings=st, t=None, screen=screen, remote=None)


def run(a, arg=""):
    return commands.get("security").handler(a, arg)


class TheCommandIsDeclared(unittest.TestCase):
    def test_the_verbs_are_the_tables(self):
        cmd = commands.get("security")
        self.assertIsNotNone(cmd)
        self.assertEqual(
            set(cmd.verbs),
            {"review", "on", "off", "model", "dismiss", "reopen"},
        )
        self.assertTrue(cmd.view)
        self.assertTrue(cmd.dialog)

    def test_the_switches_run_mid_turn_and_a_review_waits(self):
        """A switch, a dismissal and the bare dialog are safe beside a running
        turn; a review is a model call and waits for it."""
        for line in (
            "/security",
            "/security on",
            "/security off",
            "/security model default",
            "/security dismiss S1 not reachable",
            "/security reopen S1",
        ):
            with self.subTest(line=line):
                self.assertTrue(commands.runs_live(line))
        for line in ("/security review", "/security review src/"):
            with self.subTest(line=line):
                self.assertFalse(commands.runs_live(line))

    def test_a_whole_live_command_is_still_live(self):
        self.assertTrue(commands.runs_live("/yolo off"))
        self.assertTrue(commands.runs_live("/help"))
        self.assertFalse(commands.runs_live("/new"))

    def test_the_terminal_reads_it_the_same_way(self):
        import time

        from tests.test_live_commands import _Stub
        from yvsai import app as A
        from yvsai.ui.screen import Transcript

        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(Transcript())
        stub = _Stub(busy=True)
        A.Repl._submit(stub, "/security review")
        A.Repl._submit(stub, "/security off")
        for _ in range(100):
            if stub.calls:
                break
            time.sleep(0.02)
        self.assertEqual(stub.calls, ["/security off"])
        self.assertEqual(stub._queued, ["/security review"])


class ThePanel(_Home):
    """The bare form where no dialog can be drawn: a panel."""

    def test_bare_is_a_panel_open_first(self):
        repo = self.chdir_repo()
        self.seed()
        sc = _Panel()
        run(app(sc))
        rows = sc.panels[-1]["rows"]
        titles = [
            t
            for r in rows
            for t in ("new open", "old open", "was dismissed", "was fixed")
            if t in r
        ]
        self.assertEqual(
            titles, ["new open", "old open", "was dismissed", "was fixed"]
        )
        first = next(r for r in rows if "new open" in r)
        for col in ("S3", "medium", "web/app.js:88", "open"):
            self.assertIn(col, first)
        closed = next(r for r in rows if "was dismissed" in r)
        self.assertIn("dismissed", closed)
        self.assertIn("model", closed)
        fixed = next(r for r in rows if "was fixed" in r)
        self.assertIn("fixed", fixed)
        self.assertIn("program", fixed)
        self.assertFalse(
            any("shell writes" in r for r in rows), "a repo sees them"
        )
        # Enter on a finding opens its file, joined to the repo's root.
        sent: list[str] = []
        sc.on_submit = sent.append
        sc.panels[-1]["pick"](rows.index(first))
        self.assertEqual(sent, [f"/open {repo / 'web' / 'app.js'}"])

    def test_outside_a_repo_the_first_row_says_shell_writes_are_not_seen(
        self,
    ):
        self.chdir_plain()
        self.seed()
        sc = _Panel()
        run(app(sc))
        rows = [r for r in sc.panels[-1]["rows"] if r.strip()]
        self.assertIn("shell writes are not seen", rows[0])
        # ...and the pick still lands on the finding under the
        # highlight.
        sent: list[str] = []
        sc.on_submit = sent.append
        i = next(i for i, r in enumerate(sc.panels[-1]["rows"]) if "S1" in r)
        sc.panels[-1]["pick"](i)
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0].endswith("src/api.py"), sent)
        # A row that is not a finding opens nothing.
        sent.clear()
        sc.panels[-1]["pick"](0)
        self.assertEqual(sent, [])

    def test_a_reviewers_title_is_one_line_in_the_panel(self):
        self.chdir_repo()
        self.store.add([finding(title="two\nlines \x1b[31mred")])
        sc = _Panel()
        run(app(sc))
        rows = sc.panels[-1]["rows"]
        self.assertTrue(any("two lines" in r for r in rows), rows)
        self.assertFalse(any("\x1b" in r for r in rows))

    def test_a_file_name_is_one_line_and_each_row_opens_its_own(self):
        """A finding's file comes off a hunk, and a repository's file name may
        hold any byte but `/` and NUL."""
        repo = self.chdir_repo()
        self.store.add(
            [
                finding(file="a\nb\x1b]0;x\x07.py", line=1, found_at=2.0),
                finding(file="src/ok.py", line=3, found_at=1.0),
            ]
        )
        sc = _Panel()
        run(app(sc))
        rows = sc.panels[-1]["rows"]
        drawn = "\n".join(rows)
        for ch in ("\x1b", "\x07"):
            self.assertNotIn(ch, drawn)
        self.assertEqual(
            len([r for r in rows if r.lstrip().startswith("S")]), 2, rows
        )
        sent: list[str] = []
        sc.on_submit = sent.append
        sc.panels[-1]["pick"](next(i for i, r in enumerate(rows) if "S2" in r))
        self.assertEqual(sent, [f"/open {repo / 'src' / 'ok.py'}"])

    def test_no_findings_says_so(self):
        self.chdir_repo()
        sc = _Panel()
        run(app(sc))
        self.assertTrue(any("no findings" in r for r in sc.panels[-1]["rows"]))

    def test_what_is_set_aside_is_said(self):
        self.chdir_repo()
        self.seed()
        for _ in range(F.STRIKES):
            self.store.strike({"k1", "k2"})
        sc = _Panel()
        run(app(sc))
        rows = sc.panels[-1]["rows"]
        said = [r for r in rows if "set aside" in r]
        self.assertEqual(len(said), 1, rows)
        self.assertIn("not reviewed, set aside · 2 hunks", said[0])
        self.assertIn("/security review", said[0])
        self.store.mark_reviewed({"k1", "k2"})
        run(app(sc))
        self.assertFalse(any("set aside" in r for r in sc.panels[-1]["rows"]))

    def test_a_dismissal_says_why_under_whose_word(self):
        repo = self.chdir_repo()
        self.seed()
        sc = _Panel()
        run(app(sc))
        rows = sc.panels[-1]["rows"]
        i = next(i for i, r in enumerate(rows) if "was dismissed" in r)
        self.assertIn("test fixture", rows[i + 1])
        self.assertNotRegex(rows[i + 1], r"^\s+S\d", "not a finding's row")
        # The reason's own row opens the same file as the finding's.
        sent: list[str] = []
        sc.on_submit = sent.append
        sc.panels[-1]["pick"](i + 1)
        self.assertEqual(sent, [f"/open {repo / 'src' / 'api.py'}"])
        # An open finding has no reason row under it.
        j = next(i for i, r in enumerate(rows) if "new open" in r)
        self.assertNotIn("reason", rows[j + 1])

    def test_a_reason_is_drawn_as_the_text_it_is(self):
        """A model's reason is text: markup is not read, and no escape, control
        byte or line break in it reaches the terminal."""
        self.chdir_repo()
        self.store.add([finding()])
        self.store.dismiss(
            "S1", "[red]x[/] \x1b]0;owned\x07 \x9b2J\nnext line", "model"
        )
        sc = _Panel()
        run(app(sc))
        rows = sc.panels[-1]["rows"]
        self.assertTrue(any("[red]x[/]" in r for r in rows), rows)
        self.assertTrue(any("next line" in r for r in rows), rows)
        drawn = "\n".join(rows)
        for ch in ("\x1b", "\x9b", "\x07"):
            self.assertNotIn(ch, drawn)
        # With no screen the panel is printed, and printed it is
        # escaped: the brackets come out as written, not as a style.
        import io

        from rich.console import Console

        buf = io.StringIO()
        con = Console(file=buf, width=200, color_system=None)
        printed = app()
        printed.t = theme.get("fool", "night")
        with mock.patch("yvsai.ui.render.console", lambda: con):
            run(printed, "")
        self.assertIn("[red]x[/]", buf.getvalue())


class TheDialog(_Dialog):
    """On a terminal the bare form is a dialog: the findings, open first, each
    with what can be done to it, and the review's own settings."""

    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-secdlg-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        env = mock.patch.dict(os.environ, {"YVSAI_SCOPE": SCOPE})
        env.start()
        self.addCleanup(env.stop)
        self.store = F.Store(SCOPE)

    def app(self, **settings):
        st = {"security_review": False, "security_model": ""}
        st.update(settings)
        return NS(
            settings=st,
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
        )

    def test_findings_open_first_then_the_settings(self):
        self.store.add(
            [
                finding(title="older", found_at=1.0),
                finding(title="newer", line=9, found_at=2.0),
                finding(title="closed", line=11, found_at=3.0),
            ]
        )
        self.store.dismiss("S3", "a fixture", "person")
        run(self.app())
        tabs = [n for n, _r in self.sc.dialog.tabs()]
        self.assertEqual(tabs[0], "Findings")
        self.assertIn("Review", tabs)
        keys = [r.key for r in self.sc.dialog.rows()]
        self.assertEqual(keys, ["S2", "S1", "S3"])

    def test_a_finding_offers_open_and_dismiss(self):
        self.store.add([finding()])
        run(self.app())
        press(self.sc, "enter")
        labels = [r.label for r in self.sc.dialog.rows()]
        self.assertEqual(labels[0], "Open the file", labels)
        self.assertIn("Dismiss…", labels)
        press(self.sc, "dismiss", "enter")
        self.assertEqual(self.sent, ["/security dismiss S1"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_closed_finding_offers_reopen(self):
        self.store.add([finding()])
        self.store.dismiss("S1", "a fixture", "model")
        run(self.app())
        press(self.sc, "enter", "reopen", "enter")
        self.assertEqual(self.sent, ["/security reopen S1"])

    def test_a_file_name_is_one_line_in_the_dialog(self):
        self.store.add([finding(file="a\nb\x1b]0;x\x07.py")])
        run(self.app())
        row = self.sc.dialog.rows()[0]
        self.assertNotIn("\n", row.label)
        self.assertNotIn("\x1b", row.label)
        press(self.sc, "enter")
        # The finding's page: its file is a fact, drawn as one line.
        self.assertEqual(self.sc.dialog.depth(), 2)
        drawn = "\n".join(self.grid())
        self.assertIn(".py:42", drawn)
        for ch in ("\x1b", "\x07"):
            self.assertNotIn(ch, drawn)

    def test_a_closed_findings_help_is_its_reason_as_text(self):
        self.store.add([finding(), finding(line=9)])
        self.store.dismiss("S1", "a fixture \x1b]0;owned\x07\nreally", "model")
        run(self.app())
        rows = {r.key: r for r in self.sc.dialog.rows()}
        self.assertIn("a fixture", rows["S1"].help)
        self.assertIn("really", rows["S1"].help)
        self.assertNotIn("\x1b", rows["S1"].help)
        self.assertNotIn("\n", rows["S1"].help)
        self.assertIn("formatted into the query", rows["S2"].help)

    def test_the_switch_and_the_review_are_rows(self):
        run(self.app())
        self.assertEqual([n for n, _r in self.sc.dialog.tabs()], ["Review"])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/security on"])
        press(self.sc, "review now", "enter")
        self.assertEqual(self.sent[-1], "/security review")


class TheSwitch(_Home):
    def test_on_off_write_the_setting(self):
        a = app()
        run(a, "on")
        self.assertIs(a.settings["security_review"], True)
        self.assertIs(self.saved[-1]["security_review"], True)
        self.assertTrue(any(ln.startswith("ok:") for ln in self.lines))
        run(a, "off")
        self.assertIs(a.settings["security_review"], False)
        self.assertIs(self.saved[-1]["security_review"], False)

    def test_on_says_a_hosted_reviewer_asks_first(self):
        run(app(), "on")
        said = " ".join(self.lines)
        self.assertIn("card", said)

    def test_model_resolves_like_the_advisors(self):
        from yvsai.backend import providers as prov

        a = app()
        with (
            mock.patch.object(
                prov.providers, "items", {"cliproxy": NS(model="m0")}
            ),
            mock.patch.object(prov.providers, "current", lambda: None),
        ):
            run(a, "model cliproxy:review-model")
        self.assertEqual(a.settings["security_model"], "cliproxy:review-model")
        self.assertEqual(
            self.saved[-1]["security_model"], "cliproxy:review-model"
        )
        # A name nothing lists is refused, and the setting stays.
        with (
            mock.patch.object(prov.providers, "items", {}),
            mock.patch.object(prov.providers, "current", lambda: None),
        ):
            run(a, "model nowhere:x")
        self.assertEqual(a.settings["security_model"], "cliproxy:review-model")
        self.assertTrue(any(ln.startswith("error:") for ln in self.lines))
        # A model with a space in its name is the advisor's refusal
        # too.
        with (
            mock.patch.object(
                prov.providers, "items", {"cliproxy": NS(model="m0")}
            ),
            mock.patch.object(prov.providers, "current", lambda: None),
        ):
            run(a, "model cliproxy:model default")
        self.assertEqual(a.settings["security_model"], "cliproxy:review-model")
        for word in ("off", "default"):
            run(a, "model cliproxy:review-model")
            run(a, f"model {word}")
            self.assertEqual(a.settings["security_model"], "", word)

    def test_bare_model_says_which(self):
        run(app(security_model="cliproxy:x"), "model")
        self.assertTrue(any("cliproxy:x" in ln for ln in self.lines))


class TheDismissal(_Home):
    def test_dismiss_and_reopen_by_the_person(self):
        self.store.add([finding()])
        run(app(), "dismiss S1 the id is an integer from the router")
        f = self.store.findings()[0]
        self.assertEqual(
            (f.status, f.closed_by, f.reason),
            ("dismissed", "person", "the id is an integer from the router"),
        )
        self.assertTrue(any(ln.startswith("ok:") for ln in self.lines))
        run(app(), "reopen 1")
        f = self.store.findings()[0]
        self.assertEqual((f.status, f.closed_by, f.reason), ("open", "", ""))

    def test_a_refusal_is_the_stores_sentence(self):
        run(app(), "dismiss S9 because")
        self.assertTrue(
            any("error:" in ln and "S9" in ln for ln in self.lines),
            self.lines,
        )
        self.store.add([finding()])
        run(app(), "reopen S1")
        self.assertTrue(
            any("error:" in ln and "already open" in ln for ln in self.lines)
        )

    def test_no_reason_is_asked_for_on_a_card(self):
        self.store.add([finding()])
        sc = _Panel()
        sc.answer = "the query is parameterised two lines down"
        run(app(sc), "dismiss S1")
        self.assertEqual(len(sc.asked), 1)
        self.assertEqual(sc.asked[0].kind, "text")
        self.assertIn("S1", sc.asked[0].question)
        f = self.store.findings()[0]
        self.assertEqual(f.status, "dismissed")
        self.assertEqual(f.reason, "the query is parameterised two lines down")

    def test_the_cards_question_holds_the_file_as_one_line(self):
        self.store.add([finding(file="src/a\nb\x1b[31m.py")])
        sc = _Panel()
        sc.answer = "checked"
        run(app(sc), "dismiss S1")
        q = sc.asked[0].question
        self.assertNotIn("\n", q)
        self.assertNotIn("\x1b", q)
        self.assertIn("src/a b [31m.py:42", q)

    def test_a_card_left_blank_dismisses_nothing(self):
        self.store.add([finding()])
        sc = _Panel()
        sc.answer = "   "
        run(app(sc), "dismiss S1")
        self.assertEqual(self.store.findings()[0].status, "open")
        self.assertTrue(any("not dismissed" in ln for ln in self.lines))

    def test_with_nobody_to_ask_no_reason_is_the_stores_refusal(self):
        self.store.add([finding()])
        run(app(None), "dismiss S1")
        self.assertEqual(self.store.findings()[0].status, "open")
        self.assertTrue(
            any("error:" in ln and "reason" in ln for ln in self.lines)
        )

    def test_dismiss_with_no_id_says_how(self):
        run(app(), "dismiss")
        self.assertTrue(any("usage" in ln for ln in self.lines))

    def test_a_long_reason_is_kept_at_its_cap(self):
        self.store.add([finding()])
        run(app(), "dismiss S1 checked " + "x" * 600)
        kept = self.store.findings()[0].reason
        self.assertEqual(len(kept), 300)
        self.assertTrue(kept.startswith("checked x"), kept[:20])
        self.assertTrue(kept.endswith("…"))

    def test_a_secret_in_the_persons_reason_is_not_kept(self):
        self.store.add([finding(source="secret")])
        run(app(), f"dismiss S1 {KEY} is the sandbox account's")
        f = self.store.findings()[0]
        self.assertEqual(f.status, "dismissed")
        self.assertNotIn(KEY, f.reason)
        self.assertNotIn(KEY, " ".join(self.lines))


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


class TheReview(_Home):
    """Handed on to the delivery the turn's review uses, which is recorded here
    rather than run."""

    def setUp(self):
        super().setUp()
        self.repo = self.chdir_repo()
        git(self.repo, "checkout", "-q", "-b", "main")
        self.write("src/base.py", "x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "checkout", "-q", "-b", "feature")
        self.write("src/feat.py", "import os\nos.system(cmd)\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "feature")
        self.feat = git(self.repo, "rev-parse", "HEAD")
        # Not committed: an edit to a tracked file and a new one.
        self.write("src/base.py", "x = 2\n")
        self.write("tools/run.sh", "rm -rf $1\n")
        self.handed: list[dict] = []
        patcher = mock.patch(
            "yvsai.core.security.deliver.manual",
            lambda a, hunks, **kw: self.handed.append(
                {"hunks": list(hunks), **kw}
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, rel: str, text: str) -> None:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def reviewed(self, arg="review") -> set[str]:
        run(app(), arg)
        self.assertEqual(len(self.handed), 1, self.lines)
        return {h.path for h in self.handed[-1]["hunks"]}

    def test_review_bare_is_the_branch_against_its_base(self):
        self.assertEqual(
            self.reviewed(), {"src/feat.py", "src/base.py", "tools/run.sh"}
        )
        # The base's own commit is not the branch's change: base.py is
        # there for its uncommitted edit alone.
        base = next(
            h for h in self.handed[-1]["hunks"] if h.path == "src/base.py"
        )
        self.assertEqual(base.added, ("x = 2",))

    def test_the_base_is_the_upstream_where_there_is_one(self):
        remote = self.home / "remote.git"
        subprocess.run(
            ["git", "init", "-q", "--bare", str(remote)],
            check=True,
            capture_output=True,
        )
        git(self.repo, "remote", "add", "origin", str(remote))
        git(self.repo, "push", "-q", "-u", "origin", "feature")
        # Pushed, so against its upstream the branch's commit is not
        # new.
        self.assertEqual(self.reviewed(), {"src/base.py", "tools/run.sh"})

    def test_master_stands_in_for_main(self):
        git(self.repo, "branch", "-m", "main", "master")
        self.assertIn("src/feat.py", self.reviewed())
        self.assertNotIn(
            "x = 1",
            [
                a
                for h in self.handed[-1]["hunks"]
                if h.path == "src/base.py"
                for a in h.added
            ],
        )

    def test_with_no_base_it_says_so_and_reviews_nothing(self):
        """No upstream, no main and no master: a base guessed would review code
        nobody asked about, so the review names what it looked for and stops.
        """
        git(self.repo, "branch", "-m", "main", "trunk")
        for arg in ("review", "review src"):
            self.lines.clear()
            run(app(), arg)
            self.assertEqual(self.handed, [], arg)
            self.assertEqual(len(self.lines), 1, self.lines)
            for word in ("upstream", "main", "master", "/security review"):
                self.assertIn(word, self.lines[0])
        # A commit or a range needs no base, and still reviews.
        self.assertEqual(self.reviewed(f"review {self.feat}"), {"src/feat.py"})

    def test_each_review_names_what_it_read(self):
        """The row of a review the user typed names its target, its base by
        commit where there is a branch, and so do the lines the command prints.
        """
        base = git(self.repo, "rev-parse", "main")
        for arg, what in (
            ("review", f"the branch since {base[:12]} and what is not"),
            (f"review {self.feat}", f"the commit {self.feat[:12]}"),
            ("review main..feature", "the commits main..feature"),
        ):
            with self.subTest(arg=arg):
                self.handed.clear()
                self.lines.clear()
                run(app(), arg)
                self.assertIn(what, self.handed[-1]["what"])
                self.assertIn(what, " ".join(self.lines))
        # On the base branch itself the branch adds nothing to say.
        git(self.repo, "stash", "-q", "-u")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "stash", "pop", "-q")
        self.handed.clear()
        run(app(), "review")
        self.assertEqual(
            self.handed[-1]["what"], "what is not committed since HEAD"
        )

    def test_no_code_changed_says_in_what(self):
        git(self.repo, "stash", "-q", "-u")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "nothing")
        empty = git(self.repo, "rev-parse", "HEAD")
        self.lines.clear()
        run(app(), f"review {empty}")
        self.assertEqual(
            self.lines,
            [
                f"info: nothing to review in the commit {empty[:12]} — no code "
                "changed"
            ],
        )

    def test_review_a_path_narrows(self):
        self.assertEqual(
            self.reviewed("review src"), {"src/feat.py", "src/base.py"}
        )
        self.handed.clear()
        self.assertEqual(
            self.reviewed("review tools/run.sh"), {"tools/run.sh"}
        )

    def test_a_path_is_read_from_where_the_terminal_is(self):
        os.chdir(self.repo / "src")
        self.assertEqual(self.reviewed("review feat.py"), {"src/feat.py"})

    def test_review_a_commit_is_that_commit_alone(self):
        self.assertEqual(self.reviewed(f"review {self.feat}"), {"src/feat.py"})
        self.handed.clear()
        short = self.feat[:8]
        self.assertEqual(self.reviewed(f"review {short}"), {"src/feat.py"})

    def test_a_root_commit_is_reviewed_against_nothing(self):
        root = git(self.repo, "rev-list", "--max-parents=0", "HEAD")
        self.assertEqual(self.reviewed(f"review {root}"), {"src/base.py"})

    def test_review_a_range(self):
        self.assertEqual(
            self.reviewed("review main..feature"), {"src/feat.py"}
        )

    def test_review_reads_a_reviewed_hunk_again(self):
        """The user asked: the record of what was reviewed decides nothing
        about what this review reads."""
        run(app(), "review")
        hunks = self.handed[-1]["hunks"]
        base = next(h for h in hunks if h.path == "src/base.py")
        self.store.mark_reviewed({base.key})
        self.handed.clear()
        run(app(), "review")
        again = {h.key for h in self.handed[-1]["hunks"]}
        self.assertIn(base.key, again)

    def test_it_is_handed_to_the_manual_delivery_with_its_trees(self):
        """The text hunks ride beside the code for the checks."""
        run(app(), "review")
        got = self.handed[-1]
        self.assertNotIn("manual", got, "the door is manual already")
        self.assertEqual(Path(got["root"]), self.repo)
        start, end = got["trees"][got["hunks"][0].key]
        self.assertTrue(start and end and start != end)
        code = {h.key for h in got["hunks"]}
        self.assertLessEqual(code, {h.key for h in got["text"]})
        for h in got["text"]:
            self.assertIn(h.key, got["trees"])

    def test_text_alone_still_goes_through_the_checks(self):
        """No code changed, a key pasted into a config file: the checks that
        need no model still read it, so the delivery is called with no code and
        the text."""
        self.write("config.yaml", f"key: {KEY}\n")
        run(app(), "review config.yaml")
        self.assertEqual(len(self.handed), 1, self.lines)
        got = self.handed[-1]
        self.assertEqual(got["hunks"], [])
        self.assertEqual({h.path for h in got["text"]}, {"config.yaml"})
        said = " ".join(self.lines)
        self.assertIn("no code changed; checked 1 file for secrets", said)

    def test_a_commit_or_range_is_handed_on_as_trees(self):
        """Trees, as the turn's review hands on, read through the snapshot's
        own `tree_of`: a commit's against its parent's, a root commit's against
        the empty tree."""
        from yvsai.core.security import snapshot

        def tree(rev: str) -> str:
            return git(self.repo, "rev-parse", f"{rev}^{{tree}}")

        run(app(), f"review {self.feat}")
        got = self.handed[-1]
        self.assertEqual(
            set(got["trees"].values()),
            {(tree(f"{self.feat}^"), tree(self.feat))},
        )
        self.handed.clear()
        root = git(self.repo, "rev-list", "--max-parents=0", "HEAD")
        run(app(), f"review {root}")
        self.assertEqual(
            set(self.handed[-1]["trees"].values()),
            {(snapshot.EMPTY_TREE, tree(root))},
        )
        self.handed.clear()
        run(app(), "review main..feature")
        self.assertEqual(
            set(self.handed[-1]["trees"].values()),
            {(tree("main"), tree("feature"))},
        )

    def test_code_no_review_can_read_is_said_never_skipped(self):
        (self.repo / "src" / "blob.py").write_bytes(b"x = 1\x00\x01\x02\n")
        run(app(), "review src/blob.py")
        self.assertEqual(self.handed, [])
        said = " ".join(self.lines)
        self.assertIn("not reviewed: binary", said)
        self.assertIn("src/blob.py", said)
        self.assertNotIn("no code changed", said)
        self.lines.clear()
        run(app(), "review src")
        said = " ".join(self.lines)
        self.assertIn("not reviewed: binary · src/blob.py", said)
        self.assertEqual(
            {h.path for h in self.handed[-1]["hunks"]},
            {"src/feat.py", "src/base.py"},
        )

    def test_a_diff_git_could_not_make_is_said_not_cleared(self):
        """A diff that failed is not a branch that changed nothing."""
        from yvsai.core.security import scope

        with mock.patch(
            "yvsai.core.security.scope.turn_hunks",
            lambda *a, **k: scope.TurnScope([], [], failed="fatal: bad tree"),
        ):
            run(app(), "review")
        self.assertEqual(self.handed, [])
        said = " ".join(self.lines)
        self.assertIn("fatal: bad tree", said)
        self.assertNotIn("no code changed", said)

    def test_unreadable_code_beside_text_is_not_no_code(self):
        """Code changed that no review could read is not "no code changed": the
        checks' line drops the claim and the warning says what was left."""
        (self.repo / "conf").mkdir()
        (self.repo / "conf" / "blob.py").write_bytes(b"x = 1\x00\x01\n")
        self.write("conf/app.yaml", "port: 80\n")
        run(app(), "review conf")
        said = " ".join(self.lines)
        self.assertIn("not reviewed: binary · conf/blob.py", said)
        self.assertIn("checked 1 file for secrets and pins", said)
        self.assertNotIn("no code changed", said)

    def test_a_path_said_in_a_line_is_one_line(self):
        name = "src/b\x1b]0;x\x07\nc.py"
        (self.repo / name).write_bytes(b"x = 1\x00\x01\n")
        run(app(), "review src")
        said = [ln for ln in self.lines if "binary" in ln]
        self.assertEqual(len(said), 1, self.lines)
        self.assertNotIn("\x1b", said[0])
        self.assertNotIn("\n", said[0])

    def test_a_snapshot_it_could_not_take_says_why(self):
        with (
            mock.patch(
                "yvsai.core.security.snapshot.take", lambda root, objects: None
            ),
            mock.patch(
                "yvsai.core.security.snapshot.last_refusal",
                lambda: "too many untracked files to snapshot (40,000)",
            ),
        ):
            run(app(), "review")
        self.assertEqual(self.handed, [])
        self.assertTrue(
            any("too many untracked files" in ln for ln in self.lines),
            self.lines,
        )

    def test_only_code_is_reviewed(self):
        self.write("README.md", "# notes\n")
        self.write("package-lock.json", "{}\n")
        self.assertNotIn("README.md", self.reviewed())
        # ...and every text hunk is checked, a lockfile among them.
        text = {h.path for h in self.handed[-1]["text"]}
        self.assertLessEqual({"README.md", "package-lock.json"}, text)

    def test_nothing_to_review_says_so(self):
        run(app(), "review docs")
        self.assertEqual(self.handed, [])
        self.assertTrue(any("nothing to review" in ln for ln in self.lines))

    def test_a_target_that_names_nothing_says_so(self):
        run(app(), "review nosuch..alsonot")
        self.assertEqual(self.handed, [])
        self.assertTrue(any(ln.startswith("error:") for ln in self.lines))

    def test_outside_a_repo_it_says_what_is_reviewed(self):
        self.chdir_plain()
        run(app(), "review")
        self.assertEqual(self.handed, [])
        self.assertTrue(
            any("not a git repository" in ln for ln in self.lines),
            self.lines,
        )

    def test_the_working_tree_is_left_as_it_was(self):
        before = git(self.repo, "status", "--porcelain")
        index = (self.repo / ".git" / "index").read_bytes()
        run(app(), "review")
        self.assertEqual(git(self.repo, "status", "--porcelain"), before)
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), index)


class TheChecksReadEveryChangedFile(_Home):
    """The real delivery, not a stand-in: the model-free checks read every text
    file a branch changed, since a key pasted into a README is still a key, and
    only the model's review needs code."""

    def test_a_key_added_to_a_markdown_file_is_a_secret_finding(self):
        repo = self.chdir_repo()
        git(repo, "checkout", "-q", "-b", "main")
        (repo / "README.md").write_text("# notes\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        git(repo, "checkout", "-q", "-b", "feature")
        (repo / "README.md").write_text(f"# notes\nthe aws key {KEY}\n")
        git(repo, "commit", "-q", "-am", "notes")
        scheduled: list = []
        a = app()
        a.t = theme.get("fool", "night")
        a._schedule = scheduled.append
        with mock.patch("yvsai.core.security.review.run") as model:
            run(a, "review")
        model.assert_not_called()
        found = self.store.findings()
        self.assertEqual(
            [(f.source, f.file, f.status) for f in found],
            [("secret", "README.md", "open")],
        )
        said = " ".join(self.lines)
        self.assertIn("no code changed; checked 1 file for secrets", said)
        self.assertNotIn(KEY, said)
        self.assertTrue(scheduled, "the Review row is drawn")


class ACommitIsCheckedAsItHoldsIt(_Home):
    """`/security review <sha>` and `a..b` end at a tree that is not the
    working tree, so the checks read each file there and not off the disk."""

    def setUp(self):
        super().setUp()
        self.repo = self.chdir_repo()
        git(self.repo, "checkout", "-q", "-b", "main")
        (self.repo / "README.md").write_text("# notes\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.a = app()
        self.a.t = theme.get("fool", "night")
        self.a._schedule = lambda fn: None
        # No network: the known-vulnerability check is not under test.
        patcher = mock.patch(
            "yvsai.core.security.checks.vulns", lambda *a, **k: []
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def commit(self, rel: str, text: str) -> str:
        (self.repo / rel).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", rel)
        return git(self.repo, "rev-parse", "HEAD")

    def test_a_key_the_commit_added_is_open_though_the_disk_moved_on(self):
        sha = self.commit("config.yaml", f"aws_key: {KEY}\n")
        (self.repo / "config.yaml").write_text("aws_key: ${AWS_KEY}\n")
        run(self.a, f"review {sha}")
        self.assertEqual(
            [(f.source, f.file, f.status) for f in self.store.findings()],
            [("secret", "config.yaml", "open")],
        )

    def test_a_manifest_is_read_as_the_commit_wrote_it(self):
        """A dependency the commit added unpinned is found though the file on
        disk has since been rewritten above it: read off the disk, the commit's
        hunk no longer matches and the manifest is skipped."""
        sha = self.commit("requirements.txt", "\nrequests\n")
        (self.repo / "requirements.txt").write_text(
            "# moved\n\nflask==3.0.0\n"
        )
        run(self.a, f"review {sha}")
        self.assertEqual(
            [(f.source, f.file) for f in self.store.findings()],
            [("dependency", "requirements.txt")],
        )

    def test_a_file_too_large_to_read_leaves_its_secret_open(self):
        """Unknown is not absent: a file the reader could not read at the
        commit says nothing about whether its key is still there, so the secret
        stays open rather than being closed as fixed."""
        from yvsai.core.security import review

        sha = self.commit("config.yaml", f"aws_key: {KEY}\n# padding\n")
        with mock.patch.object(review, "TEXT_MAX", 10):
            run(self.a, f"review {sha}")
        self.assertEqual(
            [(f.source, f.status) for f in self.store.findings()],
            [("secret", "open")],
        )

    def reader(self, sha: str):
        from yvsai.commands.security import _reader
        from yvsai.core.security import snapshot

        tree = snapshot.tree_of(self.repo, sha)
        return _reader(self.repo, snapshot.objects_dir(SCOPE), tree)

    def test_the_reader_says_absent_only_where_the_tree_has_no_such_file(
        self,
    ):
        from yvsai.core.security import deliver, review

        sha = self.commit("a.yaml", "\nx: 1\n")
        read = self.reader(sha)
        self.assertEqual(read("a.yaml"), "\nx: 1\n", "exact, unstripped")
        self.assertIs(read("gone.yaml"), deliver.ABSENT)
        # A glob is a name, never a pattern: no file is called
        # `*.yaml`.
        self.assertIs(read("*.yaml"), deliver.ABSENT)
        # Every other failure is unknown: too large, or git cannot say.
        with mock.patch.object(review, "TEXT_MAX", 3):
            self.assertIsNone(read("a.yaml"))
        from yvsai.commands.security import _reader

        broken = _reader(self.repo, self.home / "none", "0" * 40)
        self.assertIsNone(broken("a.yaml"))

    def test_a_name_with_glob_characters_is_read_as_itself(self):
        sha = self.commit("[x].yaml", "y: 2\n")
        self.assertEqual(self.reader(sha)("[x].yaml"), "y: 2\n")

    def test_a_name_the_listing_cannot_spell_is_never_absent(self):
        """`snapshot.git` strips its output, so a name with a space at either
        end came back from the listing without it and read as not in the tree.
        """
        from yvsai.core.security import deliver

        sha = self.commit(" config.yaml ", f"aws_key: {KEY}\n")
        self.assertIsNot(self.reader(sha)(" config.yaml "), deliver.ABSENT)
        # A name of spaces alone strips to its bare NUL, which is a
        # listing of something and still never absent.
        (self.repo / "   ").write_text(f"aws_key: {KEY}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "a name of spaces")
        sha = git(self.repo, "rev-parse", "HEAD")
        self.assertIsNot(self.reader(sha)("   "), deliver.ABSENT)

    def test_the_bare_review_still_reads_the_disk(self):
        """Its end is a snapshot of the working tree: the two agree."""
        git(self.repo, "checkout", "-q", "-b", "feature")
        (self.repo / "config.yaml").write_text(f"aws_key: {KEY}\n")
        with mock.patch("yvsai.core.security.deliver.manual") as m:
            run(self.a, "review")
        self.assertIsNone(m.call_args.kwargs.get("read"))


class _Reviewer:
    def __init__(self):
        self.sent: list = []

    def stream_chat(self, messages, settings, **kw):
        self.sent.append(messages)
        stats = NS(finish="stop", prompt_tokens=9, cached_tokens=0)
        return '{"none": true}', stats, []

    def abort(self):
        pass


class TheAsideIsPaid(_Home):
    """A turn's end struck a hunk of src/feat.py three times and set it aside,
    and the row said "/security review"."""

    def setUp(self):
        from yvsai.core.security import snapshot

        super().setUp()
        self.repo = self.chdir_repo()
        git(self.repo, "checkout", "-q", "-b", "main")
        self.write("src/base.py", "x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "checkout", "-q", "-b", "feature")
        self.write("src/feat.py", "import os\nos.system(cmd)\n")
        objects = snapshot.objects_dir(SCOPE)
        # The turn: two snapshots round its change to src/feat.py.
        start = snapshot.take(self.repo, objects)
        self.write("src/feat.py", "import os\nos.system(cmd)\nos.remove(p)\n")
        end = snapshot.take(self.repo, objects)
        (self.turn,) = snapshot.diff(self.repo, objects, start, end)
        self.store.owe([F.Owed(self.turn.key, "src/feat.py", start, end)])
        for _ in range(F.STRIKES):
            self.store.strike({self.turn.key})
        self.assertIn(self.turn.key, self.store.aside())

    def write(self, rel: str, text: str) -> None:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def review(self, arg="review"):
        from yvsai.core.security import deliver

        reviewer = _Reviewer()
        a = app(security_model="o:m")
        a.t = theme.get("fool", "night")
        a._schedule = lambda fn: None
        a._reviewer_client = lambda want: (reviewer, None, "m")
        a.effective_ctx = lambda: 32_768
        self.addCleanup(deliver._clear)
        run(a, arg)
        return reviewer

    def test_a_review_of_the_branch_pays_the_turns_set_aside_hunk(self):
        reviewer = self.review()
        self.assertEqual(len(reviewer.sent), 1, self.lines)
        self.assertNotIn(self.turn.key, self.store.aside())
        self.assertTrue(self.store.reviewed(self.turn.key))

    def test_a_review_narrowed_to_another_file_leaves_it(self):
        self.write("src/base.py", "x = 2\n")
        reviewer = self.review("review src/base.py")
        self.assertEqual(len(reviewer.sent), 1, self.lines)
        self.assertIn(self.turn.key, self.store.aside())


class ATypedReviewIsThePersonAsking(_Home):
    """The switch governs the automatic pass at each turn's end; a typed
    `/security review` is the user asking, and reviews with it off."""

    def test_with_the_switch_off_a_typed_review_still_runs(self):
        from yvsai.core.security import review

        repo = self.chdir_repo()
        git(repo, "checkout", "-q", "-b", "main")
        (repo / "base.py").write_text("x = 1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        git(repo, "checkout", "-q", "-b", "feature")
        (repo / "api.py").write_text("import os\nos.system(cmd)\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "feature")
        calls: list = []

        def stand_in(sess, hunks, **kw):
            calls.append(([h.path for h in hunks], kw.get("manual")))
            return review.Outcome(readable=True, why="")

        a = app(security_review=False)
        a.t = theme.get("fool", "night")
        a._schedule = lambda fn: None
        with mock.patch("yvsai.core.security.review.run", stand_in):
            run(a, "review")
        self.assertEqual(calls, [(["api.py"], True)])
        self.assertFalse(a.settings["security_review"], "the switch stays off")

    def test_the_help_says_so(self):
        hint = commands.get("security").verbs["review"]
        self.assertIn("even with the automatic review off", hint)


class TheTool(_Home):
    def tool(self):
        from yvsai.tools.security import SecurityDismiss

        return SecurityDismiss()

    def test_it_dismisses_by_the_model(self):
        self.store.add([finding()])
        rows: list[tuple] = []
        with mock.patch(
            "yvsai.core.trace.event", lambda k, **f: rows.append((k, f))
        ):
            out = self.tool().run(id="S1", reason="a test fixture's key")
        f = self.store.findings()[0]
        self.assertEqual((f.status, f.closed_by), ("dismissed", "model"))
        self.assertIn("S1", out)
        self.assertFalse(out.startswith("error"))
        row = [f for k, f in rows if k == "security_dismiss"]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["id"], "S1")
        self.assertNotIn("reason", row[0], "the reason is not traced")

    def test_the_tool_refuses_unknown_closed_and_empty(self):
        self.store.add([finding()])
        t = self.tool()
        out = t.run(id="S7", reason="x")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("S7", out)
        out = t.run(id="S1", reason="  ")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("reason", out)
        t.run(id="S1", reason="checked")
        out = t.run(id="S1", reason="again")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("already dismissed", out)

    def test_a_secret_in_the_reason_is_not_kept(self):
        """A reason about a hard-coded credential is where a model quotes the
        value; the store, the panel and the trace never carry one."""
        self.store.add([finding(title="a key in the source")])
        self.tool().run(id="S1", reason=f"the key {KEY} is a test fixture")
        kept = self.store.findings()[0].reason
        self.assertNotIn(KEY, kept)
        self.assertIn("test fixture", kept)
        from yvsai import paths

        raw = paths.security_dir(SCOPE) / "findings.json"
        self.assertNotIn(KEY, raw.read_text())

    def test_a_long_reason_is_kept_at_its_cap(self):
        self.store.add([finding()])
        self.tool().run(id="S1", reason="checked " + "x" * 600)
        kept = self.store.findings()[0].reason
        self.assertEqual(len(kept), 300)
        self.assertTrue(kept.startswith("checked x"), kept[:20])
        self.assertTrue(kept.endswith("…"))

    def test_a_secret_across_the_cut_is_taken_out_before_it(self):
        """Redacted first and cut second: cut first, a key straddling the cut
        keeps its first thirteen characters, which no shape knows."""
        self.store.add([finding(title="a key in the source")])
        self.tool().run(id="S1", reason="a" * 285 + " " + KEY)
        kept = self.store.findings()[0].reason
        self.assertLessEqual(len(kept), 300)
        self.assertNotIn(KEY[:12], kept)

    def test_a_long_reason_is_cut_before_it_is_read(self):
        self.store.add([finding()])
        start = time.monotonic()
        self.tool().run(id="S1", reason="checked " + "eyJ" * 33_000)
        self.assertLess(time.monotonic() - start, 0.5 * SLACK)
        self.assertEqual(self.store.findings()[0].status, "dismissed")

    def test_a_key_across_the_first_cut_is_not_kept_in_part(self):
        """Cut first, a key across the place it is cut keeps its head, which no
        shape knows; and where what is in front of it redacts to well under
        `REASON_MAX`, that head is inside what is kept."""
        from yvsai.tools.security import REASON_MAX

        pre = 4 * REASON_MAX
        hexes = ("ab" * 50 + " ") * 11
        head = hexes + "ok " * ((pre - 10 - len(hexes)) // 3)
        head += "z" * (pre - 10 - len(head))
        self.assertEqual(len(head), pre - 10)
        self.store.add([finding(title="a key in the source")])
        self.tool().run(id="S1", reason=head + KEY + " was a test fixture")
        kept = self.store.findings()[0].reason
        self.assertLess(len(kept), REASON_MAX, "the control: no final cut")
        self.assertNotIn(KEY[:8], kept)

    def test_the_model_may_close_a_secret_and_says_so(self):
        """Any finding is the model's to close now, and the result asks it to
        say so in its reply."""
        self.store.add([finding(source="secret", title="a key in a.py")])
        out = self.tool().run(id="S1", reason="it is an embedded woff2 font")
        self.assertFalse(out.startswith("error"), out)
        f = self.store.findings()[0]
        self.assertEqual((f.status, f.closed_by), ("dismissed", "model"))
        self.assertIn("reply", out)
        self.assertIn("why", out)
        self.assertIn("/security reopen S1", out)
        self.assertNotIn("a key in a.py", out, "the title is the reviewer's")

    def test_a_finding_in_git_metadata_is_the_models_too(self):
        """Any `.git` folder, and a `git`-source finding: closed on the model's
        word, with the row on screen standing against a page that talked it
        into the dismissal."""
        files = (
            ".git/hooks/pre-commit",
            ".git/config",
            "vendor/lib/.git/hooks/post-checkout",
            "worktree/.git",
        )
        for i, path in enumerate(files, 1):
            with self.subTest(path=path):
                self.store.add([finding(file=path, line=i)])
                out = self.tool().run(id=f"S{i}", reason="it is harmless")
                self.assertFalse(out.startswith("error"), out)
                self.assertNotIn(path, out)
        self.store.add(
            [finding(source="git", file="hooks/post-commit", line=0)]
        )
        out = self.tool().run(id="S5", reason="the person asked for it")
        self.assertFalse(out.startswith("error"), out)
        self.assertTrue(
            all(f.status == "dismissed" for f in self.store.findings())
        )

    def test_its_row_says_the_id_and_the_reason_on_a_row_of_its_own(self):
        """The user is told on screen whatever the model writes after."""
        t = self.tool()
        row = t.row({"id": "s3", "reason": f"the key {KEY} is a fixture"})
        self.assertTrue(row.startswith("S3 · the key"), row)
        self.assertNotIn(KEY, row)
        self.assertTrue(t.own_row)
        self.store.add([finding()])
        out = t.run(id="S1", reason="checked")
        self.assertEqual(t.view({"id": "S1"}, out)["summary"], "dismissed")
        self.assertIsNone(t.view({"id": "S9"}, "error: there is no S9"))

    def test_the_description_says_what_closes_by_itself(self):
        """A dependency or a vulnerability is fixed in its manifest or its
        lockfile, not at a line a review reads again; any finding may be
        closed, and the model says so in its reply."""
        desc = " ".join(self.tool().description.split())
        self.assertNotIn("the next review of the file closes it", desc)
        # A finding is a review's or a check's, not a review's alone.
        self.assertNotIn("a review raised", desc)
        self.assertNotIn("only the user closes", desc)
        for words in ("manifest", "lockfile", "secret", "reply", "/security"):
            self.assertIn(words, desc)

    def test_the_scope_is_read_at_the_call(self):
        """A `/new` into another project must not dismiss in the old one, so
        the store is the scope's at each call, not at construction."""
        t = self.tool()
        other = F.Store("elsewhere")
        other.add([finding()])
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "elsewhere"}):
            t.run(id="S1", reason="checked")
        self.assertEqual(other.findings()[0].status, "dismissed")

    def test_its_schema_describes_every_parameter(self):
        fn = self.tool().schema()["function"]
        self.assertEqual(fn["name"], "security_dismiss")
        self.assertGreater(len(fn["description"]), 30)
        params = fn["parameters"]
        self.assertEqual(set(params["required"]), {"id", "reason"})
        for arg, spec in params["properties"].items():
            self.assertTrue(spec.get("description", "").strip(), arg)

    def test_it_is_parked_and_never_a_childs(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import KIT_CORE

        self.assertNotIn("security_dismiss", KIT_CORE)
        self.assertNotIn("security_dismiss", {t.name for t in BUILTIN_TOOLS})


class ATerminalHoldsItAndAChildDoesNot(unittest.TestCase):
    def test_a_child_does_not_hold_the_tool(self):
        from tests.test_child_toolbelt import ChildToolbelt

        case = ChildToolbelt(
            "test_a_type_withholds_its_tools_from_the_toolbelt"
        )
        names = case._register_into_a_clean_registry()
        case.doCleanups()
        self.assertIn("read_file", names, "the control: it registered")
        self.assertNotIn("security_dismiss", names)

    def test_a_terminal_registers_it_and_a_print_run_does_not(self):
        from yvsai import app as A
        from yvsai.tools.registry import registry

        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        for print_run, held in ((False, True), (True, False)):
            registry.tools.pop("security_dismiss", None)
            A.Repl._register_security_tools(NS(_print_run=print_run))
            self.assertEqual(
                "security_dismiss" in registry.tools, held, print_run
            )


class TheManual(unittest.TestCase):
    def test_harness_names_the_tool_and_the_rule(self):
        from yvsai.core.params import HARNESS

        flat = " ".join(HARNESS.split())
        self.assertTrue("security_dismiss" in flat, "HARNESS lacks it")
        at = flat.index("security_dismiss")
        around = flat[max(0, at - 400) : at + 300].lower()
        for words in ("check", "fix", "reason", "never run a command"):
            self.assertIn(words, around)
        self.assertNotIn("the user's to close", around)
        self.assertIn("tell the user", around)


if __name__ == "__main__":
    unittest.main()

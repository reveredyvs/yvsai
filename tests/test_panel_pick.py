"""A panel you choose from, and the key that must still send."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

ROWS = [
    (4, " ◍   4  running    make test"),
    (3, " ⧫   3  finished   git push"),
    (2, " ✗   2  exit 1     ruff check"),
]


class PanelCase(unittest.TestCase):
    def screen(self, jobs=ROWS):
        import os

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.sent: list[str] = []
        sc = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
            jobs_items=lambda: list(jobs),
            on_submit=self.sent.append,
        )
        sc.width = lambda: 60
        return sc


class ChoosingAJob(PanelCase):
    def test_it_opens_with_the_first_selected(self):
        sc = self.screen()
        self.assertTrue(sc._open_jobs())
        self.assertEqual(sc._aside["sel"], 0)

    def test_arrows_move_the_selection(self):
        sc = self.screen()
        sc._open_jobs()
        sc._aside_scroll(1)
        sc._aside_scroll(1)
        self.assertEqual(sc._aside["sel"], 2)

    def test_it_stops_at_the_ends(self):
        # Not wrapping: a list that jumps from the last row to the
        # first loses you the one place you can be sure where you are.
        sc = self.screen()
        sc._open_jobs()
        for _ in range(9):
            sc._aside_scroll(1)
        self.assertEqual(sc._aside["sel"], len(ROWS) - 1)
        for _ in range(9):
            sc._aside_scroll(-1)
        self.assertEqual(sc._aside["sel"], 0)

    def test_enter_opens_the_selected_one(self):
        sc = self.screen()
        sc._open_jobs()
        sc._aside_scroll(1)
        self.assertTrue(sc._aside_pick())
        self.assertEqual(self.sent, ["/jobs 3"])

    def test_choosing_closes_the_panel(self):
        sc = self.screen()
        sc._open_jobs()
        sc._aside_pick()
        self.assertIsNone(sc._aside)

    def test_the_selection_is_marked_by_a_shape(self):
        # Not a colour alone. The panel is drawn one class per row and
        # this is chrome like any other here.
        sc = self.screen()
        sc._open_jobs()
        drawn = "".join(t for _c, t in sc._aside_fragments())
        self.assertIn("▸", drawn)

    def test_with_no_jobs_it_declines(self):
        # So Down keeps its ordinary job. A panel that opens on nothing
        # takes scrolling away every time you reach the bottom.
        sc = self.screen(jobs=[])
        self.assertFalse(sc._open_jobs())
        self.assertIsNone(sc._aside)

    def test_a_broken_provider_does_not_take_the_ui_down(self):
        sc = self.screen()
        sc._jobs_items = lambda: 1 / 0
        self.assertFalse(sc._open_jobs())


class EnterStillSends(PanelCase):
    """The control, and the reason it is written down."""

    def test_a_reading_panel_does_not_swallow_it(self):
        sc = self.screen()
        sc.show_aside("commands", "a\nb\nc", wrap=False)
        self.assertFalse(sc._aside_pick())

    def test_and_that_panel_still_scrolls(self):
        sc = self.screen()
        sc.show_aside("commands", "\n".join("abcdefghij"), rows=2, wrap=False)
        sc._aside_scroll(1)
        self.assertEqual(sc._aside["off"], 1)
        self.assertIsNone(sc._aside["sel"])

    def test_no_panel_at_all_does_not_swallow_it(self):
        sc = self.screen()
        self.assertIsNone(sc._aside)
        self.assertFalse(sc._aside_pick())


if __name__ == "__main__":
    unittest.main()


class ViewsBehindOneName(PanelCase):
    """Tabs are for VIEWS."""

    TABS = [
        ("servers", ["  ● playwright  13 tools", "  ○ arxiv  off"]),
        ("tools", ["  browser_click", "  browser_type", "  search_arxiv"]),
        ("logs", ["  08:12 started"]),
    ]

    def tabbed(self, rows=4):
        sc = self.screen()
        sc.show_aside("mcp", "", rows=rows, wrap=False, tabs=self.TABS)
        return sc

    def test_it_opens_on_the_first_view(self):
        sc = self.tabbed()
        self.assertEqual(sc._aside["tab"], 0)
        self.assertIn("playwright", "\n".join(sc._aside["lines"]))

    def test_right_moves_on_and_left_comes_back(self):
        sc = self.tabbed()
        sc._aside_tab(1)
        self.assertIn("browser_click", "\n".join(sc._aside["lines"]))
        sc._aside_tab(-1)
        self.assertIn("playwright", "\n".join(sc._aside["lines"]))

    def test_the_rule_names_them_and_marks_where_you_are(self):
        # Bracketed, not coloured: the rule is drawn as a single
        # fragment, so a highlight inside it could only ever be colour.
        sc = self.tabbed()
        drawn = "".join(t for _c, t in sc._aside_fragments())
        for name in ("servers", "tools", "logs"):
            self.assertIn(name, drawn)
        self.assertIn("[servers]", drawn)
        sc._aside_tab(1)
        drawn = "".join(t for _c, t in sc._aside_fragments())
        self.assertIn("[tools]", drawn)
        self.assertNotIn("[servers]", drawn)

    def test_a_new_view_starts_at_its_own_top(self):
        # Carrying the offset over lands you halfway down a list you
        # have not seen.
        sc = self.tabbed(rows=1)
        sc._aside_tab(1)
        sc._aside_scroll(1)
        self.assertEqual(sc._aside["off"], 1)
        sc._aside_tab(1)
        self.assertEqual(sc._aside["off"], 0)

    def test_one_view_is_not_tabs(self):
        # The control for the key filter. Left and right are cursor
        # keys; a panel with nothing to switch must not take them.
        sc = self.screen()
        sc.show_aside("commands", "a\nb", wrap=False)
        self.assertFalse(sc._aside_tab(1))
        sc.show_aside("x", "", wrap=False, tabs=[("only", ["a"])])
        self.assertFalse(sc._aside_tab(1))

    def test_mcp_opens_tabbed_and_leaves_the_transcript_alone(self):
        import tempfile as _tf
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.commands.mcp import cmd_mcp
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tr = Transcript()
        sc = Screen(theme.get(theme.DEFAULT), str(_P(_tf.mkdtemp()) / "h"), tr)
        sc.width = lambda: 78
        prev = render._width_hook
        render.set_width_hook(lambda: 78)
        self.addCleanup(render.set_width_hook, prev)

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)
            # Bare opens the command's dialog on a terminal
            # (test_command_dialogs); the panel is what it shows
            # where no dialog may open, a line from the phone.
            _no_dialog = True

        cmd_mcp(App(), "")
        self.assertIsNotNone(sc._aside)
        self.assertEqual(
            [tab[0] for tab in sc._aside["tabs"]],
            ["servers", "tools", "logs"],
        )
        self.assertEqual(tr.lines, [], "it wrote into the conversation")


class TheRowIsTheControl(PanelCase):
    """A panel that shows state and cannot change it is worse than a list."""

    def mcp(self, servers):
        import json
        import os
        import tempfile

        home = tempfile.mkdtemp()
        os.environ["YVSAI_HOME"] = home
        from pathlib import Path as _P

        _P(home, "mcp.json").write_text(json.dumps({"mcpServers": servers}))
        from yvsai.mcp.manager import manager

        manager.reload()
        return manager

    def app_with(self, servers):
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        manager = self.mcp(servers)
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(
            theme.get(theme.DEFAULT),
            str(_P(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        sc.width = lambda: 84
        prev = render._width_hook
        render.set_width_hook(lambda: 84)
        self.addCleanup(render.set_width_hook, prev)

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)
            # Bare opens the command's dialog on a terminal
            # (test_command_dialogs); the panel is what it shows
            # where no dialog may open, a line from the phone.
            _no_dialog = True

            def refresh_mcp_tools(self):
                pass

        return sc, App(), manager

    ONE = {"arxiv": {"command": "echo", "args": ["hi"], "disabled": True}}

    def test_enter_on_a_server_toggles_it(self):
        from yvsai.commands.mcp import cmd_mcp

        sc, app, manager = self.app_with(self.ONE)
        cmd_mcp(app, "")
        rows = sc._aside["lines"]
        i = next(i for i, ln in enumerate(rows) if "arxiv" in ln)
        sc._aside["sel"] = i
        self.assertTrue(manager.servers["arxiv"].spec.disabled)
        sc._aside_pick()
        self.assertFalse(manager.servers["arxiv"].spec.disabled)

    def test_the_panel_shows_the_result(self):
        # The list you acted on is the list that has to show it, or the
        # only way to find out whether it worked is to open it again.
        from yvsai.commands.mcp import cmd_mcp

        sc, app, manager = self.app_with(self.ONE)
        cmd_mcp(app, "")
        i = next(i for i, ln in enumerate(sc._aside["lines"]) if "arxiv" in ln)
        sc._aside["sel"] = i
        sc._aside_pick()
        self.assertIsNotNone(sc._aside, "the panel closed instead")
        row = next(ln for ln in sc._aside["lines"] if "arxiv" in ln)
        self.assertNotIn("disabled", row)

    def test_you_stay_where_you_were(self):
        # Turning three servers off should not mean finding your place
        # three times.
        from yvsai.commands.mcp import cmd_mcp

        sc, app, _m = self.app_with(self.ONE)
        cmd_mcp(app, "")
        i = next(i for i, ln in enumerate(sc._aside["lines"]) if "arxiv" in ln)
        sc._aside["sel"] = i
        sc._aside_pick()
        self.assertEqual(sc._aside["sel"], i)

    def test_a_blank_row_does_nothing(self):
        # The spacer between the switches and the servers. A row with
        # no action must not fall through to the next one's.
        from yvsai.commands.mcp import cmd_mcp

        sc, app, manager = self.app_with(self.ONE)
        cmd_mcp(app, "")
        blank = next(
            i for i, ln in enumerate(sc._aside["lines"]) if not ln.strip()
        )
        sc._aside["sel"] = blank
        before = manager.servers["arxiv"].spec.disabled
        sc._aside_pick()
        self.assertEqual(manager.servers["arxiv"].spec.disabled, before)

    def test_the_logs_view_has_no_action(self):
        # Read-only, and carrying the servers tab's action across would
        # run a server toggle against a row of log text.
        from yvsai.commands.mcp import cmd_mcp

        sc, app, _m = self.app_with(self.ONE)
        cmd_mcp(app, "")
        sc._aside_tab(1)
        sc._aside_tab(1)
        self.assertEqual(sc._aside["tabs"][sc._aside["tab"]][0], "logs")
        self.assertIsNone(sc._aside["pick"])


class SkillsReadsBeforeItInstalls(PanelCase):
    """Enter SHOWS a draft."""

    def app_with_a_draft(self):
        import os
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        from yvsai.store import skills
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        # Unique names: skills.index is a module singleton bound to the
        # home the suite set at import
        import uuid

        tag = uuid.uuid4().hex[:8]
        self.skill = f"dig-{tag}"
        self.draft = f"shape-{tag}"
        ix = skills.index
        ix.create(self.skill, "when a build fails")
        ix.draft(self.draft, "propose a layout", "# body\nsteps\n")
        ix.refresh()

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(
            theme.get(theme.DEFAULT),
            str(_P(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        sc.width = lambda: 82
        prev = render._width_hook
        render.set_width_hook(lambda: 82)
        self.addCleanup(render.set_width_hook, prev)

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)
            # Bare /skills is a dialog on a terminal now; the panel
            # is what a line from the phone gets, and it still
            # reads before it installs.
            _no_dialog = True

            def open_in_editor(self, p):
                pass

        return sc, App(), ix

    def test_the_views_are_installed_and_drafts(self):
        from yvsai.commands.skills import cmd_skills

        sc, app, _ix = self.app_with_a_draft()
        cmd_skills(app, "")
        self.assertEqual(
            [tab[0] for tab in sc._aside["tabs"]], ["installed", "drafts"]
        )

    def test_enter_on_a_skill_shows_its_body(self):
        from yvsai.commands.skills import cmd_skills

        sc, app, _ix = self.app_with_a_draft()
        cmd_skills(app, "")
        rows = sc._aside["lines"]
        sc._aside["sel"] = next(
            i for i, ln in enumerate(rows) if self.skill in ln
        )
        sc._aside_pick()
        self.assertIn(self.skill, sc._aside["title"])

    def test_enter_on_a_draft_reads_it_and_leaves_it_a_draft(self):
        from yvsai.commands.skills import cmd_skills

        sc, app, ix = self.app_with_a_draft()
        cmd_skills(app, "")
        sc._aside_tab(1)
        sc._aside["sel"] = next(
            i for i, ln in enumerate(sc._aside["lines"]) if self.draft in ln
        )
        sc._aside_pick()
        self.assertIn("draft", sc._aside["title"])
        self.assertIn(self.draft, sc._aside["title"])
        self.assertIn(
            self.draft, [d.name for d in ix.drafts()], "it was accepted"
        )

    def test_the_views_left_the_picker(self):
        import yvsai.commands as C

        C.load()
        rows = [i.value for i in C.get("skills").choices(None)]
        for gone in ("list", "drafts"):
            self.assertNotIn(gone, rows)
        for kept in ("accept", "reject", "install"):
            self.assertIn(kept, rows)


class AgentsListThenOne(PanelCase):
    """The same shape as /jobs: a list, and the detail one keystroke in."""

    def team(self):
        import os
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        from yvsai.core import agents
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        root = agents.create("the session", depth=0)
        agents.set_self(root)
        self.addCleanup(agents.set_self, None)
        self.kid = agents.create("dig the fog band", parent=root.id, depth=1)
        done = agents.create("check widths", parent=root.id, depth=1)
        agents.write_status(done.id, state="finished")
        self.done = done

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tr = Transcript()
        sc = Screen(
            theme.get(theme.DEFAULT), str(_P(tempfile.mkdtemp()) / "h"), tr
        )
        sc.width = lambda: 88
        prev = render._width_hook
        render.set_width_hook(lambda: 88)
        self.addCleanup(render.set_width_hook, prev)

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)

        return sc, App(), tr

    def test_the_list_opens_in_a_panel(self):
        from yvsai.commands.agents import cmd_agents

        sc, app, tr = self.team()
        cmd_agents(app, "list")
        self.assertIsNotNone(sc._aside)
        self.assertEqual(tr.lines, [], "it wrote into the conversation")

    def test_state_is_a_shape(self):
        from yvsai.commands.agents import cmd_agents

        sc, app, _tr = self.team()
        cmd_agents(app, "list")
        row = next(ln for ln in sc._aside["lines"] if self.done.id in ln)
        self.assertIn("⧫", row)

    def test_enter_opens_that_agent(self):
        from yvsai.commands.agents import cmd_agents

        sc, app, tr = self.team()
        cmd_agents(app, "list")
        i = next(
            i for i, ln in enumerate(sc._aside["lines"]) if self.done.id in ln
        )
        sc._aside["sel"] = i
        sc._aside_pick()
        self.assertIn(self.done.id, sc._aside["title"])
        self.assertIn("goal", "\n".join(sc._aside["lines"]))
        self.assertEqual(tr.lines, [], "the detail went to the transcript")

    def test_the_list_is_offered_beside_the_actions(self):
        import yvsai.commands as C

        C.load()
        cmd = C.get("agents")
        rows = [i.value for i in cmd.choices(None)]
        self.assertIn("list", rows)
        self.assertIn("kill", rows)
        self.assertIn("clear", rows)
        self.assertNotIn("list", cmd.tabs)

    def test_bare_is_the_board_not_this_panel(self):
        from yvsai.commands.agents import cmd_agents

        sc, app, tr = self.team()
        cmd_agents(app, "")
        self.assertIsNone(sc._aside)
        self.assertTrue(sc.slots["over"])
        self.assertEqual(tr.lines, [], "it wrote into the conversation")


class ConfigIsTwoQuestions(PanelCase):
    """ "Where is my database" and "why did that run without a prompt"."""

    def config(self):
        import os
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tr = Transcript()
        sc = Screen(
            theme.get(theme.DEFAULT), str(_P(tempfile.mkdtemp()) / "h"), tr
        )
        sc.width = lambda: 86
        prev = render._width_hook
        render.set_width_hook(lambda: 86)
        self.addCleanup(render.set_width_hook, prev)

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)
            settings: dict = {}
            # Bare /config is a dialog on a terminal now; the two
            # views stay the panel a phone's /config gets, which is
            # what these pin.
            _no_dialog = True

        from yvsai.commands.config import cmd_config

        cmd_config(App(), "")
        return sc, tr

    def test_the_views(self):
        sc, tr = self.config()
        self.assertEqual(
            [tab[0] for tab in sc._aside["tabs"]], ["storage", "permissions"]
        )
        self.assertEqual(tr.lines, [])

    def test_neither_view_can_act(self):
        # The property, not an accident of the current rows.
        sc, _tr = self.config()
        for tab in sc._aside["tabs"]:
            self.assertEqual(len(tab), 2, f"{tab[0]} carries an action")

    def test_the_label_column_leaves_a_gap(self):
        # "mcp servers" is exactly eleven characters, and a fixed :<11
        # left none: the row read "mcp serversmcp.json".
        sc, _tr = self.config()
        rows = [
            ln
            for ln in sc._aside["tabs"][0][1]
            if ln.lstrip().startswith(("•", "◦"))
        ]
        self.assertTrue(rows)
        for ln in rows:
            body = ln.lstrip()[2:]
            self.assertRegex(body, r"\S.*\s{2,}\S", ln)


class ModelIsWhereYouPick(PanelCase):
    """What can answer you: on this machine, or over the wire."""

    def panel(self):
        import json
        import os
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        home = tempfile.mkdtemp()
        os.environ["YVSAI_HOME"] = home
        _P(home, "providers.json").write_text(
            json.dumps(
                {
                    "_active": "entrim",
                    "entrim": {
                        "base_url": "https://x/v1",
                        "model": "deepseek-v4",
                        "models": ["deepseek-v4", "qwen3-35b"],
                    },
                }
            )
        )
        from yvsai.backend import providers as prov

        prov.providers.load()
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tr = Transcript()
        sc = Screen(
            theme.get(theme.DEFAULT), str(_P(tempfile.mkdtemp()) / "h"), tr
        )
        sc.width = lambda: 86
        prev = render._width_hook
        render.set_width_hook(lambda: 86)
        self.addCleanup(render.set_width_hook, prev)

        class Model:
            def __init__(self, name, gb):
                self.name, self.size_gb, self.profile = name, gb, {}

        models = [Model("small-Q6_K", 2.2), Model("big-A3B", 21.0)]
        self.loaded = []

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)
            # Bare opens the command's dialog on a terminal
            # (test_command_dialogs); the panel is what it shows
            # where no dialog may open, a line from the phone.
            _no_dialog = True

            def __init__(self):
                self.models = models
                self.model = models[1]

            def load(self_, m):
                self.loaded.append(m.name)

        from yvsai.commands.model import cmd_model

        app = App()
        cmd_model(app, "")
        return sc, app, tr

    def test_the_views(self):
        sc, _app, tr = self.panel()
        self.assertEqual(
            [tab[0] for tab in sc._aside["tabs"]], ["local", "hosted"]
        )
        self.assertEqual(tr.lines, [], "it wrote into the conversation")

    def test_the_loaded_one_is_marked_by_a_shape(self):
        sc, _app, _tr = self.panel()
        rows = sc._aside["tabs"][0][1]
        self.assertTrue(any("⧫" in r and "big-A3B" in r for r in rows))

    def test_enter_sends_the_line_you_could_have_typed(self):
        """Through on_submit, like /jobs."""
        sc, _app, _tr = self.panel()
        sent: list[str] = []
        sc.on_submit = sent.append
        i = next(
            i for i, ln in enumerate(sc._aside["lines"]) if "small-Q6_K" in ln
        )
        sc._aside["sel"] = i
        sc._aside_pick()
        self.assertEqual(sent, ["/model 0"])
        self.assertEqual(self.loaded, [], "loaded on the render thread")

    def test_without_a_submit_path_it_still_acts(self):
        # A headless caller, or a test that built a bare Screen: the
        # command runs directly rather than being dropped.
        sc, _app, _tr = self.panel()
        i = next(
            i for i, ln in enumerate(sc._aside["lines"]) if "small-Q6_K" in ln
        )
        sc._aside["sel"] = i
        sc._aside_pick()
        self.assertEqual(self.loaded, ["small-Q6_K"])

    def test_a_provider_heading_is_not_selectable(self):
        # The row that names an endpoint is a heading, not a model. It
        # must not fall through to the one below it.
        sc, _app, _tr = self.panel()
        sc._aside_tab(1)
        i = next(
            i
            for i, ln in enumerate(sc._aside["lines"])
            if ln.strip().startswith("entrim (active)")
        )
        sc._aside["sel"] = i
        sc._aside_pick()
        self.assertEqual(self.loaded, [])


class SomePanelsMustNotAct(unittest.TestCase):
    """Enter is one keystroke."""

    CASES = {
        "sudoq": "cmd_sudo",
        "tools": "cmd_perms",
        "session": "cmd_rewind",
        "deferred": "cmd_deferred",
    }

    def body(self, module, fn):
        import importlib
        import inspect

        mod = importlib.import_module(f"yvsai.commands.{module}")
        return inspect.getsource(getattr(mod, fn))

    def test_none_of_them_passes_a_pick(self):
        for module, fn in self.CASES.items():
            with self.subTest(command=fn):
                src = self.body(module, fn)
                self.assertIn("show_panel", src, f"{fn} has no panel")
                self.assertNotIn("pick=", src)

    def test_they_say_how_to_act_instead(self):
        # A panel that cannot act has to name the command that can, or
        # the distance is just a dead end.
        for module, fn in self.CASES.items():
            with self.subTest(command=fn):
                self.assertIn("/", self.body(module, fn))


class SkinPreviewsTheWholeScreen(unittest.TestCase):
    """The one list whose content is colour."""

    def source(self):
        import inspect

        from yvsai.commands import system

        return inspect.getsource(system._picker)

    def test_the_picker_previews_as_the_highlight_moves(self):
        src = self.source()
        self.assertIn("on_move=move", src)
        self.assertIn("on_close=close", src)

    def test_without_a_screen_each_row_is_in_its_own_colours(self):
        src = self.source()
        self.assertIn("th.accent", src)
        self.assertIn("th.muted", src)


class RowsMapBackToWhatTheyName(PanelCase):
    """A provider takes two rows, or three if it has routing configured."""

    def panel(self):
        import json
        import os
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        home = tempfile.mkdtemp()
        os.environ["YVSAI_HOME"] = home
        _P(home, "providers.json").write_text(
            json.dumps(
                {
                    "_active": "groq",
                    "entrim": {
                        "base_url": "https://x/v1",
                        "model": "deepseek-v4",
                        "extra_body": {"provider": {"sort": "price"}},
                    },
                    "groq": {"base_url": "https://g/openai/v1"},
                }
            )
        )
        from yvsai.app import Repl
        from yvsai.backend import providers as prov
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        prov.providers.load()
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tr = Transcript()
        sc = Screen(
            theme.get(theme.DEFAULT), str(_P(tempfile.mkdtemp()) / "h"), tr
        )
        sc.width = lambda: 86
        prev = render._width_hook
        render.set_width_hook(lambda: 86)
        self.addCleanup(render.set_width_hook, prev)

        r = Repl.__new__(Repl)
        r.screen = sc
        r.theme = theme.get(theme.DEFAULT)
        # `/provider` is a module function in yvsai.commands.model now,
        # not a Repl method, and its own "use" branch calls that global
        from yvsai.commands import model as model_cmds

        self.switched = []
        real = model_cmds.cmd_provider
        self.addCleanup(setattr, model_cmds, "cmd_provider", real)
        model_cmds.cmd_provider = lambda a, arg="": (
            self.switched.append(arg)
            if arg.startswith("use ")
            else real(a, arg)
        )
        model_cmds.cmd_provider(r, "list")
        return sc, tr

    def test_it_is_a_panel(self):
        sc, tr = self.panel()
        self.assertIsNotNone(sc._aside)
        self.assertEqual(tr.lines, [])

    def test_the_active_one_is_marked_by_a_shape(self):
        sc, _tr = self.panel()
        row = next(ln for ln in sc._aside["lines"] if "groq" in ln)
        self.assertIn("⧫", row)

    def test_every_row_of_a_provider_picks_that_provider(self):
        # Derived from the rows, not from an assumed order
        sc, _tr = self.panel()
        lines = sc._aside["lines"]
        # By SHAPE, not by name. A provider row is indented two and may
        # carry the active mark; its detail rows are indented six.
        current = None
        for i, ln in enumerate(lines):
            indent = len(ln) - len(ln.lstrip())
            if ln.strip() and indent <= 4 and "secrets:" not in ln:
                current = ln.lstrip().lstrip("⧫ ").split()[0]
            if not ln.strip() or "secrets:" in ln:
                continue
            self.switched.clear()
            sc._aside["sel"] = i
            sc._aside["pick"](i)
            self.assertEqual(len(self.switched), 1, f"row {i}: {ln!r}")
            self.assertEqual(
                self.switched[0], f"use {current}", f"row {i}: {ln!r}"
            )

    def test_the_trailer_picks_nothing(self):
        sc, _tr = self.panel()
        lines = sc._aside["lines"]
        i = next(i for i, ln in enumerate(lines) if "secrets:" in ln)
        self.switched.clear()
        sc._aside["pick"](i)
        self.assertEqual(self.switched, [])


class ClosingAPanel(PanelCase):
    """close_aside dismisses the panel."""

    def test_a_matching_title_closes_it(self):
        sc = self.screen()
        sc.show_aside("telegram · scan to pair", "qr\nhere", wrap=False)
        self.assertIsNotNone(sc._aside)
        sc.close_aside("telegram · scan to pair")
        self.assertIsNone(sc._aside)

    def test_a_wrong_title_leaves_it_alone(self):
        sc = self.screen()
        sc.show_aside("jobs", "x", wrap=False)
        sc.close_aside("telegram · scan to pair")
        self.assertIsNotNone(sc._aside)

    def test_no_prefix_closes_whatever_is_open(self):
        sc = self.screen()
        sc.show_aside("anything", "x")
        sc.close_aside()
        self.assertIsNone(sc._aside)


class TheSwitchRowIsReal(TheRowIsTheControl):
    """The second row read `⏻ MCP is on · enter turns it off` and bound Enter
    to `_mode(app, ["off"])`."""

    def test_enter_on_the_switch_does_not_error(self):
        import io

        from yvsai.commands.mcp import cmd_mcp
        from yvsai.ui import render

        sc, app, manager = self.app_with(self.ONE)
        cmd_mcp(app, "")
        i = next(i for i, ln in enumerate(sc._aside["lines"]) if "⏻" in ln)
        sc._aside["sel"] = i
        buf = io.StringIO()
        prev = render._sink
        render.set_sink(buf)
        try:
            sc._aside_pick()
        finally:
            render.set_sink(prev)
        self.assertNotIn("mode must be", buf.getvalue())
        self.assertNotIn("✗", buf.getvalue())
        self.assertIsNotNone(sc._aside)

    def test_the_row_says_what_it_switches(self):
        from yvsai.commands.mcp import cmd_mcp

        sc, app, _m = self.app_with(self.ONE)
        cmd_mcp(app, "")
        row = next(ln for ln in sc._aside["lines"] if "⏻" in ln)
        self.assertIn("connected", row)
        self.assertNotIn("MCP is on", row)

"""The first-start onboarding: one dialog of four steps."""

from __future__ import annotations

import contextlib

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests import sandbox_home
from tests.dialog_rig import Rig, press, wait_for
from yvsai.commands import model as model_cmd
from yvsai.commands import setup as SU
from yvsai.commands import telemetry as tcmd
from yvsai.core import cliproxy
from yvsai.core import deps as DEPS
from yvsai.core import telemetry
from yvsai.core.report import consent
from yvsai.ui import dialog as D
from yvsai.ui import theme

GIT = DEPS.Need(
    "git",
    "project scope, and the worktree, branch and review skills",
    probes=("git",),
    packages=("git",),
)
NODE = DEPS.Need(
    "node",
    "the MCP servers started with npx",
    probes=("npx",),
    packages=("nodejs", "npm"),
)
LINGER = DEPS.Need(
    "linger",
    "a timer from /cron export fires while you are logged out",
    kind=DEPS.SYS,
    note="loginctl enable-linger $USER",
)


class _App:
    """What the flow reads off the terminal: its screen, its settings, the
    model in use, and the two seams that put work on the loop."""

    def __init__(self, screen):
        self.t = theme.get(theme.DEFAULT)
        self.screen = screen
        self.settings = {"telemetry": "all"}
        self.remote = None
        self.model = None
        self.models = []
        self.lines: list[str] = []
        self._worker = None

    def cmd(self, line):
        self.lines.append(line)
        return True

    def _schedule(self, fn):
        fn()


class _Flow(Rig):
    COLS, ROWS = 100, 34
    MISSING: tuple = (GIT, NODE, LINGER)
    # Whether a `/set telemetry` line takes: a ConfigChange hook can refuse
    # one, and then the level the user chose is not in force.
    TAKES = True

    def setUp(self):
        super().setUp()
        home = Path(tempfile.mkdtemp(prefix="yvsai-onboard-"))
        self.addCleanup(shutil.rmtree, home, True)
        sandbox_home(self, home)
        for target, name, value in (
            (DEPS, "missing", lambda *a, **k: list(self.MISSING)),
            # No terminal's reader here: the level is the
            # setting's.
            (telemetry, "level", lambda: None),
            (SU, "_offer_memory", lambda app: None),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.app = _App(self.sc)

        def run(line):
            self.sent.append(line)
            if self.TAKES and line.startswith("/set telemetry "):
                self.app.settings["telemetry"] = line.split()[-1]

        self.sc.on_submit = run

    def open(self):
        SU.cmd_setup(self.app, "")
        return self.grid()

    def text(self) -> str:
        return "\n".join(self.grid())

    def top(self) -> str:
        return self.row_with(self.grid(), "┌╴")

    def later(self):
        self.open()
        press(self.sc, "down", "down", "down", "enter")

    def sharing(self):
        self.later()
        press(self.sc, "enter")

    def ready(self, downs: int = 1):
        self.sharing()
        press(self.sc, *(["down"] * downs), "enter")


class TheFirstStep(_Flow):
    def test_it_asks_how_yvsai_reaches_a_model(self):
        rows = self.open()
        top = self.top()
        self.assertIn("Setup", top)
        self.assertIn("step 1 of 4", top)
        self.assertIn("reach a model", top)
        at = [
            rows.index(self.row_with(rows, w))
            for w in ("Subscription", "API key", "Local model", "Later")
        ]
        self.assertEqual(at, sorted(at))
        self.assertIn("❯ Subscription", "\n".join(rows))
        self.assertTrue(self.sc.dialog.is_open)

    def test_api_key_sends_its_line_and_closes(self):
        self.open()
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/setup api"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_local_model_sends_its_line_and_closes(self):
        self.open()
        press(self.sc, "down", "down", "enter")
        self.assertEqual(self.sent, ["/setup local"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_subscription_opens_the_plans_and_esc_comes_back(self):
        self.open()
        press(self.sc, "enter")
        self.assertIn("Setup › Plan", self.top())
        grid = self.text()
        for a in cliproxy.ACCOUNTS:
            self.assertIn(a.label, grid)
        press(self.sc, "escape")
        self.assertIn("step 1 of 4", self.top())
        self.assertIn("❯ Subscription", self.text())
        self.assertEqual(self.sent, [])

    def test_a_plan_row_names_its_maker_and_says_the_rest_once(self):
        self.open()
        press(self.sc, "enter")
        rows = self.grid()
        chatgpt = self.row_with(rows, "ChatGPT ")
        self.assertIn("OpenAI", chatgpt)
        self.assertNotIn("Signs in", chatgpt)
        self.assertEqual(sum("Signs in" in r for r in rows), 1)

    def test_a_plan_is_signed_in_through_the_setup_line(self):
        self.open()
        press(self.sc, "enter", "enter")
        first = cliproxy.ACCOUNTS[0].word
        self.assertEqual(self.sent, [f"/setup subscription {first}"])
        self.assertFalse(self.sc.dialog.is_open)


class WithNoDialog(unittest.TestCase):
    """A child, `-p` and the phone have no dialog to open: the bare form asks
    on the cards as it always did (`run`)."""

    def test_no_screen_dialog_runs_the_cards(self):
        ran = []
        app = NS(screen=NS(), settings={}, t=None)
        with mock.patch.object(SU, "run", lambda a: ran.append(a) or False):
            SU.cmd_setup(app, "")
        self.assertEqual(ran, [app])

    def test_from_the_phone_the_cards_ask(self):
        ran = []
        app = NS(
            screen=NS(dialog=NS(open=lambda spec: ran.append("opened"))),
            settings={},
            t=None,
            _no_dialog=True,
        )
        with mock.patch.object(SU, "run", lambda a: ran.append("cards")):
            SU.cmd_setup(app, "")
        self.assertEqual(ran, ["cards"])


class TheHelpersStep(_Flow):
    def test_later_moves_on_to_what_is_missing(self):
        self.later()
        top = self.top()
        self.assertIn("Setup › Helpers", top)
        self.assertIn("step 2 of 4", top)
        git = self.row_with(self.grid(), "Install git")
        self.assertIn("project scope", git)
        self.row_with(self.grid(), "Install node")
        self.assertIn("by hand", self.row_with(self.grid(), "linger"))
        # Enter by habit moves on; it never installs.
        self.assertIn("❯ Continue", self.text())

    def test_continue_says_its_sentence_once(self):
        self.later()
        rows = self.grid()
        self.assertEqual(
            sum("shares with its developer" in r for r in rows), 1
        )
        self.assertIn("what is shared", self.row_with(rows, "❯ Continue"))

    def test_a_need_is_said_as_what_it_is_for(self):
        self.later()
        press(self.sc, "up")
        text = self.text()
        self.assertNotIn("Without it", text)
        self.assertIn(
            "what it is for: a timer from /cron export", text.lower()
        )

    def test_install_sends_the_deps_line_and_stays(self):
        self.later()
        press(self.sc, "up", "up", "up", "enter")
        self.assertEqual(self.sent, ["/deps install git"])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertIn("Setup › Helpers", self.top())

    def test_a_need_set_by_hand_sends_nothing(self):
        self.later()
        press(self.sc, "up", "enter")
        self.assertEqual(self.sent, [])
        self.assertIn("Setup › Helpers", self.top())

    def test_esc_goes_back_to_the_first_step(self):
        self.later()
        press(self.sc, "escape")
        self.assertIn("step 1 of 4", self.top())
        self.assertIn("❯ Later", self.text())


class NothingMissing(_Flow):
    MISSING = ()

    def test_it_says_so_and_moves_on(self):
        self.later()
        self.assertIn("Nothing is missing", self.text())
        self.assertIn("❯ Continue", self.text())
        press(self.sc, "enter")
        self.assertIn("› Sharing╶", self.top())


class TheSharingStep(_Flow):
    def test_the_levels_in_the_notices_own_words(self):
        self.sharing()
        top = self.top()
        self.assertIn("› Sharing╶", top)
        self.assertIn("step 3 of 4", top)
        labels = [o.label for o in tcmd.notice_question().options]
        self.assertEqual(
            labels, ["Keep it on", "Failures only", "Turn it off"]
        )
        for label in labels:
            self.row_with(self.grid(), label)
        # The level in force carries the check.
        self.assertIn("✓", self.row_with(self.grid(), "Keep it on"))
        self.assertNotIn("✓", self.row_with(self.grid(), "Turn it off"))

    def test_it_says_what_is_never_sent(self):
        self.sharing()
        self.assertIn("a prompt, an answer, a file name", self.text())

    def test_nothing_is_sent_by_looking(self):
        self.sharing()
        self.assertEqual(self.sent, [])
        self.assertFalse(consent.shown())


class TheReadyStep(_Flow):
    def test_a_level_moves_on_to_ready(self):
        self.ready(downs=1)
        top = self.top()
        self.assertIn("Setup › Helpers › Sharing › Ready╶", top)
        self.assertIn("step 4 of 4", top)
        grid = self.text()
        self.assertIn("failures only", grid)
        self.assertIn("/help", grid)
        self.assertIn("none yet", grid)
        self.assertEqual(self.sent, [])

    def test_done_says_its_sentence_once(self):
        self.ready()
        rows = self.grid()
        self.assertEqual(sum("Esc goes back a step" in r for r in rows), 1)
        self.assertIn("close the setup", self.row_with(rows, "❯ Done"))

    def test_a_model_already_in_use_is_not_called_unset(self):
        self.app.model = NS(name="qwen3-8b-q4")
        self.ready()
        self.assertIn("as before", self.row_with(self.grid(), "Reached by"))

    def test_nothing_reached_says_so(self):
        self.ready()
        self.assertIn("nothing yet", self.row_with(self.grid(), "Reached by"))

    def test_esc_goes_back_with_the_choice_kept(self):
        self.ready(downs=2)
        press(self.sc, "escape")
        self.assertIn("› Sharing╶", self.top())
        self.assertIn("❯ Turn it off", self.text())
        self.assertIn("✓", self.row_with(self.grid(), "Turn it off"))
        self.assertNotIn("✓", self.row_with(self.grid(), "Keep it on"))

    def test_done_sends_the_level_and_closes(self):
        self.ready(downs=1)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/set telemetry failures"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_done_marks_the_notice_shown_once_the_level_is_in_force(self):
        self.ready(downs=2)
        press(self.sc, "enter")
        self.assertEqual(self.app.settings["telemetry"], "off")
        self.assertTrue(consent.shown())

    def test_the_model_in_use_is_named(self):
        self.app.model = NS(name="qwen3-8b-q4")
        self.ready()
        self.assertIn("qwen3-8b-q4", self.text())


class LevelRefused(_Flow):
    TAKES = False

    def test_a_level_that_did_not_take_asks_again(self):
        with mock.patch.object(tcmd, "wanted", lambda *a, **k: True):
            self.ready(downs=2)
            press(self.sc, "enter")
        self.assertEqual(
            self.sent, ["/set telemetry off", "/telemetry notice"]
        )
        self.assertFalse(consent.shown())


class LeavingEarly(_Flow):
    def test_before_sharing_the_notice_card_is_put_up(self):
        with mock.patch.object(tcmd, "wanted", lambda *a, **k: True):
            self.open()
            press(self.sc, "escape")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.sent, ["/telemetry notice"])
        self.assertFalse(consent.shown())

    def test_before_sharing_and_not_owed_nothing_is_put_up(self):
        with mock.patch.object(tcmd, "wanted", lambda *a, **k: False):
            self.open()
            press(self.sc, "escape")
        self.assertEqual(self.sent, [])

    def test_after_sharing_was_shown_it_is_marked_shown(self):
        self.sharing()
        press(self.sc, "escape", "escape", "escape")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertTrue(consent.shown())
        self.assertEqual(self.sent, [])
        self.assertEqual(self.app.settings["telemetry"], "all")

    def test_a_level_chosen_and_left_is_still_put_in_force(self):
        self.ready(downs=2)
        press(self.sc, "escape", "escape", "escape", "escape")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.sent, ["/set telemetry off"])
        self.assertEqual(self.app.settings["telemetry"], "off")
        self.assertTrue(consent.shown())


class APathAndBack(_Flow):
    """A path runs on the worker with the dialog closed and the flow comes back
    where it should."""

    @contextlib.contextmanager
    def cards(self, reached: bool):
        """The API path as its cards run it: the list says it could not open,
        as on the phone, and the cards answer `reached`."""
        from yvsai.commands import provider_pick

        with (
            mock.patch.object(
                provider_pick, "open_list", lambda app, after=None: False
            ),
            mock.patch.object(SU, "_api_key", lambda app: reached),
        ):
            yield

    def test_a_path_that_reached_a_model_comes_back_at_the_helpers(self):
        self.open()
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/setup api"])
        with self.cards(True):
            SU.cmd_setup(self.app, "api")
        self.assertTrue(self.sc.dialog.is_open)
        self.assertIn("Setup › Helpers", self.top())
        press(self.sc, "escape")
        self.assertIn("step 1 of 4", self.top())
        self.assertIn("✓", self.row_with(self.grid(), "API key"))

    def test_a_path_left_comes_back_at_the_first_step(self):
        self.open()
        press(self.sc, "down", "enter")
        with self.cards(False):
            SU.cmd_setup(self.app, "api")
        self.assertIn("step 1 of 4", self.top())
        self.assertIn("❯ API key", self.text())
        self.assertNotIn("✓", self.row_with(self.grid(), "API key"))

    def test_typed_alone_it_runs_the_path_and_goes_on(self):
        with mock.patch.object(SU, "_local", lambda app: True):
            SU.cmd_setup(self.app, "local")
        self.assertIn("Setup › Helpers", self.top())

    def test_a_plan_signs_that_plan_in(self):
        logged = []
        with mock.patch.object(
            model_cmd,
            "_sub_login",
            lambda app, rest: logged.append(rest) or True,
        ):
            SU.cmd_setup(self.app, "subscription claude")
        self.assertEqual(logged, [["claude"]])
        self.assertIn("Setup › Helpers", self.top())

    def test_the_memory_model_is_offered_after_a_path_that_worked(self):
        offered = []
        with (
            mock.patch.object(SU, "_offer_memory", offered.append),
            mock.patch.object(SU, "_local", lambda app: True),
        ):
            SU.cmd_setup(self.app, "local")
        self.assertEqual(offered, [self.app])

    def test_not_after_one_that_did_not(self):
        offered = []
        with (
            mock.patch.object(SU, "_offer_memory", offered.append),
            mock.patch.object(SU, "_local", lambda app: False),
        ):
            SU.cmd_setup(self.app, "local")
        self.assertEqual(offered, [])

    def test_the_flow_finishes_only_once_the_path_is_back(self):
        # The row closes the dialog and the path is still to run: that
        # close is not the flow's end, so no notice card goes up over
        # the path's own cards.
        with mock.patch.object(tcmd, "wanted", lambda *a, **k: True):
            self.open()
            press(self.sc, "down", "enter")
            self.assertEqual(self.sent, ["/setup api"])
            with mock.patch.object(SU, "_api_key", lambda app: True):
                SU.cmd_setup(self.app, "api")
        self.assertEqual(self.sent, ["/setup api"])
        self.assertTrue(self.sc.dialog.is_open)


class ThePathWaitsForTheClose(unittest.TestCase):
    """A row that closes the dialog sends its line first, so the path's worker
    is running before the close's hand-back of the keyboard has run on the
    loop."""

    class Loop:
        def __init__(self):
            self.queued = []
            self.lock = threading.Lock()

        def call_soon_threadsafe(self, fn):
            with self.lock:
                self.queued.append(fn)

        call_soon = call_soon_threadsafe

        def drain(self):
            while True:
                with self.lock:
                    if not self.queued:
                        return
                    fn = self.queued.pop(0)
                fn()

    def test_the_path_starts_after_the_loop_has_caught_up(self):
        loop = self.Loop()
        restored = []
        loop.call_soon_threadsafe(lambda: restored.append("composer"))
        seen = []
        app = NS(
            t=None,
            screen=NS(app=NS(loop=loop)),
            settings={},
            _no_dialog=True,
        )

        def local(_app):
            seen.append(list(restored))
            return False

        with (
            mock.patch.object(SU, "_local", local),
            mock.patch.object(SU, "_offer_memory", lambda a: None),
        ):
            t = threading.Thread(target=lambda: SU.cmd_setup(app, "local"))
            t.start()
            time.sleep(0.2)
            self.assertEqual(seen, [], "the path ran before the loop did")
            loop.drain()
            time.sleep(0.05)
            loop.drain()
            t.join(2)
        self.assertEqual(seen, [["composer"]])

    def test_the_flow_is_away_until_the_close_has_run(self):
        loop = self.Loop()
        flow = SU.Flow(level="all")
        flow.leave("local")
        app = NS(
            t=None,
            screen=NS(app=NS(loop=loop)),
            settings={},
            _no_dialog=True,
            _setup_flow=flow,
        )
        with (
            mock.patch.object(SU, "_local", lambda a: False),
            mock.patch.object(SU, "_offer_memory", lambda a: None),
        ):
            t = threading.Thread(target=lambda: SU.cmd_setup(app, "local"))
            t.start()
            time.sleep(0.2)
            self.assertEqual(flow.away, "local")
            loop.drain()
            time.sleep(0.05)
            loop.drain()
            t.join(2)
        self.assertEqual(flow.away, "")


class FromThePhone(_Flow):
    def test_a_path_runs_and_opens_nothing(self):
        self.app._no_dialog = True
        with mock.patch.object(SU, "_local", lambda app: True):
            SU.cmd_setup(self.app, "local")
        self.assertFalse(self.sc.dialog.is_open)


class WhenTheProviderListIsThere(_Flow):
    """The twenty-provider list (`commands/provider_pick`, another worker's) is
    called, and the cards stand in only where no dialog can open."""

    def setUp(self):
        super().setUp()
        self.afters = []
        from yvsai.commands import provider_pick

        def open_list(app, *, after=None):
            self.afters.append(after)
            app.screen.dialog.open(D.Spec("Providers", [("", [])]))
            return True

        p = mock.patch.object(provider_pick, "open_list", open_list)
        p.start()
        self.addCleanup(p.stop)
        cards = mock.patch.object(
            SU, "_api_key", lambda app: self.fail("the cards were asked")
        )
        cards.start()
        self.addCleanup(cards.stop)

    def test_it_opens_the_list_not_the_cards(self):
        SU.cmd_setup(self.app, "api")
        self.assertEqual(self.sc.dialog.spec.title, "Providers")
        self.assertEqual(len(self.afters), 1)

    def test_a_key_that_works_comes_back_at_the_helpers(self):
        SU.cmd_setup(self.app, "api")
        self.afters[0](self.app, "deepseek")
        self.sc.dialog.close()
        self.assertTrue(wait_for(lambda: "Helpers" in self.top_or("")))

    def test_closed_before_the_after_still_lands_at_the_helpers(self):
        SU.cmd_setup(self.app, "api")
        self.sc.dialog.close()
        self.assertTrue(wait_for(lambda: "step 1 of 4" in self.top_or("")))
        self.afters[0](self.app, "deepseek")
        self.assertTrue(wait_for(lambda: "Helpers" in self.top_or("")))

    def test_left_without_a_key_comes_back_at_the_first_step(self):
        SU.cmd_setup(self.app, "api")
        self.sc.dialog.close()
        self.assertTrue(wait_for(lambda: "step 1 of 4" in self.top_or("")))
        self.assertIn("❯ API key", self.text())

    def top_or(self, default: str) -> str:
        for r in self.grid():
            if "┌╴" in r:
                return r
        return default


class TheNoticeAtAStart(unittest.TestCase):
    """`Repl._notice_when_free` leaves the notice to a setup flow that is open:
    the flow's third step is the notice, and the flow puts the card up itself
    where it closes before that step."""

    def stub(self, flow):
        from yvsai.app import Repl

        stub = NS(sent=[], _worker=None, _schedule=lambda fn: fn())
        stub._submit = lambda text, **kw: stub.sent.append(text)
        stub._setup_flow = flow
        Repl._notice_when_free(stub)
        return stub

    def test_an_open_flow_owns_the_notice(self):
        self.assertEqual(self.stub(SU.Flow()).sent, [])

    def test_a_finished_flow_does_not(self):
        flow = SU.Flow()
        flow.over = True
        self.assertEqual(self.stub(flow).sent, ["/telemetry notice"])

    def test_no_flow_is_today(self):
        self.assertEqual(self.stub(None).sent, ["/telemetry notice"])


class TheCommand(unittest.TestCase):
    def test_its_bare_form_opens_a_dialog(self):
        from yvsai import commands as C

        C.load()
        cmd = C.get("setup")
        self.assertTrue(cmd.dialog)
        self.assertTrue(C.opens_dialog("/setup"))
        self.assertFalse(C.opens_dialog("/setup api"))
        for verb in ("subscription", "api", "local"):
            self.assertIn(verb, cmd.verbs)


class ItFits(_Flow):
    def check(self, name):
        rows = self.grid()
        text = "\n".join(rows)
        self.assertNotIn("too small", text, f"{name}\n{text}")
        for r in rows:
            if r.startswith("│"):
                self.assertEqual(r.rstrip()[-1], "│", f"{name}: {r}")

    def walk(self):
        self.open()
        self.check("step 1")
        press(self.sc, "enter")
        self.check("plan")
        press(self.sc, "escape", "down", "down", "down", "enter")
        self.check("helpers")
        press(self.sc, "enter")
        self.check("sharing")
        press(self.sc, "enter")
        self.check("ready")

    def test_at_eighty_by_twenty_four(self):
        self.cols, self.rows = 80, 24
        self.walk()

    def test_at_a_hundred_and_twenty(self):
        self.cols, self.rows = 120, 34
        self.walk()

    def test_at_sixty_by_fourteen(self):
        self.cols, self.rows = 60, 14
        self.walk()


if __name__ == "__main__":
    unittest.main()

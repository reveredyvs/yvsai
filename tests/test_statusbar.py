"""The one line at the bottom."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _text(fragments) -> str:
    return "".join(text for _style, text in fragments)


class WhatItShows(unittest.TestCase):
    def _bar(self, **over):
        from yvsai.core.harness import status_fields

        kw = dict(
            model="deepseek:deepseek-v4-flash",
            ctx_label="1M",
            ctx_pct=3,
            temp_c=75.0,
            jobs=[],
            yolo=False,
            rag=False,
        )
        kw.update(over)
        return _text(status_fields(**kw))

    def test_the_model_is_there(self):
        self.assertIn("deepseek-v4-flash", self._bar())

    def test_the_window_and_the_usage_read_as_one_thing(self):
        """ "1M" and "ctx 3%" are the same fact twice, a separator apart."""
        self.assertIn("1M 3%", self._bar())

    def test_the_temperature_setting_is_gone(self):
        self.assertNotIn("t0.7", self._bar())

    def test_the_tool_count_is_gone(self):
        self.assertNotIn("tools", self._bar())

    def test_the_keyboard_hint_is_gone(self):
        self.assertNotIn("^P", self._bar())

    def test_the_cpu_temperature_stays(self):
        self.assertIn("75°C", self._bar())

    def test_yolo_still_shouts(self):
        self.assertIn("YOLO", self._bar(yolo=True))


class BackgroundJobsHaveRoom(unittest.TestCase):
    def _bar(self, jobs):
        from yvsai.core.harness import status_fields

        return _text(
            status_fields(
                model="m",
                ctx_label="1M",
                ctx_pct=1,
                temp_c=None,
                jobs=jobs,
                yolo=False,
                rag=False,
            )
        )

    def test_nothing_is_shown_when_nothing_runs(self):
        self.assertNotIn("job", self._bar([]).lower())

    def test_one_job_is_named_with_its_elapsed_time(self):
        self.assertIn("⏵ 1 job 45s", self._bar([("make build", 45.0)]))

    def test_several_show_the_count_and_the_oldest(self):
        """The oldest is the one worth watching; the rest are a count."""
        bar = self._bar([("make", 200.0), ("pytest", 12.0)])
        self.assertIn("2 jobs", bar)
        self.assertIn("3m", bar)

    def test_minutes_and_hours_are_readable(self):
        from yvsai.core.harness import human_elapsed

        self.assertEqual(human_elapsed(9), "9s")
        self.assertEqual(human_elapsed(75), "1m15s")
        self.assertEqual(human_elapsed(3700), "1h1m")

    def test_it_never_shows_a_bare_number_of_seconds_for_an_hour(self):
        from yvsai.core.harness import human_elapsed

        self.assertNotIn("3700", human_elapsed(3700))


class ItNeverOverflowsTheTerminal(unittest.TestCase):
    """The bottom line filled the terminal exactly, to the last cell."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        # A bare Screen has status = lambda: [], so the left side is
        # empty and the boundary is never reached. The real content is
        # what overflows.
        from yvsai.core.harness import status_fields

        self.screen.status = lambda: status_fields(
            model="Entrim:a-provider/a-model-name",
            ctx_label="1M",
            ctx_pct=23,
            temp_c=93.0,
            jobs=[],
            yolo=True,
            rag=False,
        )

    def width_at(self, cols: int) -> int:
        from yvsai.ui.render import visible_len

        self.screen.width = lambda c=cols: c
        return sum(visible_len(t) for _c, t in self.screen._status_line())

    def left_width(self) -> int:
        from yvsai.ui.render import visible_len

        return sum(visible_len(t) for _c, t in self.screen.status())

    def test_it_never_writes_the_final_cell(self):
        # Below the left side's own width nothing here can help
        floor = self.left_width() + 1
        self.assertLess(floor, 141, "the sweep must cover real widths")
        for cols in range(floor, 141):
            with self.subTest(cols=cols):
                self.assertLessEqual(self.width_at(cols), cols - 1)

    def test_a_terminal_narrower_than_the_state_is_not_made_worse(self):
        # The known limitation, asserted rather than left to be
        # rediscovered: the keys all drop, and what is left is the
        # state alone.
        for cols in range(40, self.left_width() + 1):
            with self.subTest(cols=cols):
                self.assertLessEqual(self.width_at(cols), self.left_width())

    def test_no_key_is_shown_half_written(self):
        # The failure as reported: the footer read "? key", one column
        # short of "? keys".
        for cols in range(self.left_width() + 1, 141):
            with self.subTest(cols=cols):
                # Bound as a default, not captured: a bare
                # `lambda: cols` reads the loop variable at
                # call time (ruff B023).
                self.screen.width = lambda c=cols: c
                line = "".join(t for _c, t in self.screen._status_line())
                if "key" in line:
                    self.assertIn(
                        "keys", line, f"a key label was cut at {cols}"
                    )

    def test_a_key_is_still_shown_when_there_is_room(self):
        # The control. Dropping every key would satisfy the test above
        # and remove the only thing the right-hand side is for.
        self.screen.width = lambda: 140
        self.assertTrue(
            any("?" in t for _c, t in self.screen._status_line()),
            "the widest terminal should still advertise a key",
        )


if __name__ == "__main__":
    unittest.main()


class TheBootReadoutSaysSomethingElse(unittest.TestCase):
    def bits(self) -> list[str]:
        from yvsai.ui import status

        class _Model:
            name = "a-model"

        class _Stub:
            model = _Model()
            settings = {"temperature": 0.7}
            # `t = self.t` opens the method and is never read
            t = None

            def effective_ctx(self):
                return 1024 * 1024

        # Deterministic, so the assertion does not depend on how warm
        # the machine running the suite happens to be.
        prev = status.metrics.cpu_temp
        status.metrics.cpu_temp = lambda: 91.0
        self.addCleanup(setattr, status.metrics, "cpu_temp", prev)
        return status.status_bits(_Stub())

    def test_the_context_window_is_not_repeated(self):
        self.assertFalse(
            [b for b in self.bits() if b.startswith("ctx ")],
            "the status line already carries the window and its usage",
        )

    def test_the_cpu_temperature_is_not_repeated(self):
        self.assertFalse(
            [b for b in self.bits() if b.endswith("°C")],
            "the status line already carries heat, with a band and a mark",
        )

    def test_rag_is_not_repeated(self):
        self.assertNotIn("rag", self.bits())

    def test_it_keeps_what_the_status_line_lacks(self):
        # The control. Emptying status_bits() would satisfy all three
        # assertions above and delete facts nothing else on screen
        # says.
        joined = " ".join(self.bits())
        self.assertIn("temp 0.7", joined)
        self.assertIn("a-model", joined)


class WhereYouAre(unittest.TestCase):
    """The scope was nowhere on screen."""

    def bar(self, **over):
        from yvsai.core.harness import status_fields

        kw = dict(
            model="Entrim:deepseek-ai/DeepSeek-V4-Flash",
            ctx_label="1M",
            ctx_pct=23,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
            scope="yvsai·main",
        )
        kw.update(over)
        return _text(status_fields(**kw))

    def test_the_scope_is_shown(self):
        self.assertIn("yvsai·main", self.bar())

    def test_it_carries_the_house(self):
        self.assertIn("⌂", self.bar())

    def test_the_org_prefix_is_dropped(self):
        self.assertNotIn("deepseek-ai/", self.bar())

    def test_the_model_still_says_which_model(self):
        # The control. Trimming to the provider alone would satisfy the
        # test above and leave the field saying nothing.
        self.assertIn("V4-Flash", self.bar())

    def test_no_scope_draws_no_mark(self):
        # Absence is the signal, the same rule the heat band follows.
        self.assertNotIn("⌂", self.bar(scope=""))


class TheSlateSaysWhatYouAreTalkingTo(unittest.TestCase):
    """Model and mode moved into the composer's closing rule."""

    def label(self, **over):
        from yvsai.ui import status

        class _Model:
            name = "DeepSeek-V4-Flash"

        class _Stub:
            model = _Model()
            remote = None
            settings = {"think": "high"}

        stub = _Stub()
        for k, v in over.items():
            setattr(stub, k, v)
        prev = status.permissions.approvals.session_mode
        status.permissions.approvals.session_mode = over.pop("mode", "manual")
        self.addCleanup(
            setattr, status.permissions.approvals, "session_mode", prev
        )
        return status.slate_label(stub)

    def mode_frag(self, mode="manual", sandbox="workspace"):
        """(display, style): the mode peeled off for its own colour."""
        from yvsai.ui import status

        stub = type("S", (), {})()
        stub.settings = {"sandbox": sandbox}
        prev = status.permissions.approvals.session_mode
        status.permissions.approvals.session_mode = mode
        self.addCleanup(
            setattr, status.permissions.approvals, "session_mode", prev
        )
        return status.slate_mode(stub)

    def test_it_names_the_model(self):
        self.assertIn("DeepSeek-V4-Flash", self.label())

    def test_it_carries_the_effort(self):
        self.assertIn("(high)", self.label())

    def test_the_label_no_longer_carries_the_mode(self):
        # The mode moved to slate_mode() so the rule can colour it; the
        # label is model + effort and nothing else now.
        self.assertNotIn("anual", self.label(mode="manual").lower())

    def test_the_mode_is_capitalised(self):
        text, _ = self.mode_frag("manual")
        self.assertEqual(text, "Manual")
        text, _ = self.mode_frag("yolo")
        self.assertEqual(text, "Yolo")

    def test_yolo_with_no_fence_says_so(self):
        text, _ = self.mode_frag("yolo", sandbox="off")
        self.assertEqual(text, "Yolo · unfenced")
        # Manual asks before every command, so the fence is not news.
        text, _ = self.mode_frag("manual", sandbox="off")
        self.assertEqual(text, "Manual")

    def test_each_mode_carries_its_own_colour(self):
        # Manual calm, Yolo loud
        _, manual_style = self.mode_frag("manual")
        _, yolo_style = self.mode_frag("yolo")
        self.assertIn("manual", manual_style)
        self.assertIn("yolo", yolo_style)
        self.assertNotEqual(manual_style, yolo_style)

    def test_the_bar_no_longer_names_the_model(self):
        from yvsai.core.harness import status_fields

        bar = _text(
            status_fields(
                model="",
                ctx_label="1M",
                ctx_pct=23,
                temp_c=None,
                jobs=[],
                yolo=False,
                rag=False,
                scope="yvsai",
            )
        )
        self.assertNotIn("DeepSeek", bar)


class WhoYouAreWhenSomebodyElseIsHere(unittest.TestCase):
    """`alpha-polaris` on the bar, and only when it means something."""

    def bar(self, **over):
        from yvsai.core.harness import status_fields

        kw = dict(
            model="",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
            scope="yvsai",
            name="alpha-polaris",
        )
        kw.update(over)
        return _text(status_fields(**kw))

    def test_it_shows_the_name(self):
        self.assertIn("alpha-polaris", self.bar())

    def test_no_name_draws_no_mark(self):
        self.assertNotIn("⌾", self.bar(name=""))

    def test_it_is_beside_where_you_are_not_instead_of_it(self):
        """Who and where are two facts."""
        got = self.bar()
        self.assertIn("yvsai", got)
        self.assertIn("alpha-polaris", got)

    def test_it_drops_before_the_things_that_move(self):
        """The context and the heat change on their own and are why anybody
        looks down there."""
        from yvsai.core.harness import _DROP_ORDER

        self.assertLess(_DROP_ORDER.index("⌾"), _DROP_ORDER.index("°C"))

    def test_a_narrow_terminal_still_fits(self):
        from yvsai.core.harness import status_fields
        from yvsai.ui.render import visible_len

        for cols in (40, 60, 80, 120):
            with self.subTest(cols=cols):
                frags = status_fields(
                    model="",
                    ctx_label="1M",
                    ctx_pct=95,
                    temp_c=88.0,
                    jobs=[("make test", 12.0)],
                    yolo=True,
                    rag=True,
                    agents_running=3,
                    todos_open=4,
                    scope="yvsai·main",
                    name="alpha-polaris",
                    budget=cols,
                )
                width = sum(visible_len(t) for _c, t in frags)
                self.assertLessEqual(width, cols)

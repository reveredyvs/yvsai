"""A watch on a background job: woken by a line, by the clock, or by silence."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_jobs import JobCase  # noqa: E402


class WatchCase(JobCase):
    def setUp(self):
        super().setUp()
        self.j = self.jobs.start("sleep 30")
        self.now = 1000.0

    def say(self, text: str) -> None:
        with open(self.j.log, "a", encoding="utf-8") as f:
            f.write(text)

    def poll(self, after: float = 0.0):
        self.now += after
        return self.jobs.poll_watches(now=self.now)

    def watch(self, **kw):
        return self.jobs.set_watch(self.j.id, now=self.now, **kw)


class UntilALine(WatchCase):
    def test_nothing_fires_before_the_line(self):
        self.watch(until="listening on")
        self.say("starting\ncompiling\n")
        self.assertEqual(self.poll(2), [])

    def test_the_line_fires_once_and_names_what_matched(self):
        self.watch(until="listening on")
        self.say("starting\nListening on :8080\n")
        fired = self.poll(2)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0].job, self.j.id)
        self.assertIn("listening on", fired[0].reason)
        self.assertIn("Listening on :8080", fired[0].lines)

    def test_and_the_watch_ends_while_the_job_runs_on(self):
        self.watch(until="listening on")
        self.say("Listening on :8080\n")
        self.poll(2)
        self.assertIsNone(self.jobs.watch_of(self.j.id))
        self.say("Listening on :8081\n")
        self.assertEqual(self.poll(2), [])
        self.assertIsNone(self.jobs.get(self.j.id).finished)

    def test_a_line_already_written_counts(self):
        self.say("Listening on :8080\n")
        self.watch(until="listening on")
        self.assertEqual(len(self.poll(2)), 1)

    def test_any_of_the_alternatives(self):
        self.watch(until="FAILED|Traceback")
        self.say("ok\nTraceback (most recent call last):\n")
        fired = self.poll(2)
        self.assertEqual(len(fired), 1)
        self.assertIn("Traceback", fired[0].reason)

    def test_the_text_is_plain_and_never_a_pattern(self):
        self.watch(until="(a+)+$")
        self.say("a" * 40 + "!\n")
        self.assertEqual(self.poll(2), [])
        self.say("saw (a+)+$ here\n")
        self.assertEqual(len(self.poll(2)), 1)

    def test_half_a_line_waits_for_its_end(self):
        self.watch(until="ready")
        self.say("almost rea")
        self.assertEqual(self.poll(2), [])
        self.say("dy\n")
        self.assertEqual(len(self.poll(2)), 1)


class EachLine(WatchCase):
    def test_every_matching_line_and_a_burst_is_one_wake(self):
        self.watch(each="error")
        self.say("error: a\nfine\nERROR: b\n")
        self.assertEqual(self.poll(0.5), [], "still inside the batch")
        fired = self.poll(self.jobs.EACH_BATCH)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0].lines, ["error: a", "ERROR: b"])

    def test_it_goes_on_watching(self):
        self.watch(each="error")
        self.say("error: a\n")
        self.poll(0.1)
        self.poll(self.jobs.EACH_BATCH)
        self.say("error: c\n")
        self.poll(0.1)
        fired = self.poll(self.jobs.EACH_BATCH)
        self.assertEqual(fired[0].lines, ["error: c"])

    def test_only_lines_written_after_it_was_set(self):
        self.say("error: old\n")
        self.watch(each="error")
        self.poll(0.1)
        self.assertEqual(self.poll(self.jobs.EACH_BATCH), [])


class ByTheClock(WatchCase):
    def test_new_lines_are_told_when_the_interval_is_up(self):
        self.watch(every=30)
        self.say("one\ntwo\n")
        self.assertEqual(self.poll(10), [])
        fired = self.poll(21)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0].lines, ["one", "two"])

    def test_an_interval_with_nothing_new_wakes_nothing(self):
        self.watch(every=30)
        self.assertEqual(self.poll(31), [])
        self.assertEqual(self.poll(31), [])

    def test_each_line_is_told_once(self):
        self.watch(every=30)
        self.say("one\n")
        self.poll(31)
        self.say("two\n")
        self.assertEqual(self.poll(31)[0].lines, ["two"])

    def test_a_flood_is_cut_to_its_tail_and_says_how_much_was_left_out(self):
        self.watch(every=30)
        self.say("".join(f"line {i}\n" for i in range(500)))
        f = self.poll(31)[0]
        self.assertEqual(len(f.lines), self.jobs.WATCH_LINES)
        self.assertEqual(f.lines[-1], "line 499")
        self.assertEqual(f.skipped, 500 - self.jobs.WATCH_LINES)

    def test_a_long_line_is_cut(self):
        self.watch(every=30)
        self.say("x" * 5000 + "\n")
        f = self.poll(31)[0]
        self.assertLessEqual(len(f.lines[0]), self.jobs.WATCH_LINE_CHARS + 1)


class Silence(WatchCase):
    def test_a_running_job_that_went_quiet_is_told_once(self):
        self.watch(quiet=60)
        self.say("working\n")
        self.assertEqual(self.poll(5), [])
        fired = self.poll(61)
        self.assertEqual(len(fired), 1)
        self.assertIn("no output", fired[0].reason)
        self.assertEqual(self.poll(61), [], "told once per silence")

    def test_output_starts_the_count_again(self):
        self.watch(quiet=60)
        self.poll(61)
        self.say("alive\n")
        self.assertEqual(self.poll(5), [])
        self.assertEqual(len(self.poll(61)), 1)

    def test_beside_a_line_it_is_waiting_for(self):
        self.watch(until="ready", quiet=60)
        fired = self.poll(61)
        self.assertIn("no output", fired[0].reason)
        self.assertIsNotNone(self.jobs.watch_of(self.j.id))
        self.say("ready\n")
        self.assertIn("ready", self.poll(1)[0].reason)


class ItEnds(WatchCase):
    def test_never_by_a_count_of_wakes(self):
        self.watch(every=10)
        for i in range(60):
            self.say(f"tick {i}\n")
            (fired,) = self.poll(11)
            self.assertFalse(fired.ended, i)
        self.assertIsNotNone(self.jobs.watch_of(self.j.id))
        self.assertFalse(hasattr(self.jobs, "WATCH_WAKES"))

    def test_when_the_job_does(self):
        self.watch(every=10)
        self.jobs.kill(self.j.id)
        self.assertEqual(self.poll(11), [])
        self.assertIsNone(self.jobs.watch_of(self.j.id))

    def test_when_it_is_taken_off(self):
        self.watch(every=10)
        self.assertTrue(self.jobs.drop_watch(self.j.id))
        self.say("x\n")
        self.assertEqual(self.poll(11), [])

    def test_a_new_watch_replaces_the_old_one(self):
        self.watch(every=10)
        self.watch(until="ready")
        self.say("noise\n")
        self.assertEqual(self.poll(11), [])


class WhatIsRefused(WatchCase):
    def refused(self, **kw) -> str:
        with self.assertRaises(ValueError) as c:
            self.jobs.set_watch(kw.pop("jid", self.j.id), now=self.now, **kw)
        return str(c.exception)

    def test_a_watch_that_waits_for_nothing(self):
        self.assertIn("until", self.refused())

    def test_two_ways_of_reading_lines_at_once(self):
        self.assertIn("one of", self.refused(until="a", every=30))

    def test_a_clock_faster_than_the_floor(self):
        self.assertIn(str(self.jobs.WATCH_EVERY_MIN), self.refused(every=1))
        self.assertIn(str(self.jobs.WATCH_EVERY_MIN), self.refused(quiet=1))

    def test_empty_text(self):
        self.assertIn("text", self.refused(until=" | "))

    def test_a_job_that_is_not_running(self):
        j = self.jobs.start("true")
        self._wait(j.id)
        self.assertIn("not running", self.refused(jid=j.id, every=30))

    def test_a_job_there_is_not(self):
        with self.assertRaises(KeyError):
            self.jobs.set_watch(999, now=self.now, every=30)


class WhatItSaysOfItself(WatchCase):
    def test_in_the_words_the_job_list_shows(self):
        self.watch(until="ready|failed", quiet=60)
        said = self.jobs.watch_said(self.j.id)
        self.assertIn("ready", said)
        self.assertIn("quiet 1m", said)
        self.assertEqual(self.jobs.watch_said(999), "")


class ItHasATitle(WatchCase):
    """The model names what it waits for in a few words; a command line is what
    it typed."""

    def test_the_watch_keeps_the_title_it_was_given(self):
        w = self.watch(until="ready", title="  Dev server\n is up ")
        self.assertEqual(w.title, "Dev server is up")

    def test_it_is_cut_to_a_few_words(self):
        w = self.watch(until="ready", title="x" * 200)
        self.assertLessEqual(len(w.title), self.jobs.TITLE_CHARS)

    def test_a_wake_carries_it(self):
        self.watch(until="ready", title="Dev server is up")
        self.say("ready\n")
        self.assertEqual(self.poll(1)[0].title, "Dev server is up")

    def test_no_title_falls_back_to_the_jobs_own(self):
        self.j.title = "Sleeping to stand in for a build"
        self.watch(until="ready")
        self.say("ready\n")
        self.assertEqual(
            self.poll(1)[0].title, "Sleeping to stand in for a build"
        )


class AJobIsTitledByTheStepThatStartedIt(JobCase):
    """ "i think the model already titling its steps so we can use it for jobs
    too": every call carries `doing`, what the model is doing and why
    (`registry.DOING`), taken off the arguments at the door."""

    def test_the_door_remembers_what_the_call_said_it_was_doing(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        before = dict(registry.tools)
        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )
        registry.arguments(
            "bash",
            {
                "command": "sleep 30",
                "doing": "Start the dev server so the page can be loaded",
            },
        )
        self.assertEqual(
            registry.doing_now(),
            "Start the dev server so the page can be loaded",
        )
        j = self.jobs.start("sleep 30")
        self.assertEqual(
            j.title, "Start the dev server so the page can be loaded"
        )
        registry.arguments("bash", {"command": "true"})
        self.assertEqual(registry.doing_now(), "")
        self.assertEqual(self.jobs.start("sleep 30").title, "")

    def test_a_title_given_outright_wins(self):
        self.assertEqual(self.jobs.start("sleep 30", title="x").title, "x")

    def test_it_survives_a_restart_in_the_index(self):
        import importlib

        self.jobs.start("true", title="Warm the cache")
        self.jobs._save_index()
        importlib.reload(self.jobs)
        self.assertIn(
            "Warm the cache", [j.title for j in self.jobs.all_jobs()]
        )


class TheNotice(unittest.TestCase):
    def notice(self, **kw):
        from yvsai.core.harness import watch_notice

        base = dict(
            job_id=4,
            command="npm run dev",
            reason='a line matched "ready"',
            lines=["vite ready in 300ms"],
            skipped=0,
            ended="",
            log="/tmp/job-4.log",
        )
        base.update(kw)
        return watch_notice(**base)

    def test_it_is_this_programs_and_names_the_job(self):
        n = self.notice()
        self.assertTrue(n.startswith("<system_note_"))
        self.assertIn('kind="job_watch"', n)
        self.assertIn("job 4", n)
        self.assertIn("npm run dev", n)
        self.assertIn("still running", n)

    def test_the_lines_ride_as_somebody_elses_text(self):
        n = self.notice()
        at = n.index("vite ready")
        self.assertIn("<untrusted_data_", n[:at])
        self.assertLess(n.index("</system_note_"), at)

    def test_it_says_what_was_left_out_and_where_the_rest_is(self):
        n = self.notice(skipped=460)
        self.assertIn("460", n)
        self.assertIn("/tmp/job-4.log", n)

    def test_and_when_the_watch_is_over(self):
        n = self.notice(ended="it has what it waited for")
        self.assertIn("job_watch", n)
        self.assertIn("it has what it waited for", n)

    def test_silence_carries_no_envelope(self):
        n = self.notice(reason="no output for 60s", lines=[])
        self.assertNotIn("<untrusted_data_", n)


class TheTool(WatchCase):
    def setUp(self):
        super().setUp()
        from yvsai.tools import job_tools

        was = job_tools.jobs
        self.addCleanup(setattr, job_tools, "jobs", was)
        job_tools.jobs = self.jobs
        self.jobs.CAN_WAKE = True
        self.tool = job_tools.JobWatch()

    def test_it_sets_the_watch_and_says_what_wakes(self):
        out = self.tool.run(id=self.j.id, until="ready", title="Server up")
        self.assertEqual(self.jobs.watch_of(self.j.id).title, "Server up")
        self.assertNotIn("error", out)
        self.assertIn("ready", out)
        self.assertIsNotNone(self.jobs.watch_of(self.j.id))

    def test_off_takes_it_away(self):
        self.tool.run(id=self.j.id, every=30, title="Build output")
        out = self.tool.run(id=self.j.id, off=True)
        self.assertIn("off", out)
        self.assertIsNone(self.jobs.watch_of(self.j.id))

    def test_a_refusal_is_an_error_that_says_why(self):
        out = self.tool.run(id=self.j.id, title="Nothing")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("until", out)

    def test_a_watch_with_no_title_is_refused_and_told_what_one_is(self):
        out = self.tool.run(id=self.j.id, until="ready")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("title", out)
        self.assertIsNone(self.jobs.watch_of(self.j.id))

    def test_where_nothing_can_wake_it_says_so(self):
        self.jobs.CAN_WAKE = False
        out = self.tool.run(id=self.j.id, every=30, title="Build")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("job_status", out)
        self.assertIsNone(self.jobs.watch_of(self.j.id))

    def test_every_parameter_is_described(self):
        props = self.tool.parameters["properties"]
        self.assertEqual(
            set(props),
            {"id", "title", "until", "each", "every", "quiet", "off"},
        )
        for name, spec in props.items():
            self.assertTrue(spec.get("description"), name)


class AJobThatIsStillRunningNamesTheWatch(JobCase):
    """The one note all three openings share."""

    def test_the_running_note_offers_it(self):
        note = self.jobs.running_note("job 3 is running", 3, "/tmp/l")
        self.assertIn("job_watch(3", note)
        self.assertIn("not finished", note)


class TheNoteLoadsWhatItNames(unittest.TestCase):
    """`job_watch` is parked with the rest of the kit, and a parked name called
    on a note's word costs a round to hear "call tool_search first"."""

    def test_the_bash_door_loads_it_at_both_openings(self):
        import inspect

        from yvsai.tools import builtin

        src = inspect.getsource(builtin)
        self.assertEqual(src.count("_load_watch()"), 2 + 1)

    def test_and_loading_takes_it_out_of_the_parked_set(self):
        from yvsai.tools import builtin
        from yvsai.tools.job_tools import JobWatch
        from yvsai.tools.registry import registry

        parked, unparked = dict(registry.parked), set(registry.unparked)
        tools = dict(registry.tools)

        def back():
            registry.parked.clear()
            registry.parked.update(parked)
            registry.unparked.clear()
            registry.unparked.update(unparked)
            registry.tools.clear()
            registry.tools.update(tools)

        self.addCleanup(back)
        registry.tools.pop("job_watch", None)
        registry.parked["job_watch"] = JobWatch()
        builtin._load_watch()
        self.assertIn("job_watch", registry.tools)
        self.assertIn("job_watch", registry.unparked)


class TheWatcherTells(WatchCase):
    """`background.tell_watches`: the note into history, a row on screen, and
    an idle terminal woken."""

    def setUp(self):
        super().setUp()
        import io
        import types

        from yvsai.core import trace
        from yvsai.ui import render

        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)
        was = trace.event
        self.addCleanup(setattr, trace, "event", was)
        self.traced = []
        trace.event = lambda _kind, **kw: self.traced.append(_kind)
        from yvsai.ui import theme

        self.kept, self.sent = [], []
        self.app = types.SimpleNamespace(
            t=theme.get(theme.DEFAULT),
            _worker=None,
            _remember_turn=self.kept.append,
            _schedule=lambda fn: fn(),
            _submit=self.sent.append,
        )

    def fire(self):
        from yvsai.core import background

        self.watch(until="ready")
        self.say("server ready\n")
        background.tell_watches(self.app, self.poll(1))

    def test_the_note_is_remembered_once(self):
        self.fire()
        self.assertEqual(len(self.kept), 1)
        self.assertIn('kind="job_watch"', self.kept[0].content)
        self.assertEqual(self.kept[0].role, "user")

    def test_an_idle_terminal_is_woken(self):
        self.fire()
        self.assertEqual(self.sent, ["\x00jobs"])

    def test_a_running_turn_is_not_started_over(self):
        self.app._worker = object()
        self.fire()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.kept), 1)

    def test_the_person_sees_a_row(self):
        self.fire()
        self.assertIn("Watch", self.out.getvalue())
        self.assertIn("server ready", self.out.getvalue())

    def test_nothing_fired_is_nothing_said(self):
        from yvsai.core import background

        background.tell_watches(self.app, [])
        self.assertEqual((self.kept, self.sent), ([], []))

    def test_the_watcher_asks_the_one_source(self):
        import inspect

        from yvsai.core import background

        src = inspect.getsource(background.watch_jobs)
        self.assertIn("poll_watches", src)
        self.assertIn("tell_watches", src)


if __name__ == "__main__":
    unittest.main()

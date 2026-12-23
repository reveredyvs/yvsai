"""The schedule grammar and the fire arithmetic, with no clock anywhere."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.cron import schedule as cron  # noqa: E402


def _at(local: str, zone: str) -> float:
    """A local wall-clock string to an epoch."""
    naive = datetime.strptime(local, "%Y-%m-%d %H:%M")
    return naive.replace(tzinfo=ZoneInfo(zone)).timestamp()


def _fmt(ts: float, zone: str) -> str:
    return datetime.fromtimestamp(ts, ZoneInfo(zone)).strftime(
        "%Y-%m-%d %H:%M"
    )


class TheGrammarTakesThreeShapes(unittest.TestCase):
    def test_a_bare_duration_is_a_one_shot(self):
        s = cron.parse_schedule("30m", "UTC")
        self.assertEqual(s.kind, "once")
        self.assertEqual(s.seconds, 1800)

    def test_every_repeats(self):
        s = cron.parse_schedule("every 2h", "UTC")
        self.assertEqual((s.kind, s.seconds), ("every", 7200))

    def test_the_compound_notation_is_the_loop_notation(self):
        """One duration notation in the program, not two."""
        self.assertEqual(cron.parse_schedule("1hr10m", "UTC").seconds, 4200)

    def test_five_fields_are_cron(self):
        s = cron.parse_schedule("0 9 * * 1-5", "UTC")
        self.assertEqual(s.kind, "cron")
        self.assertEqual(sorted(s.fields[4]), [1, 2, 3, 4, 5])
        self.assertEqual(sorted(s.fields[1]), [9])

    def test_steps_ranges_and_lists(self):
        s = cron.parse_schedule("0,30 9-11/2 * * *", "UTC")
        self.assertEqual(sorted(s.fields[0]), [0, 30])
        self.assertEqual(sorted(s.fields[1]), [9, 11])

    def test_sunday_is_both_zero_and_seven(self):
        self.assertEqual(
            cron.parse_schedule("0 0 * * 7", "UTC").fields[4],
            cron.parse_schedule("0 0 * * 0", "UTC").fields[4],
        )

    def test_a_bare_number_is_refused(self):
        with self.assertRaises(cron.CronError):
            cron.parse_schedule("10", "UTC")

    def test_four_fields_is_not_a_cron_expression(self):
        with self.assertRaises(cron.CronError):
            cron.parse_schedule("0 9 * *", "UTC")

    def test_extended_syntax_is_refused_by_name(self):
        """`L`, `W`, `?` and MON/JAN aliases are not supported."""
        for expr in ("0 9 L * *", "0 9 * * MON", "0 9 ? * *"):
            with self.subTest(expr=expr):
                with self.assertRaises(cron.CronError) as e:
                    cron.parse_schedule(expr, "UTC")
                self.assertTrue(str(e.exception))

    def test_a_field_out_of_range_is_refused(self):
        for expr in ("60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *"):
            with self.subTest(expr=expr):
                with self.assertRaises(cron.CronError):
                    cron.parse_schedule(expr, "UTC")

    def test_an_unknown_zone_is_refused_at_parse_time(self):
        """A task saved with a zone nobody has is a task that fails at 3am in a
        process with no terminal."""
        with self.assertRaises(cron.CronError):
            cron.parse_schedule("0 9 * * *", "Mars/Olympus")


class NextFireIsWallClockAndKnowsItsZone(unittest.TestCase):
    def test_weekday_nine_is_the_next_weekday_at_nine(self):
        s = cron.parse_schedule("0 9 * * 1-5", "Europe/Paris")
        # Saturday 10:00 local: the next fire is Monday, not tomorrow.
        got = cron.next_fire(s, _at("2026-08-22 10:00", "Europe/Paris"))
        self.assertEqual(_fmt(got, "Europe/Paris"), "2026-08-24 09:00")

    def test_the_fire_is_strictly_after_the_moment_asked_about(self):
        s = cron.parse_schedule("0 9 * * *", "UTC")
        at9 = _at("2026-08-26 09:00", "UTC")
        self.assertEqual(
            _fmt(cron.next_fire(s, at9), "UTC"), "2026-08-27 09:00"
        )

    def test_day_of_month_and_weekday_are_an_or(self):
        """Standard vixie-cron semantics: when both are constrained, a date
        matches if EITHER field does."""
        s = cron.parse_schedule("0 0 13 * 5", "UTC")  # 13th, or any Friday
        got = cron.next_fire(s, _at("2026-08-26 12:00", "UTC"))  # Wednesday
        self.assertEqual(_fmt(got, "UTC"), "2026-08-28 00:00")  # Friday

    def test_a_one_shot_fires_once_and_then_never(self):
        s = cron.parse_schedule("30m", "UTC")
        first = cron.next_fire(s, 1000.0, anchor=1000.0)
        self.assertEqual(first, 2800.0)
        self.assertIsNone(cron.next_fire(s, first + 1, anchor=1000.0))

    def test_an_interval_is_measured_from_its_anchor(self):
        s = cron.parse_schedule("every 2h", "UTC")
        anchor = _at("2026-08-26 09:07", "UTC")
        got = cron.next_fire(s, anchor + 60, anchor=anchor)
        self.assertEqual(_fmt(got, "UTC"), "2026-08-26 11:07")

    def test_next_fires_previews_three(self):
        """What /cron add prints before saving."""
        s = cron.parse_schedule("0 9 * * 1-5", "UTC")
        got = cron.next_fires(s, _at("2026-08-21 10:00", "UTC"), 3)
        self.assertEqual(
            [_fmt(t, "UTC") for t in got],
            ["2026-08-24 09:00", "2026-08-25 09:00", "2026-08-26 09:00"],
        )


class TheGoldenTable(unittest.TestCase):
    """Expression × zone × moment → the fire a user would expect."""

    GOLDEN = [
        # every quarter hour, nothing subtle
        ("*/15 * * * *", "UTC", "2026-08-26 09:07", "2026-08-26 09:15"),
        ("30 2 * * *", "Europe/Paris", "2026-03-28 12:00", "2026-03-30 02:30"),
        ("30 2 * * *", "Europe/Paris", "2026-10-24 12:00", "2026-10-25 02:30"),
        # a zone with a half-hour offset, because an implementation
        # that assumes whole hours passes everything above
        ("0 9 * * *", "Asia/Kolkata", "2026-08-26 10:00", "2026-08-27 09:00"),
        # the 31st, in a month that has one and skipping the ones that
        # do not
        ("0 0 31 * *", "UTC", "2026-08-31 12:00", "2026-10-31 00:00"),
        # 29 February, from a year that is not a leap year
        ("0 0 29 2 *", "UTC", "2026-03-01 00:00", "2028-02-29 00:00"),
    ]

    def test_every_row(self):
        for expr, zone, now, want in self.GOLDEN:
            with self.subTest(expr=expr, zone=zone, now=now):
                s = cron.parse_schedule(expr, zone)
                got = cron.next_fire(s, _at(now, zone))
                self.assertIsNotNone(got, "no fire found at all")
                self.assertEqual(_fmt(got, zone), want)

    def test_a_schedule_that_can_never_fire_returns_none(self):
        """31 February."""
        s = cron.parse_schedule("0 0 31 2 *", "UTC")
        self.assertIsNone(cron.next_fire(s, _at("2026-01-01 00:00", "UTC")))

    def test_the_gap_hour_is_skipped_not_shifted(self):
        """The whole day, not just the one expression: nothing in the missing
        hour produces a fire inside it."""
        s = cron.parse_schedule("*/10 2 * * *", "Europe/Paris")
        start = _at("2026-03-29 00:00", "Europe/Paris")
        fires = cron.next_fires(s, start, 6)
        for t in fires:
            local = datetime.fromtimestamp(t, ZoneInfo("Europe/Paris"))
            if local.date().isoformat() == "2026-03-29":
                self.fail(f"fired at {local} — that hour does not exist")

    def test_the_repeated_hour_fires_once(self):
        s = cron.parse_schedule("30 2 * * *", "Europe/Paris")
        start = _at("2026-10-24 12:00", "Europe/Paris")
        fires = cron.next_fires(s, start, 2)
        self.assertEqual(
            [_fmt(t, "Europe/Paris") for t in fires],
            ["2026-10-25 02:30", "2026-10-26 02:30"],
        )
        self.assertEqual(fires[1] - fires[0], 25 * 3600)


class AnHourlyTaskKeepsItsHourThroughTheFallBack(unittest.TestCase):
    """The repeated hour fired once for every expression, so a pinned `30 2 * *
    *` ran once and an hourly `0 * * * *` skipped the second 02:00 and went two
    real hours between fires, once a year, unnoticed."""

    def test_both_copies_of_the_hour_fire(self):
        s = cron.parse_schedule("0 * * * *", "Europe/Paris")
        start = _at("2026-10-25 01:30", "Europe/Paris")  # 23:30 UTC
        fires = cron.next_fires(s, start, 3)
        self.assertEqual(
            [b - a for a, b in zip(fires, fires[1:], strict=False)],
            [3600, 3600],
        )

    def test_the_minutes_stay_in_order_through_it(self):
        """The second copy of 02:00 comes after the first copy of 02:30."""
        s = cron.parse_schedule("0,30 * * * *", "Europe/Paris")
        start = _at("2026-10-25 01:45", "Europe/Paris")
        fires = cron.next_fires(s, start, 5)
        self.assertEqual(
            [b - a for a, b in zip(fires, fires[1:], strict=False)],
            [1800] * 4,
        )


class Jitter(unittest.TestCase):
    """Deterministic, derived from the name, and documented as a range."""

    def test_it_is_stable_for_a_name(self):
        s = cron.parse_schedule("0 9 * * *", "UTC")
        self.assertEqual(
            cron.jitter("dep-audit", s), cron.jitter("dep-audit", s)
        )

    def test_it_is_inside_the_documented_range(self):
        s = cron.parse_schedule("0 9 * * *", "UTC")
        for name in ("a", "dep-audit", "nightly-review", "x" * 200):
            with self.subTest(name=name[:12]):
                self.assertGreaterEqual(cron.jitter(name, s), 0)
                self.assertLessEqual(cron.jitter(name, s), cron.MAX_JITTER)

    def test_different_names_do_not_all_land_together(self):
        """The point of the offset: not every task hitting the endpoint at the
        same wall-clock second."""
        s = cron.parse_schedule("0 9 * * *", "UTC")
        got = {cron.jitter(f"task-{i}", s) for i in range(20)}
        self.assertGreater(len(got), 5)

    def test_sub_hourly_schedules_are_not_jittered(self):
        """90 seconds of stagger on a 60-second interval is a schedule being
        rewritten rather than staggered."""
        self.assertEqual(
            cron.jitter("health", cron.parse_schedule("every 10m", "UTC")), 0
        )
        self.assertEqual(
            cron.jitter("health", cron.parse_schedule("*/5 * * * *", "UTC")),
            0,
        )


if __name__ == "__main__":
    unittest.main()


class TheLatestMissedFireOfABurstySchedule(unittest.TestCase):
    def test_it_is_the_last_minute_of_the_burst(self):
        s = cron.parse_schedule("* 9-17 * * *", "UTC")
        start = _at("2026-08-20 00:00", "UTC")
        end = _at("2026-08-26 20:00", "UTC")
        latest, count = cron.missed(s, start, end)
        self.assertEqual(_fmt(latest, "UTC"), "2026-08-26 17:59")
        self.assertEqual(count, 7 * 540)


class AnExactMoment(unittest.TestCase):
    Z = "Europe/Berlin"

    def at(self, y, mo, d, h, mi, fold=0):
        return datetime(
            y, mo, d, h, mi, tzinfo=ZoneInfo(self.Z), fold=fold
        ).timestamp()

    def test_a_date_and_a_time_is_one_moment(self):
        s = cron.parse_schedule("at 2026-11-26 14:30", self.Z)
        self.assertEqual(s.kind, "once")
        self.assertEqual(s.when, self.at(2026, 11, 26, 14, 30))

    def test_a_t_between_them_reads_the_same(self):
        s = cron.parse_schedule("at 2026-11-26T14:30", self.Z)
        self.assertEqual(s.when, self.at(2026, 11, 26, 14, 30))

    def test_it_fires_once_at_that_moment_whatever_the_anchor(self):
        s = cron.parse_schedule("at 2026-11-26 14:30", self.Z)
        when = self.at(2026, 11, 26, 14, 30)
        self.assertEqual(cron.next_fire(s, when - 86400, 0.0), when)
        self.assertIsNone(cron.next_fire(s, when, 0.0))
        self.assertEqual(
            cron.missed(s, when - 60, when + 3600, 0.0), (when, 1)
        )
        self.assertEqual(cron.missed(s, when, when + 3600, 0.0), (None, 0))

    def test_it_is_never_staggered(self):
        """The user named the minute."""
        names = ("nightly", "deploy-check", "a", "remind-me")
        s = cron.parse_schedule("at 2026-11-26 09:00", self.Z)
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(cron.jitter(name, s), 0)
        daily = cron.parse_schedule("0 9 * * *", self.Z)
        self.assertTrue(any(cron.jitter(n, daily) for n in names))

    def test_a_time_the_clocks_skip_is_refused(self):
        with self.assertRaises(cron.CronError) as e:
            cron.parse_schedule("at 2027-03-28 02:30", self.Z)
        self.assertIn("does not exist", str(e.exception))

    def test_a_time_that_happens_twice_is_the_first(self):
        s = cron.parse_schedule("at 2026-10-25 02:30", self.Z)
        self.assertEqual(s.when, self.at(2026, 10, 25, 2, 30, fold=0))
        self.assertTrue(cron.happens_twice(s))
        plain = cron.parse_schedule("at 2026-11-26 14:30", self.Z)
        self.assertFalse(cron.happens_twice(plain))

    def test_what_is_not_a_moment_is_refused(self):
        for bad in (
            "at 2026-13-01 10:00",
            "at 2026-11-26 25:00",
            "at 2026-11-26",
            "at tomorrow",
            "at 2026-11-26 14:30 extra",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(cron.CronError):
                    cron.parse_schedule(bad, self.Z)

    def test_a_time_alone_needs_its_date_first(self):
        with self.assertRaises(cron.CronError) as e:
            cron.parse_schedule("at 14:30", self.Z)
        self.assertIn("date", str(e.exception))

    def test_resolve_gives_a_time_alone_its_next_date(self):
        before = self.at(2026, 11, 26, 10, 0)
        after = self.at(2026, 11, 26, 15, 0)
        r = cron.resolve
        self.assertEqual(r("at 14:30", self.Z, before), "at 2026-11-26 14:30")
        self.assertEqual(r("at 14:30", self.Z, after), "at 2026-11-27 14:30")
        self.assertEqual(r("at 9:05", self.Z, before), "at 2026-11-27 09:05")
        self.assertEqual(
            r("at 2026-11-26T14:30", self.Z, before), "at 2026-11-26 14:30"
        )
        self.assertEqual(r("0 9 * * *", self.Z, before), "0 9 * * *")
        self.assertEqual(r("30m", self.Z, before), "30m")

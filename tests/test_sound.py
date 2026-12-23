"""Playing a short sound, and never letting that matter."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import sound  # noqa: E402


class FindingAPlayer(unittest.TestCase):
    def test_prefers_the_first_installed_in_order(self):
        found = sound.find_player(which=lambda p: "/usr/bin/" + p)
        self.assertEqual(found[0], "pw-play")

    def test_falls_through_to_the_next_when_one_is_missing(self):
        have = {"aplay"}
        found = sound.find_player(
            which=lambda p: "/usr/bin/" + p if p in have else None
        )
        self.assertEqual(found[0], "aplay")

    def test_no_player_at_all_is_none_rather_than_an_error(self):
        # A headless box, a container, an ssh session with no audio.
        # The program has to carry on being a chat client.
        self.assertIsNone(sound.find_player(which=lambda p: None))


class Playing(unittest.TestCase):
    """Launching the player."""

    def setUp(self):
        sound.forget()
        self.spawned = []

        def spawn(argv, **kw):
            self.spawned.append((argv, kw))
            return _Fake()

        self.spawn = spawn
        self.have = lambda p: "/usr/bin/" + p if p == "aplay" else None

    def test_it_runs_the_player_on_the_file(self):
        ok = sound.play(__file__, which=self.have, spawn=self.spawn)
        self.assertTrue(ok)
        argv, _ = self.spawned[0]
        self.assertEqual(argv[0], "aplay")
        self.assertEqual(argv[-1], __file__)

    def test_no_stream_is_inherited(self):
        sound.play(__file__, which=self.have, spawn=self.spawn)
        _, kw = self.spawned[0]
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(
                kw.get(stream),
                sound.subprocess.DEVNULL,
                f"{stream} would reach the terminal",
            )

    def test_no_player_is_false_and_spawns_nothing(self):
        ok = sound.play(__file__, which=lambda p: None, spawn=self.spawn)
        self.assertFalse(ok)
        self.assertEqual(self.spawned, [])

    def test_a_missing_file_is_false_and_spawns_nothing(self):
        ok = sound.play(
            "/nonexistent/nope.wav", which=self.have, spawn=self.spawn
        )
        self.assertFalse(ok)
        self.assertEqual(self.spawned, [])

    def test_a_player_that_will_not_start_is_false_rather_than_a_crash(self):
        def boom(argv, **kw):
            raise OSError("no")

        self.assertFalse(sound.play(__file__, which=self.have, spawn=boom))


class NotTwiceInABreath(unittest.TestCase):
    """Five approvals in a second are one event to a user, not five."""

    def setUp(self):
        sound.forget()
        self.spawned = []
        self.now = 1000.0
        self.spawn = lambda argv, **kw: (self.spawned.append(argv), _Fake())[1]
        self.have = lambda p: "/usr/bin/" + p if p == "aplay" else None

    def go(self, path=__file__):
        return sound.play(
            path, which=self.have, spawn=self.spawn, now=lambda: self.now
        )

    def test_the_same_sound_twice_in_a_breath_plays_once(self):
        self.assertTrue(self.go())
        self.now += sound.COOLDOWN / 2
        self.assertFalse(self.go())
        self.assertEqual(len(self.spawned), 1)

    def test_the_same_sound_again_after_the_gap_plays(self):
        self.go()
        self.now += sound.COOLDOWN * 2
        self.assertTrue(self.go())
        self.assertEqual(len(self.spawned), 2)

    def test_a_different_sound_in_the_same_breath_still_plays(self):
        other = str(Path(__file__).with_name("__init__.py"))
        self.assertTrue(self.go())
        self.assertTrue(self.go(other))
        self.assertEqual(len(self.spawned), 2)


class LeavingNoChildBehind(unittest.TestCase):
    """A finished player is reaped by the next one, and there is no thread."""

    def setUp(self):
        sound.forget()
        self.kids = []
        self.have = lambda p: "/usr/bin/" + p if p == "aplay" else None

    def spawn(self, argv, **kw):
        kid = _Fake()
        self.kids.append(kid)
        return kid

    def test_the_next_play_polls_the_last(self):
        sound.play(
            __file__, which=self.have, spawn=self.spawn, now=lambda: 0.0
        )
        self.assertEqual(self.kids[0].polled, 0)
        sound.play(
            __file__, which=self.have, spawn=self.spawn, now=lambda: 99.0
        )
        self.assertGreater(self.kids[0].polled, 0)

    def test_a_player_still_running_is_kept_rather_than_dropped(self):
        sound.play(
            __file__, which=self.have, spawn=self.spawn, now=lambda: 0.0
        )
        self.kids[0].alive = True
        sound.play(
            __file__, which=self.have, spawn=self.spawn, now=lambda: 99.0
        )
        self.assertIn(self.kids[0], sound._live)


class _Fake:
    """A Popen that is finished unless told otherwise."""

    def __init__(self):
        self.polled = 0
        self.alive = False

    def poll(self):
        self.polled += 1
        return None if self.alive else 0


class TheShippedThree(unittest.TestCase):
    """Resolving a built-in name, and refusing to resolve anything else."""

    def test_each_of_the_three_is_on_disk(self):
        for name in ("query", "gate", "settle"):
            path = sound.sound_file(name)
            self.assertIsNotNone(path, name)
            self.assertTrue(Path(path).is_file(), path)

    def test_an_unknown_name_is_none(self):
        self.assertIsNone(sound.sound_file("fanfare"))

    def test_a_name_cannot_climb_out_of_the_package(self):
        for bad in ("../../../etc/passwd", "/etc/passwd", "query/../gate"):
            self.assertIsNone(sound.sound_file(bad), bad)


if __name__ == "__main__":
    unittest.main()

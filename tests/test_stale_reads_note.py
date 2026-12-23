"""The note that says which files you read have changed, built whole."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import harness as H  # noqa: E402
from yvsai.core import provenance as P  # noqa: E402


class ItIsOneWellFormedNote(unittest.TestCase):
    def test_it_is_a_single_container(self):
        note = H.stale_reads_note(["src/a.py", "src/b.py"])
        self.assertEqual(len(P.NOTE_OPEN.findall(note)), 1)

    def test_the_paths_are_inside_the_note(self):
        note = H.stale_reads_note(["src/a.py", "src/b.py"])
        body = note.split("</system_note_", 1)[0]
        self.assertIn("src/a.py", body)
        self.assertIn("src/b.py", body)

    def test_the_imperative_is_inside_the_note(self):
        note = H.stale_reads_note(["src/a.py"])
        body = note.split("</system_note_", 1)[0]
        self.assertIn("Read them again", body)

    def test_the_literal_system_bracket_was_stripped(self):
        # The opener is the marker, not text: it must not survive as
        # prose inside the container it became.
        note = H.stale_reads_note(["src/a.py"])
        self.assertNotIn("[System:", note)

    def test_nothing_leaks_after_the_close(self):
        note = H.stale_reads_note(["src/a.py", "src/b.py"]).rstrip()
        m = P.NOTE_OPEN.search(note)
        close = f"</system_note_{m.group(1)}>"
        self.assertTrue(note.endswith(close), note)


class OnTheWireItReadsCleanly(unittest.TestCase):
    def test_the_trailer_lands_at_the_end_not_mid_sentence(self):
        wire = P.stamp_content(H.stale_reads_note(["src/a.py"]), "user")
        # The sentence the model must act on is intact, not split by
        # the trailer landing in the middle of it.
        self.assertIn("Read them again before editing", wire)
        self.assertIn(P.INTERNAL_BRIEF, wire)

    def test_it_still_reads_as_the_program_speaking(self):
        note = H.stale_reads_note(["src/a.py"])
        self.assertTrue(P.is_harness_text(note))


class Bounds(unittest.TestCase):
    def test_no_files_no_note(self):
        self.assertEqual(H.stale_reads_note([]), "")

    def test_it_names_at_most_five(self):
        paths = [f"src/f{i}.py" for i in range(9)]
        note = H.stale_reads_note(paths)
        named = [p for p in paths if p in note]
        self.assertEqual(len(named), 5)


class ItIsWiredInto_send(unittest.TestCase):
    def test_send_builds_it_through_the_door(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._send)
        self.assertIn("stale_reads_note", src)
        self.assertNotIn("changed on disk since you read them", src)


if __name__ == "__main__":
    unittest.main()

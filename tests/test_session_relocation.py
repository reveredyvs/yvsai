"""P2 of the state-dir consolidation: sessions move under the project."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths


class _Scoped(unittest.TestCase):
    def setUp(self):
        sandbox_home(self, Path(tempfile.mkdtemp(prefix="yvsai-relo-")))
        self._ps = paths.current_session()
        self._psc = paths.current_scope()
        self.addCleanup(paths.set_current_session, self._ps)
        self.addCleanup(paths.set_current_scope, self._psc)
        paths.set_current_scope("github.com/you/repo")
        paths.set_current_session("sess123")


class WriteNew(_Scoped):
    def test_a_new_session_dir_is_under_the_project(self):
        d = paths.session_dir()
        self.assertEqual(
            d,
            paths.home()
            / "projects"
            / "github.com-you-repo"
            / "sessions"
            / "sess123",
        )

    def test_scoped_artifacts_follow_the_session(self):
        # trace/agents/images all derive from sessions_root(), so they
        # relocate together.
        self.assertIn("projects", str(paths.session_trace_file()))
        self.assertIn("sess123", str(paths.agents_dir()))

    def test_checkpoints_stay_global(self):
        self.assertEqual(paths.checkpoints_dir(), paths.home() / "checkpoints")


class ReadOld(_Scoped):
    def test_an_existing_legacy_session_is_found(self):
        # a session created under the old home/sessions/<uuid> path is
        # still located, so it keeps working after the move.
        legacy = paths.home() / "sessions" / "old999"
        (legacy / "agents").mkdir(parents=True)
        found = paths.find_session_dir("old999")
        self.assertEqual(found, legacy)

    def test_a_session_in_another_scope_is_found(self):
        other = (
            paths.home() / "projects" / "other-proj" / "sessions" / "cross777"
        )
        other.mkdir(parents=True)
        self.assertEqual(paths.find_session_dir("cross777"), other)

    def test_missing_session_is_none(self):
        self.assertIsNone(paths.find_session_dir("nope"))

    def test_session_dir_returns_the_legacy_one_not_a_fresh_new(self):
        legacy = paths.home() / "sessions" / "sess123"
        (legacy / "agents").mkdir(parents=True)
        # current session is sess123; an existing legacy dir must win
        # over creating an empty new one, or the running session is
        # orphaned.
        self.assertEqual(paths.session_dir("sess123"), legacy)


class AConversationKnownByItsUuid(_Scoped):
    def test_its_media_go_beside_it_wherever_it_lives(self):
        other = (
            paths.home() / "projects" / "other-proj" / "sessions" / "cross777"
        )
        other.mkdir(parents=True)
        self.assertEqual(
            paths.telegram_media_dir("cross777"), other / "telegram-media"
        )

    def test_a_conversation_with_no_folder_uses_the_homes(self):
        self.assertEqual(
            paths.telegram_media_dir("nope"),
            paths.home() / "telegram-media",
        )

    def test_with_no_uuid_it_is_this_sessions_as_before(self):
        self.assertEqual(
            paths.telegram_media_dir(),
            paths.sessions_root() / "sess123" / "telegram-media",
        )


if __name__ == "__main__":
    unittest.main()

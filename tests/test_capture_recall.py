"""A capture is not recalled to the model on the turn that wrote it."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheCaptureIsSaidOnce(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def test_the_page_is_named_by_the_capture_note_and_not_recalled(self):
        from yvsai.core.client import Stats
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "pages_memory": True, "embeddings": False}
        s.srv.state.running = True
        s._session_id = None
        s.embeddings = None
        from yvsai.core.memory_boot import open_memory

        s.pages_mem = open_memory("proj")
        self.addCleanup(s.pages_mem.close)
        sent: list[list] = []

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") == "turn":
                    sent.append(list(messages))
                return "ok", Stats(), []

        s.client = Client()
        s._send("always run make check before pushing")
        slug = next(iter(s.pages_mem.live_slugs()))
        self.assertIn("make-check", slug)
        texts = [m.content for m in sent[0] if isinstance(m.content, str)]
        naming = [t for t in texts if slug in t]
        self.assertTrue(naming, "the capture note names the page")
        # Named by the capture note only: no line of the recall block.
        self.assertFalse(
            any("recalled on the words" in t for t in naming), naming
        )
        self.assertIn(slug, s._retrieval_shown)


if __name__ == "__main__":
    unittest.main()

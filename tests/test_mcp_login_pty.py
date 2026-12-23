"""`/mcp login` in the real program, read off the screen at 80 and 120."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402

from tests.oauth_stub import Stub, browse  # noqa: E402
from tests.test_mcp_login import GOOGLE_SCOPES  # noqa: E402

CAPTURE = os.environ.get("YVSAI_CAPTURE_DIR")


@unittest.skipUnless(HAVE_PYTE, "pyte is a test dependency")
class TheSignInOnScreen(unittest.TestCase):
    def signed_in(self, cols: int) -> list[str]:
        stub = Stub(scopes=GOOGLE_SCOPES)
        self.addCleanup(stub.close)
        d = Driver(cols=cols, rows=40, env={"DISPLAY": ":99"})
        Path(d.home, "mcp.json").write_text(
            json.dumps({"mcpServers": {"gmail": {"url": stub.url}}})
        )
        with d:
            d._pump(3.0)
            os.write(d.fd, b"/mcp login gmail\r")
            end = time.time() + 30
            while time.time() < end and not d.opened():
                d._pump(0.3)
            self.assertTrue(d.opened(), "no browser was opened")
            threading.Thread(
                target=browse, args=(d.opened()[0],), daemon=True
            ).start()
            d._pump_until(b"signed in", 30.0)
            d._pump(1.0)
            frame = d.snap()
        if CAPTURE:
            Path(CAPTURE, f"mcp-login-{cols}.txt").write_text(
                "\n".join(frame) + "\n"
            )
        return frame

    def check(self, cols: int) -> None:
        frame = self.signed_in(cols)
        text = "\n".join(frame)
        start = next(i for i, r in enumerate(frame) if "/mcp login gmail" in r)
        shown = frame[start:]
        said = "\n".join(shown)
        for verb in ("Sign in", "Scopes", "Browser", "Server"):
            self.assertIn(verb, said, text)
        self.assertIn("6 scopes", said, text)
        self.assertIn("gmail.compose", said, text)
        self.assertIn("signed in", said, text)
        # Not one scope address, and not the link the browser opened.
        self.assertNotIn("googleapis.com/auth", text)
        self.assertNotIn("/authorize?", text)
        last = max(i for i, r in enumerate(shown) if "signed in" in r)
        self.assertLessEqual(last, 9, said)

    def test_at_80(self):
        self.check(80)

    def test_at_120(self):
        self.check(120)


@unittest.skipUnless(HAVE_PYTE, "pyte is a test dependency")
class AClientFilePastedWhole(unittest.TestCase):
    """A server that registers nobody, and the client file the user downloaded
    pasted as it is into the masked prompt, which is where a pasted newline
    could end the answer early or reach the keyring."""

    def test_it(self):
        stub = Stub(dcr=False)
        self.addCleanup(stub.close)
        client = {
            "installed": {
                "client_id": "pasted-123.apps.example",
                "client_secret": "GOCSPX-pasted",
                "auth_uri": stub.base + "/authorize",
                "token_uri": stub.base + "/token",
            }
        }
        d = Driver(cols=100, rows=40, env={"DISPLAY": ":99"})
        Path(d.home, "mcp.json").write_text(
            json.dumps({"mcpServers": {"gmail": {"url": stub.url}}})
        )
        with d:
            d._pump(3.0)
            os.write(d.fd, b"/mcp login gmail\r")
            d._pump_until(b"client id", 20.0)
            d._pump(0.5)
            pasted = json.dumps(client, indent=2).encode()
            os.write(d.fd, b"\x1b[200~" + pasted + b"\x1b[201~")
            d._pump(0.5)
            os.write(d.fd, b"\r")
            end = time.time() + 30
            while time.time() < end and not d.opened():
                d._pump(0.3)
            self.assertTrue(d.opened(), "\n".join(d.snap()))
            threading.Thread(
                target=browse, args=(d.opened()[0],), daemon=True
            ).start()
            d._pump_until(b"signed in", 30.0)
            d._pump(1.0)
            frame = "\n".join(d.snap())
        self.assertIn("signed in", frame)
        self.assertEqual(
            stub.authorized[0]["client_id"], "pasted-123.apps.example"
        )
        self.assertNotIn("GOCSPX", frame)
        self.assertNotIn("GOCSPX", d.raw.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()

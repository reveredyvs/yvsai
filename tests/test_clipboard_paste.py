"""What Ctrl+V finds on the clipboard, and what it does when it finds nothing."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import imaging  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 40


class _Run:
    """Stands in for subprocess.run over the clipboard tools."""

    def __init__(self, answers: dict[str, tuple[int, bytes]]):
        self.answers = answers
        self.asked: list[str] = []

    def __call__(self, argv, **kw):
        import subprocess

        target = argv[argv.index("-t") + 1] if "-t" in argv else ""
        self.asked.append(target)
        code, out = self.answers.get(target, (1, b""))
        return subprocess.CompletedProcess(argv, code, out, b"")


def _with(answers, have=("xclip",)):
    return dict(
        run=_Run(answers),
        which=lambda n: f"/usr/bin/{n}" if n in have else None,
    )


class WhatTheClipboardHolds(unittest.TestCase):
    def test_text_on_the_clipboard_is_not_an_image(self):
        kw = _with(
            {
                "TARGETS": (0, b"TARGETS\nUTF8_STRING\n"),
                "image/png": (0, b"hello world this is plain text"),
            }
        )
        self.assertIsNone(imaging.clipboard_image(**kw))

    def test_an_image_on_the_clipboard_comes_back(self):
        kw = _with(
            {
                "TARGETS": (0, b"TARGETS\nimage/png\n"),
                "image/png": (0, PNG),
            }
        )
        self.assertEqual(imaging.clipboard_image(**kw), PNG)

    def test_a_jpeg_comes_back_too(self):
        kw = _with(
            {
                "TARGETS": (0, b"TARGETS\nimage/jpeg\n"),
                "image/jpeg": (0, JPEG),
            }
        )
        self.assertEqual(imaging.clipboard_image(**kw), JPEG)

    def test_bytes_without_an_image_magic_are_refused(self):
        # TARGETS can be wrong or stale; the bytes are the last word,
        # so nothing is saved as a picture on a claim alone.
        kw = _with(
            {
                "TARGETS": (0, b"TARGETS\nimage/png\n"),
                "image/png": (0, b"not really a png at all"),
            }
        )
        self.assertIsNone(imaging.clipboard_image(**kw))

    def test_no_helper_installed_is_no_image(self):
        self.assertIsNone(imaging.clipboard_image(**_with({}, have=())))


class WhenThereIsNoHelper(unittest.TestCase):
    """The silence is the bug; the sentence is the fix."""

    def test_it_names_what_to_install(self):
        msg = imaging.clipboard_help(which=lambda _n: None)
        self.assertTrue(msg)
        self.assertIn("xclip", msg)
        self.assertIn("wl-clipboard", msg)

    def test_it_says_nothing_when_a_helper_is_there(self):
        self.assertEqual(
            imaging.clipboard_help(which=lambda n: n == "xclip" or None), ""
        )


if __name__ == "__main__":
    unittest.main()


class _WlPaste:
    """Stands in for `wl-paste` with its own grammar, which is not xclip's."""

    def __init__(self, offered: dict[str, bytes]):
        self.offered = offered
        self.asked: list[list[str]] = []

    def __call__(self, argv, **kw):
        import subprocess

        self.asked.append(list(argv))
        args = list(argv[1:])
        if any(
            a
            not in ("-l", "--list-types", "-t", "--type", "-n", "--no-newline")
            and not a.startswith(("image/", "text"))
            and a not in self.offered
            and a not in ("image", "text")
            for a in args
        ):
            return subprocess.CompletedProcess(argv, 1, b"", b"invalid option")
        if "-l" in args or "--list-types" in args:
            out = "".join(f"{t}\n" for t in self.offered).encode()
            return subprocess.CompletedProcess(argv, 0, out, b"")
        want = None
        for flag in ("-t", "--type"):
            if flag in args:
                want = args[args.index(flag) + 1]
        for t, data in self.offered.items():
            if want is None or t == want or t.startswith(f"{want}/"):
                return subprocess.CompletedProcess(argv, 0, data, b"")
        return subprocess.CompletedProcess(argv, 1, b"", b"No suitable type")


class OnWayland(unittest.TestCase):
    def test_an_image_comes_back_through_wl_pastes_own_options(self):
        run = _WlPaste({"image/png": PNG})
        got = imaging.clipboard_image(
            run=run,
            which=lambda n: "/usr/bin/wl-paste" if n == "wl-paste" else None,
        )
        self.assertEqual(got, PNG)
        for argv in run.asked:
            self.assertNotIn("-o", argv)

    def test_text_on_the_clipboard_is_not_an_image(self):
        run = _WlPaste({"text/plain": b"hello"})
        self.assertIsNone(
            imaging.clipboard_image(
                run=run,
                which=lambda n: (
                    "/usr/bin/wl-paste" if n == "wl-paste" else None
                ),
            )
        )

    def test_xclip_keeps_its_own_options(self):
        kw = _with(
            {"TARGETS": (0, b"TARGETS\nimage/png\n"), "image/png": (0, PNG)},
            have=("xclip",),
        )
        self.assertEqual(imaging.clipboard_image(**kw), PNG)


class TheTextPasteAsksForText(unittest.TestCase):
    """`clipboard.read` runs a real reader process."""

    def fake(self, offered: str, body: bytes) -> str:
        import os
        import stat
        import tempfile

        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        data = Path(d, "data")
        data.write_bytes(body)
        script = Path(d, "wl-paste")
        script.write_text(
            "#!/bin/sh\n"
            "want=''\n"
            'while [ $# -gt 0 ]; do case "$1" in\n'
            "  -t|--type) want=$2; shift 2;;\n"
            "  -n|--no-newline) shift;;\n"
            "  *) echo invalid option >&2; exit 1;;\n"
            "esac; done\n"
            f'offered="{offered}"\n'
            'if [ -n "$want" ]; then case "$offered" in "$want"*) ;; '
            '*) echo "No suitable type of content copied" >&2; exit 1;; '
            "esac; fi\n"
            f'cat "{data}"\n'
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        self.assertTrue(os.access(script, os.X_OK))
        return str(script)

    def read(self, script: str):
        from yvsai.ui import clipboard

        return clipboard.read(
            env={
                "WAYLAND_DISPLAY": "wayland-0",
                "XDG_SESSION_TYPE": "wayland",
            },
            which=lambda n: script if n == "wl-paste" else None,
        )

    def test_a_picture_is_not_pasted_as_its_bytes(self):
        self.assertIsNone(self.read(self.fake("image/png", PNG)))

    def test_text_still_pastes(self):
        self.assertEqual(
            self.read(self.fake("text/plain", b"hello there")), "hello there"
        )


class BytesThatAreNotText(unittest.TestCase):
    def test_they_read_as_nothing(self):
        from yvsai.ui import clipboard

        self.assertIsNone(clipboard.as_text(PNG))
        self.assertIsNone(clipboard.as_text(b"ab\x00cd"))
        self.assertEqual(clipboard.as_text("héllo".encode()), "héllo")

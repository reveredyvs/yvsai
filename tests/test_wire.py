"""The line protocol, with no socket."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai.core import wire  # noqa: E402


class TestRoundTrip(unittest.TestCase):
    def test_a_request_survives_encoding(self):
        got = wire.decode(wire.encode("read", path="/a/b"))
        self.assertEqual(got["op"], "read")
        self.assertEqual(got["path"], "/a/b")

    def test_bytes_survive_as_bytes(self):
        """A file is not text."""
        blob = bytes(range(256))
        got = wire.decode(wire.encode("write", path="/a", data=blob))
        self.assertEqual(got["data"], blob)

    def test_a_frame_never_contains_a_newline(self):
        got = wire.encode("write", path="/a", data=b"one\ntwo\n")
        self.assertEqual(got.count(b"\n"), 1)
        self.assertTrue(got.endswith(b"\n"))

    def test_text_with_a_newline_in_it_is_escaped_not_split(self):
        got = wire.encode("write", path="/a", text="one\ntwo")
        self.assertEqual(got.count(b"\n"), 1)
        self.assertEqual(wire.decode(got)["text"], "one\ntwo")

    def test_none_survives(self):
        """Cwd and env are None far more often than not, and a protocol that
        turns None into the string "None" hands the guest a directory called
        None."""
        got = wire.decode(wire.encode("spawn", cwd=None))
        self.assertIsNone(got["cwd"])


class TestBadFrames(unittest.TestCase):
    def test_a_malformed_frame_raises_rather_than_wedging(self):
        with self.assertRaises(wire.ProtocolError):
            wire.decode(b"{not json\n")

    def test_an_oversized_frame_is_refused(self):
        """An unbounded frame is a peer that can make this side allocate
        whatever it likes."""
        with self.assertRaises(wire.ProtocolError):
            wire.decode(b"x" * (wire.MAX_FRAME + 1))

    def test_a_frame_that_is_not_an_object_is_refused(self):
        with self.assertRaises(wire.ProtocolError):
            wire.decode(b"[1, 2, 3]\n")


class TestTheBoundIsAppliedBeforeTheBytesAreInMemory(unittest.TestCase):
    """decode() checks MAX_FRAME after the bytes have already been read, so a
    bare readline() followed by a decode enforces nothing."""

    def test_an_oversized_line_raises_at_read_time(self):
        buf = io.BytesIO(b"x" * (wire.MAX_FRAME + 10))
        with self.assertRaises(wire.ProtocolError):
            wire.read_frame(buf)

    def test_it_reads_no_more_than_the_limit(self):
        """A peer sending an endless line must not be able to make this side
        buffer all of it."""

        class Endless:
            reads: list[int] = []

            def readline(self, size=-1):
                Endless.reads.append(size)
                return b"x" * size

        with self.assertRaises(wire.ProtocolError):
            wire.read_frame(Endless())
        self.assertEqual(Endless.reads, [wire.MAX_FRAME + 1])

    def test_an_ordinary_frame_still_comes_back(self):
        buf = io.BytesIO(wire.encode("a", n=1))
        self.assertEqual(wire.decode(wire.read_frame(buf))["op"], "a")

    def test_a_closed_stream_is_none_rather_than_an_error(self):
        self.assertIsNone(wire.read_frame(io.BytesIO(b"")))

    def test_a_stream_that_ends_mid_frame_is_none_too(self):
        self.assertIsNone(wire.read_frame(io.BytesIO(b'{"op": "b"')))


class TestFrames(unittest.TestCase):
    def test_it_yields_each_frame_in_order(self):
        buf = io.BytesIO(wire.encode("a", n=1) + wire.encode("b", n=2))
        self.assertEqual([f["op"] for f in wire.frames(buf)], ["a", "b"])

    def test_a_truncated_tail_is_dropped_rather_than_raised(self):
        """A stream that ends mid-frame is a closed connection, not a protocol
        violation."""
        buf = io.BytesIO(wire.encode("a", n=1) + b'{"op": "b"')
        self.assertEqual([f["op"] for f in wire.frames(buf)], ["a"])


if __name__ == "__main__":
    unittest.main()
